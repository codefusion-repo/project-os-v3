"""Native socket and subprocess tests. These do not claim system-level containment."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from project_os_bridge import isolation as runner


class IsolatedExecution(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.user = "lu_" + "a" * 20
        self.record = SimpleNamespace(pw_name=self.user, pw_uid=1234, pw_gid=5678,
                                      pw_dir=str(runner.BASE / self.user / "home"),
                                      pw_shell="/usr/sbin/nologin")
        self.path = str(self.root)
        self.binding = runner.identity(self.root)
        self.operator = {"restricted": True, "linux_user": self.user, "projects": [self.path],
                         "bindings": {self.path: self.binding}, "revoked": False, "integrations": ["github"]}

    def test_never_falls_back_to_service_account(self):
        for changes in ({"revoked": True}, {"projects": []}, {"restricted": False},
                        {"linux_user": "root"}, {"bindings": {self.path: [0, 0]}}, {}):
            with self.subTest(changes=changes), patch.object(runner.pwd, "getpwnam", side_effect=KeyError):
                policy = {**self.operator, **changes}
                self.assertFalse(runner.available(policy, self.path))
                with self.assertRaises(PermissionError):
                    runner.owner_command(policy, self.path, 7, self.root / "result", ["true"])

    def test_uid_may_not_be_reused_or_have_extra_groups(self):
        with (patch.object(runner.pwd, "getpwnam", return_value=self.record),
              patch.object(runner.grp, "getgrgid", return_value=SimpleNamespace(gr_name=self.user)),
              patch.object(os, "getgrouplist", return_value=[5678, 27]) as groups):
            with self.assertRaises(PermissionError):
                runner.account(self.user, 1000)
            groups.return_value = [5678]
            with self.assertRaises(PermissionError):
                runner.account(self.user, 1234)
            self.assertEqual(runner.account(self.user, 1000), self.record)

    def test_socket_is_pinned_to_uid_project_and_inode(self):
        def name():
            return runner.unit_name(self.record, 1000, self.path, self.binding)

        first = name()
        self.assertNotEqual(first, runner.unit_name(self.record, 1001, self.path, self.binding))
        self.assertNotEqual(first, runner.unit_name(self.record, 1000, self.path + "/other", self.binding))
        self.binding[1] += 1
        self.assertNotEqual(first, name())
        self.binding[1] -= 1
        self.record.pw_uid += 1
        self.assertNotEqual(first, name())

    def test_reserved_until_original_cgroup_is_quiescent(self):
        group_name = "/system.slice/luchtar-op-" + "a" * 32 + "@0-1-2.service"
        group = self.root / group_name.lstrip("/")
        group.mkdir(parents=True)
        (self.root / "cgroup.controllers").touch()
        events = group / "cgroup.events"
        marker = self.root / "isolated.json"
        marker.write_text(json.dumps([group_name, self.binding, runner.identity(group)]))
        marker.chmod(0o600)
        with patch.object(runner, "CGROUP", self.root):
            events.write_text("populated 1\n")
            self.assertFalse(runner.quiescent(marker))
            events.write_text("populated 0\n")
            self.assertTrue(runner.quiescent(marker))
            events.unlink()
            self.assertFalse(runner.quiescent(marker))
            group.rmdir()
            self.assertTrue(runner.quiescent(marker))
            marker.write_text("[]")
            self.assertFalse(runner.quiescent(marker))

    def test_actual_fds_exit_status_and_clean_environment(self):
        # Exercise a real Unix connection and shell, substituting only the
        # project mount point. No Linux identity switch occurs in this test.
        popen = subprocess.Popen

        def spawn(argv, **kwargs):
            self.assertEqual(kwargs.pop("cwd"), "/project")
            return popen(argv, cwd=self.root, **kwargs)

        env = {"HOME": "/home/" + self.user, "PATH": "/usr/bin:/bin"}
        command = ["/bin/sh", "-c", 'read line; echo "$HOME:$line:${LUCHTAR_TEST_PRIVATE:-empty}"; '
                                    'echo stderr >&2; exit 17']
        payload = json.dumps(command).encode()
        left, right = socket.socketpair()
        with (left, right, tempfile.TemporaryFile() as source, tempfile.TemporaryFile() as out,
              tempfile.TemporaryFile() as err, patch.object(subprocess, "Popen", side_effect=spawn),
              patch.dict(os.environ, {"LUCHTAR_TEST_PRIVATE": "not inherited"}),
              ThreadPoolExecutor(max_workers=1) as pool):
            source.write(b"input\n")
            source.seek(0)
            left.settimeout(5)
            future = pool.submit(runner.serve, right, env)
            self.assertEqual(left.recv(1), b"1")
            socket.send_fds(left, [b"J"], [source.fileno(), out.fileno(), err.fileno()])
            left.sendall(runner.EXIT.pack(len(payload)))
            left.sendall(payload)
            self.assertEqual(runner.EXIT.unpack(runner.read_exact(left, runner.EXIT.size)), (17,))
            future.result(timeout=5)
            out.seek(0)
            err.seek(0)
            self.assertEqual(out.read().decode(), f"/home/{self.user}:input:empty\n")
            self.assertEqual(err.read(), b"stderr\n")

    def test_disconnect_does_not_launch_another_job(self):
        left, right = socket.socketpair()
        with left, right, patch.object(subprocess, "Popen") as spawn:
            left.shutdown(socket.SHUT_WR)
            with self.assertRaises(PermissionError):
                runner.serve(right, {})
            spawn.assert_not_called()

    def test_rejects_untrusted_peer(self):
        left, right = socket.socketpair()
        with left, right:
            left.setsockopt(socket.SOL_SOCKET, socket.SO_PASSCRED, 1)
            right.sendall(b"1")
            marker = self.root / "isolated.json"
            with self.assertRaises(PermissionError):
                runner.record_group(left, ["unused", os.getuid() + 1, os.getgid(), *self.binding], marker)
            self.assertFalse(marker.exists())

    def test_units_restrict_view_and_authorize_one_client(self):
        service, listener = runner.units(self.record, 1000, self.root, self.binding).values()
        for expected in ("Accept=yes", "SocketUser=1000", "SocketMode=0600"):
            self.assertIn(expected, listener)
        for expected in (f"User={self.user}", f"Group={self.user}", "RootDirectory=",
                         f"BindPaths={self.path}:/project:norbind", "KillMode=control-group",
                         "NoNewPrivileges=yes", "RestrictNamespaces=yes", "CapabilityBoundingSet=\n",
                         "PrivateNetwork=yes", "PrivateDevices=yes", "PrivateIPC=yes", "socket socketpair",
                         "NoExecPaths=+/project", "-+/proc", "-+/run/WSL", "-+/project/.git",
                         "-+/project/.project-os", "StandardInput=socket"):
            self.assertIn(expected, service)
        self.assertNotIn("/mnt/", service)
        self.assertNotIn("PassEnvironment", service)

    @unittest.skipUnless(os.environ.get("LUCHTAR_VERIFY_UNITS") == "1", "Requires systemd-analyze")
    def test_systemd_analyze(self):
        files = runner.units(self.record, 1000, self.root, self.binding)
        for name, data in files.items():
            (self.root / name).write_text(data)
        check = subprocess.run(["systemd-analyze", "verify", "--man=no", *files],
                               cwd=self.root, capture_output=True, text=True, timeout=20)
        relevant = [line for line in check.stderr.splitlines() if "luchtar-op-" in line]
        self.assertEqual((check.returncode, relevant), (0, []), check.stderr[:1000])


@unittest.skipUnless(os.environ.get("LUCHTAR_TEST_PROJECT") and os.environ.get("LUCHTAR_TEST_USER"),
                     "Needs a provisioned disposable Linux account and project")
class LiveOperator(unittest.TestCase):
    """Run only on a dedicated fixture. No credentials, other checkout or service change."""

    def setUp(self):
        user = os.environ["LUCHTAR_TEST_USER"]
        self.project = Path(os.environ["LUCHTAR_TEST_PROJECT"])
        self.assertEqual(self.project.resolve(strict=True), self.project)
        self.assertEqual(self.project.parent, Path.home())
        self.assertRegex(self.project.name, r"^luchtar-isolation-test-[0-9a-f]{16}$")
        self.assertEqual(self.project.stat().st_uid, os.getuid())
        marker = self.project / ".git/luchtar-isolation-lab"
        self.assertEqual(marker.resolve(strict=True), marker)
        self.assertEqual(marker.read_text().strip(), user)
        self.account = runner.account(user, os.getuid())
        path = str(self.project)
        self.profile = {"restricted": True, "revoked": False, "linux_user": user,
                        "projects": [path], "bindings": {path: runner.identity(self.project)}}
        self.assertTrue(runner.available(self.profile, path))

    def launch(self, script, *args, cancel=False):
        import select
        with tempfile.TemporaryDirectory() as folder:
            result = Path(folder) / "outcome.json"
            control, start = os.pipe()
            try:
                cmd = runner.owner_command(self.profile, self.project, control, result,
                                           ["/usr/bin/python3", "-I", "-B", "-c", script, *args])
                with subprocess.Popen(cmd, pass_fds=(control,), cwd=self.project, stdin=subprocess.DEVNULL,
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                      env={"LUCHTAR_TEST_PRIVATE": "private"}) as owner:
                    try:
                        os.write(start, b"1")
                        self.assertTrue(select.select([owner.stdout], [], [], 12)[0])
                        line = owner.stdout.readline()
                        if not line:
                            _, diagnostic = owner.communicate(timeout=10)
                            self.fail((result.read_text() if result.exists() else "missing outcome",
                                       diagnostic.decode(errors="replace")[-480:]))
                        self.assertEqual(line, b"checked\n")
                        if cancel:
                            os.close(start)
                            start = None
                        owner.communicate(timeout=12)
                    finally:
                        if owner.poll() is None:
                            owner.terminate()
                            owner.wait(timeout=5)
                self.assertTrue(runner.quiescent(result.with_name("isolated.json")))
                self.assertEqual(json.loads(result.read_text()), {"exit": None if cancel else 0, "error": None})
            finally:
                os.close(control)
                if start is not None:
                    os.close(start)

    def test_real_identity_paths_fds_and_environment(self):
        self.launch("""
