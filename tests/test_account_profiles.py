"""All providers use fixtures. These tests never authenticate to a service."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import os
import pty
import select
import shutil
import signal
import subprocess
import sys
import tempfile
from threading import Barrier, Event, local
import time
import unittest
import urllib.error
from unittest.mock import Mock, patch

from test_administration import ROOT, setup, tui, selector


accounts = setup.account_profiles()
SECRET = "synthetic-test-credential"
RESPONSES = {
    "github": "fixture-user [123]",
    "codex": "Logged in using ChatGPT",
    "supabase": "[]",
    "vercel": "fixture-user",
    "netlify": '{"id":"fixture","email":"fixture@example.invalid"}',
    "firebase": '{"status":"success","result":[]}',
    "infisical": json.dumps({"sessions": [{
        "principalType": "user", "status": "authenticated", "verification": {"state": "verified"},
        "domain": "https://app.infisical.com", "userId": "fixture-user",
        "organization": "fixture-org", "email": "fixture@example.invalid"}]}),
    "resend": '{"verification":"query_restricted","identity":"fixture@example.invalid"}',
    "drive": '{"identity":"fixture-permission"}',
    "aws": '{"Arn":"arn:aws:iam::000000000000:user/fixture"}',
    "oci": '{"data":"test-namespace"}',
    "gcloud": "fixture@example.invalid",
}


def result(code=0, output=""):
    return subprocess.CompletedProcess([], code, stdout=output, stderr="")


class AccountProfiles(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(Path, "home", return_value=self.home))
        self.registry = accounts.Profiles(setup, ROOT)
        self.ui = Mock()
        self.ui.menu.side_effect = lambda _, rows, **kw: rows[0][0]
        self.ui.guide.return_value = True
        self.ui.confirm.return_value = True
        self.ui.entry.return_value = "fixture-secondary"
        self.enterContext(patch.object(sys.stdin, "isatty", return_value=True))
        directory = setup.drive_import_directory()
        (directory / "fixture.json").touch(mode=0o600)
        self.enterContext(patch.object(setup, "bridge_runtime", return_value=Path(sys.executable)))
        self.enterContext(patch.object(self.registry, "drive_setup_supports", return_value=True))

    def native(self, command, key, home, *, lock, setup=False, capture=False, extra=None):
        if setup:
            # Profile-local simulated credential. Never access real CLI state.
            (home / "test-credential").write_text(SECRET)
            if key == "oci":
                (home / ".oci").mkdir()
                (home / ".oci/config").write_text("[DEFAULT]\nuser=ocid1.user.oc1..fixture\n")
        if key == "firebase" and "login:list" in command:
            return result(output='{"result":[{"user":{"email":"fixture@example.invalid"}}]}')
        return result(output=RESPONSES[key] if capture else "")

    def connect(self, key):
        before = {profile for profile, _ in self.registry.list(key)}
        self.assertTrue(self.registry.configure(key, self.ui))
        return next(profile for profile, _ in self.registry.list(key) if profile not in before)

    def test_inventory_configure_verify_and_disconnect_every_integration(self):
        self.assertEqual({row[0] for row in accounts.ACCOUNTS.values()},
                         set(setup.INTEGRATIONS) - {"ADB", "Local Bridge"})
        with (patch.object(accounts, "child", side_effect=self.native),
              patch.object(accounts, "cloudflare_api", side_effect=self.cloudflare_response)):
            def entry(prompt, **kwargs):
                if prompt.startswith("API token de Cloudflare"):
                    return SECRET
                if prompt.startswith("ID de cuenta"):
                    return None
                return self.ui.entry.return_value

            self.ui.entry.side_effect = entry
            for key in accounts.ACCOUNTS:
                with self.subTest(key=key):
                    profile = self.connect(key)
                    self.assertEqual(self.registry.invoke(key, profile, ["--verify"]), 0)
                    self.assertNotIn(SECRET, repr(self.registry.list(key)))
                    self.assertEqual((self.registry.directory(key) / profile).stat().st_mode & 0o777, 0o700)
                    self.registry.disconnect(key, profile)
                    self.assertEqual(self.registry.list(key), [])
                    with self.assertRaises(OSError):
                        self.registry.invoke(key, profile, ["--verify"])

    def test_reconnect_failure_and_cancel_preserve_the_original(self):
        with patch.object(accounts, "child", side_effect=self.native):
            first = self.connect("github")
            second = self.connect("github")
        parent = self.registry.directory("github") / first
        before = sorted(parent.iterdir())
        with patch.object(accounts, "child", return_value=result(1)):
            self.assertFalse(self.registry.configure("github", self.ui, first))
            self.assertFalse(self.registry.configure("github", self.ui))
        with patch.object(accounts, "child", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.registry.configure("github", self.ui, first)
        self.assertEqual(sorted(parent.iterdir()), before)
        self.assertEqual(len(self.registry.list("github")), 2)
        with patch.object(accounts, "child", side_effect=self.native):
            self.assertTrue(self.registry.configure("github", self.ui, first))
        self.assertNotEqual(sorted(parent.iterdir()), before)
        self.assertIn(second, dict(self.registry.list("github")))

    def test_sigint_at_profile_publication_reports_effective_tui_result(self):
        admin = tui.Administration(selector, setup, ui=self.ui)
        replace = os.replace
        for create, committed in ((True, False), (True, True), (False, False), (False, True)):
            with self.subTest(create=create, committed=committed):
                with patch.object(accounts, "child", side_effect=self.native):
                    profile = None if create else self.connect("github")
                before = dict(self.registry.list("github"))
                if profile:
                    parent = self.registry.directory("github") / profile
                    previous = self.registry.read(parent)[0]
                    (previous / "test-credential").write_text("synthetic-previous")
                    metadata = (parent / "current.json").read_bytes()

                def interrupt(source, destination):
                    self.assertEqual(destination.name, "current.json")
                    with self.assertRaises(BlockingIOError):
                        with self.registry.open("github", destination.parent.name):
                            pass
                    if committed:
                        replace(source, destination)
                    os.kill(os.getpid(), signal.SIGINT)

                self.ui.menu.side_effect = (["configure", "back"] if create
                                            else [profile, "repair", "back", "back"])
                with (patch.object(accounts, "child", side_effect=self.native),
                      patch.object(setup, "native_detect", return_value="Instalado"),
                      patch.object(os, "replace", side_effect=interrupt) as publish):
                    admin.account_menu(accounts, "github")
                publish.assert_called_once()
                self.ui.command_result.assert_called_with(
                    "Git y GitHub", ["Operación confirmada." if committed else "Operación cancelada."])
                after = dict(self.registry.list("github"))
                if create and committed:
                    self.assertEqual(len(after), len(before) + 1)
                    profile, = after.keys() - before.keys()
                else:
                    self.assertEqual(after, before)
                directory = self.registry.directory("github")
                self.assertEqual({path.name for path in directory.iterdir()}, after.keys())
                if profile:
                    with self.registry.open("github", profile) as (parent, _):
                        active, *_ = self.registry.read(parent)
                        self.assertEqual({item.name for item in parent.iterdir()}, {"current.json", active.name})
                        self.assertEqual((active / "test-credential").read_text(),
                                         SECRET if committed else "synthetic-previous")
                        if not create:
                            self.assertEqual(previous.exists(), not committed)
                            if not committed:
                                self.assertEqual((parent / "current.json").read_bytes(), metadata)
                for existing in after:
                    self.registry.disconnect("github", existing)
                self.ui.menu.side_effect = lambda _, rows, **kw: rows[0][0]

    def test_profile_cleanup_reports_unknown_only_and_is_silent_when_clean(self):
        with patch.object(accounts, "child", side_effect=self.native):
            profile = self.connect("github")
            parent = self.registry.directory("github") / profile
            unknown = parent / "unrecognized"
            for has_unknown in (False, True):
                with self.subTest(has_unknown=has_unknown):
                    if has_unknown:
                        unknown.mkdir(mode=0o700)
                    previous, *_ = self.registry.read(parent)
                    self.ui.show.reset_mock()
                    self.assertIs(self.registry.configure("github", self.ui, profile), True)
                    active, *_ = self.registry.read(parent)
                    self.assertNotEqual(previous, active)
                    self.assertEqual(set(parent.iterdir()), {parent / "current.json", active} |
                                     ({unknown} if has_unknown else set()))
                    if has_unknown:
                        self.ui.show.assert_called_once_with(accounts.ACCOUNTS["github"][0],
                            ["Quedan entradas de perfil pendientes de limpieza local."])
                    else:
                        self.ui.show.assert_not_called()

    def test_profile_cleanup_preserves_generations_when_metadata_cannot_be_read(self):
        read = self.registry.read
        with patch.object(accounts, "child", side_effect=self.native):
            profile = self.connect("github")
            parent = self.registry.directory("github") / profile
            previous, *_ = read(parent)
            with patch.object(self.registry, "read", side_effect=[read(parent), PermissionError()]):
                self.assertIs(self.registry.configure("github", self.ui, profile), True)
        active, *_ = read(parent)
        self.assertNotEqual(active, previous)
        self.assertEqual({item.name for item in parent.iterdir()}, {"current.json", active.name, previous.name})
        for generation in (active, previous):
            self.assertEqual((generation / "test-credential").read_text(), SECRET)

    def test_sigint_at_profile_retirement_and_tui_retry(self):
        admin = tui.Administration(selector, setup, ui=self.ui)
        unlink, rmdir = Path.unlink, os.rmdir
        with patch.object(accounts, "child", side_effect=self.native):
            other = self.connect("github")
        directory = self.registry.directory("github")
        other_metadata = (directory / other / "current.json").read_bytes()
        other_home, *_ = self.registry.read(directory / other)

        for boundary in ("before_unlink", "after_unlink", "after_generation", "after_profile"):
            with self.subTest(boundary=boundary):
                with patch.object(accounts, "child", side_effect=self.native):
                    profile = self.connect("github")
                path = directory / profile
                active, *_ = self.registry.read(path)
                pointer = path / "current.json"

                def unlink_pointer(target, **kwargs):
                    if target == pointer and boundary == "before_unlink":
                        os.kill(os.getpid(), signal.SIGINT)
                    unlink(target, **kwargs)
                    if target == pointer and boundary == "after_unlink":
                        self.assertTrue(active.is_dir())
                        self.assertIsNone(dict(self.registry.list("github"))[profile])
                        with self.assertRaises(BlockingIOError):
                            self.registry.invoke("github", profile, ["--verify"])
                        os.kill(os.getpid(), signal.SIGINT)

                def remove_dir(target, **kwargs):
                    rmdir(target, **kwargs)
                    if ((boundary == "after_generation" and target == active.name)
                            or (boundary == "after_profile" and target == path)):
                        self.assertFalse(pointer.exists())
                        os.kill(os.getpid(), signal.SIGINT)

                self.ui.menu.side_effect = [profile, "disconnect", "back"]
                with (patch.object(setup, "native_detect", return_value="Instalado"),
                      patch.object(Path, "unlink", autospec=True, side_effect=unlink_pointer),
                      patch.object(os, "rmdir", side_effect=remove_dir)):
                    admin.account_menu(accounts, "github")

                if boundary == "before_unlink":
                    self.ui.command_result.assert_called_with("Git y GitHub", ["Operación cancelada."])
                    self.assertEqual(self.registry.read(path)[0], active)
                elif boundary == "after_profile":
                    self.ui.command_result.assert_called_with("Git y GitHub", ["Perfil retirado localmente."])
                    self.assertNotIn(profile, dict(self.registry.list("github")))
                else:
                    self.assertIn("Retirada local incompleta", self.ui.command_result.call_args.args[1][0])
                    self.assertIsNone(dict(self.registry.list("github"))[profile])
                    with redirect_stdout(io.StringIO()) as output:
                        self.assertEqual(accounts.cli(setup, ROOT, ["list", "github"]), 0)
                    self.assertIn(f"{profile}\tPerfil incompleto", output.getvalue())
                    with patch.object(accounts, "child") as native:
                        for action in (lambda: self.registry.invoke("github", profile, ["--verify"]),
                                       lambda: self.registry.configure("github", self.ui, profile),
                                       lambda: self.registry.rename("github", profile, self.ui),
                                       lambda: self.registry.check("github", profile)):
                            with self.assertRaises(FileNotFoundError):
                                action()
                        native.assert_not_called()

                if boundary != "after_profile":
                    self.ui.menu.reset_mock()
                    self.ui.menu.side_effect = [profile, "disconnect", "back"]
                    with patch.object(setup, "native_detect", return_value="Instalado"):
                        admin.account_menu(accounts, "github")
                    if boundary != "before_unlink":
                        self.assertEqual([row[0] for row in self.ui.menu.call_args_list[1].args[1]],
                                         ["disconnect", "back"])
                    self.ui.command_result.assert_called_with("Git y GitHub", ["Perfil retirado localmente."])
                    self.assertFalse(path.exists())
                self.assertEqual((directory / other / "current.json").read_bytes(), other_metadata)
                self.assertEqual((other_home / "test-credential").read_text(), SECRET)

    def test_disconnect_recovers_unpublished_and_invalid_metadata(self):
        key = "github"
        directory = self.registry.directory(key, create=True)
        profile = "a" * 32
        path = directory / profile
        mkdir = Path.mkdir

        def interrupt_after_mkdir(target, *args, **kwargs):
            mkdir(target, *args, **kwargs)
            if target == path:
                os.kill(os.getpid(), signal.SIGINT)

        with (patch.object(accounts.uuid, "uuid4", return_value=Mock(hex=profile)),
              patch.object(Path, "mkdir", autospec=True, side_effect=interrupt_after_mkdir)):
            with self.assertRaises(KeyboardInterrupt):
                self.registry.configure(key, self.ui)
        self.assertEqual(self.registry.list(key), [(profile, None)])
        self.assertTrue(self.registry.disconnect(key, profile))

        external = self.home / "external"
        external.mkdir(mode=0o700)
        sentinel = external / "fixture"
        sentinel.write_text(SECRET)
        path.symlink_to(external)
        self.assertEqual(self.registry.list(key), [])
        with self.assertRaises(OSError):
            self.registry.disconnect(key, profile)
        path.unlink()
        path.mkdir(mode=0o755)
        with self.assertRaises(PermissionError):
            self.registry.disconnect(key, profile)
        path.chmod(0o700)
        pointer = path / "current.json"
        pointer.symlink_to(sentinel)
        (path / "generation").symlink_to(external)
        with self.registry.open(key, profile):
            with self.assertRaises(BlockingIOError):
                self.registry.disconnect(key, profile)
        self.assertEqual(self.registry.list(key), [(profile, None)])
        with patch.object(Path, "unlink", side_effect=PermissionError), patch.object(shutil, "rmtree") as remove:
            self.assertIs(self.registry.disconnect(key, profile), False)
            remove.assert_not_called()
        self.assertTrue(pointer.is_symlink())
        with patch.object(shutil, "rmtree", side_effect=PermissionError):
            self.assertIs(self.registry.disconnect(key, profile), False)
        self.assertFalse(os.path.lexists(pointer))
        self.assertEqual(self.registry.list(key), [(profile, None)])
        self.assertTrue(self.registry.disconnect(key, profile))
        self.assertEqual(sentinel.read_text(), SECRET)

        for kind in ("missing_generation", "malformed", "directory"):
            with self.subTest(kind=kind):
                path.mkdir(mode=0o700)
                if kind == "directory":
                    pointer.mkdir(mode=0o700)
                else:
                    pointer.touch(mode=0o600)
                    pointer.write_text('{"generation":"missing"}' if kind == "missing_generation" else "{")
                self.assertEqual(self.registry.list(key), [(profile, None)])
                self.assertTrue(self.registry.disconnect(key, profile))

    def test_rename_reconciles_sigint_and_write_error_at_publication(self):
        with patch.object(accounts, "child", side_effect=self.native):
            profile = self.connect("github")
        path = self.registry.directory("github") / profile
        active, identity, method, _ = self.registry.read(path)
        replace = os.replace
        for error in (KeyboardInterrupt, OSError):
            for published in (False, True):
                with self.subTest(error=error, published=published):
                    previous = self.registry.read(path)
                    label = error.__name__
                    self.ui.entry.return_value = label

                    def fail(source, target):
                        with self.assertRaises(BlockingIOError):
                            self.registry.check("github", profile)
                        if published:
                            replace(source, target)
                        if error is KeyboardInterrupt:
                            os.kill(os.getpid(), signal.SIGINT)
                        raise error

                    with patch.object(os, "replace", side_effect=fail):
                        if published:
                            self.assertTrue(self.registry.rename("github", profile, self.ui))
                        else:
                            with self.assertRaises(error):
                                self.registry.rename("github", profile, self.ui)
                    self.assertEqual(self.registry.read(path),
                                     (active, identity, method, label) if published else previous)
                    self.assertEqual(set(path.iterdir()), {active, path / "current.json"})

    def test_explicit_selection_and_two_concurrent_processes(self):
        with patch.object(accounts, "child", side_effect=self.native):
            first, second = (self.connect("github") for _ in range(2))
        executable = self.home / "check-profile"
        executable.write_text(
            '#!/bin/sh\n[ -z "$GH_TOKEN" ] && [ -z "$AWS_ACCESS_KEY_ID" ] && '
            '[ -z "$OPENAI_API_KEY" ] && [ -f "$HOME/test-credential" ] && '
            '[ "$GH_CONFIG_DIR" = "$HOME/.config/gh" ]\n')
        executable.chmod(0o700)
        barrier = Barrier(2)
        homes = set()
        native_child = accounts.child

        def invoke(command, key, home, **kwargs):
            if kwargs.get("capture"):
                return self.native(command, key, home, **kwargs)
            homes.add(home)
            barrier.wait(timeout=4)
            return native_child([str(executable)], key, home, **kwargs)

        with patch.dict(os.environ, GH_TOKEN=SECRET, AWS_ACCESS_KEY_ID=SECRET, OPENAI_API_KEY=SECRET):
            with patch.object(accounts, "child", side_effect=invoke) as child:
                with ThreadPoolExecutor(max_workers=2) as jobs:
                    statuses = list(jobs.map(lambda profile: self.registry.invoke("github", profile, ["issue", "list"]),
                                             (first, second)))
                self.assertEqual(statuses, [0, 0])
                self.assertEqual(len(homes), 2)
                child.reset_mock()
                with self.assertRaises(OSError):
                    self.registry.invoke("github", "f" * 32, ["issue", "list"])
                self.assertEqual(child.call_count, 0)

    def test_reconnect_different_identity_keeps_profile_and_allows_enrollment(self):
        with patch.object(accounts, "child", side_effect=self.native):
            original = self.connect("github")
        parent = self.registry.directory("github") / original
        initial = (parent / "current.json").read_bytes()
        initial_paths = sorted(parent.iterdir())

        def other(command, key, home, **kwargs):
            simulated = self.native(command, key, home, **kwargs)
            return result(output="fixture-other [456]") if kwargs.get("capture") else simulated

        with patch.object(accounts, "child", side_effect=other):
            self.assertFalse(self.registry.configure("github", self.ui, original))
            self.assertEqual((parent / "current.json").read_bytes(), initial)
            self.assertEqual(sorted(parent.iterdir()), initial_paths)
            self.assertNotEqual(self.connect("github"), original)

    def test_unknown_identity_requires_label_and_explicit_replacement(self):
        with patch.object(accounts, "child", side_effect=self.native) as native:
            self.ui.entry.return_value = ""
            self.assertFalse(self.registry.configure("codex", self.ui))
            self.assertEqual(self.registry.list("codex"), [])
            self.ui.entry.return_value = "fixture-label"
            profile = self.connect("codex")
            self.assertEqual(self.registry.list("codex"), [(profile, "fixture-label")])
            self.ui.confirm.return_value = False
            native.reset_mock()
            self.assertFalse(self.registry.configure("codex", self.ui, profile))
            native.assert_not_called()
            self.ui.confirm.return_value = True
            self.assertTrue(self.registry.configure("codex", self.ui, profile))
            self.assertIn("fixture-label", self.ui.confirm.call_args.args[0])
            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(self.registry.invoke("codex", profile, ["--verify"]), 0)
            self.assertIn("Identidad sin confirmar", output.getvalue())

    def test_labels_distinguish_credentials_with_the_same_principal(self):
        with patch.object(accounts, "child", side_effect=self.native):
            first, second = (self.connect("github") for _ in range(2))
        self.ui.entry.return_value = "fixture-read-only"
        self.assertTrue(self.registry.rename("github", first, self.ui))
        self.assertEqual(dict(self.registry.list("github")), {
            first: "fixture-read-only · fixture-user [123]",
            second: "fixture-secondary · fixture-user [123]",
        })

    def test_concurrent_enrollment_labels_only_the_second_credential(self):
        for first, cancel in ((0, False), (1, False), (1, True)):
            with self.subTest(first=first, cancel=cancel):
                second = 1 - first
                uis = [Mock(), Mock()]
                ready = Barrier(2)
                publishing = Event()
                competing = Event()
                prompted = Event()
                resume = Event()
                holder_ids = {}
                directory_lock = self.registry.directory_lock
                write = self.registry.write

                role = local()

                def enroll(worker):
                    role.worker = worker
                    return self.registry.configure("github", uis[worker])

                def authenticate(command, key, home, **kwargs):
                    if key == "github" and kwargs.get("setup"):
                        holder_ids[role.worker] = home.parent.name
                        ready.wait(timeout=5)
                        if role.worker == second:
                            self.assertTrue(publishing.wait(5))
                    return self.native(command, key, home, **kwargs)

                @contextmanager
                def lock(path, operation):
                    if path.name == "github" and getattr(role, "worker", None) == second:
                        competing.set()
                    with directory_lock(path, operation) as fd:
                        yield fd

                def publish(path, *args):
                    if path.name == holder_ids.get(first):
                        publishing.set()
                        self.assertTrue(competing.wait(5))
                    write(path, *args)

                def label(_):
                    self.assertTrue((self.registry.directory("github") / holder_ids[first] / "current.json").is_file())
                    prompted.set()
                    self.assertTrue(resume.wait(5))
                    return "" if cancel else "fixture-second"

                uis[second].entry.side_effect = label
                with (patch.object(accounts, "child", side_effect=authenticate),
                      patch.object(self.registry, "directory_lock", side_effect=lock),
                      patch.object(self.registry, "write", side_effect=publish),
                      ThreadPoolExecutor(max_workers=2) as workers):
                    pending = [workers.submit(enroll, worker) for worker in range(2)]
                    try:
                        self.assertTrue(prompted.wait(5))
                        self.assertIs(pending[first].result(timeout=5), True)
                        self.assertEqual(self.registry.invoke("github", holder_ids[first], ["fixture"]), 0)
                        with patch.object(accounts, "child", side_effect=self.native):
                            other = self.connect("vercel")
                            self.assertTrue(self.registry.disconnect("vercel", other))
                            with patch.dict(RESPONSES, github="other-holder [456]"):
                                other = self.connect("github")
                                self.assertTrue(self.registry.disconnect("github", other))
                    finally:
                        resume.set()
                    self.assertIs(pending[second].result(timeout=5), None if cancel else True)
                uis[first].entry.assert_not_called()
                uis[second].entry.assert_called_once()
                expected = {holder_ids[first]: RESPONSES["github"]}
                if not cancel:
                    expected[holder_ids[second]] = "fixture-second · " + RESPONSES["github"]
                self.assertEqual(dict(self.registry.list("github")), expected)
                for profile in expected:
                    self.assertTrue(self.registry.disconnect("github", profile))

    def test_concurrent_enrollment_rechecks_colliding_labels_and_allows_cancellation(self):
        with patch.object(accounts, "child", side_effect=self.native):
            original = self.connect("github")
            ready = Barrier(2)
            retrying = Event()
            resume = Event()
            initial_label = "shared-label"
            independent_ui = Mock()
            independent_ui.entry.return_value = initial_label

            def label(prompt):
                if "Etiqueta en uso" in prompt:
                    retrying.set()
                    self.assertTrue(resume.wait(5))
                    return ""
                ready.wait(timeout=5)
                return initial_label

            self.ui.entry.side_effect = label
            with ThreadPoolExecutor(max_workers=3) as workers:
                pending = [workers.submit(self.registry.configure, "github", self.ui) for _ in range(2)]
                try:
                    self.assertTrue(retrying.wait(5))
                    self.assertEqual(self.registry.invoke("github", original, ["fixture"]), 0)
                    with patch.dict(RESPONSES, github="other-holder"):
                        independent = workers.submit(self.registry.configure, "github", independent_ui)
                        self.assertIs(independent.result(timeout=5), True)
                    profiles = dict(self.registry.list("github"))
                    other = next(profile for profile, name in profiles.items() if name == "other-holder")
                    self.assertIs(self.registry.rename("github", other, independent_ui), True)
                finally:
                    resume.set()
                self.assertCountEqual([item.result(timeout=5) for item in pending], [True, None])
            profiles = dict(self.registry.list("github"))
            directory = self.registry.directory("github")
            self.assertEqual(set(directory.iterdir()), {directory / profile for profile in profiles})
            self.assertCountEqual(dict(self.registry.list("github")).values(),
                                  [RESPONSES["github"], f"{initial_label} · {RESPONSES['github']}",
                                   f"{initial_label} · other-holder"])

    def test_rename_retries_same_holder_label_without_publishing(self):
        with patch.object(accounts, "child", side_effect=self.native):
            original, labeled = (self.connect("github") for _ in range(2))
        path = self.registry.directory("github") / original
        before = self.registry.read(path)
        self.ui.entry.side_effect = ["fixture-secondary", ""]
        self.assertIsNone(self.registry.rename("github", original, self.ui))
        self.assertEqual(self.registry.read(path), before)
        self.assertIn("Etiqueta en uso", self.ui.entry.call_args.args[0])
        self.ui.entry.side_effect = ["fixture-secondary", "fixture-read-only"]
        self.assertIs(self.registry.rename("github", original, self.ui), True)
        self.assertEqual(self.registry.read(path), (*before[:3], "fixture-read-only"))
        self.assertEqual(self.registry.read(path.parent / labeled)[3], "fixture-secondary")

    def test_drive_profile_capabilities_fail_before_native_dispatch(self):
        with patch.object(accounts, "child", side_effect=self.native):
            profile = self.connect("drive")
        directory = self.registry.directory("drive")
        previous = self.registry.read(directory / profile)
        self.registry.drive_setup_supports.return_value = False
        self.ui.reset_mock()
        with patch.object(accounts, "child") as native:
            for existing in (None, profile):
                self.assertEqual(self.registry.configure("drive", self.ui, existing),
                                 "drive_profile_setup_unsupported")
            self.assertEqual(self.registry.check("drive", profile),
                             (False, accounts.DRIVE_DIAGNOSTICS["drive_profile_verify_unsupported"]))
            self.ui.guide.assert_not_called()
            native.assert_not_called()
            native.return_value = result()
            self.assertEqual(self.registry.invoke("drive", profile, ["reserve"]), 0)
            self.assertEqual(native.call_args.args[2], previous[0])
        self.assertEqual(self.registry.read(directory / profile), previous)
        self.assertEqual({item.name for item in directory.iterdir()}, {profile})

    def test_drive_notice_checks_the_module_in_the_runtime_that_dispatches(self):
        with patch.object(accounts, "child", side_effect=self.native):
            profile = self.connect("drive")
        active, *_ = self.registry.read(self.registry.directory("drive") / profile)
        runtime = self.home / "python"
        restored = self.home / "restored-python"
        effect = self.home / "effect.json"
        for executable, capable in ((runtime, True), (restored, False)):
            package = self.home / "modules" / executable.stem / "project_os_bridge"
            package.mkdir(parents=True)
            (package / "__init__.py").touch()
            (package / "drive_delivery.py").write_text(
                ("NOTIFICATION_HOME_ENV = 'PROJECT_OS_NOTIFICATION_HOME'\n" if capable else "") +
                "import json, os, sys\nfrom pathlib import Path\n"
                "def main():\n"
                f"    Path({str(effect)!r}).write_text(json.dumps([sys.argv[1:], os.environ['HOME'], "
                "os.environ.get('PROJECT_OS_NOTIFICATION_HOME')]))\n"
                "    sys.exit(7)\n"
                "if __name__ == '__main__': main()\n")
            executable.write_text(
                f"#!{sys.executable} -I\n"
                "import runpy, sys\n"
                f"sys.path.insert(0, {str(package.parent)!r})\n"
                "assert sys.argv[1] == '-I'\n"
                "mode, target, *args = sys.argv[2:]\n"
                "sys.argv = [target, *args]\n"
                "if mode == '-m': runpy.run_module(target, run_name='__main__')\n"
                "else: exec(target)\n")
            executable.chmod(0o700)

        args = ["deliver", "--notify"]
        child = accounts.child

        run = subprocess.run
        diagnostics = []

        def capture(*args, **kwargs):
            completed = run(*args, **kwargs, stderr=subprocess.PIPE)
            diagnostics.append(completed.stderr.decode())
            return completed

        def restore_before_launch(command, *args, **kwargs):
            restored.replace(runtime)
            return child(command, *args, **kwargs)

        with (patch.object(setup, "bridge_runtime", return_value=runtime),
              patch.object(accounts.subprocess, "run", side_effect=capture),
              patch.dict(os.environ, PROJECT_OS_JOB_EVIDENCE=str(self.home / "job"))):
            self.assertEqual(self.registry.invoke("drive", profile, args), 7)
            self.assertEqual(json.loads(effect.read_text()), [args, str(active), str(self.home)])
            effect.unlink()

            # Same path, replaced after selection and just before exec. The
            # historical CLI accepted --notify and would call main() unchecked.
            with patch.object(accounts, "child", side_effect=restore_before_launch):
                self.assertEqual(self.registry.invoke("drive", profile, args), 1)
            for notice_args in (["verify-existing", "--not"], ["notify-folder", "--folder", "fixture"]):
                self.assertEqual(self.registry.invoke("drive", profile, notice_args), 1)
            self.assertEqual(diagnostics, [""] + [
                accounts.DRIVE_DIAGNOSTICS["drive_profile_notice_unsupported"] + "\n"] * 3)
            self.assertFalse(effect.exists())

            self.assertEqual(self.registry.invoke("drive", profile, ["reserve"]), 7)
            self.assertEqual(json.loads(effect.read_text()), [["reserve"], str(active), str(self.home)])

    def test_operation_dispatches_without_preflight_and_verify_is_explicit(self):
        with patch.object(accounts, "child", side_effect=self.native):
            profile = self.connect("aws")
        with patch.object(accounts, "child", return_value=result(7)) as child:
            self.assertEqual(self.registry.invoke("aws", profile, ["s3", "ls"]), 7)
            self.assertEqual(child.call_args.args[0], ["aws", "s3", "ls"])
            self.assertEqual(child.call_count, 1)
        with patch.object(accounts, "child", return_value=result(output='{"Arn":"fixture-other"}')) as child:
            self.assertEqual(self.registry.invoke("aws", profile, ["--verify"]), 1)
            self.assertTrue(child.call_args.kwargs["capture"])
            self.assertEqual(child.call_count, 1)

    def test_vercel_and_gcloud_do_not_forward_profile_overrides(self):
        with patch.object(accounts, "child", side_effect=self.native):
            vercel = self.connect("vercel")
            gcloud = self.connect("gcloud")
        with patch.object(accounts, "child", return_value=result()) as child:
            for override in (["-t", SECRET], ["--token", SECRET], ["--token=" + SECRET],
                             ["-t=" + SECRET], ["-t" + SECRET], ["-dt", SECRET],
                             ["-dQ", "fixture-dir"], ["--global-config=fixture-dir"]):
                with self.subTest(form=override[0].partition(SECRET)[0].rstrip("=")):
                    with self.assertRaisesRegex(ValueError, "^VERCEL_PROFILE_OVERRIDE$"):
                        self.registry.invoke("vercel", vercel, ["project", "ls", *override])
            for override in (["--flags-file", "fixture.yaml"], ["--flags-file=fixture.yaml"],
                             ["--account", "fixture-other@example.invalid"]):
                with self.assertRaisesRegex(ValueError, "^GCLOUD_PROFILE_OVERRIDE$"):
                    self.registry.invoke("gcloud", gcloud, ["projects", "list", *override])
            child.assert_not_called()
            self.assertEqual(self.registry.invoke("vercel", vercel, ["project", "ls", "--scope", "fixture-team"]), 0)
            self.assertEqual(self.registry.invoke("gcloud", gcloud, ["projects", "list", "--format=json"]), 0)
            self.assertEqual(child.call_args.kwargs["extra"], {"CLOUDSDK_CORE_ACCOUNT": RESPONSES["gcloud"]})
        with patch.dict(os.environ, VERCEL_TOKEN=SECRET, CLOUDSDK_AUTH_ACCESS_TOKEN=SECRET):
            self.assertNotIn("VERCEL_TOKEN", accounts.process_env("vercel", self.home))
            self.assertEqual(accounts.process_env("vercel", self.home)["VERCEL_TOKEN_STORAGE"], "file")
            self.assertNotIn("CLOUDSDK_AUTH_ACCESS_TOKEN", accounts.process_env("gcloud", self.home))

    def test_oci_and_netlify_do_not_forward_direct_credential_overrides(self):
        with patch.object(accounts, "child", side_effect=self.native):
            oci = self.connect("oci")
            netlify = self.connect("netlify")
        with patch.object(accounts, "child", return_value=result()) as child:
            for key, profile, command, option, value in (
                    ("oci", oci, ["os", "ns", "get"], "--config-file", "fixture-other-config"),
                    ("netlify", netlify, ["status"], "--auth", SECRET)):
                for args in ([option, value], [option + "=" + value]):
                    with self.assertRaisesRegex(ValueError, "^" + key.upper() + "_PROFILE_OVERRIDE$"):
                        self.registry.invoke(key, profile, [*command, *args])
            child.assert_not_called()
            self.assertEqual(self.registry.invoke("oci", oci, ["os", "ns", "get"]), 0)
            self.assertEqual(self.registry.invoke("netlify", netlify, ["status"]), 0)

    def test_vercel_missing_session_blocks_tty_and_agent_without_changing_valid_dispatch(self):
        with patch.object(accounts, "child", side_effect=self.native):
            profile = self.connect("vercel")
        with self.registry.open("vercel", profile) as (path, _):
            generation, _, _, _ = self.registry.read(path)
        binary = self.home / "vercel"
        binary.write_text(
            f"#!{sys.executable}\n"
            "import os, pathlib, sys\n"
            "assert os.isatty(0) == os.isatty(1)\n"
            "assert not {'CI', 'VERCEL_TOKEN', 'XDG_DATA_DIRS'} & os.environ.keys()\n"
            "assert os.environ['VERCEL_TOKEN_STORAGE'] == 'file'\n"
            "assert sys.argv[1:] == ['deploy', '--scope', 'fixture-team']\n"
            "(pathlib.Path.home() / 'invoked').write_text(str(os.isatty(0)))\n"
        )
        binary.chmod(0o700)
        store = generation / ".local/share/com.vercel.cli"
        store.mkdir(parents=True, mode=0o700)
        legacy = generation / ".now"
        legacy.mkdir(mode=0o700)
        (legacy / "auth.json").write_text(json.dumps({"token": SECRET}))
        marker = generation / "invoked"
        command = [sys.executable, str(ROOT / "tools/select.py"), "accounts", "run",
                   "vercel", profile, "deploy", "--scope", "fixture-team"]
        env = {"HOME": str(self.home), "PATH": str(self.home) + ":/usr/bin:/bin",
               "VERCEL_TOKEN": SECRET, "XDG_DATA_DIRS": str(self.home)}
        master, terminal = pty.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, terminal)
        for tty in (True, False):
            with self.subTest(tty=tty):
                auth = store / "auth.json"
                auth.unlink(missing_ok=True)
                streams = ({"stdin": terminal, "stdout": terminal, "stderr": terminal} if tty
                           else {"stdin": subprocess.DEVNULL, "capture_output": True})
                blocked = subprocess.run(command, env=env, timeout=10, **streams)
                self.assertEqual(blocked.returncode, 1)
                if tty:
                    self.assertTrue(select.select([master], [], [], 5)[0])
                diagnostic = os.read(master, 4096) if tty else blocked.stderr
                self.assertIn(b"VERCEL_PROFILE_SESSION_REQUIRED", diagnostic)
                self.assertFalse(marker.exists())
                auth.write_text(json.dumps({"token": SECRET}))
                self.assertEqual(subprocess.run(command, env=env, timeout=10, **streams).returncode, 0)
                self.assertEqual(marker.read_text(), str(tty))
                marker.unlink()
        (store / "auth.json").write_text('{"token": ""}')
        self.assertEqual(subprocess.run(command, env=env, stdin=subprocess.DEVNULL,
                                        capture_output=True, timeout=10).returncode, 1)
        self.assertFalse(marker.exists())
        shutil.rmtree(store)
        self.assertEqual(subprocess.run(command, env=env, stdin=subprocess.DEVNULL,
                                        capture_output=True, timeout=10).returncode, 0)

    def test_netlify_missing_selected_token_blocks_implicit_oauth_on_tty(self):
        with patch.object(accounts, "child", side_effect=self.native):
            profile = self.connect("netlify")
        with self.registry.open("netlify", profile) as (path, _):
            generation, _, _, _ = self.registry.read(path)
        binary = self.home / "netlify"
        binary.write_text(
            f"#!{sys.executable}\n"
            "import json, os, pathlib, sys\n"
            "assert os.isatty(0) and os.isatty(1) and 'CI' not in os.environ\n"
            "assert os.environ['NETLIFY_USE_LEGACY_AUTH_STORAGE'] == '1'\n"
            "assert 'NETLIFY_AUTH_TOKEN' not in os.environ\n"
            "home = pathlib.Path.home()\n"
            "store = {}\n"
            "for path in (home / '.netlify/config.json', home / '.config/netlify/config.json'):\n"
            "    if path.is_file():\n"
            "        store.update(json.loads(path.read_text()))\n"
            "token = store['users'][store['userId']]['auth'].get('token')\n"
            "(home / 'invoked').touch()\n"
            "assert token, 'would start interactive OAuth'\n"
            "assert sys.argv[1:] == ['deploy', '--site', 'fixture-site']\n"
        )
        binary.chmod(0o700)
        store = generation / ".config/netlify/config.json"
        store.parent.mkdir(parents=True, mode=0o700)
        data = {"userId": "selected", "users": {"selected": {"auth": {}},
                                                "other": {"auth": {"token": SECRET}}}}
        store.touch(mode=0o600)
        store.write_text(json.dumps(data))
        legacy = generation / ".netlify/config.json"
        legacy.parent.mkdir(mode=0o700)
        legacy.touch(mode=0o600)
        legacy.write_text(json.dumps({"userId": "other", "users": data["users"]}))
        command = [sys.executable, str(ROOT / "tools/select.py"), "accounts", "run",
                   "netlify", profile, "deploy", "--site", "fixture-site"]
        master, terminal = pty.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, terminal)
        env = {"HOME": str(self.home), "PATH": str(self.home) + ":/usr/bin:/bin",
               "NETLIFY_AUTH_TOKEN": SECRET}

        def run():
            return subprocess.run(command, env=env, stdin=terminal, stdout=terminal,
                                  stderr=terminal, timeout=10).returncode

        self.assertEqual(run(), 1)
        self.assertTrue(select.select([master], [], [], 5)[0])
        self.assertIn(b"NETLIFY_PROFILE_SESSION_REQUIRED", os.read(master, 4096))
        self.assertFalse((generation / "invoked").exists())
        data["users"]["selected"]["auth"]["token"] = SECRET
        store.write_text(json.dumps(data))
        self.assertEqual(run(), 0)
        self.assertTrue((generation / "invoked").is_file())
        (generation / "invoked").unlink()
        store.unlink()
        self.assertEqual(run(), 0)
        self.assertTrue((generation / "invoked").is_file())

    def test_aws_v1_offers_v2_only_in_free_managed_destination(self):
        native = self.home / "bin"
        native.mkdir()
        external = native / "aws"
        original = '#!/bin/sh\nprintf "aws-cli/1.42.0 fixture\\n"\n'
        external.write_text(original)
        external.chmod(0o700)
        target = setup.provider_directory() / "aws"
        admin = tui.Administration(selector, setup, ui=self.ui)

        def install(key, providers, ui):
            self.assertEqual(key, "aws")
            self.assertTrue(providers.owned_directory(target.parent, create=True, private=True))
            binary = target / "bin/aws"
            target.mkdir(mode=0o700)
            binary.parent.mkdir(mode=0o700)
            binary.write_text('#!/bin/sh\nprintf "aws-cli/2.0.0 fixture\\n"\n')
            binary.chmod(0o700)
            return True

        for free in (True, False):
            with self.subTest(free=free), patch.dict(os.environ, {"PATH": str(native) + ":/usr/bin:/bin"}):
                marker = target / "owner-data"
                if not free:
                    shutil.rmtree(target)
                    target.mkdir()
                    marker.write_text("keep")
                self.ui.menu.side_effect = ["configure", "back"]
                with patch.object(accounts, "install_cloud", side_effect=install) as action, \
                        patch.object(accounts.Profiles, "configure", return_value=True) as configure, \
                        patch.object(setup, "probe", wraps=setup.probe) as probe:
                    admin.account_menu(accounts, "aws")
                self.assertEqual(action.call_count, int(free))
                self.assertEqual(configure.call_count, int(free))
                # One probe per menu render, plus a probe after PATH changes.
                self.assertEqual(probe.call_count, 3 if free else 2)
                self.assertEqual(external.read_text(), original)
                if not free:
                    self.assertEqual(marker.read_text(), "keep")

    def test_permissions_and_lock_do_not_touch_original_session(self):
        with patch.object(accounts, "child", side_effect=self.native):
            profile = self.connect("github")
        parent = self.registry.directory("github") / profile
        active, release = Event(), Event()

        def running():
            with self.registry.open("github", profile):
                active.set()
                self.assertTrue(release.wait(4))

        with ThreadPoolExecutor(max_workers=1) as jobs:
            future = jobs.submit(running)
            self.assertTrue(active.wait(4))
            try:
                with self.assertRaises(BlockingIOError):
                    self.registry.disconnect("github", profile)
            finally:
                release.set()
            future.result()
        meta = parent / "current.json"
        meta.chmod(0o644)
        with self.assertRaises(PermissionError):
            self.registry.invoke("github", profile, ["--verify"])
        meta.unlink()
        outside = self.home / "outside.json"
        outside.write_text("{}")
        meta.symlink_to(outside)
        with self.assertRaises(OSError):
            self.registry.invoke("github", profile, ["--verify"])
        self.assertTrue(outside.exists())

    def test_aws_key_setup_uses_hidden_input_and_private_native_file(self):
        self.ui.menu.side_effect = ["keys"]
        self.ui.entry.side_effect = ["ASIA" + "0" * 16, "fixtureSecretNotARealCredential", "fixtureSessionToken"]
        with patch.object(accounts, "child", side_effect=self.native) as child:
            profile = self.connect("aws")
        self.assertTrue(all(call.kwargs["secret"] for call in self.ui.entry.call_args_list))
        self.assertEqual(child.call_count, 1)
        with self.registry.open("aws", profile) as (path, _):
            home, _, _, _ = self.registry.read(path)
            credentials = home / ".aws/credentials"
            self.assertEqual(credentials.stat().st_mode & 0o777, 0o600)
            self.assertIn("aws_session_token = fixtureSessionToken", credentials.read_text())
        self.assertNotIn("fixtureSessionToken", repr(self.registry.list("aws")))

    def test_infisical_machine_uses_only_selected_credentials(self):
        self.ui.menu.side_effect = ["machine", "https://app.infisical.com"]
        self.ui.entry.side_effect = ["fixture-client", SECRET]
        status = result(output=json.dumps({"sessions": [{
            "principalType": "machine-identity", "status": "authenticated",
            "identity": {"id": "fixture", "name": "Fixture"}, "organization": "fixture-org",
            "domain": "https://app.infisical.com", "verification": {"state": "verified"}}]}))
        with patch.object(setup, "infisical_access", return_value=("https://app.infisical.com", SECRET)) as auth, \
                patch.object(accounts, "child", side_effect=[status, result()]) as child:
            profile = self.connect("infisical")
            self.assertFalse(setup.infisical_machine_path().exists())
            self.assertEqual(self.registry.invoke("infisical", profile, ["secrets", "list"]), 0)
            self.assertEqual(child.call_args.kwargs["extra"]["INFISICAL_TOKEN"], SECRET)
            self.assertNotIn(SECRET, child.call_args.args)
            self.assertEqual(auth.call_count, 2)

    def test_infisical_reconnection_compares_native_context_and_preserves_label(self):
        for method in ("user", "machine"):
            with self.subTest(method=method):
                session = json.loads(RESPONSES["infisical"])["sessions"][0]
                if method == "machine":
                    session.update(principalType="machine-identity", identity={"id": "fixture-machine"})
                    del session["userId"], session["email"]

                def native(command, key, home, **kwargs):
                    if command[1:3] == ["login", "status"]:
                        return result(output=json.dumps({"sessions": [session]}))
                    return self.native(command, key, home, **kwargs)

                def menu(title, rows, **_kwargs):
                    return method if title == "Infisical" else rows[0][0]

                self.ui.menu.side_effect = menu
                with patch.object(setup, "infisical_access", return_value=("https://app.infisical.com", SECRET)), \
                        patch.object(accounts, "child", side_effect=native):
                    profile = self.connect("infisical")
                    self.assertTrue(self.registry.rename("infisical", profile, self.ui))
                    parent = self.registry.directory("infisical") / profile
                    before = sorted(parent.iterdir())
                    variants = {"domain": "https://eu.infisical.com", "organization": "other-org"}
                    if method == "user":
                        variants.update(userId="other-user", subOrganization="other-suborg")
                    else:
                        variants["identity"] = {"id": "other-machine"}
                    for field, alternate in variants.items():
                        original = dict(session)
                        session[field] = alternate
                        self.assertFalse(self.registry.configure("infisical", self.ui, profile))
                        self.assertEqual(self.registry.check("infisical", profile)[0], False)
                        self.assertEqual(sorted(parent.iterdir()), before)
                        session.clear()
                        session.update(original)
                    session["organization"] = "other-org"
                    other = self.connect("infisical")
                    self.assertIn("other-org", dict(self.registry.list("infisical"))[other])
                    session["organization"] = "fixture-org"
                    self.assertTrue(self.registry.configure("infisical", self.ui, profile))
                    self.assertNotEqual(sorted(parent.iterdir()), before)
                    display = dict(self.registry.list("infisical"))[profile]
                    for value in ("fixture-secondary", session["domain"], session["organization"]):
                        self.assertIn(value, display)

    @staticmethod
    def cloudflare_response(endpoint, token):
        if endpoint == "/user":
            return {"email": "fixture@example.invalid"}, None
        return {"status": "active", "id": "fixture-token-id"}, None

    def connect_cloudflare(self, token=SECRET, account=None, label="fixture-label"):
        self.ui.entry.side_effect = [token, account, label]
        try:
            return self.connect("cloudflare")
        finally:
            self.ui.entry.side_effect = None

    def test_cloudflare_configure_rotate_and_disconnect_preserve_service_session(self):
        service = self.home / "installation-session"
        service.write_bytes(b"fixture session")
        with (patch.object(accounts, "cloudflare_api", side_effect=self.cloudflare_response) as api,
              patch.object(accounts, "child") as child):
            profile = self.connect_cloudflare()
            self.ui.entry.assert_any_call("API token de Cloudflare (vacío cancela)", secret=True)
            path = self.registry.directory("cloudflare") / profile
            initial = self.registry.read(path)[0]
            metadata = path / "current.json"
            before = metadata.read_bytes()
            self.assertNotIn(SECRET.encode(), before)
            store = initial / accounts.CLOUDFLARE_TOKEN_FILE
            self.assertEqual(store.stat().st_mode & 0o777, 0o600)
            self.assertIn("fixture@example.invalid", dict(self.registry.list("cloudflare"))[profile])
            for replacement, expected in (
                    ([({"status": "expired"}, None)], "cloudflare_expired"),
                    ([(None, "cloudflare_unconfirmed")], "cloudflare_unconfirmed"),
                    ([({"status": "active"}, None), ({"email": "other@example.invalid"}, None)], False),
                    ([({"status": "active"}, None), (None, "cloudflare_restricted")], False)):
                api.side_effect = replacement
                self.ui.entry.side_effect = ["synthetic-replacement", None]
                self.assertEqual(self.registry.configure("cloudflare", self.ui, profile), expected)
                self.assertEqual(metadata.read_bytes(), before)
                self.assertEqual(set(path.iterdir()), {metadata, initial})
            api.side_effect = self.cloudflare_response
            self.ui.entry.side_effect = ["synthetic-replacement", None]
            self.assertTrue(self.registry.configure("cloudflare", self.ui, profile))
            generation, _, method, _ = self.registry.read(path)
            self.assertFalse(initial.exists())
            self.assertEqual(accounts.read_cloudflare_token(generation, method)[0], "synthetic-replacement")
            calls = api.call_count
            self.registry.disconnect("cloudflare", profile)
            self.assertEqual(api.call_count, calls)
            self.assertEqual(service.read_bytes(), b"fixture session")
            child.assert_not_called()

    def test_cloudflare_reconnect_rechecks_label_when_holder_becomes_known(self):
        def restricted(endpoint, token):
            if endpoint == "/user":
                return None, "cloudflare_restricted"
            return self.cloudflare_response(endpoint, token)

        with patch.object(accounts, "cloudflare_api", side_effect=self.cloudflare_response) as api:
            self.connect_cloudflare()
            confirmed = self.connect_cloudflare()
            api.side_effect = restricted
            unknown = self.connect_cloudflare()
            path = self.registry.directory("cloudflare") / unknown
            previous = self.registry.read(path)
            self.assertIsNone(previous[1])
            self.assertEqual(previous[3], self.registry.read(path.parent / confirmed)[3])

            api.side_effect = self.cloudflare_response
            self.ui.entry.side_effect = ["synthetic-replacement", None, ""]
            self.assertIsNone(self.registry.configure("cloudflare", self.ui, unknown))
            self.assertEqual(self.registry.read(path), previous)
            self.ui.entry.side_effect = ["synthetic-replacement", None, "fixture-reconnected"]
            self.assertIs(self.registry.configure("cloudflare", self.ui, unknown), True)
            home, identity, _, label = self.registry.read(path)
            self.assertNotEqual(home, previous[0])
            self.assertEqual((identity, label), ("fixture@example.invalid", "fixture-reconnected"))

    def test_cloudflare_legacy_requires_consent_and_missing_token_fails_closed(self):
        with (patch.object(accounts, "cloudflare_api", side_effect=self.cloudflare_response) as api,
              patch.object(accounts, "child") as child):
            profile = self.connect_cloudflare()
            path = self.registry.directory("cloudflare") / profile
            generation, identity, _, label = self.registry.read(path)
            (generation / accounts.CLOUDFLARE_TOKEN_FILE).unlink()
            for method in ("api-token", None):
                self.registry.write(path, generation, identity, method, label)
                api.reset_mock()
                stderr = io.StringIO()
                with redirect_stderr(stderr):
                    self.assertEqual(self.registry.invoke("cloudflare", profile, ["rollback"]), 1)
                self.assertIn("Reconectar con un API token", stderr.getvalue())
                self.assertIn("Reconectar con un API token", self.registry.check("cloudflare", profile)[1])
                api.assert_not_called()
            oauth = generation / "legacy-session"
            oauth.write_bytes(b"fixture legacy")
            self.ui.confirm.return_value = False
            self.ui.entry.reset_mock()
            self.assertIsNone(self.registry.configure("cloudflare", self.ui, profile))
            self.ui.entry.assert_not_called()
            self.assertEqual(oauth.read_bytes(), b"fixture legacy")
            self.ui.confirm.return_value = True
            self.ui.entry.side_effect = ["synthetic-replacement", None]
            self.assertTrue(self.registry.configure("cloudflare", self.ui, profile))
            self.assertFalse(generation.exists())
            child.assert_not_called()

    def test_cloudflare_official_verification_diagnostics_and_optional_identity(self):
        with patch.object(accounts.urllib.request, "build_opener") as opener:
            open_request = opener.return_value.open
            open_request.side_effect = lambda request, **_: io.BytesIO(json.dumps(
                {"success": True, "result": self.cloudflare_response(request.selector.removeprefix("/client/v4"),
                                                                      SECRET)[0]}).encode())
            profile = self.connect_cloudflare()
            for request in (call.args[0] for call in open_request.call_args_list):
                self.assertEqual(request.host, "api.cloudflare.com")
                self.assertEqual(request.get_header("Authorization"), "Bearer " + SECRET)
                self.assertNotIn(SECRET, request.full_url)
            for code, diagnostic in ((401, "cloudflare_rejected"), (403, "cloudflare_restricted"),
                                     (302, "cloudflare_unconfirmed"), (503, "cloudflare_unconfirmed")):
                open_request.side_effect = urllib.error.HTTPError("", code, SECRET, {}, None)
                self.assertEqual(self.registry.check("cloudflare", profile),
                                 (False, accounts.CLOUDFLARE_VERIFICATION[diagnostic]))
            open_request.side_effect = TimeoutError(SECRET)
            self.assertEqual(self.registry.check("cloudflare", profile),
                             (False, accounts.CLOUDFLARE_VERIFICATION["cloudflare_unconfirmed"]))
        with patch.object(accounts, "cloudflare_api", return_value=({"status": "active", "id": "token-id"}, None)) as api:
            account = "a" * 32
            scoped = self.connect_cloudflare(account=account)
            api.assert_called_once_with(f"/accounts/{account}/tokens/verify", SECRET)
            self.assertEqual(dict(self.registry.list("cloudflare"))[scoped], account)
            api.side_effect = [({"status": "active", "id": "token-id"}, None), (None, "cloudflare_restricted")]
            limited = self.connect_cloudflare()
            self.assertEqual(dict(self.registry.list("cloudflare"))[limited], "fixture-label")

    def test_cloudflare_wrangler_dispatched_with_isolated_env_and_native_tty(self):
        with patch.object(accounts, "cloudflare_api", side_effect=self.cloudflare_response) as api:
            first = self.connect_cloudflare()
            second = self.connect_cloudflare(token="synthetic-second")
            api.reset_mock()
            argv = ["--config", "fixture.jsonc", "versions", "deploy", "--env", "preview"]
            forbidden = ["CLOUDFLARE_API_KEY", "CF_API_BASE_URL", "CLOUDFLARE_PROFILE", "CI", "WRANGLER_LOG"]
            with patch.dict(os.environ, {**dict.fromkeys(forbidden, "fixture"),
                                        "CLOUDFLARE_API_TOKEN": "synthetic-ambient"}):
                for profile, token, tty in ((first, SECRET, True), (second, "synthetic-second", False)):
                    with (patch.object(sys.stdin, "isatty", return_value=tty),
                          patch.object(accounts.subprocess, "run", side_effect=[
                              result(output="  --env-file  Path to an env file"), result()]) as runner):
                        self.assertEqual(self.registry.invoke("cloudflare", profile, argv), 0)
                    probe, operation = runner.call_args_list
                    self.assertNotIn("CLOUDFLARE_API_TOKEN", probe.kwargs["env"])
                    self.assertEqual(operation.args[0], ["wrangler", *argv, "--env-file=/dev/null"])
                    self.assertEqual(operation.kwargs["env"]["CLOUDFLARE_API_TOKEN"], token)
                    self.assertTrue(set(forbidden).isdisjoint(operation.kwargs["env"]))
                    self.assertIsNone(operation.kwargs["stdin"])
                    self.assertIsNone(operation.kwargs["cwd"])
                    self.assertFalse(operation.kwargs["capture_output"])
            with patch.object(accounts.subprocess, "run") as runner:
                for args in (["auth", "token", "--json"], ["--cwd=fixture", "auth", "token"],
                             ["login"], ["logout"], ["rollback", "--envFile=fixture"],
                             ["versions", "list", "--profile=fixture"], ["dev"], ["pages", "dev"]):
                    with self.subTest(args=args), self.assertRaisesRegex(ValueError, "WRANGLER_PROFILE_"):
                        self.registry.invoke("cloudflare", first, args)
                runner.assert_not_called()
            api.assert_not_called()

    def test_cloudflare_wrangler_empty_env_file_blocks_project_credentials(self):
        with patch.object(accounts, "cloudflare_api", side_effect=self.cloudflare_response):
            profile = self.connect_cloudflare()
        project = self.home / "project"
        project.mkdir()
        for name in (".env", ".env.local", ".env.preview", ".env.preview.local"):
            (project / name).write_text("CLOUDFLARE_API_TOKEN=synthetic-project-token\n")
        wrangler = self.home / "wrangler"
        wrangler.write_text(f"""#!{sys.executable}
