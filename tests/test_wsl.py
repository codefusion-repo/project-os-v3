"""No system changes. Only fixture files, simulated identities and terminal transitions."""
from contextlib import redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import socket
import stat
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

from test_administration import ROOT, load, setup, tui

wsl = load("wsl")
SHA = "a" * 40


class Preparation(unittest.TestCase):
    def setUp(self):
        self.enterContext(redirect_stdout(io.StringIO()))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.command = self.enterContext(patch.object(wsl, "command"))

    def test_existing_settings_comments_and_second_pass(self):
        original = ("# WSL\n[boot]\nsystemd = false # preserve\ncommand=other\n"
                    "[interop]\nenabled=true\n[network]\nhostname=other\n[user]\ndefault=human")
        result = wsl.configured(original, "worker")
        self.assertIn("systemd = true # preserve\ncommand=other", result)
        self.assertIn("[network]\nhostname=other", result)
        self.assertIn("default=worker", result)
        self.assertIn("appendWindowsPath=false", result)
        self.assertEqual(wsl.configured(result, "worker"), result)
        with self.assertRaises(SystemExit):
            wsl.configured("[user]\ndefault=a\n[USER]\ndefault=b\n", "worker")

    def test_existing_roles_and_new_standard(self):
        user = lambda name, uid: SimpleNamespace(pw_name=name, pw_uid=uid, pw_shell="/bin/bash", pw_dir=str(self.root))
        with (patch.object(wsl.pwd, "getpwall", return_value=[]),
              patch.object(wsl.os.path, "lexists", return_value=False)):
            self.assertEqual(wsl.identities(None), ("wsladmin", "projectos", {}))
        users = [user("human", 1111), user("worker", 1112)]
        with (patch.object(wsl.pwd, "getpwall", return_value=users),
              patch.object(wsl, "account", side_effect=lambda n: next(u for u in users if u.pw_name == n)),
              patch.object(wsl, "sudo_access", side_effect=lambda n: n == users[0].pw_name),
              patch.object(wsl, "operational") as check):
            self.assertEqual(wsl.identities("worker")[:2], ("human", "worker"))
            check.assert_called_once_with(users[1])
            users[0].pw_name, users[1].pw_name = "projectos", "wsladmin"
            self.command.return_value.stdout = "projectos P"
            selected = wsl.identities("projectos")
            self.assertEqual(selected[:2], ("projectos", "wsladmin"))
            wsl.prepare_accounts(*selected)
            check.assert_called_with(users[1])
            self.command.assert_called_once_with("/usr/bin/passwd", "-S", "projectos", capture=True)
            users[1].pw_uid = users[0].pw_uid
            with self.assertRaisesRegex(SystemExit, "UID"):
                wsl.identities(None)
            users.pop()
            with self.assertRaisesRegex(SystemExit, "ocupado"):
                wsl.identities(None)

    def test_new_identities_only_admin_gets_sudo_and_native_password(self):
        def account(name):
            return SimpleNamespace(pw_uid=1000 if name == "wsladmin" else 1001, pw_dir=str(self.root))

        self.command.return_value.stdout = "wsladmin P"
        with (patch.object(wsl, "account", side_effect=account),
              patch.object(wsl, "sudo_access", return_value=True),
              patch.object(wsl, "operational") as check):
            wsl.prepare_accounts("wsladmin", "projectos", {})
            self.assertEqual(self.command.call_args_list, [
                call("/usr/sbin/adduser", "--disabled-password", "--gecos", "", "wsladmin"),
                call("/usr/sbin/adduser", "wsladmin", "sudo"),
                call("/usr/bin/passwd", "wsladmin"),
                call("/usr/sbin/adduser", "--disabled-password", "--gecos", "", "projectos"),
                call("/usr/bin/passwd", "-S", "wsladmin", capture=True)])
            self.assertEqual(check.call_args.args[0].pw_uid, 1001)
            self.command.reset_mock()
            wsl.prepare_accounts("wsladmin", "projectos", {"wsladmin": True, "projectos": False})
            self.command.assert_called_once_with("/usr/bin/passwd", "-S", "wsladmin", capture=True)

    def test_passwordless_or_unknown_policy_is_not_an_administrator_or_a_denial(self):
        for status, listing, expected in (
            (0, "(ALL : ALL) ALL", True),
            (1, "User worker is not allowed to run sudo on host.", False),
            (0, "(ALL) NOPASSWD: ALL", None),
            (0, "(ALL) /bin/sh", None),
            (1, "sudo: policy plugin error", None),
        ):
            self.command.return_value = SimpleNamespace(returncode=status, stdout=listing, stderr="")
            if expected is None:
                with self.assertRaises(SystemExit):
                    wsl.sudo_access("worker")
            else:
                self.assertIs(wsl.sudo_access("worker"), expected)

    def test_operator_identity_tty_groups_and_socket_probe(self):
        worker = SimpleNamespace(pw_uid=1001, pw_name="worker", pw_gid=1001)
        with (patch.object(wsl.os, "fstat", return_value=SimpleNamespace(st_uid=1001)) as terminal,
              patch.object(wsl.os, "getgrouplist", return_value=[1001]),
              patch.object(wsl.grp, "getgrgid", return_value=SimpleNamespace(gr_name="docker")) as group,
              patch.object(wsl, "sudo_access", return_value=False) as sudo):
            with self.assertRaisesRegex(SystemExit, "Terminal"):
                wsl.operational(worker)
            terminal.return_value.st_uid = 1000
            with self.assertRaisesRegex(SystemExit, "privilegios"):
                wsl.operational(worker)
            group.return_value.gr_name = "users"
            sudo.return_value = True
            with self.assertRaisesRegex(SystemExit, "privilegios"):
                wsl.operational(worker)
            sudo.return_value = False
            self.command.return_value.returncode = 1
            with self.assertRaisesRegex(SystemExit, "sockets"):
                wsl.operational(worker)
            self.command.return_value.returncode = 0
            wsl.operational(worker)
            self.assertTrue(self.command.call_args.kwargs["capture"])
            self.assertEqual(self.command.call_args.args[:3], ("/usr/bin/setpriv", "--reuid", "worker"))

    def test_direct_entry_first_run_restart_then_install_with_same_identity(self):
        conf = self.root / "wsl.conf"
        entry = self.root / "luchtar"
        (self.root / "wsl.py").write_bytes(b"fixture")
        user = SimpleNamespace(pw_dir=str(self.root))
        roles = {"admin": True, "worker": False}
        atomic = Mock(side_effect=lambda path, data, **_: path.write_bytes(data))
        with (patch.object(wsl, "CONF", conf), patch.object(wsl, "CONSOLE", entry),
              patch.object(wsl, "console"), patch.object(wsl, "trusted",
                  side_effect=lambda path, **_: path.lstat() if path.exists() else None),
              patch.object(wsl, "entry_bytes", side_effect=lambda: entry.read_bytes() if entry.exists() else None),
              patch.object(wsl, "account", return_value=user),
              patch.object(wsl, "identities", return_value=("admin", "worker", roles)),
              patch.object(wsl, "prepare_accounts"),
              patch.object(wsl, "base_missing", side_effect=[wsl.BASE, (), (), (), (), ()]),
              patch.object(wsl, "effective") as effective, patch.object(wsl, "verify_session") as session,
              patch.object(wsl, "install") as install, patch("builtins.input", return_value="s"),
              patch.dict(os.environ, {"WSL_DISTRO_NAME": "Existing Ubuntu"})):
            with self.assertRaises(SystemExit) as stop:
                wsl.provision(self.root, SHA, atomic, [])
            self.assertEqual(stop.exception.code, 75)
            self.assertIn("default=worker", conf.read_text())
            install.assert_not_called()
            self.assertEqual(self.command.call_args.args[-4:], wsl.BASE)
            self.command.reset_mock()
            for _ in range(2):
                wsl.provision(self.root, SHA, atomic, [])
            self.command.assert_not_called()
            self.assertEqual(atomic.call_count, 2)
            self.assertEqual(effective.call_args.args[1], [])
            self.assertEqual(session.call_args_list, [call("worker")] * 2)
            self.assertEqual(install.call_args_list, [call("worker", self.root, SHA)] * 2)

    def test_effects_override_configuration(self):
        files = {"/proc/1/stat": "1 (systemd) " + "0 " * 20, "/proc/uptime": "100 0",
                 "/proc/1/comm": "systemd\n", "/proc/self/mountinfo": "1 2 3 4 / - ext4 fs",
                 "/proc/meminfo": "MemTotal: 8100000 kB\nSwapTotal: 4194300 kB\n"}
        expected = ["mirrored", "8388608", "4", "4194304", "50"]
        self.command.return_value.stdout = "mirrored"
        with (patch.object(Path, "read_text", lambda path: files[str(path)]),
              patch.object(Path, "glob", return_value=[]),
              patch.object(Path, "iterdir", return_value=[Path("eth0")]),
              patch.object(wsl.time, "time", return_value=200),
              patch.object(wsl.os, "sched_getaffinity", return_value=set(range(4)))):
            wsl.effective(50, expected)
            for values in (["nat", *expected[1:]], [*expected[:2], "8", *expected[3:]], [*expected[:4], "190"]):
                with self.assertRaises(SystemExit):
                    wsl.effective(50, values)
            with self.assertRaises(SystemExit):
                wsl.effective(195, [])
            files["/proc/self/mountinfo"] += "\n4 5 6 7 /mnt/c - 9p drvfs"
            with self.assertRaises(SystemExit) as stop:
                wsl.effective(50, [])
            self.assertEqual(stop.exception.code, 75)

    def test_nested_admin_login_and_fresh_manager_after_apt(self):
        # Run the actual login checks and launcher dispatch in Bash. Model the
        # logind slice decision, PAM exports and the two D-Bus clients locally.
        uid = os.getuid()
        runtime = self.root / "runtime"
        runtime.mkdir()
        bus = self.enterContext(socket.socket(socket.AF_UNIX))
        bus.bind(str(runtime / "bus"))
        launcher = self.root / ".local/bin/project-os-v3"
        launcher.parent.mkdir(parents=True)
        launcher.write_text('#!/bin/bash\necho "$LUCHTAR_RETURN" >> "$HOME/runs"\n'
                            'if test -z "$LUCHTAR_RETURN"; then exit 46; fi\n')
        launcher.chmod(0o700)
        runs = self.root / "runs"
        failure = None

        def login(*args, check):
            self.assertFalse(check)
            scope, child = args[:args.index("--")], args[args.index("--") + 1:]
            self.assertEqual(scope[:4], ("/usr/bin/systemd-run", "--system", "--scope", "--slice=system.slice"))
            self.assertIn("--expand-environment=no", scope)
            self.assertEqual(child[:-2], ("/usr/sbin/runuser", "--pty", "--login", "--shell", "/bin/bash", "--command"))
            self.assertEqual(child[-1], "worker")
            # No manager survives the gap. Only a fresh PAM login supplies
            # the operator environment. Busy PAM succeeds without doing so.
            env = {"HOME": str(self.root)}
            if failure != "busy":
                env.update(XDG_RUNTIME_DIR=str(runtime), DBUS_SESSION_BUS_ADDRESS=f"unix:path={runtime}/bus")
            if failure == "address":
                del env["DBUS_SESSION_BUS_ADDRESS"]
            script = child[-2].replace("/home/worker", str(self.root)).replace(f"/run/user/{uid}", str(runtime))
            script = script.replace("/usr/bin/loginctl show-session self -p User --value",
                                    f"echo {uid + (failure == 'admin')}")
            for tool, error in (("busctl", "bus"), ("systemctl", "manager")):
                script = script.replace("/usr/bin/" + tool, "false" if failure == error else "true")
            self.assertNotIn("/usr/bin/loginctl", script)
            return subprocess.run(["/bin/bash", "-c", script], env=env, capture_output=True)

        self.command.side_effect = login
        with (patch.object(wsl, "account", return_value=SimpleNamespace(pw_uid=uid)),
              patch.object(wsl.os, "access", side_effect=lambda path, _: path == "/usr/bin/git"),
              patch.object(wsl, "confirm_packages", return_value=True) as apt):
            wsl.tui("worker")
            apt.assert_called_once_with(("unzip", "gpg"), "worker")
            self.assertEqual(self.command.call_count, 2)
            for failure in ("busy", "admin", "address", "bus", "manager", "socket"):
                if failure == "socket":
                    (runtime / "bus").unlink()
                with self.subTest(failure=failure), self.assertRaises(SystemExit):
                    wsl.tui("worker")
            self.assertEqual(runs.read_text().splitlines(), ["", "AWS CLI v2"])
            apt.assert_called_once()

    def test_exact_source_and_fresh_login_before_ui(self):
        self.command.return_value.returncode = 0
        with (patch.object(wsl, "tui") as ui,
              patch.object(wsl, "account", return_value=SimpleNamespace(pw_uid=1100))):
            wsl.install("worker", self.root, SHA)
            first, second = self.command.call_args_list
            self.assertIn("--login", first.args)
            self.assertEqual(first.args[-1], "worker")
            self.assertIn("exec ./install.sh", first.args[-2])
            self.assertIn("command -v project-os-v3", second.args[-2])
            self.assertIn(SHA, second.args[-2])
            self.assertNotIn("PATH=", second.args[-2])
            ui.assert_called_once_with("worker")
            self.command.return_value.returncode = 1
            with self.assertRaises(SystemExit):
                wsl.install("worker", self.root, SHA)
            ui.assert_called_once()

    def test_bootstrap_reuses_installer_pin_gate_and_rejects_drift(self):
        shell = (ROOT / "provision.sh").read_text()
        script = shell.split("-ISB -c '", 1)[1].rsplit("'", 1)[0]
        compile(script, "provision.sh", "exec")
        namespace = {}
        exec(script.partition("\ntry:\n    bootstrap()")[0], namespace)
        gate = {"evidence": Mock(return_value=(11, "f" * 64)), "canonical_main": Mock(return_value=SHA),
                "atomic_file": Mock()}
        provision = Mock()
        contents = {"main": json.dumps({"object": {"sha": SHA}}).encode(),
                    "provision.sh": shell.encode(), "install.sh": (ROOT / "install.sh").read_bytes(),
                    "distribution.py": (ROOT / "local-bridge/src/project_os_bridge/distribution.py").read_bytes(),
                    "wsl.py": b"# fixture"}
        gate["canonical_json"] = Mock(return_value={"type": "file", "sha": hashlib.sha1(b"blob 9\0# fixture").hexdigest()})
        namespace["get"] = lambda url: contents[url.split("/")[-1]]
        temporary = tempfile.TemporaryDirectory
        actual = Path.lstat
        parent = SimpleNamespace(st_mode=stat.S_IFDIR | 0o755, st_uid=0)
        with (patch.object(wsl.sys, "argv", ["", str(ROOT / "provision.sh")]),
              patch.object(Path, "lstat", lambda path: parent if path == Path("/opt") else actual(path)),
              patch.object(tempfile, "TemporaryDirectory", side_effect=lambda **_: temporary(dir=self.root)),
              patch.object(namespace["runpy"], "run_path", side_effect=lambda path: gate if
                           path.endswith("distribution.py") else {"provision": provision})):
            namespace["bootstrap"]()
            gate["evidence"].assert_called_once_with(SHA)
            self.assertEqual(provision.call_args.args[1], SHA)
            with patch.object(parent, "st_uid", 1001), self.assertRaisesRegex(SystemExit, "/opt"):
                namespace["bootstrap"]()
            with patch.dict(contents, {"wsl.py": b"changed"}), self.assertRaisesRegex(SystemExit, "blob"):
                namespace["bootstrap"]()
            gate["canonical_main"].return_value = "b" * 40
            with self.assertRaisesRegex(SystemExit, "cambió"):
                namespace["bootstrap"]()
            contents["distribution.py"] += b"# changed"
            with self.assertRaisesRegex(SystemExit, "verificador"):
                namespace["bootstrap"]()
            contents["provision.sh"] += b"# changed"
            with self.assertRaisesRegex(SystemExit, "entrada"):
                namespace["bootstrap"]()
            provision.assert_called_once()


