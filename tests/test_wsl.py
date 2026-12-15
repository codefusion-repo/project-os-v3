"""No system changes. Only fixture files, simulated identities and terminal transitions."""
from contextlib import nullcontext, redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import socket
import stat
import struct
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

from test_administration import ROOT, load, setup, tui

wsl = load("wsl")
SHA = "a" * 40
# Linux POSIX ACL v2: owner rw, owning group none, named group read, mask read, other none.
READ_ACL = struct.pack("<I", 2) + b"".join(struct.pack("<HHi", *entry) for entry in (
    (1, 6, -1), (4, 0, -1), (8, 4, 65534), (16, 4, -1), (32, 0, -1)))


class Preparation(unittest.TestCase):
    def setUp(self):
        self.enterContext(redirect_stdout(io.StringIO()))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(wsl, "HOMES", self.root))
        self.command = self.enterContext(patch.object(wsl, "command"))
        self.enterContext(patch.object(wsl.grp, "getgrall", return_value=[]))

    def test_base_packages_use_one_native_query_and_handle_partial_results(self):
        installed = "ca-certificates\tinstalled\npython3.12-venv\tinstalled\ngit\tinstalled\npython3.12\tinstalled\n"
        for output, code, expected in (
                (installed, 0, ()),
                ("git\tinstalled\npython3.12\tconfig-files\n", 1,
                 ("python3.12", "python3.12-venv", "ca-certificates")),
                ("", 1, wsl.BASE),
                (installed + "git\tinstalled\n", 0, ("git",))):
            with self.subTest(output=output, code=code):
                self.command.reset_mock()
                self.command.return_value = SimpleNamespace(stdout=output, returncode=code)
                self.assertEqual(wsl.base_missing(), expected)
                self.command.assert_called_once_with("/usr/bin/dpkg-query", "-W",
                    "-f=${Package}\t${db:Status-Status}\n", *wsl.BASE, capture=True, check=False)
        for output, code in ((installed, 2), (installed, 1), ("unknown\tinstalled\n", 0),
                             ("git installed\n", 0)):
            with self.subTest(output=output, code=code):
                self.command.return_value = SimpleNamespace(stdout=output, returncode=code)
                with self.assertRaisesRegex(SystemExit, "dpkg"):
                    wsl.base_missing()

    def test_session_checks_host_prerequisites_without_creating_a_second_venv(self):
        with patch.object(wsl, "as_operator", return_value=0) as run:
            wsl.verify_session("worker")
            run.assert_called_once()
            name, script = run.call_args.args
            self.assertEqual(name, "worker")
            self.assertIn("/usr/bin/git --version", script)
            self.assertIn("test -s /etc/ssl/certs/ca-certificates.crt", script)
            self.assertIn("WSL_INTEROP", script)
            self.assertIn("cmd.exe", script)
            self.assertIn("/usr/bin/python3.12 -I -B -c", script)
            self.assertIn("import sys,venv,ensurepip", script)
            self.assertIn("sys.version_info[:2] == (3,12)", script)
            self.assertNotIn("mktemp", script)
            self.assertNotIn("-m venv", script)
            run.return_value = 1
            with self.assertRaisesRegex(SystemExit, "Git y venv"):
                wsl.verify_session("worker")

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

    def test_only_private_operator_created_and_oobe_rejects_unexpected_identity(self):
        user = SimpleNamespace(pw_name="projectos", pw_uid=1000, pw_gid=1000, pw_shell="/bin/bash", pw_dir=str(self.root))
        users = []
        with (patch.object(wsl.pwd, "getpwall", return_value=users),
              patch.object(wsl.os.path, "lexists", return_value=False),
              patch.object(wsl, "account", return_value=user),
              patch.object(wsl, "trusted_parent"), patch.object(wsl, "operational") as check):
            self.assertEqual(wsl.operator(None, True), ("projectos", True))
            wsl.prepare_operator("projectos", True, True)
            self.command.assert_called_once_with("/usr/sbin/useradd", "--uid", "1000", "--create-home", "--home-dir",
                str(self.root / "projectos"), "--user-group", "--shell", "/bin/bash", "-K", "HOME_MODE=0700", "projectos")
            check.assert_called_once_with(user)
            users.append(user)
            with self.assertRaisesRegex(SystemExit, "inicialización"):
                wsl.operator(None, True)
            user.pw_uid = 1001
            with self.assertRaisesRegex(SystemExit, "UID"):
                wsl.prepare_operator("projectos", False, True)
            self.assertEqual(self.command.call_count, 1)

    def test_reuse_compatible_account_without_changing_any_existing_permissions(self):
        users = [SimpleNamespace(pw_name=n, pw_uid=uid, pw_shell="/bin/bash", pw_dir=str(self.root))
                 for uid, n in enumerate(["human", "worker", "other"], 1000)]
        def check(user):
            if user is users[0]:
                raise SystemExit("privileged")
        with (patch.object(wsl.pwd, "getpwall", return_value=users),
              patch.object(wsl.os.path, "lexists", return_value=False),
              patch.object(wsl, "account", side_effect=lambda n: next(u for u in users if u.pw_name == n)),
              patch.object(wsl, "operational", side_effect=check), patch.object(os, "chmod") as chmod,
              patch("builtins.input", return_value="worker")):
            self.assertEqual(wsl.operator("other", False), ("other", False))
            self.assertEqual(wsl.operator("human", False), ("worker", False))
            users.pop()
            selected = wsl.operator(None, False)
            self.assertEqual(selected, ("worker", False))
            wsl.prepare_operator(*selected, False)
            users.pop()
            self.assertEqual(wsl.operator("human", False), ("projectos", True))
            self.command.assert_not_called()
            chmod.assert_not_called()

    def test_existing_privileged_accounts_and_occupied_home_offer_a_private_alternative(self):
        users = [SimpleNamespace(pw_name=name, pw_uid=uid, pw_gid=uid, pw_shell="/bin/bash", pw_dir=str(self.root))
                 for uid, name in enumerate(("admin1", "projectos"), 1000)]
        output = io.StringIO()
        with (redirect_stdout(output), patch.object(wsl.pwd, "getpwall", return_value=users),
              patch.object(wsl, "account", side_effect=lambda n: next(u for u in users if u.pw_name == n)),
              patch.object(os, "fstat", return_value=SimpleNamespace(st_uid=0)),
              patch.object(os, "getgrouplist", side_effect=lambda n, gid: [gid]),
              patch.object(wsl.grp, "getgrgid", side_effect=lambda g:
                           SimpleNamespace(gr_name="docker" if g == 1001 else "users")),
              patch.object(wsl, "sudo_access", return_value=True),
              patch.object(os.path, "lexists", side_effect=lambda path: str(path) in ("/home/projectos", "/home/taken", str(self.root / "taken"))),
              patch("builtins.input", return_value="worker") as answer):
            self.assertEqual(wsl.operator("projectos", False), ("worker", True))
            self.assertIn("política sudo", output.getvalue())
            self.assertIn("Grupos incompatibles: docker", output.getvalue())
            users.pop()  # Even an orphaned home is never adopted.
            for name in ("", "admin1", "taken", "../bad", "-r"):
                answer.return_value = name
                with self.assertRaises(SystemExit):
                    wsl.operator(None, False)
            users.clear()
            with self.assertRaisesRegex(SystemExit, "ocupado"):
                wsl.operator(None, True)
            with patch.object(wsl, "trusted_parent"), self.assertRaisesRegex(SystemExit, "ocupado"):
                wsl.prepare_operator("taken", True, False)
            self.command.assert_not_called()

    def test_orphan_uid_and_group_are_excluded_before_useradd(self):
        orphan = self.root / "projectos"
        orphan.mkdir(mode=0o700)
        (orphan / "private").write_bytes(b"original")
        user = SimpleNamespace(pw_uid=1002, pw_gid=1002)
        info = SimpleNamespace(st_uid=1001, st_gid=1001, st_mode=stat.S_IFDIR | 0o700)
        original = Path.lstat
        with (patch.object(wsl.pwd, "getpwall", return_value=[SimpleNamespace(pw_uid=1000)]),
              patch.object(Path, "lstat", lambda p: info if p == orphan else original(p)),
              patch.object(wsl, "trusted_parent"), patch.object(wsl, "account", return_value=user),
              patch.object(wsl, "operational")):
            wsl.prepare_operator("worker", True, False)
            self.assertEqual(self.command.call_args.args[1:3], ("--uid", "1002"))
            info.st_mode = stat.S_IFLNK | 0o777
            with self.assertRaisesRegex(SystemExit, "enlazado"):
                wsl.prepare_operator("worker", True, False)
            self.command.assert_called_once()
        self.assertEqual(orphan.stat().st_mode & 0o777, 0o700)
        self.assertEqual((orphan / "private").read_bytes(), b"original")

    def test_renew_entry_after_interrupted_config_without_adopting_foreign_code(self):
        conf, entry = self.root / "wsl.conf", self.root / "luchtar"
        conf.write_text(wsl.configured("", "projectos"))
        code = (ROOT / "tools/wsl.py").read_bytes()
        (self.root / "wsl.py").write_bytes(code)
        previous = code + b"\n# Previous verified source.\n"
        users = [SimpleNamespace(pw_name=name, pw_uid=uid, pw_gid=uid, pw_dir=str(self.root), pw_shell="/bin/bash")
                 for uid, name in enumerate(("projectos", "worker"), 1000)]
        entry.write_bytes(wsl.installed_source(b"foreign", "projectos"))
        entry.chmod(0o755)
        def write(path, data, mode, **_):
            if path == entry and interrupt:
                raise InterruptedError()
            path.write_bytes(data)
            path.chmod(mode)
        def prepare():
            wsl.provision(self.root, SHA, write, ["1001"], verify_previous=lambda old, hint: old == previous)
        self.command.return_value.returncode = 0
        with (patch.object(wsl, "CONF", conf), patch.object(wsl, "CONSOLE", entry),
              patch.object(wsl, "console"), patch.object(wsl, "trusted", side_effect=lambda p, **_: p.lstat()),
              patch.object(wsl.pwd, "getpwall", return_value=users),
              patch.object(wsl, "account", side_effect=lambda n: next(p for p in users if p.pw_name == n)),
              patch.object(os, "fstat", return_value=SimpleNamespace(st_uid=0)),
              patch.object(os, "getgrouplist", side_effect=lambda n, gid: [gid]),
              patch.object(wsl.grp, "getgrgid", side_effect=lambda g:
                           SimpleNamespace(gr_name="sudo" if g == 1000 else "users")),
              patch.object(wsl, "sudo_access", return_value=False),
              patch.object(wsl, "base_missing", return_value=()),
              patch.object(wsl, "installed_revision_hint", return_value=None),
              patch.object(wsl, "effective"), patch.object(wsl, "verify_session"),
              patch.object(wsl, "install") as install, patch("builtins.input", side_effect=["n", "s", "s"]) as consent):
            with self.assertRaisesRegex(SystemExit, "desconocida"):
                prepare()
            consent.assert_not_called()
            self.assertTrue(entry.read_bytes().startswith(b"foreign"))
            original = wsl.installed_source(previous, "projectos")
            entry.write_bytes(original)
            with self.assertRaisesRegex(SystemExit, "cancelada"):
                prepare()
            self.assertIn("default=projectos", conf.read_text())
            interrupt = True
            with self.assertRaises(InterruptedError):
                prepare()
            self.assertIn("default=worker", conf.read_text())
            self.assertEqual(entry.read_bytes(), original)
            install.assert_not_called()
            interrupt = False
            prepare()
            self.assertEqual(wsl.entry_bytes("worker"), wsl.installed_source(code, "worker"))
            with self.assertRaises(SystemExit):
                wsl.entry_bytes("projectos")
            install.assert_called_once_with("worker", self.root, SHA, ci_run=None)

    def test_installed_revision_hint_drops_privileges_and_tolerates_missing_ref(self):
        user = SimpleNamespace(pw_uid=1100, pw_gid=1100, pw_dir=str(self.root))
        with patch.object(wsl, "account", return_value=user):
            self.command.return_value = SimpleNamespace(returncode=0, stdout=SHA + "\n")
            self.assertEqual(wsl.installed_revision_hint("worker"), SHA)
            self.command.assert_called_once_with(
                "/usr/bin/setpriv", "--reuid", "1100", "--regid", "1100", "--init-groups",
                "--no-new-privs", "/usr/bin/git",
                "--git-dir=" + str(self.root / ".local/share/luchtar/.git"),
                "rev-parse", "--verify", "refs/project-os/installed-v1",
                capture=True, check=False, timeout=5)
            self.command.return_value.stdout = "foreign\n"
            self.assertIsNone(wsl.installed_revision_hint("worker"))
            self.command.return_value.returncode = 128
            self.command.return_value.stdout = SHA
            self.assertIsNone(wsl.installed_revision_hint("worker"))
            self.command.side_effect = FileNotFoundError()
            self.assertIsNone(wsl.installed_revision_hint("worker"))

    def test_native_identity_rejects_changed_groups_and_sudo_policy_before_session(self):
        worker = SimpleNamespace(pw_uid=1100, pw_gid=1100, pw_name="worker", pw_dir=str(self.root))
        with (patch.object(wsl, "account", return_value=worker), patch.object(wsl.pwd, "getpwall", return_value=[worker]),
              patch.object(os, "getuid", return_value=1100), patch.object(os, "geteuid", return_value=1100),
              patch.object(os, "getgrouplist", return_value=[1100]),
              patch.object(wsl.grp, "getgrgid", return_value=SimpleNamespace(gr_name="sudo")) as group,
              patch.dict(os.environ, {"WSL_INTEROP": "", "PATH": "/usr/bin"}),
              patch.object(wsl, "policy_changed", return_value=True), patch.object(os, "execl") as session):
            for reason in ("sudo", "política"):
                with self.assertRaisesRegex(SystemExit, reason):
                    wsl.dispatch("worker", "session", [])
                group.return_value.gr_name = "users"
            self.command.assert_not_called()
            session.assert_not_called()

    def test_any_sudo_grant_excludes_operator_and_unknown_denial_fails_closed(self):
        for status, listing, expected in (
            (0, "(ALL : ALL) ALL", True),
            (1, "User worker is not allowed to run sudo on host.", False),
            (0, "User worker is not allowed to run sudo on host.\n", False),
            (0, "User another is not allowed to run sudo on host.", True),
            (0, "User worker is not allowed to run sudo on host.\n(ALL) /bin/sh", True),
            (1, "User worker is not allowed to run sudo on host.\nsudo: policy error", None),
            (2, "User worker is not allowed to run sudo on host.", None),
            (0, "(ALL) NOPASSWD: ALL", True),
            (0, "(ALL) /bin/sh", True),
            (1, "sudo: policy plugin error", None),
        ):
            self.command.return_value = SimpleNamespace(returncode=status, stdout=listing, stderr="")
            if expected is None:
                with self.assertRaises(SystemExit):
                    wsl.sudo_access("worker")
            else:
                self.assertIs(wsl.sudo_access("worker"), expected)

    @unittest.skipUnless(os.environ.get("GITHUB_ACTIONS") == "true", "Native sudo on the disposable CI runner")
    def test_native_sudo_denial_from_root_listing(self):
        result = subprocess.run(["/usr/bin/sudo", "-n", "/usr/bin/env", "LC_ALL=C.UTF-8",
                                 "/usr/bin/sudo", "-n", "-l", "-U", "nobody"],
                                text=True, capture_output=True, check=False)
        self.assertIn("User nobody is not allowed to run sudo on ", result.stdout + result.stderr)
        self.command.return_value = result
        self.assertIs(wsl.sudo_access("nobody"), False)

    def test_operator_identity_tty_groups_and_socket_probe(self):
        worker = SimpleNamespace(pw_uid=1001, pw_name="worker", pw_gid=1001, pw_dir=str(self.root))
        users = [worker]
        with (patch.object(wsl.pwd, "getpwall", return_value=users),
              patch.object(wsl.os, "fstat", return_value=SimpleNamespace(st_uid=1001)) as terminal,
              patch.object(wsl.os, "getgrouplist", return_value=[1001]),
              patch.object(wsl.grp, "getgrgid", return_value=SimpleNamespace(gr_name="docker")) as group,
              patch.object(wsl, "sudo_access", return_value=False) as sudo):
            with self.assertRaisesRegex(SystemExit, "Terminal"):
                wsl.operational(worker)
            terminal.return_value.st_uid = 1000
            users.append(SimpleNamespace(pw_uid=worker.pw_uid))
            with self.assertRaisesRegex(SystemExit, "UID"):
                wsl.operational(worker)
            users.pop()
            self.root.chmod(0o755)
            with self.assertRaisesRegex(SystemExit, "privado"):
                wsl.operational(worker)
            self.root.chmod(0o700)
            with self.assertRaisesRegex(SystemExit, "docker"):
                wsl.operational(worker)
            group.return_value.gr_name = "users"
            sudo.return_value = True
            with self.assertRaisesRegex(SystemExit, "sudo"):
                wsl.operational(worker)
            sudo.return_value = False
            self.command.return_value.returncode = 1
            with self.assertRaisesRegex(SystemExit, "sockets"):
                wsl.operational(worker)
            self.command.return_value.returncode = 0
            wsl.operational(worker)
            self.assertTrue(self.command.call_args.kwargs["capture"])
            self.assertEqual(self.command.call_args.args[:3], ("/usr/bin/setpriv", "--reuid", "worker"))

    def test_wsl_conf_group_and_acl_block_replacement_before_account_and_apt(self):
        conf = self.root / "wsl.conf"
        conf.write_text("[user]\ndefault=worker\n")
        atomic = Mock()
        shell = (ROOT / "provision.sh").read_text()
        guard = shell[shell.index("if [ -e /etc/wsl.conf ]"):shell.index("    # The Windows host")]

        def before_bootstrap_apt(gid):
            return subprocess.run(["sh", "-ec", guard.replace("/etc", ".").replace("$(id -g)", str(gid))],
                                  cwd=self.root, capture_output=True).returncode

        self.assertEqual(before_bootstrap_apt(conf.stat().st_gid), 0)
        with (patch.object(wsl, "CONF", conf), patch.object(wsl, "console"),
              patch.object(wsl, "trusted", side_effect=lambda path, **_: path.stat()),
              patch.object(wsl, "operator", return_value=("worker", True)),
              patch.object(wsl, "prepare_operator") as prepare, patch.object(wsl, "apt") as apt,
              patch("builtins.input") as consent):
            for kind in ("group", "acl"):
                gid = conf.stat().st_gid
                if kind == "acl":
                    os.setxattr(conf, "system.posix_acl_access", READ_ACL)
                else:
                    gid += 1  # Simulate a replacement with a different GID.
                with self.subTest(kind=kind), patch.object(os, "getegid", return_value=gid):
                    self.assertEqual(before_bootstrap_apt(gid), 1)
                    with self.assertRaisesRegex(SystemExit, "grupo o la ACL"):
                        wsl.provision(self.root, SHA, atomic, ["new"])
                    self.assertEqual(conf.read_text(), "[user]\ndefault=worker\n")
            consent.assert_not_called()
            prepare.assert_not_called()
            apt.assert_not_called()
            self.command.assert_not_called()
            atomic.assert_not_called()
            self.assertEqual(os.getxattr(conf, "system.posix_acl_access"), READ_ACL)

    def test_windows_preparation_restart_then_install_with_same_identity(self):
        conf = self.root / "wsl.conf"
        entry = self.root / "luchtar"
        (self.root / "wsl.py").write_bytes(b"fixture")
        user = SimpleNamespace(pw_name="worker", pw_dir=str(self.root), pw_uid=1102)
        limits = ["nat", "-", "2", "-"]
        def write(path, data, mode, **_):
            path.write_bytes(data)
            path.chmod(mode)
        atomic = Mock(side_effect=write)
        with (patch.object(wsl, "CONF", conf), patch.object(wsl, "CONSOLE", entry),
              patch.object(wsl, "console"), patch.object(wsl, "trusted",
                  side_effect=lambda path, **_: path.lstat() if path.exists() else None),
              patch.object(wsl.pwd, "getpwall", return_value=[user]),
              patch.object(wsl, "policy_changed", return_value=False),
              patch.object(wsl, "account", return_value=user),
              patch.object(wsl, "operator", return_value=("worker", False)),
              patch.object(wsl, "prepare_operator"), patch.object(wsl, "operational"),
              patch.object(wsl, "base_missing", side_effect=[wsl.BASE] * 2 + [()] * 7),
              patch.object(wsl, "effective") as effective, patch.object(wsl, "verify_session") as session,
              patch.object(wsl, "install") as install, patch("builtins.input", return_value="n") as consent,
              patch.dict(os.environ, {"WSL_DISTRO_NAME": "Existing Ubuntu"})):
            with self.assertRaisesRegex(SystemExit, "cancelada"):
                wsl.provision(self.root, SHA, atomic, [*limits, "1102"])
            atomic.assert_not_called()
            self.command.assert_not_called()
            consent.reset_mock()
            consent.return_value = "s"
            with self.assertRaises(SystemExit) as stop:
                wsl.provision(self.root, SHA, atomic, [*limits, "1102"])
            self.assertEqual(stop.exception.code, 75)
            self.assertIn("default=worker", conf.read_text())
            install.assert_not_called()
            self.assertEqual(self.command.call_args.args[-4:], wsl.BASE)
            self.command.reset_mock()
            with self.assertRaises(SystemExit) as restart:
                wsl.provision(self.root, SHA, atomic, [*limits, "0"])
            self.assertEqual(restart.exception.code, 75)
            install.assert_not_called()
            # No replacement required. Both the ACL and a different group are compatible.
            os.setxattr(conf, "system.posix_acl_access", READ_ACL)
            with patch.object(os, "getegid", return_value=conf.stat().st_gid + 1):
                for _ in range(2):
                    wsl.provision(self.root, SHA, atomic, [*limits, "1102"])
            self.assertEqual(os.getxattr(conf, "system.posix_acl_access"), READ_ACL)
            self.command.assert_not_called()
            consent.assert_called_once()
            self.assertEqual(atomic.call_count, 2)
            self.assertEqual(effective.call_args.args[1], limits)
            self.assertEqual(session.call_args_list, [call("worker")] * 2)
            self.assertEqual(install.call_args_list, [call("worker", self.root, SHA, ci_run=None)] * 2)

    def test_fresh_windows_consent_is_not_repeated_in_ubuntu(self):
        conf = self.root / "wsl.conf"
        entry = self.root / "luchtar"
        (self.root / "wsl.py").write_bytes(b"fixture")
        user = SimpleNamespace(pw_name="projectos", pw_uid=1000)
        limits = ["nat", "-", "2", "-"]
        def write(path, data, mode, **_):
            path.write_bytes(data)
            path.chmod(mode)
        with (patch.object(wsl, "CONF", conf), patch.object(wsl, "CONSOLE", entry),
              patch.object(wsl, "console"), patch.object(wsl, "trusted",
                  side_effect=lambda path, **_: path.lstat() if path.exists() else None),
              patch.object(wsl, "policy_changed", return_value=False),
              patch.object(wsl, "operator", return_value=("projectos", True)) as operator,
              patch.object(wsl, "account", return_value=user),
              patch.object(wsl, "prepare_operator"), patch.object(wsl, "operational"),
              patch.object(wsl, "base_missing", return_value=()), patch.object(wsl, "apt"),
              patch.object(wsl, "effective"), patch.object(wsl, "verify_session"),
              patch.object(wsl, "install") as install, patch("builtins.input") as consent,
              patch.object(wsl.pwd, "getpwall", return_value=[user])):
            with self.assertRaises(SystemExit) as restart:
                wsl.provision(self.root, SHA, write, [*limits, "new-approved"], ci_run=42)
            self.assertEqual(restart.exception.code, wsl.RESTART)
            consent.assert_not_called()
            install.assert_not_called()
            wsl.provision(self.root, SHA, None, [*limits, "approved:1000"], ci_run=42)
            consent.assert_not_called()
            operator.assert_called_once()
            install.assert_called_once_with("projectos", self.root, SHA, approved=True, ci_run=42)
            with patch.object(wsl, "policy_changed", return_value=True), self.assertRaisesRegex(SystemExit, "Cambió"):
                wsl.provision(self.root, SHA, None, [*limits, "approved:1000"], ci_run=42)
            with patch.object(user, "pw_uid", 1001), self.assertRaisesRegex(SystemExit, "Cambió"):
                wsl.provision(self.root, SHA, None, [*limits, "approved:1000"], ci_run=42)
            conf.write_text(conf.read_text().replace("enabled=false", "enabled=true", 1))
            with self.assertRaisesRegex(SystemExit, "Cambió"):
                wsl.provision(self.root, SHA, None, [*limits, "approved:1000"], ci_run=42)
            install.assert_called_once()

    def test_effects_override_configuration(self):
        files = {"/proc/1/stat": "1 (systemd) " + "0 " * 20, "/proc/uptime": "100 0",
                 "/proc/1/comm": "systemd\n", "/proc/self/mountinfo": "1 2 3 4 / - ext4 fs",
                 "/proc/meminfo": "MemTotal: 8100000 kB\nSwapTotal: 4194300 kB\n"}
        expected = ["mirrored", "8388608", "4", "4194304"]
        self.command.return_value.stdout = "mirrored"
        with (patch.object(Path, "read_text", lambda path: files[str(path)]),
              patch.object(Path, "glob", return_value=[]),
              patch.object(Path, "iterdir", return_value=[Path("eth0")]),
              patch.object(wsl.time, "time", return_value=200),
              patch.object(wsl.os, "sched_getaffinity", return_value=set(range(4)))):
            wsl.effective(50, expected)
            for values in (["nat", *expected[1:]], [*expected[:2], "8", expected[3]], [expected[0], "4000000", *expected[2:]], [*expected[:3], "0"]):
                with self.assertRaises(SystemExit):
                    wsl.effective(50, values)
            with self.assertRaises(SystemExit):
                wsl.effective(195, [])
            files["/proc/self/mountinfo"] += "\n4 5 6 7 /mnt/c - 9p drvfs"
            with self.assertRaises(SystemExit) as stop:
                wsl.effective(50, [])
            self.assertEqual(stop.exception.code, 75)

    def test_admin_install_and_native_open_check_their_own_session(self):
        # Run both shell paths with real bash and a temporary bus socket.
        uid = os.getuid()
        runtime = self.root / "runtime"
        runtime.mkdir()
        bus = self.enterContext(socket.socket(socket.AF_UNIX))
        bus.bind(str(runtime / "bus"))
        self.enterContext(patch.object(wsl, "operational"))
        self.enterContext(patch.object(wsl, "launcher", return_value=(self.root / "project-os",
            b'import os; raise SystemExit(os.environ["LUCHTAR_RETURN"])')))
        self.enterContext(patch.object(wsl.sys, "argv", []))
        user = SimpleNamespace(pw_uid=uid)
        self.enterContext(patch.object(wsl, "account", return_value=user))
        conf = self.root / "wsl.conf"
        conf.write_text("[user]\ndefault=worker\n")
        self.enterContext(patch.object(wsl, "CONF", conf))
        self.enterContext(patch.object(wsl, "effective"))
        self.enterContext(patch.object(wsl.grp, "getgrgid", return_value=SimpleNamespace(gr_name="users")))
        self.enterContext(patch.object(wsl.os, "isatty", return_value=True))
        self.enterContext(patch.object(wsl.os, "access", return_value=True))
        self.enterContext(patch.dict(os.environ, {"WSL_INTEROP": ""}))
        failure = None

        def script(text, native):
            query = (f"/usr/bin/loginctl show-user {uid} -p Sessions --value" if native else
                     "/usr/bin/loginctl show-session self -p User --value")
            text = text.replace(query, "false" if failure == "registration" else f"echo {uid}")
            text = text.replace('/usr/bin/loginctl show-session "$session" -p Service --value',
                                "echo sshd" if failure == "foreign" else "echo login")
            self.assertNotIn("/usr/bin/loginctl", text)
            for tool in ("busctl", "systemctl"):
                text = text.replace("/usr/bin/" + tool, "false" if failure == tool else "true")
            return text.replace("/home/worker", str(self.root)).replace(f"/run/user/{uid}", str(runtime))

        def environment():
            env = dict(HOME=str(self.root), XDG_RUNTIME_DIR=str(runtime),
                       DBUS_SESSION_BUS_ADDRESS=f"unix:path={runtime}/bus")
            if failure == "address":
                del env["DBUS_SESSION_BUS_ADDRESS"]
            if failure == "busy":
                del env["XDG_RUNTIME_DIR"]
            if failure == "trailing_slash":
                env["XDG_RUNTIME_DIR"] += "/"
            if failure == "double_slash":
                env["XDG_RUNTIME_DIR"] += "//"
            if failure == "wrong_runtime":
                env["XDG_RUNTIME_DIR"] += "/other/"
            if failure == "double_bus_slash":
                env["XDG_RUNTIME_DIR"] += "/"
                env["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={runtime}//bus"
            return env

        def login(*args, check):
            scope, child = args[:args.index("--")], args[args.index("--") + 1:]
            self.assertEqual(scope[:4], ("/usr/bin/systemd-run", "--system", "--scope", "--slice=system.slice"))
            self.assertIn("--expand-environment=no", scope)
            self.assertEqual(child[:-2], ("/usr/sbin/runuser", "--pty", "--login", "--shell", "/bin/bash", "--command"))
            self.assertEqual(child[-1], "worker")
            return subprocess.run(["/bin/bash", "-c", script(child[-2], False)], env=environment(), capture_output=True)

        def native(action, args):
            with patch.object(os, "execl") as execute:
                wsl.dispatch("worker", action, args)
            command = execute.call_args.args
            self.assertEqual(command[:6], ("/bin/bash", "bash", "--noprofile", "--norc", "-p", "-c"))
            env = environment()
            return subprocess.Popen([command[0], *command[2:-1], script(command[-1], True)], env=env,
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

        self.command.side_effect = login
        for failure in (None, "trailing_slash", "double_slash", "wrong_runtime", "double_bus_slash",
                        "registration", "foreign", "busy", "address", "busctl", "systemctl", "socket"):
            accepted = failure in (None, "trailing_slash")
            if failure == "socket":
                (runtime / "bus").unlink()
            with self.subTest(failure=failure):
                with native("session", []) as session:
                    self.assertEqual(wsl.as_operator("worker", "exit 0") == 0, accepted or failure == "foreign")
                    self.assertEqual(session.stdout.read(1), b"." if accepted else b"")
                    for menu in ("home", "AWS CLI v2", "repair"):
                        run = subprocess.run
                        def bash(args):
                            return run([*args[:-1], script(args[-1], True)], env=environment(), capture_output=True)
                        with patch.object(subprocess, "run", side_effect=bash), self.assertRaises(SystemExit) as exit:
                            wsl.dispatch("worker", "open", [menu])
                        if accepted:
                            wsl.launcher.assert_called_with(repair=menu == "repair")
                            self.assertEqual(exit.exception.code, "" if menu == "repair" else menu)
                            self.assertIsNone(session.poll())
                        else:
                            self.assertEqual(exit.exception.code, "Revisa la sesión de usuario.")
                self.assertTrue(session.stdin.closed and session.stdout.closed)
                self.assertIsNotNone(session.returncode)
        self.assertEqual(wsl.launcher.call_count, 6)

    def test_exact_source_and_fresh_login_before_ui(self):
        self.command.return_value.returncode = 0
        with patch.object(wsl, "account", return_value=SimpleNamespace(pw_uid=1100)):
            wsl.install("worker", self.root, SHA)
            first, = self.command.call_args_list
            self.assertIn("--login", first.args)
            self.assertEqual(first.args[-1], "worker")
            self.assertIn('expected_revision=sha, initial_approved=approved', first.args[-2])
            self.assertNotIn("./install.sh", first.args[-2])
            self.assertIn('["launcher"]()', first.args[-2])
            self.assertIn(SHA, first.args[-2])
            self.assertNotIn("PATH=", first.args[-2])
            self.command.return_value.returncode = 1
            with self.assertRaises(SystemExit):
                wsl.install("worker", self.root, SHA)

    def test_bootstrap_reuses_registered_source_gate_and_rejects_drift(self):
        shell = (ROOT / "provision.sh").read_text()
        script = shell.split("-ISB -c '", 1)[1].rsplit("'", 1)[0]
        compile(script, "provision.sh", "exec")
        namespace = {}
        exec(script.partition("\ntry:\n    bootstrap()")[0], namespace)
        gate = namespace["runpy"].run_path(str(ROOT / "local-bridge/src/project_os_bridge/distribution.py"))
        gate.update({"evidence": Mock(side_effect=AssertionError("Bridge receipt is not needed")),
                     "successful_run": Mock(side_effect=AssertionError("CI already accredited in Windows")),
                     "atomic_file": Mock()})
        def check_snapshot(source, sha, atomic, expected, *, verify_previous, ci_run):
            self.assertEqual((source / "ci-snapshot").read_bytes(), f"{sha}:{ci_run}".encode("ascii"))
            self.assertEqual(stat.S_IMODE((source / "ci-snapshot").stat().st_mode), 0o644)
        provision = Mock(side_effect=check_snapshot)
        contents = {"distribution.py": (ROOT / "local-bridge/src/project_os_bridge/distribution.py").read_bytes(),
                    "wsl.py": (ROOT / "tools/wsl.py").read_bytes()}
        administrative = gate["administrative_source"](contents["wsl.py"], contents["distribution.py"])
        digest = hashlib.sha256(administrative + b"\n").hexdigest()

        def staged(path):
            if path.endswith("distribution.py"):
                return gate
            data = Path(path).read_bytes()
            compile(data, path, "exec")
            self.assertEqual(hashlib.sha256(data + b"\n").hexdigest(), digest)
            return {"provision": provision}
        namespace["get"] = Mock(side_effect=lambda url: contents[url.split("/")[-1]])
        temporary = tempfile.TemporaryDirectory
        actual = Path.lstat
        parent = SimpleNamespace(st_mode=stat.S_IFDIR | 0o755, st_uid=0)
        with (patch.object(wsl.sys, "argv", ["", str(ROOT / "provision.sh"), "nat", "-", "2", "-", SHA + ":" + digest + ":42", "new"]),
              patch.object(Path, "lstat", lambda path: parent if path == Path("/opt") else actual(path)),
              patch.object(tempfile, "TemporaryDirectory", side_effect=lambda **_: temporary(dir=self.root)),
              patch.object(namespace["runpy"], "run_path", side_effect=staged)):
            namespace["bootstrap"]()
            gate["evidence"].assert_not_called()
            gate["successful_run"].assert_not_called()
            self.assertEqual(namespace["get"].call_count, 2)
            self.assertTrue(all(call.args[0].startswith("https://raw.githubusercontent.com/") and SHA in call.args[0]
                                for call in namespace["get"].call_args_list))
            self.assertEqual(provision.call_args.kwargs["ci_run"], 42)
            self.assertEqual(provision.call_args.args[1], SHA)
            self.assertEqual(provision.call_args.args[3], ["nat", "-", "2", "-", "new"])
            with patch.object(parent, "st_uid", 1001), self.assertRaisesRegex(SystemExit, "/opt"):
                namespace["bootstrap"]()
            with patch.dict(contents, {"wsl.py": contents["wsl.py"] + b"# changed"}), self.assertRaisesRegex(SystemExit, "fuente administrativa"):
                namespace["bootstrap"]()
            with patch.dict(contents, {"distribution.py": contents["distribution.py"] + b"# changed"}), self.assertRaisesRegex(SystemExit, "fuente administrativa"):
                namespace["bootstrap"]()
            provision.assert_called_once()

    def test_bootstrap_continuation_uses_protected_bytes_without_network(self):
        shell = (ROOT / "provision.sh").read_text()
        script = shell.split("-ISB -c '", 1)[1].rsplit("'", 1)[0]
        namespace = {}
        exec(script.partition("\ntry:\n    bootstrap()")[0], namespace)
        admin = (b'POLICY = b"fixture policy"\n'
                 b'def provision(source, sha, atomic, expected, *, ci_run):\n'
                 b'    assert atomic is None and expected[-1] == "approved:1000" and ci_run == 42\n'
                 b'    assert (source / "local-bridge/src/project_os_bridge/distribution.py").read_bytes() == POLICY\n'
                 b'    assert (source / "ci-snapshot").read_bytes() == f"{sha}:{ci_run}".encode("ascii")\n'
                 b'    raise SystemExit("continued")\n')
        digest = hashlib.sha256(admin + b"\n").hexdigest()
        data = wsl.installed_source(admin, "projectos")
        entry = Path("/usr/local/sbin/luchtar")
        actual = Path.lstat
        read = Path.read_bytes
        parent = SimpleNamespace(st_mode=stat.S_IFDIR | 0o755, st_uid=0)
        info = SimpleNamespace(st_mode=stat.S_IFREG | 0o755, st_uid=0, st_nlink=1, st_size=len(data))
        namespace["get"] = Mock(side_effect=AssertionError("unexpected network"))
        temporary = tempfile.TemporaryDirectory
        with (patch.object(wsl.sys, "argv", ["", str(ROOT / "provision.sh"), "nat", "-", "2", "-", SHA + ":" + digest + ":42", "approved:1000"]),
              patch.object(Path, "lstat", lambda path: info if path == entry else
                           parent if path in entry.parents or path == Path("/opt") else actual(path)),
              patch.object(Path, "read_bytes", lambda path: data if path == entry else read(path)),
              patch.object(tempfile, "TemporaryDirectory", side_effect=lambda **_: temporary(dir=self.root))):
            with self.assertRaisesRegex(SystemExit, "continued"):
                namespace["bootstrap"]()
            with patch.object(info, "st_uid", 1000), self.assertRaisesRegex(SystemExit, "insegura"):
                namespace["bootstrap"]()
            with patch.object(parent, "st_mode", stat.S_IFDIR | 0o777), self.assertRaisesRegex(SystemExit, "inseguro|/opt"):
                namespace["bootstrap"]()
            data = wsl.installed_source(admin, "other")
            with self.assertRaisesRegex(SystemExit, "cambió"):
                namespace["bootstrap"]()
            data = wsl.installed_source(admin + b"# changed", "projectos")
            with self.assertRaisesRegex(SystemExit, "cambió"):
                namespace["bootstrap"]()
        namespace["get"].assert_not_called()


class Console(unittest.TestCase):
    def setUp(self):
        self.enterContext(redirect_stdout(io.StringIO()))

    def test_open_does_not_require_access_to_private_wsl_conf(self):
        with (patch.object(wsl, "trusted"), patch.object(wsl, "CONSOLE", Path(wsl.__file__)),
              patch.object(wsl.sys, "argv", ["luchtar", "open", "home"]),
              patch.object(os, "getuid", return_value=1111), patch.object(wsl.pwd, "getpwuid",
                  return_value=SimpleNamespace(pw_name="worker")),
              patch.object(Path, "read_text", side_effect=PermissionError),
              patch.object(wsl, "entry_bytes", return_value=b"entry") as verify,
              patch.object(wsl, "dispatch") as launch):
            wsl.main()
            verify.assert_called_once_with("worker")
            launch.assert_called_once_with("worker", "open", ["home"])

    def test_jobs_cannot_authorize_apt_or_open_human_ui(self):
        with (patch.object(wsl, "account", return_value=SimpleNamespace(pw_uid=1001)),
              patch.object(os, "getuid", return_value=1001), patch.object(os, "geteuid", return_value=1001),
              patch.dict(os.environ, {"LUCHTAR_CONSOLE": "1", "WSL_INTEROP": ""}),
              patch.object(os, "isatty", return_value=False), patch.object(os, "execl") as execute,
              patch.object(wsl, "command") as command):
            for action, args in (("apt", ["gh"]), ("open", ["home"])):
                with self.assertRaises(SystemExit):
                    wsl.dispatch("worker", action, args)
            command.assert_not_called()
            execute.assert_not_called()

    def test_file_integrity_ownership_and_parents(self):
        file = SimpleNamespace(st_mode=stat.S_IFREG | 0o755, st_nlink=1, st_uid=0)
        directory = SimpleNamespace(st_mode=stat.S_IFDIR | 0o755, st_uid=0)
        with (patch.object(Path, "lstat", lambda p: file if p == wsl.CONSOLE else directory),
              patch.object(os.path, "lexists", return_value=True),
              patch.object(Path, "read_bytes", return_value=wsl.installed_source(b"entry", "worker")) as data):
            self.assertEqual(wsl.entry_bytes("worker"), data.return_value)
            with self.assertRaises(SystemExit):
                wsl.entry_bytes("admin")
            for obj, attr, bad in ((file, "st_uid", 1001), (directory, "st_uid", 1001),
                                    (file, "st_mode", stat.S_IFLNK | 0o755),
                                    (directory, "st_mode", stat.S_IFDIR | 0o775), (file, "st_nlink", 2)):
                with patch.object(obj, attr, bad), self.assertRaises(SystemExit):
                    wsl.entry_bytes("worker")
            data.return_value = b"changed" + data.return_value
            with self.assertRaises(SystemExit):
                wsl.entry_bytes("worker")

    def test_apt_only_fixed_missing_packages_without_terminal_or_environment(self):
        self.assertEqual(set(setup.APT_REQUESTS), wsl.PACKAGES)
        installed = {"/usr/bin/unzip"}
        with (patch.dict(os.environ, {"APT_CONFIG": "injected", "PATH": "/tmp", "PYTHONPATH": "bad"}),
              patch.object(wsl, "account"), patch.object(wsl, "operational") as check,
              patch.object(wsl, "effective"), patch.object(wsl, "CONF", Path(__file__)),
              patch.object(os, "getuid", return_value=0), patch.object(os, "geteuid", return_value=0),
              patch.object(os, "chdir"), patch.object(os, "umask"), patch.object(os, "isatty") as tty,
              patch.object(wsl.subprocess, "run") as run,
              patch.object(wsl.os, "access", side_effect=lambda p, _: p in installed)):
            with self.assertRaises(SystemExit):
                wsl.dispatch("worker", "apt", ["gh"])
            tty.return_value = False
            for args in ([], ["gh", "git"], ["gh;sh"], ["--help"], ["upgrade", "gh"],
                         ["upgrade", "gh", "2;sh"], ["install", "unzip", "2.0"],
                         ["upgrade", "git", "--allow-downgrades"]):
                with self.assertRaises(SystemExit):
                    wsl.dispatch("worker", "apt", args)
            run.assert_not_called()
            check.assert_not_called()
            with self.assertRaisesRegex(SystemExit, "confirmó"):
                wsl.dispatch("worker", "apt", ["unzip", "gpg"])
            check.assert_called_once()
            self.assertEqual(run.call_count, 2)
            args, kwargs = run.call_args
            self.assertEqual(args[0][:2], ("/usr/bin/apt-get", "install"))
            self.assertEqual(args[0][-1], "gpg")
            self.assertNotIn("unzip", args[0])
            for invocation in run.call_args_list:
                self.assertEqual(invocation.kwargs["stdin"], subprocess.DEVNULL)
                self.assertTrue(invocation.kwargs["start_new_session"])
                self.assertEqual(invocation.kwargs["env"], wsl.SYSTEM)
                self.assertEqual(invocation.kwargs["cwd"], "/")
            installed.add("/usr/bin/gpg")
            wsl.dispatch("worker", "apt", ["unzip", "gpg"])
            self.assertEqual(run.call_count, 2)

    def test_versioned_apt_rejects_candidate_change_before_mutation(self):
        user = SimpleNamespace(pw_uid=1000, pw_gid=1000)
        with (patch.object(wsl, "apt_candidate", return_value="2:2.1-1"),
              patch.object(wsl, "apt_lifecycle", return_value=nullcontext(123)),
              patch.object(wsl, "command") as command):
            for upgrade in (True, False):
                with self.assertRaisesRegex(SystemExit, "Cambió la candidata"):
                    wsl.change_provider("gh", "2:2.0-1", user, upgrade=upgrade)
            command.assert_not_called()

    def test_versioned_apt_uses_consented_version_without_refresh(self):
        user = SimpleNamespace(pw_uid=1000, pw_gid=1000, pw_dir="/home/fixture")
        version = "2:2.1-1"
        with (patch.object(wsl, "apt_candidate", return_value=version),
              patch.object(wsl.os.path, "lexists", return_value=False),
              patch.object(wsl.os, "access", return_value=False),
              patch.object(wsl, "apt_lifecycle", return_value=nullcontext(123)) as lock,
              patch.object(wsl, "command", return_value=SimpleNamespace(stdout=version)) as command):
            wsl.change_provider("gh", version, user, upgrade=False)
            self.assertEqual(command.call_args_list[0].args,
                ("/usr/bin/apt-get", "install", "--no-install-recommends", "--no-remove",
                 "--no-upgrade", "-y", "gh=" + version))
            self.assertEqual(command.call_args_list[1].args,
                ("/usr/bin/dpkg-query", "-W", "-f=${Version}", "gh"))
            command.reset_mock()
            command.side_effect = [
                SimpleNamespace(stdout="2:2.0-1"), SimpleNamespace(stdout=""),
                SimpleNamespace(stdout="ActiveState=inactive\nJob=\n"), SimpleNamespace(stdout=""),
                SimpleNamespace(stdout=version)]
            wsl.change_provider("gh", version, user, upgrade=True)
            self.assertEqual(command.call_args_list[3].args,
                ("/usr/bin/apt-get", "install", "--no-install-recommends", "--no-remove",
                 "--only-upgrade", "-y", "gh=" + version))
            self.assertFalse(any("update" in call.args for call in command.call_args_list))
            lock.assert_called_once_with(user)
            self.assertEqual(command.call_args_list[3].kwargs["pass_fds"], (123,))
            for state in ("ActiveState=active\nJob=\n", "ActiveState=inactive\nJob=42\n",
                          "ActiveState=inactive\n"):
                command.reset_mock()
                command.side_effect = [SimpleNamespace(stdout="2:2.0-1"),
                                       SimpleNamespace(stdout=""), SimpleNamespace(stdout=state)]
                with self.assertRaisesRegex(SystemExit, "Detén Local Bridge"):
                    wsl.change_provider("gh", version, user, upgrade=True)
                self.assertEqual(command.call_count, 3)

    def test_versioned_apt_rechecks_unconfirmed_jobs_after_consent(self):
        user = SimpleNamespace(pw_uid=1000, pw_gid=1000, pw_dir="/home/fixture")
        with (patch.object(wsl, "apt_candidate", return_value="2.1-1"),
              patch.object(wsl.os.path, "lexists", return_value=True),
              patch.object(wsl, "apt_lifecycle", return_value=nullcontext(99)),
              patch.object(wsl, "command") as command):
            state = {"prepared": True, "jobs_unverified": False, "active_jobs": 0,
                     "unconfirmed_process_trees": 1, "service": {"active": "inactive", "pending_job": False},
                     "maintenance_state": "idle"}
            command.side_effect = [SimpleNamespace(stdout="2.0-1"), SimpleNamespace(stdout=""),
                SimpleNamespace(stdout="ActiveState=inactive\nJob=\n"),
                SimpleNamespace(stdout=json.dumps(state))]
            with self.assertRaisesRegex(SystemExit, "Jobs o mantenimiento"):
                wsl.change_provider("gh", "2.1-1", user, upgrade=True)
            self.assertEqual(command.call_count, 4)
            args = command.call_args.args
            self.assertEqual(args[:5], ("/usr/bin/setpriv", "--reuid", "1000", "--regid", "1000"))
            self.assertIn("project_os_bridge.admin", args)
            self.assertEqual(args[-1], "status")

    def test_apt_lifecycle_refuses_busy_or_unsafe_lock_without_root_open(self):
        user = SimpleNamespace(pw_uid=1000)
        directory = Mock(st_mode=stat.S_IFDIR | 0o700, st_uid=1000)
        lock = Mock(st_mode=stat.S_IFREG | 0o600, st_uid=1000, st_nlink=1)
        with (patch.object(wsl.Path, "lstat", return_value=directory),
              patch.object(wsl.Path, "resolve", autospec=True, side_effect=lambda p, **_: p),
              patch.object(os, "seteuid") as identity,
              patch.object(os, "open", return_value=99) as opened,
              patch.object(os, "fstat", return_value=lock),
              patch.object(os, "close") as closed,
              patch.object(wsl.fcntl, "flock", side_effect=BlockingIOError)):
            with self.assertRaisesRegex(SystemExit, "Lifecycle ocupado"), wsl.apt_lifecycle(user):
                self.fail("Busy lock was accepted")
            self.assertEqual(identity.call_args_list, [call(1000), call(0)])
            self.assertTrue(opened.call_args.args[1] & os.O_NOFOLLOW)
            closed.assert_called_once_with(99)

    def test_existing_sdk_git_repair_and_refusal_without_administration(self):
        ui = Mock()
        with (patch.object(setup, "ubuntu", return_value=True), patch.dict(os.environ, {"LUCHTAR_CONSOLE": ""}),
              patch.object(wsl, "account", return_value=SimpleNamespace(pw_uid=os.getuid())),
              patch.object(wsl.grp, "getgrgid", return_value=SimpleNamespace(gr_name="users")),
              patch.object(wsl, "operational"), patch.object(subprocess, "run", return_value=SimpleNamespace(returncode=0)),
              patch.object(wsl.os, "access", return_value=False), patch.object(os, "isatty", return_value=True),
              patch.dict(os.environ, {"WSL_INTEROP": ""}), patch.object(os, "execl") as child):
            self.assertTrue(setup.prepare_native_tool("ADB", setup.NATIVE["ADB"], ui,
                run=lambda args: (0, "available"), launch=Mock(), which=lambda name: "/sdk/adb"))
            self.assertFalse(setup.install_apt_packages("Git", ("git",), ui))
            with self.assertRaises(SystemExit) as request:
                wsl.dispatch("worker", "open", ["home"])
            self.assertEqual(request.exception.code, 41)
            child.assert_not_called()
            with patch.dict(os.environ, {"LUCHTAR_CONSOLE": "1"}):
                self.assertFalse(setup.install_apt_packages("a", ("git;sh",), ui))
                for package, code in (("git", 41), ("gh", 42), ("adb", 43)):
                    with self.assertRaises(SystemExit) as result:
                        setup.install_apt_packages(package, (package,), ui)
                    self.assertEqual(result.exception.code, code)
                    for upgrade in (False, True):
                        with self.assertRaises(SystemExit) as result:
                            setup.install_apt_packages(package, (package,), ui,
                                                       version="2.1-1", upgrade=upgrade)
                        self.assertEqual(result.exception.code, code + (10 if upgrade else 20))

    def test_provisioned_operator_does_not_offer_a_second_human_menu(self):
        ui = Mock()
        admin = tui.Administration(Mock(), Mock(), ui=ui)
        with (patch.dict(os.environ, {"LUCHTAR_CONSOLE": ""}), patch.object(Path, "is_file", return_value=True),
              patch.object(tui.sys, "stderr", io.StringIO()) as error):
            self.assertEqual(admin.run(), 2)
            self.assertIn("luchtar en PowerShell", error.getvalue())
            ui.menu.assert_not_called()

    def test_return_to_native_menu_does_not_authorize_login(self):
        ui, providers = Mock(), Mock()
        ui.menu.return_value = "exit"
        admin = tui.Administration(Mock(), providers, ui=ui)
        with (patch.dict(os.environ, {"LUCHTAR_CONSOLE": "1", "LUCHTAR_RETURN": "AWS CLI v2"}),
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
