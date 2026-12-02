import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from test_select import selector

ROOT = Path(__file__).resolve().parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "tools" / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


setup = load("provider_setup")
tui = load("enrollment_tui")
local = selector.project_local


class RecordingUI:
    def __init__(self, consent=True):
        self.consented = consent
        self.shown = []
        self.progress_events = []

    def clear(self):
        pass

    def progress(self, label):
        self.progress_events.append(label)

    def show(self, title, lines):
        self.shown.append((title, lines))

    def confirm(self, *_):
        return self.consented


class Providers(unittest.TestCase):
    def test_resend_authorized_recipient_list_is_read_only(self):
        ui = RecordingUI()
        flow = tui.Enrollment(selector, setup, ui=ui)
        flow.query = Mock(return_value={"configured": True, "recipients": [
            {"email": "recipient@example.test", "scopes": ["demo", "installation"]}]})
        flow.action = Mock()
        self.assertTrue(flow.resend_operation("Resend", "recipients", {}, True))
        flow.query.assert_called_once_with("resend-recipients")
        flow.action.assert_not_called()
        self.assertIn("recipient@example.test — demo, Mantenimiento", str(ui.shown))
        flow.query.return_value = None
        self.assertFalse(flow.resend_operation("Resend", "recipients", {}, True))

    def test_monitor_refreshes_maintenance_and_opens_evidence(self):
        ui = RecordingUI()
        ident = "1" * 64
        ui.menu = Mock(side_effect=["refresh", ident, "back"])
        flow = tui.Enrollment(selector, setup, ui=ui)
        flow.status = Mock(return_value={"prepared": True})
        row = {"id": ident, "state": "SUCCEEDED", "elapsed_seconds": None,
               "project": "installation", "resource": "maintenance", "operation": "maintenance-update"}
        page = {"jobs": [row], "next_cursor": None}
        flow.query = Mock(side_effect=[{"jobs": [], "next_cursor": None}, page,
                                       {"id": ident, "state": "SUCCEEDED", "resend_receipts": ["accepted"]}, page])
        flow.monitor()
        self.assertEqual(flow.query.call_args_list[2].args, ("jobs", "--job", ident))
        self.assertIn("accepted", str(ui.shown))
        self.assertIn("maintenance-update", str(ui.menu.call_args_list[1].args))

    def test_drive_import_retry_only_before_oauth_and_one_confirmation(self):
        for codes, expected in (([3, 0], True), ([1], False)):
            with self.subTest(codes=codes):
                ui = RecordingUI()
                ui.confirm = Mock(return_value=True)
                ui.guide = Mock(return_value=True)
                flow = tui.Enrollment(selector, setup, ui=ui)
                directory = ROOT / "fixture-import"
                candidate = directory / "client.json"
                with (patch.object(setup, "bridge_runtime", return_value=Path("/fixture/python")),
                      patch.object(setup, "drive_import_directory", return_value=directory),
                      patch.object(setup, "drive_import_candidates", return_value=[candidate]),
                      patch.object(setup, "execute", side_effect=codes) as run):
                    self.assertEqual(flow.drive_operation("Google Drive", "configure", {}, False), expected)
                ui.confirm.assert_called_once()
                self.assertEqual(run.call_count, len(codes))
                self.assertEqual(ui.guide.call_count, len(codes))
                for call in run.call_args_list:
                    self.assertEqual(call.args[0].count("--client-json"), 1)
                    self.assertEqual(call.args[0][-3:], ["--client-json", str(candidate), "--import-client"])
        ui = RecordingUI(consent=False)
        flow = tui.Enrollment(selector, setup, ui=ui)
        with patch.object(setup, "execute") as run, patch.object(setup, "drive_import_directory") as directory:
            self.assertFalse(flow.drive_operation("Google Drive", "configure", {}, False))
            run.assert_not_called()
            directory.assert_not_called()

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

    def test_provider_catalog_declares_fields_secrets_and_common_handler(self):
        self.assertEqual(setup.PROVIDERS.keys(), {"git", "Codex", "Supabase", "Vercel",
            "ADB", "Local Bridge", "Infisical", "Resend", "Google Drive"})
        for key, model in setup.PROVIDERS.items():
            with self.subTest(provider=key):
                self.assertTrue(model["disconnect"])
                self.assertIsInstance(model["fields"], tuple)
                self.assertIsInstance(model["secrets"], tuple)
                self.assertTrue(callable(getattr(tui.Enrollment, model["handler"])))
                self.assertEqual(bool(model["secrets"]), key != "ADB")

    def test_common_provider_menu_dispatches_all_lifecycle_actions(self):
        for key, model in setup.PROVIDERS.items():
            with self.subTest(provider=key):
                ui = RecordingUI()
                ui.menu = Mock(side_effect=["configure", "verify", "disconnect", "back"])
                flow = tui.Enrollment(selector, setup, ui=ui)
                flow.status = Mock(return_value={"prepared": True,
                    "service": {"active": "active", "pending_job": False}, "consent": {"browser": True}})
                flow.integration_states = Mock(return_value=dict.fromkeys(
                    model["states"], "Activo" if key == "Local Bridge" else "Configurado"))
                with patch.object(flow, model["handler"], return_value=True) as handler:
                    self.assertFalse(flow.provider_menu(key))
                    self.assertEqual([call.args[1] for call in handler.call_args_list],
                                     ["configure", "verify", "disconnect"])
                    for call in ui.menu.call_args_list:
                        options = dict(call.args[1])
                        self.assertEqual(options["configure"], "Editar configuración")
                        self.assertIn("verify", options)
                        self.assertIn("disconnect", options)

    def test_existing_sessions_are_reused_in_common_flow(self):
        for name in ("GitHub CLI", "Codex", "Supabase", "Vercel"):
            provider = setup.NATIVE[name]
            ui = RecordingUI()
            with (self.subTest(name=name), patch.object(setup, "prepare_native_gh", return_value=True),
                  patch.object(setup, "github_https_ready", return_value=True),
                  patch.object(setup, "configure_codex_permissions", return_value=False) as permissions):
                setup.native_setup(name, provider, ui, root=ROOT, which=lambda _: "/usr/bin/tool",
                    run=lambda _: (0, "sensitive vendor output"),
                    launch=lambda _: self.fail("A working session must not be replaced."))
                self.assertIn("Autenticación verificada", str(ui.shown))
                self.assertNotIn("sensitive vendor output", str(ui.shown))
                self.assertEqual(permissions.call_count, int(name == "Codex"))

    def test_codex_permissions_native_batch_is_scoped_and_idempotent(self):
        import copy
        config = {"model": "custom-model", "default_permissions": "personal",
                  "projects": {"/fixture/project": {"trust_level": "trusted"}},
                  "permissions": {"personal": {"extends": ":workspace"}}}
        before = copy.deepcopy(config)
        calls = []
        def rpc(method, params):
            calls.append((method, params))
            if method == "config/read":
                return {"layers": [{"name": {"type": "user"}, "version": "v1",
                                    "config": copy.deepcopy(config)}]}
            self.assertEqual(method, "config/batchWrite")
            self.assertEqual(params["expectedVersion"], "v1")
            for edit in params["edits"]:
                self.assertEqual(edit["mergeStrategy"], "replace")
                name = edit["keyPath"].removeprefix("permissions.")
                config["permissions"][name] = copy.deepcopy(edit["value"])
            return {"status": "ok"}
        self.assertFalse(setup.reconcile_codex_permissions(rpc, verify_only=True))
        with self.assertRaises(PermissionError):
            setup.reconcile_codex_permissions(rpc, confirm=lambda: False)
        self.assertEqual(config, before)
        self.assertTrue(setup.reconcile_codex_permissions(rpc))
        self.assertTrue(setup.reconcile_codex_permissions(rpc, verify_only=True))
        self.assertFalse(setup.reconcile_codex_permissions(rpc))
        self.assertEqual([m for m, _ in calls], ["config/read", "config/read", "config/read",
            "config/batchWrite", "config/read", "config/read"])
        for name, profile in setup.CODEX_PERMISSIONS.items():
            self.assertTrue(config["permissions"][name]["network"]["enabled"])
            self.assertTrue(profile["network"]["allow_local_binding"])
            del config["permissions"][name]
        self.assertEqual(config, before)

    def test_codex_initial_selector_and_existing_legacy_selection(self):
        import copy
        for initial in ({}, {"sandbox_mode": "workspace-write"},
                        {"permissions": copy.deepcopy(setup.CODEX_PERMISSIONS)}):
            with self.subTest(initial=initial):
                config = copy.deepcopy(initial)
                def rpc(method, params):
                    if method == "config/read":
                        return {"layers": [{"name": {"type": "user"}, "version": "v1",
                                            "config": copy.deepcopy(config)}]}
                    for edit in params["edits"]:
                        key = edit["keyPath"]
                        if key.startswith("permissions."):
                            config.setdefault("permissions", {})[key.split(".", 1)[1]] = edit["value"]
                        else:
                            self.assertEqual(key, "default_permissions")
                            config[key] = edit["value"]
                    return {"status": "ok"}
                self.assertFalse(setup.reconcile_codex_permissions(rpc, verify_only=True))
                self.assertTrue(setup.reconcile_codex_permissions(rpc))
                self.assertTrue(setup.reconcile_codex_permissions(rpc, verify_only=True))
                self.assertFalse(setup.reconcile_codex_permissions(rpc))
                self.assertEqual(config["permissions"], setup.CODEX_PERMISSIONS)
                if "sandbox_mode" in initial:
                    self.assertEqual(config["sandbox_mode"], initial["sandbox_mode"])
                    self.assertNotIn("default_permissions", config)
                else:
                    self.assertEqual(config["default_permissions"], ":workspace")

    def test_codex_edit_reuses_session_and_verification_distinguishes_profiles(self):
        provider = setup.NATIVE["Codex"]
        ui = RecordingUI()
        launch = Mock(return_value=0)
        with patch.object(setup, "configure_codex_permissions", return_value=False) as configure:
            self.assertTrue(setup.native_setup("Codex", provider, ui, root=ROOT, edit=True,
                run=lambda _: (0, ""), launch=launch, which=lambda _: "/usr/bin/codex"))
            launch.assert_not_called()
            configure.assert_called_once()
            self.assertTrue(setup.native_setup("Codex", provider, ui, root=ROOT, edit=True,
                reconnect=True, run=lambda _: (0, ""), launch=launch, which=lambda _: "/usr/bin/codex"))
            launch.assert_called_once_with(["codex", "login"])
        with patch.object(setup, "codex_permissions_ready", return_value=False):
            self.assertFalse(setup.native_verify("Codex", provider, ui, root=ROOT, run=lambda _: (0, "")))
            self.assertIn("perfiles pendientes", str(ui.shown))
        with patch.object(setup, "codex_permissions_ready", return_value=True):
            self.assertTrue(setup.native_verify("Codex", provider, ui, root=ROOT, run=lambda _: (0, "")))

    def test_codex_rpc_diagnostic_keeps_ambiguous_errors_read_only(self):
        missing = ("failed to resolve feature override precedence: config defines "
                   "`[permissions]` profiles but does not set `default_permissions`")
        cases = (
            ("initialize", -32603, missing, "Error: app-server could not initialize", "", missing),
            ("config/read", -32603, missing + ".", "Error: config is invalid", "", missing + "."),
            ("config/read", -32000, missing, "", "Error: config load failed", "(-32000)"),
            ("config/read", None, None, missing, "Error: app-server exited", "CODEX_CONFIG_RPC_INCOMPLETE"),
            ("initialize", None, "invalid", "", "Error: malformed response", "CODEX_CONFIG_RPC_INVALID"),
            ("config/read", -32603, 'token="fixture-rpc-value"', "", "OPENAI_API_KEY=fixture-stderr-value",
             "[OMITTED: PRIVATE_OR_UNBOUNDED]"),
            ("config/read", -32603, "é" * 2049, "", "flood", "[OMITTED: TEXT_LIMIT]"),
        )
        fixture = """
import json
import os
import sys

phase, code, detail, early, late = json.loads(sys.argv[1])
for line in sys.stdin:
    request = json.loads(line)
    method = request["method"]
    with open("calls", "a") as calls:
        calls.write(method + "\\n")
    if method != phase:
        if "id" in request:
            print(json.dumps({"id": request["id"], "result": {}}), flush=True)
        continue
    print(early, file=sys.stderr, flush=True)
    if code is None:
        if detail is None:
            os.close(1)
        else:
            print("{broken fixture-protocol-value", flush=True)
    else:
        error = {"code": code, "message": detail, "data": "fixture-rpc-data"}
        print(json.dumps({"id": request["id"], "error": error}), flush=True)
    for extra in sys.stdin:
        with open("calls", "a") as calls:
            calls.write(json.loads(extra)["method"] + "\\n")
    print("x" * 131072 if late == "flood" else late, file=sys.stderr, flush=True)
    break
"""
        popen = subprocess.Popen
        for phase, code, detail, early, late, expected in cases:
            with self.subTest(phase=phase, expected=expected), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                ui = RecordingUI()
                ui.confirm = Mock(return_value=True)
                run = Mock(return_value=(0, ""))
                start = Mock(side_effect=lambda _, **kwargs: popen(
                    [sys.executable, "-c", fixture, json.dumps([phase, code, detail, early, late])],
                    **kwargs))
                with patch.object(setup, "native_detect", return_value="Instalado"), \
                     patch.object(setup.subprocess, "Popen", start):
                    self.assertFalse(setup.native_setup("Codex", setup.NATIVE["Codex"], ui,
                                                      root=root, run=run))
                start.assert_called_once()
                ui.confirm.assert_not_called()
                run.assert_not_called()
                methods = ["initialize"] if phase == "initialize" else ["initialize", "initialized", "config/read"]
                self.assertEqual((root / "calls").read_text().splitlines(), methods)
                diagnostic = ui.shown[-1][1][-1]
                self.assertTrue(diagnostic.startswith(phase + ": CODEX_CONFIG_"))
                self.assertIn(expected, diagnostic)
                if early:
                    self.assertIn(early, diagnostic)
                if late.startswith("Error"):
                    self.assertIn(late, diagnostic)
                if late == "flood":
                    self.assertIn("[OMITTED: STDERR_LIMIT]", diagnostic)
                for private in ("fixture-rpc-value", "fixture-stderr-value",
                                "fixture-protocol-value", "fixture-rpc-data"):
                    self.assertNotIn(private, diagnostic)

    def test_codex_saved_home_and_pending_state_are_reused_without_mutation(self):
        ui = RecordingUI()
        flow = tui.Enrollment(selector, setup, ui=ui)
        status = {"codex_home": "/fixture/custom-codex"}
        with patch.dict(os.environ, {"CODEX_HOME": ""}), patch.object(
                setup, "native_detect", side_effect=lambda p: "Instalado" if p["tool"] == "codex" else "Ausente"), patch.object(
                setup, "probe", return_value=(0, "")), patch.object(setup, "codex_permissions_ready") as ready:
            def check(_):
                self.assertEqual(os.environ["CODEX_HOME"], status["codex_home"])
                return False
            ready.side_effect = check
            states = flow.integration_states(status)
            self.assertEqual(states["Codex"], "Sesión verificada; perfiles pendientes")
            self.assertEqual(os.environ["CODEX_HOME"], "")
            ui.menu = Mock(return_value="keep")
            with patch.object(setup, "native_setup", return_value=True) as native:
                self.assertTrue(flow.native_operation("Codex", "configure", status, True))
                self.assertFalse(native.call_args.kwargs["reconnect"])
            self.assertEqual(os.environ["CODEX_HOME"], "")
        with patch.dict(os.environ, {"CODEX_HOME": "/fixture/explicit"}):
            with setup.codex_environment(status["codex_home"]):
                self.assertEqual(os.environ["CODEX_HOME"], "/fixture/explicit")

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

    def test_unverified_native_session_can_be_disconnected(self):
        ui = RecordingUI()
        ui.menu = Mock(return_value="back")
        flow = tui.Enrollment(selector, setup, ui=ui)
        flow.status = Mock(return_value={})
        flow.integration_states = Mock(return_value={"Vercel": "Sesión no verificada"})
        flow.provider_menu("Vercel")
        self.assertIn("disconnect", dict(ui.menu.call_args.args[1]))

    def test_native_disconnect_requires_consent_and_supported_command(self):
        for name in ("GitHub CLI", "Codex", "Supabase", "Vercel"):
            provider = setup.NATIVE[name]
            launch = Mock(return_value=0)
            with self.subTest(name=name):
                self.assertFalse(setup.native_disconnect(name, provider, RecordingUI(False), root=ROOT,
                    run=lambda _: (0, ""), launch=launch))
                self.assertFalse(setup.native_disconnect(name, provider, RecordingUI(), root=ROOT,
                    run=lambda _: (1, ""), launch=launch))
                launch.assert_not_called()
                self.assertTrue(setup.native_disconnect(name, provider, RecordingUI(), root=ROOT,
                    run=lambda args: (0 if args[-1] == "--help" else 1, ""), launch=launch))
                launch.assert_called_once_with(list(provider["logout"]))
        self.assertNotIn("logout", setup.NATIVE["ADB"])

    def test_native_auth_failure_is_reported_and_does_not_fabricate_verification(self):
        ui = RecordingUI()
        calls = []
        def run(args):
            return (0, "") if args[-1] == "--version" else (1, "private output")
        def launch(args):
            calls.append(args)
            return 1
        with patch.object(setup, "configure_codex_permissions", return_value=False):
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
            installed = {"node": False, "codex": False}
            commands = []

            def which(tool):
                return "/fixture/bin/" + tool if installed.get(tool if tool != "npm" else "node") else None

            def run(args):
                if args == ["node", "--version"]:
                    return 0, "v24.22.3"
                if args == ["npm", "prefix", "-g"]:
                    return 0, "/usr"
                return 0, ""

            def release(tool, _, launch):
                self.assertEqual(tool, "node")
                installed["node"] = True
                return True

            def launch(command):
                commands.append(command)
                self.assertTrue((setup.provider_directory() / "npm/bin").is_dir())
                installed["codex"] = True
                return 0

            with (patch.object(setup, "install_release", side_effect=release) as install,
                  patch.dict(os.environ, {"PATH": "/usr/bin:/bin"}),
                  patch.object(setup, "configure_codex_permissions", return_value=False)):
                provider = setup.NATIVE["Codex"]
                self.assertTrue(setup.native_setup("Codex", provider, ui, root=ROOT,
                                                 run=run, launch=launch, which=which))
                self.assertTrue(setup.native_setup("Codex", provider, ui, root=ROOT,
                                                 run=run, launch=launch, which=which))
                install.assert_called_once()
            self.assertEqual(commands, [["npm", "install", "--global", "--prefix",
                str(setup.provider_directory() / "npm"), "--engine-strict",
                "--registry", "https://registry.npmjs.org", setup.NATIVE["Codex"]["package"]]])
            self.assertEqual(setup.provider_directory().stat().st_mode & 0o777, 0o700)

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
        with patch.object(setup, "install_release", side_effect=release) as installer:
            self.assertIsNone(setup.native_setup("Vercel", setup.NATIVE["Vercel"], ui, root=ROOT,
                                                run=run, launch=launch, which=which))
            self.assertTrue(setup.native_setup("Supabase", setup.NATIVE["Supabase"], ui, root=ROOT,
                                              run=run, launch=launch, which=which))
        self.assertEqual([call.args[0] for call in installer.call_args_list], ["node", "supabase"])
        launch.assert_not_called()

    def test_release_digest_failure_keeps_managed_paths_unpublished_and_retry_works(self):
        import hashlib
        import io

        with tempfile.TemporaryDirectory() as path, patch.object(Path, "home", return_value=Path(path)):
            ui = RecordingUI()
            data = b"synthetic archive bytes"
            digest = hashlib.sha256(data).hexdigest()
            launch = Mock()

            def extract(args):
                self.assertEqual(args[0:2], ["tar", "-xf"])
                binary = Path(args[args.index("-C") + 1]) / "supabase"
                binary.write_text("#!/bin/sh\nexit 0\n")
                binary.chmod(0o700)
                return 0

            with (patch.object(setup.platform, "machine", return_value="x86_64"),
                  patch.object(setup, "ubuntu", return_value=True),
                  patch.object(setup.os, "getuid", return_value=Path(path).stat().st_uid or 1),
                  patch.dict(setup.RELEASES, {"supabase": {"x86_64": ("amd64", digest)}}),
                  patch.object(setup.urllib.request, "urlopen", side_effect=[io.BytesIO(b"corrupt"), io.BytesIO(data)]) as url,
                  patch.dict(os.environ, {"PATH": "/usr/bin:/bin"})):
                if os.geteuid() == 0:
                    # The real installer explicitly rejects root, including in test environments.
                    self.skipTest("Provider install fixture requires an unprivileged user")
                self.assertFalse(setup.install_release("supabase", ui, launch))
                launch.assert_not_called()
                self.assertFalse((setup.provider_directory() / "supabase").exists())
                self.assertTrue(setup.install_release("supabase", ui, extract))
                self.assertIn(str(setup.provider_directory() / "supabase"), os.environ["PATH"])
                self.assertFalse(setup.install_release("supabase", ui, launch))
                self.assertEqual(url.call_count, 2)

    def test_tunnel_archive_digest_and_reuse(self):
        import hashlib
        import io
        import zipfile
        if os.geteuid() == 0:
            self.skipTest("Provider install fixture requires an unprivileged user")
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w") as bundle:
            bundle.writestr("release/tunnel-client", b"synthetic executable")
        payload = archive.getvalue()
        digest = hashlib.sha256(payload).hexdigest()
        ui = RecordingUI()
        with (tempfile.TemporaryDirectory() as path,
              patch.object(Path, "home", return_value=Path(path)),
              patch.object(setup.platform, "machine", return_value="x86_64"),
              patch.object(setup, "ubuntu", return_value=True),
              patch.dict(setup.RELEASES, {"tunnel-client": {"x86_64": ("amd64", digest)}}),
              patch.object(setup.urllib.request, "urlopen", side_effect=[io.BytesIO(b"corrupt"), io.BytesIO(payload)]) as url,
              patch.dict(os.environ, {"PATH": "/usr/bin:/bin"})):
            run = lambda _: (0, setup.TUNNEL_VERSION)
            launch = Mock(side_effect=AssertionError("No external extraction"))
            self.assertIsNone(setup.ensure_tunnel(ui, run=run, launch=launch))
            binary = setup.ensure_tunnel(ui, run=run, launch=launch)
            self.assertIsNotNone(binary)
            self.assertEqual(binary.read_bytes(), b"synthetic executable")
            self.assertEqual(setup.ensure_tunnel(ui, run=run, launch=launch), binary)
            self.assertEqual(url.call_count, 2)
            binary.write_bytes(b"changed")
            self.assertIsNone(setup.installed_tunnel(run=run))
            launch.assert_not_called()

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
                self.assertFalse(setup.prepare_native_gh(RecordingUI(False)))
                self.assertFalse(directory.exists())
                self.assertTrue(setup.prepare_native_gh(RecordingUI()))
                self.assertEqual(directory.stat().st_mode & 0o777, 0o700)
                hosts = directory / "hosts.yml"
                hosts.touch(mode=0o600)
                hosts.write_text("fixture")
                directory.chmod(0o751)
                self.assertFalse(setup.prepare_native_gh(RecordingUI(False)))
                self.assertEqual(directory.stat().st_mode & 0o777, 0o751)
                self.assertTrue(setup.prepare_native_gh(RecordingUI()))
                self.assertEqual(directory.stat().st_mode & 0o777, 0o700)
                self.assertEqual(hosts.read_text(), "fixture")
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

    def test_preparing_bridge_reconciles_existing_codex_session_before_binding(self):
        from copy import deepcopy
        for consent in (True, False):
            with self.subTest(consent=consent):
                ui = RecordingUI(consent)
                ui.menu = Mock(side_effect=["Local Bridge", "back"])
                flow = tui.Enrollment(selector, setup, ui=ui)
                status = {"prepared": False}
                flow.status = Mock(side_effect=lambda: dict(status))
                flow.bridge_provider = Mock(side_effect=lambda *_: status.update(
                    prepared=True, service={"active": "active", "pending_job": False}))
                profile_config = {}
                events = []

                def rpc(method, params):
                    events.append(method)
                    if method == "config/read":
                        return {"layers": [{"name": {"type": "user"}, "version": "v1",
                                            "config": deepcopy(profile_config)}]}
                    self.assertTrue(consent)
                    for edit in params["edits"]:
                        key = edit["keyPath"]
                        if key.startswith("permissions."):
                            profile_config.setdefault("permissions", {})[key.split(".", 1)[1]] = deepcopy(edit["value"])
                        else:
                            self.assertEqual(key, "default_permissions")
                            profile_config[key] = edit["value"]
                    return {"status": "ok"}

                def configure(_, **kwargs):
                    return setup.reconcile_codex_permissions(rpc, **kwargs)

                def bind(*args):
                    self.assertEqual(args[1], ["codex-toolchain"])
                    self.assertEqual(profile_config["permissions"], setup.CODEX_PERMISSIONS)
                    self.assertEqual(profile_config["default_permissions"], ":workspace")
                    events.append("bind")
                    return True

                flow.action = Mock(side_effect=bind)
                with (patch.object(setup.shutil, "which", return_value="/usr/bin/codex"),
                      patch.object(setup, "native_detect", side_effect=lambda p, **_: "Instalado"
                          if p["tool"] == "codex" else "Ausente"),
                      patch.object(setup, "probe", return_value=(0, "")),
                      patch.object(setup, "execute", side_effect=AssertionError("Must reuse session")),
                      patch.object(setup, "configure_codex_permissions", side_effect=configure)):
                    flow.integrations({})
                self.assertEqual(flow.action.call_count, int(consent))
                self.assertIn("config/read", events)
                if consent:
                    self.assertLess(events.index("config/batchWrite"), events.index("bind"))
                else:
                    self.assertNotIn("config/batchWrite", events)
                    self.assertEqual(profile_config, {})

    def test_integrations_dispatch_single_provider_and_return(self):
        ui = RecordingUI()
        ui.menu = Mock(side_effect=["Vercel", "configure", "back", "Infisical", "back"])
        flow = tui.Enrollment(selector, setup, ui=ui)
        flow.status = Mock(return_value={"prepared": True, "service": {"active": "active", "pending_job": False}})
        flow.bridge_provider = Mock()
        with patch.object(setup, "native_detect", return_value="Ausente"), patch.object(
                setup, "native_setup", side_effect=OSError("synthetic")) as native:
            flow.integrations({})
        native.assert_called_once()
        self.assertEqual(native.call_args.args[0], "Vercel")
        flow.bridge_provider.assert_called_once()
        self.assertEqual(flow.bridge_provider.call_args.args[0], "Infisical")
        self.assertEqual(ui.menu.call_count, 5)
        self.assertIn("Operación interrumpida", str(ui.shown))


