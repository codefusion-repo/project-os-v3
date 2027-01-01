import unittest
import io
from unittest.mock import patch, Mock
from project_os_bridge.supervised import read_metadata


class ReadinessTests(unittest.TestCase):
    def test_no_redirect(self):
        with patch("project_os_bridge.readiness.http.client.HTTPSConnection") as cls:
            conn=cls.return_value
            conn.getresponse.return_value.status=302
            with self.assertRaises(RuntimeError):
                read_metadata(Mock())
            self.assertEqual(conn.request.call_count,1)
            conn.close.assert_called_once()

    def test_reject_oversized_response(self):
        with patch("project_os_bridge.readiness.http.client.HTTPSConnection") as cls:
            conn=cls.return_value
            conn.getresponse.return_value.status=200
            conn.getresponse.return_value.read.return_value=b"x"*16385
            with self.assertRaises(RuntimeError):
                read_metadata(Mock())
            conn.close.assert_called_once()

class LifecycleTests(unittest.TestCase):
    def invoke(self, metadata, *, fail_tunnel=False, stop_after_launch=False):
        from types import SimpleNamespace
        from threading import Event
        from project_os_bridge.supervised import supervise
        import subprocess
        order=[]
        stop=Event()
        bridge=Mock()
        bridge.stderr=io.BytesIO()
        tunnel=Mock()
        bridge.poll.return_value=None
        tunnel.poll.return_value=None
        failed_tunnel=Mock()
        failed_tunnel.poll.return_value=1
        def spawn(cmd, **kwargs):
            order.append(cmd[0])
            if cmd[0]=="tunnel":
                if fail_tunnel and order.count("tunnel")==1:
                    return failed_tunnel
                if stop_after_launch or fail_tunnel:
                    stop.set()
            return bridge if cmd[0]=="bridge" else tunnel
        def cleanup(tunnel_child, bridge_child):
            order.append("stop-tunnel" if tunnel_child == [tunnel] else "stop-none")
            order.append("stop-bridge" if bridge_child is bridge else "stop-none")
        with patch("socket.socket"), patch("project_os_bridge.supervised.subprocess.Popen",side_effect=spawn), patch("project_os_bridge.supervised.read_metadata",return_value=metadata), patch("project_os_bridge.supervised.stop_children",side_effect=cleanup):
            if metadata["resource"]!="expected":
                with self.assertRaises(RuntimeError):
                    supervise(["bridge"],["tunnel"],{}, {}, Mock(),SimpleNamespace(resource="expected",issuer="issuer"),stop)
            else:
                supervise(["bridge"],["tunnel"],{}, {}, Mock(),SimpleNamespace(resource="expected",issuer="issuer"),stop)
        return order

    def test_invalid_metadata_never_starts_tunnel(self):
        self.assertEqual(self.invoke({"resource":"wrong","authorization_servers":["issuer"]}),["bridge","stop-none","stop-bridge"])

    def test_tunnel_exit_restarts_only_tunnel(self):
        self.assertEqual(self.invoke({"resource":"expected","authorization_servers":["issuer"]},fail_tunnel=True),["bridge","tunnel","tunnel","stop-tunnel","stop-bridge"])

    def test_requested_stop_orders_cleanup(self):
        self.assertEqual(self.invoke({"resource":"expected","authorization_servers":["issuer"]},stop_after_launch=True),["bridge","tunnel","stop-tunnel","stop-bridge"])

    def test_occupied_port_never_spawns(self):
        from threading import Event
        from project_os_bridge.supervised import supervise
        with patch("socket.socket") as sock, patch("project_os_bridge.supervised.subprocess.Popen") as spawn:
            sock.return_value.__enter__.return_value.bind.side_effect = OSError("occupied")
            with self.assertRaises(OSError):
                supervise(["bridge"], ["tunnel"], {}, {}, Mock(), Mock(), Event())
            spawn.assert_not_called()

    def test_one_bridge_independent_clients_and_restart(self):
        from threading import Event
        from types import SimpleNamespace
        from project_os_bridge.supervised import supervise
        stop = Event()
        bridge, first, failed, second = Mock(), Mock(), Mock(), Mock()
        bridge.stderr = io.BytesIO()
        for proc in (bridge, first, second):
            proc.poll.return_value = None
        failed.poll.return_value = 1
        primary = "https://api.openai.com/v1/mcp/tunnel_a"
        extra = primary + "_b"
        verifier = SimpleNamespace(resource=primary, issuer="issuer",
                                   for_resource=lambda url: SimpleNamespace(resource=url, issuer="second"))
        env = {"CONTROL_PLANE_TUNNEL_ID": "tunnel_a", "CONTROL_PLANE_API_KEY": "synthetic-a"}
        launches = []

        def spawn(cmd, **kwargs):
            launches.append((cmd, kwargs))
            if len(launches) == 4:
                stop.set()
            return [bridge, first, failed, second][len(launches) - 1]

        def metadata(context, port):
            return {"resource": primary if port == 8765 else extra,
                    "authorization_servers": ["issuer" if port == 8765 else "second"]}

        with (patch("socket.socket") as sock,
              patch("project_os_bridge.supervised.read_metadata", side_effect=metadata),
              patch("project_os_bridge.supervised.subprocess.Popen", side_effect=spawn),
              patch("project_os_bridge.supervised.time.monotonic", side_effect=range(0, 100, 3)),
              patch.object(stop, "wait")):
            sock.return_value.__enter__.return_value.getsockname.return_value = ("127.0.0.1", 19443)
            supervise(["bridge"], ["client", "--mcp.server-url", "https://127.0.0.1:8765/mcp",
                                   "--mcp.oauth-trusted-origin", "issuer"],
                      {}, env, Mock(), verifier, stop, extra={extra: "synthetic-b"})
        self.assertEqual([cmd[0] for cmd, _ in launches], ["bridge", "client", "client", "client"])
        self.assertEqual(launches[0][1]["env"], {})
        self.assertEqual(launches[1][1]["env"], env)
        self.assertEqual(launches[1][0][-1], "issuer")
        for cmd, kwargs in launches[2:]:
            self.assertEqual(cmd[cmd.index("--mcp.oauth-trusted-origin") + 1], "second")
            self.assertIn("https://127.0.0.1:19443/mcp", cmd)
            self.assertIn("127.0.0.1:0", cmd)
            self.assertNotIn("synthetic-b", cmd)
            self.assertEqual(kwargs["env"], {"CONTROL_PLANE_TUNNEL_ID": "tunnel_a_b",
                                              "CONTROL_PLANE_API_KEY": "synthetic-b"})
        for proc in (bridge, first, second):
            proc.terminate.assert_called_once()

    def test_stop_signals_both_children_before_wait(self):
        from project_os_bridge.supervised import stop_children
        order = []
        tunnel, bridge = Mock(), Mock()
        for name, child in (("tunnel", tunnel), ("bridge", bridge)):
            child.poll.return_value = None
            child.terminate.side_effect = lambda name=name: order.append("signal-" + name)
            child.wait.side_effect = lambda timeout, name=name: order.append("wait-" + name)
        stop_children([tunnel], bridge)
        self.assertEqual(order, ["signal-tunnel", "signal-bridge", "wait-tunnel", "wait-bridge"])

    def test_bridge_cleanup_survives_tunnel_signal_failure(self):
        from project_os_bridge.supervised import stop_children
        tunnel, bridge = Mock(), Mock()
        tunnel.poll.return_value = bridge.poll.return_value = None
        tunnel.terminate.side_effect = OSError("synthetic signal failure")
        with self.assertRaises(OSError):
            stop_children([tunnel], bridge)
        bridge.terminate.assert_called_once()
        bridge.wait.assert_called_once_with(timeout=90)