class Console(unittest.TestCase):
    def setUp(self):
        self.enterContext(redirect_stdout(io.StringIO()))

    def test_console_rejects_operational_user_and_noninteractive_jobs(self):
        for uid, terminal in ((1001, True), (0, False)):
            with (patch.object(os, "getuid", return_value=uid), patch.object(os, "geteuid", return_value=uid),
                  patch.object(os, "isatty", return_value=terminal), patch.object(wsl, "command") as command,
                  self.assertRaisesRegex(SystemExit, "consola local")):
                wsl.main()
            command.assert_not_called()

    def test_file_integrity_ownership_and_parents(self):
        file = SimpleNamespace(st_mode=stat.S_IFREG | 0o755, st_nlink=1, st_uid=0)
        directory = SimpleNamespace(st_mode=stat.S_IFDIR | 0o755, st_uid=0)
        with (patch.object(Path, "lstat", lambda p: file if p == wsl.CONSOLE else directory),
              patch.object(os.path, "lexists", return_value=True),
              patch.object(Path, "read_bytes", return_value=wsl.installed_source(b"entry")) as data):
            self.assertEqual(wsl.entry_bytes(), data.return_value)
            for obj, attr, bad in ((file, "st_uid", 1001), (directory, "st_uid", 1001),
                                    (file, "st_mode", stat.S_IFLNK | 0o755),
                                    (directory, "st_mode", stat.S_IFDIR | 0o775), (file, "st_nlink", 2)):
                with patch.object(obj, attr, bad), self.assertRaises(SystemExit):
                    wsl.entry_bytes()
            data.return_value = b"changed" + data.return_value
            with self.assertRaises(SystemExit):
                wsl.entry_bytes()

    def test_protected_confirmation_retry_and_no_inherited_control(self):
        with (patch.dict(os.environ, {"APT_CONFIG": "injected", "PATH": "/tmp", "PYTHONPATH": "bad"}),
              patch.object(wsl.subprocess, "run") as run, patch.object(wsl.os, "access", return_value=True),
              patch.object(wsl.secrets, "token_hex", return_value="abcdef10"),
              patch.object(wsl.termios, "tcflush") as flush,
              patch("builtins.input", side_effect=["", "gh abcdef10; sh", "gh abcdef10", "gh abcdef10"])):
            self.assertFalse(wsl.confirm_packages(("gh",), "worker"))
            self.assertFalse(wsl.confirm_packages(("gh",), "worker"))
            run.assert_not_called()
            run.side_effect = [subprocess.CalledProcessError(1, "apt"), None, None]
            self.assertFalse(wsl.confirm_packages(("gh",), "worker"))
            self.assertTrue(wsl.confirm_packages(("gh",), "worker"))
            self.assertEqual(flush.call_count, 4)
            args, kwargs = run.call_args
            self.assertEqual(args[0][:2], ("/usr/bin/apt-get", "install"))
            self.assertEqual(args[0][-1], "gh")
            self.assertNotIn("APT_CONFIG", kwargs["env"])
            self.assertNotIn("PYTHONPATH", kwargs["env"])
            self.assertEqual(kwargs["cwd"], "/")
            self.assertNotIn("/tmp", kwargs["env"]["PATH"])

    def test_only_proposals_after_child_exit_and_resume(self):
        self.assertEqual({code: p for p, code in setup.APT_REQUESTS.items()}, wsl.PROPOSALS)
        with (patch.object(wsl, "as_operator", side_effect=[46, 43, 42, 0, 99]) as child,
              patch.object(wsl.os, "access", side_effect=lambda p, _: p in ("/usr/bin/git", "/usr/bin/unzip")),
              patch.object(wsl, "confirm_packages", side_effect=[False, True, True]) as consent):
            wsl.tui("worker")
            self.assertEqual(consent.call_args_list, [call((p,), "worker") for p in ("gpg", "adb", "gh")])
            for result, integration in zip(child.call_args_list[1:], ("AWS CLI v2", "ADB", "Git y GitHub")):
                self.assertIn(integration, result.args[1])
            with self.assertRaises(SystemExit):
                wsl.tui("worker")
            self.assertEqual(consent.call_count, 3)

    def test_existing_sdk_git_repair_and_refusal_without_administration(self):
        ui = Mock()
        with (patch.object(setup, "ubuntu", return_value=True), patch.dict(os.environ, {"LUCHTAR_CONSOLE": ""}),
              patch.object(wsl, "as_operator") as child, patch.object(wsl.os, "access", return_value=False),
              patch.object(wsl, "confirm_packages", return_value=False) as consent):
            self.assertTrue(setup.prepare_native_tool("ADB", setup.NATIVE["ADB"], ui,
                run=lambda args: (0, "available"), launch=Mock(), which=lambda name: "/sdk/adb"))
            self.assertFalse(setup.install_apt_packages("Git", ("git",), ui))
            with self.assertRaises(SystemExit):
                wsl.tui("worker")
            consent.assert_called_once_with(("git",), "worker")
            child.assert_not_called()
            with patch.dict(os.environ, {"LUCHTAR_CONSOLE": "1"}):
                self.assertFalse(setup.install_apt_packages("a", ("git;sh",), ui))
                for package, code in (("git", 41), ("gh", 42), ("adb", 43)):
                    with self.assertRaises(SystemExit) as result:
                        setup.install_apt_packages(package, (package,), ui)
                    self.assertEqual(result.exception.code, code)

    def test_return_to_native_menu_does_not_authorize_login(self):
        ui, providers = Mock(), Mock()
        ui.menu.return_value = "exit"
        admin = tui.Administration(Mock(), providers, ui=ui)
        with (patch.dict(os.environ, {"LUCHTAR_RETURN": "AWS CLI v2"}),
              patch.object(admin, "native") as native, patch.object(admin, "status", return_value={}),
              patch.object(admin, "bridge_summary", return_value=[])):
            self.assertEqual(admin.run(), 0)
            native.assert_called_once_with("AWS CLI v2")
            providers.native_setup.assert_not_called()

    def test_user_only_gh_keeps_existing_login_and_offers_system_binary(self):
        ui = Mock()
        ui.menu.return_value = "system-gh"
        admin = tui.Administration(Mock(), setup, ui=ui)
        with (patch.dict(os.environ, {"LUCHTAR_CONSOLE": "1"}),
              patch.object(tui.shutil, "which", side_effect=lambda tool, **kw: None if kw else "/home/user/bin/gh"),
              patch.object(setup, "native_detect", return_value="Instalado"),
              patch.object(setup, "native_session_state", return_value="Disponible"),
              patch.object(setup, "ubuntu", return_value=True),
              patch.object(setup, "native_setup") as login, self.assertRaises(SystemExit) as request):
            admin.native("Git y GitHub")
        self.assertEqual(request.exception.code, 42)
        self.assertIn("system-gh", dict(ui.menu.call_args.args[1]))
        login.assert_not_called()