class ProductMenu(unittest.TestCase):
    def test_new_bridge_uses_direct_contextual_flow(self):
        ui = RecordingUI()
        ui.menu = Mock(side_effect=AssertionError("No administration menu on first setup"))
        flow = tui.Enrollment(selector, setup, ui=ui)
        flow.prepare_bridge = Mock()
        flow.bridge_setup({})
        flow.prepare_bridge.assert_called_once_with({})

    def test_installed_revision_checks_clean_origin_and_main(self):
        sha = "a" * 40
        def run(args):
            cmd = args[3:]
            values = {("rev-parse", "HEAD"): sha,
                      ("rev-parse", "--show-toplevel"): str(ROOT),
                      ("config", "--local", "--get", "remote.origin.url"): setup.ORIGIN,
                      ("status", "--porcelain", "--untracked-files=normal"): "",
                      ("symbolic-ref", "--quiet", "--short", "HEAD"): "main"}
            return 0, values[tuple(cmd)]
        self.assertEqual(setup.installed_revision(ROOT, run=run), sha)
        self.assertIsNone(setup.installed_revision(ROOT, run=lambda _: (0, "invalid")))

    def test_bootstrap_wheel_exact_integrated_ci(self):
        sha = "a" * 40
        wheel = "b" * 64
        repository = {"id": 1456935737}
        run = {"id": 123, "workflow_id": 417662346, "path": ".github/workflows/selector-ci.yml",
               "event": "push", "head_branch": "main", "head_sha": sha, "repository": repository,
               "head_repository": repository, "run_attempt": 2, "status": "completed", "conclusion": "success"}
        jobs = [{"name": name, "head_sha": sha, "status": "completed", "conclusion": "success"}
                for name in ("tests", "probe", "dependency-evidence", "build-backend-evidence")]
        artifact = {"name": "maintenance-wheel-2-" + wheel, "expired": False,
                    "workflow_run": {"id": 123, "repository_id": repository["id"], "head_repository_id": repository["id"],
                                     "head_branch": "main", "head_sha": sha}}
        responses = {
            "actions/runs?head_sha=" + sha + "&event=push&branch=main&per_page=100": {"total_count": 1, "workflow_runs": [run]},
            "actions/runs/123/attempts/2/jobs?per_page=100": {"total_count": 4, "jobs": jobs},
            "actions/runs/123/artifacts?per_page=100": {"total_count": 1, "artifacts": [artifact]}}
        self.assertEqual(local.bootstrap_wheel(sha, api=responses.__getitem__), wheel)
        for obj, key, bad in ((run, "event", "pull_request"), (run, "conclusion", "failure"),
                              (jobs[0], "head_sha", "f" * 40), (artifact, "expired", True),
                              (artifact, "name", "maintenance-wheel-1-" + wheel)):
            with self.subTest(key=key), patch.dict(obj, {key: bad}), self.assertRaises(local.ProjectError):
                local.bootstrap_wheel(sha, api=responses.__getitem__)

    def test_https_not_configured_is_not_error(self):
        flow = tui.Enrollment(selector, setup, ui=RecordingUI())
        row = next(r for r in flow.environment({}) if "HTTPS local" in r)
        self.assertTrue(row.startswith("●"))
        self.assertIn("Sin configurar", row)


    def test_project_menu_has_only_permissions_and_unlink(self):
        ui = RecordingUI()
        ui.menu = Mock(return_value="back")
        flow = tui.Enrollment(selector, setup, ui=ui)
        flow.status = lambda: {"projects": {"demo": {"grants": [], "infisical": False, "resend_scopes": 0}}}
        flow.query = Mock(return_value={"identity": True})
        flow.project_capabilities("demo")
        self.assertEqual([key for key, _ in ui.menu.call_args.args[1]], ["permissions", "unregister", "back"])

    def test_unavailable_bridge_is_not_reported_as_unconfigured(self):
        flow = tui.Enrollment(selector, setup, ui=RecordingUI())
        self.assertEqual(flow.bridge_state({"unavailable": True}), "No verificado")
        self.assertEqual(flow.bridge_actions({"unavailable": True})[0][0], "diagnose-bridge")

    def test_initial_permissions_select_compatible_profiles_without_granting(self):
        ui = RecordingUI()
        ui.menu = Mock(return_value=None)
        flow = tui.Enrollment(selector, setup, ui=ui)
        catalog = {key: ["fixture-" + key] for key in
                   ("prepare", "changes", "expo-test", "expo-typecheck", "flutter-test")}
        proposed = ["prepare", "changes", "expo-test", "expo-typecheck"]
        flow.query = Mock(side_effect=[catalog, proposed])
        flow.action = Mock()
        flow.choose_grants("demo", {"grants": [], "resend_scopes": 0},
                           initial=(ROOT, "owner/demo", {}, 7))
        self.assertEqual(ui.menu.call_args.kwargs["selected"], set(proposed))
        self.assertEqual(set(dict(ui.menu.call_args.args[1])), set(proposed))
        self.assertEqual(flow.query.call_args.args, ("eligible-project", str(ROOT), "demo", "owner/demo", "7"))
        flow.action.assert_not_called()

    def test_permission_revocation_retains_explicit_shared_groups(self):
        ui = RecordingUI()
        ui.menu = Mock(return_value=["prepare"])
        flow = tui.Enrollment(selector, setup, ui=ui)
        flow.query = Mock(return_value={"prepare": ["workspace_prepare", "workspace_context"],
                                       "dirty": ["workspace_prepare", "workspace_context", "workspace_dirty_context"]})
        flow.action = Mock(return_value=True)
        flow.status = Mock(return_value={})
        entry = {"grants": ["workspace_prepare", "workspace_context", "workspace_dirty_context"],
                 "resend_scopes": 0}
        flow.choose_grants("demo", entry)
        self.assertEqual(flow.action.call_args.args[1], ["project-edit", "demo", "--add",
                         "--remove", "dirty", "--retain", "prepare", "--expected", "workspace_context",
                         "workspace_dirty_context", "workspace_prepare", "--notifications", "keep",
                         "--expected-count", "0"])

    def test_partial_grant_is_visible_and_removable(self):
        ui = RecordingUI()
        ui.menu = Mock(return_value=[])
        flow = tui.Enrollment(selector, setup, ui=ui)
        flow.query = Mock(return_value={"dirty": ["workspace_context", "workspace_dirty_context", "workspace_prepare"]})
        flow.action = Mock(return_value=True)
        flow.status = Mock(return_value={})
        flow.choose_grants("demo", {"grants": ["workspace_dirty_context"], "resend_scopes": 0})
        self.assertIn("dirty", ui.menu.call_args.kwargs["selected"])
        self.assertIn("parcial", ui.menu.call_args.args[1][0][1])
        self.assertEqual(flow.action.call_args.args[1][:5], ["project-edit", "demo", "--add", "--remove", "dirty"])
        ui.menu.return_value = ["dirty"]
        flow.action.reset_mock()
        flow.choose_grants("demo", {"grants": ["workspace_dirty_context"], "resend_scopes": 0})
        flow.action.assert_not_called()
        ui.menu.return_value = ["dirty", "complete:dirty"]
        flow.choose_grants("demo", {"grants": ["workspace_dirty_context"], "resend_scopes": 0})
        self.assertEqual(flow.action.call_args.args[1][:4], ["project-edit", "demo", "--add", "dirty"])

    def test_unchecking_notifications_revokes_project_scope(self):
        ui = RecordingUI()
        ui.menu = Mock(return_value=[])
        flow = tui.Enrollment(selector, setup, ui=ui)
        flow.query = Mock(return_value={})
        flow.status = Mock(return_value={})
        flow.action = Mock(return_value=True)
        flow.choose_grants("demo", {"grants": [], "resend_scopes": 2})
        self.assertEqual(flow.action.call_args.args[1], ["project-edit", "demo", "--add", "--remove",
                         "--retain", "--expected", "--notifications", "revoke", "--expected-count", "2"])

    def test_update_reuses_approved_preview_and_existing_runner(self):
        ui = RecordingUI()
        ui.menu = Mock(side_effect=["search", "back"])
        flow = tui.Enrollment(selector, setup, ui=ui)
        flow.status = Mock(return_value={"prepared": True, "revision": "a" * 40, "service": {"active": "active", "pending_job": False}})
        flow.query = Mock(return_value={"state": "available", "expected_sha": "a" * 40,
                                        "target_sha": "b" * 40, "wheel_sha256": "c" * 64, "ci_run_id": 123})
        flow.action = Mock(return_value=True)
        with patch.object(local, "canonical_json", return_value={"object": {"sha": "b" * 40}}), patch.object(local, "bootstrap_wheel", return_value="c" * 64):
            self.assertTrue(flow.update())
        self.assertEqual(flow.action.call_args.args[1], ["update-apply", "a" * 40, "b" * 40, "c" * 64, "123"])
        flow.query.return_value = {"state": "ci_pending_or_unverified"}
        ui.menu.side_effect = ["search", "back"]
        flow.action.reset_mock()
        with patch.object(local, "canonical_json", return_value={"object": {"sha": "b" * 40}}), patch.object(local, "bootstrap_wheel", return_value="c" * 64):
            self.assertFalse(flow.update())
        flow.action.assert_not_called()

    def test_update_does_not_apply_changed_evidence(self):
        ui = RecordingUI()
        ui.menu = Mock(side_effect=["search", "back"])
        flow = tui.Enrollment(selector, setup, ui=ui)
        flow.status = Mock(return_value={"prepared": True, "revision": "a" * 40,
                                         "service": {"active": "active", "pending_job": False}})
        flow.query = Mock(return_value={"state": "available", "expected_sha": "a" * 40,
                                       "target_sha": "d" * 40, "wheel_sha256": "c" * 64, "ci_run_id": 123})
        flow.action = Mock()
        with patch.object(local, "canonical_json", return_value={"object": {"sha": "b" * 40}}), patch.object(local, "bootstrap_wheel", return_value="c" * 64):
            self.assertFalse(flow.update())
        flow.action.assert_not_called()

    def test_update_missing_shared_session_never_applies(self):
        ui = RecordingUI()
        ui.menu = Mock(side_effect=["search", "back"])
        flow = tui.Enrollment(selector, setup, ui=ui)
        flow.status = Mock(return_value={"prepared": True, "revision": "a" * 40,
                                         "service": {"active": "active", "pending_job": False}})
        flow.query = Mock(return_value=None)
        flow.action = Mock()
        with patch.object(local, "canonical_json", return_value={"object": {"sha": "b" * 40}}), patch.object(
                local, "bootstrap_wheel", return_value="c" * 64):
            self.assertFalse(flow.update())
        flow.query.assert_called_once_with("update-info")
        flow.action.assert_not_called()

    def test_browser_completion_groups_all_five_and_preserves_revocations(self):
        ui = RecordingUI()
        ui.menu = Mock()
        flow = tui.Enrollment(selector, setup, ui=ui)
        capabilities = {"admin", "browser", "diagnostics", "github", "maintenance"}
        state = {"prepared": True, "service": {"active": "active", "pending_job": False},
                 "consent": dict.fromkeys(capabilities, False)}
        flow.status = Mock(return_value=state)
        flow.action = Mock(return_value=True)
        ui.menu.return_value = sorted(capabilities)
        self.assertTrue(flow.complete_browser(initial=True))
        self.assertEqual(ui.menu.call_args.kwargs["selected"], capabilities)
        self.assertEqual(flow.action.call_args.args[1], ["installation-set", "--selected",
                         *sorted(capabilities), "--expected"])
        flow.action.reset_mock()
        ui.menu.return_value = []
        self.assertTrue(flow.complete_browser())
        self.assertEqual(ui.menu.call_args.kwargs["selected"], set())
        flow.action.assert_not_called()
        ui.menu.return_value = None
        self.assertFalse(flow.complete_browser())
        flow.action.assert_not_called()

    def test_update_current_without_bridge_or_reader(self):
        ui = RecordingUI()
        ui.menu = Mock(side_effect=["search", "back"])
        flow = tui.Enrollment(selector, setup, ui=ui)
        flow.status = Mock(return_value={"revision": "a" * 40})
        flow.query = Mock(side_effect=AssertionError("No authenticated request for current version"))
        with patch.object(local, "canonical_json", return_value={"object": {"sha": "a" * 40}}):
            self.assertFalse(flow.update())
        self.assertIn("coincide con main", str(ui.shown))

    def test_bridge_controls_follow_observed_state(self):
        flow = tui.Enrollment(selector, setup, ui=RecordingUI())
        self.assertEqual([key for key, _ in flow.bridge_actions({})], ["configure-bridge"])
        for state, expected in (("active", ["restart", "stop"]), ("inactive", ["start"]),
                                ("failed", ["restart", "diagnose-bridge"]),
                                ("activating", ["diagnose-bridge"])):
            status = {"prepared": True, "service": {"active": state, "pending_job": False}}
            self.assertEqual([key for key, _ in flow.bridge_actions(status)], expected)