class StartupDiagnosticsTests(unittest.TestCase):
    def test_sanitized_stderr_does_not_publish_raw_child_output(self):
        from project_os_bridge.supervised import drain_bridge_stderr
        stream = io.BytesIO(b"arbitrary credential-shaped output\n"
                            b"BRIDGE_STARTUP_FAILURE stage=tls\n"
                            b"BRIDGE_STARTUP_FAILURE stage=not-a-stage\n" +
                            b"x" * 4096 + b"BRIDGE_STARTUP_FAILURE stage=oauth\n")
        with patch("builtins.print") as emit:
            drain_bridge_stderr(stream)
        emit.assert_called_once_with("BRIDGE_STARTUP_FAILURE stage=tls", flush=True)

    def test_worker_diagnostic_is_exact_and_bounded(self):
        from project_os_bridge.supervised import drain_bridge_stderr
        event = b"BRIDGE_WORKER_FAILURE phase=dispatch kind=sqlite_busy"
        stream = io.BytesIO(event + b" private\n" + event.replace(b"sqlite_busy", b"private") + b"\n"
                            + b"x" * 4096 + event + b"\n" + event + b"\n")
        with patch("builtins.print") as emit:
            drain_bridge_stderr(stream)
        emit.assert_called_once_with(event.decode("ascii"), flush=True)

    def test_cli_configuration_exit_is_not_retryable(self):
        from threading import Event
        from project_os_bridge.supervised import supervise, BridgeExited
        child = Mock()
        child.poll.return_value = 2
        child.stderr = io.BytesIO(b"unrecognized arguments: fixture\n")
        with patch("socket.socket"), \
                patch("project_os_bridge.supervised.subprocess.Popen", return_value=child), \
                patch("project_os_bridge.supervised.stop_children"):
            with self.assertRaises(BridgeExited) as raised:
                supervise(["bridge"], ["tunnel"], {}, {}, Mock(), Mock(), Event())
        self.assertFalse(raised.exception.retryable)