import os, socket, subprocess, sys, tempfile
from pathlib import Path
uid, gid, home, host = sys.argv[1:]
assert (os.getuid(), os.getgid()) == (int(uid), int(gid))
assert not set(os.getgroups()) - {int(gid)}
assert os.getcwd() == '/project' and os.environ['HOME'] == home
assert not {'LUCHTAR_TEST_PRIVATE','WSL_INTEROP','SSH_AUTH_SOCK','GH_TOKEN'} & set(os.environ)
for path in [host, '/mnt/c', '/init', '/run/WSL', '/run/systemd/private', '/proc/1/status',
             '/project/.git', '/project/.project-os', '/project/../../' + host.lstrip('/')]:
    assert not os.access(path, os.R_OK)
for family in (socket.AF_UNIX, socket.AF_INET):
    try:
        socket.socket(family)
    except PermissionError:
        pass
    else:
        raise AssertionError
with tempfile.TemporaryDirectory(dir='/project') as tmp:
    target = Path(tmp) / 'probe'
    target.write_text('ok')
    assert target.read_text() == 'ok'
    link = Path(tmp) / 'link'
    link.symlink_to(host)
    assert not link.exists()
subprocess.run(['/bin/sh', '-c', 'test "$(id -u)" = "$1" && test ! -r /proc/1/status', 'probe', uid], check=True)
print('checked', flush=True)
""", str(self.account.pw_uid), str(self.account.pw_gid), "/home/" + self.account.pw_name, str(Path.home()))

    def test_cancel_detached_descendant(self):
        self.launch("""
import subprocess, time
subprocess.Popen(['/usr/bin/sleep', '120'], start_new_session=True)
print('checked', flush=True)
time.sleep(120)
""", cancel=True)
