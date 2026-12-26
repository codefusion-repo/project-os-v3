from contextlib import nullcontext
import json
import os
import shutil
import ssl
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from project_os_bridge.service_setup import prepare_service, generate_tls, write_new
from project_os_bridge.supervised import commands, stop_child
from project_os_bridge.core import Jobs
from project_os_bridge.github_context import read_context
from project_os_bridge.worker import run_pending


class ServiceSetupTests(unittest.TestCase):
    def service_fixture(self):
        from project_os_bridge.setup_instance import initialize
        from test_setup_instance import outside_git_tempdir

        root = Path(self.enterContext(outside_git_tempdir())).resolve() / "instance"
        with patch("project_os_bridge.lifecycle.exclusive_lifecycle", side_effect=nullcontext):
            initialize(root, "https://fixture.authkit.app", "https://api.openai.com/v1/mcp/tunnel_fixture", "user_fixture")
        tunnel = root / "tunnel-client"
        write_new(tunnel, b"#!/bin/sh\nexit 0\n")
        tunnel.chmod(0o700)
        with patch("project_os_bridge.lifecycle.exclusive_lifecycle", side_effect=nullcontext), \
                patch.object(sys, "base_prefix", "/synthetic-base"):
            prepare_service(root, tunnel, "synthetic-test-runtime-key")
        return root

    @unittest.skipIf(os.getuid() == 0, "Requires unprivileged user")
    def test_installed_supervisor_command_serves_real_tls_readiness(self):
        import http.client
        import time
        from project_os_bridge.readiness import read_metadata, verify_metadata
        from project_os_bridge.maintenance import save
        from project_os_bridge.supervised import start_bridge
        if not (Path(sys.prefix) / ".project-os-bridge-install.json").is_file():
            self.skipTest("Requires the actual installed wheel and receipt")
        root = self.service_fixture()
        bridge, client, env, client_env, context, verifier = commands(root)
        self.assertNotIn("--port", bridge)
        extra = {verifier.resource + "_second": "synthetic-second-runtime"}
        save(root / "service/tunnels.json", extra)
        child, tunnels = start_bridge(bridge, client, env, client_env, verifier, extra)
        self.addCleanup(child.stderr.close)
        try:
            deadline = time.monotonic() + 25
            while time.monotonic() < deadline:
                self.assertIsNone(child.poll(), "Installed Bridge exited before TLS readiness")
                try:
                    for tunnel in tunnels:
                        verify_metadata(read_metadata(context, tunnel.port), verifier, resource=tunnel.resource)
                    break
                except (OSError, RuntimeError, ValueError):
                    time.sleep(0.2)
            else:
                self.fail("Installed Bridge did not reach TLS readiness")
            connection = http.client.HTTPSConnection("127.0.0.1", 8765, timeout=3, context=context)
            try:
                connection.request("POST", "/mcp", body=b"{}", headers={"Content-Type": "application/json"})
                self.assertEqual(connection.getresponse().status, 401)
            finally:
                connection.close()
        finally:
            stop_child(child, 30)

    @staticmethod
    def executable(path, body):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)
        path.chmod(0o700)

    @unittest.skipIf(os.getuid() == 0, "Requires unprivileged user")
    def test_service_uses_native_and_managed_paths_for_jobs_and_context(self):
        root = self.service_fixture()
        home = root / "home"
        native = home / ".nvm/versions/node/v24/bin"
        local = home / ".local/bin"
        external = home / "custom npm/bin"
        managed = home / ".local/share/project-os-v3/providers"
        config = home / "native gh"
        config.mkdir(parents=True, mode=0o700)
        write_new(config / "hosts.yml", b"synthetic session\n")
        self.executable(native / "node", '#!/bin/sh\nprintf "native Node %s\\n" "$*"\n')
        self.executable(native / "npm", '#!/usr/bin/env node\n')
        self.executable(external / "vercel", '#!/usr/bin/env node\n')
        self.executable(local / "owner-tool", '#!/bin/sh\nprintf "local tool\\n"\n')
        self.executable(native / "python3", '#!/bin/sh\nprintf "native Python\\n"\n')
        self.executable(local / "gh", '''#!/bin/sh
test -f "$GH_CONFIG_DIR/hosts.yml" && test -z "$GH_TOKEN$GH_DEBUG$CONTROL_PLANE_API_KEY" || exit 7
case "$*" in
    *'issues/1/comments?'*) body='[]' ;;
    *'issues/1') body='{"number":1,"title":"Fixture","state":"open","body":null,"comments":0,"url":"https://api.github.com/repos/owner/repo/issues/1","repository_url":"https://api.github.com/repos/owner/repo"}' ;;
    *'issues/2') printf 'HTTP/2.0 403 Forbidden\\r\\n\\r\\n{}'; exit 1 ;;
    *) body='{}' ;;
esac
printf 'HTTP/2.0 200 OK\\r\\n\\r\\n%s' "$body"
''')
        for executable in ("jdk/bin/javac", "flutter/bin/flutter", "android/cmdline-tools/latest/bin/sdkmanager", "gradle/bin/gradle", "unity/bin/unity"):
            self.executable(managed / executable, "#!/bin/sh\nexit 0\n")
        with patch.dict(os.environ, {"HOME": str(home), "PATH": f".:{native}::{local}:{external}:relative:/usr/bin:/bin",
                                     "GH_CONFIG_DIR": str(config), "GH_TOKEN": "fixture", "GH_DEBUG": "api",
                                     "CONTROL_PLANE_API_KEY": "ambient-fixture"}, clear=True):
            _, _, env, tunnel_env, _, _ = commands(root)
        paths = env["PATH"].split(os.pathsep)
        self.assertTrue(all(os.path.isabs(p) for p in paths))
        self.assertEqual(paths[-1], str(Path(sys.prefix) / "bin"))
        for directory in ("aws/bin", "oci/cli-bin", "gcloud/bin", "flutter/bin", "jdk/bin", "android/cmdline-tools/latest/bin", "android/platform-tools", "gradle/bin", "unity/bin"):
            self.assertIn(str(managed / directory), paths)
        self.assertEqual(env["JAVA_HOME"], str(managed / "jdk"))
        self.assertEqual(env["ANDROID_HOME"], str(managed / "android"))
        self.assertEqual(env["ANDROID_SDK_ROOT"], str(managed / "android"))
        self.assertEqual(tunnel_env["PATH"], "/usr/bin:/bin")
        for name in ("GH_CONFIG_DIR", "GH_TOKEN", "GH_DEBUG"):
            self.assertNotIn(name, tunnel_env)
        for name in ("CONTROL_PLANE_API_KEY", "CONTROL_PLANE_TUNNEL_ID", "GH_TOKEN", "GH_DEBUG"):
            self.assertNotIn(name, env)
        # Installation after service startup is visible through its existing PATH.
        self.executable(managed / "npm/bin/codex", '#!/usr/bin/env node\n')
        for executable in ("aws/bin/aws", "oci/bin/oci", "gcloud/bin/gcloud"):
            self.executable(managed / executable, "#!/bin/sh\nprintf 'fixture cloud CLI\\n'\n")
        (managed / "oci/cli-bin").mkdir()
        (managed / "oci/cli-bin/oci").symlink_to("../bin/oci")
        for executable in ("python", "python3", "pip"):
            self.executable(managed / "oci/bin" / executable, "#!/bin/sh\nexit 99\n")
            if executable != "python3":
                self.executable(native / executable, "#!/bin/sh\nexit 0\n")
        cwd = root / "workspace"
        cwd.mkdir()
        self.executable(cwd / "gh", "#!/bin/sh\nexit 99\n")
        with patch.dict(os.environ, env, clear=True):
            self.assertEqual(shutil.which("gh"), str(local / "gh"))
            result = read_context("owner/repo", [1, 2])
            self.assertTrue(result["issues"][1]["complete"])
            self.assertEqual(result["issues"][2]["issue"]["error"], "GH_FORBIDDEN")
            jobs = Jobs(root / "state")
            ident = jobs.submit("user_fixture", 'npm --version && vercel && codex && owner-tool && python && python3 && pip && '
                                'test -z "$CONTROL_PLANE_API_KEY$CONTROL_PLANE_TUNNEL_ID" && '
                                'gh api repos/owner/repo/issues/1 && aws && oci && gcloud', str(cwd), "native-tools")["job_id"]
            run_pending(jobs, enabled=lambda: True)
            self.assertEqual(jobs.get("user_fixture", ident)["exit_code"], 0)
            stdout = jobs.evidence("user_fixture", ident, "stdout", 0, 1024)["log"]["text"]
            self.assertIn("native Node " + str(native / "npm"), stdout)
            self.assertIn("native Node " + str(external / "vercel"), stdout)
            self.assertIn("native Node " + str(managed / "npm/bin/codex"), stdout)
            self.assertIn("local tool\nnative Python\nHTTP/2.0 200 OK", stdout)
            self.assertEqual(stdout.count("fixture cloud CLI"), 3)

            self.executable(managed / "node/bin/node", '#!/bin/sh\nprintf "managed Node %s\\n" "$*"\n')
            self.executable(managed / "node/bin/npm", '#!/usr/bin/env node\n')
            ident = jobs.submit("user_fixture", "npm --version && codex", str(cwd), "managed-node")["job_id"]
            run_pending(jobs, enabled=lambda: True)
            self.assertEqual(jobs.get("user_fixture", ident)["exit_code"], 0)
            stdout = jobs.evidence("user_fixture", ident, "stdout", 0, 1024)["log"]["text"]
            self.assertIn("managed Node " + str(managed / "node/bin/npm"), stdout)
            self.assertIn("managed Node " + str(managed / "npm/bin/codex"), stdout)

    @unittest.skipIf(os.getuid() == 0, "Requires unprivileged user")
    def test_installed_delivery_clients_execute_by_name_in_a_terminal_job(self):
        clients = ("project-os-drive", "project-os-resend")
        bin_dir = Path(sys.prefix) / "bin"
        if not all((bin_dir / client).is_file() for client in clients):
            self.skipTest("Requires the installed candidate wheel and console scripts")
        root = self.service_fixture()
        with patch.dict(os.environ, {"HOME": str(root), "PATH": "/usr/bin:/bin"}, clear=True):
            _, _, env, _, _, _ = commands(root)
        jobs = Jobs(root / "state")
        with patch.dict(os.environ, env, clear=True):
            for client in clients:
                with self.subTest(client=client):
                    self.assertEqual(shutil.which(client), str(bin_dir / client))
                    ident = jobs.submit("user_fixture", [client, "--help"], str(root), client)["job_id"]
                    run_pending(jobs, enabled=lambda: True)
                    self.assertEqual(jobs.get("user_fixture", ident)["exit_code"], 0)
                    log = jobs.evidence("user_fixture", ident, "stdout", 0, 1024)["log"]["text"]
                    self.assertIn("usage: " + client, log)

    def test_tls_chain_and_no_overwrite(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d).resolve()
            generate_tls(root)
            from project_os_bridge.authenticated import tls_options
            tls_options(root/"server.pem",root/"server-key.pem")
            context=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            context.load_verify_locations(cafile=str(root/"ca.pem"))
            before=(root/"ca.pem").read_bytes()
            with self.assertRaises(FileExistsError):
                generate_tls(root)
            self.assertEqual((root/"ca.pem").read_bytes(),before)

    @unittest.skipIf(os.getuid()==0,"Requires unprivileged user")
    def test_prepare_preserves_state_and_separates_key(self):
        from test_setup_instance import outside_git_tempdir
        with outside_git_tempdir() as d, patch("project_os_bridge.lifecycle.exclusive_lifecycle", side_effect=nullcontext):
            root=Path(d).resolve()
            state=root/"state"
            state.mkdir(mode=0o700)
            config={"issuer":"https://fixture.authkit.app","resource":"https://api.openai.com/v1/mcp/tunnel_fixture","subject":"user_fixture"}
            write_new(root/"oauth.json",json.dumps(config).encode())
            write_new(state/"allow-browser",b"")
            marker=state/"allow-browser"
            key="synthetic-test-runtime-key"
            tunnel=root/"tunnel-client"
            write_new(tunnel,b"#!/bin/sh\nexit 0\n")
            tunnel.chmod(0o700)
            with patch.object(sys,"base_prefix","/synthetic-base"):
                service=prepare_service(root,tunnel,key)
            self.assertTrue(marker.exists())
            self.assertEqual(json.loads((root/"oauth.json").read_text()),config)
            with patch.dict(os.environ, {"INVOCATION_ID": "a" * 32}):
                bridge,cmd,env,tenv,context,_=commands(root)
            self.assertEqual(env["INVOCATION_ID"], "a" * 32)
            self.assertNotIn("INVOCATION_ID", tenv)
            self.assertNotIn(key," ".join(bridge+cmd))
            self.assertNotIn("CONTROL_PLANE_API_KEY",env)
            self.assertEqual(tenv["CONTROL_PLANE_API_KEY"],key)
            self.assertNotIn("HARPOON_ALLOW_PLAINTEXT_HTTP",tenv)
            self.assertIn("https://127.0.0.1:8765/mcp",cmd)
            self.assertEqual(context.verify_mode,ssl.CERT_REQUIRED)
            self.assertTrue(context.check_hostname)
            self.assertEqual((service/"runtime-key").stat().st_mode&0o777,0o600)
            runtime = json.loads((service / "runtime.json").read_text())
            self.assertEqual(runtime, {"tunnel": str(tunnel), "tunnel_id": "tunnel_fixture"})
            with self.assertRaises(FileExistsError), patch.object(sys, "base_prefix", "/synthetic-base"):
                prepare_service(root, tunnel, key)
            (service/"runtime-key").chmod(0o644)
            with self.assertRaises(PermissionError):
                commands(root)

    @unittest.skipIf(os.getuid() == 0, "Requires unprivileged user")
    def test_guided_service_failure_can_retry_without_touching_existing_instance(self):
        from project_os_bridge.setup_instance import initialize
        from test_setup_instance import outside_git_tempdir
        with outside_git_tempdir() as folder, patch("project_os_bridge.lifecycle.exclusive_lifecycle", side_effect=nullcontext):
            root = Path(folder).resolve() / "instance"
            initialize(root, "https://fixture.authkit.app", "https://api.openai.com/v1/mcp/tunnel_fixture", "user_fixture")
            before = (root / "oauth.json").read_bytes()
            tunnel = root / "tunnel-client"
            write_new(tunnel, b"synthetic executable")
            tunnel.chmod(0o700)
            with patch.object(sys, "base_prefix", "/synthetic-base"):
                with patch("project_os_bridge.service_setup.generate_tls", side_effect=OSError("synthetic interruption")):
                    with self.assertRaises(OSError):
                        prepare_service(root, tunnel, "synthetic-only-runtime-key")
                self.assertFalse((root / "service").exists())
                prepared = prepare_service(root, tunnel, "synthetic-only-runtime-key")
                unit = (prepared / "project-os-bridge.service").read_bytes()
                with self.assertRaises(FileExistsError):
                    prepare_service(root, tunnel, "different-synthetic-key")
                self.assertEqual((prepared / "project-os-bridge.service").read_bytes(), unit)
                self.assertEqual((root / "oauth.json").read_bytes(), before)

    def test_initial_jobs_resumes_cuts_without_recreating_historical_state(self):
        from project_os_bridge.service_setup import prepare_initial_jobs
        from project_os_bridge.core import Jobs
        import sqlite3
        for with_logs in (False, True):
            with self.subTest(with_logs=with_logs), tempfile.TemporaryDirectory() as folder:
                state = Path(folder).resolve()
                write_new(state / ".jobs-initializing", b"initial jobs v1\n")
                write_new(state / "jobs.sqlite3", b"")
                if with_logs:
                    (state / "logs").mkdir(mode=0o700)
                prepare_initial_jobs(state)
                self.assertFalse((state / ".jobs-initializing").exists())
                self.assertEqual(Jobs(state, read_only=True).running(), [])
                (state / "jobs.sqlite3").unlink()
                with self.assertRaises(RuntimeError):
                    prepare_initial_jobs(state)
                self.assertFalse((state / "jobs.sqlite3").exists())
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder).resolve()
            (state / "logs").mkdir(mode=0o700)
            write_new(state / "jobs.sqlite3", b"")
            with self.assertRaises(ValueError):
                prepare_initial_jobs(state)
            self.assertFalse((state / ".jobs-initializing").exists())

    def test_initial_jobs_marker_and_schema_are_durable_on_retry(self):
        import errno
        import sqlite3
        from contextlib import closing
        from project_os_bridge import maintenance, service_setup
        from project_os_bridge.core import Jobs
        for cut in ("publish", "before_db", "retire"):
            with self.subTest(cut=cut), tempfile.TemporaryDirectory() as folder:
                state = Path(folder).resolve()
                marker = state / ".jobs-initializing"
                db = state / "jobs.sqlite3"
                if cut == "publish":
                    with patch.object(maintenance, "sync_dir", side_effect=OSError(errno.EIO, "fixture")):
                        with self.assertRaises(OSError):
                            service_setup.prepare_initial_jobs(state)
                    self.assertTrue(marker.exists())
                    self.assertFalse(db.exists())
                elif cut == "before_db":
                    maintenance.save(marker, {"format": 1})
                    with patch.object(service_setup, "sync_dir", side_effect=OSError(errno.EIO, "fixture")):
                        with self.assertRaises(OSError):
                            service_setup.prepare_initial_jobs(state)
                    self.assertTrue(marker.exists())
                    self.assertFalse(db.exists())
                else:
                    maintenance.save(marker, {"format": 1})
                    original = service_setup.sync_dir
                    def fail_retire(path):
                        if not marker.exists():
                            raise OSError(errno.EIO, "fixture")
                        original(path)
                    with patch.object(service_setup, "sync_dir", side_effect=fail_retire):
                        with self.assertRaises(OSError):
                            service_setup.prepare_initial_jobs(state)
                    self.assertFalse(marker.exists())
                    self.assertTrue(db.exists())
                observations = []
                def observe(path):
                    observations.append((marker.exists(), db.exists()))
                    maintenance.sync_dir(path)
                with patch.object(service_setup, "sync_dir", side_effect=observe):
                    service_setup.prepare_initial_jobs(state)
                self.assertFalse(marker.exists())
                if cut != "retire":
                    self.assertEqual(observations[0], (True, False))
                self.assertEqual(observations[-1], (False, True))
                Jobs(state, read_only=True).verify_schema()
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder).resolve()
            Jobs(state)
            db = state / "jobs.sqlite3"
            with closing(sqlite3.connect(db)) as conn:
                conn.execute("ALTER TABLE jobs DROP COLUMN input_digest")
            before = db.read_bytes()
            with self.assertRaises(ValueError):
                service_setup.prepare_initial_jobs(state)
            self.assertEqual(db.read_bytes(), before)

    def test_jobs_request_keys_are_case_sensitive_and_nocase_schema_is_preserved(self):
        import sqlite3
        from contextlib import closing
        from project_os_bridge.core import JOBS_SCHEMA, Jobs
        from project_os_bridge.service_setup import prepare_initial_jobs

        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder).resolve()
            jobs = Jobs(state)
            upper = jobs.submit("operator", "true", folder, "Key")
            lower = jobs.submit("operator", "true", folder, "key")
            self.assertNotEqual(upper["job_id"], lower["job_id"])
            self.assertEqual(jobs.submit("operator", "true", folder, "Key")["job_id"], upper["job_id"])
            prepare_initial_jobs(state)
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder).resolve()
            marker = state / ".jobs-initializing"
            marker.touch(mode=0o600)
            marker.write_bytes(b'{"format": 1}')
            db = state / "jobs.sqlite3"
            db.touch(mode=0o600)
            with closing(sqlite3.connect(db)) as conn:
                tables = JOBS_SCHEMA.split("CREATE INDEX", 1)[0]
                conn.executescript(tables.replace("request_key TEXT", "request_key TEXT COLLATE NOCASE"))
            before = db.read_bytes()
            with self.assertRaisesRegex(ValueError, "Incompatible jobs indexes"):
                prepare_initial_jobs(state)
            self.assertEqual(db.read_bytes(), before)
            self.assertTrue(marker.exists())

    def test_stop_child(self):
        import subprocess
        child=subprocess.Popen([sys.executable,"-c","import time; time.sleep(60)"])
        try:
            stop_child(child,5)
            self.assertIsNotNone(child.poll())
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()