class TunnelControlTests(unittest.TestCase):
    def setUp(self):
        from contextlib import nullcontext
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from project_os_bridge import admin, tunnels
        from project_os_bridge.maintenance import Maintenance, save
        from project_os_bridge.service_setup import write_new
        from project_os_bridge.workos_auth import load_config

        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.state = self.root / "state"
        self.state.mkdir(mode=0o700)
        service = self.root / "service"
        service.mkdir(mode=0o700)
        self.one = "https://api.openai.com/v1/mcp/tunnel_one"
        self.two = self.one + "_two"
        self.rev = "a" * 40
        write_new(service / "runtime-key", b"synthetic-primary")
        save(service / "tunnels.json", {self.two: "synthetic-secondary"})
        save(self.root / "oauth.json", {"issuer": "https://fixture.authkit.app",
                                      "resource": self.one, "subject": "user_fixture"})
        self.verifier = load_config(self.root / "oauth.json", self.state)
        self.maintenance = Maintenance(self.root, self.root / "kit")
        self.enterContext(patch.object(self.maintenance, "bound_checkout"))
        self.idle = self.enterContext(patch.object(self.maintenance, "idle_jobs"))
        self.enterContext(patch.object(admin, "installed_receipt", return_value={"sha": self.rev}))
        self.enterContext(patch.object(admin, "exclusive_lifecycle", side_effect=nullcontext))
        self.enterContext(patch.object(admin, "prepared_unit"))
        self.snapshot = self.enterContext(patch.object(admin, "snapshot",
            return_value={"active": "inactive", "pending_job": False}))
        self.system = self.enterContext(patch.object(admin, "operate",
            return_value={"active": "inactive", "pending_job": False}))
        self.control = lambda op, url=None: admin.reconnect(
            self.root, self.maintenance, self.rev, operation=op, resource=url)
        self.settings = lambda: tunnels.controls(self.state)

    def test_explicit_group_cli_preserves_selection_and_invalidates_each_revoked_grant(self):
        from project_os_bridge import admin, tunnels

        self.snapshot.return_value["active"] = "active"
        self.control("stop", self.two)
        self.system.reset_mock()
        argv = ["admin", "--root", str(self.root), "control-tunnel", self.rev]
        with (patch.object(admin, "Maintenance", return_value=self.maintenance),
              patch("sys.argv", argv + ["grant", "--all", self.one, self.two]),
              patch("sys.stdout", new_callable=io.StringIO) as output,
              patch.object(tunnels, "save_bounded", wraps=tunnels.save_bounded) as save):
            admin.main()
            self.assertIn("selected", output.getvalue())
            save.assert_called_once()
        self.idle.assert_called_once_with(check_schema=True)
        self.assertTrue(all(row["browser"] for row in self.settings().values()))
        self.control("revoke", (self.two, self.one))
        for url, row in self.settings().items():
            self.assertFalse(row["browser"])
            self.assertEqual(row["browser_revision"], 1)
            self.assertEqual(row["enabled"], url == self.one)
        self.system.assert_not_called()

    def test_group_requires_same_members_and_unanimous_state_before_saving(self):
        group = self.one, self.two
        for targets in (None, (self.one,), (self.one, self.one), (*group, self.two + "_new")):
            with self.subTest(targets=targets), self.assertRaises(ValueError):
                self.control("grant", targets)
            self.assertFalse(self.verifier.enabled())
            self.assertEqual(self.settings(), {})
        self.control("grant", self.one)
        previous = self.settings()
        for operation in ("grant", "revoke"):
            with self.assertRaises(ValueError):
                self.control(operation, group)
            self.assertEqual(self.settings(), previous)
        self.snapshot.return_value["active"] = "active"
        clients = {self.one: ["running", 8765], self.two: ["retrying", 8766]}
        with patch("project_os_bridge.tunnels.observed", return_value=clients):
            with self.assertRaises(ValueError):
                self.control("stop", group)
            self.assertEqual(self.settings(), previous)
            clients[self.two][0] = "running"
            self.control("stop", group)
            self.assertFalse(any(row["enabled"] for row in self.settings().values()))
            with self.assertRaises(ValueError):
                self.control("start", group)
            clients[self.one][0] = clients[self.two][0] = "stopped"
            self.control("start", group)
            self.assertEqual(self.settings(), previous)
        self.system.assert_not_called()

    def test_cold_group_start_and_first_grant_require_idle_queue(self):
        group = self.one, self.two
        self.idle.side_effect = RuntimeError("busy")
        with self.assertRaises(RuntimeError):
            self.control("grant", group)
        self.assertEqual(self.control("start", group)["state"], "deferred")
        self.assertEqual(self.settings(), {})
        self.system.assert_not_called()
        self.idle.side_effect = None
        self.assertEqual(self.control("start", group)["state"], "reconnected")
        self.assertTrue(all(row["enabled"] and not row["browser"] for row in self.settings().values()))

    def test_service_start_never_restarts_an_active_unit_and_preserves_selection(self):
        from project_os_bridge import admin

        self.snapshot.return_value["active"] = "active"
        self.control("stop", self.two)
        self.control("grant", self.one)
        previous = self.settings()
        self.assertEqual(self.control("start-service"), {"state": "deferred", "reason": "service_transition"})
        self.system.assert_not_called()
        self.snapshot.return_value["active"] = "inactive"
        self.assertEqual(self.control("pause")["state"], "deferred")
        self.system.assert_not_called()
        argv = ["admin", "--root", str(self.root), "start-service", self.rev]
        with (patch.object(admin, "Maintenance", return_value=self.maintenance),
              patch("sys.argv", argv), patch("sys.stdout", new_callable=io.StringIO) as output):
            admin.main()
            self.assertIn("started", output.getvalue())
        self.assertEqual([c.args[1] for c in self.system.call_args_list], ["link", "start"])
        self.assertEqual(self.settings(), previous)

    def test_failed_unit_needs_idle_queue_before_explicit_start_and_never_gets_stopped(self):
        self.snapshot.return_value["active"] = "failed"
        for op, target in (("start-service", None), ("start", (self.one, self.two)), ("start", self.one)):
            with self.subTest(operation=op, target=target):
                self.system.reset_mock()
                self.idle.side_effect = RuntimeError("busy")
                self.assertEqual(self.control(op, target)["reason"], "jobs_or_cleanup_unconfirmed")
                self.system.assert_not_called()
                self.idle.side_effect = None
                self.control(op, target)
                self.assertEqual([c.args[1] for c in self.system.call_args_list], ["reset-failed", "link", "start"])
        self.assertTrue(self.settings()[self.one]["enabled"])
        self.assertFalse(self.settings()[self.two]["enabled"])

    def test_cold_start_one_live_change_and_global_disconnect_preserve_worker(self):
        from threading import Event
        from project_os_bridge.supervised import Tunnel, tick_clients
        from project_os_bridge.tunnels import inventory, observed, select

        self.control("grant", self.two)
        self.assertEqual(self.control("start", self.two)["state"], "reconnected")
        self.assertEqual([c.args[1] for c in self.system.call_args_list], ["link", "start"])
        self.snapshot.return_value["active"] = "active"
        self.system.reset_mock()
        self.idle.reset_mock()
        grant = self.verifier.access_stamp()
        self.assertIsNotNone(grant)
        one, two = Tunnel(["one"], {}, 8765, self.one), Tunnel(["two"], {}, 19343, self.two)
        stop = Event()
        def tick(previous=None):
            return tick_clients([one, two], 5, stop, self.state, previous)

        with (patch("project_os_bridge.supervised.subprocess.Popen") as spawn,
              patch.dict("os.environ", {"INVOCATION_ID": "b" * 32}),
              patch("project_os_bridge.tunnels.systemctl", return_value=Mock(returncode=0, stdout="b" * 32)) as unit):
            spawn.side_effect = [Mock(), Mock()]
            report = tick()
            self.assertIsNone(one.child)
            sibling = two.child
            sibling.poll.return_value = None
            self.control("start")
            report = tick(report)
            first = one.child
            first.poll.return_value = None
            self.assertIs(two.child, sibling)
            select(self.root, self.one, self.two, name="Personal")
            self.control("stop", self.one)
            report = tick(report)
            first.terminate.assert_called_once()
            sibling.terminate.assert_not_called()
            rows = inventory(self.root, self.verifier, True)
            self.assertEqual(rows[self.one]["state"], "stopped")
            self.assertEqual(rows[self.two], {"state": "running", "enabled": True, "browser": True, "name": "Personal"})
            self.assertNotIn("synthetic", str(rows))
            self.control("stop")
            tick(report)
            sibling.terminate.assert_called_once()
            self.assertEqual(spawn.call_count, 2)
            unit.return_value.stdout = "c" * 32
            self.assertEqual(observed(self.state), {})
        self.assertEqual(self.verifier.access_stamp(), grant)
        self.system.assert_not_called()
        self.idle.assert_not_called()

    def test_pause_restart_reconnect_and_global_revocation(self):
        from project_os_bridge.authenticated import tunnel_enabled
        from project_os_bridge.maintenance import revoke_browser
        from project_os_bridge.workos_auth import load_config

        self.control("start")
        self.assertFalse(self.verifier.enabled())
        self.snapshot.return_value["active"] = "active"
        self.control("grant", self.one)
        self.control("grant", self.two)
        self.system.reset_mock()
        self.idle.reset_mock()
        stamp = self.verifier.access_stamp()
        self.control("revoke", self.two)
        self.assertEqual(stamp, self.verifier.access_stamp())
        self.assertTrue(tunnel_enabled(self.verifier))
        self.assertTrue(self.settings()[self.two]["enabled"])
        self.system.assert_not_called()
        self.idle.assert_not_called()

        self.idle.side_effect = RuntimeError("busy")
        self.assertEqual(self.control("pause")["state"], "deferred")
        self.system.assert_not_called()
        self.idle.side_effect = None
        self.assertEqual(self.control("pause")["state"], "paused")
        self.assertEqual([c.args[1] for c in self.system.call_args_list], ["stop"])
        self.snapshot.return_value["active"] = "inactive"
        self.control("start")
        self.snapshot.return_value["active"] = "active"
        self.control(None)
        restarted = load_config(self.root / "oauth.json", self.state)
        self.assertTrue(tunnel_enabled(restarted))
        self.assertFalse(self.settings()[self.two]["browser"])
        revoke_browser(self.root)
        self.control(None)
        self.assertFalse(restarted.enabled())
        self.control("grant", self.two)
        self.assertFalse(tunnel_enabled(restarted))
        self.assertTrue(self.settings()[self.two]["browser"])

    def test_revoke_last_grant_while_job_runs(self):
        import time
        from concurrent.futures import ThreadPoolExecutor
        from project_os_bridge.core import Jobs
        from project_os_bridge.worker import run_pending

        self.control("grant", self.one)
        self.snapshot.return_value["active"] = "active"
        stamp = self.verifier.access_stamp()
        jobs = Jobs(self.state)
        actor = self.verifier.subject
        job = jobs.submit(actor, "touch ready; while [ ! -f finish ]; do sleep .05; done",
                          str(self.root), "test-active")
        with ThreadPoolExecutor(max_workers=1) as pool:
            running = pool.submit(run_pending, jobs, enabled=lambda: self.verifier.access_stamp() == stamp)
            try:
                deadline = time.monotonic() + 5
                while not (self.root / "ready").exists():
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(.02)
                self.control("revoke", self.one)
                self.control("stop")
                self.assertFalse(self.settings()[self.one]["browser"])
                self.assertEqual(jobs.get(actor, job["job_id"])["state"], "RUNNING")
            finally:
                (self.root / "finish").touch()
            running.result(timeout=5)
        self.assertEqual(jobs.get(actor, job["job_id"])["state"], "SUCCEEDED")
        self.system.assert_not_called()

    def test_legacy_selection_is_snapshot_before_start_and_stale_rows_are_pruned(self):
        from project_os_bridge.maintenance import read_json, save
        from project_os_bridge import supervised
        from project_os_bridge.tunnels import CONTROLS, OBSERVATION, registered

        stale = self.two + "_deleted"
        old = {url: {"enabled": url != self.one, "name": "Work"} for url in (self.one, self.two, stale)}
        save(self.state / CONTROLS, old)
        self.assertFalse(any(row["browser"] for row in registered(self.root, self.one).values()))
        (self.state / "allow-browser").touch(mode=0o600)
        save(self.state / OBSERVATION, {"clients": {stale: ["stopped", 8765]}})
        commands = ([], [], {}, {}, None, self.verifier)
        with (patch.object(supervised, "commands", return_value=commands),
              patch.object(supervised.signal, "signal"), patch.object(supervised, "supervise")):
            supervised.run(self.root)
        self.assertNotIn(stale, self.settings())
        self.assertEqual(read_json(self.state / OBSERVATION)["clients"], {})
        self.control("start")
        self.assertFalse(self.settings()[self.one]["browser"])
        self.assertTrue(self.settings()[self.two]["browser"])
        self.assertEqual(self.settings()[self.one]["name"], "Work")

    def test_deleting_either_client_forgets_authority_and_observations(self):
        from project_os_bridge.maintenance import read_json, save
        from project_os_bridge.tunnels import OBSERVATION, change
        from project_os_bridge.authenticated import tunnel_enabled
        from project_os_bridge.supervised import start_bridge, tick_clients
        from threading import Event

        for removed, kept in ((self.one, self.two), (self.two, self.one)):
            self.control("grant", removed)
            self.control("grant", kept)
            save(self.state / OBSERVATION, {"clients": {removed: ["stopped", 8765], kept: ["stopped", 1234]}})
            with patch("project_os_bridge.tunnels.quiescent"):
                change(self.maintenance, self.one, removed)
                self.assertEqual(list(self.settings()), [kept])
                self.assertEqual(list(read_json(self.state / OBSERVATION)["clients"]), [kept])
                self.assertTrue(self.settings()[kept]["browser"])
                if removed == self.one:
                    self.assertFalse(tunnel_enabled(self.verifier))
                    with patch("socket.socket"), patch("project_os_bridge.supervised.subprocess.Popen"):
                        _, clients = start_bridge([], ["client", "--mcp.server-url", "fixture",
                                                       "--mcp.oauth-trusted-origin", self.verifier.issuer], {},
                            {"CONTROL_PLANE_API_KEY": ""}, self.verifier, {kept: "synthetic"})
                        self.assertEqual([client.resource for client in clients], [kept])
                        clients[0].port = 19443
                        tick_clients(clients, 0, Event(), self.state, None)
                    self.assertNotIn(removed, read_json(self.state / OBSERVATION)["clients"])
                change(self.maintenance, self.one, removed, "replacement-key-01")
                self.assertEqual(self.settings()[removed], {"name": "", "enabled": False, "browser": False})

    def test_stop_timeout_after_kill_keeps_sibling_and_retries_only_pending_stop(self):
        from subprocess import TimeoutExpired
        from threading import Event
        from project_os_bridge.supervised import Tunnel, tick_clients
        from project_os_bridge.tunnels import inventory

        self.control("start", self.two)
        stuck, sibling = Mock(), Mock()
        stuck.poll.return_value = sibling.poll.return_value = None
        stuck.wait.side_effect = [TimeoutExpired("one", 10), TimeoutExpired("one", 5)]
        one = Tunnel(["one"], {}, 8765, self.one, stuck)
        two = Tunnel(["two"], {}, 19343, self.two, sibling)
        report = tick_clients([one, two], 5, Event(), self.state, None)
        stuck.kill.assert_called_once()
        self.assertIs(one.child, stuck)
        with patch("project_os_bridge.tunnels.observed", return_value=report):
            self.assertEqual(inventory(self.root, self.verifier, True)[self.one]["state"], "stopping")
        stuck.poll.return_value = -9
        report = tick_clients([one, two], 6, Event(), self.state, report)
        self.assertEqual(report[self.one][0], "stopped")
        self.assertIs(two.child, sibling)
        sibling.terminate.assert_not_called()

    def test_fence_busy_cold_start_and_unknown_resource_never_start(self):
        self.idle.side_effect = RuntimeError("busy")
        self.assertEqual(self.control("start", self.two)["state"], "deferred")
        self.assertEqual(self.settings(), {})
        self.idle.side_effect = None
        with self.assertRaises(ValueError):
            self.control("start", self.two + "_other")
        self.system.assert_not_called()
        self.assertFalse(self.verifier.enabled())
        self.assertEqual(self.settings(), {})

    def test_renew_remove_and_restore_original_client(self):
        from project_os_bridge.tunnels import additional, change, resources
        key = self.root / "service/runtime-key"
        other = additional(self.root, self.one)
        with patch("project_os_bridge.tunnels.quiescent"):
            change(self.maintenance, self.one, self.one, "replacement-key-01", renew=True)
            self.assertEqual(key.read_text(), "replacement-key-01")
            self.assertEqual(key.stat().st_mode & 0o777, 0o600)
            change(self.maintenance, self.one, self.one)
            self.assertEqual(key.read_bytes(), b"")
            self.assertEqual(resources(self.root, self.one), [self.two])
            self.assertEqual(additional(self.root, self.one), other)
            change(self.maintenance, self.one, self.one, "replacement-key-02")
            change(self.maintenance, self.one, self.two, "replacement-key-03", renew=True)
            self.assertEqual(resources(self.root, self.one), [self.one, self.two])
            self.assertEqual(key.read_text(), "replacement-key-02")
            self.assertEqual(additional(self.root, self.one)[self.two], "replacement-key-03")
