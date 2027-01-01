import asyncio
import contextlib
from concurrent.futures import ThreadPoolExecutor
from email.message import Message
import io
import importlib.util
import json
import os
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.response import addinfourl

from test_select import selector

ROOT = Path(__file__).resolve().parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "tools" / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


setup = load("provider_setup")
tui = load("administration_tui")
local = selector.project_local


def write_netlify_fixture(reference):
    path = setup.netlify_reference_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch(mode=0o600)
    path.write_text(json.dumps(reference))


class RecordingUI:
    def __init__(self, consent=True):
        self.consented = consent
        self.shown = []
        self.progress_events = []
        self.confirmations = []

    def clear(self):
        pass

    def progress(self, label):
        self.progress_events.append(label)

    def show(self, title, lines):
        self.shown.append((title, lines))

    def confirm(self, *args):
        self.confirmations.append(args)
        return self.consented


class Providers(unittest.TestCase):
    def test_infisical_https_uses_direct_system_trust_and_rejects_redirects(self):
        domain = "https://infisical.example.invalid"
        endpoint = "/api/v1/auth/universal-auth/login"
        payload = {"clientId": "fixture-client", "clientSecret": "fixture-secret"}
        redirects = False
        requests = []

        def https_open(handler, request):
            self.assertFalse(request.has_proxy())
            self.assertEqual(handler._context.verify_mode, ssl.CERT_REQUIRED)
            self.assertTrue(handler._context.check_hostname)
            self.assertTrue(handler._context.get_ca_certs())
            self.assertEqual(request.full_url, domain + endpoint)
            self.assertTrue(request.get_header("User-agent", "").startswith("Luchtar/"))
            self.assertEqual(json.loads(request.data), payload)
            requests.append(request.full_url)
            headers = Message()
            if redirects:
                headers["Location"] = "https://other.example.invalid/"
            response = addinfourl(io.BytesIO(b'{"accessToken":"fixture-access"}'),
                                  headers, request.full_url, 302 if redirects else 200)
            response.msg = "fixture response"
            return response

        overrides = {"https_proxy": "http://proxy.example.invalid:8080",
                     "SSL_CERT_FILE": "/nonexistent-fixture-file.pem",
                     "SSL_CERT_DIR": "/nonexistent-fixture-ca-dir"}
        with (patch.dict(os.environ, overrides),
              patch.object(setup.urllib.request, "getproxies", side_effect=AssertionError("inherited proxy")),
              patch.object(setup.urllib.request.HTTPSHandler, "https_open", https_open)):
            result = setup.infisical_json(domain, endpoint, payload=payload)
            self.assertEqual(result, {"accessToken": "fixture-access"})
            redirects = True
            with self.assertRaisesRegex(ValueError, "^INFISICAL_HTTP_302$"):
                setup.infisical_json(domain, endpoint, payload=payload)
            self.assertEqual({key: os.environ[key] for key in overrides}, overrides)
        self.assertEqual(requests, [domain + endpoint] * 2)

    @unittest.skipUnless(Path("/").stat().st_uid == 0, "Requires native root-owned directory chain")
    def test_drive_import_directory_rejects_unsafe_ancestors(self):
        with tempfile.TemporaryDirectory() as path:
            home = Path(path)
            destination = setup.drive_import_directory(home)
            self.assertEqual(destination, home / ".config/project-os/drive")
            self.assertEqual(destination.stat().st_mode & 0o777, 0o700)
            self.assertEqual(setup.drive_import_directory(home), destination)
            (home / ".config").chmod(0o777)
            with self.assertRaises(PermissionError):
                setup.drive_import_directory(home)
            (home / ".config").chmod(0o700)
            (home / ".config/.git").mkdir()
            with self.assertRaises(PermissionError):
                setup.drive_import_directory(home)

    def test_existing_sessions_are_reused_in_common_flow(self):
        for name in ("GitHub CLI", "Codex", "Infisical"):
            provider = setup.NATIVE[name]
            ui = RecordingUI()
            account = "browser:personal" if name == "Infisical" else None
            with (self.subTest(name=name), patch.object(setup, "prepare_native_gh", return_value=True),
                  patch.object(setup, "prepare_codex", return_value=True),
                  patch.object(setup, "github_https_ready", return_value=True)):
                setup.native_setup(name, provider, ui, root=ROOT, which=lambda _: "/usr/bin/tool", account=account,
                    run=lambda args: (0, json.dumps({"sessions": [{"principalType": "user", "profile": "personal",
                        "status": "authenticated", "verification": {"state": "verified"}}]})
                        if "--json" in args else "sensitive vendor output"),
                    launch=lambda _: self.fail("A working session must not be replaced."))
                self.assertIn("Autenticación verificada", str(ui.shown))
                self.assertNotIn("sensitive vendor output", str(ui.shown))

    def test_web_cli_catalog_resolves_requirements_from_registry(self):
        for name, tool, package in (("Cloudflare", "wrangler", "wrangler"),
                                    ("Netlify", "netlify", "netlify-cli"),
                                    ("Firebase", "firebase", "firebase-tools")):
            provider = setup.NATIVE[name]
            with self.subTest(name=name):
                self.assertEqual((provider["tool"], provider["package"]), (tool, package))
                self.assertEqual(setup.native_detect(provider, which=lambda _: None), "Ausente")
                if name == "Cloudflare":
                    self.assertFalse({"login", "logout", "verify"} & provider.keys())
                else:
                    self.assertEqual(provider["verify"], {
                        "Netlify": ("netlify", "api", "getCurrentUser"),
                        "Firebase": ("firebase", "projects:list", "--non-interactive"),
                    }[name])
                    self.assertFalse(setup.native_verify(name, provider, RecordingUI(), root=ROOT,
                                                         run=lambda _: (1, "private output")))
        for tool, override in (("netlify", "NETLIFY_AUTH_TOKEN"), ("firebase", "FIREBASE_TOKEN"),
                               ("codex", "CODEX_API_KEY"), ("supabase", "SUPABASE_ACCESS_TOKEN"),
                               ("vercel", "VERCEL_TOKEN")):
            with patch.dict(os.environ, {override: "fixture", "PATH": "/fixture"}):
                environment = setup.native_environment([tool, "--version"])
                self.assertNotIn(override, environment)
                self.assertEqual(environment["PATH"], "/fixture")

    def test_netlify_infisical_reference_and_child_only_access(self):
        reference = {"project_id": "11111111-2222-3333-4444-555555555555", "environment": "dev"}
        with tempfile.TemporaryDirectory() as directory, patch.object(Path, "home", return_value=Path(directory)):
            managed = setup.provider_directory()
            netlify = managed / "npm/bin/netlify"
            self.assertTrue(setup.owned_directory(managed, create=True, private=True))
            netlify.parent.mkdir(parents=True)
            netlify.write_text("#!/bin/sh\n")
            netlify.chmod(0o700)
            write_netlify_fixture(reference)
            self.assertEqual(setup.read_netlify_reference(), reference)
            self.assertEqual(setup.netlify_reference_path().stat().st_mode & 0o777, 0o600)
            self.assertNotIn("token", setup.netlify_reference_path().read_text().lower())
            with patch.object(setup, "netlify_secret", return_value="fixture-pat"), \
                    patch.object(setup.subprocess, "run", return_value=Mock(returncode=0, stdout='{"id":"fixture"}')) as run, \
                    patch.dict(os.environ, {"NETLIFY_AUTH_TOKEN": "ambient", "INFISICAL_TOKEN": "machine",
                                           "PATH": directory, "NODE_OPTIONS": "fixture",
                                           "NETLIFY_API_URL": "https://untrusted.invalid"}):
                self.assertEqual(setup.netlify_command([], verify=True), 0)
                args, kwargs = run.call_args
                self.assertEqual(args[0], [str(netlify), "api", "getCurrentUser"])
                self.assertEqual(kwargs["env"]["NETLIFY_AUTH_TOKEN"], "fixture-pat")
                self.assertNotIn("INFISICAL_TOKEN", kwargs["env"])
                self.assertNotIn("NETLIFY_API_URL", kwargs["env"])
                self.assertNotIn("NODE_OPTIONS", kwargs["env"])
                self.assertNotIn(directory, kwargs["env"]["PATH"].split(os.pathsep))
                self.assertEqual(os.environ["PATH"], directory)
                self.assertEqual(os.environ["NETLIFY_AUTH_TOKEN"], "ambient")
                self.assertNotIn("fixture-pat", str(args))
                self.assertEqual(setup.netlify_command(["api", "listSites"]), 0)
                self.assertEqual(run.call_args.args[0], [str(netlify), "api", "listSites"])
            with patch.object(setup, "netlify_secret", side_effect=ValueError("unavailable")) as secret, \
                    patch.object(setup.subprocess, "run") as run:
                self.assertEqual(setup.netlify_command([], verify=True), 1)
                secret.assert_called_once_with(reference)
                run.assert_not_called()
            project_cli = Path(directory) / "netlify"
            project_cli.write_text("#!/bin/sh\n")
            project_cli.chmod(0o700)
            netlify.write_text("#!/usr/bin/env node\n")
            with (patch.object(setup.shutil, "which", return_value=str(project_cli)) as which,
                  patch.object(setup, "netlify_secret") as secret,
                  patch.object(setup.subprocess, "run") as run):
                self.assertEqual(setup.netlify_command([], verify=True), 1)
                which.side_effect = [str(netlify), str(project_cli)]
                self.assertEqual(setup.netlify_command(["api", "listSites"]), 1)
                secret.assert_not_called()
                run.assert_not_called()
            self.assertTrue(setup.disconnect_netlify_reference(RecordingUI()))
            self.assertIsNone(setup.read_netlify_reference())

    def test_netlify_infisical_missing_hidden_or_denied_never_verifies(self):
        reference = {"project_id": "11111111-2222-3333-4444-555555555555", "environment": "dev"}
        machine = dict(zip(setup.INFISICAL_MACHINE_KEYS, ("https://example.invalid", "fixture-id", "fixture-secret")))
        with (patch.object(setup, "read_infisical_machine", return_value=machine),
              patch.object(setup, "credential_cli", return_value=("/fixture/netlify", "/usr/bin:/bin"))):
            for secret in ({}, {"secretKey": "NETLIFY_AUTH_TOKEN", "secretValue": ""},
                           {"secretKey": "NETLIFY_AUTH_TOKEN", "secretValue": "<hidden-by-infisical>"},
                           {"secretKey": "NETLIFY_AUTH_TOKEN", "secretValue": "fixture", "secretValueHidden": True}):
                with patch.object(setup, "infisical_json", side_effect=[{"accessToken": "fixture-access"}, {"secret": secret}]):
                    with self.assertRaises(ValueError):
                        setup.netlify_secret(reference)
            with patch.object(setup, "infisical_json", side_effect=ValueError("INFISICAL_HTTP_403")):
                self.assertEqual(setup.netlify_command([], reference=reference, verify=True), 1)
        with patch.object(setup, "credential_cli", return_value=("/fixture/netlify", "/usr/bin:/bin")), \
                patch.object(setup, "netlify_secret", return_value="fixture"), \
                patch.object(setup.subprocess, "run", return_value=Mock(returncode=0, stdout="{}")):
            self.assertEqual(setup.netlify_command([], reference=reference, verify=True), 1)

    def test_netlify_retire_existing_reference_and_preserve_external_target(self):
        reference = {"project_id": "11111111-2222-3333-4444-555555555555", "environment": "dev"}
        with tempfile.TemporaryDirectory() as directory, patch.object(Path, "home", return_value=Path(directory)):
            write_netlify_fixture(reference)
            path = setup.netlify_reference_path()
            path.write_text("{")
            with self.assertRaises(ValueError):
                setup.read_netlify_reference()
            self.assertTrue(setup.disconnect_netlify_reference(RecordingUI()))
            self.assertFalse(path.exists())
            write_netlify_fixture(reference)
            path.unlink()
            target = Path(directory) / "unrelated"
            target.write_text("fixture")
            path.symlink_to(target)
            self.assertFalse(setup.disconnect_netlify_reference(RecordingUI()))
            self.assertTrue(path.is_symlink())
            self.assertEqual(target.read_text(), "fixture")

    def test_netlify_tui_verifies_only_at_operator_request(self):
        ui = Mock()
        ui.menu.side_effect = ["verify", "back"]
        admin = tui.Administration(selector, setup, ui=ui)
        with patch.object(setup, "native_detect", return_value="Instalado"), \
                patch.object(setup, "netlify_status", return_value="Identidad verificada") as verify:
            admin.netlify_pat()
        verify.assert_called_once_with()
        ui.command_result.assert_called_once_with("PAT en Infisical", ["Identidad verificada"])
        self.assertEqual([key for key, _ in ui.menu.call_args.args[1]],
                         ["verify", "repair", "disconnect", "back"])

    def test_netlify_reconnect_uses_native_oauth_and_keeps_pat_separate(self):
        ui = RecordingUI()
        run = Mock(return_value=(0, '{"id":"fixture", "email":"fixture@example.invalid"}'))
        launch = Mock(return_value=0)
        provider = setup.NATIVE["Netlify"]
        with (patch.object(setup, "prepare_native_tool", return_value=True),
              patch.object(setup, "netlify_secret", side_effect=AssertionError("PAT not consulted"))):
            self.assertTrue(setup.native_setup("Netlify", provider, ui, root=ROOT, run=run, launch=launch))
            launch.assert_not_called()
            self.assertTrue(setup.native_setup("Netlify", provider, ui, root=ROOT,
                                              run=run, launch=launch, edit=True))
        launch.assert_called_once_with(["netlify", "login", "--new"])
        self.assertNotIn("fixture@example.invalid", str(ui.shown))

    def test_netlify_tui_probes_selected_oauth_outside_the_project(self):
        ui = Mock()
        ui.menu.side_effect = ["account:one", "verify", "back"]
        admin = tui.Administration(selector, setup, ui=ui)
        with (patch.object(setup, "native_detect", return_value="Instalado"),
              patch.object(setup, "netlify_accounts", return_value={"one": "OAuth · one"}),
              patch.object(setup, "netlify_oauth") as action):
            admin.native("Netlify")
        action.assert_called_once_with(ui, "verify", "one")

    def test_netlify_status_requires_real_verification(self):
        reference = {"project_id": "11111111-2222-3333-4444-555555555555", "environment": "dev"}
        with patch.object(setup, "read_netlify_reference", return_value=reference), \
                patch.object(setup, "native_session_state", side_effect=AssertionError("External sessions are not managed")), \
                patch.object(setup, "netlify_command", side_effect=[0, 1]):
            self.assertEqual(setup.netlify_status(), "Identidad verificada")
            self.assertEqual(setup.netlify_status(), "No verificado")
        with patch.object(setup, "read_netlify_reference", return_value=None), \
                patch.object(setup, "netlify_command") as command:
            self.assertEqual(setup.netlify_status(), "Sin configurar")
        command.assert_not_called()

    def test_netlify_repair_reconnects_only_machine_identity_for_existing_reference(self):
        ui = Mock()
        ui.confirm.return_value = True
        reference = {"project_id": "11111111-2222-3333-4444-555555555555", "environment": "dev"}
        with patch.object(setup, "read_netlify_reference", side_effect=[None, reference]), \
                patch.object(setup, "prepare_native_tool", return_value=True) as prepare, \
                patch.object(setup, "configure_infisical_machine", return_value="machine") as configure, \
                patch.object(setup, "netlify_command") as command:
            self.assertFalse(setup.repair_netlify_reference(ui, root=ROOT))
            prepare.assert_not_called()
            self.assertTrue(setup.repair_netlify_reference(ui, root=ROOT))
            prepare.assert_not_called()
        configure.assert_called_once_with(ui, "default")
        command.assert_not_called()

    def test_netlify_retirement_returns_to_native_menu_without_a_remote_query(self):
        ui = Mock()
        ui.confirm.return_value = True
        ui.menu.side_effect = ["pat", "disconnect", "back"]
        admin = tui.Administration(selector, setup, ui=ui)
        with tempfile.TemporaryDirectory() as directory, patch.object(Path, "home", return_value=Path(directory)), \
                patch.object(setup, "native_detect", return_value="Instalado"), \
                patch.object(setup, "netlify_status") as verify:
            write_netlify_fixture({"project_id": "11111111-2222-3333-4444-555555555555", "environment": "dev"})
            admin.native("Netlify")
            self.assertIsNone(setup.read_netlify_reference())
        verify.assert_not_called()
        self.assertIn("pat", dict(ui.menu.call_args_list[0].args[1]))
        self.assertNotIn("pat", dict(ui.menu.call_args_list[-1].args[1]))

    def test_reused_github_session_repairs_only_https_helper_with_consent(self):
        provider = setup.NATIVE["GitHub CLI"]
        calls = []
        def run(args):
            if args[:3] == ["gh", "config", "get"]:
                return 0, "https"
            if args[:3] == ["git", "config", "--global"]:
                return 0, "other-helper\n"
            return 0, ""
        def launch(args):
            calls.append(args)
            return 0
        with patch.object(setup, "prepare_native_gh", return_value=True):
            self.assertFalse(setup.native_setup("GitHub CLI", provider, RecordingUI(False),
                root=ROOT, run=run, launch=launch, which=lambda _: "/usr/bin/gh"))
            self.assertEqual(calls, [])
            self.assertTrue(setup.native_setup("GitHub CLI", provider, RecordingUI(),
                root=ROOT, run=run, launch=launch, which=lambda _: "/usr/bin/gh"))
        self.assertEqual(calls, [["gh", "config", "set", "git_protocol", "https", "--host", "github.com"],
                                 ["gh", "auth", "setup-git", "--hostname", "github.com"]])
        self.assertTrue(setup.github_https_ready(
            lambda args: (0, "https" if args[0] == "gh" else "\n!/usr/bin/gh auth git-credential\n"),
            lambda _: "/usr/bin/gh"))

    def test_logout_needs_independent_session_evidence(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(Path, "home", return_value=Path(folder)):
            with patch.object(subprocess, "run", side_effect=[
                    subprocess.CompletedProcess([], 0, "", ""), subprocess.TimeoutExpired([], 10)]):
                self.assertFalse(setup.native_disconnect("Codex", setup.NATIVE["Codex"], RecordingUI(),
                                                        root=ROOT, launch=lambda args: 0))
            # Infisical requires an explicitly selected account and never launches a global logout.
            launch = Mock(return_value=0)
            self.assertFalse(setup.native_disconnect("Infisical", setup.NATIVE["Infisical"], RecordingUI(),
                                                    root=ROOT, launch=launch))
            launch.assert_not_called()

    def test_provider_removals_do_not_confirm_failed_directory_sync(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(Path, "home", return_value=Path(folder)):
            ui = RecordingUI()
            for name, path in (("Cloudflare", setup.cloudflare_token_path()),
                               ("Infisical", setup.infisical_machine_path()),
                               ("Netlify", setup.netlify_reference_path())):
                path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                path.touch(mode=0o600)
                with self.subTest(name=name), patch.object(os, "fsync", side_effect=OSError) as sync:
                    if name == "Netlify":
                        self.assertFalse(setup.disconnect_netlify_reference(ui))
                    else:
                        self.assertFalse(setup.native_disconnect(name, setup.NATIVE[name], ui, root=ROOT,
                                                                 account="default" if name == "Infisical" else None))
                    sync.assert_called_once()
                    self.assertFalse(path.exists())
            with patch.object(os, "fsync", wraps=os.fsync) as sync:
                self.assertTrue(setup.disconnect_netlify_reference(ui))
                sync.assert_called_once()
            with patch.object(os, "fsync", wraps=os.fsync) as sync:
                self.assertFalse(setup.native_disconnect("Cloudflare", setup.NATIVE["Cloudflare"], ui, root=ROOT))
                sync.assert_called_once()
            with patch.object(os, "fsync", wraps=os.fsync) as sync:
                self.assertTrue(setup.native_disconnect("Infisical", setup.NATIVE["Infisical"], ui,
                    root=ROOT, account="default", run=Mock(side_effect=AssertionError("unexpected user logout"))))
                sync.assert_called_once()

    def test_private_provider_publish_propagates_directory_sync_failure(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "fixture"
            with patch.object(os, "fsync", side_effect=[None, OSError("sync")]), self.assertRaises(OSError):
                setup.write_private_provider_file(path, lambda stream: stream.write("fixture"))
            self.assertEqual(path.read_text(), "fixture")

    def test_native_disconnect_requires_consent_and_supported_command(self):
        for name in ("GitHub CLI", "Codex", "Netlify"):
            provider = setup.NATIVE[name]
            launch = Mock(return_value=0)
            with (self.subTest(name=name), tempfile.TemporaryDirectory() as directory,
                  patch.object(Path, "home", return_value=Path(directory))):
                self.assertFalse(setup.native_disconnect(name, provider, RecordingUI(False), root=ROOT,
                    run=lambda _: (0, ""), launch=launch))
                self.assertFalse(setup.native_disconnect(name, provider, RecordingUI(), root=ROOT,
                    run=lambda _: (1, ""), launch=launch))
                launch.assert_not_called()
                ui = RecordingUI()
                self.assertFalse(setup.native_disconnect(name, provider, ui, root=ROOT,
                    run=lambda args: (0 if args[-1] == "--help" else 1, ""), launch=launch))
                self.assertIn("inconclusa", str(ui.shown))
                launch.assert_called_once_with(list(provider["logout"]))
        self.assertNotIn("logout", setup.NATIVE["ADB"])

    def test_firebase_tui_selects_sessions_without_switching_default(self):
        first = "expired@example.invalid"
        second = "valid@example.invalid"
        added = "added@example.invalid"
        listing = ("login:list", "--non-interactive")
        verify_first = ("projects:list", "--non-interactive", "--account", first)
        verify_second = ("projects:list", "--non-interactive", "--account", second)
        verify_added = ("projects:list", "--non-interactive", "--account", added)
        login = ("login", "--no-localhost", "--interactive")
        add = ("login:add", "--no-localhost", "--interactive")
        logout = ("logout", second, "--interactive")
        row = "account:" + second
        cases = (
            ([first, second], [row, "verify"], True, [verify_second], [first, second], "confirmada."),
            ([first, second], ["account:" + first, "verify"], True, [verify_first], [first, second], "sin confirmar."),
            ([first, second], [row, "back"], True, [], [first, second], ""),
            ([first, second], [row, "repair"], True, [], [first, second], "login:add"),
            ([first, second], [row, "disconnect"], False, [], [first, second], ""),
            ([first, second], [row, "disconnect"], True, [logout], [first], "retirada."),
            ([first, second], ["add"], False, [], [first, second], ""),
            ([first, second], ["add"], True, [add, verify_added], [first, second, added], "confirmada."),
            ([second], ["add"], True, [add, verify_added], [second, added], "confirmada."),
            ([second], ["verify"], True, [verify_second], [second], "confirmada."),
            ([second], ["disconnect"], True, [logout], [], "retirada."),
            ([], ["add"], True, [login, verify_added], [added], "confirmada."),
            ([], [], True, [], [], ""),
        )
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder)
            config = project / "firebase.json"
            config.write_text("{}")
            rc = project / ".firebaserc"
            rc.write_text('{"projects":{"default":"other-project"}}')
            adc = project / "adc.json"
            adc.write_text("synthetic SDK ADC")
            old_log = project / "firebase-debug.log"
            old_log.write_text("preserved")
            env = {"TMPDIR": folder, "FIREBASE_TOKEN": "fixture", "FIREBASE_API_URL": "fixture",
                   "GOOGLE_APPLICATION_CREDENTIALS": str(adc), "FIREBASE_DEBUG_PATH": str(old_log),
                   "FORCE_COLOR": "0"}
            for initial, choices, consent, expected, remaining, message in cases:
                with self.subTest(initial=initial, choices=choices, consent=consent):
                    accounts = initial.copy()
                    ui = RecordingUI(consent)
                    steps = iter([*choices, "back"])

                    def menu(title, options, **kwargs):
                        items = dict(options)
                        if title == "Firebase":
                            self.assertEqual(items.get("add"), "Agregar cuenta" if accounts else "Conectar cuenta")
                            if len(accounts) == 1:
                                self.assertIn(accounts[0], str(kwargs["descriptions"]))
                            rows = ["account:" + a for a in accounts] if len(accounts) > 1 else []
                            self.assertEqual([key for key in items if key.startswith("account:")], rows)
                            if rows:
                                self.assertIn("predeterminada", items[rows[0]])
                                for key, email in zip(rows, accounts):
                                    self.assertIn(email, items[key])
                            for action in ("verify", "repair", "disconnect"):
                                self.assertEqual(action in items, len(accounts) == 1)
                        else:
                            self.assertIn(choices[0].split(":", 1)[1], title)
                            self.assertEqual(set(items), {"verify", "repair", "disconnect", "back"})
                        choice = next(steps)
                        self.assertIn(choice, items)
                        return choice

                    ui.menu = Mock(side_effect=menu)
                    ui.command_result = ui.show
                    admin = tui.Administration(selector, setup, ui=ui)
                    admin.root = project
                    commands = []
                    paths = []

                    def firebase(args, *, cwd, env, **_):
                        tool, *flags = args
                        self.assertEqual(tool, "firebase")
                        path = Path(cwd)
                        paths.append(path)
                        self.assertFalse(path.is_relative_to(project))
                        self.assertFalse(any(key.startswith("FIREBASE_") for key in env))
                        self.assertNotIn("FORCE_COLOR", env)
                        self.assertEqual(env["NO_COLOR"], "1")
                        self.assertEqual(env["GOOGLE_APPLICATION_CREDENTIALS"], os.devnull)
                        command = tuple(flags)
                        commands.append(command)
                        if command == listing:
                            output = ('⚠  No authorized accounts, run "firebase login"\n' if not accounts else
                                      f"Logged in as {accounts[0]}\n" + "".join(f" - {a}\n" for a in accounts[1:]))
                            return subprocess.CompletedProcess(args, 0, stdout=output)
                        if command in (login, add):
                            accounts.append(added)
                        elif command == logout:
                            accounts.remove(second)
                        else:
                            self.assertIn(command, [verify_first, verify_second, verify_added])
                        return subprocess.CompletedProcess(args, int(command == verify_first),
                                                           stdout="private project output")

                    with (patch.dict(os.environ, env),
                          patch.object(setup, "native_detect", return_value="Instalado"),
                          patch.object(setup.subprocess, "run", side_effect=firebase)):
                        admin.native("Firebase")
                    self.assertEqual([command for command in commands if command != listing], expected)
                    self.assertEqual(accounts, remaining)
                    self.assertTrue(all(not path.exists() for path in paths))
                    self.assertEqual(ui.menu.call_count, len(choices) + 1)
                    self.assertIn(message, str(ui.shown))
                    self.assertNotIn("private project output", str(ui.shown))
                    if choices == [row, "repair"]:
                        self.assertIn(second, str(ui.shown))
                        self.assertNotIn(first, str(ui.shown))
            self.assertEqual(config.read_text(), "{}")
            self.assertEqual(rc.read_text(), '{"projects":{"default":"other-project"}}')
            self.assertEqual(adc.read_text(), "synthetic SDK ADC")
            self.assertEqual(old_log.read_text(), "preserved")

    def test_firebase_disappearing_selection_never_falls_back_to_remaining_account(self):
        first, second = "first@example.invalid", "second@example.invalid"
        for action in ("verify", "repair", "disconnect"):
            with self.subTest(action=action):
                ui = RecordingUI()
                ui.menu = Mock(side_effect=["account:" + second, action, "back"])
                ui.confirm = Mock(return_value=True)
                remaining = (0, "Logged in as " + first)
                with (patch.object(setup, "native_detect", return_value="Instalado"),
                      patch.object(setup, "prepare_native_tool", return_value=True),
                      patch.object(setup, "probe", side_effect=[
                          (0, f"Logged in as {first}\n - {second}"), remaining, remaining]) as probe,
                      patch.object(setup, "execute") as launch):
                    tui.Administration(selector, setup, ui=ui).native("Firebase")
                self.assertTrue(all(c.args[0] == ["firebase", "login:list", "--non-interactive"]
                                    for c in probe.call_args_list))
                self.assertIn("ya no está disponible", str(ui.shown))
                ui.confirm.assert_not_called()
                launch.assert_not_called()

    def test_firebase_failed_or_cancelled_native_actions_are_unconfirmed(self):
        account = "account@example.invalid"
        logged = (0, "Logged in as " + account)
        provider = setup.NATIVE["Firebase"]
        with patch.object(setup, "prepare_native_tool", return_value=True):
            launch = Mock(return_value=130)
            absent = (0, 'No authorized accounts, run "firebase login"')
            run = Mock(return_value=absent)
            self.assertFalse(setup.native_setup("Firebase", provider, RecordingUI(),
                                                 root=ROOT, run=run, launch=launch))
            run.assert_called_once_with(["firebase", "login:list", "--non-interactive"])
            unchanged = Mock(return_value=logged)
            ui = RecordingUI()
            self.assertFalse(setup.native_disconnect("Firebase", provider, ui, root=ROOT,
                                                      run=unchanged, launch=Mock(return_value=0)))
            self.assertIn("Retirada sin confirmar", str(ui.shown))
            with (patch.object(setup, "probe", return_value=(
                    0, f"Logged in as {account}\n - second@example.invalid")) as probe,
                  contextlib.redirect_stdout(io.StringIO()) as out):
                self.assertEqual(setup.integration_verify(ROOT, "Firebase"), 1)
                self.assertEqual(json.loads(out.getvalue())["state"], "account_required")
                self.assertNotIn(account, out.getvalue())
            probe.assert_called_once()
            self.assertEqual(probe.call_args.args[0], ["firebase", "login:list", "--non-interactive"])

    def test_firebase_job_project_checks_overlap_in_independent_checkouts(self):
        first, second = "expired@example.invalid", "valid@example.invalid"
        listing = ["firebase", "login:list", "--non-interactive"]
        barrier = threading.Barrier(2, timeout=5)
        job = threading.local()

        def probe(args, *, cwd, **kwargs):
            self.assertFalse((cwd / "firebase.json").exists())
            self.assertFalse((cwd / ".firebaserc").exists())
            if args == listing:
                return 0, f"Logged in as {first}\n - {second}"
            self.assertEqual(args, ["firebase", "projects:list", "--non-interactive", "--account", second,
                                    "--project", job.project, "--json"])
            self.assertEqual(kwargs["timeout"], 30)
            barrier.wait()
            return 0, json.dumps({"status": "success", "result": [
                {"projectId": "other-project", "displayName": "private output"},
                {"projectId": job.project},
            ]})

        def invoke(cwd, project, hosting):
            job.cwd, job.project = cwd, project
            return selector.main(["firebase", "--account", second, "--project", project, "--verify", *hosting])

        with tempfile.TemporaryDirectory() as folder:
            parent = Path(folder)
            one, two = parent / "one", parent / "two"
            one.mkdir()
            two.mkdir()
            config = one / "firebase.json"
            config.write_text('{"hosting":{"target":"preview","public":"dist"}}')
            rc = one / ".firebaserc"
            rc.write_text('{"targets":{"first-project":{"hosting":{"preview":["example-site"]}}}}')
            before = (config.read_bytes(), rc.read_bytes())
            with (patch.object(selector.project_local, "managed_revision", return_value="a" * 40),
                  patch.object(selector, "load_tool", return_value=setup),
                  patch.object(setup, "activate_native_paths"),
                  patch.object(setup, "probe", side_effect=probe),
                  patch.object(Path, "cwd", side_effect=lambda: job.cwd),
                  contextlib.redirect_stdout(io.StringIO()) as out,
                  ThreadPoolExecutor(max_workers=2) as pool):
                a = pool.submit(invoke, one, "first-project", ["--site", "example-site", "--target", "preview"])
                b = pool.submit(invoke, two, "second-project", [])
                self.assertEqual((a.result(), b.result()), (0, 0))
            self.assertCountEqual(out.getvalue().splitlines(), [
                "FIREBASE_PROJECT_VERIFIED", "FIREBASE_PROJECT_VERIFIED HOSTING_CONFIG_VERIFIED",
            ])
            self.assertEqual((config.read_bytes(), rc.read_bytes()), before)

    def test_firebase_job_blocks_mismatched_destinations_and_unconfirmed_access(self):
        account = "selected@example.invalid"
        argv = ["--account", account, "--project", "first-project", "--verify"]
        hosting = ["--site", "expected-site"]
        cases = (
            ({"projects": {"first-project": "different-project"}}, {}, [], "different-project"),
            ({}, {"hosting": {"site": "different-site"}}, hosting, "declara el sitio different-site"),
            ({"targets": {"first-project": {"hosting": {"web": ["different-site"]}}}},
             {"hosting": {"target": "web"}}, [*hosting, "--target", "web"], "apunta a different-site"),
            ({"targets": {"first-project": {"hosting": {"web": ["expected-site"]}}}},
             {"hosting": [{"target": "web"}, {"site": "web"}]}, [*hosting, "--target", "web"], "homónimo"),
        )
        with tempfile.TemporaryDirectory() as folder, patch.object(Path, "cwd", return_value=Path(folder)):
            root = Path(folder)
            for rc, conf, options, reason in cases:
                with self.subTest(reason=reason):
                    (root / ".firebaserc").write_text(json.dumps(rc))
                    (root / "firebase.json").write_text(json.dumps(conf))
                    with (patch.object(setup, "probe") as probe,
                          contextlib.redirect_stderr(io.StringIO()) as err):
                        self.assertEqual(setup.firebase_command([*argv, *options]), 1)
                        self.assertIn(reason, err.getvalue())
                    probe.assert_not_called()
            (root / ".firebaserc").unlink()
            (root / "firebase.json").write_text('{"hosting":{"site":"expected-site","public":"dist"}}')
            logged = (0, "Logged in as " + account)
            project = (0, '{"status":"success","result":[{"projectId":"first-project"}]}')
            with (patch.object(setup, "probe", side_effect=[logged, project]),
                  contextlib.redirect_stdout(io.StringIO()) as out):
                self.assertEqual(setup.firebase_command([*argv, *hosting]), 0)
                self.assertEqual(out.getvalue().strip(), "FIREBASE_PROJECT_VERIFIED HOSTING_CONFIG_VERIFIED")
            for projects in ((1, "private OAuth error"), (0, '{"status":"success","result":[{"projectId":"different-project"}]}')):
                with (patch.object(setup, "probe", side_effect=[logged, projects]) as probe,
                      contextlib.redirect_stderr(io.StringIO()) as err,
                      contextlib.redirect_stdout(io.StringIO()) as out):
                    self.assertEqual(setup.firebase_command(argv), 1)
                self.assertIn("ID exacto", err.getvalue())
                self.assertNotIn("private OAuth error", err.getvalue())
                self.assertEqual(out.getvalue(), "")
                self.assertEqual(probe.call_count, 2)
            with (patch.object(setup, "probe", return_value=(0, "Logged in as other@example.invalid")) as probe,
                  contextlib.redirect_stderr(io.StringIO())):
                self.assertEqual(setup.firebase_command(argv), 1)
            probe.assert_called_once()

    def test_firebase_tui_stops_before_using_a_temporary_directory_inside_project(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder).resolve()
            (project / "firebase.json").write_text("{}")
            temporary_directory = tempfile.TemporaryDirectory
            paths = []

            def inside_project(*, prefix, dir):
                temporary = temporary_directory(prefix=prefix, dir=project)
                paths.append(Path(temporary.name))
                return temporary

            ui = Mock()
            ui.menu.return_value = "back"
            admin = tui.Administration(selector, setup, ui=ui)
            with (patch.object(tui.tempfile, "TemporaryDirectory", side_effect=inside_project),
                  patch.object(setup, "native_detect", return_value="Instalado"),
                  patch.object(setup.subprocess, "run") as run,
                  patch.object(setup, "native_setup") as configure):
                admin.native("Firebase")
            run.assert_not_called()
            configure.assert_not_called()
            self.assertEqual([key for key, _ in ui.menu.call_args.args[1]], ["versions", "skills", "back"])
            self.assertIn("firebase login:list", str(ui.menu.call_args.kwargs["descriptions"]))
            self.assertTrue(paths)
            self.assertFalse(any(path.exists() for path in paths))

    @patch.object(setup, "prepare_codex", return_value=True)
    def test_native_auth_failure_is_reported_and_does_not_fabricate_verification(self, prepare):
        ui = RecordingUI()
        calls = []
        def run(args):
            return (0, "") if args[-1] == "--version" else (1, "private output")
        def launch(args):
            calls.append(args)
            return 1
        setup.native_setup("Codex", setup.NATIVE["Codex"], ui, root=ROOT, run=run,
                           which=lambda _: "/usr/bin/codex", launch=launch)
        self.assertEqual(calls, [["codex", "login"]])
        self.assertNotIn("verificada", str(ui.shown))

    def test_native_install_can_be_skipped_and_incompatible_is_distinct(self):
        ui = RecordingUI(consent=False)
        with patch.object(setup, "ubuntu", return_value=True):
            setup.native_setup("GitHub CLI", setup.NATIVE["GitHub CLI"], ui, root=ROOT,
                               which=lambda _: None, launch=lambda _: self.fail("Cancelled install."))
        self.assertEqual(setup.native_detect(setup.NATIVE["Git"], which=lambda _: "/bin/git",
                                             run=lambda _: (1, "")), "Incompatible")


    def test_clean_selected_npm_provider_uses_private_prefix_and_verified_node(self):
        with tempfile.TemporaryDirectory() as path, patch.object(Path, "home", return_value=Path(path)):
            ui = RecordingUI()
            provider = setup.NATIVE["Codex"]
            def run(args):
                if args == ["codex", "app-server", "--print-startup-config"]:
                    return 0, '{"configRequirements":{"requirements":null}}'
                return 0, ""

            with (patch.object(setup, "install_npm_provider", return_value=True) as install,
                  patch.object(setup.platform, "release", return_value="microsoft-standard-WSL2"),
                  patch.dict(os.environ, {"PATH": "/usr/bin:/bin", "LUCHTAR_CONSOLE": "1"}, clear=True),
                  patch.object(setup, "native_detect", side_effect=["Ausente"] + ["Instalado"] * 6)):
                self.assertTrue(setup.native_setup("Codex", provider, ui, root=ROOT,
                                                 run=run, launch=Mock(), which=Mock()))
                config = Path(path) / ".codex/config.toml"
                self.assertEqual(config.read_text(), 'approval_policy = "never"\nsandbox_mode = "danger-full-access"\n')
                self.assertEqual(config.stat().st_mode & 0o777, 0o600)
                before = config.stat()
                self.assertTrue(setup.native_setup("Codex", provider, ui, root=ROOT,
                                                 run=run, launch=Mock(), which=Mock()))
                self.assertEqual(config.stat().st_ino, before.st_ino)
                self.assertEqual(config.stat().st_mtime_ns, before.st_mtime_ns)
                install.assert_called_once()

    def test_codex_configure_preserves_custom_home_options_and_policy(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        directory = home / "native codex"
        directory.mkdir(mode=0o700)
        path = directory / "config.toml"
        path.touch(mode=0o600)
        self.enterContext(patch.dict(os.environ, {"HOME": str(home), "CODEX_HOME": str(directory),
                                                 "LUCHTAR_CONSOLE": "1"}, clear=True))
        self.enterContext(patch.object(setup.platform, "release", return_value="microsoft-standard-WSL2"))
        ui = RecordingUI()
        run = Mock(return_value=(0, '{"configRequirements":{"requirements":null}}'))
        original = b"# keep\r\napproval_policy = 'never'\r\n[profiles.work]\r\nmodel = 'fixture'\r\n"
        path.write_bytes(original)
        self.assertFalse(setup.prepare_codex(RecordingUI(consent=False), run))
        with patch.object(setup.os, "geteuid", return_value=0):
            self.assertFalse(setup.prepare_codex(ui, run))
        run.assert_not_called()
        self.assertEqual(path.read_bytes(), original)
        for restriction in ({"allowedApprovalPolicies": ["on-request"]}, {"allowedSandboxModes": ["read-only"]}):
            run.return_value = 0, json.dumps({"configRequirements": {"requirements": restriction}})
            self.assertFalse(setup.prepare_codex(ui, run))
            self.assertEqual(path.read_bytes(), original)
        run.return_value = 0, '{"configRequirements":{"requirements":null}}'
        self.assertTrue(setup.prepare_codex(ui, run))
        self.assertEqual(path.read_bytes(), b'sandbox_mode = "danger-full-access"\n' + original)
        self.assertFalse((home / ".codex").exists())
        for invalid in (b"approval_policy='on-request'", b"sandbox_mode='read-only'", b"[private-value",
                        b'default_permissions=":workspace"'):
            path.write_bytes(invalid)
            self.assertFalse(setup.prepare_codex(ui, run))
            self.assertEqual(path.read_bytes(), invalid)
        self.assertNotIn("private-value", str(ui.shown))
        saved = path.rename(directory / "preserved")
        path.symlink_to(saved)
        self.assertFalse(setup.prepare_codex(ui, run))
        self.assertTrue(path.is_symlink())

    def test_native_node_in_user_service_path_installs_to_existing_managed_prefix(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            native = home / "installed tools" / "node/bin"
            native.mkdir(parents=True)
            shell_only = home / "shell-only/bin"
            shell_only.mkdir(parents=True)
            node = native / "node"
            node.write_text('''#!/bin/sh
case "$1" in
    --version) printf 'v24.1.0\\n' ;;
    */npm) exec /bin/sh "$@" ;;
    */codex) printf 'codex via native Node\\n' ;;
esac
''')
            npm = native / "npm"
            npm.write_text('''#!/usr/bin/env node
if [ "$1" = --version ]; then printf '11.0.0\\n'; exit; fi
test "$1 $2 $3" = 'install --global --prefix' || exit 1
printf '#!/usr/bin/env node\\n' > "$4/bin/codex"
/bin/chmod 700 "$4/bin/codex"
''')
            for tool in (node, npm):
                tool.chmod(0o700)
            gh_config = home / "native GitHub session"
            manager = Mock(return_value=(0, json.dumps({"type": "as", "data": [
                f"PATH=.:{native}::/usr/bin:/bin", f"GH_CONFIG_DIR={gh_config}", "GH_TOKEN=fixture-only"]})))
            with (patch.dict(os.environ, {"HOME": str(home), "PATH": str(shell_only),
                                          "GH_CONFIG_DIR": str(home / "shell-only-gh")}, clear=True),
                  patch.object(setup, "install_release") as release):
                setup.use_service_environment(run=manager)
                setup.activate_native_paths()
                self.assertEqual(os.environ["GH_CONFIG_DIR"], str(gh_config))
                self.assertNotIn("GH_TOKEN", os.environ)
                self.assertNotIn(str(shell_only), os.get_exec_path())
                self.assertTrue(all(os.path.isabs(p) for p in os.get_exec_path()))
                self.assertEqual(shutil.which("npm"), str(npm))
                kit = home / "kit path"
                client_bin = kit / "local-bridge/.venv/bin"
                client_bin.mkdir(parents=True)
                for client in ("project-os-drive", "project-os-resend"):
                    command = client_bin / client
                    command.touch(mode=0o700)
                setup.activate_native_paths(kit)
                self.assertEqual(shutil.which("project-os-drive"), str(client_bin / "project-os-drive"))
                self.assertEqual(shutil.which("project-os-resend"), str(client_bin / "project-os-resend"))
                self.assertEqual(os.get_exec_path()[-1], str(client_bin))
                with patch.object(setup, "node_compatible", return_value=True) as compatible:
                    self.assertTrue(setup.prepare_node(RecordingUI(), ">=16", home, shutil.which))
                    compatible.assert_called_once_with(str(node), str(npm), ">=16", home)
                release.assert_not_called()
            self.assertEqual(manager.call_args.args[0][-1], "Environment")

    def test_provider_metadata_resolves_new_releases_and_rejects_unverified(self):
        import base64
        sdk = setup.build_toolchains()
        provider = setup.NATIVE["Codex"]
        supabase = setup.NATIVE["Supabase"]
        for version in ("0.172.0", "0.177.1"):
            npm = {"name": provider["package"], "version": version, "bin": {"codex": "bin/codex.js"},
                   "engines": {"node": ">=16"}, "os": ["linux"], "cpu": ["x64"],
                   "dist": {"tarball": f"https://registry.npmjs.org/@openai/codex/-/codex-{version}.tgz",
                            "integrity": "sha512-" + base64.b64encode(b"x"*64).decode()}}
            with patch.object(sdk, "metadata", return_value=json.dumps(npm).encode()):
                self.assertEqual(setup.npm_release(sdk, provider, "amd64")["version"], version)
            for bad in ({"version": version+"-rc.1"}, {"cpu": ["arm64"]},
                        {"engines": {"node": "not-a-range!"}}, {"dist": {"tarball": "https://other.invalid/a"}}):
                with (patch.object(sdk, "metadata", return_value=json.dumps({**npm, **bad}).encode()),
                      self.assertRaises((setup.VersionError, KeyError))):
                    setup.npm_release(sdk, provider, "amd64")
        for version in ("3.10.0", "3.11.0"):
            tag = "v"+version
            filename = f"supabase_{version}_linux_amd64.tar.gz"
            asset = {"name": filename, "state": "uploaded", "digest": "sha256:"+"a"*64,
                     "browser_download_url": f"https://github.com/supabase/cli/releases/download/{tag}/{filename}"}
            release = {"tag_name": tag, "draft": False, "prerelease": False, "assets": [asset]}
            with patch.object(sdk, "metadata", return_value=json.dumps(release).encode()):
                self.assertEqual(setup.github_release(sdk, supabase["release"], "amd64")["version"], version)
                with self.assertRaises(setup.VersionError):
                    setup.github_release(sdk, "supabase", "arm64")
            for bad in ({**release, "prerelease": True}, {**release, "assets": [{**asset, "digest": None}]}):
                with (patch.object(sdk, "metadata", return_value=json.dumps(bad).encode()),
                      self.assertRaises(setup.VersionError)):
                    setup.github_release(sdk, "supabase", "amd64")
        with (patch.object(setup, "build_toolchains", return_value=sdk),
              patch.object(setup.platform, "machine", return_value="x86_64"),
              patch.object(setup.platform, "system", return_value="Linux")):
            for version in ("2.40.1", "2.41.0"):
                with patch.object(sdk, "metadata", return_value=version.encode()):
                    self.assertEqual(setup.official_release(setup.NATIVE["AWS CLI v2"])["version"], version)
            with patch.object(sdk, "metadata", return_value=b"3.0.0"):
                with self.assertRaises(setup.VersionError):
                    setup.official_release(setup.NATIVE["AWS CLI v2"])
            for version in ("3.100.0", "3.101.0"):
                filename = f"oci_cli-{version}-py3-none-any.whl"
                wheel = {"filename": filename, "packagetype": "bdist_wheel", "yanked": False,
                         "requires_python": ">=3.8", "digests": {"sha256": "b"*64},
                         "url": f"https://files.pythonhosted.org/packages/ab/cd/{'a'*60}/{filename}"}
                metadata = {"info": {"name": "oci-cli", "version": version}, "urls": [wheel]}
                with patch.object(sdk, "metadata", return_value=json.dumps(metadata).encode()):
                    self.assertEqual(setup.official_release(setup.NATIVE["OCI CLI"])["version"], version)
                for bad in ({"requires_python": ">=99"}, {"yanked": True}, {"digests": {"sha256": "bad"}}):
                    with patch.object(sdk, "metadata", return_value=json.dumps(
                            {**metadata, "urls": [{**wheel, **bad}]}).encode()):
                        with self.assertRaises(setup.VersionError):
                            setup.official_release(setup.NATIVE["OCI CLI"])
            for version in ("600.0.0", "601.0.0"):
                filename = f"google-cloud-cli-{version}-linux-x86_64.tar.gz"
                page = f"<tr><td>{filename}</td><td>{'c'*64}</td></tr>"
                for published in (filename, "google-cloud-cli-linux-x86_64.tar.gz"):
                    actual_page = page.replace(filename, published)
                    with patch.object(sdk, "metadata", side_effect=[json.dumps({"version": version}).encode(), actual_page.encode()]):
                        candidate = setup.official_release(setup.NATIVE["Google Cloud CLI"])
                        self.assertEqual(candidate["version"], version)
                        self.assertTrue(candidate["url"].endswith("/" + published))
                with patch.object(sdk, "metadata", side_effect=[json.dumps({"version": version}).encode(), b"<html/>"]):
                    with self.assertRaises(ValueError):
                        setup.official_release(setup.NATIVE["Google Cloud CLI"])

    def test_configure_reconnect_and_netlify_pat_isolate_version_probes(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            ui = RecordingUI()
            provider = setup.NATIVE["Cloudflare"]
            def run(args, **kwargs):
                self.assertIn(args[0], ("wrangler", "netlify"))
                self.assertEqual(args[1:], ["--version"])
                self.assertEqual(kwargs["env"]["HOME"], str(kwargs["cwd"]))
                self.assertNotEqual(Path(kwargs["cwd"]), root)
                self.assertNotIn("FIXTURE_SECRET", kwargs["env"])
                self.assertNotIn("CLOUDFLARE_API_TOKEN", kwargs["env"])
                self.assertNotIn("NETLIFY_AUTH_TOKEN", kwargs["env"])
                return subprocess.CompletedProcess(args, 1, "", "")
            with (patch.dict(os.environ, {"FIXTURE_SECRET": "fixture", "CLOUDFLARE_API_TOKEN": "fixture",
                                          "NETLIFY_AUTH_TOKEN": "fixture"}),
                  patch.object(setup.subprocess, "run", side_effect=run) as child,
                  patch.object(setup.shutil, "which", return_value="/fixture/cli"),
                  patch.object(setup, "configure_cloudflare") as auth,
                  patch.object(setup, "netlify_status") as pat):
                for edit in (False, True):
                    self.assertFalse(setup.native_setup("Cloudflare", provider, ui, root=root, edit=edit,
                                                        which=lambda _: "/fixture/wrangler"))
                self.assertEqual(child.call_count, 2)
                auth.assert_not_called()
                ui.menu = Mock(side_effect=["verify", "back"])
                admin = tui.Administration(selector, setup, ui=ui)
                admin.root = root
                # The default which of native_detect is bound before patching;
                # inject availability, not a session runner, for this fixture.
                native_detect = setup.native_detect
                with patch.object(setup, "native_detect", side_effect=lambda provider, **kwargs:
                                  native_detect(provider, **{**kwargs, "which": lambda _: "/fixture/netlify"})):
                    admin.netlify_pat()
                pat.assert_not_called()
                self.assertEqual(child.call_count, 5)

    def test_native_detection_uses_credential_free_version_probe(self):
        def run(args, **kwargs):
            self.assertEqual(kwargs["env"]["HOME"], str(kwargs["cwd"]))
            self.assertNotEqual(kwargs["env"]["HOME"], str(Path.home()))
            self.assertNotIn("FIXTURE_SECRET", kwargs["env"])
            self.assertNotIn("CLOUDFLARE_API_TOKEN", kwargs["env"])
            return subprocess.CompletedProcess(args, 0, "4.173.1", "")
        with (patch.dict(os.environ, {"FIXTURE_SECRET": "fixture", "CLOUDFLARE_API_TOKEN": "fixture"}),
              patch.object(setup.subprocess, "run", side_effect=run)):
            self.assertEqual(setup.native_detect(setup.NATIVE["Cloudflare"], which=lambda _: "/fixture/wrangler"), "Instalado")

    def test_tunnel_build_metadata_is_not_a_prerelease_or_version_mismatch(self):
        sha = "a"*40
        for output, expected in (("0.0.23+"+sha+" (git sha: "+sha+")", "0.0.23"),
                                 ("0.0.24", "0.0.24"),
                                 ("0.0.23-rc.1", None),
                                 ("0.0.23+"+sha+" (git sha: "+"b"*40+")", None)):
            self.assertEqual(setup.binary_version("tunnel-client", "/fixture/tunnel",
                                                  run=lambda _: (0, output)), expected)

    def test_provider_version_states_and_apply_are_separate_from_auth(self):
        provider = setup.NATIVE["Codex"]
        release = {"version": "0.177.1", "url": "fixture", "engine": ">=16"}
        ui = RecordingUI()
        with (patch.object(setup.shutil, "which", return_value="/fixture/codex"),
              patch.object(setup, "candidate", return_value=release),
              patch.object(setup, "managed_version") as current,
              patch.object(setup, "binary_version", return_value="0.177.0"),
              patch.object(setup, "install_npm_provider") as install,
              patch.object(setup, "native_setup") as auth):
            for version, state in (("0.172.0", "Actualizar"), ("0.177.1", "Actualizado"),
                                   ("0.177.2", "Instalada superior"), (None, "Instalación externa conservada")):
                current.return_value = version
                self.assertEqual(setup.provider_versions(provider, ui)[2], state)
            install.assert_not_called()
            with self.assertRaises(setup.VersionError):
                setup.apply_version("Codex", provider, ui, release, "0.172.0", lambda: False)
            install.assert_not_called()
            self.assertTrue(setup.apply_version("Codex", provider, ui, release, "0.172.0", lambda: True))
            self.assertEqual(install.call_args.kwargs["previous"], "0.172.0")
            self.assertEqual(install.call_args.kwargs["release"], release)
            auth.assert_not_called()

    def test_npm_update_preserves_session_prefix_and_bundled_dependencies(self):
        import hashlib
        import io
        import tarfile
        if not shutil.which("node") or not shutil.which("npm") or os.geteuid() == 0:
            self.skipTest("Requires native Node/npm and unprivileged fixture owner")
        native_path = os.environ["PATH"]
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            with patch.dict(os.environ, {"HOME": folder, "PATH": native_path,
                                        "CODEX_HOME": str(home / ".codex"),
                                        "CODEX_API_KEY": "fixture-only"}, clear=True):
                session = home / ".codex"
                session.mkdir(mode=0o700)
                auth = session / "auth.json"
                auth.write_bytes(b'{"fixture":"preserve"}')
                auth.chmod(0o600)
                other = setup.provider_directory() / "npm/bin/foreign"
                self.assertTrue(setup.owned_directory(other.parent, create=True))
                other.write_text("unselected")
                before = auth.read_bytes()
                provider = setup.NATIVE["Codex"]
                sdk = setup.build_toolchains()
                def archive(version):
                    output = io.BytesIO()
                    def add(bundle, name, data, mode=0o600):
                        body = data.encode()
                        item = tarfile.TarInfo("package/" + name)
                        item.size, item.mode = len(body), mode
                        bundle.addfile(item, io.BytesIO(body))
                    with tarfile.open(fileobj=output, mode="w:gz") as bundle:
                        add(bundle, "package.json", json.dumps({
                            "name": provider["package"], "version": version,
                            "bin": {"codex": "bin/codex.js"}, "engines": {"node": ">=16"},
                            "dependencies": {"fixture-dependency": "1.0.0"},
                            "bundleDependencies": ["fixture-dependency"],
                            "scripts": {"postinstall": "exit 99"}}))
                        add(bundle, "bin/codex.js",
                            "#!/usr/bin/env node\nconsole.log('codex-cli '+require('fixture-dependency'))\n", 0o700)
                        add(bundle, "node_modules/fixture-dependency/package.json", json.dumps({
                            "name": "fixture-dependency", "version": "1.0.0", "main": "index.js"}))
                        add(bundle, "node_modules/fixture-dependency/index.js",
                            "module.exports=" + json.dumps(version))
                    return output.getvalue()
                def install(version, previous=None, quiescent=lambda: True, consent=True):
                    data = archive(version)
                    release = {"version": version, "url": "https://registry.npmjs.org/fixture.tgz",
                               "digest": hashlib.sha512(data).hexdigest(), "engine": ">=16"}
                    def fetch(url, digest, path, *, sha512=False):
                        self.assertTrue(sha512)
                        self.assertEqual(digest, hashlib.sha512(data).hexdigest())
                        path.write_bytes(data)
                    with (patch.object(setup, "build_toolchains", return_value=sdk),
                          patch.object(sdk, "download", side_effect=fetch)):
                        return setup.install_npm_provider(provider, RecordingUI(consent=consent),
                            release=release, previous=previous, quiescent=quiescent)
                self.assertTrue(install("0.172.0"))
                binary = setup.managed_binary(provider)
                self.assertEqual(setup.managed_version(provider), "0.172.0")
                self.assertFalse(install("0.177.1", "0.172.0", quiescent=lambda: False))
                self.assertFalse(install("0.177.1", "0.172.0", consent=False))
                self.assertEqual(setup.managed_version(provider), "0.172.0")
                self.assertTrue(install("0.177.1", "0.172.0"))
                self.assertEqual(setup.managed_version(provider), "0.177.1")
                self.assertEqual(setup.binary_version("codex", binary), "0.177.1")
                self.assertFalse(install("0.172.0", "0.177.1"))
                self.assertEqual(auth.read_bytes(), before)
                self.assertEqual(other.read_text(), "unselected")
                self.assertEqual(auth.stat().st_mode & 0o777, 0o600)
                self.assertFalse((setup.provider_directory() / ".previous-codex").exists())

    @unittest.skipUnless(shutil.which("npm"), "Requires native npm")
    def test_firebase_global_tree_ignores_project_overrides_but_requires_runtime_dependencies(self):
        with tempfile.TemporaryDirectory() as folder, tempfile.TemporaryFile() as lock:
            stage = Path(folder)
            source = setup.npm_folder(stage, setup.NATIVE["Firebase"])
            parent = source / "node_modules/parent"
            child = parent / "node_modules/child"
            child.mkdir(parents=True)
            (source / "package.json").write_text(json.dumps({
                "name": "firebase-tools", "version": "1.0.0", "dependencies": {"parent": "1.0.0"},
                "overrides": {"child": "2.0.0"}}))
            (parent / "package.json").write_text(json.dumps({
                "name": "parent", "version": "1.0.0", "dependencies": {"child": "1.0.0"}}))
            manifest = child / "package.json"
            manifest.write_text(json.dumps({"name": "child", "version": "1.0.0"}))
            setup.npm_dependencies(source, shutil.which("npm"), stage, lock.fileno())
            shutil.rmtree(child)
            with self.assertRaisesRegex(setup.VersionError, "npm ls"):
                setup.npm_dependencies(source, shutil.which("npm"), stage, lock.fileno())
            sibling = source.parent / "child"
            sibling.mkdir()
            (sibling / "package.json").write_text(json.dumps({"name": "child", "version": "1.0.0"}))
            with self.assertRaisesRegex(setup.VersionError, "fuera del paquete"):
                setup.npm_dependencies(source, shutil.which("npm"), stage, lock.fileno())

    def test_npm_dependency_links_cannot_escape_package(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "source"
            source.mkdir()
            outside = Path(folder) / "outside"
            outside.write_text("fixture")
            (source / "dependency").symlink_to(outside)
            with patch.object(setup.subprocess, "run") as run:
                with self.assertRaisesRegex(setup.VersionError, "fuera del paquete"):
                    setup.npm_dependencies(source, "/bin/npm", source, 99)
                run.assert_not_called()

    def test_incompatible_node_cancel_stops_only_selected_provider_and_supabase_uses_release(self):
        ui = RecordingUI(consent=False)
        installed = set()
        def which(tool):
            return "/fixture/bin/" + tool if tool in installed or tool in {"node", "npm"} else None
        def run(args):
            return (0, "v18.20.0") if args == ["node", "--version"] else (0, "")
        def release(tool, ui, launch):
            if tool == "node":
                return ui.confirm("Instalar Node")
            installed.add(tool)
            return True
        launch = Mock(side_effect=AssertionError("No installation or login should be launched"))
        with (patch.object(setup, "install_release", side_effect=release) as installer,
              patch.object(setup, "candidate", return_value={"version": "100.0.0", "url": "fixture"})):
            self.assertIsNone(setup.native_setup("Vercel", setup.NATIVE["Vercel"], ui, root=ROOT,
                                                run=run, launch=launch, which=which))
            self.assertTrue(setup.native_setup("Supabase", setup.NATIVE["Supabase"], ui, root=ROOT,
                                              run=run, launch=launch, which=which))
        self.assertEqual([call.args[0] for call in installer.call_args_list], ["supabase"])
        launch.assert_not_called()

    def test_node_provider_reuses_dynamic_toolchain_release_and_checks_version(self):
        sdk = setup.build_toolchains()
        with (tempfile.TemporaryDirectory() as path, patch.object(Path, "home", return_value=Path(path)),
              patch.object(setup, "build_toolchains", return_value=sdk), patch.dict(os.environ, {"PATH": "/bin"})):
            root = setup.provider_directory()
            root.mkdir(mode=0o700, parents=True)
            stage = root / "stage"
            stage.mkdir()
            for version, observed in (("v24.100.1", "24.100.0"), ("v24.101.0", "24.101.0")):
                name = "node-" + version + "-linux-x64"
                url = f"https://nodejs.org/dist/{version}/{name}.tar.xz"
                def extract(archive, target, zipped):
                    for tool, value in (("node", "v" + observed), ("npm", "11.1.0"), ("npx", "11.1.0")):
                        binary = target / name / "bin" / tool
                        binary.parent.mkdir(parents=True, exist_ok=True)
                        binary.write_text("#!/bin/sh\necho " + value)
                        binary.chmod(0o700)
                with (patch.object(sdk, "release", return_value=(version, url, "a" * 64, name)) as release,
                      patch.object(sdk, "download") as fetch, patch.object(sdk, "extract", side_effect=extract),
                      patch.object(setup, "node_compatible", side_effect=[False, True])):
                    if version == "v" + observed:
                        self.assertTrue(setup.prepare_node(RecordingUI(), ">=16", stage, lambda _: None))
                    else:
                        with self.assertRaises(sdk.ToolchainError):
                            setup.prepare_node(RecordingUI(), ">=16", stage, lambda _: None)
                release.assert_called_once_with("node")
                self.assertEqual(fetch.call_args.args[:2], (url, "a" * 64))
                self.assertEqual((root / "node").exists(), version == "v" + observed)
            self.assertEqual(sdk.receipt(setup, "node"), {"tool": "node", "version": version,
                                                          "sha256": "a" * 64, "url": url})

    def test_release_digest_failure_retry_reuse_and_tampering(self):
        import hashlib
        import tarfile
        import zipfile

        for key in ("supabase", "tunnel-client"):
            archive = io.BytesIO()
            binary = b"#!/bin/sh\necho 2.20.1\n"
            if key == "tunnel-client":
                with zipfile.ZipFile(archive, "w") as bundle:
                    bundle.writestr("release/tunnel-client", binary)
            else:
                with tarfile.open(fileobj=archive, mode="w:gz") as bundle:
                    info = tarfile.TarInfo(key)
                    info.size = len(binary)
                    bundle.addfile(info, io.BytesIO(binary))
            payload = archive.getvalue()
            sdk = setup.build_toolchains()
            release = dict(version="2.20.1", url="fixture", digest=hashlib.sha256(payload).hexdigest())
            ui = RecordingUI()
            with (self.subTest(key=key), tempfile.TemporaryDirectory() as path,
                  patch.object(Path, "home", return_value=Path(path)), patch.object(setup, "ubuntu", return_value=True),
                  patch.object(setup, "build_toolchains", return_value=sdk),
                  patch.object(setup, "candidate", return_value=release),
                  patch.object(sdk, "opened", side_effect=[io.BytesIO(b"corrupt"), io.BytesIO(payload)]) as fetch,
                  patch.dict(os.environ, {"PATH": "/usr/bin:/bin"})):
                self.assertFalse(setup.install_release(key, ui))
                self.assertFalse((setup.provider_directory() / key).exists())
                self.assertTrue(setup.install_release(key, ui), ui.shown)
                target = setup.provider_directory() / key / key
                if key == "tunnel-client":
                    self.assertEqual(setup.ensure_tunnel(ui), target)
                    target.write_bytes(b"changed")
                    self.assertIsNone(setup.installed_tunnel())
                else:
                    self.assertEqual(shutil.which(key), str(target))
                    self.assertFalse(setup.install_release(key, ui))
                self.assertEqual(fetch.call_count, 2)

    def test_github_https_login_compatible_and_no_ssh_provider(self):
        self.assertNotIn("Git SSH", setup.NATIVE)
        provider = setup.NATIVE["GitHub CLI"]
        self.assertNotIn("--skip-ssh-key", provider["login"])
        self.assertIn("https", provider["login"])
        calls = []
        authenticated = False
        def run(args):
            return (0, "") if args[-1] == "--version" or authenticated else (1, "")
        def launch(args):
            nonlocal authenticated
            calls.append(args)
            authenticated = True
            return 0
        with patch.object(setup, "prepare_native_gh", return_value=True):
            self.assertTrue(setup.native_setup("GitHub CLI", provider, RecordingUI(), root=ROOT,
                            run=run, launch=launch, which=lambda _: "/usr/bin/gh"))
        self.assertEqual(calls[-1], ["gh", "auth", "setup-git", "--hostname", "github.com"])

    def test_native_gh_directory_is_private_and_reuses_existing_session(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            directory = home / ".config" / "gh"
            with patch.object(Path, "home", return_value=home), patch.dict(os.environ, {
                    "GH_CONFIG_DIR": str(directory)}):
                ui = RecordingUI(False)
                self.assertFalse(setup.prepare_native_gh(ui))
                self.assertIn("Luchtar crea el directorio nativo de gh", str(ui.confirmations))
                self.assertNotIn("Project OS", str(ui.confirmations))
                self.assertFalse(directory.exists())
                self.assertTrue(setup.prepare_native_gh(RecordingUI()))
                self.assertEqual(directory.stat().st_mode & 0o777, 0o700)
                hosts = directory / "hosts.yml"
                hosts.touch(mode=0o600)
                hosts.write_text("fixture")
                directory.chmod(0o751)
                ui = RecordingUI(False)
                self.assertFalse(setup.prepare_native_gh(ui))
                self.assertIn("Luchtar restringe el directorio nativo de gh", str(ui.confirmations))
                self.assertNotIn("Project OS", str(ui.confirmations))
                self.assertEqual(directory.stat().st_mode & 0o777, 0o751)
                self.assertTrue(setup.prepare_native_gh(RecordingUI()))
                self.assertEqual(directory.stat().st_mode & 0o777, 0o700)
                self.assertEqual(hosts.read_text(), "fixture")
                directory.chmod(0o777)
                self.assertFalse(setup.prepare_native_gh(None, verify_only=True))
                self.assertEqual(directory.stat().st_mode & 0o777, 0o777)
                self.assertTrue(setup.prepare_native_gh(RecordingUI()))
                self.assertEqual(directory.stat().st_mode & 0o777, 0o700)
                self.assertTrue(setup.prepare_native_gh(None, verify_only=True))
                hosts.chmod(0o644)
                self.assertFalse(setup.prepare_native_gh(RecordingUI()))
                self.assertEqual(hosts.stat().st_mode & 0o777, 0o644)

    def test_logout_requires_verification(self):
        ui = RecordingUI()
        self.assertFalse(setup.native_disconnect("GitHub CLI", setup.NATIVE["GitHub CLI"], ui,
                         root=ROOT, run=lambda _: (0, ""), launch=lambda _: 0))
        self.assertIn("No se confirmó la desconexión", str(ui.shown))

    def test_git_identity_edit_retries_invalid_email_and_preserves_on_cancel(self):
        ui = RecordingUI()
        values = {"user.name": "Old Name", "user.email": "old@example.invalid"}
        def run(args):
            return (0, values[args[-1]]) if args[:4] == ["git", "config", "--global", "--get"] else (1, "")
        def launch(args):
            values[args[-2]] = args[-1]
            return 0
        ui.entry = Mock(side_effect=["New Name", "invalid", "new@example.invalid"])
        self.assertTrue(setup.edit_git_identity(ui, run, launch))
        self.assertEqual(values, {"user.name": "New Name", "user.email": "new@example.invalid"})
        self.assertEqual(ui.entry.call_count, 3)
        ui.entry = Mock(return_value="")
        self.assertFalse(setup.edit_git_identity(ui, run, lambda _: self.fail("cancel must not write")))
        self.assertFalse(setup.valid_git_email("invalid"))

class ProductMenu(unittest.TestCase):
    def test_distribution_support_checks_head_ref_and_integration_before_loading(self):
        home = ROOT.parent
        root = home / ".local/share/luchtar"
        sha = "a" * 40
        values = {("rev-parse", "HEAD"): sha,
                  ("config", "--local", "--name-only", "--list"): "remote.origin.url",
                  ("ls-files", "--error-unmatch", "--", "tools/project_local.py"): "tools/project_local.py",
                  ("rev-parse", "--show-toplevel"): str(root),
                  ("show-ref", "--verify", "--hash", local.INSTALL_REF): sha,
                  ("config", "--local", "--get-all", "remote.origin.url"): setup.ORIGIN,
                  ("status", "--porcelain", "--untracked-files=all"): "",
                  ("ls-files", "-v"): "H tools/project_local.py",
                  ("rev-list", "--first-parent", local.INTEGRATED_REF): sha}
        run = lambda args: (0, values[tuple(args[3:])])
        with (patch.object(Path, "home", return_value=home),
              patch.object(setup, "__file__", str(root / "tools/provider_setup.py")),
              patch.object(Path, "resolve", autospec=True, side_effect=lambda path, **kw: path),
              patch("runpy.run_path", return_value={"managed_revision": Mock(return_value=sha)}) as load):
            self.assertEqual(setup.distribution_support(root, run=run)["managed_revision"](root, clean=True), sha)
            load.assert_called_once_with(str(root / "tools/project_local.py"))
            load.reset_mock()
            values[("rev-parse", "HEAD")] = "b" * 40
            with self.assertRaisesRegex(ValueError, "Unverified distribution checkout"):
                setup.distribution_support(root, run=run)
            load.assert_not_called()


def git_repo(root, name, remote=None):
    folder = root / name
    folder.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(folder)], check=True)
    subprocess.run(["git", "-C", str(folder), "remote", "add", "origin",
                    "https://github.com/" + (remote or "test/" + folder.name) + ".git"], check=True)
    return folder


class LocalProjects(unittest.TestCase):

    def test_bounded_discovery_ignores_dependencies_links_and_deduplicates_subfolders(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = git_repo(root, "first")
            second = git_repo(root, "work/second")
            git_repo(root, "node_modules/unrelated")
            (root / "linked").symlink_to(first, target_is_directory=True)
            nested = first / "src"
            nested.mkdir()
            self.assertEqual(local.discover_checkouts(root), ([first, second], False))
            self.assertEqual(local.discover_checkouts(nested), ([first], False))
            self.assertTrue(local.discover_checkouts(root, max_directories=1)[1])
            with self.assertRaises(local.ProjectError):
                local.discover_checkouts(root / "missing")

    def test_multirepo_preserves_associations_and_rejects_substitution(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = git_repo(root, "first")
            second = git_repo(root, "second")
            local.save_workspace(root, [(first, "test/first"), (second, "test/second")], "fixture")
            before = local.read_config(root)
            self.assertEqual(before["repositories"], ["test/first", "test/second"])
            replacement = git_repo(root, "other", remote="test/first")
            with self.assertRaises(local.ProjectError):
                local.save_workspace(root, [(replacement, "test/first")])
            self.assertEqual(before, local.read_config(root))


def local_admin_fixture(home):
    kit = home / ".local/share/luchtar"
    kit.mkdir(mode=0o700, parents=True)
    shutil.copytree(ROOT / "local-bridge/src", kit / "local-bridge/src",
                    ignore=shutil.ignore_patterns("__pycache__"))
    def git(*args):
        return subprocess.check_output(["/usr/bin/git", "-C", str(kit), *args], text=True).strip()
    git("init", "-qb", "main")
    (kit / ".git").chmod(0o700)
    git("remote", "add", "origin", setup.ORIGIN)
    git("add", ".")
    git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "base")
    sha = git("rev-parse", "HEAD")
    git("update-ref", local.INSTALL_REF, sha)
    git("update-ref", local.INTEGRATED_REF, sha)
    return kit, sha


class ProductionAdministration(unittest.TestCase):
    def test_bridge_preparation_uses_only_the_source_verified_at_opening(self):
        relative = "local-bridge/src/project_os_bridge/maintenance_guard.py"
        identity = "local-bridge/src/project_os_bridge/checkout_identity.py"
        sources = {path: (ROOT / path).read_text() for path in (relative, identity)}
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            helper = root / relative
            helper.parent.mkdir(parents=True)
            unverified = "raise AssertionError('unverified helper executed')\n"
            helper.write_text(unverified)
            providers, ui = Mock(), RecordingUI()
            providers.bridge_runtime.return_value = None
            sha = "a" * 40
            with (patch.object(selector, "ROOT", root),
                  patch.object(local, "distribution_expected", return_value=True),
                  patch.object(local, "managed_revision", return_value=sha) as revision,
                  patch.object(local, "git_document", side_effect=lambda root, sha, path, **kw: sources[path]) as document):
                with self.assertRaisesRegex(ValueError, "fuente operativa"):
                    tui.Administration(selector, providers, ui=ui)
                document.assert_called_with(root, sha, relative, isolated=True)
                helper.write_text(sources[relative])
                origin = root / identity
                origin.write_text(unverified)
                with self.assertRaisesRegex(ValueError, "fuente operativa"):
                    tui.Administration(selector, providers, ui=ui)
                origin.write_text(sources[identity])
                admin = tui.Administration(selector, providers, ui=ui)
                document.assert_called_with(root, sha, identity, isolated=True)
                # An already opened TUI must never load changed checkout code.
                helper.write_text(unverified)
                origin.write_text(unverified)
                revision.return_value = None
                with patch("runpy.run_path", side_effect=AssertionError("late source load")):
                    admin.prepare_bridge()
                    self.assertEqual(admin.checkout_origin(git_repo(root, "fixture")), "test/fixture")
                self.assertEqual(document.call_count, 5)
                providers.execute.assert_not_called()
                self.assertIn("checkout limpio", ui.shown[-1][1][0])

    def test_bridge_preparation_reports_unsearchable_install_guard(self):
        with tempfile.TemporaryDirectory() as folder:
            providers, ui = Mock(), RecordingUI()
            providers.bridge_runtime.return_value = None
            admin = tui.Administration(selector, providers, ui=ui)
            admin.root = Path(folder).resolve()
            guard = admin.root / "local-bridge/.venv-install.guard"
            guard.mkdir(mode=0o700, parents=True)
            journal = guard / "active.json"
            journal.write_bytes(b"fixture install journal")
            guard.chmod(0o600)
            try:
                with patch.object(admin.local, "managed_revision") as revision:
                    admin.prepare_bridge()
                revision.assert_not_called()
                providers.execute.assert_not_called()
                self.assertIn("Estado de instalación sin confirmar", ui.shown[-1][1][0])
            finally:
                guard.chmod(0o700)
            self.assertEqual(journal.read_bytes(), b"fixture install journal")

    def test_bridge_withdrawal_uses_local_admin_even_with_missing_or_unusable_runtime(self):
        native_service = {"linked": True, "active": "inactive", "enabled": False, "pending_job": False}
        cases = (
            (None, True, "runtime_receipt_unverified"),
            ("broken", True, "runtime_receipt_unverified"),
            ("valid", False, "runtime_receipt_unverified"),
            ("valid", True, "instance_or_service_unverified"),
        )
        local_admin = setup.bridge_local
        for receipt, interpreter, reason in cases:
            with self.subTest(receipt=receipt, interpreter=interpreter), tempfile.TemporaryDirectory() as folder:
                root = Path(folder).resolve()
                ui = RecordingUI()
                admin = tui.Administration(selector, setup, ui=ui)
                admin.root = root
                admin.instance = root / "instance"
                admin.instance.mkdir(mode=0o700)
                python = root / "local-bridge/.venv/bin/python"
                python.parent.mkdir(parents=True)
                if interpreter:
                    python.touch(mode=0o600)  # Present but cannot be executed.
                if receipt is not None:
                    path = python.parents[1] / ".project-os-bridge-install.json"
                    path.touch(mode=0o600)
                    path.write_text(json.dumps({"sha": "1" * 40, "wheel_sha256": "2" * 64})
                                    if receipt == "valid" else receipt)

                status_result = {"maintenance_state": "LOCAL_RECOVERY_REQUIRED",
                                 "service": {**native_service, "active": "activating", "pending_job": True}}
                stop_result = {"browser_revoked": True, "service": native_service, "jobs_observed": True}
                failure = {"browser_revoked": True, "service": None, "jobs_observed": False}
                run = Mock(side_effect=[(0, json.dumps(status_result)), (0, json.dumps(stop_result)),
                                        (1, json.dumps(failure))])

                with (patch.object(setup, "reviewed_local_admin", return_value="a" * 40),
                      patch.object(setup, "bridge_local", side_effect=lambda *args: local_admin(*args, run=run)),
                      patch.object(setup, "bridge_action") as installed_action):
                    self.assertEqual(admin.status(), {**status_result, "unavailable": True, "reason": reason})
                    self.assertTrue(admin.action("service", "stop"))
                    self.assertIn("Unidad systemd de usuario detenida.", ui.shown[-1][1])
                    self.assertFalse(admin.action("service", "stop"))
                    self.assertIn("Parada sin confirmar.", " ".join(ui.shown[-1][1]))
                    self.assertNotIn("Unidad systemd de usuario detenida.", ui.shown[-1][1])
                    installed_action.assert_not_called()
                status_cmd, stop_cmd, _ = [invocation.args[0] for invocation in run.call_args_list]
                self.assertEqual(status_cmd[:4], [sys.executable, "-I", "-B", "-c"])
                self.assertEqual(status_cmd[5:], [str(root), "a" * 40, "project_os_bridge.admin", "--root", str(admin.instance),
                                                  "--local-only", "status"])
                self.assertEqual(stop_cmd[-2:], ["service", "stop"])

    def test_withdrawal_does_not_depend_on_executable_but_broken_wheel(self):
        with tempfile.TemporaryDirectory() as folder:
            instance = Path(folder).resolve()
            state = instance / "state"
            state.mkdir(mode=0o700)
            marker = state / "allow-browser"
            marker.touch(mode=0o600)
            kit, sha = local_admin_fixture(instance)
            with (patch.object(setup, "reviewed_local_admin", return_value=sha),
                  patch.object(setup, "bridge_observer", return_value=(Path("/usr/bin/false"), {}))):
                rc, result = setup.bridge_local(kit, instance, "disconnect")
            self.assertEqual(rc, 0)
            self.assertTrue(result["browser_revoked"])
            self.assertFalse(marker.exists())

    def test_local_admin_status_bootstrap_runs_without_installed_bridge(self):
        with tempfile.TemporaryDirectory() as folder:
            instance = Path(folder).resolve()
            (instance / "state").mkdir(mode=0o700)
            kit, sha = local_admin_fixture(instance)
            with patch.object(setup, "reviewed_local_admin", return_value=sha):
                rc, result = setup.bridge_local(kit, instance, "status")
        self.assertEqual(rc, 0)
        self.assertEqual(result, {"browser_marker": False, "maintenance_state": "idle", "service": None})

    def test_sdk_diagnostics_reports_missing_tools_and_native_preparation(self):
        ui = Mock()
        ui.menu.side_effect = ["sdk", "back"]
        admin = tui.Administration(selector, setup, ui=ui)
        with (patch.object(admin, "status", return_value={}), patch.object(admin, "query") as query,
              patch.object(tui.shutil, "which", side_effect=lambda name: "/usr/bin/" + name
                           if name in {"node", "npm", "java"} else None)):
            admin.diagnostics()
        self.assertIn(("sdk", "SDKs y herramientas de build"),
                      [(key, label.partition(" — ")[0]) for key, label in ui.menu.call_args.args[1]])
        title, lines = ui.show.call_args.args
        self.assertEqual(title, "SDKs y herramientas de build")
        self.assertIn("node · en PATH", lines)
        for tool in ("flutter", "javac", "sdkmanager", "gradle"):
            self.assertIn(tool + " · fuera de PATH", lines)
        for guide in ("flutter doctor", "JAVA_HOME", "ANDROID_HOME", "./gradlew", "Expo / React Native"):
            self.assertIn(guide, "\n".join(lines))
        query.assert_not_called()

    @patch.object(setup, "prepare_codex", return_value=True)
    def test_catalog_and_native_sessions(self, prepare):
        self.assertEqual(set(setup.INTEGRATIONS), {"Git y GitHub", "Codex", "Claude Code", "Antigravity CLI", "Local Bridge",
            "Infisical", "Resend", "Google Drive", "Supabase", "Vercel", "Cloudflare", "Netlify", "Firebase", "Sentry",
            "AWS CLI v2", "OCI CLI", "Google Cloud CLI", "Google Play", "ADB"})
        self.assertEqual(setup.NATIVE["Infisical"]["verify"], ("infisical", "login", "status"))
        calls = []
        ok = setup.native_setup("Codex", setup.NATIVE["Codex"], RecordingUI(), root=ROOT,
                                run=lambda args: (calls.append(args) or 0, ""), which=lambda _: True,
                                launch=lambda args: self.fail(f"Unexpected mutating action {args[0]}"))
        self.assertTrue(ok)
        self.assertEqual(calls, [["codex", "--version"], ["codex", "login", "status"]])

    def test_monitor_uses_native_page_or_installed_source_after_rollback(self):
        root = Path("/fixture")
        python = root / "python"
        page = {"project": "/fixture/private-project", "page": 1}
        for revision in ("a"*40, "b"*40):
            run = Mock(return_value=(0, '{"jobs": []}'))
            with (patch.object(setup, "bridge_observer", return_value=(python, {"sha": revision})),
                  patch.object(setup, "reviewed_local_admin", return_value="a"*40),
                  patch.object(setup, "bridge_runtime", return_value=python)):
                self.assertEqual(setup.bridge_local(root, root, "jobs", "--snapshot", "--page",
                                 python=python, page=page, run=run), (0, {"jobs": []}))
            args = run.call_args.args[0]
            self.assertNotIn(page["project"], str(args))
            self.assertEqual(json.loads(run.call_args.kwargs["input_text"]), page)
            self.assertEqual(run.call_args.kwargs["timeout"], 5)
            self.assertIn("-m" if revision == "a"*40 else "-c", args)

    def test_qa_setup_only_queues_the_selected_device_and_never_records(self):
        for device in ("usb", "emulator", "back"):
            with self.subTest(device=device):
                ui, providers = RecordingUI(), Mock()
                admin = tui.Administration(selector, providers, ui=ui)
                admin.instance = ROOT
                recent = {"active": [], "sessions": []}
                responses = [recent]
                actions = ["helper", device]
                if device != "back":
                    responses.append({"job_id": "a"*32})
                    actions.append("back")
                providers.bridge_query.side_effect = responses + [recent]
                ui.menu = Mock(side_effect=actions + ["back"])
                admin.android_qa()
                calls = [c.args[2:] for c in providers.bridge_query.call_args_list]
                self.assertEqual(calls[1:-1], [] if device == "back" else [("qa-helper", device)])
                self.assertIn("helper", dict(ui.menu.call_args_list[0].args[1]))

    def test_qa_setup_distinguishes_checked_existing_new_and_uncertain(self):
        def message(state, text):
            job = dict(label="QA Android · dev.luchtar.window", terminal=True, state=state, log=dict(text=text))
            return " ".join(tui.Administration.qa_lines(job))
        self.assertIn("ya estaba instalado", message("SUCCEEDED", "HELPER_PRESENT"))
        self.assertIn("huella verificada", message("SUCCEEDED", "HELPER_INSTALLED"))
        self.assertIn("sin confirmar", message("INTERRUPTED", "HELPER_INSTALLED"))
        self.assertIn("SDK", message("FAILED", "HELPER_BUILD_FAILED"))
        self.assertIn("conserva", message("FAILED", "HELPER_UNVERIFIED"))

    def test_qa_record_reuses_package_and_confirms_only_on_recording(self):
        providers, ui = Mock(), RecordingUI()
        admin = tui.Administration(selector, providers, ui=ui)
        admin.instance = ROOT
        package = "org.example.app"
        ident = "a" * 32
        info = dict(package=package, duration_ms=3000, elapsed_ms=15032, requested_ms=15000,
                    events=9, events_after_video=6, folder="/private/fixture")
        recent = dict(active=[], sessions=[dict(info, created_at="2026-01-01T00:00:00", job_id="b" * 32)])
        providers.bridge_query.side_effect = [
            recent, dict(job_id=ident), dict(state="QUEUED"),
            dict(state="RUNNING", log={"text": "CONSENT\n"}),
            dict(state="RUNNING", log={"text": "CONSENT\nRECORDING\n"}),
            dict(state="SUCCEEDED", terminal=True, recording=info), recent]
        choices = iter(["usb", package, "15", "back", "back"])

        def choose(title, options, **kwargs):
            choice = next(choices)
            self.assertIn(choice, dict(options))
            if kwargs.get("live") and len(options) == 1:
                for wanted in ("En cola", "Una sola aplicación", "Grabando", "Vídeo parcial", "Vídeo parcial"):
                    lines, _ = asyncio.run(kwargs["live"](lambda: None))
                    self.assertIn(wanted, lines[0])
                self.assertIn("6 eventos posteriores", " ".join(lines))
            return choice

        ui.menu = Mock(side_effect=choose)
        admin.android_qa()
        calls = [c.args[2:] for c in providers.bridge_query.call_args_list]
        self.assertEqual(calls[1], ("qa-record", "usb", package, "15"))
        self.assertEqual(calls[2:-1], [("jobs", "--job", ident, "--stream", "stdout")] * 4)

    def test_qa_does_not_repeat_on_cancel_timeout_or_existing_session(self):
        package = "org.example.app"
        for flow, outcome, count in ((["emulator", "back", "back"], None, 0),
                                     (["emulator", "30"], None, 1),
                                     (["emulator", "30", "back"], {"error": "ANDROID_INACTIVE"}, 1),
                                     (["back"], None, 0)):
            with self.subTest(flow=flow):
                providers, ui = Mock(), RecordingUI()
                admin = tui.Administration(selector, providers, ui=ui)
                admin.instance = ROOT
                active = [dict(package=package, job_id="b" * 32, state="RUNNING")] if len(flow) == 1 else []
                recent = dict(active=active, sessions=[])
                providers.bridge_query.side_effect = [recent, outcome if count else recent, recent]
                ui.menu, ui.entry = Mock(side_effect=flow), Mock(return_value=package)
                admin.android_qa()
                calls = [c.args[2:] for c in providers.bridge_query.call_args_list if c.args[2] == "qa-record"]
                self.assertEqual(calls, [("qa-record", "emulator", package, "30")] * count)
                if active:
                    self.assertNotIn("usb", dict(ui.menu.call_args.args[1]))
                if count:
                    self.assertTrue(ui.shown)

    def test_qa_legacy_unverified_and_failed_sessions_never_claim_completion(self):
        lines = tui.Administration.qa_lines
        legacy = dict(package="org.example.app", duration_ms=1000, elapsed_ms=2000, events=0, folder="/fixture")
        self.assertIn("desconocida", lines(dict(recording=legacy))[0])
        self.assertIn("completo", lines(dict(recording=dict(legacy, requested_ms=1000)))[0])
        self.assertIn("comprobar", lines(dict(recording={"unverified": True}))[0])
        self.assertIn("ADB", lines(dict(terminal=True, error="ANDROID_TIMEOUT"))[0])
        self.assertIn("rechazado", lines(dict(terminal=True, log={"text": "ANDROID_CONSENT_DENIED"}))[0])
        self.assertIn("sin confirmar", lines(dict(terminal=True, log={"text": "COMPLETE {}"}))[0])

    def test_job_monitor_reads_without_connected_browser_or_project_registry(self):
        ui = RecordingUI()
        providers = Mock()
        admin = tui.Administration(selector, providers, ui=ui)
        admin.instance = ROOT  # Only existence is probed. No real config or state is read.
        job = {"job_id": "a" * 32, "type": "terminal", "state": "QUEUED", "label": "Fixture", "cwd_overlap": True,
               "cwd": "/synthetic/folder", "created_at": "2026-12-08T00:00:00+00:00", "started_at": None}
        page = {"jobs": [job], "slots": 7, "running": 0, "unconfirmed": 1, "states": {"terminal": ["QUEUED"], "maintenance": []}}
        page.update(counts={"terminal": {"QUEUED": 1}, "maintenance": {}}, total=1, page=0, more=False)
        page["resources"] = {"bridge": {"cpu_percent": 1.5, "rss_mib": 1190.7},
                             "jobs": {"cpu_percent": None, "rss_mib": 3.0}}
        providers.bridge_local.return_value = (0, page)
        providers.bridge_query.return_value = job
        selections = iter([(job["type"], job["job_id"]), "details", "back", "back"])

        def choose(title, options, **kwargs):
            choice = next(selections)
            if kwargs.get("live") and isinstance(choice, tuple):
                descriptions, options = asyncio.run(kwargs["live"](lambda: None))
                self.assertIn("Ocupación 1/7", descriptions[0])
                self.assertIn("Slots libres 6", descriptions[0])
                self.assertTrue(any("Bridge y túneles" in line and "1190,7 MiB" in line for line in descriptions))
                self.assertTrue(any("Jobs globales" in line and "sin dato" in line for line in descriptions))
                self.assertIn("QUEUED (cwd solapado)", dict(options)[choice])
                self.assertIn("Fixture · /synthetic/folder", dict(options)[choice])
            return choice

        ui.menu = Mock(side_effect=choose)
        admin.monitor()
        self.assertEqual(providers.bridge_local.call_args.args[2:], ("jobs", "--snapshot", "--page"))
        self.assertEqual(providers.bridge_query.call_args.args[2:], ("jobs", "--job", job["job_id"]))


    def test_monitor_without_instance_can_filter_origin_and_agent(self):
        ui = RecordingUI()
        providers = Mock()
        admin = tui.Administration(selector, providers, ui=ui)
        admin.instance = ROOT / "unused-test-instance"
        admin.admin_command = Mock(return_value=["verified"])
        job = dict(job_id="a" * 32, type="terminal", label="test", state="SUCCEEDED", cwd="/demo",
                   created_at="2026-12-08T00:00:00+00:00", started_at=None, agent="agy", origin="local",
                   requested_model="gemini-medium", requested_effort="medium", observed_model="gemini-medium",
                   preflight_effort="medium")
        page = dict(jobs=[job], counts=dict(terminal={}, maintenance={}), running=0, unconfirmed=0,
                    page=0, slots=7, total=1, more=False, states=dict(terminal=[], maintenance=[]))
        providers.probe.return_value = (0, json.dumps(page))
        choices = iter(["agent", "agy", "origin", "local", "back"])
        def choose(title, options, **kwargs):
            choice = next(choices)
            if choice == "back":
                _, rows = asyncio.run(kwargs["live"](lambda: None))
                text = dict(rows)[("terminal", job["job_id"])]
                self.assertIn("Observado gemini-medium / sin confirmar", text)
                self.assertIn("Esfuerzo previo medium", text)
            return choice
        ui.menu = Mock(side_effect=choose)
        admin.monitor()
        providers.bridge_query.assert_not_called()
        filters = json.loads(providers.probe.call_args.kwargs["input_text"])
        self.assertEqual((filters["agent"], filters["origin"]), ("agy", "local"))
        admin.admin_command.assert_called_once_with("jobs", "--snapshot", "--page", expected_local=True)

    def test_job_monitor_groups_repositories_by_project_even_when_named_all(self):
        ui, providers = Mock(), Mock()
        admin = tui.Administration(selector, providers, ui=ui)
        admin.instance = ROOT
        rows = [dict(job_id=repo, type="terminal", state="SUCCEEDED", label="Test", cwd="/work/" + repo,
                     project="all", created_at="2026-12-08T00:00:00+00:00", started_at=None) for repo in ("web", "api")]
        page = dict(jobs=rows, projects={"all": 2}, slots=7, running=0, unconfirmed=0, states={"terminal": ["SUCCEEDED"],
                    "maintenance": []}, counts={"terminal": {"SUCCEEDED": 2}, "maintenance": {}}, total=2, page=0, more=False)
        providers.bridge_local.return_value = (0, page)
        actions = iter(["project", "all", "back"])

        def choose(title, options, **kwargs):
            action = next(actions)
            if title == "Filtrar por proyecto":
                self.assertEqual(options, [((), "Todos"), ("", "Sin proyecto"), ("all", "all · 2 repositorios")])
            else:
                _, options = asyncio.run(kwargs["live"](lambda: None))
                request = providers.bridge_local.call_args.kwargs["page"]
                self.assertEqual(request["project"], None if action == "project" else "all")
                self.assertNotIn("roots", request)
                for repo in ("web", "api"):
                    self.assertIn("all · /work/" + repo, dict(options)[("terminal", repo)])
            return action

        ui.menu.side_effect = choose
        admin.monitor()
        providers.bridge_query.assert_not_called()

    def test_job_monitor_follows_focused_id_through_admission_and_read_failure(self):
        ui = RecordingUI()
        providers = Mock()
        admin = tui.Administration(selector, providers, ui=ui)
        admin.instance = ROOT
        admin.job_detail = Mock()

        jobs = [dict(job_id=str(n), type="terminal", state="SUCCEEDED", label=f"Fixture {n}",
                     cwd=None, created_at=f"2026-12-08T00:00:{n:02}+00:00", started_at=None)
                for n in range(12, 0, -1)]
        snapshot = dict(jobs=jobs[1:], slots=7, running=0, unconfirmed=0,
                        states=dict(terminal=["SUCCEEDED", "FAILED"], maintenance=[]))
        def respond(visible, index, total):
            providers.bridge_local.return_value = (0, dict(snapshot, jobs=visible, page=index, total=total,
                more=index == 0 and total > 10, counts={"terminal": {"SUCCEEDED": total}, "maintenance": {}}))

        respond(jobs[1:11], 0, 11)
        selected = ("terminal", "2")

        def ids(options):
            return [key[1] for key, _ in options if isinstance(key, tuple)]

        def watch_admission(live):
            _, options = asyncio.run(live(lambda: None))
            self.assertEqual(ids(options), [str(n) for n in range(11, 1, -1)])
            respond(jobs[10:], 1, 12)
            summary, options = asyncio.run(live(lambda: selected))
            request = providers.bridge_local.call_args.kwargs["page"]
            self.assertEqual((request["status"], request["focus"]), ("SUCCEEDED", "2"))
            self.assertEqual(ids(options), ["2", "1"])
            self.assertIn("Página 2 · 2 visibles", " ".join(summary))
            return selected

        def watch_exclusion(live):
            respond(jobs[-1:], 1, 11)
            _, options = asyncio.run(live(lambda: selected))
            self.assertEqual(ids(options), ["1"])
            self.assertEqual(options[0][0], "refresh")
            providers.bridge_local.return_value = (1, {})
            summary, options = asyncio.run(live(lambda: "refresh"))
            self.assertIn("Datos de Jobs desactualizados", summary[0])
            self.assertIn("No se pudo actualizar Job Monitor", summary[1])
            self.assertEqual(ids(options), ["1"])
            respond(jobs[-1:], 1, 11)
            summary, _ = asyncio.run(live(lambda: "refresh"))
            self.assertNotIn("desactualizados", " ".join(summary))
            return "back"

        def scenario():
            def open_state(options, kw):
                asyncio.run(kw["live"](lambda: "state"))
                return "state"

            def select_state(options, kw):
                self.assertIn(("SUCCEEDED", "SUCCEEDED"), options)
                return "SUCCEEDED"

            yield open_state
            yield select_state
            yield lambda options, kw: watch_admission(kw["live"])

            def previous(options, kw):
                self.assertEqual(kw["focus"], selected)
                self.assertEqual(ids(options), ["2", "1"])
                return "prev"

            def following(options, kw):
                respond(jobs[:10], 0, 12)
                _, options = asyncio.run(kw["live"](lambda: "prev"))
                self.assertEqual(providers.bridge_local.call_args.kwargs["page"]["page"], 0)
                self.assertEqual(ids(options), [str(n) for n in range(12, 2, -1)])
                return "next"

            yield previous
            yield following
            yield lambda options, kw: watch_exclusion(kw["live"])

        steps = scenario()
        ui.menu = Mock(side_effect=lambda title, options, **kw: next(steps)(options, kw))
        admin.monitor()
        admin.job_detail.assert_called_once()
        self.assertEqual(admin.job_detail.call_args.args, ("2",))


class CleanInstallRegressions(unittest.TestCase):
    def test_gh_custom_xdg_path_and_symlink_refusal(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder) / "home"
            home.mkdir(mode=0o700)
            custom = Path(folder) / "xdg"
            with patch.object(Path, "home", return_value=home), patch.dict(os.environ, {
                    "XDG_CONFIG_HOME": str(custom), "GH_CONFIG_DIR": ""}):
                self.assertFalse(setup.prepare_native_gh(None, verify_only=True))
                self.assertFalse(custom.exists())
                self.assertTrue(setup.prepare_native_gh(RecordingUI()))
                directory = custom / "gh"
                self.assertEqual(directory.stat().st_mode & 0o777, 0o700)
                directory.rmdir()
                other = home / "other"
                other.mkdir()
                other.chmod(0o755)  # Fixture mode independent of the operator's umask.
                directory.symlink_to(other, target_is_directory=True)
                self.assertFalse(setup.prepare_native_gh(RecordingUI()))
                self.assertEqual(other.stat().st_mode & 0o777, 0o755)

    def test_github_prepared_before_auth_and_verify_is_read_only(self):
        provider = setup.NATIVE["GitHub CLI"]
        order = []
        def run(args):
            order.append(tuple(args))
            return 0, ""
        def prepare(*args, **kwargs):
            order.append(("prepare", kwargs.get("verify_only", False)))
            return True
        with patch.object(setup, "prepare_native_gh", side_effect=prepare), \
                patch.object(setup, "github_https_ready", return_value=True):
            self.assertTrue(setup.native_setup("GitHub CLI", provider, RecordingUI(), root=ROOT,
                            run=run, launch=lambda _: self.fail("Unexpected login"), which=lambda _: "/usr/bin/gh"))
            self.assertLess(order.index(("prepare", False)), order.index(provider["verify"]))
            order.clear()
            self.assertTrue(setup.native_verify("GitHub CLI", provider, RecordingUI(), root=ROOT, run=run))
            self.assertEqual(order[0], ("prepare", True))

    def test_infisical_machine_private_inputs_use_only_configured_https_transport(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(Path, "home", return_value=Path(folder)):
            values = dict(zip(setup.INFISICAL_MACHINE_KEYS, ("https://eu.infisical.com",
                          "fixture-id", "fixture-secret")))
            ui = RecordingUI()
            ui.menu = Mock(return_value="https://eu.infisical.com")
            ui.entry = Mock(side_effect=["fixture-id", "fixture-secret"])
            before = dict(os.environ)
            with (patch.object(setup.subprocess, "run") as run,
                  patch.object(setup, "infisical_json", return_value={"accessToken": "fixture-access"}) as https,
                  patch.dict(os.environ, {"PATH": folder})):
                self.assertEqual(setup.configure_infisical_machine(ui, "default"), "machine")
                self.assertIn("Luchtar confirmará Universal Auth", str(ui.confirmations))
                self.assertIn("Luchtar guardará únicamente los inputs nativos", str(ui.confirmations))
                self.assertNotIn("Project OS", str(ui.confirmations))
                https.assert_called_once_with("https://eu.infisical.com", "/api/v1/auth/universal-auth/login",
                                              payload={"clientId": "fixture-id", "clientSecret": "fixture-secret"})
                run.assert_not_called()
            self.assertEqual(dict(os.environ), before)
            self.assertEqual(setup.read_infisical_machine(), values)
            self.assertEqual(setup.infisical_machine_path().stat().st_mode & 0o777, 0o600)
            self.assertNotIn("fixture-secret", str(ui.shown))
            ui.menu = Mock(return_value="https://app.infisical.com")
            ui.entry = Mock(side_effect=["other", "other-secret"])
            with patch.object(setup, "infisical_json", return_value={}):
                self.assertIsNone(setup.configure_infisical_machine(ui, "default"))
            self.assertEqual(setup.read_infisical_machine(), values)
            self.assertTrue(setup.native_disconnect("Infisical", setup.NATIVE["Infisical"], ui,
                                                    root=ROOT, account="default"))
            self.assertIn("guardados por Luchtar", str(ui.confirmations))
            self.assertNotIn("Project OS", str(ui.confirmations))
            self.assertIsNone(setup.read_infisical_machine())

    def test_infisical_rejects_unverified_browser_and_unsafe_domains(self):
        for principal in (42, "unknown", "user"):
            reply = {"principalType": principal, "status": "authenticated", "verification": {"state": "unknown"}}
            self.assertEqual(setup.infisical_user_status(lambda _: (0, json.dumps({"sessions": [reply]}))),
                             "unconfirmed")
        for bad in ("http://example.com", "https://user:password@example.com", "https://example.com/api",
                    "https://@example.invalid", "https://a\u00a0b.invalid", "https://a\\b.invalid"):
            self.assertIsNone(setup.https_origin(bad))

    def test_adb_disconnect_guards_job_admission_after_confirmation(self):
        with tempfile.TemporaryDirectory() as home, patch.object(Path, "home", return_value=Path(home)):
            ui = Mock()
            admin = tui.Administration(selector, setup, ui=ui)
            directory = admin.instance / "service" / "maintenance"
            directory.mkdir(mode=0o700, parents=True)
            idle = dict(jobs_unverified=False, active_jobs=0, unconfirmed_process_trees=0)
            header = "List of devices attached\n"
            row = "host:5555 device transport_id:1\n"

            def observe(args, **kwargs):
                if args[1] == "disconnect":
                    with self.assertRaises(BlockingIOError), setup.private_lock(directory / "lock"):
                        pass
                    return 0, ""
                self.assertEqual(args, ["adb", "devices", "-l"])
                return 0, header + (row if probe.call_count < 4 else "")

            for override in ({"active_jobs": 1}, {"unconfirmed_process_trees": 1},
                             {"jobs_unverified": True}, {"unavailable": True}, {}):
                ui.menu.side_effect = ["disconnect", "back"]
                with (self.subTest(override=override),
                      patch.object(setup, "native_detect", return_value="Instalado"),
                      patch.object(setup, "probe", side_effect=observe) as probe,
                      patch.object(admin, "status", return_value=idle | override) as status):
                    admin.native("ADB")
                    status.assert_called_once()
                    if override:
                        self.assertEqual(probe.call_count, 1)
                        self.assertIn("Jobs activos", str(ui.show.call_args))
                    else:
                        self.assertEqual(probe.call_count, 4)
                        self.assertIn("confirmada", str(ui.show.call_args))
                    with setup.private_lock(directory / "lock"):
                        pass

    def test_native_menu_separates_intents(self):
        ui = Mock()
        ui.menu.side_effect = ["configure", "repair", "verify", "disconnect", "back"]
        admin = tui.Administration(selector, setup, ui=ui)
        with patch.object(setup, "native_detect", return_value="Instalado"), \
                patch.object(setup, "native_session_state", return_value="Sesión verificada"), \
                patch.object(setup, "native_setup", return_value=True) as configure, \
                patch.object(setup, "native_verify") as verify, patch.object(setup, "native_disconnect") as disconnect:
            admin.native("Codex")
        self.assertEqual([call.kwargs["edit"] for call in configure.call_args_list], [False, True])
        self.assertEqual([label.partition(" — ")[0] for _, label in ui.menu.call_args.args[1]],
                         ["Configurar", "Reconectar", "Verificar", "Desconectar", "Consultar versiones",
                          "Delegaciones de ChatGPT", "Guías oficiales", "Volver"])
        verify.assert_called_once()
        disconnect.assert_called_once()

    @unittest.skipIf(os.getuid() == 0, "Native operator required")
    def test_host_and_network_diagnostics_without_instance_or_wheel(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder).resolve()
            kit, sha = local_admin_fixture(home)
            missing = home / "absent"
            with patch.object(setup, "reviewed_local_admin", return_value=sha):
                for section in ("host", "runtime", "service", "network"):
                    result = setup.bridge_local_diagnostics(kit, missing, section)
                    self.assertEqual(result["scope"], "local")
                    self.assertEqual(result["status"], "observed", section)
                jobs = setup.bridge_local_diagnostics(kit, missing, "jobs")
                self.assertEqual(jobs["reason"], "reviewed_runtime_required")
                self.assertFalse(missing.exists())


    def test_github_configure_repairs_without_permission_instruction_or_extra_confirmation(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(Path, "home", return_value=Path(folder)):
            directory = Path(folder) / "gh"
            directory.mkdir(mode=0o700)
            (directory / "hosts.yml").touch(mode=0o600)
            directory.chmod(0o777)
            ui = RecordingUI(False)
            with patch.dict(os.environ, {"GH_CONFIG_DIR": str(directory)}), \
                    patch.object(setup, "github_https_ready", return_value=True):
                self.assertTrue(setup.native_setup("GitHub CLI", setup.NATIVE["GitHub CLI"],
                    ui, root=ROOT, run=lambda _: (0, ""), which=lambda _: "/usr/bin/gh",
                    launch=lambda _: self.fail("Existing session must not be replaced")))
            self.assertEqual(directory.stat().st_mode & 0o777, 0o700)

    def test_github_rejects_git_directory_and_unsafe_config_file(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(Path, "home", return_value=Path(folder)):
            home = Path(folder)
            repo = home / "repo"
            (repo / ".git").mkdir(parents=True)
            directory = repo / "gh"
            with patch.dict(os.environ, {"GH_CONFIG_DIR": str(directory)}):
                self.assertFalse(setup.prepare_native_gh(RecordingUI(), approved=True))
                self.assertFalse(directory.exists())
            directory = home / "gh"
            directory.mkdir(mode=0o700)
            outside = home / "other.yml"
            outside.touch(mode=0o600)
            (directory / "config.yml").symlink_to(outside)
            with patch.dict(os.environ, {"GH_CONFIG_DIR": str(directory)}):
                self.assertFalse(setup.prepare_native_gh(RecordingUI(), approved=True))
            self.assertEqual(outside.stat().st_mode & 0o777, 0o600)

    def test_infisical_configuration_can_add_machine_with_existing_user(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(Path, "home", return_value=Path(folder)):
            ui = RecordingUI()
            ui.menu = Mock(side_effect=["machine", "https://eu.infisical.com"])
            ui.entry = Mock(side_effect=["default", "fixture-id", "fixture-secret"])
            with patch.object(setup, "infisical_access", return_value=("https://eu.infisical.com", "fixture-access")), \
                    patch.object(setup, "infisical_profiles", return_value=["personal"]):
                self.assertTrue(setup.native_setup("Infisical", setup.NATIVE["Infisical"],
                    ui, root=ROOT, run=lambda _: (0, ""), which=lambda _: "/usr/bin/infisical",
                    launch=lambda _: self.fail("User session must not be replaced")))
            self.assertIsNotNone(setup.private_infisical_machine())

    def test_infisical_malformed_private_inputs_do_not_block_user_or_repair(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(Path, "home", return_value=Path(folder)):
            path = setup.infisical_machine_path()
            path.parent.mkdir(parents=True, mode=0o700)
            path.touch(mode=0o600)
            path.write_text("malformed\n")
            ui = RecordingUI()
            with patch.object(setup, "infisical_user_status", return_value="verified") as user:
                self.assertFalse(setup.native_verify("Infisical", setup.NATIVE["Infisical"], ui, root=ROOT, account="default"))
                user.assert_not_called()
                self.assertTrue(setup.native_verify("Infisical", setup.NATIVE["Infisical"], ui, root=ROOT, account="browser:personal"))
            self.assertIn("Autenticación sin confirmar", str(ui.shown))
            ui.menu = Mock(return_value="https://eu.infisical.com")
            ui.entry = Mock(side_effect=["fixture-id", "fixture-secret"])
            with patch.object(setup, "infisical_access", return_value=("https://eu.infisical.com", "fixture-access")):
                self.assertEqual(setup.configure_infisical_machine(ui, "default", reuse=True), "machine")
            self.assertEqual(setup.read_infisical_machine()["INFISICAL_DOMAIN"], "https://eu.infisical.com")
            path.chmod(0o644)
            self.assertFalse(setup.native_disconnect("Infisical", setup.NATIVE["Infisical"], ui, root=ROOT, account="default"))
            self.assertTrue(path.exists())

    def test_local_resource_lines_handle_missing_metrics_and_retained_runtime(self):
        self.assertEqual(tui.resource_lines({}), [])
        self.assertEqual(tui.resource_lines({"resources": None}), ["CPU y RAM · Muestra no disponible"])
        metrics = {"resources": {"bridge": {"cpu_percent": 3.4, "rss_mib": 1200.0},
                                 "jobs": {"cpu_percent": 201.8, "rss_mib": 95.1}}}
        lines = tui.Administration.diagnostic_lines(metrics)
        self.assertIn("3,4 %", lines[0])
        self.assertIn("201,8 %", lines[1])
        self.assertEqual(lines, tui.resource_lines(metrics))
        self.assertNotIn("cpu_percent", str(lines))

    def test_diagnostics_display_native_states_without_json_dump(self):
        self.assertEqual(tui.state_row("Servicio local", "failed"), "× Servicio local · Error")
        lines = tui.Administration.diagnostic_lines({"active": "failed", "supervisor": {
            "last_startup_stage": "tls", "last_bridge_exit": {"phase": "startup", "code": 2}}})
        self.assertIn("Estado del servicio: Error", lines)
        self.assertIn("  Última fase de fallo: tls", lines)
        self.assertIn("    code: 2", lines)


class ContextualBridgeMenu(unittest.TestCase):
    def state(self, **overrides):
        return {"prepared": True, "browser_global": True, "browser_enabled": True, "browser_marker": True,
                "revision": "a" * 40, "service": {"active": "active", "pending_job": False},
                "maintenance_enabled": True, "maintenance_state": "idle", **overrides}

    def admin(self, choices, *, consent=True):
        ui = RecordingUI(consent)
        ui.menu = Mock(side_effect=choices)
        return tui.Administration(selector, setup, ui=ui), ui

    def test_retained_runtime_keeps_diagnostics_and_withdrawal_without_tunnel_commands(self):
        primary = "https://api.openai.com/v1/mcp/tunnel_one"
        for extra in ([], [primary + "_two"]):
            admin, ui = self.admin(["diagnose", "disconnect", "back"])
            with (self.subTest(extra=extra), patch.object(admin, "status", return_value=self.state()),
                  patch.object(admin, "query", return_value={"primary": primary, "extra": extra}),
                  patch.object(admin, "diagnostics") as diagnostics, patch.object(admin, "action") as action):
                admin.bridge()
                options = dict(ui.menu.call_args.args[1])
                self.assertIn("disconnect", options)
                self.assertIn("diagnose", options)
                self.assertFalse(any(key.endswith("-tunnel") for key in options))
                diagnostics.assert_called_once()
                action.assert_called_once_with("service", "stop")

    one = "https://api.openai.com/v1/mcp/tunnel_one"
    two = one + "_two"

    @staticmethod
    def row(state="running", browser=True, name="Trabajo"):
        return {"state": state, "name": name, "enabled": state in ("running", "retrying"), "browser": browser}

    def test_single_tunnel_opens_its_own_controls_even_with_active_jobs(self):
        admin, ui = self.admin([self.one, "stop-tunnel", "back", "back"])
        with (patch.object(admin, "status", return_value=self.state(active_jobs=1)),
              patch.object(admin, "query", return_value={self.one: self.row()}),
              patch.object(admin, "action") as action):
            admin.bridge()
        root, detail = ui.menu.call_args_list[:2]
        self.assertEqual(list(dict(root.args[1])), [self.one, "advanced", "add-tunnel", "versions", "back"])
        self.assertEqual(dict(root.args[1])[self.one], "Trabajo · En ejecución · Browser autorizado")
        self.assertEqual(list(dict(detail.args[1]).values()),
                         ["Verificar", "Detener", "Quitar permiso", "Diagnóstico del túnel", "Opciones avanzadas", "Volver"])
        action.assert_called_once_with("control-tunnel", "a" * 40, "stop", self.one)

    def test_mixed_tunnels_only_offer_individual_changes(self):
        rows = {self.one: self.row(browser=False), self.two: self.row("stopped", name="Otro")}
        for url, op in ((self.one, "grant"), (self.two, "revoke"), (self.one, "stop"), (self.two, "start")):
            admin, ui = self.admin([url, op + "-tunnel", "back", "back"])
            with (self.subTest(op=op), patch.object(admin, "status", return_value=self.state(active_jobs=1)),
                  patch.object(admin, "query", return_value=rows), patch.object(admin, "action") as action):
                admin.bridge()
            root, detail = ui.menu.call_args_list[:2]
            self.assertEqual(list(dict(root.args[1])), [self.one, self.two, "diagnose-tunnel", "advanced",
                                                      "add-tunnel", "verify-tunnel", "versions", "back"])
            self.assertIn(op + "-tunnel", dict(detail.args[1]))
            action.assert_called_once_with("control-tunnel", "a" * 40, op, url)

    def test_group_controls_require_unanimity_per_axis_and_confirm_the_exact_list(self):
        for first, state, browser, operations in (
                (self.row(), "running", True, {"stop", "revoke"}),
                (self.row("stopped", False), "stopped", False, {"start", "grant"}),
                (self.row(), "running", False, {"stop"}), (self.row(), "stopped", True, {"revoke"}),
                (self.row(), "retrying", True, {"revoke"}), (self.row(), "stopping", True, {"revoke"}),
                (self.row(), "unknown", True, {"revoke"})):
            rows = {self.one: first, self.two: self.row(state, browser, "Otro")}
            for op in operations:
                admin, ui = self.admin([op + "-tunnel", "back"])
                with (self.subTest(state=state, browser=browser, op=op),
                      patch.object(admin, "status", return_value=self.state()),
                      patch.object(admin, "query", return_value=rows), patch.object(admin, "action") as action):
                    admin.bridge()
                options = dict(ui.menu.call_args_list[0].args[1])
                self.assertEqual({op for op in ("start", "stop", "grant", "revoke") if op + "-tunnel" in options},
                                 operations)
                self.assertEqual(ui.confirmations[0][1][:-1], [self.one, self.two])
                action.assert_called_once_with("control-tunnel", "a" * 40, op, "--all", self.one, self.two)

    def test_review_and_cancel_never_modify_clients(self):
        rows = {self.one: self.row(browser=False), self.two: self.row(browser=False)}
        admin, ui = self.admin(["grant-tunnel", "stop-tunnel", "back"], consent=False)
        with (patch.object(admin, "status", return_value=self.state()),
              patch.object(admin, "query", return_value=rows), patch.object(admin, "action") as action):
            admin.bridge()
        action.assert_not_called()
        self.assertEqual(len(ui.confirmations), 2)

    def test_transitions_jobs_and_fences_never_offer_an_unavailable_group_change(self):
        admin, _ = self.admin([])
        rows = [self.row("stopped", False)] * 2
        for status in (self.state(maintenance_state="RUNNING"), self.state(reconnect_fenced=True, active_jobs=1),
                       self.state(service={"active": "activating", "pending_job": True}),
                       self.state(service={"active": "inactive"}, active_jobs=1)):
            self.assertFalse(admin.tunnel_controls(status, rows))
        self.assertEqual(admin.tunnel_controls(self.state(active_jobs=1, browser_global=False), rows),
                         [("start-tunnel", "Iniciar todos")])
        self.assertIn(("stop-tunnel", "Detener"), admin.tunnel_controls(self.state(), [self.row("retrying")]))

    def test_verify_and_diagnose_one_or_all_are_scoped_and_read_only(self):
        rows = {self.one: self.row(), self.two: self.row("stopped", False, "Personal")}
        results = {self.one: self.row("failed"), self.two: rows[self.two]}
        admin, ui = self.admin(["verify-tunnel", "diagnose-tunnel", self.one, "verify-tunnel",
                                "diagnose-tunnel", "back", "back"])
        def query(op, *args):
            if op == "diagnostics":
                self.assertEqual(args, ("service",))
                return {"status": "observed", "data": {"active": "active", "supervisor": {
                    "status": "observed", "last_startup_stage": "worker", "last_tunnel_exit_code": 77,
                    "last_worker_failure": {"phase": "dispatch", "kind": "sqlite_busy"},
                    "last_bridge_exit": {"phase": "running", "code": 1}}}}
            return results if op == "verify-tunnel" else rows
        with (patch.object(admin, "status", return_value=self.state()),
              patch.object(admin, "query", side_effect=query) as observed, patch.object(admin, "action") as action):
            admin.bridge()
        action.assert_not_called()
        observed.assert_any_call("verify-tunnel", self.one)
        observed.assert_any_call("verify-tunnel")
        self.assertEqual(len(ui.shown), 4)
        for index, (_, lines) in enumerate(ui.shown):
            self.assertEqual("Servicio compartido" in str(lines), index in (1, 3))
            self.assertEqual("worker" in str(lines), index in (1, 3))
            self.assertEqual("despacho · SQLite ocupado" in str(lines), index in (1, 3))
            self.assertNotIn("77", str(lines))  # A client exit cannot be attributed to this tunnel.
            self.assertIn("Trabajo · En ejecución · Falló", str(lines))
            self.assertEqual("Personal · Detenido" in str(lines), index < 2)
            self.assertEqual("Revisa la CA" in str(lines), index in (1, 3))

    def test_no_clients_and_lost_observation_are_actionable_without_stale_grants(self):
        admin, ui = self.admin([])
        status = self.state(browser_connection="2026-01-01", service={"active": "failed"})
        view, options = admin.bridge_view(status, {}, None, False)
        self.assertEqual(list(dict(options)), ["advanced", "add-tunnel", "versions", "back"])
        self.assertIn("Falló el servicio", " ".join(view))
        _, detail = admin.bridge_view(status, {}, self.one, False)
        self.assertEqual(detail, [("back", "Volver")])
        with patch.object(admin, "query", return_value=None):
            admin.tunnel_report(self.one, diagnose=True)
        self.assertIn("sin confirmar", str(ui.shown))
        self.assertIn("sin verificar", str(ui.shown))

    def test_normal_stop_is_separate_from_emergency(self):
        admin, ui = self.admin(["advanced", "pause", "back", "back"])
        with (patch.object(admin, "status", return_value=self.state()),
              patch.object(admin, "query", return_value={}), patch.object(admin, "action") as action):
            admin.bridge()
        root, advanced = ui.menu.call_args_list[:2]
        self.assertFalse({"pause", "disconnect", "refresh"} & dict(root.args[1]).keys())
        self.assertTrue({"pause", "disconnect"} <= dict(advanced.args[1]).keys())
        action.assert_called_once_with("pause", "a" * 40)

    def test_credential_changes_need_idle_confirmed_stop(self):
        admin, ui = self.admin([])
        stopped = self.state(service={"active": "inactive", "pending_job": False})
        with patch.object(admin, "action", return_value=True) as action:
            for state in (self.state(active_jobs=1), dict(stopped, active_jobs=1)):
                admin.tunnel_credentials("add-tunnel", state, None)
            action.assert_not_called()
            with patch.object(admin, "status", return_value=self.state()):
                admin.tunnel_credentials("add-tunnel", self.state(), None)
                action.assert_called_once_with("pause", "a" * 40)
            with patch.object(admin, "status", return_value=stopped):
                admin.tunnel_credentials("add-tunnel", self.state(), None)
                action.assert_called_with("add-tunnel")
            for operation in ("renew-tunnel", "remove-tunnel"):
                admin.tunnel_credentials(operation, stopped, self.one)
                action.assert_called_with(operation, self.one)

    @unittest.skipUnless(sys.platform == "linux", "WSL file notifications")
    def test_list_and_detail_update_on_atomic_notification_and_stop_watching_on_exit(self):
        async def check_menu(_title, options, *, descriptions, live, watch, **_):
            event = asyncio.Event()
            with watch(event):
                path = admin.instance / "state"
                (path / "unrelated").touch()
                await asyncio.sleep(.02)
                self.assertFalse(event.is_set())
                for url in rows:
                    rows[url] = self.row("stopped", False)
                (path / "unrelated").replace(path / "tunnel-controls.json")
                await asyncio.wait_for(event.wait(), 2)
                info, new = await live(lambda: self.one)
                self.assertIn("stop-tunnel", dict(options))
                self.assertIn("start-tunnel", dict(new))
                self.assertIn("Detenido", str(info) if detail else str(new))
                self.assertNotIn("refresh", dict(new))
            event.clear()
            (path / "tunnel-controls.json").unlink()
            await asyncio.sleep(.02)
            self.assertFalse(event.is_set())
            return "back"

        with tempfile.TemporaryDirectory() as folder:
            admin, ui = self.admin([])
            admin.instance = Path(folder)
            (admin.instance / "state").mkdir()
            ui.menu.side_effect = lambda *args, **kwargs: asyncio.run(check_menu(*args, **kwargs))
            for detail in (False, True):
                rows = {self.one: self.row(), self.two: self.row(name="Otro")}
                with (patch.object(admin, "status", return_value=self.state()),
                      patch.object(admin, "query", return_value=rows), patch.object(admin, "action") as action):
                    admin.bridge(self.one if detail else None)
                action.assert_not_called()

    def test_valid_runtime_without_service_guides_resume_without_reinstall(self):
        admin, ui = self.admin([])
        with tempfile.TemporaryDirectory() as folder:
            admin.root = Path(folder)
            admin.instance = admin.root / "instance"
            (admin.root / "local-bridge/.venv").mkdir(parents=True)
            python = "/fixture/python"
            with (patch.object(admin, "python", return_value=python),
                  patch.object(setup, "execute", return_value=1) as execute,
                  patch.object(admin.local, "distribution_gate") as standalone):
                self.assertFalse(admin.update())
                self.assertIn("Local Bridge → Configurar", str(ui.shown))
                standalone.assert_not_called()
                execute.assert_not_called()
                admin.prepare_bridge()
                execute.assert_called_once_with([python, "-I", "-m", "project_os_bridge.setup_instance",
                                                 "--root", str(admin.instance), "--guided"])

    def test_bridge_configure_retries_initial_journal_with_partial_runtime(self):
        admin, ui = self.admin(["configure", "back"])
        with tempfile.TemporaryDirectory() as folder:
            admin.root = Path(folder)
            admin.instance = admin.root / "instance"
            bridge = admin.root / "local-bridge"
            (bridge / ".venv").mkdir(parents=True)
            guard = bridge / ".venv-install.guard"
            guard.mkdir(mode=0o700)
            (guard / "active.json").touch(mode=0o600)
            sha = "a" * 40
            with (patch.object(admin, "status", return_value={}),
                  patch.object(admin, "python", return_value=None),
                  patch.object(ui, "confirm", return_value=True) as consent,
                  patch.object(admin.local, "managed_revision", return_value=sha) as revision,
                  patch.object(admin.local, "approved_bootstrap", side_effect=AssertionError("CI belongs to installer")),
                  patch.object(setup, "execute", return_value=1) as execute):
                admin.bridge()
            revision.assert_called_once_with(admin.root, clean=True)
            consent.assert_called_once_with("Reintentar alta del runtime", ["Revisión " + sha])
            execute.assert_called_once_with(["/bin/bash", str(bridge / "scripts/install.sh"), sha])

    def start(self, admin, status, *, console="1", resume="home"):
        with (patch.dict(os.environ, {"LUCHTAR_CONSOLE": console, "LUCHTAR_RETURN": resume}),
              patch.object(Path, "is_file", return_value=False),
              patch.object(setup, "use_service_environment"), patch.object(setup, "activate_native_paths"),
              patch.object(admin, "status", return_value=status), patch.object(admin, "native")):
            self.assertEqual(admin.run(), 0)

    def test_startup_checks_once_only_for_daily_windows_entry(self):
        for console, resume in (("1", "installed"), ("1", ""), ("1", "repair"), ("1", "ADB"), ("", "home"),
                                ("1", "home")):
            admin, ui = self.admin(["integrations", "exit"])
            with (patch.object(admin, "update", return_value=False) as update,
                  patch.object(admin, "integrations")):
                self.start(admin, {}, console=console, resume=resume)
                if console == "1" and resume == "home":
                    update.assert_called_once_with(startup_status={})
                else:
                    update.assert_not_called()

    def test_startup_failure_only_exits_if_the_installation_changed(self):
        for error in (OSError, KeyboardInterrupt):
            for remaining in ("a" * 40, None, "b" * 40):
                admin, ui = self.admin(["exit"])
                with (patch.object(tui.os.path, "lexists", return_value=False),
                      patch.object(admin.local, "managed_revision", side_effect=["a" * 40, remaining]),
                      patch.object(admin.local, "distribution_gate", side_effect=error) as install):
                    self.start(admin, {})
                install.assert_called_once_with("install", confirm=ui.confirm, startup=True)
                self.assertEqual(ui.menu.called, remaining == "a" * 40)
                self.assertEqual("Recuperación" in str(ui.shown), remaining != "a" * 40)

    def test_startup_bridge_uses_coordinator_and_only_confirms_success_for_exact_request(self):
        ident = "b" * 64
        offered = {"state": "available", "after": "none", "request_id": ident,
                   "expected_sha": "1" * 40, "target_sha": "2" * 40, "wheel_sha256": "3" * 64, "ci_run_id": 123}
        for outcome in ("declined", "SUCCEEDED", "BLOCKED", "ACCEPTED"):
            admin, ui = self.admin(["exit"], consent=outcome != "declined")
            replies = [(0, {"state": "NOT_FOUND"}), (0, offered), (0, {"state": outcome, "id": ident})]
            with (patch.object(admin, "python", return_value="/fixture/python"),
                  patch.object(setup, "bridge_local", side_effect=replies) as command):
                self.start(admin, self.state())
            self.assertEqual([c.args[2] for c in command.call_args_list],
                             ["update-status", "update-info"] + ([] if outcome == "declined" else ["update-apply"]))
            self.assertEqual(len(ui.confirmations), 1)
            self.assertEqual(ui.menu.called, outcome != "SUCCEEDED")
            self.assertEqual("Actualización completada" in str(ui.shown), outcome == "SUCCEEDED")
            if outcome == "SUCCEEDED":
                self.assertIn("Vuelve a ejecutar luchtar", str(ui.shown))

    def test_startup_preserves_bridge_permissions_and_recovery(self):
        for status in (self.state(maintenance_enabled=False), self.state(maintenance_state="RUNNING"),
                       self.state(maintenance_state="LOCAL_RECOVERY_REQUIRED")):
            admin, ui = self.admin(["exit"])
            with patch.object(setup, "bridge_local") as command:
                self.start(admin, status)
                command.assert_not_called()
            self.assertFalse(ui.confirmations)
            self.assertEqual(bool(ui.shown), status["maintenance_state"] == "LOCAL_RECOVERY_REQUIRED")
        for info in ((1, {}), (0, {"state": "current"}), (0, {"state": "not_authorized"}),
                     (0, {"state": "unverified"})):
            admin, ui = self.admin(["exit"])
            with (patch.object(admin, "python", return_value="/fixture/python"),
                  patch.object(setup, "bridge_local", side_effect=[(0, {"state": "NOT_FOUND"}), info])):
                self.start(admin, self.state())
            self.assertFalse(ui.confirmations or ui.shown)
            ui.menu.assert_called_once()

    def test_update_reconciles_lost_reply_and_uses_real_state_on_restart(self):
        admin, ui = self.admin([])
        predecessor, ident = "a" * 64, "b" * 64
        previous = {"state": "BLOCKED", "id": predecessor}
        offered = {"state": "available", "after": predecessor, "request_id": ident,
                   "expected_sha": "1" * 40, "target_sha": "2" * 40, "wheel_sha256": "3" * 64, "ci_run_id": 123}
        pending = {"state": "ACCEPTED", "id": ident}
        with (patch.object(admin, "status", return_value=self.state()),
              patch.object(admin, "python", return_value="/fixture/venv/bin/python"),
              patch.object(setup, "bridge_local", side_effect=[
                  (0, previous), (0, offered), (1, {}), (0, pending), (0, pending)]) as command):
            self.assertFalse(admin.update())
            self.assertFalse(admin.update())
        calls = [call.args[2:] for call in command.call_args_list]
        self.assertEqual(calls, [("update-status",), ("update-info",),
                                ("update-apply", "1" * 40, "2" * 40, "3" * 64, "123", predecessor),
                                ("update-status", "--id", ident), ("update-status",)])
        self.assertIn("ACCEPTED", str(ui.shown))
        self.assertNotIn("SUCCEEDED", str(ui.shown))
        recovered = {"state": "LOCAL_RECOVERY_REQUIRED", "id": predecessor, "archived": True,
                     "recovery": {"state": "LOCAL_READY"}}
        succeeded = {"state": "SUCCEEDED", "id": ident}
        admin, ui = self.admin([])
        with (patch.object(admin, "status", return_value=self.state()),
              patch.object(admin, "python", return_value="/fixture/venv/bin/python"),
              patch.object(ui, "confirm", wraps=ui.confirm) as confirm,
              patch.object(setup, "bridge_local", side_effect=[(0, recovered), (0, offered), (0, succeeded)])):
            self.assertTrue(admin.update())
        self.assertIn("Recuperación local anterior confirmada.", confirm.call_args.args[1])

    def test_update_distinguishes_exact_lookup_absence_uncertainty_and_occupation(self):
        ident = "b" * 64
        offered = {"state": "available", "after": "none", "request_id": ident,
                   "expected_sha": "1" * 40, "target_sha": "2" * 40, "wheel_sha256": "3" * 64, "ci_run_id": 123}
        for applied, lookup, message in (
                ((1, {}), (0, {"state": "NOT_FOUND"}), "Solicitud no registrada"),
                ((1, {}), (1, {}), "Resultado sin confirmar"),
                ((1, {}), (0, {"state": "NOT_FOUND", "id": "a" * 64}), "Resultado sin confirmar"),
                ((0, {"state": "BUSY", "id": "a" * 64}), (0, {"state": "NOT_FOUND"}), "Solicitud no registrada"),
                ((0, {"state": "BUSY", "id": ident}), None, "unidad de mantenimiento sigue ocupada")):
            with self.subTest(applied=applied, lookup=lookup):
                admin, ui = self.admin([])
                responses = [(0, {"state": "NOT_FOUND"}), (0, offered), applied]
                if lookup is not None:
                    responses.append(lookup)
                with (patch.object(admin, "status", return_value=self.state()),
                      patch.object(admin, "python", return_value="/fixture/venv/bin/python"),
                      patch.object(setup, "bridge_local", side_effect=responses) as native):
                    self.assertFalse(admin.update())
                self.assertIn(message, str(ui.shown))
                if lookup is not None:
                    self.assertNotIn("sigue ocupada", str(ui.shown))
                    self.assertEqual(native.call_args.args[2:], ("update-status", "--id", ident))
                self.assertEqual(native.call_count, len(responses))

    def test_update_can_reconcile_without_requesting_another_update(self):
        ident = "b" * 64
        diagnostic = {"step": "installer_regressions", "code": "COMMAND_FAILED", "exit_code": 49}
        confirmation = {"state": "LOCAL_RECOVERY_REQUIRED", "id": ident, "archived": False,
                        "outcome_confirmed": True}
        recovery = {"state": "LOCAL_READY", "diagnostic": None}
        for state, evidence, result in (
                ("ACCEPTED", {}, {"state": "BLOCKED", "id": ident, "archived": False}),
                ("RUNNING", {}, {"state": "BLOCKED", "id": ident, "archived": False}),
                ("RUNNING", {}, None),
                ("BLOCKED", {"archive_pending": True}, {"state": "BLOCKED", "id": ident, "archived": True}),
                ("LOCAL_RECOVERY_REQUIRED", {"outcome_pending": True},
                 {**confirmation, "diagnostic": diagnostic}),
                ("LOCAL_RECOVERY_REQUIRED", {"diagnostic": diagnostic}, {**confirmation, "diagnostic": diagnostic}),
                ("LOCAL_RECOVERY_REQUIRED", {"diagnostic": diagnostic}, confirmation),
                ("LOCAL_RECOVERY_REQUIRED", {"diagnostic": diagnostic}, None),
                ("LOCAL_RECOVERY_REQUIRED", {"recovery": recovery},
                 {"state": "LOCAL_RECOVERY_REQUIRED", "id": ident, "archived": True,
                  "diagnostic": diagnostic, "recovery": recovery})):
            for consent in (True, False):
                with self.subTest(state=state, consent=consent, result=result):
                    admin, ui = self.admin([], consent=consent)
                    pending = {"state": state, "id": ident, "archived": False, **evidence}
                    reply = (0, result) if result is not None else (1, {})
                    with (patch.object(admin, "status", return_value=self.state()),
                          patch.object(admin, "python", return_value="/fixture/venv/bin/python"),
                          patch.object(setup, "bridge_local", side_effect=[(0, pending), reply]) as native):
                        self.assertFalse(admin.update())
                    calls = [("update-status",)]
                    if consent:
                        calls.append(("update-reconcile", ident))
                        if result is None or result == confirmation:
                            self.assertIn("sigue sin confirmar para " + ident, str(ui.shown))
                            self.assertNotIn("Resultado y diagnóstico confirmados", str(ui.shown))
                        elif result.get("outcome_confirmed"):
                            self.assertIn("Resultado y diagnóstico confirmados. La recuperación local sigue pendiente.",
                                          str(ui.shown))
                        elif result.get("recovery") == recovery:
                            self.assertIn("Recuperación local verificada y archivada.", str(ui.shown))
                            self.assertNotIn("La recuperación local sigue pendiente", str(ui.shown))
                    self.assertEqual([call.args[2:] for call in native.call_args_list], calls)

    def test_reconciliation_consent_covers_local_ready_arriving_during_dialog(self):
        ident = "b" * 64
        previous = {"state": "LOCAL_RECOVERY_REQUIRED", "id": ident, "archived": False,
                    "diagnostic": {"step": "installer_regressions", "code": "COMMAND_FAILED", "exit_code": 49}}
        for consent in (True, False):
            with self.subTest(consent=consent):
                admin, ui = self.admin([])
                recovery = {}

                def confirm(title, lines):
                    self.assertEqual(title, "Reconciliar solicitud local")
                    self.assertIn(ident, lines[0])
                    description = " ".join(lines)
                    self.assertIn("Confirmar el resultado y su diagnóstico", description)
                    self.assertIn("LOCAL_READY y supera las verificaciones locales", description)
                    self.assertIn("archivo de la recuperación y levantar la barrera de mantenimiento", description)
                    recovery.update(state="LOCAL_READY", diagnostic=None)
                    return consent

                def native(_root, _instance, *args, python):
                    if args == ("update-status",):
                        self.assertFalse(recovery)
                        return 0, previous
                    self.assertEqual(args, ("update-reconcile", ident))
                    self.assertEqual(recovery["state"], "LOCAL_READY")
                    return 0, {**previous, "archived": True, "recovery": recovery}

                with (patch.object(admin, "status", return_value=self.state()),
                      patch.object(admin, "python", return_value="/fixture/venv/bin/python"),
                      patch.object(ui, "confirm", side_effect=confirm) as dialog,
                      patch.object(setup, "bridge_local", side_effect=native) as command):
                    self.assertFalse(admin.update())
                dialog.assert_called_once()
                self.assertEqual(command.call_count, 2 if consent else 1)
                if consent:
                    self.assertIn("Recuperación local verificada y archivada.", ui.shown[0][1])
                else:
                    self.assertEqual(ui.shown, [])

    def test_drive_and_resend_use_verified_clients_without_setting_up_bridge(self):
        for name, module in (("Google Drive", "drive_setup"), ("Resend", "resend")):
            admin, _ = self.admin(["back"])
            with (tempfile.TemporaryDirectory() as folder, patch.object(Path, "home", return_value=Path(folder)),
                  patch.object(admin, "python", return_value=None),
                  patch.object(setup, "reviewed_local_admin", return_value="a" * 40),
                  patch.object(setup, "probe", return_value=(0, '{"configured":false}')) as probe):
                admin.root = Path(folder)
                admin.api_provider(name)
                self.assertEqual(probe.call_args.args[0][-2:], ["project_os_bridge." + module, "status"])
                instance = Path(folder) / ".project-os-bridge"
                self.assertFalse(instance.exists())
                instance.mkdir()
                self.assertIsNone(setup.local_client(admin.root, module))

    def test_drive_disconnect_tui_reports_native_confirmation_only_after_success(self):
        admin, ui = self.admin(["disconnect", "disconnect", "disconnect", "disconnect", "back"])
        ui.command_result = ui.show
        python = "/fixture/venv/bin/python"
        with (patch.object(admin, "python", return_value=python),
              patch.object(setup, "probe", side_effect=[(0, '{"configured":true}'),
                                                       *[(0, '{"configured":false}')] * 4]),
              patch.object(setup, "execute", side_effect=[1, 1, 4, 0]) as execute):
            admin.api_provider("Google Drive")
        self.assertEqual([call.args[0] for call in execute.call_args_list],
                         [[python, "-I", "-m", "project_os_bridge.drive_setup", "disconnect"]] * 4)
        self.assertEqual([lines[0] for _, lines in ui.shown], [
            "Operación sin confirmar. Revisa el resultado nativo.",
            "Operación sin confirmar. Revisa el resultado nativo.",
            "Operación Drive en curso. No se confirmó el cambio de sesión.",
            "Operación confirmada.",
        ])

    def test_update_shows_recovery_without_confirmable_outcome(self):
        admin, ui = self.admin([])
        previous = {"state": "LOCAL_RECOVERY_REQUIRED", "id": "b" * 64, "archived": False}
        with (patch.object(admin, "status", return_value=self.state()),
              patch.object(admin, "python", return_value="/fixture/venv/bin/python"),
              patch.object(ui, "confirm") as confirm,
              patch.object(setup, "bridge_local", return_value=(0, previous)) as native):
            self.assertFalse(admin.update())
        confirm.assert_not_called()
        self.assertEqual([call.args[2:] for call in native.call_args_list], [("update-status",)])
        self.assertIn("LOCAL_RECOVERY_REQUIRED", str(ui.shown))

    def test_disconnect_stops_service_and_never_reauthorizes(self):
        admin, ui = self.admin(["disconnect", "back"])
        with patch.object(admin, "status", return_value=self.state()), \
                patch.object(admin, "action", return_value=True) as action:
            admin.bridge()
        action.assert_called_once_with("service", "stop")

    def test_disconnect_remains_available_without_runtime(self):
        admin, ui = self.admin(["disconnect", "back"])
        status = {"unavailable": True, "browser_marker": True, "service": None,
                  "reason": "runtime_receipt_unverified"}
        with patch.object(admin, "status", return_value=status), \
                patch.object(admin, "action", return_value=True) as action:
            admin.bridge()
        self.assertEqual([label.partition(" — ")[0] for _, label in ui.menu.call_args.args[1]],
                         ["Verificar", "Desconectar", "Consultar versiones", "Volver"])
        action.assert_called_once_with("service", "stop")

    def test_active_service_only_stops_and_stopped_or_failed_service_only_starts(self):
        for state in ("active", "inactive", "failed"):
            status = self.state(service={"active": state, "pending_job": False, "linked": state != "inactive"})
            active = state == "active"
            key = "pause" if active else "start-service"
            admin, ui = self.admin(["advanced", key, "back", "back"])
            rows = {url: self.row("running" if active else "stopped") for url in (self.one, self.two)}
            with (self.subTest(state=state), patch.object(admin, "status", return_value=status),
                  patch.object(admin, "query", return_value=rows), patch.object(admin, "action") as action,
                  patch.object(admin, "prepare_bridge") as prepare):
                admin.bridge()
            root, advanced = ui.menu.call_args_list[:2]
            self.assertIn("stop-tunnel" if active else "start-tunnel", dict(root.args[1]))
            self.assertEqual({"start-service", "pause", "reconnect"} & dict(advanced.args[1]).keys(), {key})
            self.assertNotIn("Reconectar", str(ui.menu.call_args_list))
            action.assert_called_once_with(key, status["revision"])
            prepare.assert_not_called()

    def test_start_never_continues_after_unconfirmed_result(self):
        admin, _ = self.admin([])
        status = self.state(service={"active": "inactive", "pending_job": False})
        with (patch.object(admin, "status", return_value=status),
              patch.object(admin, "action", return_value=False) as action):
            self.assertFalse(admin.start_bridge(status))
        action.assert_called_once_with("start-service", "a" * 40)

    def test_update_without_bridge_requires_integrated_ci_before_consent(self):
        admin, ui = self.admin([])
        ui.confirm = Mock(return_value=True)
        current = "a" * 40
        with (patch.object(admin, "status", return_value={}),
              patch.object(tui.os.path, "lexists", return_value=False),
              patch.object(admin.local, "managed_revision", return_value=current),
              patch.object(admin.local, "distribution_gate", return_value=True) as install):
            self.assertTrue(admin.update())
            install.assert_called_once_with("install", confirm=ui.confirm, startup=False)
            install.side_effect = admin.local.ProjectError("CI sin verificar")
            self.assertFalse(admin.update())
            self.assertIn("CI sin verificar", str(ui.shown))

    def test_start_rechecks_service_jobs_and_maintenance_after_consent(self):
        before = self.state(service={"active": "inactive", "pending_job": False})
        for status in (self.state(), self.state(service={"active": "activating", "pending_job": True}),
                       dict(before, maintenance_state="RUNNING"), dict(before, active_jobs=1),
                       dict(before, unconfirmed_process_trees=1), dict(before, jobs_unverified=True),
                       dict(before, revision="b" * 40), {"unavailable": True}):
            with self.subTest(status=status):
                admin, _ = self.admin([])
                with patch.object(admin, "status", return_value=status), patch.object(admin, "action") as action:
                    self.assertFalse(admin.start_bridge(before))
                action.assert_not_called()

    def test_refresh_keeps_authenticated_status_separate_from_mutation_eligibility(self):
        admin, ui = self.admin([])
        def observe(_title, options, *, descriptions, live, **_):
            self.assertIn("Conexión Browser comprobada", " ".join(descriptions))
            self.assertIn("guardas", " ".join(descriptions))
            self.assertNotIn("pause", dict(options))
            info, updated = asyncio.run(live(lambda: None))
            self.assertIn("conexión aún no comprobada", " ".join(info))
            self.assertIn("pause", dict(updated))
            return "back"
        ui.menu.side_effect = observe
        initial = self.state(browser_connection="2026-12-09T12:00:00+00:00")
        later = self.state(browser_connection=None)
        with (patch.object(tui.os.path, "lexists", return_value=True),
              patch.object(setup, "bridge_observer", return_value=(Path("/fixture/python"), {"sha": "a" * 40})),
              patch.object(setup, "bridge_query", side_effect=[initial, later]),
              patch.object(admin, "query", return_value=None),
              patch.object(admin, "python", side_effect=[None, Path("/fixture/python")])):
            admin.bridge()

    def test_cancel_disconnect_and_start_have_no_effect(self):
        admin, _ = self.admin(["disconnect", "start-service", "back"], consent=False)
        status = self.state(service={"active": "inactive", "pending_job": False})
        with (patch.object(admin, "status", return_value=status), patch.object(admin, "query", return_value=None),
              patch.object(admin, "action") as action):
            admin.bridge()
        action.assert_not_called()

    def test_advanced_actions_keep_direction_and_consent_across_live_changes(self):
        for enabled, operation, verb in ((True, "disable", "Deshabilitar"), (False, "enable", "Habilitar")):
            key = "maintenance-" + operation
            admin, ui = self.admin(["advanced", key, "back", "back"])
            status = self.state(maintenance_enabled=enabled)
            with (self.subTest(operation=operation), patch.object(admin, "status", return_value=status),
                  patch.object(admin, "query", return_value={}), patch.object(admin, "action") as action):
                admin.bridge()
            action.assert_called_once_with("maintenance-access", operation)
            options = dict(ui.menu.call_args_list[1].args[1])
            self.assertEqual(list(options), ["diagnose", key, "pause", "disconnect", "back"])
            self.assertEqual(options[key], verb + " mantenimiento remoto del kit")
            self.assertEqual(ui.confirmations[0][0], options[key])
            changed = self.state(maintenance_enabled=not enabled, service={"active": "inactive", "pending_job": False})
            with patch.object(admin, "bridge_snapshot", return_value=(changed, {})):
                _, updated = asyncio.run(ui.menu.call_args_list[1].kwargs["live"](lambda: key))
            self.assertNotIn(key, dict(updated))
            self.assertNotIn("pause", dict(updated))
            self.assertIn("start-service", dict(updated))

    def test_unprepared_only_configures_or_verifies(self):
        admin, ui = self.admin(["configure", "back"])
        with patch.object(admin, "status", return_value={}), \
                patch.object(admin, "prepare_bridge") as prepare:
            admin.bridge()
        self.assertEqual([label.partition(" — ")[0] for _, label in ui.menu.call_args.args[1]],
                         ["Configurar", "Verificar", "Consultar versiones", "Volver"])
        prepare.assert_called_once()


class OpenCodex(unittest.TestCase):
    def setUp(self):
        self.ui = Mock()
        self.admin = tui.Administration(selector, setup, ui=self.ui)
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, "home", return_value=self.home))
        self.admin.project_candidates = Mock(return_value=({}, False))
        self.admin.agent_methodology = Mock(return_value=("a" * 40, "Official text"))
        self.adapter = (self.admin.root / "adapters/terminal-agent.md").read_text()
        self.revision = self.enterContext(patch.object(self.admin.local, "managed_revision", return_value="a" * 40))
        self.document = self.enterContext(patch.object(self.admin.local, "git_document", return_value=self.adapter))
        self.enterContext(patch.object(tui.shutil, "which", return_value="/bin/codex"))
        self.launch = self.enterContext(patch.object(setup, "execute", return_value=0))

    def test_codex_resolves_the_user_launcher_before_the_windows_admin_entry(self):
        user_bin = self.home / ".local/bin"
        admin_bin = self.home / "sbin"
        for directory in (user_bin, admin_bin):
            directory.mkdir(parents=True)
            (directory / "luchtar").touch(mode=0o700)
        self.ui.menu.return_value = "start"
        sessions = {name: str(self.home / name) for name in
                    ("CODEX_HOME", "GH_CONFIG_DIR", "XDG_CONFIG_HOME", "XDG_DATA_HOME")}
        manager = [f"{key}={value}" for key, value in sessions.items()] + [f"PATH={admin_bin}:{user_bin}"]
        with patch.dict(os.environ):
            setup.use_service_environment(run=lambda _: (0, json.dumps({"type": "as", "data": manager})))
            setup.activate_native_paths(self.admin.root)
            self.admin.open_agent("Codex")
            launched = self.launch.call_args.kwargs["env"]
            self.assertEqual(launched["PATH"], os.environ["PATH"])
            self.assertEqual({name: launched.get(name) for name in sessions}, sessions)
        path = launched["PATH"].split(os.pathsep)
        self.assertLess(path.index(str(user_bin)), path.index(str(admin_bin)))
        self.assertEqual(path.count(str(user_bin)), 1)

    def test_interactive_network_preserves_delegated_profile_and_menu_focus(self):
        self.ui.menu.side_effect = ["codex", "start", "exit"]
        profile = self.home / "codex" / "config.toml"
        profile.parent.mkdir()
        delegated = (b'approval_policy = "never"\nsandbox_mode = "danger-full-access"\n'
                     b'[sandbox_workspace_write]\nnetwork_access = false\n')
        profile.write_bytes(delegated)
        gcloud = self.home / ".config/gcloud"
        gcloud.mkdir(mode=0o700, parents=True)
        env = {"CODEX_HOME": str(profile.parent), "LUCHTAR_CONSOLE": "1", "OPENAI_API_KEY": "ignored"}
        with patch.dict(os.environ, env), \
                patch.object(setup, "use_service_environment"), patch.object(setup, "activate_native_paths"), \
                patch.object(setup, "prepare_codex") as prepare:
            self.assertEqual(self.admin.run(), 0)
        prepare.assert_not_called()
        self.launch.assert_called_once()
        args, kwargs = self.launch.call_args
        context = self.admin.agents.instructions(self.adapter, "a" * 40)
        self.assertEqual(args, (["codex", "--sandbox", "workspace-write", "--ask-for-approval", "on-request",
                                 "-c", 'approvals_reviewer="user"',
                                 "-c", "sandbox_workspace_write.network_access=true",
                                 "-c", "developer_instructions=" + json.dumps(context, ensure_ascii=False),
                                 "-c", "sandbox_workspace_write.writable_roots=" + json.dumps([str(gcloud)])],))
        self.document.assert_called_once_with(self.admin.root, "a" * 40, "adapters/terminal-agent.md", isolated=True)
        self.assertFalse((self.home / "MiProyecto" / "AGENTS.md").exists())
        self.assertEqual(kwargs["env"]["CODEX_HOME"], str(profile.parent))
        self.assertEqual(profile.read_bytes(), delegated)
        self.assertEqual(kwargs["cwd"], self.home / "MiProyecto")
        self.assertTrue(kwargs["cwd"].is_dir())
        self.assertNotIn("OPENAI_API_KEY", kwargs["env"])
        self.assertNotIn("LUCHTAR_CONSOLE", kwargs["env"])
        self.assertEqual(self.ui.menu.call_args.kwargs["focus"], "codex")

    def test_interactive_roots_are_limited_to_private_provider_directories(self):
        config = self.home / ".config"
        names = ("gcloud", "netlify", "sentry", "configstore")
        for name in (*names, "gh", "project-os"):
            (config / name).mkdir(parents=True, mode=0o700)
        for name in ("firebase-tools.json", "update-notifier-other.json"):
            (config / "configstore" / name).touch(mode=0o600)
        self.ui.menu.return_value = "start"
        with patch.dict(os.environ, XDG_CONFIG_HOME=str(config), SENTRY_CONFIG_DIR=""):
            self.admin.open_agent("Codex")
            command = self.launch.call_args.args[0]
            roots, = [arg.partition("=")[2] for arg in command if arg.startswith("sandbox_workspace_write.writable_roots=")]
            self.assertCountEqual(json.loads(roots), [str(config / name) for name in names])
            self.assertIn("workspace-write", command)
            self.assertIn("on-request", command)
            self.assertIn("Firebase", str(self.ui.menu.call_args.kwargs["descriptions"]))
            (config / "configstore" / "unrelated.json").touch(mode=0o600)
            (config / "sentry").chmod(0o777)
            (config / "netlify").rmdir()
            (config / "netlify").symlink_to(config / "gh")
            (config / "gcloud" / ".git").mkdir()
            self.admin.open_agent("Codex")
            self.assertFalse(any("writable_roots" in arg for arg in self.launch.call_args.args[0]))

    def test_no_provider_roots_for_missing_clients_or_redirected_configuration(self):
        config = self.home / ".config"
        for name in ("sentry", "netlify", "configstore"):
            (config / name).mkdir(parents=True, mode=0o700)
        (config / "configstore/firebase-tools.json").touch(mode=0o600)
        with patch.object(setup.shutil, "which", return_value=None):
            self.assertFalse(setup.codex_provider_roots())
        with patch.dict(os.environ, XDG_CONFIG_HOME=str(self.home / "alternative")):
            self.assertFalse(setup.codex_provider_roots())
        self.assertFalse((self.home / "alternative").exists())

    def test_unverified_or_empty_adapter_never_starts_a_bare_session(self):
        self.ui.menu.return_value = "start"
        self.revision.return_value = None
        self.admin.open_agent("Codex")
        self.document.assert_not_called()
        self.revision.return_value = "b" * 40
        self.document.return_value = " "
        self.admin.open_agent("Codex")
        self.launch.assert_not_called()
        self.assertIn("Terminal Agent", self.ui.show.call_args.args[1][0])

    def test_selected_folder_is_the_working_directory_even_with_spaces(self):
        folder = self.home / "un proyecto"
        folder.mkdir()
        self.admin.project_candidates.return_value = ({"org/app": str(folder)}, False)
        self.ui.menu.side_effect = ["org/app", "manual"]
        self.ui.entry.return_value = str(folder)
        for _ in range(2):
            self.admin.open_agent("Codex")
            self.assertEqual(self.launch.call_args.kwargs["cwd"], folder)
        self.assertEqual(self.launch.call_count, 2)

    def test_cancel_missing_or_reserved_folder_never_launches(self):
        self.ui.menu.side_effect = [None, "back", "manual", "manual", "manual"]
        self.ui.entry.side_effect = ["", str(self.home / "missing"), str(self.admin.root)]
        for _ in range(5):
            self.admin.open_agent("Codex")
        self.launch.assert_not_called()
        self.assertEqual(self.ui.show.call_count, 2)

    def test_install_declined_and_cli_error(self):
        self.ui.menu.return_value = "start"
        with patch.object(tui.shutil, "which", return_value=None), \
                patch.object(setup, "prepare_native_tool", return_value=False) as install:
            self.admin.open_agent("Codex")
        install.assert_called_once()
        self.launch.assert_not_called()
        self.launch.return_value = 1
        self.admin.open_agent("Codex")
        self.launch.assert_called_once()
        self.assertIn("Verificar", self.ui.show.call_args.args[1][0])


class VisualPresentation(unittest.TestCase):
    def test_main_menu_uses_observed_status_descriptions_and_preserves_focus(self):
        ui = Mock()
        ui.menu.side_effect = ["integrations", "exit"]
        admin = tui.Administration(selector, setup, ui=ui)
        ready = {"prepared": True, "service": {"active": "active", "pending_job": False},
                 "browser_enabled": True, "browser_connection": "2026-12-05T08:00:00+00:00"}
        with patch.dict(os.environ, {"LUCHTAR_CONSOLE": "1"}), \
                patch.object(admin, "status", side_effect=[ready, {}]) as status, \
                patch.object(admin, "integrations"), \
                patch.object(setup, "use_service_environment"), \
                patch.object(setup, "activate_native_paths"):
            self.assertEqual(admin.run(), 0)
        self.assertEqual(status.call_count, 2)
        first, second = ui.menu.call_args_list
        self.assertEqual(first.args[0], "Menú principal")
        self.assertEqual([key for key, _ in first.args[1]],
                         ["codex", "claude", "agy", "projects", "integrations", "diagnostics", "jobs", "qa", "update", "exit"])
        self.assertTrue(all(" — " in label for _, label in first.args[1]))
        self.assertEqual(dict(first.args[1])["projects"], "Proyectos — Gestionar la memoria de los agentes")
        self.assertEqual(first.kwargs["descriptions"], [
            "✓ Local Bridge · Activo",
            "✓ Conexión Browser comprobada · última verificación: 2026-12-05T08:00:00+00:00"])
        self.assertEqual(second.kwargs["focus"], "integrations")
        self.assertIn("● Acceso Browser · Sin configurar", second.kwargs["descriptions"])

    def test_status_never_promotes_authorization_to_authenticated_connection(self):
        cases = [
            ({"unavailable": True, "browser_enabled": True, "browser_connection": "old"}, "×"),
            ({"prepared": True, "browser_enabled": True, "service": {"active": "active"}}, "●"),
            ({"prepared": True, "browser_enabled": True, "browser_connection": "old",
              "service": {"active": "inactive"}}, "●"),
            ({"prepared": True, "browser_enabled": True, "browser_connection": "old",
              "service": {"active": "active", "pending_job": True}}, "●"),
            ({"prepared": True, "browser_marker": True}, "●"),
        ]
        for status, prefix in cases:
            with self.subTest(status=status):
                self.assertTrue(tui.Administration.connection(status).startswith(prefix))
                self.assertNotIn("comprobada ·", tui.Administration.connection(status))

    def test_integration_overview_is_read_only_and_has_descriptions(self):
        ui = Mock()
        ui.menu.return_value = "back"
        admin = tui.Administration(selector, setup, ui=ui)
        with patch.object(admin, "status", return_value={}), \
                patch.object(setup, "native_setup") as setup_action, \
                patch.object(setup, "native_session_state") as session, \
                patch.object(tui.shutil, "which", return_value=None):
            admin.integrations()
        setup_action.assert_not_called()
        session.assert_not_called()
        options = ui.menu.call_args.args[1]
        interactive = [name for name in setup.INTEGRATIONS if name != "Google Play"]
        self.assertEqual([key for key, _ in options], [*interactive, "toolchains", "back"])
        self.assertTrue(all(" — " in label for _, label in options[:-1]))


class ProjectDiscoveryMenu(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, "home", return_value=self.home))
        self.ui = Mock()
        self.admin = tui.Administration(selector, setup, ui=self.ui)
        self.admin.query = Mock(return_value={"projects": []})
        self.admin.memory_command = Mock(return_value=["memory"])
        self.command = self.admin.memory_command
        self.enterContext(patch.object(setup, "execute", return_value=0))
        self.store = self.admin.projects_path()

    def test_projects_list_memory_directly_and_never_auto_enroll(self):
        self.admin.query.return_value = {"projects": [
            {"project": "Store", "revision": 3, "active": True, "repositories": ["team/web", "team/api"]},
            {"project": "Lab", "revision": 4, "active": False, "repositories": ["team/research"]}]}
        self.ui.menu.side_effect = [0, "back", 1, "back", "back"]
        with patch.object(local, "discover_checkouts") as discover:
            self.admin.projects()
        discover.assert_not_called()
        self.command.assert_not_called()
        first = self.ui.menu.call_args_list[0]
        self.assertEqual(first.args[0], "Proyectos")
        self.assertEqual(first.args[1], [("new", "Crear proyecto"), (0, "Store · 2 repositorios · Memoria activa"),
                                         (1, "Lab · 1 repositorio · Memoria inactiva"), ("back", "Volver")])
        self.assertEqual(list(dict(self.ui.menu.call_args_list[1].args[1])), ["bind", "edit", "unbind", "back"])
        self.assertEqual(dict(self.ui.menu.call_args_list[3].args[1]),
                         {"bind": "Reactivar memoria", "edit": "Editar repositorios y reactivar", "back": "Volver"})

    def test_local_memory_has_no_browser_reference_or_connection_step(self):
        self.admin.query.return_value = {"local": True, "projects": [
            {"project": "Store", "revision": 1, "active": True, "repositories": ["org/app"]}]}
        self.ui.menu.side_effect = [0, "back", "back"]
        self.admin.projects()
        self.assertEqual(list(dict(self.ui.menu.call_args_list[1].args[1])), ["edit", "unbind", "back"])
        self.command.assert_not_called()

    def test_reference_and_deactivation_use_the_revision_seen_by_the_operator(self):
        self.admin.query.return_value = {"projects": [{"project": "Store", "revision": 7, "active": True,
                                                       "repositories": ["team/web"]}]}
        for action in ("bind", "unbind"):
            self.ui.menu.side_effect = [0, action, "back"]
            self.admin.projects()
            self.command.assert_called_once_with(
                action, "--expect-revision", "7", "--", "Store", expected_local=False)
            self.command.reset_mock()
        del self.admin.query.return_value["projects"][0]["revision"]
        self.admin.projects()
        self.ui.show.assert_called_once()
        self.command.assert_not_called()

    def test_memory_projects_save_selected_checkouts_once(self):
        web = git_repo(self.home, "work/web", "Team/Web")
        backend = git_repo(self.home, ".other/api", "team/api")
        sub = backend / "src"
        sub.mkdir()
        self.ui.entry.side_effect = ["Store", str(sub)]
        self.ui.menu.side_effect = ["new", ("manual", ["team/web"]), ("save", ["team/web", "team/api"]), "back"]
        self.admin.projects()
        self.command.assert_called_once_with(
            "bind", "--expect-revision", "0",
            "--expect-origin", "team/web", "--expect-origin", "team/api",
            "--", "Store", str(web), str(backend), expected_local=False)
        before, after = self.ui.menu.call_args_list[1:3]
        self.assertEqual(list(dict(before.args[1])), ["team/web", "manual", "save", "back"])
        self.assertEqual(before.kwargs["selected"], [])
        self.assertEqual(after.kwargs["selected"], ["team/web", "team/api"])
        self.assertIn(str(backend), dict(after.args[1])["team/api"])
        self.assertEqual(dict(after.args[1])["save"], "Guardar proyecto")
        self.assertEqual(self.ui.entry.call_count, 2)
        self.ui.confirm.assert_not_called()
        self.ui.command_result.assert_called_once()
        self.admin.query.assert_called_with("memory", "projects")
        self.assertFalse(self.store.exists())

    def test_edit_keeps_missing_members_until_located_or_explicitly_removed(self):
        web = git_repo(self.home, "web")
        api = git_repo(self.home, ".hidden/api")
        self.admin.query.return_value = {"projects": [{"project": "Store", "revision": 3, "active": True,
                                                      "repositories": ["test/api", "test/web"]}]}
        members = ["test/web", "test/api"]
        self.ui.entry.return_value = str(api)
        self.ui.menu.side_effect = [0, "edit", ("save", members), ("manual", members), ("save", members), "back"]
        self.admin.projects()
        picker = self.ui.menu.call_args_list[2]
        self.assertCountEqual(picker.kwargs["selected"], members)
        self.assertIn("Sin ruta local", dict(picker.args[1])["test/api"])
        self.ui.show.assert_called_once()
        self.command.assert_called_once_with(
            "bind", "--expect-revision", "3",
            "--expect-origin", "test/web", "--expect-origin", "test/api",
            "--", "Store", str(web), str(api), expected_local=False)
        self.command.reset_mock()
        self.ui.menu.side_effect = [0, "edit", ("save", ["test/web"]), "back"]
        self.admin.projects()
        self.command.assert_called_once_with(
            "bind", "--expect-revision", "3",
            "--expect-origin", "test/web",
            "--", "Store", str(web), expected_local=False)

    def test_replace_inactive_members_without_first_restoring_the_old_access(self):
        new = git_repo(self.home, "new")
        self.admin.query.return_value = {"projects": [{"project": "Store", "revision": 4, "active": False,
                                                       "repositories": ["test/previous"]}]}
        self.ui.menu.side_effect = [0, "edit", ("save", ["test/new"]), "back"]
        self.admin.projects()
        self.command.assert_called_once_with(
            "bind", "--expect-revision", "4",
            "--expect-origin", "test/new",
            "--", "Store", str(new), expected_local=False)
        self.ui.entry.assert_not_called()

    def test_cancellation_or_empty_selection_never_binds_or_starts_a_tunnel(self):
        self.admin.query.return_value = {"projects": [{"project": "Store", "revision": 3, "active": True,
                                                      "repositories": ["team/web"]}]}
        self.ui.menu.side_effect = [0, "edit", ("save", []), ("back", []), "new", None, "back"]
        self.ui.entry.return_value = "New"
        self.admin.projects()
        self.command.assert_not_called()

    def test_legacy_subfolder_is_only_a_hint_and_is_never_rewritten(self):
        web = git_repo(self.home, ".elsewhere/web")
        sub = web / "src"
        sub.mkdir()
        self.store.parent.mkdir(parents=True)
        original = json.dumps([{"name": "Legacy", "path": str(p), "repositories": ["unrelated/other"]}
                               for p in (sub, web, self.home / "gone")])
        self.store.write_text(original)
        self.store.chmod(0o600)
        self.ui.menu.return_value = None
        self.assertIsNone(self.admin.memory_checkouts("New", []))
        self.assertEqual(self.ui.menu.call_args.kwargs["selected"], [])
        self.assertEqual(list(dict(self.ui.menu.call_args.args[1])), ["test/web", "manual", "save", "back"])
        self.assertIn(str(web), dict(self.ui.menu.call_args.args[1])["test/web"])
        self.assertEqual(self.store.read_text(), original)
        self.command.assert_not_called()
        for mode, content in ((0o644, original), (0o600, "!")):
            self.store.write_text(content)
            self.store.chmod(mode)
            self.assertEqual(self.admin.project_candidates(), ({}, True))
            self.assertEqual(self.store.read_text(), content)

    def test_only_development_checkouts_with_unambiguous_origins_are_offered(self):
        self.admin.root = git_repo(self.home, "installed", "org/kit")
        dev = git_repo(self.home, "development", "org/kit")
        git_repo(self.home, "mirror", "Org/Kit")
        plain = self.home / "plain"
        plain.mkdir()
        bad = git_repo(self.home, "ambiguous")
        subprocess.run(["git", "config", "remote.origin.pushurl", "https://github.com/team/other"], cwd=bad, check=True)
        self.assertEqual(self.admin.project_candidates(), ({"org/kit": str(dev)}, False))
        for path in (plain, bad, self.admin.root):
            with self.assertRaises(ValueError):
                self.admin.project_checkout(path)
        self.ui.menu.side_effect = [("manual", []), ("back", [])]
        self.ui.entry.return_value = str(plain)
        self.assertIsNone(self.admin.memory_checkouts("Store", []))
        self.ui.show.assert_called_once()
        self.command.assert_not_called()

    def test_origin_change_before_save_aborts(self):
        web = git_repo(self.home, "web")
        def change(*args, **kwargs):
            subprocess.run(["git", "remote", "set-url", "origin", "https://github.com/team/other"], cwd=web, check=True)
            return "save", ["test/web"]
        self.ui.menu.side_effect = change
        self.assertIsNone(self.admin.memory_checkouts("Store", []))
        self.assertIn("cambió", str(self.ui.show.call_args))
        self.command.assert_not_called()


class ProviderGuidanceAndCleanup(unittest.TestCase):
    def test_interactive_integrations_offer_guides_without_configuring_accounts(self):
        self.assertEqual(set(setup.PROVIDER_GUIDANCE), set(setup.INTEGRATIONS) - {"Google Play"})
        for name, lines in setup.PROVIDER_GUIDANCE.items():
            with self.subTest(name=name):
                self.assertGreaterEqual(len(lines), 2)
                self.assertTrue(all(isinstance(line, str) and line for line in lines))
        self.assertIn("Universal Auth", " ".join(setup.PROVIDER_GUIDANCE["Infisical"]))
        self.assertIn("Google Drive API", " ".join(setup.PROVIDER_GUIDANCE["Google Drive"]))
        self.assertIn("CIMD", " ".join(setup.PROVIDER_GUIDANCE["Local Bridge"]))
        ui = Mock()
        ui.menu.return_value = "back"
        admin = tui.Administration(selector, setup, ui=ui)
        with patch.object(setup, "native_detect", return_value="Instalado"), \
                patch.object(setup, "infisical_accounts", return_value=[]), \
                patch.object(setup, "infisical_profiles", return_value=[]), \
                patch.object(setup, "native_setup") as configure:
            admin.native("Infisical")
        configure.assert_not_called()
        self.assertEqual([key for key, _ in ui.menu.call_args.args[1]],
                         ["add", "versions", "skills", "back"])
        self.assertTrue(set(setup.PROVIDER_GUIDANCE["Infisical"]).issubset(ui.menu.call_args.kwargs["descriptions"]))

    def test_clear_only_visible_terminal_and_never_redirected_output(self):
        terminal = tui.Terminal()
        with patch.object(tui.sys.stdout, "isatty", return_value=True), \
                patch.dict(os.environ, {"TERM": "xterm"}), patch("builtins.print") as printed:
            terminal.clear()
            printed.assert_called_once_with("\x1b[2J\x1b[H", end="", flush=True)
        with patch.object(tui.sys.stdout, "isatty", return_value=False), patch("builtins.print") as printed:
            terminal.clear()
            printed.assert_not_called()

    def test_native_result_is_acknowledged_before_return_to_menu(self):
        ui = Mock()
        ui.menu.side_effect = ["verify", "back"]
        admin = tui.Administration(selector, setup, ui=ui)
        with patch.object(admin, "python", return_value=Path("/synthetic/python")), \
                patch.object(setup, "probe", return_value=(0, '{"configured":true}')), \
                patch.object(setup, "execute", return_value=1):
            admin.api_provider("Resend")
        ui.command_result.assert_called_once()
        self.assertIn("sin confirmar", str(ui.command_result.call_args))
        self.assertIn("API Key", str(ui.menu.call_args.kwargs["descriptions"]))

    def test_resend_restricted_query_is_not_a_failed_session_or_verified_send(self):
        ui = Mock()
        ui.menu.side_effect = ["verify", "back"]
        admin = tui.Administration(selector, setup, ui=ui)
        with patch.object(admin, "python", return_value=Path("/synthetic/python")), \
                patch.object(setup, "probe", side_effect=[
                    (0, '{"configured":true}'),
                    (0, '{"configured":true,"accepted":false,"verification":"query_restricted","send_verified":false}'),
                    (0, '{"configured":true}')]), \
                patch.object(setup, "execute") as execute:
            admin.api_provider("Resend")
        execute.assert_not_called()
        message = str(ui.command_result.call_args)
        self.assertIn("consulta restringida", message)
        self.assertIn("Envío y entrega no verificados", message)
        self.assertNotIn("Operación sin confirmar", message)

    def test_resend_preferences_from_existing_session(self):
        ui = Mock()
        ui.menu.side_effect = ["notifications", "back"]
        admin = tui.Administration(selector, setup, ui=ui)
        with patch.object(admin, "python", return_value=Path("/synthetic/python")), \
                patch.object(setup, "reviewed_local_admin", return_value="a"*40), \
                patch.object(setup, "probe", return_value=(0, '{"configured":true,"notifications":{"jobs":true,"maintenance":false}}')), \
                patch.object(setup, "execute", return_value=0) as execute:
            admin.api_provider("Resend")
        execute.assert_called_once_with([*setup.local_source_command(
            admin.root, "a"*40, "project_os_bridge.resend", "/synthetic/python"), "notifications"])
        self.assertIn(("notifications", "Notificaciones — Destinatario y preferencias globales"), ui.menu.call_args.args[1])
        self.assertIn("Avisos de Jobs: Activos", ui.menu.call_args.kwargs["descriptions"])
        self.assertIn("Avisos de mantenimiento: No activos", ui.menu.call_args.kwargs["descriptions"])
        self.assertIn("Compartir descripción del Job: No", ui.menu.call_args.kwargs["descriptions"])

    def test_resend_reconnect_uses_installed_source_after_rollback_or_stops(self):
        ui = Mock()
        ui.menu.side_effect = ["repair", "repair", "back"]
        admin = tui.Administration(selector, setup, ui=ui)
        python = Path("/fixture/previous/bin/python")
        with (patch.object(admin, "python", return_value=python),
              patch.object(setup, "reviewed_local_admin", side_effect=[None, "a"*40]),
              patch.object(setup, "probe", return_value=(0, '{"configured":true}')),
              patch.object(setup, "execute", return_value=0) as execute):
            admin.api_provider("Resend")
        execute.assert_called_once_with([*setup.local_source_command(
            admin.root, "a"*40, "project_os_bridge.resend", python), "configure"])


class ToolchainNavigation(unittest.TestCase):
    def test_expo_diagnostic_uses_node_menu_without_installing(self):
        ui = Mock()
        ui.menu.side_effect = ["project", "back"]
        ui.entry.return_value = "/tmp/Expo App"
        module = setup.build_toolchains()
        result = Mock(returncode=0, stdout="Expo 54")
        with (patch.object(module, "receipt", return_value=None),
              patch.object(module, "manage") as manage,
              patch.object(tui.subprocess, "run", return_value=result) as probe):
            tui.Administration(selector, setup, ui=ui).toolchain(module, "node")
        self.assertIn("project", dict(ui.menu.call_args.args[1]))
        self.assertEqual(Path(probe.call_args.args[0][-3]).name, "expo_qa.py")
        self.assertEqual(probe.call_args.args[0][-2:], ["check", "/tmp/Expo App"])
        ui.show.assert_called_once()
        manage.assert_not_called()

    def test_flutter_project_diagnostic_preserves_external_sdk(self):
        ui = Mock()
        ui.menu.side_effect = ["project", "back"]
        ui.entry.return_value = "/tmp/Flutter App"
        module = setup.build_toolchains()
        failure = Mock(returncode=1, stderr="Falta pubspec.lock")
        with (patch.object(module, "receipt", return_value=None),
              patch.object(module, "manage") as manage,
              patch.object(tui.subprocess, "run", return_value=failure) as probe):
            tui.Administration(selector, setup, ui=ui).toolchain(module, "flutter")
        self.assertIn("project", dict(ui.menu.call_args.args[1]))
        self.assertEqual(probe.call_args.args[0][-2:], ["check", "/tmp/Flutter App"])
        self.assertEqual(ui.show.call_args.args[1], ["Falta pubspec.lock"])
        manage.assert_not_called()

    def test_unity_project_check_does_not_install_or_open_editor(self):
        ui = Mock()
        ui.menu.side_effect = ["project", "back"]
        ui.entry.return_value = "/tmp/Unity Project"
        module = setup.build_toolchains()
        with (patch.object(module, "receipt", return_value=None),
              patch.object(module, "manage") as manage,
              patch.object(tui.subprocess, "run", return_value=Mock(stdout="Licencia pendiente")) as probe):
            tui.Administration(selector, setup, ui=ui).toolchain(module, "unity")
        self.assertIn("project", dict(ui.menu.call_args.args[1]))
        self.assertEqual(probe.call_args.args[0][-2:], ["check", "/tmp/Unity Project"])
        manage.assert_not_called()

    def test_toolchains_preserve_external_installation_actions(self):
        ui = Mock()
        admin = tui.Administration(selector, setup, ui=ui)
        module = setup.build_toolchains()
        ui.menu.return_value = "back"
        common = ["configure", "verify", "versions", "project"]
        with patch.object(module, "receipt", return_value=None), patch.object(module, "manage") as manage:
            admin.toolchain(module, "node")
        self.assertEqual([key for key, _ in ui.menu.call_args.args[1]], common + ["back"])
        manage.assert_not_called()
        with patch.object(module, "receipt", return_value={"version": "v24.23.0"}):
            admin.toolchain(module, "node")
        self.assertEqual([key for key, _ in ui.menu.call_args.args[1]], common + ["update", "remove", "back"])

    def test_version_menu_does_not_claim_current_when_effective_sdk_unconfirmed(self):
        ui = Mock()
        admin = tui.Administration(selector, setup, ui=ui)
        module = setup.build_toolchains()
        ui.menu.side_effect = ["versions", "back"]
        with (patch.object(module, "receipt", return_value={"version": "v24.22.3"}),
              patch.object(module, "release", return_value=("v24.22.3", "fixture", "a"*64, None)),
              patch.object(module, "observe", return_value=(False, ["node · fuera de PATH"])),
              patch.object(module, "manage") as manage):
            admin.toolchain(module, "node")
        self.assertIn("SDK administrado pendiente de verificación", ui.show.call_args.args[1])
        self.assertNotIn("Actualizado", ui.show.call_args.args[1])
        manage.assert_not_called()

    def test_quiescence_requires_confirmed_stop_and_zero_jobs(self):
        admin = tui.Administration(selector, setup, ui=Mock())
        state = {"prepared": True, "service": {"active": "inactive", "pending_job": False},
                 "active_jobs": 0, "unconfirmed_process_trees": 0, "maintenance_state": "SUCCEEDED"}
        with patch.object(tui.os.path, "lexists", return_value=True), patch.object(admin, "status", return_value=state):
            self.assertTrue(admin.toolchains_quiescent())
            for change in ({"active_jobs": 1}, {"unconfirmed_process_trees": 1},
                           {"unavailable": True}, {"maintenance_state": "RUNNING"},
                           {"service": {"active": "active", "pending_job": False}}):
                with patch.object(admin, "status", return_value={**state, **change}):
                    self.assertFalse(admin.toolchains_quiescent())


class IntegrationDiscovery(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(Path, "home", return_value=self.home))
        self.values = dict(zip(setup.INFISICAL_MACHINE_KEYS,
                               ("https://eu.infisical.com", "fixture-id", "fixture-secret")))

    def install_skill(self, name="aws-demo"):
        path = self.home / ".agents/skills" / name / "SKILL.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"---\nname: {name}\ndescription: >-\n  Fixture metadata\n---\nPrivate example\n")
        return path

    def test_shared_skills_are_discovered_without_codex_and_read_only_on_request(self):
        self.assertEqual(setup.skill_catalog(), {"status": "available", "names": []})
        self.assertFalse((self.home / ".agents").exists())
        path = self.install_skill()
        self.install_skill("another-vendor")
        inventory = setup.integration_inventory(self.home, which=lambda _: None)
        self.assertEqual(inventory["skills"], {"status": "available", "names": ["another-vendor", "aws-demo"]})
        self.assertNotIn("Private example", json.dumps(inventory))
        self.assertNotIn("Fixture metadata", json.dumps(inventory))
        self.assertNotIn(str(self.home), json.dumps(inventory))
        self.assertEqual(setup.skill_document("aws-demo"), path.read_text())
        path.unlink()
        with self.assertRaises(OSError):
            setup.skill_document("aws-demo")

    def test_skills_never_read_arbitrary_files_or_follow_links(self):
        path = self.install_skill()
        for unsafe in ("", ".", "..", "../aws-demo", "aws-demo/SKILL.md", str(path), "x" * 65):
            with self.subTest(name=unsafe), self.assertRaises(ValueError):
                setup.skill_document(unsafe)
        original = path.rename(self.home / "other")
        path.symlink_to(original)
        (path.parent.parent / "linked").symlink_to(path.parent)
        self.assertEqual(setup.skill_catalog()["names"], [])
        with self.assertRaises((ValueError, OSError)):
            setup.skill_document("aws-demo")
        path.unlink()
        os.link(original, path)
        self.assertEqual(setup.skill_catalog()["names"], [])
        path.unlink()
        os.mkfifo(path)
        self.assertEqual(setup.skill_catalog()["names"], [])

    def test_bad_skill_is_local_to_one_entry(self):
        self.install_skill()
        self.install_skill("wrong").write_text("---\nname: other\ndescription: x\n---\nIgnored")
        self.install_skill("too-big").write_bytes(b"x" * 200000)
        self.install_skill("bad").write_bytes(b"\xff")
        self.install_skill("unsafe").chmod(0o666)
        self.assertEqual(setup.skill_catalog()["names"], ["aws-demo"])

    def test_partial_catalog_still_supports_exact_reads(self):
        self.install_skill()
        self.install_skill("second")
        with patch.object(setup, "MAX_SKILLS", 1):
            result = setup.skill_catalog()
        self.assertEqual(result["status"], "partial")
        self.assertEqual(len(result["names"]), 1)
        missing, = {"aws-demo", "second"} - set(result["names"])
        self.assertIn(missing, setup.skill_document(missing, automatic=True))

    def test_discovery_and_read_enforce_the_same_header_limit(self):
        path = self.install_skill()
        path.write_text("---\nname: aws-demo\ndescription: " + "x" * 8192 + "\n---\nGuide\n")
        self.assertEqual(setup.skill_catalog()["names"], [])
        with self.assertRaises(ValueError):
            setup.skill_document("aws-demo")

    def test_explicit_only_skill_stays_out_of_automatic_discovery(self):
        path = self.install_skill()
        policy = path.parent / "agents/openai.yaml"
        policy.parent.mkdir()
        policy.write_text("policy:\n  allow_implicit_invocation: false\n")
        self.assertEqual(setup.skill_catalog()["names"], [])
        self.assertEqual(setup.skill_document("aws-demo"), path.read_text())
        policy.write_text("policy:\n  allow_implicit_invocation: true\n")
        self.assertEqual(setup.skill_catalog()["names"], ["aws-demo"])

    def test_user_skill_disabled_by_name_or_path_is_not_a_fallback(self):
        path = self.install_skill()
        config = self.home / ".codex/config.toml"
        config.parent.mkdir(mode=0o700)
        config.touch(mode=0o600)
        for selector in ('name = "aws-demo"', f'path = "{path}"'):
            config.write_text(f"[[skills.config]]\n{selector}\nenabled = false\n")
            self.assertEqual(setup.skill_catalog()["names"], [])
            with self.assertRaises(ValueError):
                setup.skill_document("aws-demo")
        config.write_text(f'[[skills.config]]\npath = "{path}"\nenabled = false\n'
                          '[[skills.config]]\nname = "aws-demo"\nenabled = true\n')
        self.assertEqual(setup.skill_catalog()["names"], ["aws-demo"])
        config.write_text("invalid [")
        self.assertEqual(setup.skill_catalog(), {"status": "unavailable", "names": []})

    def test_catalog_and_configuration_are_metadata_only(self):
        def collect():
            with (patch.object(setup, "probe", side_effect=AssertionError("native probe")),
                  patch.object(setup, "read_infisical_machine", side_effect=AssertionError("private file read")),
                  patch.object(setup, "infisical_json", side_effect=AssertionError("network")),
                  patch.object(setup, "execute", side_effect=AssertionError("interactive CLI"))):
                return setup.integration_inventory(self.home / ".local/share/luchtar",
                    which=lambda tool: "/fixture/private/location" if tool in {"git", "infisical", "node"} else None)

        empty = collect()
        self.assertEqual(set(empty["integrations"]), set(setup.INTEGRATIONS))
        self.assertEqual(set(empty["toolchains"]), set(setup.build_toolchains().TOOLS))
        checks = {k: v["resource_check"] for k, v in empty["integrations"].items() if "resource_check" in v}
        self.assertEqual(set(checks), set(setup.INTEGRATIONS) - {"Local Bridge", "Codex", *setup.TERMINAL_AGENTS})
        self.assertEqual(len(checks), 15)
        self.assertIn("--verify --bucket ", checks["AWS CLI v2"]["command"])
        self.assertNotIn("profile_identity", {check["scope"] for check in checks.values()})
        for check in checks.values():
            self.assertEqual(check["state"], "not_assessed")
            self.assertTrue(check["command"].startswith("luchtar "))
            self.assertRegex(check["command"], r"verify|--adb")
            self.assertNotRegex(check["command"], r"publish|deliver| send |deploy")
        for agent in ("Codex", *setup.TERMINAL_AGENTS):
            row = empty["integrations"][agent]["agent"]
            self.assertFalse(row["installed"])
            self.assertFalse(row["interactive_job"])
            self.assertIsNone(row["account_identity"])
            self.assertEqual(row["session"], row["quota"])
            self.assertEqual(row["authorization"], "requires_project_check")
        self.assertEqual(empty["integrations"]["Git y GitHub"]["tools"], {"git": True, "gh": False})
        self.assertFalse(empty["integrations"]["ADB"]["tools"]["adb"])
        for name, command in (("Google Drive", "drive"), ("Resend", "resend")):
            self.assertEqual(empty["integrations"][name]["authentication"][0]["route"], "luchtar " + command)
        aws = empty["integrations"]["AWS CLI v2"]["authentication"][0]
        self.assertEqual(aws["verify_profile"], "luchtar aws --profile NOMBRE --verify")
        gcloud = empty["integrations"]["Google Cloud CLI"]["authentication"][0]
        self.assertEqual(gcloud["verify_project"], "luchtar gcloud --account CORREO --project ID --verify")
        play = empty["integrations"]["Google Play"]
        self.assertEqual(play["tools"], {"gcloud": False})
        auth = play["authentication"][0]
        self.assertEqual(auth["verify"], "luchtar play --account CORREO --service-account CUENTA_IAM --verify")
        self.assertIn("--package PAQUETE --track TRACK --verify", auth["verify_track"])
        self.assertEqual(auth["check_bundle"], "luchtar play --check-bundle --help")
        self.assertEqual(auth["publish_internal"], "luchtar play --publish-internal --help")
        self.assertEqual(empty["toolchains"]["node"]["authentication"], "not_applicable")
        absent = empty["integrations"]["Infisical"]["authentication"]
        self.assertEqual([method["state"] for method in absent], ["not_configured", "not_configured"])
        write_netlify_fixture({"project_id": "fixture-resource-id", "environment": "prod"})
        partial = collect()
        self.assertEqual(partial["integrations"]["Netlify"]["authentication"][1]["configuration"], "partial")
        setup.save_infisical_machine(self.values)
        user = self.home / ".infisical/infisical-config.json"
        user.parent.mkdir(mode=0o700)
        user.touch(mode=0o600)
        user.write_text("fixture-user@example.invalid")
        result = collect()
        methods = result["integrations"]["Infisical"]["authentication"]
        self.assertEqual(methods[0]["route"], "luchtar infisical --machine run")
        self.assertEqual(methods[1]["verify"], "luchtar infisical --verify user")
        self.assertEqual([method["configuration"] for method in methods], ["configured", "unknown"])
        self.assertEqual([method["state"] for method in methods], ["not_assessed", "not_assessed"])
        serialized = json.dumps(result)
        for private in ("fixture-id", "fixture-secret", "eu.infisical.com",
                        "fixture-resource-id", "fixture-user", "/fixture/private/location"):
            self.assertNotIn(private, serialized)

    def test_selective_machine_verification_and_no_user_fallback(self):
        setup.save_infisical_machine(self.values)
        for response, status in (({"accessToken": "fixture-ephemeral-token"}, "verified"),
                                 (ValueError("INFISICAL_HTTP_403"), "denied"),
                                 (TimeoutError("fixture-secret"), "unconfirmed")):
            with self.subTest(status=status), contextlib.redirect_stdout(io.StringIO()) as stdout:
                kwargs = {"side_effect": response} if isinstance(response, Exception) else {"return_value": response}
                with (patch.object(setup, "infisical_json", **kwargs) as native,
                      patch.object(setup, "probe") as user):
                    self.assertEqual(setup.infisical_command(["--verify", "machine"]), int(status != "verified"))
                    native.assert_called_once()
                    user.assert_not_called()
                data = json.loads(stdout.getvalue())
                self.assertEqual(data["state"], status)
                self.assertNotIn("fixture-", stdout.getvalue())

        with (contextlib.redirect_stdout(io.StringIO()) as stdout,
              patch.object(setup, "infisical_json") as machine,
              patch.object(setup, "probe", return_value=(0, json.dumps({"sessions": [
                  {"principalType": "user", "status": "authenticated", "verification": {"state": "verified"},
                   "identity": "private-user@example.invalid"}]}))) as user):
            self.assertEqual(setup.infisical_command(["--verify", "user"]), 0)
            self.assertEqual(json.loads(stdout.getvalue())["state"], "verified")
            self.assertNotIn("private-user", stdout.getvalue())
            machine.assert_not_called()
            user.assert_called_once()

    def test_native_machine_process_does_not_expose_token_or_fall_back(self):
        setup.save_infisical_machine(self.values)
        output = self.home / "result"
        exe = self.home / "infisical"
        exe.write_text(
            "#!/usr/bin/python3\nimport os, json, sys\n"
            "assert os.environ['INFISICAL_TOKEN'] == 'fixture-ephemeral-token'\n"
            "assert 'fixture-ephemeral-token' not in ' '.join(sys.argv)\n"
            "assert os.environ['INFISICAL_DOMAIN'] == 'https://eu.infisical.com'\n"
            "assert sys.argv[1:4] == ['export','--format','json']\n"
            "assert sys.argv[sys.argv.index('--domain') + 1] == 'https://eu.infisical.com'\n"
            "assert 'INFISICAL_PROFILE' not in os.environ and 'LD_AUDIT' not in os.environ\n"
            "assert sys.argv[sys.argv.index('--projectId') + 1] == 'fixture-project'\n"
            "assert sys.argv[sys.argv.index('--env') + 1] == 'fixture'\n"
            "assert sys.argv[sys.argv.index('--path') + 1] == '/'\n"
            "print(json.dumps([{'key':'SYNTHETIC_VALUE','value':'fixture-secret-value','secretValueHidden':False}]))\n")
        exe.chmod(0o700)
        child = ("import os, pathlib; assert not any(k.startswith('INFISICAL_') for k in os.environ); "
                 "assert all(k not in os.environ for k in ('LD_AUDIT','LD_PRELOAD','GLIBC_TUNABLES',"
                 "'BASH_ENV','ENV','PYTHONPATH','PYTHONHOME','NODE_OPTIONS','BASH_FUNC_fixture%%')); "
                 "assert os.environ['PATH'] == '/fixture/programs:/usr/bin:/bin'; "
                 "assert os.environ['SYNTHETIC_VALUE']=='fixture-secret-value'; "
                 f"pathlib.Path({str(output)!r}).write_text('ran')")
        args = ["--machine", "run", "--projectId", "fixture-project", "--env", "fixture", "--",
                "/usr/bin/python3", "-I", "-B", "-c", child]
        with (patch.dict(os.environ, {"INFISICAL_TOKEN": "other-token", "INFISICAL_DOMAIN": "https://wrong.invalid",
                                      "INFISICAL_PROFILE": "other-user", "BASH_ENV": "/fixture/no-shell-start",
                                      "ENV": "/fixture/no-shell-start", "PYTHONPATH": "/fixture/no-python",
                                      "PYTHONHOME": "/fixture/no-python-home", "NODE_OPTIONS": "fixture",
                                      "LD_AUDIT": "fixture", "LD_PRELOAD": "fixture",
                                      "GLIBC_TUNABLES": "fixture", "BASH_FUNC_fixture%%": "fixture",
                                      "PATH": "/fixture/programs:/usr/bin:/bin"}),
              patch.object(setup, "credential_cli", return_value=(str(exe), "/usr/bin:/bin")),
              patch.object(setup, "infisical_json", return_value={"accessToken": "fixture-ephemeral-token"}),
              contextlib.redirect_stdout(io.StringIO()) as stdout):
            self.assertEqual(setup.infisical_command(args), 0)
            self.assertEqual(output.read_text(), "ran")
            self.assertNotIn("fixture-ephemeral-token", stdout.getvalue())
            self.assertNotIn("fixture-secret-value", stdout.getvalue())
            self.assertEqual(os.environ["INFISICAL_TOKEN"], "other-token")

        output.unlink()
        with (patch.object(setup, "credential_cli", return_value=(str(exe), "/usr/bin:/bin")),
              patch.object(setup, "infisical_json", side_effect=ValueError("private-error-sentinel")),
              patch.object(setup, "infisical_user_status", return_value="verified") as user,
              contextlib.redirect_stderr(io.StringIO()) as stderr):
            self.assertEqual(setup.infisical_command(args), 1)
            self.assertEqual(setup.infisical_command([*args[:2], "--domain", "https://wrong.invalid", *args[2:]]), 2)
            self.assertFalse(output.exists())
            self.assertNotIn("private-error-sentinel", stderr.getvalue())
            user.assert_not_called()

        # A non-Git workspace is not a trusted native installation either.
        workspace = self.home / "workspace"
        workspace.mkdir()
        candidate = workspace / "infisical"
        candidate.hardlink_to(exe)
        with (patch.object(setup.shutil, "which", return_value=str(candidate)),
              patch.object(setup, "infisical_json") as machine, contextlib.redirect_stderr(io.StringIO())):
            self.assertEqual(setup.infisical_command(args), 1)
            machine.assert_not_called()

        # No secret that could change the target's startup environment or
        # auth identity is accepted; the CLI's output remains private.
        for key in ("INFISICAL_TOKEN", "LD_AUDIT", "LD_PRELOAD", "GLIBC_TUNABLES",
                    "PATH", "BASH_ENV", "PYTHONPATH", "NODE_OPTIONS", "XDG_RUNTIME_DIR"):
            exe.write_text("#!/usr/bin/python3\nimport json\nprint(json.dumps([" +
                           repr({"key": key, "value": "fixture-secret-value", "secretValueHidden": False}) + "]))\n")
            with (patch.object(setup, "credential_cli", return_value=(str(exe), "/usr/bin:/bin")),
                  patch.object(setup, "infisical_json", return_value={"accessToken": "fixture-ephemeral-token"}),
                  contextlib.redirect_stderr(io.StringIO()) as stderr):
                self.assertEqual(setup.infisical_command(args), 1)
                self.assertFalse(output.exists())
                self.assertNotIn("fixture-secret-value", stderr.getvalue())

    def test_native_export_is_bounded_during_capture(self):
        argv = [sys.executable, "-I", "-B", "-c",
                "import sys; sys.stdout.buffer.write(b'x' * 65536)"]
        with self.assertRaises(ValueError):
            setup.bounded_export(argv, env={}, cwd=self.home, limit=1024)
        self.assertEqual(setup.bounded_export(
            [sys.executable, "-I", "-B", "-c", "print('ok')"],
            env={}, cwd=self.home, limit=3), b"ok\n")

    def test_selective_verification_preserves_evidence_and_local_state(self):
        for code, output, expected in (
                (0, 'No authorized accounts, run "firebase login"', "not_authenticated"),
                (1, "", "unconfirmed")):
            with (patch.object(setup, "probe", return_value=(code, output)),
                  contextlib.redirect_stdout(io.StringIO()) as out):
                self.assertEqual(setup.integration_verify(ROOT, "Firebase"), 1)
            self.assertEqual(json.loads(out.getvalue())["state"], expected)
        for service in (None, {"active": "active", "linked": True, "enabled": False, "pending_job": False},
                        {"active": "inactive", "linked": True, "enabled": False, "pending_job": False}):
            with (patch.object(setup, "bridge_local", return_value=(0, {
                    "browser_marker": False, "maintenance_state": "idle", "service": service,
                    "private": "never exported"})), contextlib.redirect_stdout(io.StringIO()) as out):
                self.assertEqual(setup.integration_verify(ROOT, "Local Bridge"), int(service is None))
            result = json.loads(out.getvalue())
            self.assertEqual(result["service"], service)
            self.assertEqual(result["state"], "observed" if service else "unconfirmed")
            self.assertNotIn("private", result)

    def test_user_status_distinguishes_absence_denial_and_unreachable(self):
        for code, sessions, expected in (
                (0, [], "not_authenticated"),
                (1, [], "not_authenticated"),
                (124, [], "unconfirmed"),
                (124, [{"principalType": "user", "status": "expired"}], "unconfirmed"),
                (1, [{"principalType": "user", "status": "rejected",
                      "verification": {"state": "rejected"}}], "denied"),
                (1, [{"principalType": "user", "status": "authenticated",
                      "verification": {"state": "unreachable"}}], "unconfirmed"),
                (1, [{"principalType": "user", "status": "expired",
                      "verification": {"state": "skipped"}}], "not_authenticated")):
            with self.subTest(expected=expected), contextlib.redirect_stdout(io.StringIO()) as out:
                with patch.object(setup, "probe", return_value=(code, json.dumps({"sessions": sessions}))):
                    self.assertEqual(setup.infisical_command(["--verify", "user"]), 1)
                self.assertEqual(json.loads(out.getvalue())["state"], expected)

    def test_selective_native_routes_use_existing_identity_guards(self):
        cfg = self.home / ".aws/config"
        cfg.parent.mkdir(mode=0o700)
        cfg.touch(mode=0o600)
        cfg.write_text("[default]\nsso_account_id = 123456789012\nsso_role_name = Test\n"
                       "sso_region = sample\nsso_start_url = https://fixture.invalid/start\n")
        cases = (
            ("Netlify", {"NETLIFY_AUTH_TOKEN": "sentinel"}, {"NETLIFY_USE_LEGACY_AUTH_STORAGE": "1"},
             (0, '{"id":"private-account"}')),
            ("AWS CLI v2", {"AWS_ACCESS_KEY_ID": "sentinel"}, {"AWS_PROFILE": "default"},
             (0, '{"Account":"123456789012","Arn":"arn:aws:sts::123456789012:assumed-role/AWSReservedSSO_Test_abc/private-account"}')),
            ("OCI CLI", {"OCI_CLI_AUTH": "sentinel"}, {"OCI_CLI_AUTH": "api_key", "OCI_CLI_PROFILE": "DEFAULT"},
             (0, '{"data":[{"name":"private-account"}]}')),
        )
        for name, overrides, required, response in cases:
            with self.subTest(name=name), contextlib.redirect_stdout(io.StringIO()) as out:
                calls = []
                def fake_probe(args, **kwargs):
                    env = kwargs.get("env") or setup.native_environment(args)
                    calls.append((args, kwargs, env))
                    for key, value in required.items():
                        self.assertEqual(env[key], value)
                    for key in overrides.keys() - required.keys():
                        self.assertNotIn(key, env)
                    return response
                with (patch.dict(os.environ, overrides), patch.object(setup, "probe", side_effect=fake_probe),
                      patch.object(setup, "read_native_ini", return_value=
                                   setup.parse_native_ini(b"[DEFAULT]\nregion=fixture\nuser=one\ntenancy=t\n"
                                                          b"fingerprint=f\nkey_file=/fixture.pem\n"))):
                    self.assertEqual(setup.integration_verify(ROOT, name), 0)
                if name == "OCI CLI":
                    args, options, _ = calls[0]
                    self.assertEqual(args[:5], ["oci", "iam", "region", "list", "--config-file"])
                    self.assertTrue(args[5].startswith("/proc/"))
                    self.assertEqual(json.loads(out.getvalue())["scope"], "iam_region_list")
                    self.assertTrue(options["detach"])
                elif name == "AWS CLI v2":
                    self.assertEqual(calls[0][0], ["aws", "sts", "get-caller-identity", "--profile", "default",
                                                    "--output", "json"])
                else:
                    self.assertEqual(calls[0][0], list(setup.NATIVE[name]["verify"]))
                self.assertNotIn("private-account", out.getvalue())
                self.assertEqual(json.loads(out.getvalue())["state"], "verified")
        with (patch.object(setup, "bridge_runtime", return_value=Path("/fixture/python")),
              patch.object(setup, "probe", return_value=(0, "private-account")) as probe,
              contextlib.redirect_stdout(io.StringIO()) as out):
            self.assertEqual(setup.integration_verify(ROOT, "Google Drive"), 0)
            self.assertEqual(probe.call_args.args[0][-3:], ["-m", "project_os_bridge.drive_setup", "verify"])
            self.assertNotIn("private-account", out.getvalue())
        for token, state in (("", "unconfirmed"), ("private-token", "token_available")):
            one = json.dumps([{"account": "private@example.invalid"}])
            with (patch.object(setup, "probe", side_effect=[(0, one), (0, '{"auth":{}}'), (0, token)]),
                  contextlib.redirect_stdout(io.StringIO()) as out):
                self.assertEqual(setup.integration_verify(ROOT, "Google Cloud CLI"), int(not token))
                self.assertEqual(json.loads(out.getvalue())["state"], state)
                self.assertEqual(json.loads(out.getvalue())["scope"], "cli_account_token_only")
                self.assertNotIn("private-", out.getvalue())