import os, sys
from pathlib import Path
args = sys.argv[1:]
if args == ["--help"]:
    print("  --env-file  Path to an env file")
else:
    assert args == ["versions", "list", "--env", "preview", "--env-file=/dev/null"]
    assert Path.cwd().name == "project"
    explicit = [a.partition("=")[2] for a in args if a.startswith("--env-file=")]
    env = dict(os.environ)
    for path in explicit or [".env", ".env.local", ".env.preview", ".env.preview.local"]:
        for line in Path(path).read_text().splitlines():
            key, value = line.split("=", 1)
            env[key] = value
    assert env["CLOUDFLARE_API_TOKEN"] == {SECRET!r}
""")
        wrangler.chmod(0o700)
        cwd = Path.cwd()
        self.addCleanup(os.chdir, cwd)
        os.chdir(project)
        with patch.dict(os.environ, PATH=str(self.home) + os.pathsep + os.environ["PATH"]):
            self.assertEqual(self.registry.invoke("cloudflare", profile, ["versions", "list", "--env", "preview"]), 0)

    def test_cloudflare_precompiled_dispatch(self):
        with patch.object(accounts, "cloudflare_api", side_effect=self.cloudflare_response):
            profile = self.connect_cloudflare()
        original = Path.cwd()
        self.addCleanup(os.chdir, original)
        os.chdir(self.home)
        configs = self.home / "release config"
        configs.mkdir()
        config = configs / "publish.json"
        for command, data, options, tail in (
            (["deploy"], {"assets": {"directory": "../dist"}}, [], ["--no-autoconfig"]),
            (["versions", "upload"], {"main": "../dist/worker.mjs", "env": {
                "preview": {"vars": {"MODE": "preview"}}}}, ["--env", "preview"], ["--env=preview"]),
        ):
            content = json.dumps(data).encode()
            config.write_bytes(content)
            with (patch.object(accounts.shutil, "which", return_value="/fixture/wrangler"),
                  patch.object(accounts.subprocess, "run", side_effect=[
                      result(output="4.171.0\n"), result(23)]) as runner,
                  patch.dict(os.environ, dict(CI="true", NODE_OPTIONS="--require=fixture",
                                              CLOUDFLARE_ENV="other", CLOUDFLARE_API_TOKEN="ambient"))):
                args = [*command, "--config", str(config.relative_to(self.home)), "--no-bundle", *options]
                self.assertEqual(self.registry.invoke("cloudflare", profile, args), 23)
            probe, dispatch = runner.call_args_list
            self.assertEqual(probe.args[0], ["/fixture/wrangler", "--version"])
            self.assertNotIn("CLOUDFLARE_API_TOKEN", probe.kwargs["env"])
            self.assertEqual(dispatch.args[0], ["/fixture/wrangler", *command, f"--config={config}",
                                                "--no-bundle", *tail, "--env-file=/dev/null"])
            self.assertIsNone(dispatch.kwargs["cwd"])
            self.assertIsNone(dispatch.kwargs["stdin"])
            self.assertFalse(dispatch.kwargs["capture_output"])
            self.assertEqual(dispatch.kwargs["env"]["CLOUDFLARE_API_TOKEN"], SECRET)
            self.assertEqual(dispatch.kwargs["env"]["WRANGLER_WRITE_LOGS"], "false")
            self.assertTrue({"CI", "NODE_OPTIONS", "CLOUDFLARE_ENV"}.isdisjoint(dispatch.kwargs["env"]))
            self.assertEqual(config.read_bytes(), content)

    def test_cloudflare_precompiled_rejects_before_cli_or_token_read(self):
        with patch.object(accounts, "cloudflare_api", side_effect=self.cloudflare_response):
            profile = self.connect_cloudflare()
        config = self.home / "publish.json"
        config_arg = f"--config={config}"
        safe = ["deploy", config_arg, "--no-bundle"]
        documents = [
            '{"build":{"command":"fixture"}}',
            '{"env":{"preview":{"build":{"command":"fixture"}}}}',
            '{"containers":[{"image":"./Dockerfile"}]}',
            '{"env":{"preview":{"containers":[]}}}',
            '{"unsafe":{"capnp":{"source_schemas":["fixture"]}}}',
            '{"site":{"bucket":"dist"}}', '{"pages_build_output_dir":"dist"}',
            '{"build":{},"b\\u0075ild":{"command":"fixture"}}',
            '{"env":{"preview":{},"preview":{"build":{}}}}',
            '{"__proto__":{"build":{"command":"fixture"}}}',
            '{"build":null}', '{"env":[]}', '{"env":{"preview":null}}',
            '{"vars":{"number":NaN}}', '[]', '{"main":"worker.js",}', '{// comment\n}',
        ]
        with (patch.object(accounts, "read_cloudflare_token") as token,
              patch.object(accounts.subprocess, "run") as runner):
            for document in documents:
                config.write_text(document)
                with self.subTest(document=document), self.assertRaisesRegex(ValueError, "PUBLICATION_CONFIG"):
                    self.registry.invoke("cloudflare", profile,
                                         ["versions", "upload", config_arg, "--no-bundle", "--env=preview"])
            config.write_text('{"main":"worker.mjs"}')
            for override in ("--bundle", "--no-bundle=false", "--no-bundle", "--no-no-bundle",
                             config_arg, "-cpublish.json", "--no-config", "--env=preview", "--env-file=fixture",
                             "--cwd=other", "--", "--autoconfig", "--x-new-config", "--experimental-provision",
                             "--script=other.mjs", "other.mjs", "--containers-rollout=none", "--profile=other"):
                args = [*safe, "--env=preview", override]
                with self.subTest(args=args), self.assertRaisesRegex(ValueError, "PUBLICATION_ARGS"):
                    self.registry.invoke("cloudflare", profile, args)
            for args in (["deploy", "--no-bundle"], ["deploy", config_arg],
                         ["deploy", "-c", str(config), "--no-bundle"],
                         ["deploy", "--config=publish.jsonc", "--no-bundle"],
                         ["deploy", "--config", "--no-bundle"]):
                with self.subTest(args=args), self.assertRaisesRegex(ValueError, "PUBLICATION_"):
                    self.registry.invoke("cloudflare", profile, args)
            token.assert_not_called()
            runner.assert_not_called()

    def test_cloudflare_precompiled_rejects_changed_config_and_unverified_cli(self):
        with patch.object(accounts, "cloudflare_api", side_effect=self.cloudflare_response):
            profile = self.connect_cloudflare()
        config = self.home / "publish.json"
        args = ["deploy", f"--config={config}", "--no-bundle"]
        config.write_text('{"main":"worker.mjs"}')

        def replaced(*_, **__):
            config.write_text('{"build":{"command":"fixture"}}')
            return result(output="4.171.0\n")

        for probe, error in ((result(output="4.172.0\n"), "VERSION"), (replaced, "CONFIG")):
            with (patch.object(accounts, "read_cloudflare_token") as token,
                  patch.object(accounts.shutil, "which", return_value="/fixture/wrangler"),
                  patch.object(accounts.subprocess, "run") as runner):
                if callable(probe):
                    runner.side_effect = probe
                else:
                    runner.return_value = probe
                with self.assertRaisesRegex(ValueError, "PUBLICATION_" + error):
                    self.registry.invoke("cloudflare", profile, args)
                runner.assert_called_once()
                token.assert_not_called()

        config.write_text('{"main":"worker.mjs"}')

        def replaced_during_token_read(*_, **__):
            replaced()
            return SECRET, None

        with (patch.object(accounts, "read_cloudflare_token", side_effect=replaced_during_token_read),
              patch.object(accounts.shutil, "which", return_value="/fixture/wrangler"),
              patch.object(accounts.subprocess, "run", return_value=result(output="4.171.0\n")) as runner):
            with self.assertRaisesRegex(ValueError, "PUBLICATION_CONFIG"):
                self.registry.invoke("cloudflare", profile, args)
            runner.assert_called_once()

    def test_profile_tui_reports_resend_native_states_and_local_failures(self):
        with patch.object(accounts, "child", side_effect=self.native):
            profile = self.connect("resend")
        admin = tui.Administration(selector, setup, ui=self.ui)
        outcomes = [
            (result(output=RESPONSES["resend"]), "consulta restringida"),
            (result(1, '{"verification":"credentials_rejected","secret":"synthetic-private"}'), "rechazó"),
            (result(1, "synthetic-private"), "sin confirmar"),
            (subprocess.TimeoutExpired(["synthetic-private"], 45), "agotó"),
        ]
        for outcome, expected in outcomes:
            with self.subTest(expected=expected):
                self.ui.menu.side_effect = [profile, "verify", "back", "back"]
                with patch.object(accounts, "child", side_effect=[outcome]):
                    admin.account_menu(accounts, "resend")
                message = self.ui.command_result.call_args.args[1][0]
                self.assertIn(expected, message)
                self.assertNotIn("synthetic-private", message)
        with self.registry.open("resend", profile, edit=True):
            self.ui.menu.side_effect = [profile, "verify", "back"]
            admin.account_menu(accounts, "resend")
        self.assertIn("en uso", str(self.ui.command_result.call_args))
        self.ui.menu.side_effect = ["configure", "back"]
        with patch.object(accounts, "child", return_value=result(130)):
            admin.account_menu(accounts, "resend")
        self.assertIn("cancelada", str(self.ui.command_result.call_args))

    def test_oci_guides_before_launching_native_setup(self):
        with patch.object(accounts, "child") as native:
            self.ui.guide.return_value = False
            self.assertIsNone(self.registry.configure("oci", self.ui))
            native.assert_not_called()
            self.assertIn("clave privada existente", str(self.ui.guide.call_args))
        self.ui.guide.return_value = True
        with patch.object(accounts, "child", side_effect=self.native) as native:
            self.connect("oci")
        self.assertEqual(native.call_args_list[0].args[0], ["oci", "setup", "config"])
        self.assertEqual(native.call_args_list[1].args[0], ["oci", "os", "ns", "get"])

    def test_drive_service_menu_uses_installation_client(self):
        self.ui.menu.side_effect = ["service", "verify", "back", "back"]
        admin = tui.Administration(selector, setup, ui=self.ui)
        with patch.object(admin, "python", return_value=Path("/fixture/python")), \
                patch.object(setup, "probe", return_value=(0, '{"configured":true}')), \
                patch.object(setup, "execute", return_value=0) as execute:
            admin.account_menu(accounts, "drive")
        self.assertEqual(self.ui.menu.call_args_list[1].args[0], "Drive del servicio")
        execute.assert_called_once_with(["/fixture/python", "-I", "-m", "project_os_bridge.drive_setup", "verify"])

    def test_tui_lists_accounts_and_returns(self):
        with patch.object(accounts, "child", side_effect=self.native):
            profile = self.connect("github")
        admin = tui.Administration(selector, setup, ui=self.ui)
        self.ui.menu.reset_mock()
        self.ui.menu.side_effect = [profile, "verify", "back", "back"]
        with patch.object(accounts, "child", side_effect=self.native):
            admin.account_menu(accounts, "github")
        rows = self.ui.menu.call_args_list[0].args[1]
        self.assertIn((profile, "fixture-user [123] · " + profile[:8]), rows)
        self.assertTrue(self.ui.command_result.called)

    def test_tui_exposes_installation_settings_only_when_used(self):
        admin = tui.Administration(selector, setup, ui=self.ui)
        self.ui.menu.side_effect = lambda *_args, **_kwargs: "back"
        with patch.object(setup, "native_detect", return_value="Instalado"):
            for key, expected in (("infisical", False), ("vercel", False), ("netlify", False),
                                  ("github", True), ("codex", True), ("resend", True), ("drive", True)):
                admin.account_menu(accounts, key)
                self.assertEqual("service" in dict(self.ui.menu.call_args.args[1]), expected)
            with patch.object(setup, "netlify_reference_path", return_value=self.home / "fixture.json"):
                (self.home / "fixture.json").touch()
                admin.account_menu(accounts, "netlify")
                self.assertIn("service", dict(self.ui.menu.call_args.args[1]))

    def test_selector_account_cli_end_to_end_with_fake_gh(self):
        with patch.object(accounts, "child", side_effect=self.native):
            profile = self.connect("github")
        bin_dir = self.home / "bin"
        bin_dir.mkdir()
        executable = bin_dir / "gh"
        executable.write_text(
            '#!/bin/sh\n[ -z "$GH_TOKEN" ] && [ -f "$HOME/test-credential" ] || exit 9\n'
            'case "$1" in api) printf "fixture-user\\n" ;; issue) printf "fixture-issue\\n" ;; *) exit 8 ;; esac\n')
        executable.chmod(0o700)
        environment = {**os.environ, "HOME": str(self.home), "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
                       "GH_TOKEN": SECRET}
        command = [sys.executable, str(ROOT / "tools/select.py"), "accounts"]
        listed = subprocess.run([*command, "list", "github"], env=environment, capture_output=True, text=True)
        self.assertEqual((listed.returncode, listed.stdout), (0, f"github\t{profile}\tfixture-user [123]\n"))
        used = subprocess.run([*command, "run", "github", profile, "issue", "list"],
                              env=environment, capture_output=True, text=True)
        self.assertEqual((used.returncode, used.stdout), (0, "fixture-issue\n"))
        bad = subprocess.run([*command, "run", "github", "missing", "issue", "list"],
                             env=environment, capture_output=True, text=True)
        self.assertEqual((bad.returncode, bad.stdout), (1, ""))
        self.assertNotIn(SECRET, used.stdout + used.stderr + listed.stdout + listed.stderr + bad.stderr)

    def test_profile_lock_survives_sigterm_to_selector_only(self):
        bin_dir = self.home / "bin"
        bin_dir.mkdir()
        environment = {**os.environ, "HOME": str(self.home),
                       "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"]}
        for key, executable, trigger, action in (
                ("github", "gh", ["fixture"], "run"),
                ("github", "gh", ["auth", "login"], "configure"),
                ("firebase", "firebase", ["login:list"], "--verify"),
                ("gcloud", "gcloud", ["auth", "print-access-token"], "check")):
            with self.subTest(key=key, action=action), tempfile.TemporaryDirectory(dir=self.home) as fixture:
                with patch.object(accounts, "child", side_effect=self.native):
                    profile, other = (self.connect(key) for _ in range(2))
                parent = self.registry.directory(key) / profile
                original = self.registry.read(parent)[0]
                ready, release = Path(fixture) / "ready", Path(fixture) / "release"
                cli = bin_dir / executable
                cli.write_text(f"""#!{sys.executable}
