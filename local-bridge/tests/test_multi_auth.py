"""Real signing, MCP and local TLS with synthetic providers and private test data."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import socket
import ssl
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric import rsa
import httpx
import jwt
from starlette.testclient import TestClient
import uvicorn

from project_os_bridge import memory_scope, operators
from project_os_bridge.artifacts import Artifacts
from project_os_bridge.authenticated import build_http_app, tls_options
from project_os_bridge.core import Jobs
from project_os_bridge.maintenance import save, TUNNEL_CONTROLS
from project_os_bridge.readiness import read_metadata, verify_metadata
from project_os_bridge.service_setup import generate_tls
from project_os_bridge.workos_auth import BROWSER_ACCESS, CLIENT_ID, JWKS, Verifier, load_config, validate_issuer


FIRST, SECOND = "https://first.authkit.app", "https://second.authkit.app"
A, B, C = "user_alpha", "user_beta", "user_gamma"
PRIMARY = "https://api.openai.com/v1/mcp/fixture"
SHARED, EXPLICIT, B1, B2, C1, OTHER_A = (PRIMARY + "_" + str(i) for i in range(6))
IDENTITIES = {PRIMARY: (FIRST, A), SHARED: (FIRST, A), EXPLICIT: (FIRST, A),
              B1: (FIRST, B), B2: (FIRST, B), C1: (SECOND, C), OTHER_A: (SECOND, A)}
PORTS = dict(zip(IDENTITIES, range(8765, 8765 + len(IDENTITIES)), strict=True))


class AuthFixture(unittest.TestCase):
    restricted_users = ()

    @classmethod
    def setUpClass(cls):
        cls.keys = {issuer: rsa.generate_private_key(public_exponent=65537, key_size=2048)
                    for issuer in (FIRST, SECOND)}

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.service, self.state = self.root / "service", self.root / "state"
        self.service.mkdir(mode=0o700)
        self.state.mkdir(mode=0o700)
        self.jobs = Jobs(self.state)
        save(self.root / "oauth.json", dict(resource=PRIMARY, issuer=FIRST, subject=A))
        self.verifier = load_config(self.root / "oauth.json", self.state)
        self.registry = self.service / "tunnels.json"
        extra = {url: dict(key="synthetic-runtime-" + str(i), issuer=issuer, subject=subject)
                 for i, (url, (issuer, subject)) in enumerate(IDENTITIES.items()) if url != PRIMARY}
        extra[SHARED] = "synthetic-legacy-key"
        save(self.registry, extra)
        for issuer, subject in set(IDENTITIES.values()) - {(FIRST, A)}:
            operators.configure(self.root, issuer, subject, restricted=subject in self.restricted_users)
        (self.state / BROWSER_ACCESS).touch(mode=0o600)
        save(self.state / TUNNEL_CONTROLS, {url: dict(name="", enabled=True, browser=True) for url in IDENTITIES})

        def fetch(jwks):
            # Identical kid across two providers with distinct signing keys.
            key = self.keys[jwks.url.removesuffix("/oauth2/jwks")]
            public = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
            return {"keys": [dict(public, kid="common", use="sig", alg="RS256")]}

        self.enterContext(patch.object(JWKS, "fetch", fetch))

    def headers(self, url, *, signer=None, **overrides):
        now = int(time.time())
        issuer, subject = IDENTITIES[url]
        claims = dict(iss=issuer, sub=subject, aud=url, client_id=CLIENT_ID, scope="openid",
                      sid="fixture", jti="fixture", iat=now, exp=now + 120)
        claims.update(overrides)
        token = jwt.encode(claims, self.keys[signer or issuer], algorithm="RS256", headers={"kid": "common"})
        return {"Accept": "application/json, text/event-stream", "Authorization": "Bearer " + token,
                "MCP-Protocol-Version": "2025-11-25"}

    def client(self):
        listeners = {port: url for url, port in PORTS.items() if url != PRIMARY}
        return TestClient(build_http_app(self.verifier, self.jobs, listeners=listeners))

    def call(self, client, url, tool, *, errors=(), status=200, **arguments):
        params = {"name": tool, "arguments": arguments, "_meta": {"openai/session": "fixture"}}
        reply = client.post(f"https://127.0.0.1:{PORTS[url]}/mcp", headers=self.headers(url),
                            json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params})
        self.assertEqual(reply.status_code, status)
        if status != 200:
            return
        result = reply.json()["result"]
        self.assertEqual(bool(result.get("isError")), bool(errors), result)
        content = result["content"][0]["text"]
        if errors:
            self.assertTrue(any(code in content for code in errors), content)
            return
        return json.loads(content)


class MultiAuthTests(AuthFixture):
    def test_concurrent_jobs_and_restart_keep_ownership_by_issuer_and_subject(self):
        work = self.root / "project"
        work.mkdir(mode=0o700)
        request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                   "params": {"name": "submit_terminal_job", "arguments": {
                       "command": ["true"], "cwd": str(work), "request_key": "same-request"}}}

        def submit(url):
            origin = f"https://127.0.0.1:{PORTS[url]}"
            metadata = client.get(origin + "/.well-known/oauth-protected-resource/mcp").json()
            self.assertEqual(metadata["resource"], url)
            self.assertEqual(metadata["authorization_servers"], [IDENTITIES[url][0]])
            reply = client.post(origin + "/mcp", json=request, headers=self.headers(url))
            self.assertEqual(reply.status_code, 200)
            result = reply.json()["result"]
            self.assertFalse(result.get("isError"), result)
            return json.loads(result["content"][0]["text"])["job_id"]

        with self.client() as client, ThreadPoolExecutor(max_workers=4) as pool:
            ids = dict(zip(IDENTITIES, pool.map(submit, IDENTITIES), strict=True))
        self.assertEqual(ids[PRIMARY], ids[SHARED])
        self.assertEqual(ids[PRIMARY], ids[EXPLICIT])
        self.assertEqual(ids[B1], ids[B2])
        self.assertEqual(len(set(ids.values())), 4)
        self.verifier = load_config(self.root / "oauth.json", self.state)
        self.jobs = Jobs(self.state, create=False)
        with self.client() as client:
            for url in IDENTITIES:
                self.assertEqual(submit(url), ids[url])
        with self.jobs.transaction() as db:
            owners = dict(db.execute("SELECT id, principal FROM jobs"))
        self.assertEqual(owners[ids[PRIMARY]], A)
        self.assertEqual(len(set(owners.values())), 4)

    def test_cross_identity_audience_and_signature_denied(self):
        with self.client() as client:
            for url, changes in [(B1, dict(sub=A)), (C1, dict(iss=FIRST)), (C1, dict(signer=FIRST)),
                                 (SHARED, dict(aud=PRIMARY)), (OTHER_A, dict(iss=FIRST, signer=FIRST)),
                                 (B2, dict(aud=[B1, B2]))]:
                with self.subTest(url=url, changes=changes):
                    reply = client.post(f"https://127.0.0.1:{PORTS[url]}/mcp", headers=self.headers(url, **changes),
                                        json={"jsonrpc": "2.0", "method": "tools/list", "id": 1})
                    self.assertEqual(reply.status_code, 401)

    def test_no_implicit_fallback_or_foreign_key_cache(self):
        self.assertIs(self.verifier.jwks, self.verifier.for_resource(B1).jwks)
        self.assertIsNot(self.verifier.jwks, self.verifier.for_resource(C1).jwks)
        with self.assertRaises(ValueError):
            Verifier(SECOND, C1, C, self.state, jwks=self.verifier.jwks)
        for name in ("-prefix", "suffix-", "a" * 64, "double.label"):
            with self.assertRaises(ValueError):
                validate_issuer(f"https://{name}.authkit.app")
        self.registry.unlink()
        with self.assertRaises(ValueError):
            self.verifier.for_resource(C1)

    def test_real_loopback_tls_readiness_and_mcp_for_another_issuer(self):
        generate_tls(self.service)
        tls = tls_options(self.service / "server.pem", self.service / "server-key.pem")
        context = ssl.create_default_context(cafile=str(self.service / "ca.pem"))
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
            app = build_http_app(self.verifier, self.jobs, listeners={port: C1})
            server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_config=None, **tls))
            thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
            thread.start()
            try:
                deadline = time.monotonic() + 10
                while thread.is_alive() and not server.started and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertTrue(server.started)
                metadata = read_metadata(context, port)
                verify_metadata(metadata, self.verifier, resource=C1)
                with self.assertRaises(RuntimeError):
                    verify_metadata(dict(metadata, authorization_servers=[FIRST]), self.verifier, resource=C1)
                with httpx.Client(verify=context, trust_env=False) as client:
                    for url, status in ((C1, 200), (PRIMARY, 401)):
                        response = client.post(f"https://127.0.0.1:{port}/mcp", headers=self.headers(url),
                                               json={"jsonrpc": "2.0", "method": "tools/list", "id": 1})
                        self.assertEqual(response.status_code, status)
            finally:
                server.should_exit = True
                thread.join(timeout=10)
                self.assertFalse(thread.is_alive())


class RestrictedAuthTests(AuthFixture):
    restricted_users = (B,)

    def test_aliases_enforce_the_same_tool_grants_and_revocation(self):
        with self.jobs.transaction() as db:
            project = memory_scope.configure_project(db, A, "Private", ["team/owner"])
        maintenance = dict(expected_sha="a" * 40, target_sha="b" * 40, wheel_sha256="c" * 64,
                           request_key="test-operation")
        forbidden = {
            "maintenance_update": dict(maintenance, ci_run_id=7),
            "maintenance_rollback": maintenance,
            "maintenance_status": {"request_key": "test-operation"},
            "operational_diagnostics": {"section": "integrations"},
            "github_context": {"repository": "team/owner", "numbers": [1]},
            "memory_context": project,
            "skill_context": {"name": "fixture"},
        }
        with self.client() as client, patch("project_os_bridge.authenticated.read_context") as github:
            for url in (B1, B2):
                listing = client.post(f"https://127.0.0.1:{PORTS[url]}/mcp", headers=self.headers(url),
                                      json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
                names = {tool["name"] for tool in listing.json()["result"]["tools"]}
                self.assertTrue({"health", "methodology_context", "submit_terminal_job"} <= names)
                self.assertFalse(names.intersection(forbidden))
                self.assertFalse(self.call(client, url, "health")["maintenance_available"])
                self.assertEqual(self.call(client, url, "list_jobs")["jobs"], [])
                for name, args in forbidden.items():
                    with self.subTest(url=url, tool=name):
                        self.call(client, url, name, errors=("DENIED",), **args)
            github.assert_not_called()
            with patch("project_os_bridge.authenticated.installed_context", return_value={"complete": True}) as method:
                self.assertTrue(self.call(client, B2, "methodology_context")["complete"])
                method.assert_called_once_with(expected_revision=None, official_only=True)
            self.call(client, C1, "maintenance_rollback", errors=("DENIED",), **maintenance)
            self.assertEqual(self.call(client, PRIMARY, "memory_context", **project)["project"], "Private")
            # Leave both tunnel grants in place. Revoking the operator alone must fence both aliases.
            operators.configure(self.root, FIRST, B, restricted=True, revoked=True)
            for url in (B1, B2):
                self.call(client, url, "list_jobs", status=403)
            self.assertEqual(self.call(client, C1, "list_jobs")["jobs"], [])

    def test_private_jobs_and_artifacts_remain_owned_by_their_operator(self):
        job_id = self.jobs.submit(A, ["true"], str(self.root), "private-job")["job_id"]
        source = self.root / "report.txt"
        source.write_text("fixture")
        artifact = Artifacts(self.jobs).register(A, job_id, source.name, None)
        with self.client() as client:
            for url in (B1, B2, C1, OTHER_A):
                self.call(client, url, "get_job_status", job_id=job_id, errors=("JOB_NOT_FOUND", "DENIED"))
                self.call(client, url, "get_artifact", artifact_id=artifact["artifact_id"],
                          errors=("ARTIFACT_NOT_FOUND", "DENIED"))
            result = self.call(client, EXPLICIT, "get_artifact", artifact_id=artifact["artifact_id"])
            self.assertEqual(result["sha256"], artifact["sha256"])
