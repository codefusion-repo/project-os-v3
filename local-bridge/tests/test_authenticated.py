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
from project_os_bridge.core import Jobs, Policy
from project_os_bridge.security import Audit, AuditObservationError, MAX_AUDIT_BYTES, AUTH_AUDIT_NAME
from project_os_bridge.workos_auth import AuthOutcome, auth_outcome
from project_os_bridge.github_fixture import SyntheticGitHubReader
from project_os_bridge.github import GitHubReader
from project_os_bridge.github_context import GitHubContext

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
        self.flag=self.root/"allow-authenticated-probe"
        self.flag.touch(mode=0o600)
        self.jwks=JWKS(ISSUER)
        self.document={"keys":[self.jwk(self.key,"one")]}
        self.fetch=patch.object(self.jwks,"fetch",side_effect=lambda: self.document).start()
        self.addCleanup(patch.stopall)
        self.verifier=Verifier(ISSUER,RESOURCE,SUBJECT,self.root,jwks=self.jwks)

    def checkout_fixture(self, alias, repository_id, *, repository=None):
        from test_infisical import write_private
        repository = repository or f"example/{alias}"
        folder = self.root / repository.rsplit("/", 1)[-1]
        folder.mkdir(mode=0o700)

        def git(*args):
            return subprocess.check_output(["git", "-C", str(folder), *args]).decode().strip()

        git("init", "-q")
        git("remote", "add", "origin", "https://github.com/" + repository + ".git")
        for name, data in ((".gitignore", ".project-os/\n"),
                           ("package.json", json.dumps({"dependencies": {"expo": "fixture"},
                                                        "scripts": {"test": "fixture", "typecheck": "fixture"}})),
                           ("package-lock.json", "{}")):
            (folder / name).write_text(data)
        git("add", ".")
        git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "fixture")
        config = folder / ".project-os/config.json"
        config.parent.mkdir(mode=0o700)
        write_private(config, {"version": 2, "repositories": [repository],
            "github_context": {"project": alias, "repository": repository, "repository_id": repository_id}})
        return {"config": str(config), "repository": repository, "repository_id": repository_id}, git("rev-parse", "HEAD")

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
        jobs = Jobs(self.root, Policy([(SUBJECT, "read", "disposable")]))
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
        jobs = Jobs(self.root, Policy([(SUBJECT, "submit", "disposable")]))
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
        jobs = Jobs(self.root, Policy([(SUBJECT, "read", "disposable")]))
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
        jobs = Jobs(self.root, Policy([(SUBJECT, "read", "disposable")]))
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
        jobs = Jobs(self.root, Policy([(SUBJECT, "read", "disposable")]))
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
                self.assertEqual(payload, {"status": "ready",
                    "caller_identity_verified": True, "repository_access": False,
                    "mode": "authenticated-disposable",
                    "reconciliation_required": False,
                    "installation": {"status": "unavailable"}})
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
        jobs = Jobs(self.root, Policy([(SUBJECT, "read", "disposable")]))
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
        jobs = Jobs(self.root, Policy([(SUBJECT, "read", "disposable")]))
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
        jobs = Jobs(self.root, Policy([(SUBJECT, "read", "disposable")]))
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
        jobs = Jobs(self.root, Policy([(SUBJECT, "read", "disposable")]))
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
        policy = Policy((SUBJECT, op, "disposable") for op in ("read", "submit"))
        now = int(time.time())
        expired = self.token({"iat": now - 600, "exp": now - 300, "jti": "expired_fixture"})
        tokens = [self.token({"jti": "replacement_fixture_" + str(i)}) for i in range(2)]
        init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": "2025-11-25", "capabilities": {},
                           "clientInfo": {"name": "test", "version": "1"}}}
        request = {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                   "params": {"name": "submit_probe_job", "arguments": {"request_key": "refresh-replay"}}}
        first_result = None
        for token in tokens:
            jobs = Jobs(self.root, policy)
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
                if first_result is None:
                    first_result = result
                else:
                    self.assertEqual(result, first_result)
            with jobs.transaction() as conn:
                self.assertEqual(conn.execute("SELECT count(*) FROM jobs").fetchone()[0], 1)

    def test_candidate_github_context_authenticated_and_revocable(self):
        jobs = Jobs(self.root, Policy([]))
        reader = GitHubReader(Policy([(SUBJECT, "github_read", "demo")]),
                              {"demo": "example/demo"}, self.root)
        grants = {(SUBJECT, "demo", "example/demo")}
        provider = GitHubContext(reader, lambda *grant: grant in grants)
        app = build_http_app(self.verifier, jobs, github_provider=provider)
        headers = {"Accept": "application/json, text/event-stream",
                   "Authorization": "Bearer " + self.token()}
        init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": "2025-11-25", "capabilities": {},
                           "clientInfo": {"name": "test", "version": "1"}}}
        call = {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                "params": {"name": "github_context", "arguments": {"project": "demo", "numbers": [1]}}}

        def fake(endpoint):
            if "/comments?" in endpoint:
                return {"complete": True, "data": []}
            return {"complete": True, "data": {"number": 1, "title": "candidate-context", "comments": 0,
                                                    "body": None, "state": "open",
                                                    "repository_url": "https://api.github.com/repos/example/demo",
                                                    "url": "https://api.github.com/repos/example/demo/issues/1"}}

        with patch.object(reader, "_request", side_effect=fake) as request:
            with TestClient(app, base_url="http://127.0.0.1:8765") as client:
                response = client.post("/mcp", headers=headers, json=init)
                self.assertEqual(response.status_code, 200)
                headers["MCP-Protocol-Version"] = response.json()["result"]["protocolVersion"]
                listing = client.post("/mcp", headers=headers, json={"jsonrpc": "2.0", "id": 3, "method": "tools/list", "params": {}})
                self.assertIn("github_context", {tool["name"] for tool in listing.json()["result"]["tools"]})
                result = client.post("/mcp", headers=headers, json=call)
                self.assertEqual(result.status_code, 200)
                self.assertFalse(result.json()["result"].get("isError", False))
                self.assertIn("candidate-context", result.text)
                self.assertEqual(request.call_count, 2)
                denied = client.post("/mcp", headers={**headers, "Authorization": "Bearer " + self.token({"sub": "user_other"})}, json=call)
                self.assertEqual(denied.status_code, 401)
                self.assertEqual(request.call_count, 2)

                def revoke(endpoint):
                    grants.clear()
                    return fake(endpoint)
                request.side_effect = revoke
                denied = client.post("/mcp", headers=headers, json=call)
                self.assertTrue(denied.json()["result"].get("isError", False))
                self.assertNotIn("candidate-context", denied.text)
                count = request.call_count
                self.assertEqual(count, 3)
                denied = client.post("/mcp", headers=headers, json=call)
                self.assertTrue(denied.json()["result"].get("isError", False))
                self.assertEqual(request.call_count, count)
                grants.add((SUBJECT, "demo", "example/demo"))

                def revoke_global(endpoint):
                    self.flag.unlink()
                    return fake(endpoint)

                request.side_effect = revoke_global
                denied = client.post("/mcp", headers=headers, json=call)
                self.assertTrue(denied.json()["result"].get("isError", False))
                self.assertNotIn("candidate-context", denied.text)
                self.assertEqual(request.call_count, count + 1)


    def test_multirepo_http_overlap_and_revocation(self):
        from project_os_bridge.github_operational import (
            FLAG, load_operational_provider, read_project_binding,
        )
        state = self.root / "state"
        state.mkdir(mode=0o700)
        (state / "allow-authenticated-probe").touch(mode=0o600)
        self.enterContext(patch("project_os_bridge.github.native_session_stamp", return_value=("fixture",)))
        self.enterContext(patch("project_os_bridge.github.native_account", return_value=(123, "fixture")))
        service = self.root / "service"
        service.mkdir(mode=0o700)
        runtime = service / "runtime.json"
        runtime.touch(mode=0o600)
        grants = {}
        for project, repo_id in (("alpha", 101), ("beta", 202)):
            checkout = self.root / project
            checkout.mkdir()
            subprocess.run(["git", "init", "-q", str(checkout)], check=True)
            (checkout / ".gitignore").write_text(".project-os/\n")
            (checkout / ".project-os").mkdir(mode=0o700)
            config = checkout / ".project-os/config.json"
            config.touch(mode=0o600)
            repo = "example/" + project
            config.write_text(json.dumps({"version": 2, "repositories": [repo],
                                          "github_context": {"project": project, "repository": repo,
                                                             "repository_id": repo_id}}))
            grants[project] = {"config": str(config), "repository": repo, "repository_id": repo_id}
        def publish(entries):
            tmp = service / "fixture-runtime.tmp"
            tmp.touch(mode=0o600)
            tmp.write_text(json.dumps({"tunnel": "fixture", "tunnel_id": "fixture", "image": None,
                                       "github_projects": entries}))
            os.replace(tmp, runtime)
        publish(grants)
        verifier = Verifier(ISSUER, RESOURCE, SUBJECT, state, jwks=self.jwks)
        (state / FLAG).touch(mode=0o600)
        # Reconstruct the provider with the previous opt-in already present,
        # as on a routine supervised restart. Existing HTTP overlap/revocation
        # checks exercise both restored grants without creating new access.
        provider = load_operational_provider(verifier, supervised=True, multi=True)
        app = build_http_app(verifier, Jobs(state, Policy([])), github_provider=provider)
        headers = {"Accept": "application/json, text/event-stream",
                   "Authorization": "Bearer " + self.token()}
        init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": "2025-11-25", "capabilities": {},
                           "clientInfo": {"name": "concurrent-test", "version": "1"}}}

        def upstream(reader, endpoint):
            repo = endpoint.split("/")[1:3]
            self.assertEqual("/".join(repo), next(iter(reader.repositories.values())))
            project = repo[1]
            base = "https://api.github.com/repos/example/" + project
            if endpoint == "repos/example/" + project:
                return {"complete": True, "data": {"id": grants[project]["repository_id"],
                                                   "full_name": "example/" + project}}
            if "/comments?" in endpoint:
                return {"complete": True, "data": []}
            return {"complete": True, "data": {"number": 1, "title": project + "-fixture-issue",
                                                "body": None, "state": "open", "comments": 0,
                                                "repository_url": base, "url": base + "/issues/1"}}

        def call(client, tool, project, number):
            args = ({"project": project, "numbers": [1]} if tool == "github_context"
                    else {"workflow": "implement", "skills": [], "templates": []})
            return client.post("/mcp", headers=headers, json={"jsonrpc": "2.0", "id": number,
                               "method": "tools/call", "params": {"name": tool, "arguments": args}})

        with TestClient(app, base_url="http://127.0.0.1:8765") as client:
            initialized = client.post("/mcp", headers=headers, json=init)
            self.assertEqual(initialized.status_code, 200)
            headers["MCP-Protocol-Version"] = initialized.json()["result"]["protocolVersion"]
            listing = client.post("/mcp", headers=headers, json={"jsonrpc": "2.0", "id": 2,
                                  "method": "tools/list", "params": {}})
            catalog = {tool["name"]: tool for tool in listing.json()["result"]["tools"]}
            self.assertTrue({"github_context", "methodology_context"} <= set(catalog))
            self.assertNotIn("project", catalog["methodology_context"]["inputSchema"]["properties"])
            self.assertIn("agents_revision", catalog["github_context"]["inputSchema"]["properties"])
            with patch.object(GitHubReader, "_request", autospec=True, side_effect=upstream), \
                    patch("project_os_bridge.authenticated.installed_context",
                          return_value={"complete": True, "documents": [{"content": "central-fixture-methodology"}]}) as methodology:
                for index, revoke in enumerate((False, True)):
                    slow_tool = "github_context"
                    with self.subTest(tool=slow_tool):
                        publish(grants)
                        entered, release = threading.Event(), threading.Event()
                        def slow_binding(path):
                            if str(path) == grants["alpha"]["config"] and not entered.is_set():
                                entered.set()
                                if not release.wait(15):
                                    raise RuntimeError("Fixture synchronization timeout")
                            return read_project_binding(path)
                        with patch("project_os_bridge.github_operational.read_project_binding",
                                   side_effect=slow_binding), ThreadPoolExecutor(max_workers=2) as executor:
                            alpha = executor.submit(call, client, slow_tool, "alpha", 10 + index * 3)
                            try:
                                self.assertTrue(entered.wait(5))
                                beta = executor.submit(call, client, "github_context", "beta", 11 + index * 3)
                                answer = beta.result(timeout=8)
                                self.assertEqual(answer.status_code, 200)
                                self.assertFalse(answer.json()["result"].get("isError", False))
                                self.assertIn("beta-fixture-issue", answer.text)
                                self.assertNotIn("alpha-fixture-issue", answer.text)
                                self.assertFalse(alpha.done())
                                if revoke:
                                    publish({"beta": grants["beta"]})
                            finally:
                                release.set()
                            answer = alpha.result(timeout=8)
                            self.assertEqual(answer.status_code, 200)
                            self.assertEqual(bool(answer.json()["result"].get("isError", False)), revoke)
                            if revoke:
                                self.assertNotIn("alpha-fixture-issue", answer.text)
                                publish({})
                                still = call(client, "methodology_context", None, 12 + index * 3)
                                self.assertFalse(still.json()["result"].get("isError", False))
                                self.assertIn("central-fixture-methodology", still.text)
                                methodology.assert_called_once_with("implement", [], [], None)
                            else:
                                self.assertIn("alpha-fixture-issue", answer.text)
                                self.assertNotIn("beta-fixture-issue", answer.text)

    def test_candidate_github_context_expires_during_http_read(self):
        jobs = Jobs(self.root, Policy([]))
        reader = GitHubReader(Policy([(SUBJECT, "github_read", "demo")]),
                              {"demo": "example/demo"}, self.root)
        provider = GitHubContext(reader, lambda *grant:
                                 grant == (SUBJECT, "demo", "example/demo"))
        app = build_http_app(self.verifier, jobs, github_provider=provider)
        now = int(time.time())
        expires_at = now + 300
        headers = {"Accept": "application/json, text/event-stream",
                   "Authorization": "Bearer " + self.token({"exp": expires_at})}
        init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": "2025-11-25", "capabilities": {},
                           "clientInfo": {"name": "test", "version": "1"}}}
        call = {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                "params": {"name": "github_context", "arguments": {"project": "demo", "numbers": [1]}}}

        # Move only the handler's clock; JWT verification and the HTTP stack
        # retain their real clocks. No sleeps or real upstream traffic.
        with patch("project_os_bridge.authenticated.time", wraps=time) as clock:
            clock.time.return_value = now

            def fake(endpoint):
                if "/comments?" in endpoint:
                    return {"complete": True, "data": []}
                return {"complete": True, "data": {"number": 1, "title": "expiry-fixture-context", "comments": 0,
                                                    "body": None, "state": "open",
                                                    "repository_url": "https://api.github.com/repos/example/demo",
                                                    "url": "https://api.github.com/repos/example/demo/issues/1"}}

            with patch.object(reader, "_request", side_effect=fake) as request:
                with TestClient(app, base_url="http://127.0.0.1:8765") as client:
                    response = client.post("/mcp", headers=headers, json=init)
                    self.assertEqual(response.status_code, 200)
                    headers["MCP-Protocol-Version"] = response.json()["result"]["protocolVersion"]
                    response = client.post("/mcp", headers=headers, json=call)
                    self.assertEqual(response.status_code, 200)
                    self.assertFalse(response.json()["result"].get("isError", False))
                    self.assertIn("expiry-fixture-context", response.text)
                    self.assertEqual(request.call_count, 2)

                    def expire(endpoint):
                        result = fake(endpoint)
                        # Equality with exp must already be denied.
                        clock.time.return_value = expires_at
                        return result

                    request.reset_mock()
                    request.side_effect = expire
                    response = client.post("/mcp", headers=headers, json=call)
                    self.assertEqual(response.status_code, 200)
                    self.assertTrue(response.json()["result"].get("isError", False))
                    self.assertNotIn("expiry-fixture-context", response.text)
                    request.assert_called_once_with("repos/example/demo/issues/1")
                    self.assertTrue(self.verifier.enabled())
                    self.assertEqual(provider.require(SUBJECT, "demo"), "example/demo")

                    # The same logically expired session cannot start more reads.
                    response = client.post("/mcp", headers=headers, json=call)
                    self.assertTrue(response.json()["result"].get("isError", False))
                    request.assert_called_once_with("repos/example/demo/issues/1")

    def test_operational_context_audit_denies_disclosure_on_failure(self):
        from project_os_bridge.github_operational import GitHubContextAudit, AUDIT_NAME
        jobs = Jobs(self.root, Policy([]))
        reader = GitHubReader(Policy([(SUBJECT, "github_read", "demo")]),
                              {"demo": "example/demo"}, self.root)
        audit = GitHubContextAudit(self.root)
        provider = GitHubContext(reader, lambda *grant: grant == (SUBJECT, "demo", "example/demo"),
                                 audit=audit)
        app = build_http_app(self.verifier, jobs, github_provider=provider)
        headers = {"Accept": "application/json, text/event-stream",
                   "Authorization": "Bearer " + self.token()}
        init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": "2025-11-25", "capabilities": {},
                           "clientInfo": {"name": "test", "version": "1"}}}
        call = {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                "params": {"name": "github_context", "arguments": {"project": "demo", "numbers": [1]}}}
        def fake(endpoint):
            if "/comments?" in endpoint:
                return {"complete": True, "data": []}
            return {"complete": True, "data": {"number": 1, "title": "audit-fixture-content", "comments": 0,
                                               "body": None, "state": "open",
                                               "repository_url": "https://api.github.com/repos/example/demo",
                                               "url": "https://api.github.com/repos/example/demo/issues/1"}}
        with patch.object(reader, "_request", side_effect=fake) as request:
            with TestClient(app, base_url="http://127.0.0.1:8765") as client:
                response = client.post("/mcp", headers=headers, json=init)
                self.assertEqual(response.status_code, 200)
                headers["MCP-Protocol-Version"] = response.json()["result"]["protocolVersion"]
                response = client.post("/mcp", headers=headers, json=call)
                self.assertIn("audit-fixture-content", response.text)
                self.assertEqual(request.call_count, 2)
                records = [json.loads(line) for line in (self.root / AUDIT_NAME).read_text().splitlines()]
                self.assertEqual([r["outcome"] for r in records], ["admitted", "complete"])
                with patch.object(audit, "record", side_effect=OSError("private fixture")):
                    denied = client.post("/mcp", headers=headers, json=call)
                    self.assertTrue(denied.json()["result"].get("isError", False))
                    self.assertNotIn("private fixture", denied.text)
                    self.assertEqual(request.call_count, 2)
                with patch.object(audit, "record", side_effect=[None, OSError("private fixture")]):
                    denied = client.post("/mcp", headers=headers, json=call)
                    self.assertTrue(denied.json()["result"].get("isError", False))
                    self.assertNotIn("audit-fixture-content", denied.text)
                    self.assertNotIn("private fixture", denied.text)
                    self.assertEqual(request.call_count, 4)

    def test_health_reports_install_receipt_without_private_details(self):
        jobs = Jobs(self.root, Policy([(SUBJECT, "read", "disposable")]))
        app = build_http_app(self.verifier, jobs)
        headers = {"Accept": "application/json, text/event-stream",
                   "Authorization": "Bearer " + self.token()}
        init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": "2025-11-25", "capabilities": {},
                           "clientInfo": {"name": "test", "version": "1"}}}
        call = {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                "params": {"name": "health", "arguments": {}}}
        receipt = {"sha": "a" * 40, "wheel_sha256": "b" * 64}
        with TestClient(app, base_url="http://127.0.0.1:8765") as client:
            response = client.post("/mcp", headers=headers, json=init)
            self.assertEqual(response.status_code, 200)
            headers["MCP-Protocol-Version"] = response.json()["result"]["protocolVersion"]
            with patch("project_os_bridge.authenticated.installed_receipt", return_value=receipt):
                result = client.post("/mcp", headers=headers, json=call)
                self.assertEqual(result.status_code, 200)
                self.assertFalse(result.json()["result"].get("isError", False))
                installation = json.loads(result.json()["result"]["content"][0]["text"])["installation"]
                self.assertEqual(installation, {"status": "receipt_observed", **receipt})
            with patch("project_os_bridge.authenticated.installed_receipt",
                       side_effect=PermissionError("/private/fixture")):
                result = client.post("/mcp", headers=headers, json=call)
                self.assertEqual(result.status_code, 200)
                self.assertFalse(result.json()["result"].get("isError", False))
                installation = json.loads(result.json()["result"]["content"][0]["text"])["installation"]
                self.assertEqual(installation, {"status": "unavailable"})
                self.assertNotIn("/private/fixture", result.text)
                self.assertNotIn(receipt["wheel_sha256"], result.text)

    def test_maintenance_http_grant_and_local_revocation(self):
        from project_os_bridge.maintenance import Maintenance, FLAG
        root = self.root / "instance"
        root.mkdir(mode=0o700)
        (root / "service").mkdir(mode=0o700)
        (root / "state").mkdir(mode=0o700)
        maintenance = Maintenance(root, root / "kit")
        for name in (FLAG, "allow-authenticated-probe"):
            (maintenance.state / name).touch(mode=0o600)
        params = {"expected_sha": "a" * 40, "target_sha": "b" * 40,
                  "wheel_sha256": "c" * 64, "ci_run_id": 123, "request_key": "test"}
        headers = {"Accept": "application/json, text/event-stream",
                   "Authorization": "Bearer " + self.token()}
        init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": "2025-11-25", "capabilities": {},
                           "clientInfo": {"name": "test", "version": "1"}}}
        def call(client, name, arguments):
            return client.post("/mcp", headers=headers,
                               json={"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                                     "params": {"name": name, "arguments": arguments}})
        for allowed in (False, True):
            grants = [(SUBJECT, "read", "disposable")]
            if allowed:
                grants.append((SUBJECT, "maintenance", "installation"))
            jobs = Jobs(self.root, Policy(grants))
            app = build_http_app(self.verifier, jobs, maintenance=maintenance)
            with TestClient(app, base_url="http://127.0.0.1:8765") as client:
                response = client.post("/mcp", headers=headers, json=init)
                self.assertEqual(response.status_code, 200)
                headers["MCP-Protocol-Version"] = response.json()["result"]["protocolVersion"]
                with patch.object(maintenance, "submit", return_value={"state": "ACCEPTED"}) as submit, \
                        patch.object(maintenance, "status", return_value={"state": "ACCEPTED"}) as status:
                    for name, arguments in (("maintenance_update", params),
                                            ("maintenance_status", {"request_key": "test"})):
                        response = call(client, name, arguments)
                        self.assertEqual(response.status_code, 200)
                        self.assertEqual(response.json()["result"].get("isError", False), not allowed)
                    self.assertEqual(submit.call_count, int(allowed))
                    self.assertEqual(status.call_count, int(allowed))
                    if allowed:
                        (maintenance.state / FLAG).unlink()
                        denied = call(client, "maintenance_update", params)
                        self.assertTrue(denied.json()["result"].get("isError", False))
                        self.assertEqual(submit.call_count, 1)
                        denied = call(client, "maintenance_rollback",
                                      {k: v for k, v in params.items() if k != "ci_run_id"})
                        self.assertTrue(denied.json()["result"].get("isError", False))
                        self.assertEqual(submit.call_count, 1)

    def test_workspace_candidate_http_materializes_exact_revision(self):
        from project_os_bridge.workspace_jobs import MARKER, RUNTIME
        from project_os_bridge.worker import run_pending
        source = self.root / "synthetic"
        source.mkdir(mode=0o700)
        def git(*args):
            return subprocess.check_output(["git", "-C", str(source), *args]).decode().strip()
        git("init", "-q")
        git("config", "user.name", "Fixture")
        git("config", "user.email", "fixture@example.invalid")
        git("remote", "add", "origin", "https://github.com/example/demo.git")
        for name, value in ((".gitignore", ".project-os/\n"),
                            ("pubspec.yaml", "name: demo\n"), ("pubspec.lock", "packages: {}\n"),
                            ("package.json", '{"name":"demo"}\n'), ("package-lock.json", "{}\n")):
            (source / name).write_text(value)
        git("add", ".")
        git("commit", "-qm", "fixture")
        sha = git("rev-parse", "HEAD")
        (source / "pubspec.yaml").write_text("dirty\n")
        config_dir = source / ".project-os"
        config_dir.mkdir(mode=0o700)
        config = config_dir / "config.json"
        config.touch(mode=0o600)
        config.write_text(json.dumps({"version": 2, "repositories": ["example/demo"],
            "github_context": {"project": "demo", "repository": "example/demo", "repository_id": 1}}))
        state = self.root / "workspace"
        state.mkdir(mode=0o700)
        (state / MARKER).touch(mode=0o600)
        runtime = state / RUNTIME
        runtime.touch(mode=0o600)
        runtime.write_text(json.dumps({"tunnel": "fixture", "tunnel_id": "fixture", "image": None,
            "github_projects": {"demo": {"config": str(config), "repository": "example/demo", "repository_id": 1}}}))
        policy = Policy([(SUBJECT, op, "disposable") for op in ("submit", "read", "cancel")]
                        + [(SUBJECT, op, "demo") for op in
                           ("workspace_prepare", "workspace_materialize", "workspace_change", "flutter-test", "expo-test")])
        jobs = Jobs(state, policy, workflows=("workspace_prepare",))
        app = build_http_app(self.verifier, jobs, workspace_candidate=True)
        headers = {"Accept": "application/json, text/event-stream", "Authorization": "Bearer " + self.token()}
        def call(client, method, params):
            response = client.post("/mcp", headers=headers,
                json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
            self.assertEqual(response.status_code, 200)
            return response.json()["result"]
        def tool(client, name, **arguments):
            return call(client, "tools/call", {"name": name, "arguments": arguments})
        def payload(result):
            self.assertFalse(result.get("isError", False), result)
            return json.loads(result["content"][0]["text"])
        with TestClient(app, base_url="http://127.0.0.1:8765") as client:
            init = call(client, "initialize", {"protocolVersion": "2025-11-25",
                "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}})
            headers["MCP-Protocol-Version"] = init["protocolVersion"]
            tools = {item["name"] for item in call(client, "tools/list", {})["tools"]}
            self.assertIn("submit_workspace_job", tools)
            self.assertNotIn("submit_workspace_execute", tools)
            ids = []
            for profile in ("flutter-test", "expo-test"):
                args = {"project": "demo", "expected_sha": sha, "profile": profile, "request_key": profile}
                first = payload(tool(client, "submit_workspace_job", **args))
                self.assertEqual(first, payload(tool(client, "submit_workspace_job", **args)))
                ids.append(first["job_id"])
            for change in ({"project": "other"}, {"expected_sha": "HEAD"}, {"profile": "flutter-apk-debug"},
                           {"profile": "shell"}, {"profile": "flutter-test", "request_key": "expo-test"}):
                args = {"project": "demo", "expected_sha": sha, "profile": "expo-test", "request_key": "invalid"}
                args.update(change)
                self.assertTrue(tool(client, "submit_workspace_job", **args).get("isError", False))
            edits = [{"path": "note.txt", "before": None, "text": "synthetic saved edit"}]
            args = {"project": "demo", "expected_sha": sha, "profile": "expo-test",
                    "request_key": "saved", "changes": edits}
            edited = payload(tool(client, "submit_workspace_job", **args))["job_id"]
            self.assertEqual(edited, payload(tool(client, "submit_workspace_job", **args))["job_id"])
            with jobs.transaction() as conn:
                self.assertEqual(conn.execute("SELECT count(*) FROM jobs").fetchone()[0], 3)
            run_pending(jobs)
            edited_evidence = payload(tool(client, "get_job_evidence", job_id=edited))
            self.assertEqual(edited_evidence["state"], "SUCCEEDED")
            self.assertEqual(edited_evidence["result"]["changes"][0]["path"], "note.txt")
            self.assertEqual((state / ("workspace-" + edited) / "note.txt").read_text(), "synthetic saved edit")
            self.assertNotIn("synthetic saved edit", json.dumps(edited_evidence))
            diff = payload(tool(client, "workspace_changes", job_id=edited))
            self.assertIn("+synthetic saved edit", diff["diff"])
            self.assertEqual(diff["workspace_sha256"], edited_evidence["result"]["workspace_sha256"])
            self.assertNotIn(str(self.root), json.dumps(diff))
            self.assertTrue(tool(client, "workspace_changes", job_id=ids[0]).get("isError", False))
            for job in ids:
                evidence = payload(tool(client, "get_job_evidence", job_id=job))
                self.assertEqual(evidence["state"], "SUCCEEDED")
                self.assertEqual(evidence["result"]["head"], sha)
                self.assertTrue(evidence["result"]["workspace_materialized"])
                self.assertFalse(evidence["result"]["execution_available"])
                self.assertNotIn(str(self.root), json.dumps(evidence))
                self.assertEqual((state / ("workspace-" + job) / "pubspec.yaml").read_text(), "name: demo\n")
            self.assertEqual((source / "pubspec.yaml").read_text(), "dirty\n")
            # Removing the exact mapping denies further submission and disclosure.
            data = json.loads(runtime.read_text())
            data["github_projects"] = {}
            runtime.write_text(json.dumps(data))
            self.assertTrue(tool(client, "get_job_evidence", job_id=ids[0]).get("isError", False))
            self.assertTrue(tool(client, "workspace_changes", job_id=edited).get("isError", False))
            self.assertTrue(tool(client, "get_job_status", job_id=ids[0]).get("isError", False))
            self.assertTrue(tool(client, "submit_workspace_job", project="demo", expected_sha=sha,
                                 profile="expo-test", request_key="revoked").get("isError", False))
            with jobs.transaction() as conn:
                self.assertEqual(conn.execute("SELECT count(*) FROM jobs").fetchone()[0], 3)
            (state / MARKER).unlink()
            self.assertTrue(tool(client, "cancel_job", job_id=ids[0]).get("isError", False))

    def test_supervised_preparation_grants_and_legacy_resource_isolation(self):
        from project_os_bridge.core import now
        from project_os_bridge.workspace_jobs import (SUPERVISED_GRANTS, load_supervised_workspace_policy)
        from project_os_bridge.worker import run_pending
        instance = self.root / "instance"
        instance.mkdir(mode=0o700)
        state, service, source = (instance / name for name in ("state", "service", "source"))
        for folder in (state, service, source):
            folder.mkdir(mode=0o700)
        (state / "allow-authenticated-probe").touch(mode=0o600)
        def git(*args):
            return subprocess.check_output(["git", "-C", str(source), *args]).decode().strip()
        git("init", "-q")
        git("config", "user.name", "Fixture")
        git("config", "user.email", "fixture@example.invalid")
        git("remote", "add", "origin", "https://github.com/example/demo.git")
        for name, value in ((".gitignore", ".project-os/\n"), ("package.json", '{"name":"demo"}\n'),
                            ("package-lock.json", "{}\n"), ("note.txt", "committed\n")):
            (source / name).write_text(value)
        git("add", ".")
        git("commit", "-qm", "fixture")
        sha = git("rev-parse", "HEAD")
        (source / "note.txt").write_text("dirty\n")
        config = source / ".project-os" / "config.json"
        config.parent.mkdir(mode=0o700)
        config.touch(mode=0o600)
        config.write_text(json.dumps({"version": 2, "repositories": ["example/demo"],
            "github_context": {"project": "demo", "repository": "example/demo", "repository_id": 1}}))
        runtime = service / "runtime.json"
        runtime.touch(mode=0o600)
        runtime.write_text(json.dumps({"tunnel": "fixture", "tunnel_id": "fixture", "image": None,
            "github_projects": {"demo": {"config": str(config), "repository": "example/demo", "repository_id": 1}}}))
        verifier = Verifier(ISSUER, RESOURCE, SUBJECT, state, jwks=self.jwks)
        base = [(SUBJECT, op, "disposable") for op in ("submit", "read", "cancel")]
        self.assertFalse(load_supervised_workspace_policy(verifier, base, supervised=True, multi=True).available())
        flag = state / SUPERVISED_GRANTS
        flag.touch(mode=0o600)
        original = ["workspace_prepare", "workspace_materialize", "workspace_git_read", "workspace_context",
                    "workspace_dirty_context", "expo-test"]
        flag.write_text(json.dumps({"demo": original}))
        with self.assertRaises(PermissionError):
            load_supervised_workspace_policy(verifier, base, supervised=False, multi=True)
        policy = load_supervised_workspace_policy(verifier, base, supervised=True, multi=True)
        jobs = Jobs(state, policy, workflows=("probe_check", "workspace_prepare", "workspace_execute"))
        app = build_http_app(verifier, jobs, workspace_candidate=True)
        headers = {"Accept": "application/json, text/event-stream", "Authorization": "Bearer " + self.token()}
        with TestClient(app, base_url="http://127.0.0.1:8765") as client:
            def call(method, params):
                response = client.post("/mcp", headers=headers,
                    json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
                self.assertEqual(response.status_code, 200)
                return response.json()["result"]
            init = call("initialize", {"protocolVersion": "2025-11-25", "capabilities": {},
                                       "clientInfo": {"name": "test", "version": "1"}})
            headers["MCP-Protocol-Version"] = init["protocolVersion"]
            def tool(name, **args):
                return call("tools/call", {"name": name, "arguments": args})
            def payload(result):
                self.assertFalse(result.get("isError", False), result)
                return json.loads(result["content"][0]["text"])
            names = {item["name"] for item in call("tools/list", {})["tools"]}
            self.assertIn("submit_workspace_job", names)
            self.assertIn("workspace_context", names)
            self.assertIn("workspace_git_status", names)
            self.assertIn("submit_workspace_execute", names)
            args = dict(project="demo", expected_sha=sha, profile="expo-test")
            status_args = dict(project="demo", expected_sha=sha)
            self.assertTrue(payload(tool("workspace_git_status", **status_args))["sha_present"])
            self.assertTrue(payload(tool("workspace_git_status", **{**status_args, "project": "DEMO"}))["sha_present"])
            self.assertFalse(payload(tool("workspace_git_status", project="demo", expected_sha="0" * 40))["sha_present"])
            flag.write_text(json.dumps({"demo": [op for op in original if op != "workspace_git_read"]}))
            self.assertTrue(tool("workspace_git_status", **status_args).get("isError", False))
            flag.write_text(json.dumps({"demo": original}))
            context = payload(tool("workspace_context", **args, paths=["note.txt"]))
            self.assertEqual(context["files"][0]["text"], "committed\n")
            self.assertEqual(context, payload(tool("workspace_context", **{**args, "project": "DEMO"}, paths=["note.txt"])))
            self.assertNotIn("diff", context)
            selected = payload(tool("workspace_context", **args, paths=["note.txt"], include_dirty=True))
            self.assertIn("+dirty\n", selected["diff"])
            self.assertTrue(selected["files"][0]["dirty"])
            flag.write_text(json.dumps({"demo": [op for op in original if op != "workspace_dirty_context"]}))
            self.assertTrue(tool("workspace_context", **args, paths=["note.txt"], include_dirty=True).get("isError", False))
            self.assertEqual(payload(tool("workspace_context", **args, paths=["note.txt"]))["source"], "committed")
            flag.write_text(json.dumps({"demo": original}))
            self.assertTrue(tool("workspace_context", **args, paths=[".env"]).get("isError", False))
            probe = payload(tool("submit_probe_job", request_key="same"))["job_id"]
            job = payload(tool("submit_workspace_job", **args, request_key="same"))["job_id"]
            self.assertNotEqual(probe, job)
            run_pending(jobs)
            self.assertEqual(payload(tool("get_job_evidence", job_id=job))["state"], "SUCCEEDED")
            legacy = Jobs(state, Policy(base))
            with self.assertRaises(PermissionError):
                legacy.evidence(SUBJECT, job)
            flag.write_text(json.dumps({"demo": original + ["workspace_change"]}))
            expanded = payload(tool("submit_workspace_job", **args, request_key="new-grant",
                                changes=[{"path": "note2.txt", "before": None, "text": "synthetic"}]))["job_id"]
            run_pending(jobs)
            self.assertEqual(payload(tool("get_job_evidence", job_id=expanded))["state"], "SUCCEEDED")
            # A live alias retarget cannot reuse an existing operation grant.
            original_runtime = runtime.read_text()
            changed_runtime = json.loads(original_runtime)
            changed_runtime["github_projects"]["demo"]["repository_id"] = 2
            runtime.write_text(json.dumps(changed_runtime))
            self.assertTrue(tool("workspace_context", **args, paths=["note.txt"]).get("isError", False))
            self.assertTrue(tool("get_job_evidence", job_id=job).get("isError", False))
            runtime.write_text(original_runtime)
            # A is running when B is admitted. A's terminal uncertain effect
            # fences dispatch before the worker can notice revocation of B.
            active = payload(tool("submit_workspace_job", **args, request_key="uncertain-a"))["job_id"]
            claimed = jobs.claim()
            self.assertEqual(claimed["id"], active)
            self.assertEqual(payload(tool("cancel_job", job_id=active)), {"cancelled": False})
            context_id = "c" * 64
            with jobs.transaction() as conn:
                conn.execute("UPDATE jobs SET workflow='workspace_execute' WHERE id=?", (active,))
                conn.execute("INSERT INTO fixture_effects(job_id,token,context_id) VALUES(?,?,?)",
                             (active, "frozen-token", context_id))
                stamp = now()
            waiting = payload(tool("submit_workspace_job", **args, request_key="fenced-b"))["job_id"]
            with jobs.transaction() as conn:
                other = "8" * 32
                conn.execute("INSERT INTO jobs VALUES(?,?,?,?,?,?,?,?,?)",
                             (other, "different-owner", "workspace", "workspace_prepare", "other",
                              "QUEUED", None, stamp, stamp))
            flag.unlink()
            self.assertTrue(tool("cancel_job", job_id=active).get("isError", False))
            jobs.finish(active, "FAILED", {"reason": "cleanup_unconfirmed"})
            self.assertIsNone(jobs.claim())
            self.assertTrue(tool("get_job_evidence", job_id=waiting).get("isError", False))
            self.assertTrue(tool("cancel_job", job_id=other).get("isError", False))
            self.assertTrue(tool("cancel_job", job_id=active).get("isError", False))
            self.assertEqual(payload(tool("cancel_job", job_id=waiting)), {"cancelled": True})
            self.assertEqual(payload(tool("cancel_job", job_id=waiting)), {"cancelled": False})
            self.assertTrue(tool("get_job_status", job_id=waiting).get("isError", False))
            self.assertFalse(flag.exists())
            self.assertEqual([row["job_id"] for row in jobs.pending_effects()], [active])
            self.assertIsNone(jobs.claim())
            from project_os_bridge.reconcile import reconcile
            reconcile(jobs, active, quiescent=True)
            run_pending(jobs)
            with jobs.transaction() as conn:
                events = [row[0] for row in conn.execute(
                    "SELECT state FROM events WHERE job_id=? ORDER BY id", (waiting,))]
                self.assertEqual(events, ["QUEUED", "CANCELLED"])
            flag.touch(mode=0o600)
            flag.write_text(json.dumps({"demo": original}))
            revoked = payload(tool("submit_workspace_job", **args, request_key="revoked"))["job_id"]
            flag.unlink()
            run_pending(jobs)
            self.assertTrue(tool("get_job_evidence", job_id=job).get("isError", False))
            self.assertTrue(tool("workspace_context", **args, paths=["note.txt"]).get("isError", False))
            self.assertEqual(payload(tool("get_job_status", job_id=probe))["state"], "SUCCEEDED")
            flag.touch(mode=0o600)
            flag.write_text(json.dumps({"demo": original}))
            self.assertEqual(payload(tool("get_job_evidence", job_id=revoked))["state"], "BLOCKED")
            self.assertEqual((source / "note.txt").read_text(), "dirty\n")

    def test_list_jobs_http_filters_projects_and_preserves_isolation(self):
        from project_os_bridge.workspace_jobs import SUPERVISED_GRANTS, load_supervised_workspace_policy
        from test_infisical import write_private

        state, service = (self.root / name for name in ("state", "service"))
        for directory in (state, service):
            directory.mkdir(mode=0o700)
        (state / self.flag.name).touch(mode=0o600)
        alpha_entry, alpha_sha = self.checkout_fixture("alpha", 101)
        beta_entry, beta_sha = self.checkout_fixture("beta", 202)
        runtime = service / "runtime.json"
        registry = {"tunnel": "fixture", "tunnel_id": "fixture", "image": None,
                    "github_projects": {"alpha": alpha_entry, "beta": beta_entry}}
        write_private(runtime, registry)
        grants = state / SUPERVISED_GRANTS
        ops = ["workspace_prepare", "workspace_materialize", "expo-test"]
        write_private(grants, {"alpha": ops, "beta": ops})
        verifier = Verifier(ISSUER, RESOURCE, SUBJECT, state, jwks=self.jwks)
        policy = load_supervised_workspace_policy(verifier, [], supervised=True, multi=True)
        jobs = Jobs(state, policy, workflows=("probe_check", "workspace_prepare", "workspace_execute"))
        app = build_http_app(verifier, jobs, workspace_candidate=True)
        headers = {"Accept": "application/json, text/event-stream", "Authorization": "Bearer " + self.token()}

        with TestClient(app, base_url="http://127.0.0.1:8765") as client:
            def call(method, params):
                response = client.post("/mcp", headers=headers,
                    json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
                self.assertEqual(response.status_code, 200)
                return response.json()["result"]

            init = call("initialize", {"protocolVersion": "2025-11-25", "capabilities": {},
                                       "clientInfo": {"name": "test", "version": "1"}})
            headers["MCP-Protocol-Version"] = init["protocolVersion"]

            def tool(name, *, denied=False, **args):
                result = call("tools/call", {"name": name, "arguments": args})
                self.assertEqual(bool(result.get("isError")), denied, result)
                if not denied:
                    return json.loads(result["content"][0]["text"])

            def enqueue(project, sha, day):
                with patch("project_os_bridge.core.now", return_value=f"2026-01-0{day}T00:00:00+00:00"):
                    return tool("submit_workspace_job", project=project, expected_sha=sha,
                                profile="expo-test", request_key=f"fixture-{day}")["job_id"]

            def listed(page):
                return [(row["id"], row["project"]) for row in page["jobs"]]

            alpha_old = (enqueue("alpha", alpha_sha, 1), "alpha")
            beta = (enqueue("beta", beta_sha, 2), "beta")
            alpha_new = (enqueue("alpha", alpha_sha, 3), "alpha")

            # The other project's Job falls between the two filtered pages.
            first = tool("list_jobs", project="alpha", resource="workspace", limit=1)
            self.assertEqual(listed(first), [alpha_new])
            folded = tool("list_jobs", project="AlPhA", resource="workspace", limit=1)
            self.assertEqual(listed(folded), [alpha_new])
            self.assertEqual(folded["next_cursor"], first["next_cursor"])
            self.assertTrue(first["next_cursor"])
            second = tool("list_jobs", project="alpha", resource="workspace", limit=1,
                          cursor=first["next_cursor"])
            self.assertEqual(listed(second), [alpha_old])
            self.assertIsNone(second["next_cursor"])
            beta_page = tool("list_jobs", project="beta", resource="workspace", limit=1)
            self.assertEqual(listed(beta_page), [beta])
            folded = tool("list_jobs", project="BETA", resource="workspace", limit=1)
            self.assertEqual(listed(folded), [beta])
            self.assertIsNone(folded["next_cursor"])
            self.assertIsNone(beta_page["next_cursor"])
            self.assertEqual(listed(tool("list_jobs")), [alpha_new, beta, alpha_old])
            tool("list_jobs", project="unknown", resource="workspace", denied=True)

            # A registered alias can lose its grant while its Jobs still exist.
            write_private(grants, {"alpha": ops})
            self.assertEqual(listed(tool("list_jobs", project="BETA")), [])
            self.assertEqual(listed(tool("list_jobs")), [alpha_new, alpha_old])
            write_private(runtime, {**registry, "github_projects": {"alpha": alpha_entry}})
            tool("list_jobs", project="beta", resource="workspace", denied=True)
            self.assertEqual(listed(tool("list_jobs")), [alpha_new, alpha_old])

    def test_remote_wsl_uses_oauth_exact_plan_and_no_replay(self):
        from project_os_bridge.diagnostics import Diagnostics
        from project_os_bridge.github_operational import MultiProjectContext
        from project_os_bridge.remote_wsl import MANIFEST, SCRIPT
        from test_remote_wsl import RECIPIENT, setup_policy

        state = self.root / "state"
        state.mkdir(mode=0o700)
        verifier = Verifier(ISSUER, RESOURCE, SUBJECT, state, jwks=self.jwks)
        _, _, _, jobs = setup_policy(self.root, SUBJECT, verifier)
        app = build_http_app(verifier, jobs, workspace_candidate=True,
                             diagnostics=Diagnostics(verifier, self.root),
                             github_provider=MultiProjectContext(verifier))
        headers = {"Accept": "application/json, text/event-stream", "Authorization": "Bearer " + self.token()}
        with TestClient(app, base_url="http://127.0.0.1:8765") as client:
            def call(method, params):
                response = client.post("/mcp", headers=headers,
                    json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
                self.assertEqual(response.status_code, 200)
                self.assertNotIn(RECIPIENT, response.text)
                self.assertNotIn(str(self.root), response.text)
                return response.json()["result"]

            def tool(name, **args):
                return call("tools/call", {"name": name, "arguments": args})

            def result(reply):
                self.assertFalse(reply.get("isError"), reply)
                return json.loads(reply["content"][0]["text"])

            protocol = call("initialize", {"protocolVersion": "2025-11-25", "capabilities": {},
                                           "clientInfo": {"name": "test", "version": "1"}})
            headers["MCP-Protocol-Version"] = protocol["protocolVersion"]
            self.assertTrue(tool("preview_remote_wsl", project="unknown", request_key="mcp").get("isError"))
            self.assertFalse(tool("preview_remote_wsl", project="other", request_key="other").get("isError"))
            catalog = {item["name"]: item for item in call("tools/list", {})["tools"]}
            self.assertTrue(catalog["preview_remote_wsl"]["annotations"]["readOnlyHint"])
            self.assertTrue(catalog["remote_wsl_status"]["annotations"]["readOnlyHint"])
            self.assertFalse(catalog["submit_remote_wsl"]["annotations"]["readOnlyHint"])
            self.assertTrue(tool("preview_remote_wsl", project="demo", request_key="denied",
                                 enroll_infisical=True).get("isError"))
            approval = result(tool("preview_remote_wsl", project="demo", request_key="mcp"))
            args = {key: approval[key] for key in ("project", "script", "script_sha256", "operation_sha256")}
            args["request_key"] = "mcp"
            self.assertEqual(args["script"], SCRIPT)
            self.assertTrue(tool("submit_remote_wsl", **(args | {"script": "shell"})).get("isError"))
            self.assertTrue(tool("submit_remote_wsl", **(args | {"operation_sha256": "0" * 64})).get("isError"))
            self.assertTrue(tool("submit_remote_wsl", **(args | {"command": "uname"})).get("isError"))
            self.assertTrue(tool("submit_remote_wsl", **(args | {"enroll_infisical": True})).get("isError"))
            self.assertTrue(tool("submit_remote_wsl", **(args | {"grants_after": ["infisical_enroll"]})).get("isError"))
            first = result(tool("submit_remote_wsl", **args))
            self.assertEqual(result(tool("submit_remote_wsl", **args)), first)
            self.assertEqual(result(tool("get_job_status", job_id=first["job_id"]))["state"], "QUEUED")
            self.assertEqual(result(tool("cancel_job", job_id=first["job_id"])), {"cancelled": True})
            continuation = result(tool("preview_remote_wsl", project="demo", request_key="continue",
                                       continue_from=first["job_id"]))
            args = {key: continuation[key] for key in
                    ("project", "script", "script_sha256", "operation_sha256", "continue_from")}
            args["request_key"] = "continue"
            self.assertTrue(tool("submit_remote_wsl", **args).get("isError"))
            from contextlib import nullcontext
            with patch("project_os_bridge.lifecycle.exclusive_lifecycle", nullcontext):
                observed = result(tool("reconcile_remote_wsl", job_id=first["job_id"]))
            self.assertTrue(observed["continuation_available"])
            second = result(tool("submit_remote_wsl", **args))
            self.assertNotEqual(second["job_id"], first["job_id"])
            self.assertEqual(result(tool("submit_remote_wsl", **args)), second)
            (state / MANIFEST).unlink()
            self.assertTrue(tool("get_job_evidence", job_id=first["job_id"]).get("isError"))
            self.assertTrue(tool("submit_remote_wsl", **args).get("isError"))

    def test_instance_administration_with_empty_registry_and_no_workspace_grants(self):
        from project_os_bridge.diagnostics import Diagnostics
        from project_os_bridge.github_operational import MultiProjectContext
        from project_os_bridge.infisical import BINDINGS, ENROLLMENT, FOLDERS, SECRETS, InfisicalClient
        from project_os_bridge.maintenance import FLAG, Maintenance, request
        from project_os_bridge.notifications import NotificationSender, maintenance_event, receipt_key
        from project_os_bridge.remote_wsl import MANIFEST, WORKFLOW
        from project_os_bridge.workspace_jobs import (SUPERVISED_EXECUTION, SUPERVISED_GRANTS,
            load_supervised_workspace_policy, load_supervised_workspace_backend)
        from project_os_bridge.wsl_enrollment_v1 import SOURCE_SHA256
        from test_infisical import BEARER, BOOTSTRAP, PRIVATE, PRIVATE_KEY, ORG, PROJECT, Cloud, write_private

        state, service = self.root / "state", self.root / "service"
        maintenance = Maintenance(self.root, self.root)
        identities = state / "infisical-identities"
        for directory in (state, service, maintenance.store, identities):
            directory.mkdir(mode=0o700)
        for name in (FLAG, self.flag.name):
            (state / name).touch(mode=0o600)
        write_private(service / "runtime.json", {"tunnel": "fixture", "tunnel_id": "fixture", "image": None,
                                                  "github_projects": {}})
        target = {"project_id": PROJECT, "environment": "dev", "path": "/test"}
        manifest = {"script_sha256": SOURCE_SHA256, "projects": {}, "infisical_read": target}
        write_private(state / MANIFEST, manifest)
        write_private(state / BINDINGS, {ENROLLMENT: {"region": "eu", "organization_id": ORG,
            "organization_slug": "synthetic", "environment": "dev", "creator": "creator",
            "reader": "reader", "private_path": "/test"}})
        write_private(identities / "reader.json", {"clientId": "reader", "clientSecret": BOOTSTRAP})

        recipient = "operator@example.test"
        mail = {"api_key": "re_synthetic_fixture", "from": "sender@example.test",
                "recipients": {recipient: ["installation"]}, "enabled_since": "2026-01-01T00:00:00+00:00"}
        write_private(state / "resend.json", mail)
        ident = "a" * 64
        record = {"request": request("update", "b" * 40, "c" * 40, "d" * 64, 10, ident),
                  "state": "SUCCEEDED", "stage": "complete", "flags": [],
                  "previous": {"sha": "b" * 40, "wheel_sha256": "e" * 64},
                  "updated_at": "2026-01-02T00:00:00+00:00"}
        write_private(maintenance.active, record)

        verifier = Verifier(ISSUER, RESOURCE, SUBJECT, state, jwks=self.jwks)
        grants = [(SUBJECT, "maintenance", "installation")]
        with patch("project_os_bridge.diagnostics.bounded_text", return_value="microsoft-wsl2"), \
             patch("project_os_bridge.workspace_jobs.os", wraps=os) as host_os:
            host_os.getuid.return_value = 1000
            policy = load_supervised_workspace_policy(verifier, grants, supervised=True, multi=True)
        self.assertEqual(policy.current(), {})
        self.assertFalse(policy.available())
        self.assertFalse((state / SUPERVISED_GRANTS).exists())
        write_private(state / SUPERVISED_EXECUTION, {"$toolchains": {"codex-implement": {"PATH": "/usr/bin:/bin"}}})
        self.assertIsNone(load_supervised_workspace_backend(policy))
        jobs = Jobs(state, policy, workflows=("probe_check", "workspace_prepare", "workspace_execute", WORKFLOW))
        sender = NotificationSender(jobs, SUBJECT, lambda: True)
        sender.schema()
        item = maintenance_event(record)
        with jobs.transaction() as conn:
            conn.execute("INSERT INTO notification_receipts VALUES(?,?, 'ACCEPTED',1,1,1,?,?,0)",
                         (receipt_key(item["identity"], recipient), "payload", "provider-id-fixture", "credential"))

        cloud = Cloud()
        env_id = "50000000-0000-4000-8000-000000000000"
        cloud.project["environments"][0]["id"] = env_id

        project_catalog = [cloud.project]
        def provider(req):
            if req.url.path == "/api/v1/projects" and req.method == "GET":
                self.assertEqual(dict(req.url.params), {"type": "secret-manager", "includeRoles": "false"})
                self.assertEqual(req.headers["Authorization"], "Bearer " + BEARER)
                cloud.calls.append(("GET", req.url.path, dict(req.url.params), None))
                return httpx.Response(200, json={"projects": project_catalog, "totalCount": len(project_catalog)})
            if req.url.path == FOLDERS:
                return httpx.Response(200, json={"folders": [{"name": "test", "envId": env_id,
                    "id": "60000000-0000-4000-8000-000000000000", "parentId": "70000000-0000-4000-8000-000000000000"}]})
            return cloud.handle(req)

        app = build_http_app(verifier, jobs, workspace_candidate=True, maintenance=maintenance,
                             diagnostics=Diagnostics(verifier, self.root), github_provider=MultiProjectContext(verifier))
        headers = {"Accept": "application/json, text/event-stream", "Authorization": "Bearer " + self.token()}
        with TestClient(app, base_url="http://127.0.0.1:8765") as client, patch(
                "project_os_bridge.remote_wsl.InfisicalClient", side_effect=lambda *args: InfisicalClient(
                    *args, transport=httpx.MockTransport(provider))):
            def call(method, params):
                response = client.post("/mcp", headers=headers, json={"jsonrpc": "2.0", "id": 1,
                    "method": method, "params": params})
                self.assertEqual(response.status_code, 200)
                discovery = params.get("name") == "infisical_resource_status" and "project_name" in params.get("arguments", {})
                for private in (recipient, mail["from"], mail["api_key"], "provider-id-fixture", str(self.root),
                                BEARER, BOOTSTRAP, PRIVATE, PRIVATE_KEY) + (() if discovery else (PROJECT,)):
                    self.assertNotIn(private, response.text)
                return response.json()["result"]

            def tool(name, *, denied=False, **arguments):
                reply = call("tools/call", {"name": name, "arguments": arguments})
                self.assertEqual(bool(reply.get("isError")), denied, reply)
                return json.loads(reply["content"][0]["text"]) if not denied else None

            protocol = call("initialize", {"protocolVersion": "2025-11-25", "capabilities": {},
                                           "clientInfo": {"name": "test", "version": "1"}})
            headers["MCP-Protocol-Version"] = protocol["protocolVersion"]
            health = tool("health")
            self.assertTrue(health["remote_wsl_registered"] and health["remote_wsl_authorized"])
            self.assertFalse(health["workspace_prepare_available"] or health["repository_access"])
            global_status = tool("remote_wsl_status")
            self.assertEqual(global_status["scope"], "installation")
            with patch("shutil.which", return_value="/usr/bin/codex"), patch(
                    "project_os_bridge.codex_provider.provider_catalog",
                    return_value=({"capacity": "available", "models": [], "windows": None, "model_windows": None}, True)) as catalog:
                self.assertEqual(tool("codex_capabilities")["capacity"], "available")
                self.assertEqual(catalog.call_args.args[1], Path("/"))
                tool("codex_capabilities", expected_sha="a" * 40, denied=True)
                tool("codex_capabilities", project="unknown", expected_sha="a" * 40, denied=True)
                self.assertEqual(catalog.call_count, 1)
            with patch("project_os_bridge.authenticated.installed_context", side_effect=[{"complete": True}, ValueError("METHODOLOGY_VERSION_MISMATCH")]) as context:
                self.assertTrue(tool("methodology_context", workflow="implement", skills=[], templates=[])["complete"])
                context.assert_called_once_with("implement", [], [], None)
                tool("methodology_context", workflow="implement", skills=[], templates=[],
                     expected_revision="b" * 40, denied=True)
            for integration in ("infisical", "resend"):
                self.assertEqual(global_status[integration], {"configured": True, "available": True,
                    "authenticated": "not_checked", "authorized": "resource_required"})
            tool("remote_wsl_status", project="unknown", denied=True)
            tool("remote_wsl_status", job_id=ident, denied=True)
            tool("infisical_resource_status", **(target | {"path": "/other"}), denied=True)
            self.assertEqual(cloud.calls, [])
            tool("infisical_resource_status", project_id=PROJECT, environment="dev", denied=True)
            tool("infisical_resource_status", project_id=PROJECT, path="/test", denied=True)
            tool("infisical_resource_status", project_id="invalid", denied=True)
            self.assertEqual(cloud.calls, [])
            # No manifest target, GitHub registration, environment or folder is needed for metadata.
            write_private(state / MANIFEST, {"script_sha256": SOURCE_SHA256, "projects": {}})
            saved = cloud.project.pop("environments")
            self.assertEqual(tool("infisical_resource_status", project_id=PROJECT)["authorized"], "verified")
            self.assertEqual([call[1] for call in cloud.calls],
                             ["/api/v1/auth/universal-auth/login", "/api/v1/projects/" + PROJECT])
            cloud.project["environments"] = saved
            cloud.calls.clear()
            tool("infisical_resource_status", project_id=PROJECT, project_name="sandbox-qa", denied=True)
            tool("infisical_resource_status", project_name="sandbox-qa", environment="dev", path="/test", denied=True)
            self.assertEqual(cloud.calls, [])
            project_catalog.append({**cloud.project, "id": "90000000-0000-4000-8000-000000000000", "slug": "unrelated", "name": "Unrelated"})
            found = tool("infisical_resource_status", project_name=cloud.project["slug"])
            self.assertEqual(found, {"configured": True, "available": True, "authenticated": "verified",
                                     "authorized": "verified", "project_id": PROJECT})
            self.assertEqual([call[1] for call in cloud.calls],
                             ["/api/v1/auth/universal-auth/login", "/api/v1/projects", "/api/v1/projects/" + PROJECT])
            self.assertEqual(tool("infisical_resource_status", project_name=cloud.project["name"]), found)
            missing = tool("infisical_resource_status", project_name="absent")
            self.assertEqual(missing["reason"], "INFISICAL_NOT_FOUND")
            self.assertNotIn("project_id", missing)
            project_catalog[1]["name"] = cloud.project["name"]
            ambiguous = tool("infisical_resource_status", project_name=cloud.project["name"])
            self.assertEqual(ambiguous["reason"], "INFISICAL_PROJECT_MISMATCH")
            self.assertNotIn("project_id", ambiguous)
            project_catalog.pop()
            # A stale list result must not authorize a renamed project.
            project_catalog[0] = {**cloud.project, "name": "Old name", "slug": "old-slug"}
            renamed = tool("infisical_resource_status", project_name="old-slug")
            self.assertEqual(renamed["reason"], "INFISICAL_PROJECT_MISMATCH")
            self.assertNotIn("project_id", renamed)
            project_catalog[0] = cloud.project
            cloud.project_code = 403
            blocked_discovery = tool("infisical_resource_status", project_name=cloud.project["name"])
            self.assertEqual(blocked_discovery["authorized"], "denied")
            self.assertNotIn("project_id", blocked_discovery)
            cloud.calls.clear()
            cloud.project_code = 403
            denied_project = tool("infisical_resource_status", project_id=PROJECT)
            self.assertEqual((denied_project["authenticated"], denied_project["authorized"]), ("verified", "denied"))
            cloud.project_code = 200
            # A legacy manifest folder target is not an effective read grant.
            write_private(state / MANIFEST, manifest)
            tool("infisical_resource_status", **target, denied=True)
            self.assertFalse(any(call[1] == SECRETS for call in cloud.calls))
            self.assertEqual(tool("resend_installation_status", request_id=ident)["receipt_states"], ["accepted"])
            tool("resend_installation_status", request_id="f" * 64, denied=True)
            mail["scope_since"] = {recipient: {"installation": "2026-01-03T00:00:00+00:00"}}
            write_private(state / "resend.json", mail)
            self.assertEqual(tool("resend_installation_status", request_id=ident)["receipt_states"], ["absent"])
            write_private(state / "resend.json", {**mail, "recipients": {recipient: ["elsewhere"]}, "scope_since": {}})
            tool("resend_installation_status", request_id=ident, denied=True)
            write_private(state / "resend.json", mail)
            (state / FLAG).unlink()
            tool("resend_installation_status", request_id=ident, denied=True)
            write_private(state / MANIFEST, {"script_sha256": SOURCE_SHA256, "projects": {}})
            tool("infisical_resource_status", **target, denied=True)
            self.assertTrue(tool("remote_wsl_status")["authorized"])
            original_policy = json.loads((state / BINDINGS).read_text())
            # A newly bound resource with no live READ grant must not be discoverable.
            from test_infisical import config
            write_private(state / BINDINGS, {**original_policy, "revoked": config()})
            tool("infisical_resource_status", project_name=cloud.project["name"], denied=True)
            write_private(state / BINDINGS, {})
            tool("infisical_resource_status", project_id=PROJECT, denied=True)
            tool("infisical_resource_status", project_name=cloud.project["name"], denied=True)
            write_private(state / BINDINGS, original_policy)
            def revoke_during_catalog(*args):
                (state / MANIFEST).unlink()
                return {"capacity": "available"}, True

            with patch("shutil.which", return_value="/usr/bin/codex"), patch(
                    "project_os_bridge.codex_provider.provider_catalog", side_effect=revoke_during_catalog):
                tool("codex_capabilities", denied=True)
            self.assertEqual(jobs.pending_effects(), [])
            with jobs.transaction() as conn:
                blocked = conn.execute("SELECT count(*) FROM jobs WHERE workflow='codex_capabilities' AND state='BLOCKED'").fetchone()[0]
            self.assertEqual(blocked, 1)
            self.assertFalse(tool("health")["remote_wsl_authorized"])
            tool("remote_wsl_status", denied=True)
            tool("codex_capabilities", denied=True)

    def test_infisical_mcp_uses_independent_live_grants_and_never_returns_values(self):
        from project_os_bridge.infisical import BINDINGS, CREATE, ENROLL, ENROLLMENT, READ, USE, WRITE, InfisicalClient
        from project_os_bridge.workspace_jobs import (SUPERVISED_EXECUTION, SUPERVISED_GRANTS,
            direct_operation, execution_snapshot, load_supervised_workspace_policy)
        from test_infisical import (EnrollmentCloud, NEW, PRIVATE, PUBLIC_KEY,
                                    config, enroll, enrollment_policy, write_private)

        state, service = (self.root / name for name in ("state", "service"))
        for directory in (state, service):
            directory.mkdir(mode=0o700)
        (state / "allow-authenticated-probe").touch(mode=0o600)
        write_private(service / "runtime.json", {
            "tunnel": "fixture", "tunnel_id": "fixture", "image": None,
            "github_projects": {"demo": self.checkout_fixture("demo", 1)[0],
                                "second": self.checkout_fixture("second", 2)[0]}})
        binding = config()
        binding["profiles"]["expo-apk-qa"] = []
        del binding["project_id"]
        pilot = {**binding, "new_project": NEW, "creator": "creator", "repository_id": 1}
        enroll(state, pilot)
        write_private(state / BINDINGS, {"demo": pilot, ENROLLMENT: enrollment_policy()})
        flag = state / SUPERVISED_GRANTS
        grants = [READ, ENROLL, USE, WRITE, "expo-apk-debug", "expo-apk-qa"]
        second = [READ, ENROLL, CREATE, USE, "workspace_prepare", "workspace_materialize",
                  "workspace_execute", "flutter-test", "expo-test"]
        write_private(flag, {"demo": grants, "second": second})
        verifier = Verifier(ISSUER, RESOURCE, SUBJECT, state, jwks=self.jwks)
        policy = load_supervised_workspace_policy(verifier, [], supervised=True, multi=True)
        cloud = EnrollmentCloud()
        cloud_client = patch("project_os_bridge.infisical.InfisicalClient", side_effect=lambda *args, **kw:
                             InfisicalClient(*args, **{**kw, "transport": cloud.transport}))
        cloud_client.start()
        self.addCleanup(cloud_client.stop)
        execution = state / SUPERVISED_EXECUTION
        write_private(execution, {"$toolchains": {"flutter-test": {"PATH": "/usr/bin:/bin"}}})
        backend = execution_snapshot(policy, "second", "flutter-test")
        jobs = Jobs(state, policy, workflows=("probe_check", "workspace_prepare", "workspace_execute"))
        app = build_http_app(verifier, jobs, workspace_candidate=True)
        headers = {"Accept": "application/json, text/event-stream", "Authorization": "Bearer " + self.token()}

        with TestClient(app, base_url="http://127.0.0.1:8765") as client:
            def call(method, params):
                response = client.post("/mcp", headers=headers,
                    json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
                self.assertEqual(response.status_code, 200)
                self.assertNotIn(PRIVATE, response.text)
                self.assertNotIn("synthetic-public", response.text)
                return response.json()["result"]

            protocol = call("initialize", {"protocolVersion": "2025-11-25", "capabilities": {},
                                           "clientInfo": {"name": "test", "version": "1"}})
            headers["MCP-Protocol-Version"] = protocol["protocolVersion"]

            def tool(tool_name, **kwargs):
                return call("tools/call", {"name": tool_name, "arguments": {"project": "demo", **kwargs}})

            def payload(tool_name, **kwargs):
                result = tool(tool_name, **kwargs)
                self.assertFalse(result.get("isError", False))
                return json.loads(result["content"][0]["text"])

            names = {tool["name"] for tool in call("tools/list", {})["tools"]}
            self.assertEqual({name for name in names if name.startswith("infisical_")},
                             {"infisical_context", "infisical_project", "infisical_set_public"})
            self.assertEqual(payload("infisical_context", project="elsewhere")["reason"], "INFISICAL_DENIED")
            self.assertTrue(tool("infisical_project", action="delete").get("isError"))
            self.assertEqual(cloud.calls, [])
            self.assertEqual(payload("infisical_context")["private_names"], ["APP_TEST_TOKEN"])
            self.assertEqual(payload("infisical_project", project="DEMO", action="enroll")["project"], "demo")
            self.assertEqual(payload("infisical_project", action="enroll")["status"], "verified")
            self.assertEqual(payload("infisical_set_public", name=PUBLIC_KEY, value="synthetic-public"),
                             {"project": "demo", "status": "updated"})
            new_key = {"name": "EXPO_PUBLIC_EXTRA", "value": "synthetic-public"}
            self.assertEqual(payload("infisical_set_public", **new_key)["reason"], "INFISICAL_PUBLIC_INPUT_DENIED")
            self.assertEqual(payload("infisical_set_public", **new_key, profile="expo-apk-debug")["reason"],
                             "INFISICAL_PUBLIC_INPUT_DENIED")
            for expected in ("created", "present"):
                self.assertEqual(payload("infisical_set_public", **new_key, profile="expo-apk-qa")["status"], expected)
            seen = len(cloud.calls)
            runtime_path = service / "runtime.json"
            runtime = json.loads(runtime_path.read_text())
            runtime["github_projects"]["DEMO"] = dict(runtime["github_projects"]["demo"])
            write_private(runtime_path, runtime)
            self.assertEqual(payload("infisical_project", action="enroll")["reason"], "INFISICAL_DENIED")
            self.assertEqual(payload("infisical_project", project="DEMO", action="enroll")["reason"], "INFISICAL_DENIED")
            self.assertEqual(len(cloud.calls), seen)
            del runtime["github_projects"]["DEMO"]
            write_private(runtime_path, runtime)
            write_private(flag, {"demo": grants[:-1]})
            self.assertEqual(payload("infisical_set_public", **new_key, profile="expo-apk-qa")["reason"],
                             "INFISICAL_DENIED")
            write_private(flag, {"demo": [ENROLL]})
            self.assertEqual(payload("infisical_context")["reason"], "INFISICAL_DENIED")
            self.assertEqual(payload("infisical_context", project="DEMO")["reason"], "INFISICAL_DENIED")
            self.assertEqual(payload("infisical_project", action="create")["reason"], "INFISICAL_DENIED")
            self.assertEqual(payload("infisical_set_public", name=PUBLIC_KEY,
                                     value="synthetic-public")["reason"], "INFISICAL_DENIED")
            self.assertEqual(payload("infisical_set_public", **new_key, profile="expo-apk-qa")["reason"],
                             "INFISICAL_DENIED")
            self.assertEqual(len(cloud.calls), seen)

            initial = {"demo": grants, "second": second}
            write_private(flag, initial)
            with patch("project_os_bridge.workspace_jobs.read_project_binding") as identity:
                def project(action, alias="SeCoNd"):
                    return payload("infisical_project", project=alias, action=action)

                def denied(action):
                    self.assertEqual(project(action), {"status": "blocked", "reason": "INFISICAL_DENIED"})

                identity.return_value = ("second", "example/second", 999)
                denied("create")
                identity.return_value = ("second", "example/second", 2)
                runtime["github_projects"]["SECOND"] = {**runtime["github_projects"]["second"], "repository_id": 3}
                write_private(runtime_path, runtime)
                denied("create")
                del runtime["github_projects"]["SECOND"]
                runtime["github_projects"]["duplicate"] = dict(runtime["github_projects"]["second"])
                write_private(runtime_path, runtime)
                denied("create")
                del runtime["github_projects"]["duplicate"]
                write_private(runtime_path, runtime)
                write_private(flag, {**initial, "second": [op for op in second if op != CREATE]})
                denied("create")
                self.assertEqual(len(cloud.calls), seen)
                write_private(flag, initial)
                cloud.denied_folder = "/build/public"
                self.assertEqual(project("create"), {"status": "blocked", "reason": "INFISICAL_PROVIDER_DENIED"})
                self.assertNotIn("second", policy.infisical.bindings)
                cloud.denied_folder = None
                self.assertEqual(project("create"), {"project": "second", "status": "present"})
                self.assertNotIn("second", policy.infisical.bindings)
                self.assertFalse(backend.configuration("second:flutter-test")[1])
                cloud.on_verify = lambda: write_private(flag, {**initial, "second": [op for op in second if op != USE]})
                denied("enroll")
                self.assertNotIn("second", policy.infisical.bindings)
                cloud.on_verify = None
                write_private(flag, initial)
                self.assertEqual(project("enroll"), {"project": "second", "environment": "dev", "status": "verified"})
            self.assertFalse(backend.configuration("second:flutter-test")[1])
            backend = execution_snapshot(policy, "second", "flutter-test")
            execution_id, enrolled = backend.configuration("second:flutter-test")
            self.assertTrue(enrolled)
            request = {"project": "second", "profile": "flutter-test", "expected_sha": "a" * 40,
                       "execution_id": execution_id, "context_id": execution_id}
            self.assertTrue(direct_operation(policy, SUBJECT, request, "fixture")["infisical_at_execution"])
            write_private(flag, {**initial, "second": [op for op in second if op != USE]})
            with self.assertRaises(PermissionError):
                direct_operation(policy, SUBJECT, request, "fixture")
            self.assertEqual(backend.configuration("second:flutter-test"), (execution_id, True))
            write_private(flag, initial)
            self.assertEqual(policy.infisical.bindings["second"]["profiles"], {"flutter-test": []})
            self.assertEqual(policy.infisical.bindings["demo"], pilot)
            self.assertEqual(json.loads(flag.read_text()), initial)

    def test_shared_toolchains_reuse_only_authorized_routes_and_existing_reader(self):
        from project_os_bridge.infisical import READ, USE
        from project_os_bridge.remote_wsl import MANIFEST
        from project_os_bridge.wsl_enrollment_v1 import SOURCE_SHA256
        from project_os_bridge.workspace_jobs import (SUPERVISED_GRANTS, SUPERVISED_EXECUTION,
            load_supervised_workspace_policy, load_supervised_workspace_backend)
        from test_infisical import config, enroll, write_private

        state, service = self.root / "state", self.root / "service"
        for directory in (state, service):
            directory.mkdir(mode=0o700)
        (state / self.flag.name).touch(mode=0o600)
        registry = {name: self.checkout_fixture(name, n)[0]
                    for n, name in enumerate(("demo", "second", "third"), 1)}
        write_private(service / "runtime.json", {"tunnel": "fixture", "tunnel_id": "fixture",
            "image": None, "github_projects": registry})
        write_private(state / MANIFEST, {"script_sha256": SOURCE_SHA256, "projects": {}})
        ops = ["workspace_prepare", "workspace_materialize", "workspace_execute", "expo-test", "expo-apk-qa"]
        grants = {"demo": ops + [READ, USE], "second": ops, "third": ["workspace_prepare"]}
        write_private(state / SUPERVISED_GRANTS, grants)
        binding = {**config(), "repository_id": 1}
        enroll(state, binding)
        execution = {"demo": {"expo-test": {"toolchain": {"PATH": "/usr/bin:/bin"}}}}
        write_private(state / SUPERVISED_EXECUTION, execution)
        verifier = Verifier(ISSUER, RESOURCE, SUBJECT, state, jwks=self.jwks)
        with patch("project_os_bridge.diagnostics.bounded_text", return_value="microsoft-wsl2"), \
             patch("project_os_bridge.workspace_jobs.os", wraps=os) as host_os:
            host_os.getuid.return_value = 1000
            policy = load_supervised_workspace_policy(verifier, [], supervised=True, multi=True)
        backend = load_supervised_workspace_backend(policy)
        self.assertEqual(set(backend.routes), {"demo:expo-test", "second:expo-test"})
        self.assertEqual(policy.installation_toolchain("expo-test")["PATH"], "/usr/bin:/bin")
        policy.require(SUBJECT, "workspace_execute", "second")
        with self.assertRaises(PermissionError):
            policy.require(SUBJECT, "workspace_execute", "third")
        self.assertEqual(json.loads((state / SUPERVISED_EXECUTION).read_text()), execution)

        target = {"project_id": binding["project_id"], "environment": "dev", "path": "/test"}
        with patch("project_os_bridge.remote_wsl.reader_available", return_value=False):
            status = policy.admin.infisical_status(SUBJECT, target, lambda: None)
            self.assertTrue(status["configured"])
            self.assertTrue(policy.admin.infisical_status(SUBJECT, {"project_id": binding["project_id"]}, lambda: None)["configured"])
            with self.assertRaises(PermissionError):
                policy.admin.infisical_status(SUBJECT, {**target, "path": "/elsewhere"}, lambda: None)
            write_private(state / SUPERVISED_GRANTS, {**grants, "demo": ops + [USE]})
            with self.assertRaises(PermissionError):
                policy.admin.infisical_status(SUBJECT, target, lambda: None)
            with self.assertRaises(PermissionError):
                policy.admin.infisical_status(SUBJECT, {"project_id": binding["project_id"]}, lambda: None)
        write_private(state / SUPERVISED_GRANTS, {**grants, "second": ["workspace_prepare"]})
        with self.assertRaises(PermissionError):
            policy.require(SUBJECT, "workspace_execute", "second")
        write_private(state / SUPERVISED_EXECUTION, {"$toolchains": {"expo-test": {"PATH": "/bin"}}})
        self.assertEqual(policy.installation_toolchain("expo-test")["PATH"], "/bin")

    def test_dormant_project_configuration_does_not_disable_installation(self):
        from project_os_bridge.infisical import READ, USE, InfisicalError, BINDINGS
        from project_os_bridge.remote_wsl import MANIFEST
        from project_os_bridge.wsl_enrollment_v1 import SOURCE_SHA256
        from project_os_bridge.workspace_jobs import (SUPERVISED_GRANTS, SUPERVISED_EXECUTION,
            load_supervised_workspace_policy, load_supervised_workspace_backend)
        from test_infisical import config, enroll, write_private

        state, service = self.root / "state", self.root / "service"
        for directory in (state, service):
            directory.mkdir(mode=0o700)
        (state / self.flag.name).touch(mode=0o600)
        write_private(service / "runtime.json", {"tunnel": "fixture", "tunnel_id": "fixture",
            "image": None, "github_projects": {}})
        write_private(state / MANIFEST, {"script_sha256": SOURCE_SHA256, "projects": {}})
        grants = {"demo": [READ, USE, "workspace_prepare", "workspace_materialize", "workspace_execute", "codex-implement"]}
        execution = {"demo": {"codex-implement": {"toolchain": {"PATH": "/usr/bin:/bin"}}}}
        write_private(state / SUPERVISED_GRANTS, grants)
        write_private(state / SUPERVISED_EXECUTION, execution)
        enroll(state, config())
        verifier = Verifier(ISSUER, RESOURCE, SUBJECT, state, jwks=self.jwks)
        with patch("project_os_bridge.diagnostics.bounded_text", return_value="microsoft-wsl2"), \
             patch("project_os_bridge.workspace_jobs.os", wraps=os) as host_os:
            host_os.getuid.return_value = 1000
            policy = load_supervised_workspace_policy(verifier, [], supervised=True, multi=True)
        self.assertEqual(policy.current(), {})
        self.assertFalse(policy.available())
        self.assertIsNone(load_supervised_workspace_backend(policy))
        self.assertEqual(policy.installation_toolchain("codex-implement")["PATH"], "/usr/bin:/bin")
        self.assertTrue(policy.admin.instance_status(SUBJECT)["authorized"])
        with self.assertRaises(PermissionError):
            policy.require(SUBJECT, READ, "demo")
        with self.assertRaises(InfisicalError):
            policy.infisical.job_values("demo", "expo-test", lambda: True)
        with self.assertRaises(PermissionError):
            policy.admin.infisical_status(SUBJECT, {"project_id": config()["project_id"],
                "environment": "dev", "path": "/test"}, lambda: None)
        self.assertEqual(json.loads((state / SUPERVISED_GRANTS).read_text()), grants)
        self.assertEqual(json.loads((state / SUPERVISED_EXECUTION).read_text()), execution)
        self.assertEqual(json.loads((state / BINDINGS).read_text()), {"demo": config()})

    def test_empty_live_runtime_admits_enrollment_and_freezes_execution(self):
        from contextlib import nullcontext
        from project_os_bridge import local_enrollment, project_enrollment
        import shlex
        from project_os_bridge.worker import run_pending
        from project_os_bridge.workspace_jobs import SUPERVISED_EXECUTION, load_supervised_workspace_policy
        from test_infisical import write_private

        state, service, tools = (self.root / name for name in ("state", "service", "bin"))
        for path in (state, service, tools):
            path.mkdir(mode=0o700)
        (state / self.flag.name).touch(mode=0o600)
        runtime = service / "runtime.json"
        write_private(runtime, {"tunnel": "fixture", "tunnel_id": "fixture", "image": None, "github_projects": {}})
        verifier = Verifier(ISSUER, RESOURCE, SUBJECT, state, jwks=self.jwks)
        policy = load_supervised_workspace_policy(verifier, [], supervised=True, multi=True)
        jobs = Jobs(state, policy, workflows=("probe_check", "workspace_prepare", "workspace_execute"))
        app = build_http_app(verifier, jobs, workspace_candidate=True)
        headers = {"Accept": "application/json, text/event-stream", "Authorization": "Bearer " + self.token()}
        entry, sha = self.checkout_fixture("demo", 1)
        other, other_sha = self.checkout_fixture("other", 2)
        for tool in ("node", "npm"):
            binary = tools / tool
            binary.write_text("#!/bin/sh\nexit 0\n")
            binary.chmod(0o700)
        exec_path = state / SUPERVISED_EXECUTION
        lifecycle = {"linked": True, "pending_job": False, "active": "active", "enabled": True}
        with (TestClient(app, base_url="http://127.0.0.1:8765") as client,
              patch.object(project_enrollment, "prepared_unit"), patch.object(local_enrollment, "prepared_unit"),
              patch.object(project_enrollment, "snapshot", return_value=lifecycle),
              patch.object(local_enrollment, "snapshot", return_value=lifecycle),
              patch.object(project_enrollment, "exclusive_lifecycle", nullcontext),
              patch.object(local_enrollment, "exclusive_lifecycle", nullcontext),
              patch.object(project_enrollment, "require_no_installation"),
              patch.object(local_enrollment, "require_no_installation"),
              patch.object(project_enrollment, "load_config"),
              patch.object(project_enrollment, "repository_identity", side_effect=[1, 2, 1]),
              patch.object(local_enrollment, "discover_toolchain", return_value={"PATH": str(tools) + ":/usr/bin:/bin"})):
            def call(method, params):
                response = client.post("/mcp", headers=headers,
                    json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
                self.assertEqual(response.status_code, 200)
                return response.json()["result"]

            init = call("initialize", {"protocolVersion": "2025-11-25", "capabilities": {},
                "clientInfo": {"name": "test", "version": "1"}})
            headers["MCP-Protocol-Version"] = init["protocolVersion"]

            def tool(name, *, denied=False, **args):
                result = call("tools/call", {"name": name, "arguments": args})
                self.assertEqual(bool(result.get("isError")), denied, result)
                if not denied:
                    return json.loads(result["content"][0]["text"])

            def enqueue(key):
                args = dict(project="DEMO", expected_sha=sha, profile="expo-test", request_key=key)
                preview = tool("preview_workspace_execute", **args)
                return tool("submit_workspace_execute", **args, operation_sha256=preview["operation_sha256"])["job_id"]

            self.assertFalse(tool("health")["workspace_execution_available"])
            tool("health", project="demo", denied=True)
            project_enrollment.update_runtime(self.root, config=Path(entry["config"]))
            project_enrollment.update_runtime(self.root, config=Path(other["config"]))
            tool("health", project="demo", denied=True)
            local_enrollment.project_change(self.root, "demo", ["expo-test"], True)
            saved = local_enrollment.verify_project(self.root, "demo")
            self.assertEqual(saved["active_admission"], "not_checked")
            self.assertIn("expo-test", saved["persisted_grants"])
            self.assertNotIn("admitted_grants", saved)
            current = tool("health", project="Demo")
            self.assertTrue(current["workspace_execution_available"])
            self.assertEqual(current["workspace_project"]["execution_profiles"], ["expo-test"])
            self.assertIn("workspace_execute", current["workspace_project"]["admitted_grants"])
            tool("preview_workspace_execute", project="other", expected_sha=other_sha, profile="expo-test",
                 request_key="neighbor", denied=True)

            first = enqueue("first")
            run_pending(jobs, enabled=verifier.enabled)
            self.assertEqual(tool("get_job_evidence", job_id=first)["state"], "SUCCEEDED")

            baseline = json.loads(exec_path.read_bytes())
            changed = {"$toolchains": {"expo-test": {"PATH": "/usr/bin:/bin"}}}
            changed_job = enqueue("queued")
            write_private(exec_path, changed)
            with patch("project_os_bridge.execution._command") as command:
                run_pending(jobs, enabled=verifier.enabled)
                command.assert_not_called()
            self.assertEqual(jobs.get(SUBJECT, changed_job)["state"], "BLOCKED")
            self.assertFalse(jobs.pending_effects())
            write_private(exec_path, baseline)

            running = enqueue("running")
            started = self.root / "child-started"
            npm = tools / "npm"
            npm.write_text("#!/bin/sh\ntouch " + shlex.quote(str(started)) + "\nsleep 15\n")
            with ThreadPoolExecutor(max_workers=1) as pool:
                pending = pool.submit(run_pending, jobs, enabled=verifier.enabled)
                deadline = time.monotonic() + 5
                while not started.exists() and time.monotonic() < deadline and not pending.done():
                    time.sleep(0.05)
                self.assertTrue(started.exists())
                self.assertEqual(jobs.get(SUBJECT, running)["state"], "RUNNING")
                write_private(exec_path, changed)
                pending.result(timeout=10)
            stopped = jobs.evidence(SUBJECT, running)
            self.assertEqual(stopped["state"], "FAILED")
            self.assertEqual(stopped["result"]["execution"]["reason"], "EXECUTION_STOPPED")
            self.assertTrue(stopped["result"]["execution"]["cleanup_verified"])
            self.assertFalse(jobs.pending_effects())
            write_private(exec_path, baseline)

            local_enrollment.project_change(self.root, "other", ["expo-test"], True)
            revoked = enqueue("revoked")
            project_enrollment.update_runtime(self.root, revoke="demo")
            run_pending(jobs, enabled=verifier.enabled)
            self.assertEqual(jobs.get(SUBJECT, revoked)["state"], "BLOCKED")
            tool("get_job_evidence", job_id=first, denied=True)
            tool("health", project="demo", denied=True)
            self.assertEqual(tool("health", project="other")["workspace_project"]["execution_profiles"], ["expo-test"])
            (state / self.flag.name).unlink()
            response = client.post("/mcp", headers=headers, json={"jsonrpc": "2.0", "id": 1,
                "method": "tools/call", "params": {"name": "health", "arguments": {"project": "other"}}})
            self.assertEqual(response.status_code, 403)

    def test_reused_alias_cannot_admit_another_repositorys_qa_or_infisical_bindings(self):
        from contextlib import nullcontext
        from project_os_bridge import local_enrollment, project_enrollment
        from project_os_bridge.infisical import BINDINGS, PROJECT_ENROLLMENT, READ, USE, InfisicalError
        from project_os_bridge.workspace_jobs import (SUPERVISED_EXECUTION, SUPERVISED_GRANTS,
                                                       SupervisedWorkspacePolicy)
        from test_infisical import config, enrollment_policy, write_private

        state, service = (self.root / name for name in ("state", "service"))
        for directory in (state, service):
            directory.mkdir(mode=0o700)
        (state / self.flag.name).touch(mode=0o600)
        first, _ = self.checkout_fixture("demo", 41, repository="example/first")
        second, _ = self.checkout_fixture("demo", 42, repository="example/second")
        runtime = service / "runtime.json"
        write_private(runtime, {"tunnel": "fixture", "tunnel_id": "fixture", "image": None,
                                "github_projects": {"demo": first}})
        verifier = Verifier(ISSUER, RESOURCE, SUBJECT, state, jwks=self.jwks)
        policy = SupervisedWorkspacePolicy(verifier, [])
        execution, infisical, grants = (state / name for name in (SUPERVISED_EXECUTION, BINDINGS, SUPERVISED_GRANTS))
        toolchain = self.root / "toolchain"
        (toolchain / "bin").mkdir(parents=True)
        (toolchain / "sdk/platforms").mkdir(parents=True)
        for name in ("node", "npm", "java"):
            executable = toolchain / "bin" / name
            executable.write_text("#!/bin/sh\nexit 0\n")
            executable.chmod(0o700)
        env = {"PATH": str(toolchain / "bin"), "JAVA_HOME": str(toolchain),
               "ANDROID_SDK_ROOT": str(toolchain / "sdk")}
        qa = {"qa": {}, "qa_signing": {"package": "example.first.qa", "java_home": "/fixture/java",
                                        "build_tools": "/fixture/android"}, "repository_id": 41}
        private = {**config(), "repository_id": 41}
        scoped = {**enrollment_policy(), "repository_id": 41}
        ops = ["workspace_prepare", "workspace_materialize", "workspace_execute", "expo-test",
               "expo-typecheck", "expo-apk-qa", READ, USE]
        def write_bindings(qa_config, infisical_config):
            write_private(execution, {"$toolchains": {name: env for name in ("expo-test", "expo-typecheck", "expo-apk-qa")},
                                     "demo": {"expo-apk-qa": qa_config}})
            write_private(infisical, {"demo": infisical_config, PROJECT_ENROLLMENT: {"demo": scoped}})

        lifecycle = {"linked": True, "pending_job": False, "active": "active"}
        with (patch.object(project_enrollment, "prepared_unit"), patch.object(local_enrollment, "prepared_unit"),
              patch.object(project_enrollment, "snapshot", return_value=lifecycle),
              patch.object(local_enrollment, "snapshot", return_value=lifecycle),
              patch.object(project_enrollment, "exclusive_lifecycle", nullcontext),
              patch.object(local_enrollment, "exclusive_lifecycle", nullcontext),
              patch.object(project_enrollment, "require_no_installation"),
              patch.object(local_enrollment, "require_no_installation"),
              patch.object(project_enrollment, "load_config"),
              patch.object(project_enrollment, "repository_identity", side_effect=[42, 41]),
              patch("project_os_bridge.android_qa.QASignerBinding") as signer,
              patch("project_os_bridge.infisical.InfisicalClient") as provider):

            write_bindings(qa, private)
            write_private(grants, {"demo": ops})
            self.assertTrue(policy.execution_available("demo", "expo-apk-qa"))
            self.assertTrue(policy.execution_available("demo", "expo-test"))
            policy.infisical.check_binding("demo")
            original = {path: path.read_bytes() for path in (execution, infisical)}
            project_enrollment.update_runtime(self.root, revoke="demo")
            project_enrollment.update_runtime(self.root, config=Path(second["config"]))
            self.assertEqual(policy.current(), {})
            # Model fresh grants to repository B, including the two dormant profiles.
            write_private(grants, {"demo": ops})
            signer.reset_mock()
            self.assertFalse(policy.execution_available("demo", "expo-apk-qa"))
            self.assertFalse(policy.execution_available("demo", "expo-test"))
            self.assertTrue(policy.execution_available("demo", "expo-typecheck"))
            with self.assertRaisesRegex(InfisicalError, "INFISICAL_BINDING_CHANGED"):
                policy.infisical.inspect("demo", lambda: None)
            with self.assertRaisesRegex(InfisicalError, "INFISICAL_BINDING_CHANGED"):
                policy.infisical.enrollment_policy("demo")
            with self.assertRaisesRegex(PermissionError, "QA_REPOSITORY_BINDING_REQUIRED"):
                local_enrollment.project_change(self.root, "demo", ["expo-apk-qa"], True)
            self.assertEqual({path: path.read_bytes() for path in original}, original)

            write_bindings({key: value for key, value in qa.items() if key != "repository_id"},
                           {key: value for key, value in private.items() if key != "repository_id"})
            self.assertFalse(policy.execution_available("demo", "expo-apk-qa"))
            self.assertFalse(policy.execution_available("demo", "expo-test"))
            with self.assertRaisesRegex(InfisicalError, "INFISICAL_BINDING_CHANGED"):
                policy.infisical.inspect("demo", lambda: None)
            with self.assertRaisesRegex(InfisicalError, "INFISICAL_BINDING_CHANGED"):
                local_enrollment.project_change(self.root, "demo", ["infisical-read"], True)
            signer.assert_not_called()
            provider.assert_not_called()

            write_bindings(qa, private)
            project_enrollment.update_runtime(self.root, revoke="demo")
            project_enrollment.update_runtime(self.root, config=Path(first["config"]))
            self.assertEqual(policy.current(), {})
            local_enrollment.project_change(self.root, "demo", ["infisical-read"], True)
            local_enrollment.project_change(self.root, "demo", ["expo-apk-qa", "expo-test"], True)
            self.assertTrue(policy.execution_available("demo", "expo-apk-qa"))
            policy.infisical.check_binding("demo")
            self.assertEqual({path: path.read_bytes() for path in original}, original)
            provider.assert_not_called()

    def test_codex_http_queue_worker_and_cli_protocol(self):
        from project_os_bridge.workspace_jobs import (SUPERVISED_GRANTS, SUPERVISED_EXECUTION,
            load_supervised_workspace_policy, load_supervised_workspace_backend)
        from project_os_bridge.worker import run_pending, exclusive_worker
        import sys
        root = self.root / "codex-fixture"
        root.mkdir(mode=0o700)
        state, service, repo, bin_dir = (root / name for name in ("state", "service", "repo", "bin"))
        for path in (state, service, repo, bin_dir):
            path.mkdir(mode=0o700)
        (state / "allow-authenticated-probe").touch(mode=0o600)
        def git(*args):
            return subprocess.check_output(["git", "-C", str(repo), *args]).decode().strip()
        git("init", "-q")
        git("config", "user.name", "Fixture")
        git("config", "user.email", "fixture@example.invalid")
        git("remote", "add", "origin", "https://github.com/example/demo.git")
        git("checkout", "-qb", "work/18-codex")
        (repo / "AGENTS.md").write_text("Fixture instructions\n")
        (repo / "package.json").write_text("{}\n")
        (repo / "package-lock.json").write_text("{}\n")
        (repo / ".gitignore").write_text(".project-os/\n")
        git("add", ".")
        git("commit", "-qm", "fixture")
        sha = git("rev-parse", "HEAD")
        project = repo / ".project-os"
        project.mkdir(mode=0o700)
        config = project / "config.json"
        config.touch(mode=0o600)
        config.write_text(json.dumps({"version": 2, "repositories": ["example/demo"],
            "github_context": {"project": "demo", "repository": "example/demo", "repository_id": 123}}))
        runtime = service / "runtime.json"
        runtime.touch(mode=0o600)
        runtime.write_text(json.dumps({"tunnel": "fixture", "tunnel_id": "fixture", "image": None,
            "github_projects": {"demo": {"config": str(config),
                                         "repository": "example/demo", "repository_id": 123}}}))
        grants = state / SUPERVISED_GRANTS
        grants.touch(mode=0o600)
        ops = ["workspace_prepare", "workspace_materialize", "workspace_execute", "codex-implement", "expo-test"]
        grants.write_text(json.dumps({"demo": ops}))
        binding = state / SUPERVISED_EXECUTION
        binding.touch(mode=0o600)
        original_binding = {"demo": {profile: {
            "toolchain": {"PATH": str(bin_dir) + ":/usr/bin:/bin"}}
            for profile in ("codex-implement", "expo-test")}}
        binding.write_text(json.dumps(original_binding))
        # Connect a provider with a different native home after project registration.
        from contextlib import nullcontext
        from project_os_bridge import local_enrollment
        from unittest.mock import patch
        selected_home = root / "native-codex"
        selected_home.mkdir(mode=0o700)
        with patch.object(local_enrollment, "local_change", return_value=nullcontext(state)):
            with patch.dict(os.environ, {"CODEX_HOME": str(selected_home)}), patch.object(
                    local_enrollment.shutil, "which", return_value=str(bin_dir / "codex")):
                self.assertTrue(local_enrollment.configure_codex_toolchain(root))
            with patch.dict(os.environ, {"CODEX_HOME": ""}), patch.object(
                    local_enrollment.shutil, "which", return_value=str(bin_dir / "codex")):
                self.assertFalse(local_enrollment.configure_codex_toolchain(root))
        saved_binding = json.loads(binding.read_text())
        self.assertEqual(saved_binding["demo"], original_binding["demo"])
        self.assertEqual(saved_binding["$toolchains"]["codex-implement"]["CODEX_HOME"], str(selected_home))
        npm = bin_dir / "npm"
        npm.write_text("#!" + sys.executable + "\nimport sys\nsys.exit(0)\n")
        npm.chmod(0o700)
        # Synthetic CLI exercises the actual JSONL process boundary, not account access.
        executable = bin_dir / "codex"
        executable.write_text("#!" + sys.executable + "\n" + r'''
import json, os, sys, subprocess
from pathlib import Path
assert os.environ.get("CODEX_HOME") == str(Path(__file__).resolve().parent.parent / "native-codex")
def emit(value):
    print(json.dumps(value), flush=True)
if sys.argv[1:] == ["app-server"]:
    for line in sys.stdin:
        data = json.loads(line)
        if data.get("method") == "initialize":
            emit({"id": data["id"], "result": {}})
        elif data.get("method") == "account/rateLimits/read":
            emit({"id": data["id"], "result": {"ordinaryUsageAllowed": True}})
        elif data.get("method") == "model/list":
            emit({"id": data["id"], "result": {"data": [{"model": "fixture-model", "hidden": False,
                "isDefault": True, "supportedReasoningEfforts": [{"reasoningEffort": "high"}]}], "nextCursor": None}})
elif sys.argv[1:] == ["--ask-for-approval", "never", "exec", "--json", "--config", 'default_permissions="project-os-review"', "-"]:
    prompt = sys.stdin.read()
    assert "Review only: preserve the checkout" in prompt
    assert "entering on branch main" in prompt
    emit({"type": "item.completed", "item": {"type": "agent_message", "text": "Fixture read-only review."}})
    emit({"type": "turn.completed", "usage": {}})
elif sys.argv[1:] in (["--ask-for-approval", "never", "exec", "--json", "--config", 'default_permissions="project-os-implement"', "-"],
                     ["--ask-for-approval", "never", "exec", "--json", "--config", 'default_permissions="project-os-implement"', "--model", "fixture-model", "--config", 'model_reasoning_effort="high"', "-"]):
    prompt = sys.stdin.read()
    if "Fixture no branch change" in prompt:
        emit({"type": "item.completed", "item": {"type": "agent_message", "text": "Fixture remained on main."}})
        emit({"type": "turn.completed", "usage": {}})
        sys.exit(0)
    if "Fixture review from main" in prompt:
        assert "entering on branch main" in prompt
        assert "based on commit " + subprocess.check_output(["git", "rev-parse", "HEAD"]).decode().strip() in prompt
        assert subprocess.check_output(["git", "branch", "--show-current"]).decode().strip() == "main"
        subprocess.run(["git", "switch", "-c", "work/review"], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        emit({"type": "item.completed", "item": {"type": "agent_message", "text": "Fixture reviewed."}})
        emit({"type": "turn.completed", "usage": {}})
        sys.exit(0)
    assert "Fixture implementation" in prompt
    if "Fixture recoverable failure" in prompt:
        Path("partial.txt").write_text("partial\n")
        emit({"type": "turn.failed"})
        sys.exit(2)
    if "Fixture continue after failure" in prompt:
        assert Path("partial.txt").read_text() == "partial\n"
        Path("continued.txt").write_text("continued\n")
        emit({"type": "turn.completed", "usage": {}})
        sys.exit(0)
    if "work/authorized" in prompt:
        subprocess.run(["git", "switch", "-c", "work/authorized"], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        Path("next.txt").write_text("next\n")
    else:
        Path("AGENTS.md").write_text("Fixture implementation complete\n")
    emit({"type": "item.completed", "item": {"type": "agent_message", "text": "Fixture changed."}})
    emit({"type": "turn.completed", "usage": {}})
else:
    sys.exit(2)
''')
        executable.chmod(0o700)
        verifier = Verifier(ISSUER, RESOURCE, SUBJECT, state, jwks=self.jwks)
        base = [(SUBJECT, op, "disposable") for op in ("submit", "read", "cancel")]
        policy = load_supervised_workspace_policy(verifier, base, supervised=True, multi=True)
        backend = load_supervised_workspace_backend(policy)
        self.assertEqual(backend.toolchains["demo:codex-implement"]["CODEX_HOME"], str(selected_home))
        self.assertEqual(backend.toolchains["demo:codex-implement"]["PATH"], str(bin_dir) + ":/usr/bin:/bin")
        self.assertNotIn("CODEX_HOME", backend.toolchains["demo:expo-test"])
        jobs = Jobs(state, policy, workflows=("probe_check", "workspace_prepare", "workspace_execute"))
        app = build_http_app(verifier, jobs, workspace_candidate=True)
        headers = {"Accept": "application/json, text/event-stream", "Authorization": "Bearer " + self.token()}
        with TestClient(app, base_url="http://127.0.0.1:8765") as client:
            def call(method, params):
                response = client.post("/mcp", headers=headers,
                    json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
                self.assertEqual(response.status_code, 200)
                return response.json()["result"]
            from unittest.mock import patch
            with patch.dict(os.environ, {"INVOCATION_ID": "a" * 32}):
                init = call("initialize", {"protocolVersion": "2025-11-25", "capabilities": {},
                    "clientInfo": {"name": "test", "version": "1"}})
            observed = json.loads((state / "browser-observation.json").read_text())
            self.assertEqual(observed["invocation"], "a" * 32)
            self.assertNotIn("subject", observed)
            headers["MCP-Protocol-Version"] = init["protocolVersion"]
            def payload(name, **arguments):
                result = call("tools/call", {"name": name, "arguments": arguments})
                self.assertFalse(result.get("isError", False), result)
                return json.loads(result["content"][0]["text"])
            args = {"project": "demo", "expected_sha": sha, "branch": "work/18-codex",
                    "issue": 18, "prompt": "Fixture implementation", "request_key": "codex-first"}
            direct_args = {"project": "demo", "expected_sha": sha, "profile": "expo-test",
                           "request_key": "direct-exact"}
            def denied(**kwargs):
                result = call("tools/call", {"name": "submit_workspace_execute", "arguments": kwargs})
                self.assertTrue(result.get("isError", False))
            with jobs.transaction() as conn:
                before_count = conn.execute("SELECT count(*) FROM jobs").fetchone()[0]
            preview = payload("preview_workspace_execute", **direct_args)
            self.assertEqual(preview, payload("preview_workspace_execute", **{**direct_args, "project": "DEMO"}))
            self.assertEqual(preview["commands"][-1], {"argv": ["npm", "run", "test"], "cwd": "."})
            denied(**direct_args)
            approved = {**direct_args, "operation_sha256": preview["operation_sha256"]}
            denied(**{**approved, "request_key": "changed-key"})
            denied(**{**approved, "expected_sha": "0" * 40})
            denied(**{**approved, "profile": "expo-typecheck"})
            denied(**{**approved, "operation_sha256": "0" * 64})
            with jobs.transaction() as conn:
                self.assertEqual(conn.execute("SELECT count(*) FROM jobs").fetchone()[0], before_count)
            direct_job = payload("submit_workspace_execute", **approved)
            self.assertEqual(direct_job, payload("submit_workspace_execute", **{**approved, "project": "DEMO"}))
            self.assertEqual(direct_job, payload("submit_workspace_execute", **approved))
            page = payload("list_jobs", project="DEMO", state="QUEUED")
            self.assertEqual([row["id"] for row in page["jobs"]], [direct_job["job_id"]])
            self.assertNotIn("request_key", page["jobs"][0])
            self.assertTrue(payload("wait_job", job_id=direct_job["job_id"])["wait_expired"])
            expired = payload("wait_job", job_id=direct_job["job_id"], timeout_seconds=1)
            self.assertTrue(expired["wait_expired"])
            self.assertEqual(expired["job"]["state"], "QUEUED")
            self.assertTrue(call("tools/call", {"name": "wait_job", "arguments": {
                "job_id": direct_job["job_id"], "timeout_seconds": 91}}).get("isError", False))
            run_pending(jobs, workspace_backend=backend, enabled=verifier.enabled)
            direct_evidence = payload("get_job_evidence", job_id=direct_job["job_id"])
            self.assertEqual(direct_evidence["state"], "SUCCEEDED")
            self.assertTrue(payload("wait_job", job_id=direct_job["job_id"], timeout_seconds=90)["terminal"])
            self.assertEqual(direct_evidence["result"]["operation_sha256"], preview["operation_sha256"])
            revoked_args = {**direct_args, "request_key": "revoked-direct"}
            revoked_plan = payload("preview_workspace_execute", **revoked_args)
            revoked_job = payload("submit_workspace_execute", **revoked_args,
                                  operation_sha256=revoked_plan["operation_sha256"])
            grants.write_text(json.dumps({"demo": [op for op in ops if op != "expo-test"]}))
            denied(**revoked_args, operation_sha256=revoked_plan["operation_sha256"])
            run_pending(jobs, workspace_backend=backend, enabled=verifier.enabled)
            grants.write_text(json.dumps({"demo": ops}))
            self.assertEqual(payload("get_job_status", job_id=revoked_job["job_id"])["state"], "BLOCKED")
            self.assertEqual(jobs.pending_effects(), [])
            capabilities = payload("codex_capabilities", project="DEMO", expected_sha=sha)
            self.assertEqual(capabilities["models"][0]["model"], "fixture-model")
            self.assertEqual(capabilities["capacity"], "available")
            git("switch", "-c", "main")
            read_review = payload("submit_codex_job", **{**args, "branch": "main",
                "request_key": "native-read-review", "prompt": "Fixture read-only review",
                "operation": "review"}, mode="codex")
            run_pending(jobs, workspace_backend=backend, enabled=verifier.enabled)
            receipt = payload("get_job_evidence", job_id=read_review["job_id"])
            self.assertEqual(receipt["state"], "SUCCEEDED")
            execution = receipt["result"]["execution"]
            self.assertEqual(execution["requested_permission_profile"], "project-os-review")
            self.assertEqual(execution["before"], execution["after"])
            self.assertEqual(execution["agent_message"], "Fixture read-only review.")
            self.assertEqual(jobs.pending_effects(), [])
            review_args = {**args, "branch": "main", "target_branch": "work/review",
                           "request_key": "main-review", "prompt": "Fixture review from main"}
            no_change = {**review_args, "request_key": "main-no-change", "prompt": "Fixture no branch change"}
            job = payload("submit_codex_job", **no_change, mode="codex")
            run_pending(jobs, workspace_backend=backend, enabled=verifier.enabled)
            evidence = payload("get_job_evidence", job_id=job["job_id"])
            self.assertEqual(evidence["state"], "SUCCEEDED")
            execution = evidence["result"]["execution"]
            self.assertEqual(execution["before"], execution["after"])
            self.assertEqual(execution["agent_message"], "Fixture remained on main.")
            self.assertTrue(execution["external_review_required"])
            self.assertFalse(execution["effects_reconciled"])
            self.assertEqual(jobs.pending_effects(), [])
            # Historical receipt from the old branch-verdict finalizer.
            from project_os_bridge.codex_provider import run_codex as actual_run
            from unittest.mock import patch
            def old_branch_verdict(*args, **kwargs):
                receipt = actual_run(*args, **kwargs)
                receipt.update(checkout_verified=False, local_execution_released=False,
                               exit_code=125, reason="CODEX_CHECKOUT_UNCERTAIN")
                return receipt
            old_job = payload("submit_codex_job", **{**no_change, "request_key": "historical-main"}, mode="codex")
            with patch("project_os_bridge.codex_provider.run_codex", side_effect=old_branch_verdict):
                run_pending(jobs, workspace_backend=backend, enabled=verifier.enabled)
            old_evidence = payload("get_job_evidence", job_id=old_job["job_id"])
            self.assertEqual(old_evidence["state"], "BLOCKED")
            self.assertEqual(len(jobs.pending_effects()), 1)
            old_after = old_evidence["result"]["execution"]["after"]
            recovery = payload("recover_codex_job", job_id=old_job["job_id"], expected_head=sha,
                               expected_status_sha256=old_after["status_sha256"], external_effects_reviewed=True)
            self.assertEqual(recovery["state"], "RECONCILED")
            self.assertEqual(jobs.pending_effects(), [])
            review = payload("submit_codex_job", **review_args, mode="codex")
            run_pending(jobs, workspace_backend=backend, enabled=verifier.enabled)
            reviewed = payload("get_job_evidence", job_id=review["job_id"])
            self.assertEqual(reviewed["state"], "SUCCEEDED")
            execution = reviewed["result"]["execution"]
            self.assertEqual(execution["before"]["branch"], "main")
            self.assertEqual(execution["after"]["branch"], "work/review")
            self.assertEqual(execution["after"]["head"], sha)
            self.assertFalse(execution["after"]["dirty"])
            self.assertTrue(execution["checkout_verified"])
            self.assertEqual(execution["agent_message"], "Fixture reviewed.")
            self.assertEqual(git("rev-parse", "main"), sha)
            self.assertEqual(jobs.pending_effects(), [])
            git("switch", "work/18-codex")
            direct = payload("submit_codex_job", **{**args, "project": "DEMO"}, mode="browser")
            self.assertEqual(direct["executor"], "browser")
            self.assertFalse(direct["lease_held"])
            with exclusive_worker(jobs):
                self.assertEqual(payload("submit_codex_job", **args, mode="browser")["executor"], "blocked")
            with jobs.transaction() as conn:
                before_count = conn.execute("SELECT count(*) FROM jobs").fetchone()[0]
            for mode in ("auto", "codex"):
                self.assertEqual(payload("submit_codex_job", **args, mode=mode, reasoning_effort="high"),
                    {"executor": "blocked", "reason": "CODEX_MODEL_REQUIRED_FOR_EFFORT",
                     "handoff_verified": False})
            with jobs.transaction() as conn:
                self.assertEqual(conn.execute("SELECT count(*) FROM jobs").fetchone()[0], before_count)
            first = payload("submit_codex_job", **args)
            self.assertEqual(first, payload("submit_codex_job", **{**args, "project": "DEMO"}))
            self.assertEqual(payload("submit_codex_job", **args, mode="browser")["executor"], "blocked")
            self.assertEqual(payload("get_job_status", job_id=first["job_id"])["state"], "QUEUED")
            run_pending(jobs, workspace_backend=backend, enabled=verifier.enabled)
            evidence = payload("get_job_evidence", job_id=first["job_id"])
            self.assertEqual(evidence["state"], "SUCCEEDED")
            self.assertEqual([e["state"] for e in evidence["events"]], ["QUEUED", "RUNNING", "SUCCEEDED"])
            self.assertTrue(evidence["result"]["execution"]["after"]["dirty"])
            self.assertFalse(evidence["result"]["workspace_materialized"])
            self.assertEqual(evidence["result"]["execution"]["agent_message"], "Fixture changed.")
            self.assertEqual(jobs.pending_effects(), [])
            self.assertEqual(git("rev-parse", "HEAD"), sha)
            self.assertEqual(payload("submit_codex_job", **args, mode="browser")["executor"], "blocked")
            self.assertEqual(payload("submit_codex_job", **{**args, "request_key": "dirty"},
                                     mode="browser")["executor"], "browser")
            (repo / "untracked.txt").write_text("keep\n")
            second = payload("submit_codex_job", **{**args, "request_key": "continuation"},
                             target_branch="work/authorized", model="fixture-model", reasoning_effort="high")
            run_pending(jobs, workspace_backend=backend, enabled=verifier.enabled)
            continued = payload("get_job_evidence", job_id=second["job_id"])
            self.assertEqual(continued["state"], "SUCCEEDED")
            self.assertEqual(continued["result"]["execution"]["requested_model"], "fixture-model")
            self.assertIsNone(continued["result"]["execution"]["effective_model"])
            self.assertTrue(continued["result"]["execution"]["before"]["dirty"])
            self.assertEqual(continued["result"]["execution"]["after"]["branch"], "work/authorized")
            self.assertEqual((repo / "untracked.txt").read_text(), "keep\n")
            self.assertEqual((repo / "AGENTS.md").read_text(), "Fixture implementation complete\n")
            self.assertEqual(jobs.pending_effects(), [])
            failed_args = {**args, "branch": "work/authorized", "request_key": "recoverable",
                           "prompt": "Fixture implementation; Fixture recoverable failure"}
            failed = payload("submit_codex_job", **failed_args)
            run_pending(jobs, workspace_backend=backend, enabled=verifier.enabled)
            failed_evidence = payload("get_job_evidence", job_id=failed["job_id"])
            self.assertEqual(failed_evidence["state"], "FAILED")
            execution = failed_evidence["result"]["execution"]
            self.assertTrue(execution["local_execution_released"])
            self.assertTrue(execution["external_review_required"])
            self.assertFalse(execution["effects_reconciled"])
            self.assertEqual(jobs.pending_effects(), [])
            self.assertEqual((repo / "partial.txt").read_text(), "partial\n")
            self.assertEqual(payload("submit_codex_job", **failed_args), failed)
            self.assertEqual(payload("get_job_evidence", job_id=failed["job_id"]), failed_evidence)
            # A new authorized continuation uses the same dirty checkout,
            # after Browser reviews remote outcomes. No recovery call or restart.
            follow = payload("submit_codex_job", **{**failed_args, "request_key": "after-failure",
                "prompt": "Fixture implementation; Fixture continue after failure"})
            run_pending(jobs, workspace_backend=backend, enabled=verifier.enabled)
            self.assertEqual(payload("get_job_status", job_id=follow["job_id"])["state"], "SUCCEEDED")
            self.assertEqual((repo / "continued.txt").read_text(), "continued\n")
            self.assertEqual((repo / "partial.txt").read_text(), "partial\n")
            self.assertEqual(jobs.pending_effects(), [])
            # Exercise compatibility with a historical #74-style failure
            # receipt that retained the fence. Use the actual fixture child
            # and omit only the new local-release evidence.
            from project_os_bridge.codex_provider import run_codex as actual_run
            def legacy_run(*args, **kwargs):
                result = actual_run(*args, **kwargs)
                result.pop("local_execution_released", None)
                result.pop("external_review_required", None)
                return result
            historical = payload("submit_codex_job", **{**failed_args, "request_key": "legacy-failure"})
            from unittest.mock import patch
            with patch("project_os_bridge.codex_provider.run_codex", side_effect=legacy_run):
                run_pending(jobs, workspace_backend=backend, enabled=verifier.enabled)
            failed = historical
            failed_evidence = payload("get_job_evidence", job_id=failed["job_id"])
            self.assertEqual(failed_evidence["state"], "BLOCKED")
            observed = failed_evidence["result"]["execution"]["after"]
            self.assertEqual(len(jobs.pending_effects()), 1)
            recover_args = {"job_id": failed["job_id"], "expected_head": observed["head"],
                            "expected_status_sha256": observed["status_sha256"],
                            "external_effects_reviewed": True}
            def recovery_denied(**kwargs):
                result = call("tools/call", {"name": "recover_codex_job", "arguments": kwargs})
                self.assertTrue(result.get("isError", False), result)
            recovery_denied(**{**recover_args, "external_effects_reviewed": False})
            recovery_denied(**{**recover_args, "expected_head": "0" * 40})
            recovery_denied(**{**recover_args, "job_id": "0" * 32})
            recovery_denied(**{**recover_args, "job_id": second["job_id"]})
            (repo / "additional.txt").write_text("changed\n")
            recovery_denied(**recover_args)
            (repo / "additional.txt").unlink()
            grants.write_text(json.dumps({"demo": [op for op in ops if op != "codex-implement"]}))
            recovery_denied(**recover_args)
            grants.write_text(json.dumps({"demo": ops}))
            recovered = payload("recover_codex_job", **recover_args)
            self.assertEqual(recovered["state"], "RECONCILED")
            self.assertEqual(recovered, payload("recover_codex_job", **recover_args))
            self.assertEqual(jobs.pending_effects(), [])
            self.assertEqual((repo / "partial.txt").read_text(), "partial\n")
            after_recovery = payload("get_job_evidence", job_id=failed["job_id"])
            self.assertEqual(after_recovery["state"], "BLOCKED")
            self.assertEqual(after_recovery["events"], failed_evidence["events"])
            self.assertEqual(after_recovery["result"]["codex_recovery"], recovered)
            grants.write_text(json.dumps({"demo": [op for op in ops if op != "codex-implement"]}))
            self.assertEqual(payload("submit_codex_job", **{**args, "project": "DEMO"})["executor"], "blocked")

    def test_workspace_candidate_cannot_register_on_active_state_or_execution_queue(self):
        jobs = Jobs(self.root, Policy([]), workflows=("workspace_prepare",))
        with self.assertRaises(ValueError):
            build_http_app(self.verifier, jobs, workspace_candidate=True)
        candidate = self.root / "candidate"
        candidate.mkdir(mode=0o700)
        jobs = Jobs(candidate, Policy([]), workflows=("workspace_prepare", "workspace_execute"))
        with self.assertRaises(ValueError):
            build_http_app(self.verifier, jobs, workspace_candidate=True)

    def test_http_transport(self):
        policy=Policy((SUBJECT,op,"disposable") for op in ("submit","read","cancel","github_read"))
        jobs=Jobs(self.root,policy)
        app=build_http_app(self.verifier,jobs,SyntheticGitHubReader(policy,self.root))
        headers={"Accept":"application/json, text/event-stream","Authorization":"Bearer "+self.token()}
        def call(client,method,params,auth=headers):
            return client.post("/mcp",headers=auth,json={"jsonrpc":"2.0","id":1,"method":method,"params":params})
        with TestClient(app,base_url="http://127.0.0.1:8765") as client:
            meta=client.get("/.well-known/oauth-protected-resource/mcp")
            self.assertEqual(meta.status_code,200)
            self.assertEqual(meta.json()["resource"],RESOURCE)
            self.assertEqual(meta.json()["authorization_servers"],[ISSUER])
            args={"name":"health","arguments":{}}
            for invalid in ({},{"Authorization":"Bearer broken"},{"Authorization":"Bearer "+self.token({"sub":"user_other"})}):
                self.assertEqual(call(client,"tools/call",args,{"Accept":headers["Accept"],**invalid}).status_code,401)
            result=call(client,"initialize",{"protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"test","version":"1"} })
            self.assertEqual(result.status_code,200)
            headers["MCP-Protocol-Version"]=result.json()["result"]["protocolVersion"]
            listing=call(client,"tools/list",{})
            self.assertEqual(listing.status_code,200)
            self.assertEqual({x["name"] for x in listing.json()["result"]["tools"]},
                             {"health","submit_probe_job","get_job_status","get_job_evidence","cancel_job","github_fixture_context",
                              "list_jobs","measure_mcp_wait","wait_job"})
            health=call(client,"tools/call",args)
            self.assertEqual(health.status_code,200)
            self.assertFalse(health.json()["result"].get("isError",False))
            self.assertIn("caller_identity_verified",json.dumps(health.json()))
            write={"name":"submit_probe_job","arguments":{"request_key":"http-test"}}
            first=call(client,"tools/call",write)
            self.assertEqual(first.status_code,200)
            self.assertFalse(first.json()["result"].get("isError",False))
            self.assertIn("job_id",json.dumps(first.json()))
            self.assertEqual(call(client,"tools/call",write).json()["result"],first.json()["result"])
            self.flag.unlink()
            denied_write={"name":"submit_probe_job","arguments":{"request_key":"revoked-new"}}
            for method, params in (
                ("tools/list", {}),
                ("tools/call", args),
                ("tools/call", denied_write),
                ("tools/call", {"name":"github_fixture_context","arguments":{"numbers":[1]}}),
                ("tools/call", {"name":"get_job_status","arguments":{"job_id":"unknown"}}),
                ("tools/call", {"name":"cancel_job","arguments":{"job_id":"unknown"}}),
            ):
                with self.subTest(method=method, params=params):
                    denied=call(client,method,params)
                    self.assertEqual(denied.status_code,403)
                    self.assertEqual(denied.json(),{"error":"local_access_revoked"})
                    self.assertNotIn("www-authenticate",denied.headers)
            for invalid in ({},{"Authorization":"Bearer broken"},
                            {"Authorization":"Bearer "+self.token({"exp":1})}):
                denied=call(client,"tools/call",args,{"Accept":headers["Accept"],**invalid})
                self.assertEqual(denied.status_code,401)
                self.assertIn("www-authenticate",denied.headers)
            self.assertEqual(client.get("/.well-known/oauth-protected-resource/mcp").status_code,200)
            with jobs.transaction() as conn:
                self.assertEqual(conn.execute("SELECT count(*) FROM jobs").fetchone()[0],1)
            self.flag.touch(mode=0o600)
            self.assertEqual(call(client,"tools/call",write).json()["result"],first.json()["result"])
            self.assertEqual(call(client,"tools/call",args).status_code,200)

    def test_rate_limit_and_sanitized_audit(self):
        policy=Policy([(SUBJECT,"read","disposable")])
        jobs=Jobs(self.root,policy)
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

    def test_operational_diagnostics_auth_and_revocation(self):
        from unittest.mock import Mock
        from project_os_bridge.diagnostics import Diagnostics, FLAG
        state = self.root / "state"
        state.mkdir(mode=0o700)
        probe = state / "allow-authenticated-probe"
        probe.touch(mode=0o600)
        verifier = Verifier(ISSUER, RESOURCE, SUBJECT, state, jwks=self.jwks)
        policy = Policy([(SUBJECT, "diagnostics_read", "host")])
        jobs = Jobs(state, policy)
        diagnostics = Diagnostics(verifier, self.root)
        def observe(_):
            # Collectors must not block the ASGI event loop (network calls loop back).
            with self.assertRaises(RuntimeError):
                asyncio.get_running_loop()
            return {"section": "host", "status": "observed", "data": {"wsl": True}}
        collect = Mock(side_effect=observe)
        diagnostics.collect = collect
        flag = state / FLAG
        app = build_http_app(verifier, jobs, diagnostics=diagnostics)
        headers = {"Accept": "application/json, text/event-stream", "Authorization": "Bearer " + self.token()}
        def call(client, method, params, auth=None):
            return client.post("/mcp", headers=headers if auth is None else auth,
                               json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
        args = {"name": "operational_diagnostics", "arguments": {"section": "host"}}
        with TestClient(app, base_url="http://127.0.0.1:8765") as client:
            init = call(client, "initialize", {"protocolVersion": "2025-11-25", "capabilities": {},
                                             "clientInfo": {"name": "test", "version": "1"}})
            headers["MCP-Protocol-Version"] = init.json()["result"]["protocolVersion"]
            listing = call(client, "tools/list", {}).json()["result"]["tools"]
            self.assertIn("operational_diagnostics", {t["name"] for t in listing})
            denied = call(client, "tools/call", args).json()["result"]
            self.assertTrue(denied["isError"])
            collect.assert_not_called()
            flag.touch(mode=0o600)
            for invalid in ({"sub": "user_other"}, {"aud": "wrong"}, {"scope": "profile"}):
                self.assertEqual(call(client, "tools/call", args,
                    dict(headers, Authorization="Bearer " + self.token(invalid))).status_code, 401)
            collect.assert_not_called()
            good = call(client, "tools/call", args).json()["result"]
            self.assertFalse(good.get("isError", False))
            collect.assert_called_once_with("host")
            collect.reset_mock()
            invalid = call(client, "tools/call", {"name": args["name"], "arguments": {"section": "../../etc/shadow"}}).json()
            self.assertTrue("error" in invalid or invalid["result"].get("isError"))
            collect.assert_not_called()
            flag.unlink()
            self.assertTrue(call(client, "tools/call", args).json()["result"]["isError"])
            collect.assert_not_called()
            flag.touch(mode=0o600)
            def revoke(_):
                flag.unlink()
                return {"private": "should-not-return"}
            collect.side_effect = revoke
            revoked = call(client, "tools/call", args).json()
            self.assertTrue(revoked["result"]["isError"])
            self.assertNotIn("should-not-return", json.dumps(revoked))
            probe.unlink()
            self.assertEqual(call(client, "tools/call", args).status_code, 403)
        with jobs.transaction() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM jobs").fetchone()[0], 0)

    def test_diagnostics_no_grant_or_fixture_exposure(self):
        from unittest.mock import Mock
        diagnostics = Mock()
        jobs = Jobs(self.root, Policy([]))
        app = build_http_app(self.verifier, jobs, diagnostics=diagnostics)
        headers = {"Accept": "application/json, text/event-stream", "Authorization": "Bearer " + self.token()}
        def call(client, method, params):
            return client.post("/mcp", headers=headers, json={"jsonrpc": "2.0", "id": 1,
                                                             "method": method, "params": params}).json()
        with TestClient(app, base_url="http://127.0.0.1:8765") as client:
            init = call(client, "initialize", {"protocolVersion": "2025-11-25", "capabilities": {},
                                             "clientInfo": {"name": "test", "version": "1"}})
            headers["MCP-Protocol-Version"] = init["result"]["protocolVersion"]
            names = {t["name"] for t in call(client, "tools/list", {})["result"]["tools"]}
            self.assertIn("operational_diagnostics", names)
            self.assertNotIn("submit_git_fixture", names)
            result = call(client, "tools/call", {"name": "operational_diagnostics",
                                                  "arguments": {"section": "host"}})
            self.assertTrue(result["result"]["isError"])
        diagnostics.collect.assert_not_called()

def execute_workspace_http_fixture(jobs, backend, project, revision, profiles):
    """Reuse the signed synthetic auth fixture for direct local execution tests."""
    from project_os_bridge.worker import run_pending
    AuthTests.setUpClass()
    fixture = AuthTests()
    try:
        fixture.setUp()
        app = build_http_app(fixture.verifier, jobs, workspace_candidate=True,
                             workspace_backend=backend)
        headers = {"Accept": "application/json, text/event-stream",
                   "Authorization": "Bearer " + fixture.token(changes={"exp": int(time.time()) + 300})}
        with TestClient(app, base_url="http://127.0.0.1:8765") as client:
            def call(method, params):
                response = client.post("/mcp", headers=headers, json={
                    "jsonrpc": "2.0", "id": 1, "method": method, "params": params})
                fixture.assertEqual(response.status_code, 200)
                return response.json()["result"]
            def raw(name, **arguments):
                return call("tools/call", {"name": name, "arguments": arguments})
            def payload(name, **arguments):
                result = raw(name, **arguments)
                fixture.assertFalse(result.get("isError", False), result)
                return json.loads(result["content"][0]["text"])
            init = call("initialize", {"protocolVersion": "2025-11-25",
                "capabilities": {}, "clientInfo": {"name": "workspace-ci", "version": "1"}})
            headers["MCP-Protocol-Version"] = init["protocolVersion"]
            fixture.assertIn("submit_workspace_execute", {x["name"] for x in call("tools/list", {})["tools"]})
            ids = {}
            for profile in profiles:
                args = {"project": project, "expected_sha": revision, "profile": profile, "request_key": profile}
                first = payload("submit_workspace_execute", **args)
                fixture.assertEqual(first, payload("submit_workspace_execute", **args))
                ids[profile] = first["job_id"]
                fixture.assertEqual(payload("get_job_status", job_id=first["job_id"])["state"], "QUEUED")
            for profile in ("shell", "flutter-analyze", "flutter-test", "expo-typecheck",
                            "expo-test", "flutter-apk-debug", "expo-apk-debug",
                            "flutter-apk-qa", "expo-apk-qa"):
                if profile in profiles:
                    continue
                result = raw("submit_workspace_execute", project=project, expected_sha=revision,
                             profile=profile, request_key="invalid-" + profile)
                fixture.assertTrue(result.get("isError", False))
            run_pending(jobs, workspace_backend=backend, enabled=fixture.verifier.enabled)
            # New token, same authorized identity; no execution replay.
            headers["Authorization"] = "Bearer " + fixture.token()
            evidence = {profile: payload("get_job_evidence", job_id=job) for profile, job in ids.items()}
            # Local opt-in revocation denies disclosure without deleting evidence.
            fixture.flag.unlink()
            response = client.post("/mcp", headers=headers, json={"jsonrpc": "2.0", "id": 2,
                "method": "tools/call", "params": {"name": "get_job_evidence",
                                                  "arguments": {"job_id": next(iter(ids.values()))}}})
            fixture.assertEqual(response.status_code, 403)
            return ids, evidence
    finally:
        fixture.doCleanups()
