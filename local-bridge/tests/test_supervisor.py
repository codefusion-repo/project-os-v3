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
        verifier = SimpleNamespace(resource=primary, issuer="issuer")
        env = {"CONTROL_PLANE_TUNNEL_ID": "tunnel_a", "CONTROL_PLANE_API_KEY": "synthetic-a"}
        launches = []

        def spawn(cmd, **kwargs):
            launches.append((cmd, kwargs))
            if len(launches) == 4:
                stop.set()
            return [bridge, first, failed, second][len(launches) - 1]

        def metadata(context, port):
            return {"resource": primary if port == 8765 else extra, "authorization_servers": ["issuer"]}

        with (patch("socket.socket") as sock,
              patch("project_os_bridge.supervised.read_metadata", side_effect=metadata),
              patch("project_os_bridge.supervised.subprocess.Popen", side_effect=spawn),
              patch("project_os_bridge.supervised.time.monotonic", side_effect=range(0, 100, 3)),
              patch.object(stop, "wait")):
            sock.return_value.__enter__.return_value.getsockname.return_value = ("127.0.0.1", 19443)
            supervise(["bridge"], ["client", "--mcp.server-url", "https://127.0.0.1:8765/mcp"],
                      {}, env, Mock(), verifier, stop, extra={extra: "synthetic-b"})
        self.assertEqual([cmd[0] for cmd, _ in launches], ["bridge", "client", "client", "client"])
        self.assertEqual(launches[0][1]["env"], {})
        self.assertEqual(launches[1][1]["env"], env)
        for cmd, kwargs in launches[2:]:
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
        self.system = self.enterContext(patch.object(admin, "operate"))
        self.control = lambda op, url=None: admin.reconnect(
            self.root, self.maintenance, self.rev, operation=op, resource=url)
        self.settings = lambda: tunnels.controls(self.state)

    def test_cold_start_one_live_change_and_global_disconnect_preserve_worker(self):
        from threading import Event
        from project_os_bridge.supervised import Tunnel, tick_clients
        from project_os_bridge.tunnels import inventory, observed, select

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
            select(self.root, self.one, self.two, enable=None, name="Personal")
            self.control("stop", self.one)
            report = tick(report)
            first.terminate.assert_called_once()
            sibling.terminate.assert_not_called()
            rows = inventory(self.root, self.verifier, True)
            self.assertEqual(rows[self.one]["state"], "stopped")
            self.assertEqual(rows[self.two], {"state": "running", "enabled": True, "name": "Personal"})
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
