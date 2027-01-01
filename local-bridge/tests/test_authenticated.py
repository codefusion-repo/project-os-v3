import sys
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
from project_os_bridge.security import Audit, AUDIT_NAME, MAX_AUDIT_BYTES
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
        self.root=Path(temp.name).resolve() / "state"
        self.root.mkdir(mode=0o700)
        self.flag=self.root/"allow-browser"
        self.flag.touch(mode=0o600)
        from project_os_bridge.maintenance import save, TUNNEL_CONTROLS
        service = self.root.parent / "service"
        service.mkdir(mode=0o700)
        save(service / "tunnels.json", {RESOURCE + "_other": "synthetic-second-key"})
        save(self.root / TUNNEL_CONTROLS, {url: {"name": "", "enabled": True, "browser": True}
                                          for url in (RESOURCE, RESOURCE + "_other")})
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
        raw = (self.root / AUDIT_NAME).read_text()
        self.assertEqual([e["auth_outcome"] for e in map(json.loads, raw.splitlines()) if "auth_outcome" in e],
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

    def test_job_monitor_loads_local_config_without_starting_mcp(self):
        from project_os_bridge import admin
        from project_os_bridge.maintenance import save

        (self.root / "state").mkdir(mode=0o700)
        save(self.root / "oauth.json", {"issuer": ISSUER, "resource": RESOURCE, "subject": SUBJECT})
        program = ("import sys; sys.path.insert(0, sys.argv.pop(1)); "
                   "from project_os_bridge.admin import main; main(); "
                   "assert 'mcp' not in sys.modules")
        reply = subprocess.run([sys.executable, "-I", "-B", "-c", program,
                                str(Path(admin.__file__).parents[1]), "--root", str(self.root),
                                "jobs", "--snapshot", "--page"], input="{}", capture_output=True,
                               text=True, timeout=15)
        self.assertEqual(reply.returncode, 0, reply.stderr)
        self.assertEqual(json.loads(reply.stdout)["jobs"], [])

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
        raw = (self.root / AUDIT_NAME).read_text()
        events = [json.loads(line) for line in raw.splitlines()]
        observed = [e for e in events if "auth_outcome" in e]
        completion = [event for event in events if event["status"] != 100]
        self.assertEqual([event["status"] for event in events],
                         [code for status in [401] * 9 + [200, 403, 200]
                          for code in (100, status)])
        self.assertTrue(all(set(e) == {"at", "event", "status"} for e in events if "auth_outcome" not in e))
        self.assertEqual([event["auth_outcome"] for event in observed],
                         [outcome for _, outcome in cases] +
                         ["JWKS_UNAVAILABLE", "TOKEN_ACCEPTED", "TOKEN_ACCEPTED"])
        self.assertTrue(all(set(e) == {"at", "event", "status", "auth_outcome"}
                            for e in observed))
        self.assertEqual(observed, completion[:-1])
        for secret in tokens + ["private-fixture-audience", "user_privatefixture",
                                "private-fixture-network", SUBJECT, RESOURCE, ISSUER]:
            self.assertNotIn(secret, raw)
        self.assertIsNone(auth_outcome.get())
        with jobs.transaction() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM jobs").fetchone()[0], 0)

    def test_claim_rejection_categories_and_audit(self):
        # All rejection details remain local; HTTP 401 is unchanged.
        audit = Audit(self.root)
        audit.record(401, outcome=AuthOutcome.TOKEN_CLAIMS_INVALID)
        old_primary = audit.path.read_bytes()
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
        self.assertTrue(primary.startswith(old_primary))
        events = [json.loads(line) for line in primary.splitlines()]
        observed = [e for e in events if "auth_outcome" in e]
        self.assertEqual([e["auth_outcome"] for e in observed],
                         ["TOKEN_CLAIMS_INVALID"] + [outcome for _, outcome in cases] +
                         ["TOKEN_CLAIMS_INVALID", "TOKEN_ACCEPTED"])
        self.assertTrue(all(set(e) == {"at", "event", "status", "auth_outcome"} for e in observed))
        self.assertEqual(observed, [e for e in events if e["status"] != 100])
        self.assertTrue(all(AuthOutcome(e["auth_outcome"]) for e in observed))
        for value in [token for token, _ in cases] + [valid, "private-fixture", SUBJECT, RESOURCE, ISSUER]:
            self.assertNotIn(value.encode(), primary)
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
        self.assertEqual([e["status"] for e in events], [100, 200, 100, 200])
        self.assertTrue(all(type(e["status"]) is int for e in events))
        self.assertEqual([e.get("auth_outcome") for e in events], [None, "TOKEN_ACCEPTED", None, "TOKEN_ACCEPTED"])

    def test_http_completion_warning_is_sanitized(self):
        jobs = Jobs(self.root)
        audit = Audit(self.root)
        app = build_http_app(self.verifier, jobs, audit=audit)
        headers = {"Accept": "application/json, text/event-stream",
                   "Authorization": "Bearer " + self.token()}
        init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": "2025-11-25", "capabilities": {},
                           "clientInfo": {"name": "test", "version": "1"}}}
        record = audit.record

        def fail_completion(status, **kwargs):
            if status >= 200:
                raise OSError("private-fixture-error")
            return record(status, **kwargs)

        with patch.object(audit, "record", side_effect=fail_completion):
            with self.assertLogs("project_os_bridge.security", level="WARNING") as logs:
                with TestClient(app, base_url="http://127.0.0.1:8765") as client:
                    self.assertEqual(client.post("/mcp", headers=headers, json=init).status_code, 200)
        self.assertEqual(logs.output, [
            "WARNING:project_os_bridge.security:HTTP audit completion unavailable"])
        self.assertEqual([json.loads(line)["status"] for line in
                          audit.path.read_text().splitlines()], [100])

    def test_auth_outcome_audit_validation(self):
        audit = Audit(self.root)
        for invalid in (True, 200.0, "200", 99, 600):
            with self.assertRaises(ValueError):
                audit.record(invalid)
        with self.assertRaises(ValueError):
            audit.record(401, outcome="arbitrary-private-value")
        with self.assertRaises(ValueError):
            audit.record(100, outcome=AuthOutcome.TOKEN_ACCEPTED)
        audit.record(401, outcome=AuthOutcome.TOKEN_EXPIRED)
        event = json.loads(audit.path.read_text())
        self.assertEqual(event["auth_outcome"], "TOKEN_EXPIRED")
        self.assertEqual(set(event), {"at", "event", "status", "auth_outcome"})

    def test_concurrent_audit_writes_rotate_once_and_keep_new_records(self):
        audit = Audit(self.root)
        audit.record(100)
        line = audit.path.read_bytes()
        audit.path.write_bytes(line * (MAX_AUDIT_BYTES // len(line)))
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(audit.record, range(201, 209)))
        raw = audit.path.read_bytes()
        self.assertLess(len(raw), MAX_AUDIT_BYTES // 2 + 4096)
        self.assertCountEqual([json.loads(line)["status"] for line in raw.splitlines()[-8:]],
                              range(201, 209))

    def test_audit_rejects_unsafe_path_and_partial_write(self):
        audit = Audit(self.root)
        audit.record(100)
        with patch("project_os_bridge.security.os.fsync", side_effect=OSError), self.assertRaises(OSError):
            audit.record(100)
        before = audit.path.read_bytes()
        with patch("project_os_bridge.security.os.write", return_value=0), self.assertRaises(OSError):
            audit.record(403, outcome=AuthOutcome.TOKEN_ACCEPTED)
        self.assertEqual(audit.path.read_bytes(), before)
        audit.path.unlink()
        target = self.root / "private-target"
        target.write_bytes(b"unchanged")
        audit.path.symlink_to(target)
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
        observed = [e for e in events if "auth_outcome" in e]
        self.assertCountEqual([(e["status"], e["auth_outcome"]) for e in observed],
                              [(200, "TOKEN_ACCEPTED"), (401, "TOKEN_EXPIRED"),
                               (401, "TOKEN_MISSING")])
        self.assertCountEqual([e["status"] for e in events],
                              [100, 100, 200, 401, 100, 200, 100, 401])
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

    def test_stopping_one_tunnel_denies_its_valid_token_only(self):
        from project_os_bridge.maintenance import save
        from project_os_bridge.tunnels import CONTROLS
        other = RESOURCE + "_other"
        app = build_http_app(self.verifier, Jobs(self.root), listeners={19443: other})
        request = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
        with TestClient(app) as client:
            def call(port, resource):
                return client.post(f"https://127.0.0.1:{port}/mcp", json=request, headers={
                    "Accept": "application/json, text/event-stream",
                    "MCP-Protocol-Version": "2025-11-25",
                    "Authorization": "Bearer " + self.token({"aud": resource})}).status_code
            for disabled, field in ((RESOURCE, "enabled"), (other, "browser"), (RESOURCE, "browser")):
                rows = {url: {"enabled": True, "browser": True, "name": ""} for url in (RESOURCE, other)}
                rows[disabled][field] = False
                save(self.root / CONTROLS, rows)
                self.assertEqual(call(8765, RESOURCE), 403 if disabled == RESOURCE else 200)
                self.assertEqual(call(19443, other), 403 if disabled == other else 200)
            del rows[RESOURCE]
            save(self.root / CONTROLS, rows)
            self.assertEqual(call(8765, RESOURCE), 403)
            self.assertEqual(call(19443, other), 200)
            save(self.root / CONTROLS, {"invalid": True})
            self.assertEqual(call(8765, RESOURCE), 403)
            self.assertEqual(call(19443, other), 403)

    def test_removed_primary_is_only_a_readiness_probe_even_with_stale_grant(self):
        other = RESOURCE + "_other"
        app = build_http_app(self.verifier, Jobs(self.root), listeners={19443: other}, probe_only=True)
        with TestClient(app, base_url="https://127.0.0.1:8765") as client:
            self.assertEqual(client.get("/.well-known/oauth-protected-resource/mcp").status_code, 200)
            self.assertEqual(client.post("/mcp").status_code, 401)
            for port, resource, expected in ((8765, RESOURCE, 403), (19443, other, 200)):
                response = client.post(f"https://127.0.0.1:{port}/mcp", headers={
                    "Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-11-25",
                    "Authorization": "Bearer " + self.token({"aud": resource})},
                    json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
                self.assertEqual(response.status_code, expected)

    def test_multiple_projects_on_one_tunnel_across_chats(self):
        from project_os_bridge import memory_scope, tunnels

        jobs = Jobs(self.root)
        app = build_http_app(self.verifier, jobs)
        before = (self.root / tunnels.CONTROLS).read_bytes()
        with jobs.transaction() as conn:
            projects = [memory_scope.configure_project(conn, SUBJECT, f"Site {i}",
                        [f"team/front-{i}", f"team/api-{i}"]) for i in range(2)]
        headers = {"Accept": "application/json, text/event-stream", "Authorization": "Bearer " + self.token()}
        with TestClient(app, base_url="https://127.0.0.1:8765") as client:
            def request(session, method, *, error=None, **args):
                params = {"name": "memory_" + method, "arguments": args, "_meta": {"openai/session": session}}
                reply = client.post("/mcp", headers=headers,
                                    json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params})
                self.assertEqual(reply.status_code, 200)
                result = reply.json()["result"]
                self.assertEqual(bool(result.get("isError")), bool(error), result)
                text = result["content"][0]["text"]
                for config in projects:
                    self.assertNotIn(config["project_ref"], text)
                if error:
                    self.assertIn(error, text)
                    return
                return json.loads(text)

            for i, config in enumerate(projects):
                session = f"chat-{i}"
                entry = dict(topic="format", kind="decision", request_key="same", expected_version=0,
                             summary=f"Format {i}", repositories=[f"team/api-{i}"])
                request(session, "record", entry=entry, error="MEMORY_PROJECT_REQUIRED")
                request(session, "context", repository=f"team/front-{i}", error="UNKNOWN_TOOL_ARGUMENT")
                result = request(session, "context", **config)
                self.assertEqual(result["project"], f"Site {i}")
                self.assertEqual(result["repositories"], [f"team/api-{i}", f"team/front-{i}"])
                self.assertEqual(result["version"], 0)
                request(session, "context", error="MEMORY_PROJECT_MISMATCH", **projects[1-i])
                request(session, "record", error="MEMORY_REPOSITORY_MISMATCH",
                        entry=dict(entry, repositories=[f"team/api-{1-i}"]))
                self.assertEqual(request(session, "record", entry=entry)["version"], 1)
                fresh = request(session + "-new", "context", **config)
                self.assertEqual([n["summary"] for n in fresh["entries"]], [entry["summary"]])
                request(session, "suggest", error="UNKNOWN_TOOL_ARGUMENT", **projects[1-i],
                        excerpts={"fragments": ["Decisión: formato"]})
                self.assertEqual(request(session, "context")["version"], 1)
        self.assertEqual(before, (self.root / tunnels.CONTROLS).read_bytes())

    def test_concurrent_listeners_share_jobs_but_not_token_audiences(self):
        jobs = Jobs(self.root)
        other = RESOURCE + "_other"
        app = build_http_app(self.verifier, jobs, listeners={19443: other}, limit=7)
        endpoints = [(8765, RESOURCE), (19443, other)]
        with TestClient(app) as client:
            def submit(index):
                port, resource = endpoints[index]
                url = f"https://127.0.0.1:{port}"
                metadata = client.get(url + "/.well-known/oauth-protected-resource/mcp")
                self.assertEqual(metadata.json()["resource"], resource)
                directory = self.root / f"project-{index}"
                directory.mkdir()
                request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                           "params": {"name": "submit_terminal_job", "arguments": {
                               "command": ["true"], "cwd": str(directory), "request_key": f"parallel-{index}"}}}
                wrong_port, wrong_resource = endpoints[1 - index]
                headers = {"Accept": "application/json, text/event-stream",
                           "MCP-Protocol-Version": "2025-11-25",
                           "Authorization": "Bearer " + self.token({"aud": wrong_resource})}
                cross = client.post(url + "/mcp", json=request,
                                    headers={**headers, "Host": f"127.0.0.1:{wrong_port}"})
                self.assertEqual(cross.status_code, 401)
                headers["Authorization"] = "Bearer " + self.token({"aud": resource})
                response = client.post(url + "/mcp", json=request, headers=headers)
                self.assertEqual(response.status_code, 200)
                data = json.loads(response.json()["result"]["content"][0]["text"])
                self.assertFalse(data["reused"])
                return data["job_id"]

            with ThreadPoolExecutor(max_workers=2) as pool:
                ids = list(pool.map(submit, range(2)))
            claimed = [jobs.claim(), jobs.claim()]
            self.assertEqual({job["id"] for job in claimed}, set(ids))
            self.assertEqual({job["principal"] for job in claimed}, {SUBJECT})
            self.assertIsNone(jobs.claim())
            self.assertEqual(client.get("https://127.0.0.1:8765/mcp").status_code, 401)
            self.assertEqual(client.get("https://127.0.0.1:19443/mcp").status_code, 429)

    def test_terminal_mcp_and_monitor_share_jobs_across_worker_restart(self):
        import argparse
        from contextlib import nullcontext
        from project_os_bridge import job_cli
        from project_os_bridge.admin import monitor_snapshot
        from project_os_bridge.maintenance import Maintenance
        from project_os_bridge.worker import run_pending

        jobs = Jobs(self.root)
        folder = self.root / "checkout"
        folder.mkdir()
        service = Maintenance(self.root, folder)
        owner = Mock(state_dir=self.root, subject=SUBJECT)
        parser = argparse.ArgumentParser()
        job_cli.add_commands(parser.add_subparsers())

        def local(*argv):
            options = parser.parse_args(["terminal-jobs", *argv])
            options.local_only = False
            with patch.object(job_cli, "prepared_unit"), patch.object(job_cli, "snapshot",
                    return_value={"active": "active", "pending_job": False}), \
                    patch.object(service, "locked", nullcontext), patch.object(service, "current", return_value=None):
                return job_cli.execute(options, root, service, lambda _: owner)

        def call(name, **arguments):
            request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                       "params": {"name": name, "arguments": arguments}}
            headers = {"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-11-25",
                       "Authorization": "Bearer " + self.token()}
            response = client.post("https://127.0.0.1:8765/mcp", json=request, headers=headers)
            self.assertEqual(response.status_code, 200)
            return json.loads(response.json()["result"]["content"][0]["text"])

        # Local admission precedes any MCP session. No user account or tunnel is required in the test.
        with patch.dict(os.environ, {"HOME": str(self.root), "PATH": "/usr/bin:/bin"}, clear=True):
            root = Path.home() / ".project-os-bridge"
            first = local("submit", "--cwd", str(folder), "--key", "from-terminal", "--agent", "codex",
                          "--", "/bin/echo", "alpha")
            ident = first["job_id"]
            with TestClient(build_http_app(self.verifier, jobs, limit=20)) as client:
                self.assertEqual(call("get_job_status", job_id=ident)["state"], "QUEUED")
                self.assertEqual(call("submit_terminal_job", cwd=str(folder), command=["/bin/echo", "alpha"],
                                      request_key="from-terminal")["job_id"], ident)
                other = call("submit_terminal_job", cwd=str(folder), command=["/bin/echo", "beta"],
                             request_key="from-chat")["job_id"]
                self.assertEqual({item["job_id"] for item in local("list")["jobs"]}, {ident, other})
                filtered = call("list_jobs", filters={"origin": "local", "agent": "codex"})
                self.assertEqual([row["job_id"] for row in filtered["jobs"]], [ident])
                self.assertEqual(filtered["jobs"][0]["agent_source"], "declared")
                self.assertEqual([row["job_id"] for row in local("list", "--origin", "chatgpt")["jobs"]], [other])
                run_pending(Jobs(self.root), enabled=lambda: True)
                run_pending(Jobs(self.root), enabled=lambda: True)
                self.assertEqual(call("get_job_evidence", job_id=ident, stream="stdout")["log"]["text"], "alpha\n")
                self.assertEqual(local("evidence", other, "--stream", "stdout")["log"]["text"], "beta\n")
                snapshot = monitor_snapshot(self.root, SUBJECT, service, include_projects=False)
                self.assertEqual({row["job_id"]: row["state"] for row in snapshot["jobs"]},
                                 {ident: "SUCCEEDED", other: "SUCCEEDED"})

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
        self.assertEqual([e.get("auth_outcome") for e in events],
                         [None, "TOKEN_MALFORMED", None, "TOKEN_MALFORMED", None])

    def test_visual_job_roundtrip(self):
        self._visual_job_roundtrip(game=False)

    def test_game_job_roundtrip(self):
        self._visual_job_roundtrip(game=True)

    def _visual_job_roundtrip(self, *, game):
        from project_os_bridge import tunnels
        from project_os_bridge.worker import run_pending

        state = self.root / "state"
        state.mkdir(mode=0o700)
        self.flag.rename(state / self.flag.name)
        (self.root / tunnels.CONTROLS).rename(state / tunnels.CONTROLS)
        self.verifier.state_dir = state
        other = RESOURCE + "_other"

        def reauthorize(resource):
            with patch.object(tunnels, "resources", return_value=[RESOURCE, other]):
                tunnels.select(self.root, RESOURCE, resource, browser=False)
                tunnels.select(self.root, RESOURCE, resource, browser=True)

        jobs = Jobs(self.root)
        app = build_http_app(self.verifier, jobs)
        with TestClient(app, base_url="http://127.0.0.1:8765") as client:
            def invoke(name, *, error=None, sid="consent_fixture", **args):
                headers = {"Accept": "application/json, text/event-stream",
                           "Authorization": "Bearer " + self.token({"sid": sid})}
                response = client.post("/mcp", headers=headers, json={
                    "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                    "params": {"name": name, "arguments": args}})
                result = response.json()["result"]
                message = result["content"][0]["text"]
                if error:
                    self.assertTrue(result.get("isError"))
                    self.assertIn(error, message)
                else:
                    self.assertFalse(result.get("isError"))
                    return json.loads(message)

            command = [sys.executable, "-B", str(Path(__file__).with_name("visual_target.py").resolve())]
            if game:
                command.append("--game")
            request = dict(command=command, cwd=str(self.root), request_key="visual-fixture")
            invoke("submit_terminal_job", visual_ttl_ms=30001, error="INVALID", **request)
            job = invoke("submit_terminal_job", visual_ttl_ms=10000, **request)["job_id"]
            invoke("submit_terminal_job", error="REQUEST_KEY_CONFLICT", **request)
            invoke("visual_exchange", job_id=job, error="VISUAL_INACTIVE")
            with ThreadPoolExecutor(max_workers=1) as executor:
                worker = executor.submit(run_pending, jobs, enabled=self.verifier.enabled)
                try:
                    for _ in range(250):
                        if job in jobs.visual_channels:
                            break
                        time.sleep(0.02)
                    invoke("visual_exchange", job_id=job, sid="another", error="DENIED")
                    reply = invoke("visual_exchange", job_id=job, samples=3)
                    self.assertEqual(len(reply["frames"]), 3)
                    self.assertGreater(reply["remaining_ms"], 0)
                    if game:
                        reply = self._exercise_playback(invoke, job, reply, reauthorize)
                    gesture = {"frame_id": reply["frame_id"], "start": {"x": 400, "y": 500},
                               "end": {"x": 800, "y": 500}}
                    invoke("visual_exchange", job_id=job, error="INVALID",
                           gesture={**gesture, "start": {"x": 1001, "y": 5}})
                    reauthorize(other)
                    feedback = invoke("visual_exchange", job_id=job, gesture=gesture)
                    self.assertNotEqual(feedback["frame_id"], reply["frame_id"])
                    invoke("visual_exchange", job_id=job, gesture=gesture, error="VISUAL_STALE_FRAME")
                    gesture["frame_id"] = feedback["frame_id"]
                    reauthorize(RESOURCE)
                    invoke("visual_exchange", job_id=job, gesture=gesture, error="VISUAL_STALE_FRAME")
                    gesture["frame_id"] = invoke("visual_exchange", job_id=job)["frame_id"]
                    feedback = invoke("visual_exchange", job_id=job, gesture=gesture)
                    gesture["frame_id"] = feedback["frame_id"]
                    # Expire only the reply, after the real producer has acted.
                    channel = jobs.visual_channels[job]
                    sample = channel._sample

                    def late_feedback(action, playback):
                        image = sample(action, playback)
                        channel.deadline = 0
                        return image

                    with patch.object(channel, "_sample", late_feedback):
                        invoke("visual_exchange", job_id=job, gesture=gesture, error="VISUAL_UNCONFIRMED")
                    invoke("visual_exchange", job_id=job, gesture=gesture, error="VISUAL_STALE_FRAME")
                    self.assertEqual(invoke("get_job_evidence", job_id=job, stream="stdout")["log"]["bytes_retained"], 0)
                finally:
                    invoke("cancel_job", job_id=job)
                    worker.result(timeout=10)
            self.assertNotIn(job, jobs.visual_channels)
            invoke("visual_exchange", job_id=job, error="VISUAL_INACTIVE")
            self.assertEqual(jobs.get(SUBJECT, job)["cleanup"], "confirmed")

    def _exercise_playback(self, invoke, job, reply, reauthorize):
        def control(action, **options):
            return invoke("visual_exchange", job_id=job,
                          playback={"frame_id": reply["frame_id"], "action": action, **options})

        self.assertEqual(reply["frames"][-1]["clock"]["mode"], "paused")
        step = {"frame_id": reply["frame_id"], "action": "step", "ticks": 3}
        for invalid in ({"ticks": True}, {"ticks": 61}, {"action": "skip"}, {"extra": 1}):
            invoke("visual_exchange", job_id=job, playback=step | invalid, error="INVALID")
        invoke("visual_exchange", job_id=job, interval_ms=-1, error="INVALID")
        invoke("visual_exchange", job_id=job, playback=step, sid="another", error="DENIED")
        reauthorize(RESOURCE)
        invoke("visual_exchange", job_id=job, playback=step, error="VISUAL_STALE_FRAME")
        reply = invoke("visual_exchange", job_id=job)
        reply = control("step", ticks=3)
        self.assertEqual(reply["frames"][0]["clock"]["tick"], 3)
        for action, expected in (("slow", "slow"), ("resume", "normal"), ("pause", "paused")):
            reply = control(action)
            self.assertEqual(reply["frames"][0]["clock"]["mode"], expected)
        frozen = invoke("visual_exchange", job_id=job, samples=3, interval_ms=0)
        self.assertEqual({frame["png_base64"] for frame in frozen["frames"]},
                         {reply["frames"][0]["png_base64"]})
        return frozen

    def test_production_catalog_and_terminal_artifact_roundtrip(self):
        import hashlib
        from project_os_bridge.worker import run_pending

        state = self.root / "state"
        state.mkdir(mode=0o700)
        from project_os_bridge.tunnels import CONTROLS
        self.flag.rename(state / self.flag.name)
        (self.root / CONTROLS).rename(state / CONTROLS)
        self.verifier = Verifier(ISSUER, RESOURCE, SUBJECT, state, jwks=self.jwks)
        jobs = Jobs(state)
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

            def tool(name, fail=False, *, session="chat-a", **args):
                params = {"name": name, "arguments": args}
                if session is not None:
                    params["_meta"] = {"openai/session": session}
                result = rpc("tools/call", params)
                self.assertEqual(bool(result.get("isError")), fail, result)
                return result["content"][0]["text"] if fail else json.loads(result["content"][0]["text"])

            init = rpc("initialize", {"protocolVersion": "2025-11-25", "capabilities": {},
                                      "clientInfo": {"name": "production-contract-fixture", "version": "1"}})
            headers["MCP-Protocol-Version"] = init["protocolVersion"]
            tools = {item["name"]: item for item in rpc("tools/list", {})["tools"]}
            mutations = {"visual_exchange", "submit_terminal_job", "cancel_job", "reconcile_job",
                         "register_artifact", "maintenance_update", "maintenance_rollback", "memory_record"}
            self.assertEqual(set(tools), mutations | {
                "health", "operational_diagnostics", "list_jobs", "get_job_status", "get_job_evidence",
                "get_artifact", "methodology_context", "maintenance_status", "github_context", "memory_context",
                "memory_suggest", "skill_context"})
            self.assertEqual(set(tools["skill_context"]["inputSchema"]["properties"]), {"name", "explicit"})
            for name, item in tools.items():
                self.assertEqual(item["annotations"]["readOnlyHint"], name not in mutations)
            self.assertEqual(set(tools["github_context"]["inputSchema"]["properties"]), {"repository", "numbers"})
            schema = tools["methodology_context"]["inputSchema"]
            self.assertEqual(set(schema["properties"]), {"expected_revision"})
            self.assertFalse(schema.get("required"))
            response = {"complete": True, "documents": [{"path": "PROJECT_OS.md"}]}
            with patch("project_os_bridge.authenticated.installed_context", return_value=response) as read:
                self.assertEqual(tool("methodology_context"), response)
                read.assert_called_once_with(expected_revision=None)
                tool("methodology_context", expected_revision="a" * 40)
                read.assert_called_with(expected_revision="a" * 40)
            self.assertEqual(tools["health"]["inputSchema"].get("properties", {}), {})
            for tool_name in ("memory_context", "memory_record", "memory_suggest"):
                fields = tools[tool_name]["inputSchema"]["properties"]
                self.assertFalse(set(fields) & {"repository", "shared_with"})
                self.assertEqual("project_ref" in fields, tool_name == "memory_context")
            guidance = tools["submit_terminal_job"]["description"]
            for term in ("--record", "CONSENT", "RECORDING", "COMPLETE", "PARTIAL"):
                self.assertIn(term, guidance)
            submit_schema = tools["submit_terminal_job"]["inputSchema"]
            self.assertEqual(set(submit_schema["required"]), {"command", "cwd", "request_key"})
            stdin_schema = submit_schema["properties"]["stdin"]
            self.assertEqual({option["type"] for option in stdin_schema["anyOf"]}, {"string", "null"})
            self.assertIn("INVALID_TOOL_ARGUMENT", tool("submit_terminal_job", True, command=["true"],
                          cwd=str(workspace), request_key="object-stdin", stdin={"fragments": []}))
            android = {"command": ["true"], "cwd": str(workspace), "request_key": "auto"}
            for invalid in ({}, {"usb_id": "auto", "emulator": "auto"}):
                self.assertIn("ANDROID_SELECT_ONE_TARGET", tool("submit_terminal_job", True,
                              android_qa=dict(invalid, package="org.example.qa"), **android))
            target = {"package": "org.example.qa", "emulator": "auto"}
            pin = dict(target, emulator="emulator-5554", instance="a" * 64)
            with patch("project_os_bridge.authenticated.pin_target", return_value=pin) as resolve:
                queued = tool("submit_terminal_job", android_qa=target, **android)
                tool("cancel_job", job_id=queued["job_id"])
                replay = tool("submit_terminal_job", android_qa=target, **android)
                self.assertEqual(queued["job_id"], replay["job_id"])
                self.assertTrue(replay["reused"])
                resolve.assert_called_once_with(target)
                self.assertIn("REQUEST_KEY_CONFLICT", tool("submit_terminal_job", True,
                              android_qa={"package": "org.example.qa", "usb_id": "auto"}, **android))
            with patch("project_os_bridge.authenticated.pin_target", side_effect=lambda spec: spec) as resolve:
                for retired in ({"action": "explore", "limit": 1}, {"action": "interact"}):
                    old = dict(target, actions={"installed": retired})
                    self.assertIn("INVALID_TOOL_ARGUMENT", tool("submit_terminal_job", True,
                                  android_qa=old, command=["true"], cwd=str(workspace), request_key="legacy"))
                resolve.assert_not_called()
                observe = dict(target, actions={"installed": {"action": "observe", "source": "play"}})
                viewer = tool("submit_terminal_job", android_qa=observe, command=["true"], cwd=str(workspace),
                              request_key="observe", visual_ttl_ms=30000)
                resolve.assert_called_once_with(observe)
                tool("cancel_job", job_id=viewer["job_id"])
            flag = submit_schema["properties"]["create_cwd"]
            self.assertEqual(flag["type"], "boolean")
            self.assertIs(flag["default"], False)
            new = self.root / "new-cwd"
            tool("submit_terminal_job", True, command=["true"], cwd=str(new),
                 request_key="bad-flag", create_cwd="true")
            created = tool("submit_terminal_job", command=["pwd"], cwd=str(new),
                           request_key="new-cwd", create_cwd=True, stdin=None)
            self.assertFalse(new.exists())
            run_pending(jobs, enabled=self.verifier.enabled)
            self.assertEqual(tool("get_job_status", job_id=created["job_id"])["exit_code"], 0)
            self.assertEqual(tool("get_job_evidence", job_id=created["job_id"],
                                  stream="stdout")["log"]["text"], str(new) + "\n")

            with patch("project_os_bridge.authenticated.installed_receipt", return_value={
                    "sha": "a" * 40, "wheel_sha256": "b" * 64}):
                from contextlib import closing
                import sqlite3
                with closing(sqlite3.connect(jobs.db)) as blocker:
                    blocker.execute("BEGIN EXCLUSIVE")
                    busy = tool("health")
                self.assertEqual((busy["status"], busy["execution_scope"]), ("limited", "queue_busy"))
                self.assertFalse(busy["execution_ready"])
                self.assertFalse(busy["maintenance_available"])
                self.assertEqual(busy["recovery"], {"action": "retry_health", "unconfirmed_process_trees": None})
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
            self.check_shared_memory(tool, jobs)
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

    def check_shared_memory(self, tool, jobs):
        """Exercise a fresh CLI process in each direction using only the fixture's state."""
        from project_os_bridge import admin

        (self.root / "service").mkdir(mode=0o700, exist_ok=True)
        config = self.root / "oauth.json"
        config.write_text(json.dumps(dict(issuer=ISSUER, resource=RESOURCE, subject=SUBJECT)))
        config.chmod(0o600)
        checkout = self.root / "checkout"
        subprocess.run(["git", "init", "-q", str(checkout)], check=True)
        subprocess.run(["git", "remote", "add", "origin", "https://github.com/owner/repo.git"],
                       cwd=checkout, check=True)

        backend = self.root / "backend"
        subprocess.run(["git", "init", "-q", str(backend)], check=True)
        subprocess.run(["git", "remote", "add", "origin", "https://github.com/owner/api"], cwd=backend, check=True)

        def cli(verb, *args, entry=None, repo=None, fail=False, folder=checkout):
            program = ("import sys; sys.path.insert(0, sys.argv.pop(1)); "
                       "from project_os_bridge.admin import main; main()")
            reply = subprocess.run([sys.executable, "-I", "-B", "-c", program,
                                    str(Path(admin.__file__).parents[1]), "--root", str(self.root),
                                    "memory", verb, *([repo] if repo else []), *args], cwd=folder,
                                   env={k: v for k, v in os.environ.items() if k != "PROJECT_OS_JOB_EVIDENCE"},
                                   input=json.dumps(entry), capture_output=True, text=True, timeout=20)
            if fail:
                self.assertNotEqual(reply.returncode, 0)
                self.assertEqual(reply.stdout, "")
                return reply.stderr
            self.assertEqual(reply.returncode, 0, reply.stderr)
            return json.loads(reply.stdout)

        first = dict(request_key="mcp-1", expected_version=0, topic="handoff", kind="handoff",
                     summary="Artifact registered", next_step="Verify the digest")
        from contextlib import chdir
        from types import SimpleNamespace

        def assign(operation):
            terminal = Mock()
            terminal.isatty.return_value = True
            if operation == "unbind":
                terminal.readline.return_value = "Store\n"
            else:
                terminal.readline.side_effect = AssertionError("Saving must not prompt for the name again")
            maintenance = admin.Maintenance(self.root, self.root)
            with chdir(checkout), patch("sys.stdin", terminal), patch("sys.stderr", terminal), patch.dict(os.environ):
                os.environ.pop("PROJECT_OS_JOB_EVIDENCE", None)
                args = SimpleNamespace(operation=operation, name="Store", paths=[checkout, backend])
                return admin.project_memory(args, self.verifier.subject, self.verifier.state_dir, maintenance)

        config = assign("bind")
        self.assertEqual(set(config), {"project_ref"})
        ref = config["project_ref"]
        self.assertIn("MEMORY_CHAT_REQUIRED", tool("memory_context", True, session=None, **config))
        for session in ("chat-a", "chat-b"):
            error = tool("memory_context", True, session=session)
            self.assertIn("MEMORY_PROJECT_REQUIRED", error)
            self.assertNotIn(RESOURCE, error)
        self.assertEqual(tool("memory_context", **config)["version"], 0)
        for field in ("chat", "binding", "resource", "repository", "shared_with"):
            tool("memory_context", True, **{field: "other"})
        tool("memory_context", True, refresh_issues=True)
        for method, fields in (("record", {"entry": first}),
                               ("suggest", {"excerpts": {"fragments": ["Decisión: una"]}})):
            self.assertIn("UNKNOWN_TOOL_ARGUMENT", tool("memory_" + method, True, repository="owner/api", **fields))
        for verb in ("read", "write", "suggest"):
            self.assertIn("MEMORY_REPOSITORY_MISMATCH", cli(verb, repo="owner/other", fail=True))
        self.assertIn("LOCAL_CONFIRMATION", cli("bind", "Store", fail=True))
        self.assertEqual(tool("memory_record", entry=first)["version"], 1)
        fresh = tool("memory_context", session="chat-b", **config)
        self.assertEqual(fresh["entries"][0]["summary"], first["summary"])
        note, = cli("read")["entries"]
        self.assertEqual(note["surface"], "mcp")
        self.assertEqual(note["summary"], first["summary"])
        self.assertNotIn("job", note)
        self.assertNotIn("binary-input", json.dumps(note))
        self.assertNotIn("output.bin", json.dumps(note))
        second = dict(request_key="cli-2", expected_version=1, topic="verification", kind="validation",
                      summary="Digest verified", related=[1])
        self.assertEqual(cli("write", entry=second, folder=backend)["version"], 2)
        delta = tool("memory_context", session="chat-c", project_ref=ref, after=1)
        self.assertEqual(delta["next_after"], 2)
        update, = delta["entries"]
        self.assertEqual((update["surface"], update["related"]), ("cli", [1]))
        self.assertTrue(tool("memory_record", entry=second)["reused"])
        self.assertIn("MEMORY_VERSION_CONFLICT", tool("memory_record", True,
                                                   entry={**first, "request_key": "new"}))
        tool("memory_context", True, after=True)
        search = {"query": "verified", "depth": 1, "max_tokens": 2000}
        hits = tool("memory_context", search=search)
        self.assertEqual(hits, cli("read", "--query", "verified", "--depth", "1", "--max-tokens", "2000"))
        self.assertEqual([e["version"] for e in hits["entries"]], [2, 1])
        self.assertEqual(hits["entries"][1]["via"]["origin"], "declared")
        adaptive = {"query": "evidencia verified"}
        auto = tool("memory_context", search=adaptive)
        self.assertEqual(auto, cli("read", "--query", adaptive["query"]))
        self.assertEqual([e["version"] for e in auto["entries"]], [2, 1])
        self.assertEqual(auto["entries"][1]["via"]["origin"], "declared")
        direct = tool("memory_context", search={**adaptive, "depth": 0})
        self.assertEqual(direct, cli("read", "--query", adaptive["query"], "--depth", "0"))
        self.assertEqual(len(direct["entries"]), 1)
        wide = {"query": "handoff registration pending"}
        self.assertEqual(cli("read", "--query", wide["query"])["entries"], [])
        extra = tool("memory_context", search={**wide, "expand": True})
        self.assertEqual(extra, cli("read", "--query", wide["query"], "--expand"))
        self.assertTrue(extra["entries"][0]["expanded"])
        self.assertEqual(extra["entries"][0]["version"], 1)
        tool("memory_context", True, search={**wide, "expand": 1})
        tool("memory_context", True, search=search, after=0)
        tool("memory_context", True, search={**search, "depth": True})
        excerpts = {"fragments": ["Decisión: preservar el original", "Unlabeled"]}
        preview = tool("memory_suggest", excerpts=excerpts)
        self.assertEqual(preview, cli("suggest", entry=excerpts))
        self.assertEqual(preview["candidates"][0]["kind"], "decision")
        selected = {"fragments": ["Se conservará la comprobación"],
                    "selections": [{"fragment": 0, "topic": "verification", "kind": "decision"}]}
        reviewed = tool("memory_suggest", excerpts=selected)
        self.assertEqual(reviewed, cli("suggest", entry=selected))
        self.assertEqual(reviewed["candidates"][0]["compare"], {"origin": "declared", "version": 2})
        self.assertEqual(extra["search"]["reranker"], "missing")
        self.assertTrue(extra["search"]["needs_verification"])
        self.assertEqual(cli("read", "--after", "2")["entries"], [])
        hidden = "not-for-the-response"
        error = tool("memory_record", True,
                     entry={**first, "summary": "password=" + hidden})
        self.assertNotIn(hidden, error)

        self.assertEqual(cli("read", "--after", "0"), cli("read", "--after", "0", folder=backend))
        self.assertEqual(cli("read")["version"], 2)

        # A nested CLI cannot switch to a different repository just by changing its cwd.
        from project_os_bridge.worker import run_pending
        other = self.root / "other"
        subprocess.run(["git", "init", "-q", str(other)], check=True)
        subprocess.run(["git", "remote", "add", "origin", "https://github.com/owner/other.git"],
                       cwd=other, check=True)
        program = ("import sys; sys.path.insert(0, sys.argv.pop(1)); "
                   "from project_os_bridge.admin import main; main()")
        cli_memory = [sys.executable, "-I", "-B", "-c", program, str(Path(admin.__file__).parents[1]),
                      "--root", str(self.root), "memory"]
        for path, repo, expected in ((checkout, "owner/repo", 0), (backend, "owner/api", 0), (other, "owner/other", 2)):
            command = cli_memory + ["read", repo]
            reply = tool("submit_terminal_job", command=command, cwd=str(path), request_key="scope-" + path.name)
            run_pending(jobs, enabled=self.verifier.enabled)
            self.assertEqual(tool("get_job_status", job_id=reply["job_id"])["exit_code"], expected)
            if expected:
                failure = tool("get_job_evidence", job_id=reply["job_id"], stream="stderr")["log"]["text"]
                self.assertIn("MEMORY_REPOSITORY_MISMATCH", failure)

        # A Job must be able to pass a JSON excerpt to the CLI as literal UTF-8 stdin.
        preview = cli_memory + ["suggest"]
        job = tool("submit_terminal_job", command=preview, cwd=str(checkout), request_key="project-suggest",
                   stdin=json.dumps(selected, ensure_ascii=False))["job_id"]
        run_pending(jobs, enabled=self.verifier.enabled)
        self.assertEqual(tool("get_job_status", job_id=job)["exit_code"], 0)
        result = tool("get_job_evidence", job_id=job, stream="stdout")["log"]["text"]
        self.assertEqual(json.loads(result), tool("memory_suggest", excerpts=selected))

        # The queued command keeps its original grant even after a fresh assignment to the same checkout.
        command = cli_memory + ["read", "owner/repo"]
        pending = tool("submit_terminal_job", command=command, cwd=str(checkout), request_key="old-grant")
        assign("unbind")
        self.assertIn("MEMORY_PROJECT_REQUIRED", tool("memory_context", True))
        replacement = assign("bind")["project_ref"]
        self.assertIn("MEMORY_PROJECT_REQUIRED",
                      tool("memory_context", True, project_ref=ref))
        self.assertEqual(tool("memory_context", project_ref=replacement)["version"], 2)
        run_pending(jobs, enabled=self.verifier.enabled)
        self.assertEqual(tool("get_job_status", job_id=pending["job_id"])["exit_code"], 2)
        error = tool("get_job_evidence", job_id=pending["job_id"], stream="stderr")["log"]["text"]
        self.assertIn("MEMORY_PROJECT_REQUIRED", error)
        self.assertEqual(tool("memory_context")["version"], 2)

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

    def test_guide_and_dependencies_require_access_before_and_after_read(self):
        diagnostic = Mock()
        guide = {"name": "gws-drive", "untrusted_content": True, "content": "Selected guide only",
                 "dependencies": [{"name": "gws-shared", "content": "Shared prerequisite", "untrusted_content": True}]}
        diagnostic.skill_context.return_value = guide
        app = build_http_app(self.verifier, Jobs(self.root), diagnostics=diagnostic)
        request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                   "params": {"name": "skill_context", "arguments": {"name": guide["name"]}}}
        headers = {"Accept": "application/json, text/event-stream",
                   "Authorization": "Bearer " + self.token()}
        with TestClient(app, base_url="http://127.0.0.1:8765") as client:
            self.assertEqual(client.post("/mcp", json=request).status_code, 401)
            diagnostic.skill_context.assert_not_called()
            reply = client.post("/mcp", headers=headers, json=request).json()["result"]
            self.assertEqual(json.loads(reply["content"][0]["text"]), guide)
            diagnostic.skill_context.assert_called_once_with(guide["name"], explicit=False)
            request["params"]["arguments"]["explicit"] = True
            reply = client.post("/mcp", headers=headers, json=request).json()["result"]
            self.assertEqual(json.loads(reply["content"][0]["text"]), guide)
            diagnostic.skill_context.assert_called_with(guide["name"], explicit=True)
            diagnostic.skill_context.side_effect = lambda name, **kwargs: self.flag.unlink() or guide
            reply = client.post("/mcp", headers=headers, json=request).json()["result"]
            self.assertTrue(reply["isError"])
            self.assertIn("DENIED", reply["content"][0]["text"])
            self.assertNotIn(guide["content"], json.dumps(reply))
            self.assertNotIn("Shared prerequisite", json.dumps(reply))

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