class LocalProjects(unittest.TestCase):
    def git_repo(self, root, name, remote=None):
        folder = root / name
        folder.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(folder)], check=True)
        subprocess.run(["git", "-C", str(folder), "remote", "add", "origin",
                        "https://github.com/" + (remote or "test/" + folder.name) + ".git"], check=True)
        return folder

    def test_bounded_discovery_ignores_dependencies_links_and_deduplicates_subfolders(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = self.git_repo(root, "first")
            second = self.git_repo(root, "work/second")
            self.git_repo(root, "node_modules/unrelated")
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
            first = self.git_repo(root, "first")
            second = self.git_repo(root, "second")
            local.save_workspace(root, [(first, "test/first"), (second, "test/second")], "fixture")
            before = local.read_config(root)
            self.assertEqual(before["repositories"], ["test/first", "test/second"])
            replacement = self.git_repo(root, "other", remote="test/first")
            with self.assertRaises(local.ProjectError):
                local.save_workspace(root, [(replacement, "test/first")])
            self.assertEqual(before, local.read_config(root))

    def test_adoption_preserves_technical_rules_and_reuses_same_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo = self.git_repo(root, "first")
            instructions = repo / "AGENTS.md"
            instructions.write_text("# Technical rules\nUse the existing test command.\n")
            with patch.object(local, "verify_canonical"), patch.object(local, "git_document"):
                self.assertEqual(local.adopt_checkout(repo, ROOT, "f" * 40), ["AGENTS.md", ".gitignore"])
                self.assertEqual(local.adopt_checkout(repo, ROOT, "f" * 40), [])
            self.assertIn("Use the existing test command.", instructions.read_text())
            self.assertIn("adapters/terminal-agent.md", instructions.read_text())
            self.assertEqual(local.git(repo, "check-ignore", ".project-os/config.json").returncode, 0)
