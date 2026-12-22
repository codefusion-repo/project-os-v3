"""Universal Auth accounts, scoped exports and isolated consumers."""
from concurrent.futures import ThreadPoolExecutor
import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from test_administration import RecordingUI, selector, setup, tui


def credentials(name):
    return dict(zip(setup.INFISICAL_MACHINE_KEYS,
                    (f"https://{name}.invalid", "id-" + name, "fixture-" + name)))


def export_row(value):
    return {"key": "SAMPLE", "value": value, "secretValueHidden": False}


class Infisical(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {"HOME": str(self.home), "PATH": "/usr/bin:/bin",
                                                 "INFISICAL_TOKEN": "ambient"}, clear=True))
        self.stdout = self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.stderr = self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.login = self.enterContext(patch.object(setup, "infisical_json",
                                                    return_value={"accessToken": "fixture-ephemeral"}))
        self.enterContext(patch.object(setup, "credential_cli", return_value=("/fixture/cli", "/bin")))
        setup.save_infisical_machine(credentials("one"))
        self.ui = RecordingUI()
        self.admin = tui.Administration(selector, setup, ui=self.ui)

    def menu(self, choices, entries=()):
        self.ui.menu = Mock(side_effect=[*choices, "back"])
        self.ui.entry = Mock(side_effect=entries)
        with patch.object(setup, "native_detect", return_value="Instalado"):
            self.admin.native("Infisical")

    def test_menu_selects_one_method_and_one_destination(self):
        self.menu(["add", "https://eu.infisical.com"], ["team", "id-two", "fixture-two"])
        self.assertEqual(setup.infisical_machine_path("team").stat().st_mode & 0o777, 0o600)
        self.assertTrue(all(call.kwargs["secret"] for call in self.ui.entry.call_args_list[1:]))
        with (patch.object(setup, "infisical_user_status", return_value="verified") as user,
              patch.object(setup, "bounded_export", return_value=json.dumps([export_row("private")])) as export):
            self.menu(["account:user", "verify", "account:team", "target"], ["project", "stage", "/api"])
            user.assert_called_once()
            rows, human, _, machine = [call.args[1] for call in self.ui.menu.call_args_list[:4]]
            self.assertEqual([key for key, _ in rows], ["account:user", "account:default", "account:team",
                                                        "add", "versions", "back"])
            self.assertNotIn("target", dict(human))
            self.assertIn("target", dict(machine))
            self.assertIn("Lectura verificada", str(self.ui.shown))
            self.assertEqual(self.login.call_args.kwargs["payload"]["clientId"], "id-two")
            argv = export.call_args.args[0]
            self.assertEqual(argv[argv.index("--projectId"):][:6],
                             ["--projectId", "project", "--env", "stage", "--path", "/api"])
            self.menu(["account:team", "target"], ["project", ""])
            export.assert_called_once()
        self.assertNotIn("private", str(self.ui.shown))
        self.assertNotIn("fixture-two", str(self.ui.confirmations))

    def test_replacement_warns_and_preserves_other_accounts(self):
        setup.save_infisical_machine(credentials("two"), "team")
        self.ui.consented = False
        self.menu(["account:default", "repair", "https://eu.infisical.com"], ["rotated", "fixture-new"])
        self.assertIn("Netlify", str(self.ui.confirmations))
        self.login.assert_not_called()
        self.ui.consented = True
        self.login.side_effect = ValueError("INFISICAL_HTTP_403")
        self.menu(["account:default", "repair", "https://eu.infisical.com"], ["rotated", "fixture-new"])
        self.assertEqual(setup.read_infisical_machine(), credentials("one"))
        self.login.side_effect = None
        self.menu(["account:default", "repair", "https://eu.infisical.com"], ["rotated", "fixture-new"])
        self.assertEqual(setup.read_infisical_machine()["INFISICAL_UNIVERSAL_AUTH_CLIENT_ID"], "rotated")
        self.ui.confirmations.clear()
        self.menu(["account:default", "disconnect"])
        self.assertIn("Netlify", str(self.ui.confirmations))
        self.assertFalse(setup.infisical_machine_path().exists())
        self.assertEqual(setup.read_infisical_machine("team"), credentials("two"))
        self.login.reset_mock()
        with self.assertRaisesRegex(ValueError, "UNCONFIGURED"):
            setup.netlify_secret({"project_id": "11111111-2222-3333-4444-555555555555", "environment": "dev"})
        self.login.assert_not_called()
        self.assertEqual(setup.infisical_command(["--verify", "machine"]), 0)
        self.assertEqual(self.login.call_args.args[0], "https://two.invalid")

    def test_invalid_duplicate_or_unsafe_account_cannot_replace_original(self):
        for alias in ("../test", "user", "default", "DEFAULT"):
            self.menu(["add"], [alias])
        self.login.assert_not_called()
        self.assertEqual(setup.read_infisical_machine(), credentials("one"))
        setup.infisical_machine_path("team").symlink_to(setup.infisical_machine_path())
        self.assertFalse(setup.disconnect_infisical_machine(self.ui, "team"))
        self.assertFalse(setup.configure_infisical_machine(self.ui, "team"))
        self.assertEqual(setup.read_infisical_machine(), credentials("one"))

    def test_ambiguous_or_unknown_machine_never_uses_another_login(self):
        setup.save_infisical_machine(credentials("two"), "team")
        with patch.object(setup, "read_infisical_machine", side_effect=AssertionError):
            self.assertEqual(setup.infisical_command(["--accounts"]), 0)
            self.assertEqual(json.loads(self.stdout.getvalue()), {"accounts": ["default", "team"]})
            inventory = setup.integration_inventory(self.home, which=lambda tool: None)
            machine = inventory["integrations"]["Infisical"]["authentication"][0]
            self.assertIn("--account NOMBRE", machine["verify_target"])
            self.assertNotIn("team", json.dumps(machine))
        verify = ["--verify", "machine"]
        with patch.object(setup, "probe") as user:
            for args in (verify, ["--account", "missing", *verify], ["--account", "../bad", *verify],
                         ["--account", "team", "--verify", "user"],
                         ["--account", "team", *verify, "--projectId=p", "--env=a", "--env=b"],
                         ["--account", "team", *verify, "--projectId=p", "--env=a", "--path=/../"]):
                self.assertNotEqual(setup.infisical_command(args), 0)
            self.login.assert_not_called()
            self.login.side_effect = ValueError("INFISICAL_HTTP_401")
            self.assertEqual(setup.infisical_command(["--account", "team", *verify]), 1)
            self.login.assert_called_once()
            user.assert_not_called()

    def test_export_failure_blocks_resource_check_and_consumer(self):
        target = ["--projectId=p", "--env=dev", "--path=/private"]
        row = export_row("fixture-value")
        with (patch.object(setup, "bounded_export") as export, patch.object(setup.subprocess, "run") as run):
            for data in ([], [row, row], [{}], [dict(row, secretValueHidden=True)],
                         [export_row("<hidden-by-infisical>")], [dict(row, key="HOME")], "denied"):
                export.return_value = json.dumps(data)
                self.assertEqual(setup.infisical_command(["--verify", "machine", *target]), 1)
                self.assertEqual(setup.infisical_command(["--machine", "run", *target, "--", "consumer"]), 1)
            run.assert_not_called()
        for line in self.stdout.getvalue().splitlines():
            report = json.loads(line)
            self.assertEqual((report["state"], report["scope"]), ("unconfirmed", "resource"))
        for private in ("fixture", "private", "invalid", "denied"):
            self.assertNotIn(private, self.stdout.getvalue() + self.stderr.getvalue())

    def test_stale_confirmation_cannot_overwrite_a_concurrent_rotation(self):
        def rotate(*args):
            setup.save_infisical_machine(credentials("new"), before=setup.infisical_snapshot("default"))
            return True

        self.ui.confirm = rotate
        self.menu(["account:default", "repair", "https://eu.infisical.com"], ["older", "fixture-old"])
        self.assertEqual(setup.read_infisical_machine(), credentials("new"))
        self.assertIn("Guardado sin confirmar", str(self.ui.shown))

    def test_concurrent_jobs_keep_their_export_during_disconnect(self):
        setup.save_infisical_machine(credentials("two"), "team")
        barrier = threading.Barrier(3, timeout=10)
        resume = threading.Event()
        homes = set()

        def login(domain, endpoint, *, payload):
            name = payload["clientId"].removeprefix("id-")
            self.assertEqual(domain, f"https://{name}.invalid")
            self.assertEqual(payload["clientSecret"], "fixture-" + name)
            return {"accessToken": "ephemeral-" + name}

        def export(argv, *, env, cwd):
            name = env["INFISICAL_TOKEN"].removeprefix("ephemeral-")
            self.assertEqual(env["HOME"], cwd)
            self.assertEqual(env["INFISICAL_DOMAIN"], f"https://{name}.invalid")
            for option, expected in (("--env", name), ("--path", "/" + name), ("--projectId", "p-" + name)):
                self.assertEqual(argv[argv.index(option) + 1], expected)
            homes.add(cwd)
            barrier.wait()
            self.assertTrue(resume.wait(10))
            return json.dumps([export_row("private-" + name)])

        def job(alias, name):
            child = ("import os, sys\n"
                     "assert os.environ['SAMPLE'] == 'private-' + sys.argv[1]\n"
                     "assert not any(k.startswith('INFISICAL_') for k in os.environ)\n")
            return setup.infisical_command(["--account", alias, "--machine", "run", "--projectId", "p-" + name,
                                            "--env", name, "--path", "/" + name, "--", sys.executable,
                                            "-I", "-B", "-c", child, name])

        self.login.side_effect = login
        with patch.object(setup, "bounded_export", side_effect=export), ThreadPoolExecutor(2) as pool:
            jobs = [pool.submit(job, "default", "one"), pool.submit(job, "team", "two")]
            try:
                barrier.wait()
                self.menu(["account:team", "disconnect"])
                self.assertEqual(setup.infisical_accounts(), ["default"])
            finally:
                resume.set()
            self.assertEqual([future.result() for future in jobs], [0, 0])
        self.assertEqual(len(homes), 2)
        self.assertFalse(any(Path(home).exists() for home in homes))
        self.assertEqual(os.environ["INFISICAL_TOKEN"], "ambient")
        self.assertNotIn("private-", self.stdout.getvalue())
