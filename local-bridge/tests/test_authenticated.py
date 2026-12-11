import asyncio
import os
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
import json
import tempfile
import time
import unittest
import httpx
from pathlib import Path
from datetime import datetime, timezone
from http import HTTPStatus
from unittest.mock import Mock, patch
from cryptography.hazmat.primitives.asymmetric import rsa
import jwt
from starlette.testclient import TestClient
from project_os_bridge.authenticated import build_http_app
from project_os_bridge.workos_auth import Verifier, JWKS, SCOPE, CLIENT_ID, load_config
from project_os_bridge.core import Jobs
from project_os_bridge.security import Audit, AuditObservationError, MAX_AUDIT_BYTES, AUTH_AUDIT_NAME
from project_os_bridge.workos_auth import AuthOutcome, auth_outcome

ISSUER="https://fixture.authkit.app"
RESOURCE="https://api.openai.com/v1/mcp/tunnel_fixture"
SUBJECT="user_fixture"


class AuthTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
        cls.other=rsa.generate_private_key(public_exponent=65537,key_size=2048)

    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name).resolve()
        self.flag=self.root/"allow-browser"
        self.flag.touch(mode=0o600)
        self.jwks=JWKS(ISSUER)
        self.document={"keys":[self.jwk(self.key,"one")]}
        self.fetch=patch.object(self.jwks,"fetch",side_effect=lambda: self.document).start()
        self.addCleanup(patch.stopall)
        self.verifier=Verifier(ISSUER,RESOURCE,SUBJECT,self.root,jwks=self.jwks)

    def jwk(self,key,kid):
        return {**json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key())),
                "kid":kid,"use":"sig","alg":"RS256"}

    def token(self,changes=None,key=None,kid="one",headers=None,*,omit=()):
        now=int(time.time())
        claims={"iss":ISSUER,"aud":RESOURCE,"sub":SUBJECT,"client_id":CLIENT_ID,
                "scope":"openid offline_access","sid":"consent_fixture","jti":"token_fixture","iat":now,"exp":now+300}
        claims.update(changes or {})
        for name in omit:
            del claims[name]
        return jwt.encode(claims,key or self.key,algorithm="RS256",headers={"kid":kid,**(headers or {})})

    def verify(self,token):
        return asyncio.run(self.verifier.verify_token(token))

    def test_valid_and_cache(self):
        self.assertEqual(self.verify(self.token()).subject,SUBJECT)
        self.assertIsNotNone(self.verify(self.token()))
        self.assertEqual(self.fetch.call_count,1)

    def test_invalid_claims(self):
        for changes in ({"iss":"https://wrong.authkit.app"},{"aud":"other"},{"aud":[RESOURCE]},
                        {"sub":"user_other"},{"client_id":"other"},{"scope":"profile"},{"scope":"openid admin"},
                        {"exp":1},{"iat":int(time.time())+600},{"exp":int(time.time())+7200},
                        {"sid":None},{"jti":None},{"act":{}},{"sub_profile":"ai_agent"},{"org_id":"org_fixture"}):
            with self.subTest(changes=changes):
                self.assertIsNone(self.verify(self.token(changes)))

    def test_clock_skew_does_not_extend_expiry(self):
        # Freeze both the pinned library's UTC clock and the verifier clock.
        # The same signed token is rejected under the original zero leeway.
        now = int(time.time())
        fixed = datetime.fromtimestamp(now, timezone.utc)
        class FrozenDatetime(datetime):
            @classmethod
            def now(cls, tz=None):
                return fixed.astimezone(tz) if tz is not None else fixed.replace(tzinfo=None)

        with patch("jwt.api_jwt.datetime", FrozenDatetime), \
                patch("project_os_bridge.workos_auth.time.time", return_value=now):
            token = self.token({"iat": now + 3, "nbf": now + 3, "exp": now + 300})
            with self.assertRaises(jwt.exceptions.ImmatureSignatureError):
                jwt.decode(token, self.key.public_key(), algorithms=["RS256"],
                           issuer=ISSUER, audience=RESOURCE, leeway=0)
            self.assertIsNotNone(self.verify(token))
            for field in ("iat", "nbf"):
                for seconds in (0, 3, 5, 6):
                    with self.subTest(field=field, seconds=seconds):
                        result = self.verify(self.token({field: now + seconds}))
                        self.assertEqual(result is not None, seconds <= 5)
            for seconds in (-6, -5, -1, 0, 1):
                with self.subTest(expiry=seconds):
                    result = self.verify(self.token({"iat": now - 300, "exp": now + seconds}))
                    self.assertEqual(result is not None, seconds > 0)
                    if result is not None:
                        self.assertEqual(result.expires_at, now + seconds)
            for changes in ({"iat": now + 2, "exp": now + 2},
                            {"nbf": now + 4, "exp": now + 4},
                            {"nbf": now + 5, "exp": now + 4},
                            {"iat": now, "exp": now + 3601},
                            {"iat": str(now + 1)}, {"nbf": str(now + 1)},
                            {"exp": str(now + 300)},
                            {"iat": now + 3, "sub": "user_other"},
                            {"iat": now + 3, "aud": "other"},
                            {"iat": now + 3, "scope": "openid admin"}):
                with self.subTest(changes=changes):
                    self.assertIsNone(self.verify(self.token(changes)))
            self.assertIsNone(self.verify(self.token({"iat": now + 3}, key=self.other)))

    def test_clock_skew_http_contract(self):
        jobs = Jobs(self.root)
        app = build_http_app(self.verifier, jobs)
        now = int(time.time())
        # Long-lived boundaries in this HTTP test; exact edges tested above.
        accepted = self.token({"iat": now + 3, "nbf": now + 3, "exp": now + 300})
        future = self.token({"iat": now + 60})
        expired = self.token({"iat": now - 300, "exp": now - 1})
        init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": "2025-11-25", "capabilities": {},
                           "clientInfo": {"name": "test", "version": "1"}}}
        with TestClient(app, base_url="http://127.0.0.1:8765") as client:
            def call(token):
                return client.post("/mcp", json=init, headers={
                    "Accept": "application/json, text/event-stream",
                    "Authorization": "Bearer " + token})
            for token in (future, expired):
                response = call(token)
                self.assertEqual(response.status_code, 401)
                self.assertIn("www-authenticate", response.headers)
                self.assertNotIn("TOKEN_NOT_YET_VALID", response.text + str(response.headers))
                self.assertNotIn("TOKEN_EXPIRED", response.text + str(response.headers))
            self.assertEqual(call(accepted).status_code, 200)
            self.flag.unlink()
            response = call(accepted)
            self.assertEqual(response.status_code, 403)
            self.assertNotIn("www-authenticate", response.headers)
        raw = (self.root / AUTH_AUDIT_NAME).read_text()
        self.assertEqual([json.loads(line)["auth_outcome"] for line in raw.splitlines()],
                         ["TOKEN_NOT_YET_VALID", "TOKEN_EXPIRED", "TOKEN_ACCEPTED", "TOKEN_ACCEPTED"])
        for token in (future, expired, accepted):
            self.assertNotIn(token, raw)

    def test_malformed_numeric_dates_fail_closed(self):
        for field in ("exp", "iat", "nbf"):
            for value in (float("inf"), float("-inf"), float("nan"), [], {}, True):
                with self.subTest(field=field, value=value):
                    self.assertIsNone(self.verify(self.token({field: value})))
        self.assertIsNone(self.verify(self.token({"nbf": str(int(time.time()) - 1)})))

    def test_parser_recursion_fails_closed(self):
        with patch("project_os_bridge.workos_auth.jwt.get_unverified_header", side_effect=RecursionError):
            self.assertIsNone(self.verify(self.token()))

    def test_malformed_numeric_date_http_401(self):
        jobs = Jobs(self.root)
        app = build_http_app(self.verifier, jobs)
        with TestClient(app, base_url="http://127.0.0.1:8765") as client:
            result = client.post("/mcp", headers={"Authorization": "Bearer " + self.token({"exp": float("inf")})})
            self.assertEqual(result.status_code, 401)
        with jobs.transaction() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM jobs").fetchone()[0], 0)

    def test_jwks_wire_size_and_encoding(self):
        import httpx
        client_class = httpx.Client
        for headers, content, expected in (
            ({"Content-Encoding": "gzip"}, b"not decompressed", "Compressed JWKS"),
            ({}, b"x" * 65537, "JWKS too large"),
        ):
            with self.subTest(expected=expected):
                def handle(request):
                    self.assertEqual(request.headers["accept-encoding"], "identity")
                    return httpx.Response(200, headers=headers, stream=httpx.ByteStream(content))
                with patch("project_os_bridge.workos_auth.httpx.Client",
                           side_effect=lambda **kw: client_class(transport=httpx.MockTransport(handle), **kw)):
                    with self.assertRaisesRegex(ValueError, expected):
                        JWKS.fetch(self.jwks)

    def test_invalid_signature_header(self):
        self.assertIsNone(self.verify(self.token(key=self.other)))
        self.assertIsNone(self.verify(self.token(headers={"jku":"https://wrong.example"})))
        self.assertIsNone(self.verify("not-a-token"))
        self.assertIsNone(self.verify(jwt.encode({"sub":SUBJECT},"bad",algorithm="HS256")))

    def test_rotation_and_expired_cache_fail_closed(self):
        self.assertIsNotNone(self.verify(self.token()))
        self.document={"keys":[self.jwk(self.other,"two")]}
        self.assertIsNone(self.verify(self.token(key=self.other,kid="two")))
        self.jwks.last_attempt -= 16
        self.assertIsNotNone(self.verify(self.token(key=self.other,kid="two")))
        self.assertIsNone(self.verify(self.token()))
        self.jwks.expires=0
        self.jwks.last_attempt -= 16
        self.fetch.side_effect=OSError("offline")
        self.assertIsNone(self.verify(self.token(key=self.other,kid="two")))

    def test_local_revocation_and_config(self):
        cfg=self.root/"oauth.json"
        cfg.touch(mode=0o600)
        cfg.write_text(json.dumps({"issuer":ISSUER,"resource":RESOURCE,"subject":SUBJECT}))
        self.assertEqual(load_config(cfg,self.root).subject,SUBJECT)
        cfg.chmod(0o644)
        with self.assertRaises(PermissionError):
            load_config(cfg,self.root)
        self.assertIsNotNone(self.verify(self.token()))
        self.flag.unlink()
        self.assertFalse(self.verifier.enabled())
        self.assertIsNotNone(self.verify(self.token()))
        self.assertIsNone(self.verify(self.token({"exp":1})))

    def test_local_auth_outcomes_and_unchanged_http_contract(self):
        jobs = Jobs(self.root)
        app = build_http_app(self.verifier, jobs)
        now = int(time.time())
        init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": "2025-11-25", "capabilities": {},
                           "clientInfo": {"name": "test", "version": "1"}}}
        base = {"Accept": "application/json, text/event-stream"}
        cases = [
            (None, "TOKEN_MISSING"),
            ("Bearer not-a-token", "TOKEN_MALFORMED"),
            ("Basic fixture", "TOKEN_MALFORMED"),
            ("Bearer " + self.token({"iat": now - 600, "exp": now - 300}), "TOKEN_EXPIRED"),
            ("Bearer " + self.token(key=self.other), "TOKEN_SIGNATURE_INVALID"),
            ("Bearer " + self.token({"aud": "private-fixture-audience"}), "TOKEN_AUDIENCE_INVALID"),
            ("Bearer " + self.token({"sub": "user_privatefixture"}), "TOKEN_SUBJECT_INVALID"),
            ("Bearer " + self.token({"scope": "offline_access"}), "TOKEN_SCOPE_INVALID"),
        ]
        tokens = [value for value, _ in cases if value is not None]
        valid = "Bearer " + self.token()
        tokens.append(valid)
        with TestClient(app, base_url="http://127.0.0.1:8765") as client:
            for value, outcome in cases:
                headers = dict(base)
                if value is not None:
                    headers["Authorization"] = value
                response = client.post("/mcp", headers=headers, json=init)
                self.assertEqual(response.status_code, 401)
                self.assertIn("www-authenticate", response.headers)
                self.assertNotIn(outcome, response.text)
                self.assertNotIn(outcome, str(response.headers))
            with patch.object(self.jwks, "key", side_effect=OSError("private-fixture-network")):
                response = client.post("/mcp", headers={**base, "Authorization": valid}, json=init)
                self.assertEqual(response.status_code, 401)
                self.assertNotIn("JWKS_UNAVAILABLE", response.text)
            response = client.post("/mcp", headers={**base, "Authorization": valid}, json=init)
            self.assertEqual(response.status_code, 200)
            self.flag.unlink()
            response = client.post("/mcp", headers={**base, "Authorization": valid}, json=init)
            self.assertEqual(response.status_code, 403)
            self.assertNotIn("www-authenticate", response.headers)
            response = client.get("/.well-known/oauth-protected-resource")
            self.assertEqual(response.status_code, 200)
        raw = (self.root / "security-audit.jsonl").read_text()
        auth_raw = (self.root / AUTH_AUDIT_NAME).read_text()
        events = [json.loads(line) for line in raw.splitlines()]
        observed = [json.loads(line) for line in auth_raw.splitlines()]
        completion = [event for event in events if event["status"] != 100]
        # Independently assert the legacy stream and its exact format, then
        # join the supplemental observations to the same completion timestamps.
        self.assertEqual([event["status"] for event in events],
                         [code for status in [401] * 9 + [200, 403, 200]
                          for code in (100, status)])
        self.assertTrue(all(set(e) == {"at", "event", "status"} for e in events))
        self.assertEqual([event["auth_outcome"] for event in observed],
                         [outcome for _, outcome in cases] +
                         ["JWKS_UNAVAILABLE", "TOKEN_ACCEPTED", "TOKEN_ACCEPTED"])
        self.assertTrue(all(set(e) == {"at", "event", "status", "auth_outcome"}
                            for e in observed))
        self.assertEqual([{k: v for k, v in e.items() if k != "auth_outcome"}
                          for e in observed], completion[:-1])
        for secret in tokens + ["private-fixture-audience", "user_privatefixture",
                                "private-fixture-network", SUBJECT, RESOURCE, ISSUER]:
            self.assertNotIn(secret, raw + auth_raw)
        self.assertIsNone(auth_outcome.get())
        with jobs.transaction() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM jobs").fetchone()[0], 0)

    def test_claim_rejection_categories_and_legacy_audit(self):
        # All rejection details remain local, with the original four-field
        # sidecar schema, unchanged primary stream and identical HTTP 401.
        audit = Audit(self.root)
        audit.record(401, outcome=AuthOutcome.TOKEN_CLAIMS_INVALID)
        old_primary = audit.path.read_bytes()
        old_sidecar = audit.auth_path.read_bytes()
        jobs = Jobs(self.root)
        app = build_http_app(self.verifier, jobs)
        now = int(time.time())
        cases = [
            (self.token({"sub": "user_privatefixture"}), "TOKEN_SUBJECT_INVALID"),
            (self.token({"sub": 123}), "TOKEN_SUBJECT_INVALID"),
            (self.token({"client_id": "private-fixture-client"}), "TOKEN_CLIENT_MISMATCH"),
            (self.token(omit=("sid",)), "TOKEN_REQUIRED_CLAIM_MISSING"),
            (self.token({"org_id": "private-fixture-org"}), "TOKEN_FORBIDDEN_CLAIM_PRESENT"),
            (self.token({"sid": ""}), "TOKEN_SESSION_CLAIM_INVALID"),
            (self.token({"jti": 123}), "TOKEN_SESSION_CLAIM_INVALID"),
            (self.token({"scope": ["openid"]}), "TOKEN_SCOPE_INVALID"),
            (self.token({"scope": "openid private-fixture-scope"}), "TOKEN_SCOPE_INVALID"),
            (self.token({"exp": now + 7200}), "TOKEN_TEMPORAL_CLAIM_INVALID"),
            (self.token({"nbf": now + 600}), "TOKEN_NOT_YET_VALID"),
            (self.token({"iat": "private-fixture-date"}), "TOKEN_TEMPORAL_CLAIM_INVALID"),
            (self.token({"iss": "https://private-fixture.authkit.app"}), "TOKEN_ISSUER_INVALID"),
        ]
        init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": "2025-11-25", "capabilities": {},
                           "clientInfo": {"name": "test", "version": "1"}}}
        base = {"Accept": "application/json, text/event-stream"}
        def check(client, token):
            response = client.post("/mcp", headers={**base, "Authorization": "Bearer " + token}, json=init)
            self.assertEqual(response.status_code, 401)
            self.assertIn("www-authenticate", response.headers)
            for outcome in AuthOutcome:
                self.assertNotIn(outcome.value, response.text)
                self.assertNotIn(outcome.value, str(response.headers))
            return response.content, response.headers["www-authenticate"]

        valid = self.token()
        with TestClient(app, base_url="http://127.0.0.1:8765") as client:
            baseline = check(client, cases[0][0])
            for token, outcome in cases[1:]:
                with self.subTest(outcome=outcome):
                    self.assertEqual(check(client, token), baseline)
            with patch("project_os_bridge.workos_auth.jwt.decode",
                       side_effect=ValueError("private-fixture-exception")):
                self.assertEqual(check(client, valid), baseline)
            self.assertEqual(client.post("/mcp", headers={**base, "Authorization": "Bearer " + valid}, json=init).status_code, 200)
        primary = audit.path.read_bytes()
        supplemental = audit.auth_path.read_bytes()
        self.assertTrue(primary.startswith(old_primary))
        self.assertTrue(supplemental.startswith(old_sidecar))
        events = [json.loads(line) for line in primary.splitlines()]
        observed = [json.loads(line) for line in supplemental.splitlines()]
        self.assertEqual([e["auth_outcome"] for e in observed],
                         ["TOKEN_CLAIMS_INVALID"] + [outcome for _, outcome in cases] +
                         ["TOKEN_CLAIMS_INVALID", "TOKEN_ACCEPTED"])
        self.assertTrue(all(set(e) == {"at", "event", "status", "auth_outcome"} for e in observed))
        self.assertEqual([{k: v for k, v in e.items() if k != "auth_outcome"} for e in observed],
                         [e for e in events if e["status"] != 100])
        self.assertTrue(all(AuthOutcome(e["auth_outcome"]) for e in observed))
        for value in [token for token, _ in cases] + [valid, "private-fixture", SUBJECT, RESOURCE, ISSUER]:
            self.assertNotIn(value.encode(), primary + supplemental)
        self.assertIsNone(auth_outcome.get())
        with jobs.transaction() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM jobs").fetchone()[0], 0)

    def test_sdk_http_status_enum_and_health_audit(self):
        # Trace the actual pinned SDK -> ASGI -> RequestGate -> Audit path.
        # Capture status and the fixed category only, not headers or JWTs.
        jobs = Jobs(self.root)
        audit = Audit(self.root)
        app = build_http_app(self.verifier, jobs, audit=audit)
        headers = {"Accept": "application/json, text/event-stream",
                   "Authorization": "Bearer " + self.token()}
        init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": "2025-11-25", "capabilities": {},
                           "clientInfo": {"name": "test", "version": "1"}}}
        health = {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                  "params": {"name": "health", "arguments": {}}}
        trace = []
        record = audit.record

        def traced(status, *, outcome=None):
            kind = type(status).__name__
            try:
                record(status, outcome=outcome)
            except (OSError, ValueError) as exc:
                trace.append((kind, int(status), outcome, type(exc).__name__))
                raise
            trace.append((kind, int(status), outcome, "recorded"))

        with patch.object(audit, "record", side_effect=traced), \
                patch("project_os_bridge.authenticated.installed_receipt", side_effect=FileNotFoundError):
            with TestClient(app, base_url="http://127.0.0.1:8765") as client:
                response = client.post("/mcp", headers=headers, json=init)
                self.assertEqual(response.status_code, 200)
                headers["MCP-Protocol-Version"] = response.json()["result"]["protocolVersion"]
                response = client.post("/mcp", headers=headers, json=health)
                self.assertEqual(response.status_code, 200)
                self.assertFalse(response.json()["result"].get("isError", False))
                result = response.json()["result"]
                self.assertEqual(len(result["content"]), 1)
                self.assertEqual(result["content"][0]["type"], "text")
                payload = json.loads(result["content"][0]["text"])
                self.assertEqual(payload["status"], "limited")
                self.assertFalse(payload["execution_ready"])
                self.assertIsNone(payload["receipt"])
        self.assertEqual(trace, [
            ("int", 100, None, "recorded"),
            ("HTTPStatus", 200, AuthOutcome.TOKEN_ACCEPTED, "recorded"),
            ("int", 100, None, "recorded"),
            ("HTTPStatus", 200, AuthOutcome.TOKEN_ACCEPTED, "recorded"),
        ])
        # The previous strict predicate rejected exactly this input.
        self.assertIsNot(type(HTTPStatus.OK), int)
        events = [json.loads(line) for line in audit.path.read_text().splitlines()]
        observations = [json.loads(line) for line in audit.auth_path.read_text().splitlines()]
        self.assertEqual([e["status"] for e in events], [100, 200, 100, 200])
        self.assertTrue(all(type(e["status"]) is int for e in events))
        self.assertEqual(observations, [{**e, "auth_outcome": "TOKEN_ACCEPTED"}
                                        for e in events if e["status"] == 200])

    def test_auth_observation_open_failure_preserves_http_completion(self):
        for existing in (False, True):
            with self.subTest(existing=existing), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                audit = Audit(root)
                if existing:
                    audit.record(401, outcome=AuthOutcome.TOKEN_EXPIRED)
                audit.record(100)
                original_open = audit._open

                def fail_sidecar(path, **kwargs):
                    if path == audit.auth_path:
                        raise OSError("fixture private path")
                    return original_open(path, **kwargs)

                with patch.object(audit, "_open", side_effect=fail_sidecar):
                    with self.assertRaises(AuditObservationError):
                        audit.record(HTTPStatus.OK, outcome=AuthOutcome.TOKEN_ACCEPTED)
                    if existing:
                        # A subsequent admission still fails closed.
                        with self.assertRaises(OSError):
                            audit.record(100)
                events = [json.loads(line) for line in audit.path.read_text().splitlines()]
                self.assertEqual([e["status"] for e in events],
                                 ([401] if existing else []) + [100, 200])
                if existing:
                    self.assertEqual(len(audit.auth_path.read_text().splitlines()), 1)
                else:
                    self.assertFalse(audit.auth_path.exists())

    def test_http_completion_warning_is_sanitized(self):
        jobs = Jobs(self.root)
        audit = Audit(self.root)
        app = build_http_app(self.verifier, jobs, audit=audit)
        headers = {"Accept": "application/json, text/event-stream",
                   "Authorization": "Bearer " + self.token()}
        init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": "2025-11-25", "capabilities": {},
                           "clientInfo": {"name": "test", "version": "1"}}}
        original_open = audit._open

        def fail_sidecar(path, **kwargs):
            if path == audit.auth_path:
                raise OSError("private-fixture-error")
            return original_open(path, **kwargs)

        with patch.object(audit, "_open", side_effect=fail_sidecar):
            with self.assertLogs("project_os_bridge.security", level="WARNING") as logs:
                with TestClient(app, base_url="http://127.0.0.1:8765") as client:
                    self.assertEqual(client.post("/mcp", headers=headers, json=init).status_code, 200)
        self.assertEqual(logs.output, [
            "WARNING:project_os_bridge.security:OAuth audit observation unavailable"])
        self.assertEqual([json.loads(line)["status"] for line in
                          audit.path.read_text().splitlines()], [100, 200])

    def test_auth_outcome_audit_validation_and_capacity(self):
        audit = Audit(self.root)
        for invalid in (True, 200.0, "200", 99, 600):
            with self.assertRaises(ValueError):
                audit.record(invalid)
        with self.assertRaises(ValueError):
            audit.record(401, outcome="arbitrary-private-value")
        with self.assertRaises(ValueError):
            audit.record(100, outcome=AuthOutcome.TOKEN_ACCEPTED)
        audit.record(401, outcome=AuthOutcome.TOKEN_EXPIRED)
        legacy = json.loads(audit.path.read_text())
        observed = json.loads(audit.auth_path.read_text())
        self.assertEqual(observed, {**legacy, "auth_outcome": "TOKEN_EXPIRED"})
        self.assertEqual(set(legacy), {"at", "event", "status"})
        with audit.path.open("wb") as stream:
            stream.truncate(MAX_AUDIT_BYTES - audit.auth_path.stat().st_size)
        jobs = Jobs(self.root)
        app = build_http_app(self.verifier, jobs)
        with TestClient(app, base_url="http://127.0.0.1:8765") as client:
            self.assertEqual(client.post("/mcp", headers={"Authorization": "Bearer " + self.token()}).status_code, 503)
        self.assertEqual(audit.path.stat().st_size + audit.auth_path.stat().st_size,
                         MAX_AUDIT_BYTES)
        self.assertEqual(self.fetch.call_count, 0)

    def test_auth_observation_failure_preserves_http_completion(self):
        audit = Audit(self.root)
        audit.record(100)
        append = audit._append
        def fail_sidecar(fd, data):
            if b'"auth_outcome"' in data:
                raise OSError("fixture write failure")
            append(fd, data)
        with patch.object(audit, "_append", side_effect=fail_sidecar):
            with self.assertRaises(OSError):
                audit.record(403, outcome=AuthOutcome.TOKEN_ACCEPTED)
        self.assertEqual([json.loads(line)["status"] for line in
                          audit.path.read_text().splitlines()], [100, 403])
        self.assertEqual(audit.auth_path.read_bytes(), b"")

    def test_auth_audit_shared_budget_and_unsafe_sidecar(self):
        audit = Audit(self.root)
        audit.auth_path.touch(mode=0o600)
        with audit.auth_path.open("wb") as stream:
            stream.truncate(MAX_AUDIT_BYTES - 110)
        # Legacy completion fits, but the supplemental record cannot.
        with self.assertRaises(OSError):
            audit.record(403, outcome=AuthOutcome.TOKEN_ACCEPTED)
        self.assertEqual(json.loads(audit.path.read_text())["status"], 403)
        self.assertLessEqual(audit.path.stat().st_size + audit.auth_path.stat().st_size,
                             MAX_AUDIT_BYTES)
        with self.assertRaises(OSError):
            audit.record(100)
        audit.auth_path.unlink()
        target = self.root / "private-target"
        target.write_bytes(b"unchanged")
        audit.auth_path.symlink_to(target)
        with self.assertRaises(OSError):
            audit.record(100)
        self.assertEqual(target.read_bytes(), b"unchanged")

    def test_auth_outcomes_concurrent_requests_and_child_tasks(self):
        jobs = Jobs(self.root)
        app = build_http_app(self.verifier, jobs)
        valid = self.token()
        now = int(time.time())
        expired = self.token({"iat": now - 600, "exp": now - 300})
        verify = self.verifier.verify_token
        init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": "2025-11-25", "capabilities": {},
                           "clientInfo": {"name": "test", "version": "1"}}}

        async def scenario():
            accepted = asyncio.Event()
            rejected = asyncio.Event()

            async def interleaved(token):
                # Force verification in an inherited child-task context.
                result = await asyncio.create_task(verify(token))
                if token == valid:
                    accepted.set()
                    await asyncio.wait_for(rejected.wait(), timeout=5)
                elif token == expired:
                    await asyncio.wait_for(accepted.wait(), timeout=5)
                    rejected.set()
                return result

            async with app.router.lifespan_context(app):
                with patch.object(self.verifier, "verify_token", side_effect=interleaved):
                    async with httpx.AsyncClient(
                        transport=httpx.ASGITransport(app=app),
                        base_url="http://127.0.0.1:8765",
                        headers={"Accept": "application/json, text/event-stream"},
                    ) as client:
                        async def call(token):
                            return await client.post("/mcp", json=init,
                                headers={"Authorization": "Bearer " + token})
                        good, bad = await asyncio.wait_for(
                            asyncio.gather(call(valid), call(expired)), timeout=15)
                        self.assertEqual((good.status_code, bad.status_code), (200, 401))
                        self.assertIn("www-authenticate", bad.headers)
                        self.assertEqual((await client.get(
                            "/.well-known/oauth-protected-resource")).status_code, 200)
                        self.assertEqual((await client.post("/mcp", json=init)).status_code, 401)
                        self.assertIsNone(auth_outcome.get())

        asyncio.run(scenario())
        events = [json.loads(line) for line in
                  (self.root / "security-audit.jsonl").read_text().splitlines()]
        observed = [json.loads(line) for line in
                    (self.root / AUTH_AUDIT_NAME).read_text().splitlines()]
        self.assertCountEqual([(e["status"], e["auth_outcome"]) for e in observed],
                              [(200, "TOKEN_ACCEPTED"), (401, "TOKEN_EXPIRED"),
                               (401, "TOKEN_MISSING")])
        self.assertCountEqual([e["status"] for e in events],
                              [100, 100, 200, 401, 100, 200, 100, 401])
        for e in observed:
            self.assertIn({k: v for k, v in e.items() if k != "auth_outcome"}, events)
        self.assertIsNone(auth_outcome.get())

    def test_resource_discovery_excludes_refresh_scope(self):
        jobs = Jobs(self.root)
        app = build_http_app(self.verifier, jobs)
        prefix = "/.well-known/oauth-protected-resource"
        canonical = prefix + "/v1/mcp/tunnel_fixture"
        with TestClient(app, base_url="http://127.0.0.1:8765") as client:
            # Metadata must remain public when the local opt-in is revoked.
            self.flag.unlink()
            documents = []
            cache_headers = []
            for path in (canonical, prefix, prefix + "/mcp"):
                response = client.get(path, headers={"Origin": "https://chatgpt.com"})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.headers.get("access-control-allow-origin"), "*")
                documents.append(response.json())
                cache_headers.append(response.headers.get("cache-control"))
                preflight = client.options(path, headers={
                    "Origin": "https://chatgpt.com",
                    "Access-Control-Request-Method": "GET",
                    "Access-Control-Request-Headers": "MCP-Protocol-Version",
                })
                self.assertEqual(preflight.status_code, 200)
                self.assertEqual(client.post(path).status_code, 405)
            self.assertEqual(documents, [documents[0]] * 3)
            self.assertTrue(cache_headers[0])
            self.assertEqual(cache_headers, [cache_headers[0]] * 3)
            self.assertEqual(documents[0], {
                "resource": RESOURCE,
                "authorization_servers": [ISSUER],
                "scopes_supported": ["openid"],
                "bearer_methods_supported": ["header"],
            })
            accept = {"Accept": "application/json, text/event-stream"}
            init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                    "params": {"protocolVersion": "2025-11-25", "capabilities": {},
                               "clientInfo": {"name": "test", "version": "1"}}}
            denied = client.post("/mcp", headers=accept, json=init)
            self.assertEqual(denied.status_code, 401)
            self.assertIn("https://api.openai.com" + canonical,
                          denied.headers["www-authenticate"])
            self.assertNotIn("offline_access", denied.headers["www-authenticate"])
            valid = {**accept, "Authorization": "Bearer " + self.token({"scope": "openid"})}
            revoked = client.post("/mcp", headers=valid, json=init)
            self.assertEqual(revoked.status_code, 403)
            self.assertNotIn("www-authenticate", revoked.headers)
            self.flag.touch(mode=0o600)
            for scope in ("openid", "openid offline_access"):
                response = client.post("/mcp", json=init, headers={
                    **accept, "Authorization": "Bearer " + self.token({"scope": scope}),
                })
                self.assertEqual(response.status_code, 200)
                self.assertIn("result", response.json())
            no_access = client.post("/mcp", json=init, headers={
                **accept, "Authorization": "Bearer " + self.token({"scope": "offline_access"}),
            })
            self.assertEqual(no_access.status_code, 401)
            self.assertNotIn("offline_access", no_access.headers["www-authenticate"])
        with jobs.transaction() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM jobs").fetchone()[0], 0)

    def test_expired_and_replacement_tokens_across_app_restart(self):
        now = int(time.time())
        expired = self.token({"iat": now - 600, "exp": now - 300, "jti": "expired_fixture"})
        tokens = [self.token({"jti": "replacement_fixture_" + str(i)}) for i in range(2)]
        init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": "2025-11-25", "capabilities": {},
                           "clientInfo": {"name": "test", "version": "1"}}}
        request = {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                   "params": {"name": "submit_terminal_job", "arguments": {
                       "command": ["true"], "cwd": str(self.root), "request_key": "refresh-replay"}}}
        first_result = None
        for token in tokens:
            jobs = Jobs(self.root)
            app = build_http_app(self.verifier, jobs)
            with TestClient(app, base_url="http://127.0.0.1:8765") as client:
                headers = {"Accept": "application/json, text/event-stream",
                           "Authorization": "Bearer " + expired}
                response = client.post("/mcp", headers=headers, json=init)
                self.assertEqual(response.status_code, 401)
                self.assertIn("www-authenticate", response.headers)
                headers["Authorization"] = "Bearer " + token
                response = client.post("/mcp", headers=headers, json=init)
                self.assertEqual(response.status_code, 200)
                headers["MCP-Protocol-Version"] = response.json()["result"]["protocolVersion"]
                response = client.post("/mcp", headers=headers, json=request)
                self.assertEqual(response.status_code, 200)
                result = response.json()["result"]
                self.assertFalse(result.get("isError", False))
                data = json.loads(result["content"][0]["text"])
                if first_result is None:
                    first_result = data["job_id"]
                    self.assertFalse(data["reused"])
                else:
                    self.assertEqual(data["job_id"], first_result)
                    self.assertTrue(data["reused"])
            with jobs.transaction() as conn:
                self.assertEqual(conn.execute("SELECT count(*) FROM jobs").fetchone()[0], 1)

    def test_rate_limit_and_sanitized_audit(self):
        jobs=Jobs(self.root)
        app=build_http_app(self.verifier,jobs,limit=2)
        with TestClient(app,base_url="http://127.0.0.1:8765") as client:
            for _ in range(2):
                self.assertEqual(client.post("/mcp",headers={"Authorization":"Bearer synthetic-secret"}).status_code,401)
            response=client.post("/mcp")
            self.assertEqual(response.status_code,429)
            self.assertIn("retry-after",response.headers)
        raw=(self.root/"security-audit.jsonl").read_text()
        self.assertNotIn("synthetic-secret",raw)
        events=[json.loads(line) for line in raw.splitlines()]
        self.assertEqual([e["status"] for e in events],[100,401,100,401,429])
        self.assertTrue(all(set(e)=={"at","event","status"} for e in events))
        observations = [json.loads(line) for line in
                        (self.root / AUTH_AUDIT_NAME).read_text().splitlines()]
        self.assertEqual(observations, [{**e, "auth_outcome": "TOKEN_MALFORMED"}
                                        for e in events if e["status"] == 401])

    def test_production_catalog_and_terminal_artifact_roundtrip(self):
        import hashlib
        from project_os_bridge.worker import run_pending

        jobs = Jobs(self.root)
        workspace = self.root / "folder-without-git"
        workspace.mkdir()
        app = build_http_app(self.verifier, jobs)
        token = self.token()
        headers = {"Accept": "application/json, text/event-stream", "Authorization": "Bearer " + token}

        with TestClient(app, base_url="http://127.0.0.1:8765") as client:
            def rpc(method, params):
                response = client.post("/mcp", headers=headers, json={
                    "jsonrpc": "2.0", "id": 1, "method": method, "params": params})
                self.assertEqual(response.status_code, 200)
                return response.json()["result"]

            def tool(name, fail=False, **args):
                result = rpc("tools/call", {"name": name, "arguments": args})
                self.assertEqual(bool(result.get("isError")), fail, result)
                return result["content"][0]["text"] if fail else json.loads(result["content"][0]["text"])

            init = rpc("initialize", {"protocolVersion": "2025-11-25", "capabilities": {},
                                      "clientInfo": {"name": "production-contract-fixture", "version": "1"}})
            headers["MCP-Protocol-Version"] = init["protocolVersion"]
            tools = {item["name"]: item for item in rpc("tools/list", {})["tools"]}
            mutations = {"submit_terminal_job", "cancel_job", "reconcile_job",
                         "register_artifact", "maintenance_update", "maintenance_rollback"}
            self.assertEqual(set(tools), mutations | {
                "health", "operational_diagnostics", "list_jobs", "get_job_status", "get_job_evidence",
                "get_artifact", "methodology_context", "maintenance_status", "github_context"})
            for name, item in tools.items():
                self.assertEqual(item["annotations"]["readOnlyHint"], name not in mutations)
            self.assertEqual(set(tools["github_context"]["inputSchema"]["properties"]), {"repository", "numbers"})
            self.assertEqual(tools["health"]["inputSchema"].get("properties", {}), {})
            submit_schema = tools["submit_terminal_job"]["inputSchema"]
            self.assertEqual(set(submit_schema["required"]), {"command", "cwd", "request_key"})
            flag = submit_schema["properties"]["create_cwd"]
            self.assertEqual(flag["type"], "boolean")
            self.assertIs(flag["default"], False)
            new = self.root / "new-cwd"
            tool("submit_terminal_job", True, command=["true"], cwd=str(new),
                 request_key="bad-flag", create_cwd="true")
            created = tool("submit_terminal_job", command=["pwd"], cwd=str(new),
                           request_key="new-cwd", create_cwd=True)
            self.assertFalse(new.exists())
            run_pending(jobs, enabled=self.verifier.enabled)
            self.assertEqual(tool("get_job_status", job_id=created["job_id"])["exit_code"], 0)
            self.assertEqual(tool("get_job_evidence", job_id=created["job_id"],
                                  stream="stdout")["log"]["text"], str(new) + "\n")

            with patch("project_os_bridge.authenticated.installed_receipt", return_value={
                    "sha": "a" * 40, "wheel_sha256": "b" * 64}):
                self.assertTrue(tool("health")["execution_ready"])

            first = tool("submit_terminal_job", command="cat > output.bin; printf stdout; printf stderr >&2",
                         cwd=str(workspace), request_key="key", stdin="binary-input", label="synthetic")
            ident = first["job_id"]
            self.assertEqual(first["state"], "QUEUED")
            self.assertIn("REQUEST_KEY_CONFLICT", tool("submit_terminal_job", True, command=["false"],
                          cwd=str(workspace), request_key="key"))
            self.assertTrue(tool("get_job_status", job_id=ident, wait_seconds=1)["wait_expired"])
            self.assertEqual(tool("list_jobs", filters={"label": "synthetic"})["jobs"][0]["job_id"], ident)
            run_pending(jobs, enabled=self.verifier.enabled)
            self.assertEqual(tool("get_job_status", job_id=ident, wait_seconds=30)["exit_code"], 0)
            page = tool("get_job_evidence", job_id=ident, stream="stdout", limit=2)["log"]
            self.assertEqual((page["text"], page["has_more"]), ("st", True))
            self.assertEqual(tool("get_job_evidence", job_id=ident, stream="stdout",
                                  cursor=page["next_cursor"])["log"]["text"], "dout")
            self.assertEqual(tool("get_job_evidence", job_id=ident, stream="stderr")["log"]["text"], "stderr")
            art = tool("register_artifact", job_id=ident, path="output.bin")
            self.assertEqual(art["sha256"], hashlib.sha256(b"binary-input").hexdigest())
            (workspace / "output.bin").unlink()
            self.assertEqual(tool("get_artifact", artifact_id=art["artifact_id"])["inline_base64"], "YmluYXJ5LWlucHV0")
            artifact_page = tool("get_artifact", artifact_id=art["artifact_id"], cursor=0, limit=6)
            self.assertEqual(artifact_page["page"], {"cursor": 0, "next_cursor": 6,
                             "has_more": True, "bytes_base64": "YmluYXJ5"})
            self.assertFalse(artifact_page["verified"])
            self.assertIn("INVALID_ARTIFACT_PAGE", tool("get_artifact", True, artifact_id=art["artifact_id"], cursor=999))
            self.assertEqual(tool("reconcile_job", job_id=ident)["state"], "SUCCEEDED")
            second = tool("submit_terminal_job", command=["false"], cwd=str(workspace), request_key="another")
            self.assertEqual(tool("cancel_job", job_id=second["job_id"])["state"], "CANCELLED")
            self.assertIn("MAINTENANCE_UNAVAILABLE", tool("maintenance_status", True, request_key="missing"))
            self.assertEqual(tool("operational_diagnostics", section="jobs")["status"], "unavailable")
            lost = tool("submit_terminal_job", command=["false"], cwd=str(workspace), request_key="lost")
            jobs.claim()
            jobs.finish(lost["job_id"], "INTERRUPTED", cleanup="unconfirmed")
            with patch("project_os_bridge.authenticated.installed_receipt", return_value={
                    "sha": "a" * 40, "wheel_sha256": "b" * 64}):
                health = tool("health")
            self.assertEqual((health["status"], health["execution_scope"], health["execution_ready"]),
                             ("limited", "overlapping_cwds", True))
            self.assertEqual(health["recovery"]["unconfirmed_process_trees"], 1)

    def test_integration_inventory_uses_existing_mcp_authentication_and_opt_in(self):
        diagnostic = Mock()
        diagnostic.collect.return_value = {"section": "integrations", "status": "observed"}
        app = build_http_app(self.verifier, Jobs(self.root), diagnostics=diagnostic)
        request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                   "params": {"name": "operational_diagnostics", "arguments": {"section": "integrations"}}}
        headers = {"Accept": "application/json, text/event-stream",
                   "Authorization": "Bearer " + self.token()}
        with TestClient(app, base_url="http://127.0.0.1:8765") as client:
            response = client.post("/mcp", json=request)
            self.assertEqual(response.status_code, 401)
            diagnostic.collect.assert_not_called()
            response = client.post("/mcp", headers=headers, json=request)
            self.assertEqual(response.status_code, 200)
            result = json.loads(response.json()["result"]["content"][0]["text"])
            self.assertEqual(result, {"section": "integrations", "status": "observed"})
            diagnostic.collect.assert_called_once_with("integrations")
            self.flag.unlink()
            response = client.post("/mcp", headers=headers, json=request)
            self.assertIn(response.status_code, (401, 403))
            diagnostic.collect.assert_called_once()

    def test_token_revocation_during_grouped_context_blocks_disclosure(self):
        from project_os_bridge.github_context import read_context

        app = build_http_app(self.verifier, Jobs(self.root))
        headers = {"Accept": "application/json, text/event-stream", "Authorization": "Bearer " + self.token()}

        def request(config, endpoint):
            self.flag.unlink()
            return {"complete": False, "error": "GH_FORBIDDEN", "http_status": 403}

        def fetch(repository, numbers, *, authorize):
            return read_context(repository, numbers, authorize=authorize, request=request)

        with TestClient(app, base_url="http://127.0.0.1:8765") as client, patch(
                "project_os_bridge.authenticated.read_context", side_effect=fetch):
            result = client.post("/mcp", headers=headers, json={"jsonrpc": "2.0", "id": 1,
                 "method": "tools/call", "params": {"name": "github_context", "arguments": {
                     "repository": "example/repo", "numbers": [1]}}}).json()["result"]
            self.assertTrue(result["isError"])
            self.assertIn("DENIED", result["content"][0]["text"])
            self.assertNotIn("GH_FORBIDDEN", result["content"][0]["text"])