from pathlib import Path
import json
import os
import sys
import time

if sys.argv[1:{len(trigger) + 1}] != {trigger!r}:
    print({RESPONSES[key]!r})
    sys.exit(0)
if {action == "configure"!r}:
    (Path.home() / "test-credential").write_text({SECRET!r})
ready = Path({str(ready)!r})
temporary = ready.with_suffix(".tmp")
temporary.write_text(json.dumps([os.getpid(), str(Path.home()), sys.stdin.isatty()]))
temporary.replace(ready)
deadline = time.monotonic() + 10
while not Path({str(release)!r}).exists() and time.monotonic() < deadline:
    time.sleep(0.01)
""")
                cli.chmod(0o700)
                command = [sys.executable, "-B"]
                if action in ("configure", "check"):
                    script = """
import sys
from pathlib import Path
sys.path.insert(0, str(Path.cwd() / "tools"))
import account_profiles
import provider_setup

action, key, profile = sys.argv[1:]
registry = account_profiles.Profiles(provider_setup, Path.cwd())
if action == "configure":
    registry.configure(key, None, profile)
else:
    registry.check(key, profile)
"""
                    command += ["-c", script, action, key, profile]
                else:
                    command += [str(ROOT / "tools/select.py"), "accounts", "run", key, profile, trigger[0]
                                if action == "run" else action]
                master, terminal = pty.openpty()
                pidfd = None
                try:
                    with subprocess.Popen(command, cwd=ROOT, env=environment, stdin=terminal,
                                          stdout=terminal, stderr=terminal) as selector_process:
                        try:
                            deadline = time.monotonic() + 5
                            while not ready.exists() and selector_process.poll() is None and time.monotonic() < deadline:
                                time.sleep(0.01)
                            self.assertTrue(ready.exists(), "synthetic CLI did not start")
                            pid, generation, tty = json.loads(ready.read_text())
                            pidfd = os.pidfd_open(pid)
                            self.assertEqual(tty, action in {"configure", "run"})
                            generation = Path(generation)
                            self.assertEqual(generation.parent, parent)
                            self.assertEqual(generation == original, action != "configure")
                            selector_process.send_signal(signal.SIGTERM)
                            self.assertEqual(selector_process.wait(timeout=5), -signal.SIGTERM)
                            self.assertFalse(select.select([pidfd], [], [], 0)[0])
                            with self.assertRaises(BlockingIOError):
                                self.registry.disconnect(key, profile)
                            with patch.object(accounts, "child", side_effect=self.native):
                                with self.assertRaises(BlockingIOError):
                                    self.registry.configure(key, self.ui, profile)
                                if action == "configure":
                                    with self.assertRaises(BlockingIOError):
                                        self.registry.check(key, profile)
                            independent = subprocess.run(
                                [sys.executable, "-B", str(ROOT / "tools/select.py"), "accounts",
                                 "run", key, other, "independent"], env=environment, capture_output=True,
                                text=True, timeout=5)
                            self.assertEqual((independent.returncode, independent.stdout.strip()),
                                             (0, RESPONSES[key]))
                            self.assertTrue(generation.is_dir())
                            self.assertEqual(self.registry.read(parent)[0], original)
                            self.assertFalse(select.select([pidfd], [], [], 0)[0])
                        finally:
                            release.touch()
                            if pidfd is not None:
                                self.assertTrue(select.select([pidfd], [], [], 5)[0], "synthetic CLI did not exit")
                            selector_process.wait(timeout=5)
                    if action == "configure":
                        self.assertEqual((generation / "test-credential").read_text(), SECRET)
                        other_path = self.registry.directory(key) / other
                        other_before = self.registry.read(other_path)
                        external = self.home / "outside"
                        external.mkdir(mode=0o700)
                        link = parent / ("a" * 12 + "4aaa8" + "a" * 15)
                        link.symlink_to(external, target_is_directory=True)
                        unrecognized = parent / ("f" * 32)
                        unrecognized.mkdir(mode=0o700)
                        broad = parent / ("b" * 12 + "4bbb8" + "b" * 15)
                        broad.mkdir(mode=0o700)
                        broad.chmod(0o755)
                        rmtree = shutil.rmtree

                        def remove(target, *args, **kwargs):
                            if target == generation:
                                (target / "test-credential").unlink()
                                raise PermissionError("synthetic partial cleanup failure")
                            return rmtree(target, *args, **kwargs)

                        with (patch.object(accounts, "child", side_effect=self.native),
                              patch.object(shutil, "rmtree", side_effect=remove)):
                            self.assertIs(self.registry.configure(key, self.ui, profile), True)
                        current = self.registry.read(parent)[0]
                        self.assertNotEqual(current, original)
                        self.assertFalse(original.exists())
                        self.assertTrue(generation.is_dir())
                        self.ui.show.assert_called_with(accounts.ACCOUNTS[key][0],
                            ["Quedan entradas de perfil pendientes de limpieza local."])
                        with patch.object(accounts, "child", side_effect=self.native):
                            self.assertIs(self.registry.configure(key, self.ui, profile), True)
                        active = self.registry.read(parent)[0]
                        self.assertEqual(set(parent.iterdir()),
                                         {parent / "current.json", active, link, unrecognized, broad})
                        self.assertEqual((active / "test-credential").read_text(), SECRET)
                        self.assertTrue(link.is_symlink())
                        self.assertTrue(external.is_dir())
                        self.assertEqual(broad.stat().st_mode & 0o777, 0o755)
                        self.assertEqual(self.registry.read(other_path), other_before)
                        self.assertEqual((other_before[0] / "test-credential").read_text(), SECRET)
                    self.assertTrue(self.registry.disconnect(key, profile))
                    self.assertFalse(parent.exists())
                    self.assertTrue(self.registry.disconnect(key, other))
                finally:
                    if pidfd is not None:
                        os.close(pidfd)
                    os.close(terminal)
                    os.close(master)

    def test_git_https_uses_selected_gh_helper_and_preserves_git_configuration(self):
        with patch.object(accounts, "child", side_effect=self.native):
            first, second = (self.connect("github") for _ in range(2))
        for profile, marker in ((first, "fixture-one"), (second, "fixture-two")):
            with self.registry.open("github", profile) as (path, _):
                home, _, _, _ = self.registry.read(path)
                config = home / ".config/gh"
                config.mkdir(parents=True)
                (config / "fixture").write_text(marker)
        bin_dir = self.home / "bin"
        bin_dir.mkdir()
        helper = bin_dir / "gh"
        helper.write_text(
            '#!/bin/sh\n'
            '[ "$*" = "auth git-credential get" ] && [ -z "$GH_TOKEN" ] || exit 8\n'
            'test -f "$GH_CONFIG_DIR/fixture" || exit 9\n'
            'printf "username=fixture\\npassword=%s\\n" "$(cat "$GH_CONFIG_DIR/fixture")"\n')
        helper.chmod(0o700)
        workspace = self.home / "workspace"
        workspace.mkdir()
        environment = {"HOME": str(self.home), "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
                       "GH_TOKEN": SECRET}

        def git(*args):
            return subprocess.check_output(["git", *args], env=environment, cwd=workspace, text=True)

        git("init", "-q")
        wrong = '!f() { printf "username=wrong\\npassword=wrong\\n"; }; f'
        git("config", "--global", "credential.https://github.com.helper", wrong)
        git("config", "--local", "credential.https://github.com/owner.helper", wrong)
        xdg_config = self.home / ".config/git/config"
        xdg_config.parent.mkdir(parents=True, exist_ok=True)
        git("config", "--file", str(xdg_config), "user.name", "Fixture XDG Default")
        explicit_config = self.home / "custom-config/git/config"
        explicit_config.parent.mkdir(parents=True)
        git("config", "--file", str(explicit_config), "user.name", "Fixture XDG Explicit")
        git("config", "--local", "user.email", "fixture@example.invalid")
        git("remote", "add", "origin", "https://github.com/owner/repo.git")
        paths = [self.home / ".gitconfig", workspace / ".git/config", xdg_config, explicit_config]
        before = [path.read_bytes() for path in paths]

        def run(profile, *args, input=None):
            return subprocess.run(
                [sys.executable, str(ROOT / "tools/select.py"), "accounts", "run", "github", profile, "git", *args],
                env=environment, cwd=workspace, input=input, capture_output=True, text=True, check=False)

        request = "url=https://github.com/owner/repo.git\n\n"
        self.assertIn("password=wrong", subprocess.check_output(["git", "credential", "fill"],
                      env=environment, cwd=workspace, text=True, input=request))
        for profile, marker, author in ((first, "fixture-one", "Fixture XDG Default"),
                                        (second, "fixture-two", "Fixture XDG Explicit")):
            if profile == second:
                environment["XDG_CONFIG_HOME"] = str(explicit_config.parents[1])
            response = run(profile, "credential", "fill", input=request)
            self.assertEqual(response.returncode, 0, response.stderr)
            self.assertIn("password=" + marker, response.stdout)
            self.assertIn(f"{author} <fixture@example.invalid>", run(profile, "var", "GIT_AUTHOR_IDENT").stdout)
            self.assertEqual(run(profile, "remote", "get-url", "origin").stdout.strip(),
                             "https://github.com/owner/repo.git")
        (config / "fixture").unlink()
        missing = run(second, "credential", "fill", input=request)
        self.assertNotEqual(missing.returncode, 0)
        self.assertEqual(missing.stdout, "")
        self.assertEqual([path.read_bytes() for path in paths], before)

    def test_aws_install_prerequisites_use_native_consent_before_mutating_target(self):
        target = setup.provider_directory() / "aws"
        self.assertTrue(setup.owned_directory(target.parent, create=True, private=True))
        target.mkdir(mode=0o700)
        (target / accounts.INSTALL_MARKER).touch(mode=0o600)
        sentinel = target / "partial-fixture"
        sentinel.touch()
        for missing, scenario, expected in (
            ((), "present", True),
            (("unzip",), "installed", True),
            (("gpg",), "installed", True),
            (("unzip", "gpg"), "installed", True),
            (("gpg",), "cancel", None),
            (("gpg",), "no sudo", False),
            (("gpg",), "no apt", False),
            (("gpg",), "apt failure", False),
            (("gpg",), "unsupported", False),
            (("gpg",), "still missing", False),
        ):
            with self.subTest(missing=missing, scenario=scenario):
                available = {"sudo", "apt-get", "unzip", "gpg"} - set(missing)
                if scenario in {"no sudo", "no apt"}:
                    available.remove("sudo" if scenario == "no sudo" else "apt-get")
                self.ui.confirm.reset_mock()
                self.ui.confirm.side_effect = [True, scenario != "cancel"]

                def apt(command):
                    self.assertTrue(sentinel.exists())
                    self.assertEqual(command, ["sudo", "apt-get", "install", *missing])
                    if scenario == "installed":
                        available.update(missing)
                    return 1 if scenario == "apt failure" else 0

                with (patch.object(shutil, "which", side_effect=lambda binary: binary if binary in available else None),
                      patch.object(setup, "ubuntu", return_value=scenario != "unsupported"),
                      patch.object(setup, "execute", side_effect=apt) as launch,
                      patch.object(accounts, "download", side_effect=OSError("fixture stops before download")) as download,
                      patch.object(accounts.subprocess, "run") as installer):
                    if expected is True:
                        with self.assertRaisesRegex(OSError, "fixture stops before download"):
                            accounts.install_cloud("aws", setup, self.ui)
                        download.assert_called_once()
                        self.assertFalse(target.exists())
                        target.mkdir(mode=0o700)
                        (target / accounts.INSTALL_MARKER).touch(mode=0o600)
                        sentinel.touch()
                    else:
                        self.assertIs(accounts.install_cloud("aws", setup, self.ui), expected)
                        download.assert_not_called()
                        self.assertTrue(sentinel.exists())
                    installer.assert_not_called()
                self.assertEqual(launch.call_count, int(scenario in {"installed", "apt failure", "still missing"}))
                if launch.called or scenario == "cancel":
                    self.assertIn("sudo se usa solo para estos paquetes", self.ui.confirm.call_args.args[1][1])

    def test_aws_tui_reuses_compatible_cli_and_offers_install_for_v1_or_retry(self):
        admin = tui.Administration(selector, setup, ui=self.ui)
        target = setup.provider_directory() / "aws"
        target.mkdir(mode=0o700, parents=True)
        (target / accounts.INSTALL_MARKER).touch(mode=0o600)
        for status, path, install in (
            ("AWS CLI v1", "/fixture/bin/aws", True),
            ("Ausente", None, True),
            ("Instalado", str(target / "bin/aws"), True),
            ("Instalado", "/fixture/bin/aws", False),
        ):
            with self.subTest(status=status, path=path):
                self.ui.menu.side_effect = ["configure", "back"]
                with (patch.object(setup, "native_detect", return_value=status),
                      patch.object(shutil, "which", return_value=path),
                      patch.object(accounts, "install_cloud", return_value=None) as install_cloud,
                      patch.object(accounts.Profiles, "configure", return_value=True) as configure):
                    admin.account_menu(accounts, "aws")
                self.assertEqual(install_cloud.call_count, int(install))
                self.assertEqual(configure.call_count, int(not install))

    def test_cloud_install_recovers_after_sigterm_with_official_command_fixtures(self):
        self.ui.confirm.return_value = True
        for key, tool in (("aws", "aws"), ("oci", "oci"), ("gcloud", "gcloud")):
            with self.subTest(key=key):
                target = setup.provider_directory() / key

                # Stop a real child after the installer entered its first
                # download or venv step. No real binaries or network are used.
                script = """
import sys, time
from unittest.mock import Mock, patch
from test_account_profiles import accounts, setup
def pause(*args, **kwargs):
    print("started", flush=True)
    time.sleep(60)
with (patch.object(accounts, "download", side_effect=pause),
      patch.object(accounts.subprocess, "run", side_effect=pause),
      patch.object(setup, "prepare_aws_install", return_value=True)):
    accounts.install_cloud(sys.argv[1], setup, Mock())
"""
                with subprocess.Popen([sys.executable, "-B", "-c", script, key], cwd=ROOT,
                                      env={**os.environ, "HOME": str(self.home), "PYTHONPATH": "tests"},
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as attempt:
                    try:
                        self.assertTrue(select.select([attempt.stdout], [], [], 8)[0])
                        self.assertEqual(attempt.stdout.readline().strip(), "started")
                        attempt.terminate()
                        self.assertEqual(attempt.wait(timeout=8), -signal.SIGTERM)
                    finally:
                        if attempt.poll() is None:
                            attempt.kill()
                            attempt.wait()
                if key == "gcloud":
                    self.assertFalse(target.exists())
                else:
                    self.assertTrue((target / accounts.INSTALL_MARKER).is_file())

                def fake_download(url, location):
                    self.assertTrue(url.startswith(("https://awscli.amazonaws.com/", "https://dl.google.com/")))
                    location.write_bytes(b"cloud-archive-fixture")

                def fake_run(command, **kwargs):
                    executable = Path(command[0])
                    self.assertNotIn("sudo", command)
                    if command[-1] == "--version":
                        self.assertEqual(executable, target / "bin" / tool if key != "gcloud"
                                         else executable.parents[2] / "google-cloud-sdk/bin/gcloud")
                        if key == "aws":
                            self.assertTrue(executable.is_symlink())
                            return result(output=executable.read_text())
                        return result(output="fixture version")
                    if key == "oci" and command[1:3] == ["-m", "venv"]:
                        (target / "bin").mkdir()
                        for name in ("python", "python3", "pip"):
                            binary = target / "bin" / name
                            binary.write_text("#!/bin/sh\nexit 99\n")
                            binary.chmod(0o700)
                    elif key == "gcloud":
                        self.assertEqual(command[:2], ["tar", "-xzf"])
                        (Path(command[-1]) / "google-cloud-sdk").mkdir()
                    elif key == "aws":
                        self.assertEqual(kwargs["env"]["XDG_BIN_HOME"], str(target / "bin"))
                        binary = target / "aws-cli/v2/current/aws"
                        binary.parent.mkdir(parents=True)
                        binary.write_text("aws-cli/2.0.0")
                        (target / "bin").mkdir()
                        (target / "bin/aws").symlink_to(binary)
                    else:
                        self.assertEqual(command[-2:], ["install", "oci-cli==3.97.1"])
                        binary = target / "bin/oci"
                        binary.write_text(f"#!{target / 'bin/python'}\n")
                        binary.chmod(0o700)
                    return result()

                digest = accounts.hashlib.sha256(b"cloud-archive-fixture").hexdigest()
                with patch.object(accounts, "download", side_effect=fake_download), \
                        patch.object(accounts.subprocess, "run", side_effect=fake_run), \
                        patch.object(setup, "prepare_aws_install", return_value=True), \
                        patch.object(accounts.platform, "machine", return_value="x86_64"), \
                        patch.dict(accounts.GCLOUD_ARCHIVE, x86_64=("x86_64", digest)):
                    self.assertTrue(accounts.install_cloud(key, setup, self.ui))
                    self.assertFalse(accounts.install_cloud(key, setup, self.ui))
                self.assertTrue(target.is_dir())
                if key == "oci":
                    self.assertEqual(list((target / "cli-bin").iterdir()), [target / "cli-bin/oci"])
                    self.assertEqual((target / "cli-bin/oci").resolve(), target / "bin/oci")
                    self.assertFalse((target / accounts.INSTALL_MARKER).exists())
                    native = self.home / "native-bin"
                    native.mkdir()
                    for name in ("python", "python3", "pip"):
                        executable = native / name
                        executable.write_text("#!/bin/sh\nexit 0\n")
                        executable.chmod(0o700)
                    with patch.dict(os.environ, {"HOME": str(self.home), "PATH": f"{native}:/usr/bin:/bin"}, clear=True):
                        resolved = subprocess.check_output(
                            ["bash", "-c", 'source "$1/tools/native-path.sh" "$1" "$2"; command -v oci python python3 pip',
                             "fixture", str(ROOT), str(native)], text=True).splitlines()
                        expected = [str(target / "cli-bin/oci"), *[str(native / name) for name in ("python", "python3", "pip")]]
                        self.assertEqual(resolved, expected)
                        setup.activate_native_paths(ROOT)
                        self.assertEqual([shutil.which(name) for name in ("oci", "python", "python3", "pip")], expected)

    def test_cloud_installer_failure_and_cancellation_use_private_destinations(self):
        external = setup.provider_directory() / "aws"
        self.assertTrue(setup.owned_directory(external.parent, create=True, private=True))
        external.mkdir(mode=0o700)
        (external / "owner-data").write_text("keep")
        self.assertFalse(accounts.install_cloud("aws", setup, self.ui))
        self.assertEqual((external / "owner-data").read_text(), "keep")
        for key in ("oci", "gcloud"):
            with self.subTest(key=key):
                with patch.object(accounts, "download", side_effect=OSError), \
                        patch.object(accounts.subprocess, "run", side_effect=OSError):
                    with self.assertRaises(OSError):
                        accounts.install_cloud(key, setup, self.ui)
                self.assertFalse((setup.provider_directory() / key).exists())
        self.ui.confirm.return_value = False
        with patch.object(accounts, "download") as download:
            self.assertIsNone(accounts.install_cloud("oci", setup, self.ui))
            download.assert_not_called()


if __name__ == "__main__":
    unittest.main()
