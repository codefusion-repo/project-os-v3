"""Administration menus for Luchtar."""
import asyncio
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
import json
import os
import tempfile
import stat
import fcntl
import platform
import shutil
import subprocess
import re
import sys
import time
from pathlib import Path

from prompt_toolkit import Application, prompt
from prompt_toolkit.completion import PathCompleter
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.layout import HSplit, Layout, Window
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.styles import Style

STYLE = Style.from_dict({
    # Palette recovered from the reviewed MVP presentation, not its handlers.
    "": "fg:#e3e5ed bg:#252830", "panel": "fg:#e3e5ed bg:#252830",
    "title": "bold fg:#87adf0", "section": "bold fg:#e3e5ed",
    "hint": "#a9aec3", "rule": "#555b70", "footer": "fg:#a9aec3 bg:#252830",
    "active": "bold fg:#a6c8ff bg:#363f52", "success": "#86c99a",
    "pending": "#d0bd85", "error": "#e89b91",
    "prompt": "bold fg:#a6c8ff",
})
TITLE = "LUCHTAR"
SUBTITLE = "by CodeFusion · Entorno de ingeniería"


def clean(value):
    return "".join(char for char in str(value) if char.isprintable())


class Terminal:
    def menu(self, title, options, *, descriptions=(), multiple=False, selected=(), review_scope=False, dismiss=False, focus=None, actions=(), live=None, shortcuts=()):
        options = list(options)
        from textwrap import wrap
        def description_rows(lines):
            detail_rows = []
            for line in lines:
                line = clean(line)
                style = {"✓": "success", "●": "pending", "×": "error"}.get(line[:1], "hint")
                detail_rows.extend((style, part) for part in
                                   (wrap(line, width=max(10, self.terminal_columns() - 1),
                                         subsequent_indent="  ") or [""]))
            return detail_rows

        pinned = description_rows(descriptions[:2]) if live is not None else []
        descriptions = description_rows(descriptions[2:] if live is not None else descriptions)
        if not options:
            return [] if multiple else None
        # Negative indices focus informational rows, never an action. Review
        # screens start at the first scope row rather than scrolling it away.
        first_detail = -len(descriptions)
        index = first_detail if review_scope else next((i for i, (key, _) in enumerate(options) if key == focus), 0)
        checked = set(selected)
        actions = set(actions)
        keys = KeyBindings()

        for shortcut in shortcuts:
            @keys.add(shortcut)
            @keys.add(shortcut.upper())
            def select_shortcut(event, choice=shortcut):
                event.app.exit(result=choice)

        @keys.add("down")
        @keys.add("c-n")
        def down(_):
            nonlocal index
            index = index + 1 if index < len(options) - 1 else (first_detail if review_scope else 0)

        @keys.add("up")
        @keys.add("c-p")
        def up(_):
            nonlocal index
            if index == 0 and not review_scope:
                index = len(options) - 1
            else:
                index = index - 1 if index > first_detail else len(options) - 1

        @keys.add("pageup")
        def scope_start(_):
            nonlocal index
            if descriptions:
                index = first_detail

        @keys.add("pagedown")
        def options_start(_):
            nonlocal index
            index = 0

        @keys.add(" ")
        def toggle(_):
            if multiple and index >= 0 and options[index][0] not in actions:
                checked.symmetric_difference_update({options[index][0]})

        refresh = asyncio.Event()

        def focused_key():
            return options[index][0] if index >= 0 else None

        async def poll(app):
            nonlocal descriptions, options, index, first_detail, pinned
            while True:
                refresh.clear()
                lines, updated = await live(focused_key)
                updated = list(updated)
                new_pinned = description_rows(lines[:2])
                new_descriptions = description_rows(lines[2:])
                if new_pinned != pinned or new_descriptions != descriptions or updated != options:
                    focused = focused_key()
                    if index >= 0:
                        index = next((i for i, (key, _) in enumerate(updated) if key == focused),
                                     0)
                    pinned, descriptions, options = new_pinned, new_descriptions, updated
                    first_detail = -len(descriptions)
                    index = max(index, first_detail)
                    app.invalidate()
                try:
                    await asyncio.wait_for(refresh.wait(), timeout=2)
                except asyncio.TimeoutError:
                    pass

        if live is not None:
            @keys.add("f5")
            def refresh_now(_):
                refresh.set()

        @keys.add("enter")
        def accept(event):
            nonlocal index
            if index < 0:
                # Las instrucciones son texto, incluso al desplazar su vista.
                return
            key = options[index][0]
            if live is not None and key == "refresh":
                refresh.set()
                return
            if multiple and actions:
                if key not in actions:
                    checked.symmetric_difference_update({key})
                    return
                event.app.exit(result=(key, [value for value, _ in options if value in checked and value not in actions]))
                return
            result = ([key for key, _ in options if key in checked] if multiple else key)
            event.app.exit(result=result)

        @keys.add("escape", eager=True)
        @keys.add("c-c")
        @keys.add("c-d")
        def cancel(event):
            event.app.exit(result=None)

        def rows():
            for row, (style, line) in enumerate(descriptions, first_detail):
                if row == index:
                    yield "[SetCursorPosition]", ""
                yield "class:" + style, line + "\n"
            if descriptions:
                yield "class:rule", "─" * min(self.terminal_columns(), 52) + "\n"
            for row, (key, label) in enumerate(options):
                prefix = "❯ " if index == row else "  "
                if multiple and key not in actions:
                    prefix += "[✓] " if key in checked else "[ ] "
                name, separator, description = clean(label).partition(" — ")
                state_style = {"RUNNING": "success", "QUEUED": "pending", "FAILED": "error",
                               "BLOCKED": "error", "LOCAL_RECOVERY_REQUIRED": "error"}
                state = name.partition(" · ")[0]
                tone = state_style.get(state, "") if live is not None else ""
                yield ("class:active" if index == row else "class:" + tone if tone else ""), prefix + name
                if separator:
                    yield "", "\n"
                    yield "class:hint", "    " + description
                if row == index:
                    yield "[SetCursorPosition]", ""
                yield "", "\n"

        def head():
            width = max(1, self.terminal_columns())
            return [("class:title", TITLE + "\n"), ("class:hint", SUBTITLE + "\n"),
                    ("class:rule", "─" * min(width, 52) + "\n"), ("class:section", clean(title))]
        header = Window(FormattedTextControl(head), style="class:panel", height=lambda: min(4, max(2, self.terminal_rows() // 3)),
                        wrap_lines=True)
        instructions = ("↑ ↓ mover   Espacio marcar   Enter elegir   Esc volver" if actions else
                        "↑ ↓ mover   Espacio marcar   Enter aplicar   Esc volver" if multiple else
                        "↑ ↓ mover   Enter elegir   Esc volver")
        if descriptions or live is not None:
            instructions += "   PgUp detalles · PgDn opciones"
        if live is not None:
            instructions += "   F5 actualizar"
        body = Window(FormattedTextControl(lambda: list(rows()), focusable=True), style="class:panel", wrap_lines=True, always_hide_cursor=True)
        panels = [header]
        if live is not None:
            panels.append(Window(FormattedTextControl(lambda: [("class:" + style, line + "\n")
                                                                 for style, line in pinned]),
                                 height=lambda: len(pinned), wrap_lines=False))
        panels.extend([body, Window(FormattedTextControl([("class:footer", instructions)]),
                                       style="class:footer", height=lambda: min(3, max(1, (len(instructions) + max(1, self.terminal_columns()) - 1)
                                                                // max(1, self.terminal_columns()))), wrap_lines=True)])
        try:
            application = Application(layout=Layout(HSplit(panels), focused_element=body),
                                      key_bindings=keys, style=STYLE, full_screen=True)
            if live is not None:
                return application.run(pre_run=lambda: application.create_background_task(poll(application)))
            return application.run()
        finally:
            # prompt_toolkit restores the previous visible buffer on leaving the
            # alternate screen. Clear that buffer between acknowledged operations.
            self.clear()

    def terminal_columns(self):
        from shutil import get_terminal_size
        return get_terminal_size().columns

    def terminal_rows(self):
        from shutil import get_terminal_size
        return get_terminal_size().lines

    def confirm(self, title, descriptions=()):
        return self.menu(title, [(False, "Omitir — No aplicar cambios"), (True, "Continuar — Aceptar el alcance mostrado")], descriptions=descriptions, review_scope=True) is True

    def show(self, title, lines):
        lines = list(lines)
        from textwrap import wrap
        count = sum(max(1, len(wrap(clean(line), max(10, self.terminal_columns() - 1)))) for line in lines)
        self.menu(title, [("back", "Volver")], descriptions=lines,
                  review_scope=count + 2 > max(1, self.terminal_rows() - 7))

    def guide(self, title, lines):
        return self.menu(title, [("continue", "Continuar"), ("back", "Volver")],
                         descriptions=lines, review_scope=True) == "continue"

    def clear(self):
        # Solo la vista visible; no borrar scrollback, logs ni evidencia.
        if sys.stdout.isatty() and os.environ.get("TERM") not in (None, "", "dumb"):
            print("\x1b[2J\x1b[H", end="", flush=True)

    def command_result(self, title, lines):
        self.progress(title)
        for line in lines:
            self.progress(line)
        keys = KeyBindings()

        @keys.add("escape", eager=True)
        def back(event):
            event.app.exit(result="")

        try:
            prompt([("class:prompt", "Enter · Volver  ")], key_bindings=keys, style=STYLE)
        except (EOFError, KeyboardInterrupt):
            pass
        finally:
            self.clear()

    def entry(self, label, *, paths=False, default="", secret=False):
        keys = KeyBindings()

        @keys.add("escape", eager=True)
        def cancel(event):
            event.app.exit(result="")

        try:
            return prompt([("class:prompt", clean(label) + "  › ")], default=default,
                          key_bindings=keys, is_password=secret, style=STYLE,
                          completer=PathCompleter(expanduser=True, only_directories=True) if paths else None).strip()
        except (EOFError, KeyboardInterrupt):
            return ""

    def progress(self, label):
        print(clean(label), flush=True)


def state_row(name, state):
    state = {"active": "Activo", "failed": "Error", "inactive": "Inactivo",
             "activating": "Iniciando", "deactivating": "Deteniendo"}.get(state, state)
    icon = ("×" if state in {"Incompatible", "Error", "No verificado", "Sesión no verificada"}
            else "✓" if state in {"Verificado", "Disponible", "Activo", "Configurado", "Instalado",
                                  "Sesión verificada", "Identidad verificada", "Conectado"} else "●")
    return f"{icon} {name} · {state}"


def cloud_verification_label(name, state):
    return {
        "verified": "Identidad STS confirmada" if name == "AWS CLI v2" else "Conectado",
        "token_available": "Token de gcloud disponible · acceso a proyecto sin evaluar",
        "interaction_required": "Requiere frase · uso interactivo",
        "rejected": "Acceso rechazado",
        "not_configured": "DEFAULT sin configurar",
        "pending_key": "Firma pendiente · usa Conectar cuenta",
    }.get(state, "Acceso sin confirmar")


RESEND_VERIFICATION = {
    "query_allowed": "Consulta administrativa permitida. Envío y entrega no verificados.",
    "query_restricted": "Clave reconocida con consulta restringida. Envío y entrega no verificados.",
    "credentials_rejected": "Resend rechazó las credenciales.",
    "unconfirmed": "Acceso de Resend sin confirmar.",
}


class Administration:
    def __init__(self, selector, providers, *, ui=None):
        self.local = selector.project_local
        self.root = selector.ROOT
        # Keep the verified predicate for this TUI session, not a mutable path.
        self.installation_pending = selector.load_tool(
            "maintenance_guard", relative="local-bridge/src/project_os_bridge/maintenance_guard.py"
        ).installation_pending
        self.providers = providers
        self.ui = ui or Terminal()
        self.instance = Path.home() / ".project-os-bridge"

    def python(self):
        return self.providers.bridge_runtime(self.root)

    def query(self, *args):
        python = self.python()
        if python and os.path.lexists(self.instance):
            return self.providers.bridge_query(python, self.instance, *args)
        return None

    def status(self):
        if not os.path.lexists(self.instance):
            return {}
        observer = self.providers.bridge_observer(self.root)
        if observer:
            python, receipt = observer
            status = self.providers.bridge_query(python, self.instance, "status")
            if status and status.get("revision") == receipt["sha"]:
                if not self.python():
                    status["mutation_reason"] = "distribution_unverified"
                return status
        rc, native = self.providers.bridge_local(self.root, self.instance, "status")
        native = native if rc == 0 else {}
        return {**native, "unavailable": True, "reason": (
            "runtime_receipt_unverified" if not observer else "instance_or_service_unverified")}

    def action(self, *args):
        if args in (("disconnect",), ("service", "stop")):
            rc, result = self.providers.bridge_local(self.root, self.instance, *args)
            revoked = result.get("browser_revoked")
            jobs_observed = result.get("jobs_observed")
            lines = ["Acceso de Browser retirado." if revoked else
                     "Retirada del acceso de Browser sin confirmar."]
            confirmed = revoked and jobs_observed
            if args == ("service", "stop"):
                service = result.get("service") or {}
                stopped = service.get("active") == "inactive" and service.get("pending_job") is False
                lines.append("Unidad systemd de usuario detenida." if stopped else
                             "Parada sin confirmar. Consulta el estado de la unidad antes de reintentar.")
                confirmed = confirmed and stopped
            if not jobs_observed:
                lines.append("Consulta el estado de los Jobs y el mantenimiento.")
            self.ui.show("Local Bridge", lines)
            return rc == 0 and confirmed is True
        python = self.python()
        if python and args[0] == "control-tunnel":
            rc, result = self.providers.bridge_local(self.root, self.instance, *args, python=python)
            ok = rc == 0 and result.get("state") in ("selected", "reconnected")
            self.ui.show("Local Bridge", ["Cambio guardado. Consulta el estado del túnel." if ok
                                         else self.reconnect_message(result.get("reason"))])
            return ok
        if python and args[0] in ("reconnect", "recover-reconnect", "pause"):
            recovery = args[0] == "recover-reconnect"
            rc, result = self.providers.bridge_local(self.root, self.instance, *args, python=python)
            pause = args[0] == "pause"
            expected = "fence_withdrawn" if recovery else "paused" if pause else "reconnected"
            success = rc == 0 and result.get("state") == expected
            message = self.reconnect_message(result.get("reason")) if result.get("state") == "deferred" else None
            outcome = ("Parada confirmada y acceso retirado. Concede acceso de nuevo por túnel." if recovery else
                       "Servicio detenido. Permisos conservados." if pause else
                       "Servicio iniciado. Verifica el estado de los túneles.")
            self.ui.show("Local Bridge", [message or (outcome if success else
                         "Resultado sin confirmar. Actualiza el estado y comprueba si quedó una barrera de reconexión.")])
            return success
        rc = self.providers.bridge_action(python, self.instance, *args) if python else 1
        getattr(self.ui, "command_result", self.ui.show)("Local Bridge", ["Operación registrada. Consulta el estado." if rc == 0
                                                else "Resultado sin confirmar. Consulta el diagnóstico local."])
        return rc == 0

    def run(self):
        # UX only. A forged flag cannot start a Windows process or grant APT.
        if os.environ.get("LUCHTAR_CONSOLE") != "1" and Path("/usr/local/sbin/luchtar").is_file():
            print("Ejecuta luchtar en PowerShell desde Windows. Esta entrada se reserva para comandos operativos.",
                  file=sys.stderr)
            return 2
        self.providers.use_service_environment()
        self.providers.activate_native_paths(self.root)
        resume = os.environ.pop("LUCHTAR_RETURN", "")
        if resume in {"Git y GitHub", "ADB", "AWS CLI v2"}:
            self.native(resume)
        actions = {"projects": self.projects, "integrations": self.integrations,
                   "diagnostics": self.diagnostics, "jobs": self.monitor, "update": self.update}
        focus = None
        while True:
            status = self.status()
            if focus is None and resume == "home" and os.environ.get("LUCHTAR_CONSOLE") == "1":
                try:
                    if self.update(startup_status=status):
                        return 0
                except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, EOFError, KeyboardInterrupt):
                    self.ui.show("Actualización", ["Consulta el estado local antes de reintentar."])
            choice = self.ui.menu("Menú principal", [
                ("projects", "Proyectos — Carpetas vinculadas y memoria de los agentes"),
                ("integrations", "Integraciones — Instalar y conectar proveedores"),
                ("diagnostics", "Entorno y diagnóstico — Comprobar herramientas, seguridad y servicios"),
                ("jobs", "Job Monitor — Consultar ejecuciones y resultados"),
                ("update", "Actualización — Consultar e instalar versiones verificadas"),
                ("exit", "Salir — Cerrar la interfaz. Revisa antes los Jobs activos")],
                descriptions=self.bridge_summary(status), focus=focus)
            if choice in (None, "exit"):
                return 0
            focus = choice
            try:
                if actions[choice]() and choice == "update":
                    return 0
            except (OSError, ValueError, RuntimeError, EOFError, KeyboardInterrupt):
                self.ui.show("Operación pendiente", ["Consulta el estado local antes de reintentar."])

    def integrations(self):
        details = {"Git y GitHub": "Identidad Git y sesión GitHub CLI",
                   "Codex": "Agente CLI opcional",
                   "Local Bridge": "Servicio local, HTTPS y acceso Browser",
                   "Infisical": "Cuentas de navegador y Universal Auth",
                   "Resend": "Envío mediante la cuenta autorizada",
                   "Google Drive": "Entrega privada de archivos",
                   "Supabase": "Cuentas de Supabase CLI",
                   "Vercel": "Cuentas de Vercel CLI",
                   "Cloudflare": "Wrangler y API token de Workers",
                   "Netlify": "CLI y sitios autorizados",
                   "Firebase": "CLI y proyectos Google",
                   "Sentry": "Cuentas de Sentry CLI",
                   "AWS CLI v2": "Infraestructura AWS",
                   "OCI CLI": "Infraestructura Oracle Cloud",
                   "Google Cloud CLI": "Cuentas de gcloud para Google Cloud y Google Play",
                   "ADB": "Dispositivos y emuladores autorizados"}
        focus = None
        while True:
            status = self.status()
            options = []
            inventory = self.providers.integration_inventory(self.root)
            # The inventory also advertises noninteractive Job commands.
            for name, description in details.items():
                tools = inventory["integrations"][name]["tools"]
                observed = (" · en PATH" if all(tools.values()) else
                            " · PATH incompleto" if any(tools.values()) else " · fuera de PATH") if tools else ""
                options.append((name, name + " — " + description + observed))
            options.append(("toolchains", "Herramientas de compilación — Instalar y administrar SDKs y toolchains"))
            choice = self.ui.menu("Integraciones", options + [("back", "Volver")],
                                  descriptions=self.bridge_summary(status), focus=focus)
            if choice in (None, "back"):
                return
            focus = choice
            if choice == "toolchains":
                self.toolchains()
            elif choice == "Local Bridge":
                self.bridge()
            elif choice in {"Google Drive", "Resend"}:
                self.api_provider(choice)
            else:
                self.native(choice)

    def toolchains_quiescent(self):
        if not os.path.lexists(self.instance):
            return True
        status = self.status()
        if status.get("unavailable") or status.get("jobs_unverified") or status.get("mutation_reason"):
            return False
        if status.get("prepared") is False:
            return True
        service = status.get("service") or {}
        return (service.get("active") == "inactive" and service.get("pending_job") is False
                and status.get("active_jobs") == 0 and status.get("unconfirmed_process_trees") == 0
                and status.get("maintenance_state") in ("idle", "SUCCEEDED", "BLOCKED", "FAILED", "ROLLED_BACK"))

    def lifecycle_lock(self, replacing):
        # Same per-user lock as project_os_bridge.lifecycle.exclusive_lifecycle.
        if not replacing:
            return nullcontext()
        directory = Path(f"/run/user/{os.getuid()}")
        info = directory.lstat()
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o077 or directory.resolve(strict=True) != directory):
            raise PermissionError("Runtime de lifecycle inseguro")
        return self.providers.private_lock(directory / "project-os-bridge-lifecycle.lock")

    def versions(self, name, provider):
        title = "Versiones · " + name
        try:
            try:
                previous, release, state, details = self.providers.provider_versions(provider, self.ui)
            except self.providers.VersionError as exc:
                previous, release, state, details = None, None, str(exc), []
            info = [state_row("Instalada", previous or ("Ausente" if state == "Instalar" else "Sin confirmar")),
                    state_row("Candidata", release["version"] if release else "No disponible"),
                    "Actualización disponible" if state == "Actualizar" else state, *details]
            options = []
            if state in ("Actualizar", "Instalar"):
                options.append(("apply", state + " — Preparar solo la herramienta, sin autenticar"))
            if "apt" in provider and os.environ.get("LUCHTAR_CONSOLE") == "1":
                options.append(("refresh", "Actualizar índices APT — Solicitar desde Windows"))
            choice = self.ui.menu(title, options + [("back", "Volver")], descriptions=info)
            if choice == "refresh" and self.ui.confirm(title, ["Windows pedirá confirmar la actualización de índices."]):
                raise SystemExit(54 if name == "ADB" else 50)
            if choice == "apply" and release and state in ("Actualizar", "Instalar"):
                with self.lifecycle_lock(previous):
                    ok = self.providers.apply_version(name, provider, self.ui, release, previous,
                                                      self.toolchains_quiescent)
                self.ui.show(title, [("Versión efectiva verificada · " + release["version"]) if ok else
                                     "Operación pendiente. Comprueba la versión antes de reintentar."])
        except (KeyboardInterrupt, EOFError):
            self.ui.show(title, ["Operación cancelada. Comprueba el estado."])
        except self.providers.INSTALL_ERRORS as exc:
            self.providers.install_error(self.ui, title, exc)

    def toolchains(self):
        module = self.providers.build_toolchains()
        focus = None
        while True:
            options = []
            for key, (name, executables, description) in module.TOOLS.items():
                available = all(shutil.which(executable) for executable in executables)
                options.append((key, name + (" · En PATH" if available else " · Pendiente") + " — " + description))
            choice = self.ui.menu("Herramientas de compilación", options + [("back", "Volver")],
                descriptions=["Instalación selectiva; conserva SDKs y sesiones existentes.",
                              "Expo / React Native: usa Node y las CLI locales del proyecto.",
                              "Instalaciones nuevas sin detener el Bridge; para reemplazar o retirar, detén el servicio.",
                              "Cierra builds locales y reconecta después para aplicar el entorno."],
                focus=focus)
            if choice in (None, "back"):
                return
            focus = choice
            self.toolchain(module, choice)

    def toolchain(self, module, key):
        name, executables, description = module.TOOLS[key]
        while True:
            receipt = module.receipt(self.providers, key)
            info = [description, *[state_row(executable, "Disponible" if shutil.which(executable) else "Fuera de PATH")
                                  for executable in executables]]
            if receipt:
                info.append("Release administrado: " + receipt["version"])
            else:
                info.append("Instalaciones preexistentes se reutilizan; no se sobrescriben ni eliminan.")
            options = [("configure", "Configurar — Instalar o reutilizar herramientas"),
                       ("verify", "Verificar — Consultar versiones y componentes"),
                       ("versions", "Consultar versión oficial — Sin instalar")]
            if key == "node":
                options.append(("project", "Verificar proyecto — Expo y React Native"))
            if key == "flutter":
                options.append(("project", "Verificar proyecto — Flutter, entrada y Flame"))
            if key == "unity":
                options.append(("project", "Verificar proyecto — Editor, licencia y módulos"))
            if receipt:
                options.extend([("update", "Actualizar — Consultar release oficial y preparar reemplazo"),
                                ("remove", "Desinstalar — Retirar únicamente el SDK administrado")])
            action = self.ui.menu(name, options + [("back", "Volver")], descriptions=info)
            if action in (None, "back"):
                return
            if action == "project" and key in ("unity", "flutter", "node"):
                adapter = "expo" if key == "node" else key
                project = self.ui.entry(f"Ruta del proyecto {adapter.capitalize()}", paths=True)
                if project:
                    probe = Path(__file__).with_name(f"{adapter}_qa.py")
                    result = subprocess.run([sys.executable, "-IB", str(probe), "check", project],
                                            capture_output=True, text=True)
                    self.ui.show(name, (result.stderr if result.returncode else result.stdout).splitlines()
                                 or ["Diagnóstico no disponible"])
                continue
            if action == "versions":
                try:
                    version = module.release(key)[0]
                    verified, observed = module.observe(self.providers, key)
                    lines = [*info, *observed, "Candidata · " + version]
                    if receipt:
                        installed, candidate = map(module.release_order, (receipt["version"], version))
                        lines.append("SDK administrado pendiente de verificación" if not verified else
                                     "Actualización disponible" if installed < candidate else
                                     "Actualizado" if installed == candidate else "Instalada superior")
                    self.ui.show(name, lines)
                except (*self.providers.INSTALL_ERRORS, module.ET.ParseError) as exc:
                    self.ui.show(name, ["Consulta no disponible · " + module.error_detail(exc)])
                continue
            try:
                with self.lifecycle_lock(receipt and action != "verify"):
                    module.manage(self.providers, key, action, self.ui, quiescent=self.toolchains_quiescent)
            except OSError as exc:
                self.providers.install_error(self.ui, name, exc)

    def netlify_pat(self):
        provider = self.providers.NATIVE["Netlify"]
        name = "PAT en Infisical"
        focus = None
        while True:
            installed = self.providers.native_detect(provider)
            choice = self.ui.menu(name, [
                ("verify", "Verificar — Consultar identidad mediante el PAT"),
                ("repair", "Reconectar — Recuperar Machine Identity y revisar el PAT"),
                ("disconnect", "Retirar — Eliminar la referencia local"),
                ("back", "Volver")], descriptions=[
                    state_row("Herramienta", installed),
                    "Servicio mediante Universal Auth. La sesión OAuth se administra en su propia fila."],
                focus=focus)
            if choice in (None, "back"):
                return
            focus = choice
            if choice == "disconnect":
                if self.providers.disconnect_netlify_reference(self.ui):
                    return
            elif choice == "repair":
                self.providers.repair_netlify_reference(self.ui, root=self.root)
            elif installed == "Instalado" or self.providers.prepare_native_tool(
                    "Netlify", provider, self.ui,
                    run=self.providers.probe,
                    launch=lambda args: self.providers.execute(args, cwd=self.root), which=shutil.which):
                self.ui.command_result(name, [self.providers.netlify_status()])

    @contextmanager
    def native_cwd(self, name):
        if name == "Firebase":
            with self.providers.firebase_admin_directory() as cwd:
                yield cwd
        elif name == "Netlify":
            with tempfile.TemporaryDirectory(prefix="project-os-netlify-") as cwd:
                yield cwd
        else:
            yield self.root

    def aws_options(self, snapshots, info):
        source, profiles = self.providers.aws_profiles(snapshots, include_root=True)
        options = []
        for profile, settings in profiles.items():
            root = self.providers.aws_root_account(settings)
            label = " · ".join((profile, root or settings["sso_account_id"], "root" if root else settings["sso_role_name"],
                                settings.get("region") or "sin región de trabajo"))
            if len(profiles) > 1:
                options.append(("profile:" + profile, label))
            else:
                info.append(state_row("Perfil root" if root else "Perfil SSO", label))
                options.extend(self.aws_actions(profile, settings))
        if source == "none":
            options.append(("configure", "Conectar con SSO en default"))
        elif source in ("login", "config", "credentials"):
            options.append(("legacy", "Eliminar perfil local default"))
        elif source != "sso":
            info.append("Acceso de default no gestionado. Revisa los archivos nativos.")
        if any(data is not None for data in snapshots.values()):
            options.append(("add", "Agregar perfil SSO con nombre"))
        options.append(("add-root", "Conectar root de consola con nombre"))
        return options, profiles

    @staticmethod
    def aws_actions(profile, settings):
        if "login_session" in settings:
            return [("verify", "Verificar conexión"), ("repair", "Renovar sesión root"),
                    ("disconnect", "Cerrar sesión root y eliminar perfil local")]
        actions = [("verify", "Verificar conexión"), ("repair", "Renovar sesión SSO")]
        if profile == "default":
            actions.append(("switch", "Cambiar cuenta SSO de default"))
        return actions + [("disconnect", "Eliminar perfil SSO local")]

    def aws_action(self, choice, profiles, snapshots):
        if choice.startswith("profile:"):
            profile = choice.split(":", 1)[1]
            choice = self.ui.menu("AWS · " + profile, self.aws_actions(profile, profiles[profile]) + [("back", "Volver")])
            if choice in (None, "back"):
                return
        elif choice in ("add", "add-root"):
            profile = self.ui.entry("Perfil nuevo (letras, números, punto, guion o guion bajo)")
            if not profile:
                return
            if profile.lower() == "default" or not self.providers.aws_profile_name(profile):
                self.ui.show("AWS CLI v2", ["Usa otro nombre de hasta 64 caracteres. Empieza por letra o número."])
                return
        elif choice == "legacy":
            profile = "default"
        else:
            profile, = profiles
        if choice == "verify":
            self.providers.verify_aws(self.ui, profile, snapshots)
        elif choice in ("disconnect", "legacy"):
            self.providers.disconnect_aws(self.ui, None, self.root, profile=profile, snapshots=snapshots)
        else:
            account = self.providers.aws_root_account(profiles.get(profile, {}))
            if choice == "add-root":
                account = self.ui.entry("ID de cuenta AWS esperado (12 dígitos)")
                if not account:
                    return
            self.providers.configure_aws(self.ui, None, cwd=self.root, profile=profile,
                                         reconnect=choice == "repair", snapshots=snapshots, root_account=account)

    def oci_options(self, info, *, just_saved=False):
        path = Path.home() / ".oci/config"
        snapshots = {path: self.providers.private_provider_bytes(path)}
        config = self.providers.parse_native_ini(snapshots[path])
        pending = self.providers.oci_registrations(path.parent)
        profiles = {}
        options = []
        for name in sorted({p for p in config.sections() if self.providers.oci_profile_name(p)} | pending.keys()):
            region = config[name].get("region", "") if name in config else ""
            label = name + (" · " + region if re.fullmatch(r"[a-z0-9-]{1,50}", region) else "")
            if name in pending:
                label += " · Registro pendiente"
            actions = ([("verify", "Verificar conexión"), ("repair", "Cambiar cuenta o clave"),
                        ("disconnect", "Desconectar localmente")] if name in config else
                       [("configure", "Conectar cuenta")])
            if name in pending:
                actions.append(("discard", "Descartar registro pendiente"))
            profiles[name] = label, actions
        profile = None
        if len(profiles) > 1:
            options.extend(("profile:" + p, label) for p, (label, _) in profiles.items())
        else:
            profile = next(iter(profiles), "DEFAULT")
            label, actions = profiles.get(profile, (profile, [("configure", "Conectar cuenta")]))
            if just_saved:
                info.append(state_row("Perfil OCI", label))
                info.append(state_row("Conexión", "Sin verificar · usa Verificar conexión"))
            else:
                self.oci_status(profile, label, info)
            options.extend(actions)
        if profiles:
            options.append(("add", "Agregar perfil con nombre"))
            if "DEFAULT" not in profiles:
                options.append(("default", "Conectar DEFAULT"))
        return options, profile, profiles, snapshots

    def oci_status(self, profile, label, info):
        info.append(state_row("Perfil OCI", label))
        self.ui.progress(f"Comprobando {profile} sin solicitar la frase…")
        evidence = []
        try:
            self.providers.native_verify("OCI CLI", self.providers.NATIVE["OCI CLI"], None, root=self.root,
                                         profile=profile, interactive=False, observe=evidence.append)
        except (KeyboardInterrupt, OSError, ValueError, subprocess.SubprocessError):
            pass
        state = evidence[-1] if evidence else "unconfirmed"
        info.append(state_row("Conexión", cloud_verification_label("OCI CLI", state)))

    def oci_action(self, choice, profile, profiles, snapshots, provider, cwd):
        if choice.startswith("profile:"):
            profile = choice.split(":", 1)[1]
            label, actions = profiles[profile]
            info = []
            self.oci_status(profile, label, info)
            choice = self.ui.menu("OCI · " + profile, actions + [("back", "Volver")], descriptions=info)
            if choice in (None, "back"):
                return
        if choice == "verify":
            self.providers.native_verify("OCI CLI", provider, self.ui, root=cwd, interactive=True, profile=profile)
        elif choice == "disconnect":
            self.providers.disconnect_oci(self.ui, profile, snapshots)
        elif choice == "discard":
            self.providers.discard_oci(self.ui, profile, snapshots)
        elif choice == "add":
            target = self.ui.entry("Perfil OCI nuevo (letras, números, punto, guion o guion bajo)")
            if not target:
                return
            if not self.providers.oci_profile_name(target) or target == "DEFAULT" or target in profiles:
                self.ui.show("OCI CLI", ["Usa un nombre libre de hasta 64 caracteres que empiece por letra o número."])
                return
            return self.add_oci(provider, target, snapshots, cwd)
        else:
            return self.providers.configure_oci(provider, self.ui, None, edit=choice == "repair", cwd=cwd,
                                                profile="DEFAULT" if choice == "default" else profile, snapshots=snapshots)

    def add_oci(self, provider, target, snapshots, cwd):
        config = self.providers.parse_native_ini(snapshots[Path.home() / ".oci/config"])
        origins = [p for p in config.sections()
                   if self.providers.oci_profile_name(p) and self.providers.oci_complete(config[p])]
        if origins:
            choices = [("reuse:" + p, f"Reutilizar acceso de {p} · {config[p]['region']}") for p in origins]
            access = self.ui.menu(f"OCI · Agregar {target}", choices + [
                ("browser", "Conectar otra cuenta por navegador"), ("back", "Volver")],
                descriptions=["Reutilizar mantiene el usuario, la cuenta y los permisos. Puedes elegir otra región.",
                              "El navegador registra una clave nueva."])
            if access != "browser":
                if not access or not access.startswith("reuse:"):
                    return None
                source = access.split(":", 1)[1]
                region = self.ui.entry("Región de trabajo", default=config[source]["region"])
                if not region:
                    return None
                return self.providers.reuse_oci(self.ui, target, source, region, snapshots)
        return self.providers.configure_oci(provider, self.ui, None, edit=False, cwd=cwd,
                                            profile=target, snapshots=snapshots)

    @staticmethod
    def gcloud_actions():
        return [("project", "Verificar proyecto"), ("repair", "Reconectar cuenta"),
                ("disconnect", "Revocar acceso de esta cuenta")]

    @staticmethod
    def account_options(labels, info, actions):
        if not labels:
            return [("add", "Conectar cuenta")]
        if len(labels) == 1:
            info.append(state_row("Cuenta", next(iter(labels.values()))))
            return [*actions, ("add", "Agregar cuenta")]
        return [("account:" + email, label) for email, label in labels.items()] + [("add", "Agregar cuenta")]

    def gcloud_options(self, accounts, info):
        if accounts is None:
            info.append("No se pudieron identificar las cuentas. Revisa gcloud auth list.")
            return []
        labels = {email: email + (" · activa" if active else "") for email, active in accounts.items()}
        return self.account_options(labels, info, self.gcloud_actions())

    @staticmethod
    def connection_actions():
        return [("verify", "Verificar conexión"), ("repair", "Reconectar cuenta"),
                ("disconnect", "Desconectar cuenta")]

    def firebase_options(self, accounts, info):
        if accounts is None:
            info.append("No se pudieron identificar las cuentas. Revisa firebase login:list.")
            return []
        labels = {email: email + (" · predeterminada" if i == 0 else "")
                  for i, email in enumerate(accounts)}
        return self.account_options(labels, info, self.connection_actions())

    def gcloud_action(self, choice, accounts, cwd):
        if choice == "add":
            self.providers.connect_gcloud(self.ui, cwd=cwd)
            return
        if choice.startswith("account:"):
            account = choice.split(":", 1)[1]
            choice = self.ui.menu("Google Cloud · " + account, self.gcloud_actions() + [("back", "Volver")])
        else:
            account, = accounts
        if choice == "project":
            project = self.ui.entry("ID del proyecto de Google Cloud")
            if project:
                error = self.providers.gcloud_project(account, project, cwd=cwd)
                self.ui.show("Google Cloud CLI", [account, error or f"Acceso de lectura confirmado para {project}."])
        elif choice == "repair":
            self.providers.connect_gcloud(self.ui, account=account, cwd=cwd)
        elif choice == "disconnect":
            self.providers.disconnect_gcloud(self.ui, account, cwd=cwd)

    def sentry(self):
        actions = [("repair", "Reconectar cuenta"), ("disconnect", "Desconectar cuenta")]
        while True:
            if not shutil.which("sentry"):
                self.ui.show("Sentry", ["Instala la CLI sentry (no sentry-cli) desde cli.sentry.dev/getting-started/."])
                return
            accounts = self.providers.sentry_accounts()
            if accounts is None:
                self.ui.show("Sentry", ["Revisa sentry auth list, la versión de sentry y los archivos .sentryclirc.",
                                        "Usa el almacén predeterminado y cuentas OAuth de sentry.io con correo."])
                return
            info = list(self.providers.PROVIDER_GUIDANCE["Sentry"])
            if len(accounts) > 1:
                info.append("Con varias sesiones, la CLI no garantiza qué cuenta consultará el proyecto.")
            labels = {email: email if usable else email + " · requiere reconexión"
                      for email, (_, usable) in accounts.items()}
            options = self.account_options(labels, info, actions)
            choice = self.ui.menu("Sentry", options + [("back", "Volver")], descriptions=info)
            if choice in (None, "back"):
                return
            account = None
            if choice.startswith("account:"):
                account = choice.split(":", 1)[1]
                choice = self.ui.menu("Sentry · " + account, actions + [("back", "Volver")])
                if choice in (None, "back"):
                    continue
            elif choice != "add":
                account = next(iter(accounts))
            self.providers.sentry_session(self.ui, accounts, account, disconnect=choice == "disconnect")

    @contextmanager
    def adb_disconnect_guard(self):
        if not os.path.lexists(self.instance):
            yield True
            return
        # Job admission takes this same lock. Never hold it while prompting.
        directory = self.instance / "service" / "maintenance"
        if not self.providers.owned_directory(directory, private=True):
            yield False
            return
        with self.providers.private_lock(directory / "lock"):
            status = self.status()
            # Terminal Jobs do not declare which ADB transport they use.
            yield (not status.get("unavailable") and not status.get("mutation_reason")
                   and status.get("jobs_unverified") is False and status.get("active_jobs") == 0
                   and status.get("unconfirmed_process_trees") == 0)

    def vercel_available(self, action, account):
        status = self.status()
        if status.get("mutation_reason") or status.get("unavailable"):
            self.ui.show("Vercel", ["No se pudo verificar la instalación o el servicio. Revisa Local Bridge."])
            return False
        if action == "add" or (action == "repair" and account != "default"):
            return True
        if (status.get("active_jobs") or status.get("unconfirmed_process_trees") or status.get("jobs_unverified")
                or (os.path.lexists(self.instance) and status.get("prepared") is not False
                    and (status.get("active_jobs") != 0 or status.get("unconfirmed_process_trees") != 0))):
            reason = ("El login de default sustituye la sesión global de Vercel CLI."
                      if account == "default" else "Desconectar elimina la sesión local del perfil.")
            self.ui.show("Vercel", [reason, "Hay Jobs activos o sin verificar. Revisa Job Monitor.",
                                    "Puedes reconectar un perfil con nombre desde la lista."])
            return False
        return True

    @staticmethod
    def vercel_actions(account):
        actions = [("verify", "Verificar identidad"),
                   ("repair", "Conectar o reconectar sesión global" if account == "default" else "Reconectar cuenta")]
        if account != "default":
            actions.append(("disconnect", "Desconectar perfil local"))
        return actions

    def infisical_options(self, info):
        profiles = self.providers.infisical_profiles()
        if profiles is None:
            info.append("Perfiles de navegador sin confirmar. Revisa la versión de Infisical CLI.")
        options = [("browser:" + alias, alias + " · Navegador") for alias in profiles or []]
        warnings = []
        try:
            accounts = self.providers.infisical_accounts(warnings=warnings)
            options.extend(("account:" + alias, alias + " · Universal Auth") for alias in accounts)
        except (OSError, ValueError):
            warnings.append("Revisa la seguridad de los archivos locales de Universal Auth.")
        info.extend(warnings)
        return options + [("add", "Agregar cuenta")]

    def infisical_action(self, choice, provider):
        # Ignore project-local CLI settings when administering accounts.
        browser = choice.startswith("browser:")
        if choice == "add":
            action, account = "add", None
        else:
            account = choice if browser else choice.removeprefix("account:")
            actions = self.connection_actions()
            if not browser:
                actions.insert(1, ("target", "Verificar acceso al destino"))
            title = choice.split(":", 1)[1]
            action = self.ui.menu("Infisical · " + title, actions + [("back", "Volver")])
        if action in ("add", "repair"):
            self.providers.configure_infisical(self.ui, lambda args: self.providers.probe(args, cwd="/"),
                                               lambda args: self.providers.execute(args, cwd="/"), account=account)
        elif action == "verify":
            self.providers.native_verify("Infisical", provider, self.ui, root="/", account=account)
        elif action == "target" and not browser:
            self.infisical_target(account)
        elif action == "disconnect":
            self.providers.native_disconnect("Infisical", provider, self.ui, root="/", account=account)

    def infisical_target(self, account):
        project = self.ui.entry("ID del proyecto")
        if not project:
            return
        environment = self.ui.entry("Entorno")
        if not environment:
            return
        path = self.ui.entry("Ruta de secretos", default="/")
        if not path:
            return
        try:
            target = self.providers.infisical_target(project, environment, path)
        except ValueError:
            self.ui.show("Infisical", ["Revisa el proyecto, el entorno y la ruta absoluta."])
            return
        state = self.providers.infisical_machine_access_status(account, target)
        self.ui.show("Infisical", ["Lectura verificada para el destino indicado." if state == "verified" else
                                   "Lectura sin confirmar. Revisa permisos, destino y secretos disponibles."])

    def native(self, name):
        if name == "Sentry":
            return self.sentry()
        github = name == "Git y GitHub"
        provider = self.providers.NATIVE["GitHub CLI" if github else name]
        native_name = "GitHub CLI" if github else name
        cloud = native_name in self.providers.CLOUD_VERIFY_SCOPE
        oci = name == "OCI CLI"
        gcloud = name == "Google Cloud CLI"
        firebase = name == "Firebase"
        supabase = name == "Supabase"
        vercel = name == "Vercel"
        netlify = name == "Netlify"
        cloudflare = name == "Cloudflare"
        infisical = name == "Infisical"
        oci_saved = False
        last_verification = None
        while True:
            installed = self.providers.native_detect(provider)
            options = [("configure", "Configurar — Preparar herramienta y reutilizar sesión"),
                       ("repair", "Reconectar — Volver a autenticar la cuenta")]
            if name == "ADB":
                options = [("configure", "Configurar — Conectar por TCP o verificar transporte"),
                           ("repair", "Reconectar — Indicar destino TCP")]
            elif vercel:
                options = [("configure", "Preparar herramienta y comprobar sesión")]
            elif name == "AWS CLI v2":
                options = [("configure", "Conectar con SSO")]
            elif oci or gcloud or firebase or supabase:
                options = [("configure", "Conectar cuenta")]
            if github:
                options = []
                try:
                    accounts = self.providers.github_accounts()
                    default = self.providers.GITHUB_DEFAULT
                    if installed != "Instalado":
                        options.append(("prepare", "Preparar herramienta"))
                    else:
                        options = [("account:" + key, key + " · github.com" +
                                    (" · mantenimiento" if key == default else "")) for key in accounts]
                        if default not in accounts:
                            options.append(("configure", "Configurar sesión de mantenimiento"))
                        options.append(("add", "Agregar cuenta"))
                except (OSError, ValueError, RuntimeError):
                    options = []
                    installed = "Configuración de GitHub insegura"
            if (github and installed == "Instalado" and os.environ.get("LUCHTAR_CONSOLE") == "1"
                    and not shutil.which("gh", path="/usr/bin:/bin")):
                options.append(("system-gh", "Instalar gh de sistema — Habilitar mantenimiento de Bridge"))
            if github and shutil.which("git"):
                options.append(("author", "Editar autor Git — Cambiar identidad de los commits"))
            if netlify or infisical:
                options = [("configure", "Preparar herramienta")]
            info = [state_row("Herramienta", installed)]
            if installed == "Instalado" or cloudflare:
                if github:
                    info.append("Selecciona una cuenta para comprobar un repositorio.")
                elif oci:
                    try:
                        options, profile, profiles, snapshots = self.oci_options(info, just_saved=oci_saved)
                        oci_saved = False
                    except (OSError, ValueError):
                        options = []
                        info.append("Configuración OCI ilegible o insegura. Revisa los archivos nativos.")
                elif name == "AWS CLI v2":
                    try:
                        snapshots = self.providers.aws_files(Path.home() / ".aws")
                        options, profiles = self.aws_options(snapshots, info)
                    except (OSError, ValueError):
                        options = []
                        info.append("Configuración AWS ilegible o insegura. Revisa los archivos nativos.")
                elif gcloud:
                    accounts = self.providers.gcloud_accounts(cwd=self.root)
                    options = self.gcloud_options(accounts, info)
                elif firebase:
                    accounts = self.providers.firebase_accounts(self.providers.probe)
                    options = self.firebase_options(accounts, info)
                elif infisical:
                    options = self.infisical_options(info)
                elif netlify or cloudflare:
                    try:
                        accounts = (self.providers.cloudflare_accounts() if cloudflare else
                                    self.providers.netlify_accounts())
                    except (OSError, ValueError, RuntimeError):
                        accounts = {}
                        options = []
                        info.append(f"Configuración de {name} ilegible o insegura.")
                    else:
                        options = [("account:" + uid, label) for uid, label in accounts.items()]
                        options.append(("add", "Agregar cuenta"))
                elif vercel:
                    try:
                        accounts = self.providers.vercel_accounts(info)
                    except (OSError, ValueError, RuntimeError):
                        info.append("Perfiles de Vercel inseguros o incompletos. Revisa los directorios privados.")
                        options = []
                    else:
                        options = [("account:" + key, f"{key} · {session[0].name}" if session else
                                    "default · Sesión global de Vercel CLI") for key, session in accounts.items()]
                        options.append(("add", "Agregar cuenta"))
                elif supabase:
                    try:
                        accounts = self.providers.supabase_accounts()
                        labels = {email: (email or "Sin confirmar") +
                                  (" · predeterminada" if home == Path.home() / ".supabase" else "")
                                  for email, (home, _) in accounts.items()}
                        options = self.account_options(labels, info, self.connection_actions())
                    except (OSError, ValueError):
                        info.append("Sesiones de Supabase ambiguas o inseguras. Revisa los directorios nativos.")
                        options = []
                elif last_verification:
                    info.append(state_row("Última verificación", last_verification))
                else:
                    info.append(state_row("Estado", self.providers.native_session_state(native_name, provider)))
                if name == "ADB":
                    options += [("verify", "Verificar — Elegir transporte"),
                                ("disconnect", "Desconectar — Elegir destino TCP")]
                elif not (github or oci or gcloud or firebase or supabase or netlify or cloudflare or infisical) and name not in ("AWS CLI v2", "Vercel"):
                    options += [("verify", "Verificar — Consultar estado y sesión"),
                                ("disconnect", "Desconectar — Retirar sesión local")]
            if netlify and os.path.lexists(self.providers.netlify_reference_path()):
                options.insert(-1, ("pat", "Servicio · PAT en Infisical"))
            options.append(("versions", "Consultar versiones — " + provider["tool"] + " · Instalar o actualizar"))
            if github:
                options.append(("git-versions", "Consultar versiones — git · Instalar o actualizar"))
            info.extend(self.providers.PROVIDER_GUIDANCE[name])
            choice = self.ui.menu(name, options + [("back", "Volver")], descriptions=info)
            if choice in (None, "back"):
                return
            last_verification = None
            if choice in ("versions", "git-versions"):
                if choice == "git-versions":
                    self.versions("Git", self.providers.NATIVE["Git"])
                else:
                    self.versions(native_name, provider)
                continue
            selected = {}
            github_row = github and (choice == "add" or choice.startswith("account:"))
            if github_row or cloudflare or (installed == "Instalado" and
                                            (firebase or supabase or vercel or (netlify and choice != "pat"))):
                account = None
                if choice.startswith("account:"):
                    account = choice.split(":", 1)[1]
                    if account not in accounts:
                        continue
                    actions = self.vercel_actions(account) if vercel else self.connection_actions()
                    if github and account == default:
                        actions = [action for action in actions if action[0] == "verify"]
                    choice = self.ui.menu(name + " · " + (account or "Predeterminada"), actions + [("back", "Volver")])
                    if choice in (None, "back"):
                        continue
                elif choice != "add":
                    if vercel or netlify or cloudflare or not accounts or len(accounts) != 1:
                        continue
                    account = next(iter(accounts))
                if cloudflare:
                    selected["account"] = account
                if vercel and choice != "add":
                    selected["account"] = accounts[account]
                if firebase:
                    if choice == "add":
                        choice = "configure"
                    else:
                        selected["account"] = account
            try:
                with self.native_cwd(name) as cwd:
                    if github_row:
                        self.providers.github_action(self.ui, choice, account)
                    elif github and choice == "prepare":
                        self.providers.prepare_native_tool(native_name, provider, self.ui, run=self.providers.probe,
                                                           launch=self.providers.execute, which=shutil.which)
                    elif cloudflare and choice in ("add", "repair"):
                        self.providers.configure_cloudflare(self.ui, reconnect=choice == "repair", profile=account)
                    elif netlify and installed == "Instalado" and choice != "pat":
                        try:
                            self.providers.netlify_oauth(self.ui, choice, account)
                        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                            self.ui.show(name, ["OAuth sin confirmar. Revisa la sesión y los archivos privados de la CLI."])
                    elif infisical and installed == "Instalado":
                        self.infisical_action(choice, provider)
                    elif (netlify or infisical) and choice == "configure":
                        self.providers.prepare_native_tool(name, provider, self.ui, run=self.providers.probe,
                                                           launch=self.providers.execute, which=shutil.which)
                    elif vercel and choice in ("add", "repair", "disconnect"):
                        self.providers.vercel_change(self.ui, accounts, choice, account, self.vercel_available)
                    elif supabase and installed == "Instalado":
                        self.providers.supabase_action(self.ui, accounts, choice, account)
                    elif name == "AWS CLI v2" and installed == "Instalado" and choice != "configure":
                        self.aws_action(choice, profiles, snapshots)
                    elif oci and installed == "Instalado":
                        oci_saved = self.oci_action(choice, profile, profiles, snapshots, provider, cwd)
                    elif gcloud and installed == "Instalado":
                        self.gcloud_action(choice, accounts, cwd)
                    elif choice in ("configure", "repair"):
                        self.providers.native_setup(native_name, provider, self.ui, root=cwd,
                                                    edit=choice == "repair", **selected)
                    elif choice == "system-gh" and github:
                        self.providers.install_apt_packages("gh para mantenimiento", ("gh",), self.ui)
                    elif choice == "pat":
                        self.netlify_pat()
                    elif choice == "author":
                        self.providers.native_setup("Git", self.providers.NATIVE["Git"], self.ui, root=cwd, edit=True)
                    elif choice == "verify":
                        if cloud:
                            evidence = []
                            self.providers.native_verify(native_name, provider, self.ui, root=cwd,
                                                         interactive=True, observe=evidence.append)
                            if evidence and not oci:
                                last_verification = cloud_verification_label(name, evidence[-1])
                        else:
                            self.providers.native_verify(native_name, provider, self.ui, root=cwd, **selected)
                    else:
                        if name == "ADB":
                            selected["adb_guard"] = self.adb_disconnect_guard
                        self.providers.native_disconnect(native_name, provider, self.ui, root=cwd, **selected)
            except (KeyboardInterrupt, EOFError):
                self.ui.command_result(name, ["Operación cancelada."])
            except (BlockingIOError, subprocess.TimeoutExpired) as exc:
                message = "Operación ocupada." if isinstance(exc, BlockingIOError) else "Tiempo de espera agotado."
                self.ui.command_result(name, [message])
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                if cloud:
                    stage = {"configure": "Preparación", "repair": "Reconexión",
                             "verify": "Verificación", "disconnect": "Retirada"}.get(choice, f"Operación de {name}")
                    self.ui.command_result(name, [f"{stage}: {self.providers.subprocess_failure(exc)}.",
                                                  "Revisa el acceso a la configuración nativa y vuelve a intentarlo."])
                else:
                    self.ui.command_result(name, ["Operación sin confirmar. Comprueba la configuración nativa."])

    def api_provider(self, name):
        python = self.python()
        if not python:
            self.ui.show(name, ["Instala el runtime revisado desde Integraciones → Local Bridge."])
            return
        module = "drive_setup" if name == "Google Drive" else "resend"
        cmd = [str(python), "-I", "-m", "project_os_bridge." + module]
        while True:
            rc, output = self.providers.probe([*cmd, "status"])
            result = {} if rc else json.loads(output)
            state = "Estado local sin confirmar" if rc else (
                "Sesión guardada" if result["configured"] else "Sin configurar")
            notices = result.get("notifications", {})
            options = [("configure", "Configurar — Preparar sesión nativa"),
                ("repair", "Reconectar — Autenticar nuevamente"), ("verify", "Verificar — Comprobar sesión")]
            descriptions = [state_row("Estado local", state), *self.providers.PROVIDER_GUIDANCE[name]]
            if name == "Resend":
                options.append(("notifications", "Notificaciones — Destinatario y preferencias globales"))
                descriptions.extend(["Avisos de Jobs: " + ("Activos" if notices.get("jobs") else "No activos"),
                                     "Avisos de mantenimiento: " + ("Activos" if notices.get("maintenance") else "No activos"),
                                     "Compartir descripción del Job: " + ("Sí" if notices.get("include_label") else "No")])
            options.extend([("disconnect", "Desconectar — Retirar sesión local"), ("back", "Volver")])
            choice = self.ui.menu(name, options, descriptions=descriptions)
            if choice in (None, "back"):
                return
            if choice == "disconnect" and not self.ui.confirm("Desconectar " + name, [
                    "Retira la sesión guardada de esta instalación. Los recursos permanecen en el proveedor."]):
                continue
            if choice == "configure" and state == "Sesión guardada":
                self.ui.show(name, ["La sesión ya está guardada. Usa Verificar o Reconectar."])
                continue
            if choice == "notifications" and state != "Sesión guardada":
                self.ui.show(name, ["Configura primero la sesión nativa de Resend."])
                continue
            extra = []
            if choice == "repair":
                choice = "configure"
            if choice == "configure" and module == "drive_setup":
                source = self.ui.menu(name, [("import", "Importar cliente OAuth Desktop — Seleccionar JSON autorizado"),
                                             ("reuse", "Reutilizar cliente guardado — Mantener configuración"), ("back", "Volver")])
                if source in (None, "back"):
                    continue
                if source == "import":
                    directory = self.providers.drive_import_directory()
                    if not directory or not self.ui.guide("Cliente OAuth Desktop", [
                            *self.providers.PROVIDER_GUIDANCE["Google Drive"],
                            "Copia el JSON del cliente autorizado a " + str(directory),
                            "La carpeta se prepara de forma privada; no necesitas chmod, automount ni interop.",
                            "No pegues credenciales en el chat. Completa el consentimiento nativo."]):
                        continue
                    path = self.ui.menu("Seleccionar JSON", [(p, p.name) for p in
                                        self.providers.drive_import_candidates(directory)] + [("back", "Volver")])
                    if path in (None, "back"):
                        continue
                    extra = ["--client-json", str(path)]
            self.ui.clear()
            if name == "Resend" and choice == "verify":
                _, output = self.providers.probe([*cmd, choice], timeout=20)
                try:
                    result = json.loads(output)
                    verification = result.get("verification")
                    if not isinstance(verification, str):
                        verification = None
                except (ValueError, AttributeError):
                    verification = None
                self.ui.command_result(name, [RESEND_VERIFICATION.get(verification, RESEND_VERIFICATION["unconfirmed"])])
                continue
            action = cmd
            if module == "resend":
                # A retained wheel may predate sender-bound notification consent.
                revision = self.providers.reviewed_local_admin(self.root)
                if not revision:
                    self.ui.show(name, ["No se pudo verificar la revisión instalada. Se conserva la sesión."])
                    continue
                action = self.providers.local_source_command(
                    self.root, revision, "project_os_bridge.resend", python)
            rc = self.providers.execute([*action, choice, *extra])
            if module == "drive_setup" and rc == 4:
                self.ui.command_result(name, ["Operación Drive en curso. No se confirmó el cambio de sesión."])
                continue
            getattr(self.ui, "command_result", self.ui.show)(name, ["Operación confirmada." if not rc else
                                          "Operación sin confirmar. Revisa el resultado nativo."])

    def bridge(self):
        while True:
            status = self.status()
            service = status.get("service") or {}
            unavailable = status.get("unavailable")
            prepared = status.get("prepared")
            maintenance = status.get("maintenance_state")
            busy = maintenance not in (None, "idle", "SUCCEEDED", "BLOCKED")
            options = []
            info = self.bridge_summary(status)
            if unavailable:
                info.append("Comprueba el receipt del runtime y el checkout canónico."
                            if status.get("reason") == "runtime_receipt_unverified" else
                            "Comprueba la instancia privada y la unidad systemd de usuario.")
            elif not prepared:
                options.append(("configure", "Configurar — Preparar instancia, HTTPS y túnel"))
                info.append("Instancia aún no preparada.")
            rows = None
            if prepared and not unavailable and not status.get("mutation_reason") and "browser_global" in status:
                rows = self.query("tunnels")
                # A retained runtime can return the original {primary, extra} inventory.
                if rows is None or not all(isinstance(row, dict) and {"name", "state", "enabled", "browser"} <= row.keys()
                                           for row in rows.values()):
                    rows = None
                    info.append("Registro de túneles sin verificar.")
                else:
                    self.tunnel_options(rows, status, info, options)
                    options.append(("add-tunnel", "Agregar túnel"))
            options.append(("diagnose", "Diagnóstico del Bridge" if rows is not None else "Verificar"))
            reconnect_reason = self.reconnect_reason(status)
            if prepared and not reconnect_reason and "browser_global" in status:
                if service.get("active") == "active":
                    options.append(("pause", "Detener servicio y conservar permisos"))
                label = "Iniciar servicio" if service.get("active") == "inactive" else "Reconectar"
                options.append(("reconnect", label + " — Mantener selección y permisos"))
            elif reconnect_reason == "reconnect_fenced":
                options.append(("recover-reconnect", "Confirmar parada y retirar la barrera de reconexión"))
            # Withdrawal remains available even if the installed runtime cannot
            # be trusted or the service/maintenance outcome is uncertain.
            if unavailable or status.get("browser_marker") or status.get("browser_enabled") or (
                    prepared and (service.get("active") != "inactive" or service.get("pending_job"))):
                options.append(("disconnect", "Detener servicio y retirar acceso" if rows is not None else "Desconectar"))
            if prepared and not unavailable and not status.get("mutation_reason"):
                options.append(("advanced", "Opciones avanzadas — Administrar mantenimiento remoto"))
            if prepared and reconnect_reason and not (rows and reconnect_reason == "jobs_or_cleanup_unconfirmed"):
                info.append(self.reconnect_message(reconnect_reason))
            if service.get("pending_job"):
                info.append("Transición de systemd pendiente.")
            if busy:
                info.append("Mantenimiento: " + maintenance + " · consulta Job Monitor.")
            if status.get("unconfirmed_process_trees"):
                info.append("Limpieza de procesos pendiente · revisa Job Monitor y la unidad de usuario.")
            options.append(("versions", "Consultar versiones — tunnel-client · Instalar o actualizar"))
            if not prepared:
                info.extend(self.providers.PROVIDER_GUIDANCE["Local Bridge"])
            choice = self.ui.menu("Local Bridge", options + [("refresh", "Actualizar estado"), ("back", "Volver")], descriptions=info)
            if choice in (None, "back"):
                return
            if choice == "versions":
                self.versions("tunnel-client", self.providers.TUNNEL)
            elif choice == "configure":
                if prepared:
                    self.ui.show("Local Bridge", [
                        "La instancia HTTPS y el túnel ya están configurados.",
                        "Reconectar reutiliza esta configuración. No reemplaza la identidad ni los datos locales."])
                else:
                    self.prepare_bridge()
            elif choice == "diagnose":
                self.diagnostics()
            elif rows is not None and choice in rows:
                options, info = [], [choice]
                self.tunnel_options({choice: rows[choice]}, status, info, options)
                action = self.ui.menu("Túnel", options + [("back", "Volver")], descriptions=info)
                if action not in (None, "back"):
                    self.tunnel_action(action, status, choice)
            elif rows is not None and choice.endswith("-tunnel"):
                target = next(iter(rows)) if len(rows) == 1 and choice != "add-tunnel" else None
                self.tunnel_action(choice, status, target)
            elif choice == "advanced":
                self.bridge_advanced()
            elif choice == "pause":
                if self.ui.confirm("Detener servicio", [
                        "Cierra los clientes y conserva su selección y permisos Browser.",
                        "Si hay Jobs pendientes, se aplaza la parada."]):
                    self.action("pause", status["revision"])
            elif choice == "reconnect":
                self.reconnect_bridge(status)
            elif choice == "recover-reconnect":
                if self.ui.confirm("Recuperar reconexión", [
                        "Confirma la parada y retira la barrera solo si la cola y la limpieza están verificadas.",
                        "Para volver a autorizar Browser, concede acceso en cada túnel."]):
                    self.action("recover-reconnect", status["revision"])
            elif choice == "disconnect":
                if self.ui.confirm("Desconectar", [
                        "Retira el acceso de Browser y detiene el servicio local.",
                        "Puede interrumpir Jobs activos. Conserva la configuración y el historial.",
                        "Consulta Job Monitor para comprobar los resultados."]):
                    self.action("service", "stop")

    @staticmethod
    def reconnect_reason(status):
        service = status.get("service") or {}
        if status.get("unavailable") or not status.get("prepared") or not service:
            return "instance_or_service_unverified"
        if status.get("mutation_reason"):
            return status["mutation_reason"]
        if service.get("pending_job") or service.get("active") in ("activating", "deactivating"):
            return "service_transition"
        if status.get("maintenance_state") not in ("idle", "SUCCEEDED", "BLOCKED"):
            return "maintenance_pending"
        if status.get("active_jobs") or status.get("unconfirmed_process_trees") or status.get("jobs_unverified"):
            return "jobs_or_cleanup_unconfirmed"
        if status.get("reconnect_fenced"):
            return "reconnect_fenced"
        return None

    @staticmethod
    def reconnect_message(reason):
        return {
            "instance_or_service_unverified": "Instancia privada o unidad systemd sin verificar.",
            "distribution_unverified": "El checkout de distribución no cumple las guardas para modificar el servicio.",
            "runtime_changed": "La revisión instalada o la barrera cambió. Vuelve a consultar el estado.",
            "reconnect_fenced": "Una reconexión dejó una barrera. Confirma la parada y retírala antes de volver a consentir.",
            "service_transition": "Transición de systemd pendiente. Reconexión aplazada.",
            "maintenance_pending": "Mantenimiento en curso o sin confirmar. Reconexión aplazada.",
            "jobs_or_cleanup_unconfirmed": "Hay Jobs pendientes o su limpieza no está confirmada. Reconexión aplazada.",
        }.get(reason, "No se confirmó un estado apto para reconectar.")

    def reconnect_bridge(self, observed=None):
        observed = observed if observed is not None else self.status()
        title = "Iniciar servicio" if (observed.get("service") or {}).get("active") == "inactive" else "Reconectar"
        if not self.ui.confirm(title, [
                "Reutiliza la instancia HTTPS y la identidad WorkOS configuradas.",
                "Si el servicio está activo, solo lo reinicia tras confirmar que no hay Jobs pendientes.",
                "Conserva los clientes seleccionados y sus permisos Browser."]):
            return False
        status = self.status()
        reason = self.reconnect_reason(status)
        if not reason and status.get("revision") != observed.get("revision"):
            reason = "runtime_changed"
        if reason:
            self.ui.show("Local Bridge", [self.reconnect_message(reason)])
            return False
        return self.action("reconnect", status["revision"])

    @staticmethod
    def tunnel_label(url, row):
        label = row["name"] or url.rsplit("/", 1)[-1]
        state = {"running": "En ejecución", "retrying": "Reintentando", "stopped": "Detenido",
                 "stopping": "Desconexión pendiente",
                 "verified": "Cliente activo · HTTPS y recurso verificados",
                 "failed": "Falló la verificación HTTPS"}.get(row["state"], "Sin confirmar")
        return label + " · " + state + (" · Browser autorizado" if row["browser"] else " · Browser sin acceso")

    def tunnel_options(self, rows, status, info, options):
        if not rows:
            info.append("Sin túneles registrados.")
            return
        many = len(rows) > 1
        for url, row in rows.items():
            label = self.tunnel_label(url, row)
            if many:
                options.append((url, label))
            else:
                info.append(label)
        suffix = " todos" if many else ""
        service = status["service"]
        live = service["active"] == "active"
        reason = self.reconnect_reason(status)
        if not reason or (live and reason == "jobs_or_cleanup_unconfirmed"):
            if not many:
                if row["browser"]:
                    options.append(("revoke-tunnel", "Retirar acceso Browser"))
                else:
                    options.append(("grant-tunnel", "Conceder acceso Browser"))
            if (live or service["active"] == "inactive") and any(not r["enabled"] for r in rows.values()):
                options.append(("start-tunnel", "Iniciar" + suffix))
            if live and any(r["enabled"] for r in rows.values()):
                options.append(("stop-tunnel", "Desconectar" + suffix))
        options.append(("verify-tunnel", "Verificar" + suffix))
        if not many:
            options.extend([("rename-tunnel", "Asignar nombre local"), ("renew-tunnel", "Renovar API key"),
                            ("remove-tunnel", "Eliminar túnel")])

    def tunnel_action(self, choice, status, target):
        args = (target,) if target else ()
        if choice == "verify-tunnel":
            rows = self.query(choice, *args)
            lines = [self.tunnel_label(url, row) for url, row in (rows or {}).items()]
            self.ui.show("Verificar", (lines or ["Estado sin confirmar."]) + [
                "Comprueba la conexión remota con health desde cada cuenta de ChatGPT."])
            return
        if choice in ("grant-tunnel", "revoke-tunnel"):
            grant = choice == "grant-tunnel"
            if self.ui.confirm("Conceder acceso Browser" if grant else "Retirar acceso Browser", [
                    target, "Autoriza terminal, Jobs y evidencias al usuario WorkOS con los permisos del usuario WSL."
                    if grant else "Bloquea las nuevas solicitudes por este túnel. Los Jobs admitidos continúan."]):
                self.action("control-tunnel", status["revision"], "grant" if grant else "revoke", target)
            return
        if choice in ("start-tunnel", "stop-tunnel"):
            start = choice == "start-tunnel"
            if self.ui.confirm("Iniciar" if start else "Desconectar", [
                    target or "Todos los túneles registrados",
                    "Inicia los clientes seleccionados con sus permisos Browser actuales." if start else
                    "Cierra los clientes seleccionados. El Bridge y los Jobs continúan."]):
                self.action("control-tunnel", status["revision"], "start" if start else "stop", *args)
            return
        if choice == "rename-tunnel":
            self.action(choice, *args)
            return
        if status["service"]["active"] != "inactive" or self.reconnect_reason(status):
            self.ui.show("Túneles", ["Espera a que terminen los Jobs y el mantenimiento.",
                                     "Usa Detener servicio y conservar permisos antes de editar credenciales."])
            return
        if choice == "remove-tunnel":
            if self.ui.confirm("Eliminar túnel", [target, "Borra su clave y permiso local. La autorización externa se conserva."]):
                self.action(choice, target)
        elif self.ui.confirm("Credencial del túnel", [
                target or "Registra la URL MCP en el mismo entorno WorkOS.",
                "Usa una clave restringida a Tunnels Read + Use. Se guardará en la instancia privada."]):
            self.action(choice, *args)

    def bridge_advanced(self):
        while True:
            status = self.status()
            if not status.get("prepared") or status.get("unavailable"):
                return
            enabled = status.get("maintenance_enabled")
            choice = self.ui.menu("Opciones avanzadas · Local Bridge", [
                ("maintenance", ("Deshabilitar" if enabled else "Habilitar") + " mantenimiento remoto del kit"
                 + " — Controlar actualizaciones desde Browser"),
                ("back", "Volver")], descriptions=[
                    state_row("Mantenimiento remoto", "Habilitado" if enabled else "Deshabilitado")])
            if choice in (None, "back"):
                return
            if self.ui.confirm("Cambiar acceso al mantenimiento remoto", [
                    "La opción permite solicitar reemplazo del runtime de Luchtar con revisión y CI verificados."]):
                self.action("maintenance-access", "disable" if enabled else "enable")

    @staticmethod
    def connection(status):
        service = status.get("service") or {}
        if status.get("unavailable"):
            return "× Conexión Browser · No verificada"
        if not status.get("prepared"):
            return "● Acceso Browser · Sin configurar"
        if status.get("browser_enabled"):
            if service.get("active") == "active" and not service.get("pending_job") and status.get("browser_connection"):
                return "✓ Conexión Browser comprobada · última verificación: " + status["browser_connection"]
            return "● Acceso Browser autorizado · conexión aún no comprobada"
        if status.get("browser_global"):
            return "● Browser · Sin túneles autorizados"
        if status.get("browser_marker"):
            return "● Acceso Browser · Estado pendiente de reconciliar"
        return "● Acceso Browser · Desconectado"

    @classmethod
    def bridge_summary(cls, status):
        service = status.get("service") or {}
        active = service.get("active")
        if service.get("pending_job"):
            active = "En transición"
        elif not active:
            active = "No verificado" if status.get("unavailable") else "Sin configurar"
        return [state_row("Local Bridge", active), cls.connection(status)]

    def prepare_bridge(self):
        python = self.python()
        if python is None:
            bridge = self.root / "local-bridge"
            try:
                retry = self.installation_pending(bridge / ".venv-install.guard")
            except (OSError, RuntimeError):
                self.ui.show("Local Bridge", ["Estado de instalación sin confirmar. Revisa la guarda y el runbook."])
                return
            if os.path.lexists(bridge / ".venv") and not retry:
                self.ui.show("Local Bridge", ["El entorno existente se conserva. Revisa el receipt y el runbook."])
                return
            sha = self.local.managed_revision(self.root, clean=True)
            if not sha:
                self.ui.show("Local Bridge", ["Se requiere el checkout limpio de main canónico."])
                return
            title = "Reintentar alta del runtime" if retry else "Instalar runtime verificado"
            if not self.ui.confirm(title, ["Revisión " + sha]):
                return
            if self.providers.execute(["/bin/bash", str(self.root / "local-bridge/scripts/install.sh"), sha]):
                getattr(self.ui, "command_result", self.ui.show)("Local Bridge", ["Instalación sin confirmar. Consulta la salida y conserva los datos."])
                return
            python = self.python()
            if not python:
                self.ui.show("Local Bridge", ["Receipt sin confirmar."])
                return
        args = [str(python), "-I", "-m", "project_os_bridge.setup_instance", "--root", str(self.instance), "--guided"]
        if not os.path.lexists(self.instance) and self.providers.execute(args):
            getattr(self.ui, "command_result", self.ui.show)("Local Bridge", ["Configuración sin confirmar. Consulta la salida; conserva los pasos guardados."])
            return
        status = self.status()
        if status.get("prepared") or status.get("unavailable"):
            return
        tunnel = self.providers.ensure_tunnel(self.ui)
        if tunnel:
            rc = self.providers.execute([*args, "--prepare-service", "--tunnel-client", str(tunnel)])
            getattr(self.ui, "command_result", self.ui.show)("Local Bridge", ["Preparación registrada. Consulta Verificar." if not rc else
                                                    "Preparación sin confirmar. Consulta la salida."])

    def diagnostics(self):
        labels = {"host": "Sistema y entorno WSL", "security": "Seguridad del entorno",
                  "runtime": "Runtime y herramientas", "service": "Servicio local",
                  "network": "Red y HTTPS local", "jobs": "Estado de Jobs",
                  "audit": "Auditoría del Bridge"}
        details = {"host": "WSL, sistema y recursos", "security": "Límites y permisos del entorno",
                   "runtime": "Versiones y herramientas disponibles", "service": "Unidad systemd y supervisor",
                   "network": "Listeners, TLS y respuesta sin credencial", "jobs": "Cola y recuperación",
                   "audit": "Evidencia de auditoría local"}
        options = [("sdk", "SDKs y herramientas de build — Consultar rutas y herramientas"),
                   *((key, label + " — " + details[key]) for key, label in labels.items())]
        while True:
            status = self.status()
            summary = [*self.bridge_summary(status), "Sistema: " + platform.release(),
                       "Python: " + platform.python_version(),
                       "Las observaciones locales no requieren una conexión Browser."]
            choice = self.ui.menu("Entorno y diagnóstico", options + [("back", "Volver")], descriptions=summary)
            if choice in (None, "back"):
                return
            if choice == "sdk":
                tools = ("node", "npm", "npx", "flutter", "dart", "java", "javac", "adb", "sdkmanager", "gradle")
                lines = [tool + (" · en PATH" if shutil.which(tool) else " · fuera de PATH") for tool in tools]
                self.ui.show("SDKs y herramientas de build", [*lines, "",
                    "Instala y administra SDKs desde Integraciones → Herramientas de compilación.",
                    "Flutter/Dart · flutter doctor es una comprobación nativa adicional.",
                    "Android · JAVA_HOME y ANDROID_HOME deben corresponder al SDK del proyecto.",
                    "Gradle · usa ./gradlew si el proyecto lo incluye, aunque gradle no figure en PATH.",
                    "Expo / React Native · usa Node y las dependencias y CLI locales del proyecto.",
                    "Esta pantalla solo observa PATH; verifica versiones en Integraciones y compilación desde un Job."])
            else:
                result = self.query("diagnostics", choice) if choice not in ("host", "security") else None
                if not result or result.get("status") != "observed":
                    result = self.providers.bridge_local_diagnostics(self.root, self.instance, choice)
                lines = ["Alcance: observación local; no certifica acceso remoto."] if result and result.get("scope") == "local" else []
                if not result:
                    lines.append("No se pudo obtener la observación local. Comprueba el entorno y el runtime.")
                elif result.get("reason") == "reviewed_runtime_required":
                    lines.append("Esta sección requiere una instancia privada y el runtime revisado.")
                elif result.get("status") != "observed":
                    lines.append("Observación no disponible. No equivale a un estado correcto ni a una desconexión.")
                else:
                    lines.extend(self.diagnostic_lines(result["data"]))
                self.ui.show(labels[choice], lines)

    @staticmethod
    def diagnostic_lines(data):
        # Keep actual observed values while avoiding an undifferentiated JSON dump.
        labels = {"wsl": "WSL", "platform": "Plataforma", "cpu_count": "CPUs",
                  "cgroup_v2": "cgroup v2", "interop_observed": "Interop observado",
                  "linked": "Unidad vinculada", "active": "Estado del servicio",
                  "enabled": "Inicio habilitado", "pending_job": "Transición pendiente",
                  "instance_service": "Instancia", "unit_state": "Estado de unidad",
                  "supervisor": "Supervisor", "last_startup_stage": "Última fase de fallo",
                  "last_bridge_exit": "Última salida Bridge", "last_tunnel_exit_code": "Última salida del túnel",
                  "native_tools_available": "Herramientas en PATH", "metadata_verified": "Metadata TLS verificada",
                  "unauthenticated_401": "HTTP 401 sin credencial", "external_reachability": "Alcance remoto"}
        values = {"active": "Activo", "failed": "Error", "inactive": "Inactivo",
                  "not_prepared": "Sin preparar", "not_assessed": "No evaluado",
                  "observed": "Observado", "unavailable": "No disponible"}
        lines = []
        def visit(items, depth=0):
            for key, value in items.items():
                label = labels.get(key, key.replace("_", " "))
                prefix = "  " * depth + label
                if isinstance(value, dict):
                    lines.append(prefix + ":")
                    visit(value, depth + 1)
                else:
                    display = ("Sí" if value is True else "No" if value is False else
                               "Sin dato" if value is None else values.get(value, value)
                               if isinstance(value, str) else value)
                    lines.append(f"{prefix}: {display}")
        visit(data)
        return lines or ["No hay observaciones registradas."]

    @staticmethod
    def evidence(result):
        return json.dumps(result, indent=2, ensure_ascii=True).splitlines() if result else ["Evidencia no disponible."]

    def monitor(self):
        python = self.python()
        if not python or not os.path.lexists(self.instance):
            self.ui.show("Job Monitor", ["× Bridge no disponible. Verifica la instalación y su receipt."])
            return

        filters = dict(state=None, type=None, project=None)
        activity = False
        page_index = 0
        focus = None
        snapshot = None
        registry = {}
        types = {"terminal": "Terminal", "maintenance": "Mantenimiento"}

        def query(*args):
            return self.providers.bridge_query(python, self.instance, *args)

        def refresh(focused):
            try:
                projects = {Path(entry["path"]).resolve(): entry["name"]
                            for entry in self.project_entries(self.projects_path())}
            except (OSError, TypeError, ValueError, RuntimeError):
                projects = None
            request = dict(page=page_index, focus=focused[1] if isinstance(focused, tuple) else None,
                           activity=activity, kind=filters["type"], status=filters["state"])
            project = filters["project"]
            if project is not None:
                request.update(project=str(project), roots=list(map(str, registry if projects is None else projects)))
            # As for maintenance, use the installed admin code even after a wheel rollback.
            rc, result = self.providers.bridge_local(self.root, self.instance, "jobs", "--snapshot", "--page",
                                                      python=python, page=request)
            return None if rc else result, projects

        errors = []

        def render():
            nav = [("refresh", "Actualizar"), ("state", "Filtrar por estado"),
                   ("type", "Filtrar por tipo"), ("project", "Filtrar por proyecto"),
                   ("activity", "Ver historial" if activity else "Ver actividad"),
                   ("back", "Volver")]
            if snapshot is None:
                return errors or ["Consultando ejecuciones…"], nav

            counts = snapshot["counts"]["terminal"]
            maintenance_counts = snapshot["counts"]["maintenance"]
            slots = snapshot["slots"]
            running, unconfirmed = snapshot["running"], snapshot["unconfirmed"]
            reserved = running + unconfirmed
            project = filters["project"]
            project_name = ("Sin proyecto registrado" if project == "" else
                            registry.get(project, str(project)) if project is not None else "Todos")
            def totals(kind, title, values):
                return " · ".join([f"{title} {sum(values.values())}",
                                   *(f"{state} {values[state]}" for state in snapshot["states"][kind] if values.get(state))])

            summary = [
                f'Ocupación {reserved}/{slots} · Cola {counts.get("QUEUED", 0)} · Slots libres {max(0, slots - reserved)}',
                f"En ejecución {running} · Limpieza pendiente {unconfirmed}",
                totals("terminal", "Terminal global", counts),
                totals("maintenance", "Mantenimiento global", maintenance_counts),
                f'{filters["state"] or "Todos"} · {types.get(filters["type"], "Todos")} · {project_name}',
            ]
            visible = snapshot["jobs"]
            summary.insert(1, f'{"Actividad" if activity else "Historial"} · {snapshot["total"]} resultados filtrados'
                           f' · Página {page_index + 1} · {len(visible)} visibles')
            if not visible:
                summary.append("Sin ejecuciones para esta vista.")
            if snapshot["more"]:
                nav.insert(-1, ("next", "Página siguiente"))
            if page_index:
                nav.insert(-1, ("prev", "Página anterior"))
            rows = []
            for job in visible:
                cwd = Path(job["cwd"]) if job["cwd"] else None
                association = next((folder for folder in (cwd, *cwd.parents) if folder in registry),
                                   "") if cwd is not None else ""
                label = job["label"] or "Ejecución"
                context = job["cwd"] or "Global"
                if association:
                    context = f"{registry[association]} · {context}"
                duration = ""
                if job["started_at"]:
                    start = datetime.fromisoformat(job["started_at"])
                    end = datetime.fromisoformat(job["ended_at"]) if job["ended_at"] else datetime.now(timezone.utc)
                    duration = f" · {max(0, int((end - start).total_seconds()))} s"
                timestamp = job["created_at"][:19].replace("T", " ")
                wait_reason = " (cwd solapado)" if job.get("cwd_overlap") else ""
                rows.append(((job["type"], job["job_id"]),
                             f'{job["state"]}{wait_reason} · {types[job["type"]]} · {label} · {context}'
                             f' — {timestamp} UTC{duration} · ID {job["job_id"]}'))
            return errors + summary, nav[:-1] + rows + nav[-1:]

        async def refresh_async(focused_key):
            nonlocal snapshot, registry, errors, page_index
            page, projects = await asyncio.to_thread(refresh, focused_key())
            errors = []
            if not page or "counts" not in page:
                if snapshot is not None:
                    errors.append("× Datos de Jobs desactualizados.")
                errors.append("× No se pudo leer la base de Jobs o el historial de mantenimiento.")
            else:
                snapshot = page
                page_index = page["page"]
            if projects is None:
                errors.append("× Registro de proyectos desactualizado. Error de lectura.")
            else:
                registry = projects
            return render()

        while True:
            descriptions, options = render()
            choice = self.ui.menu("Job Monitor", options, descriptions=descriptions, focus=focus,
                                  live=refresh_async)
            if choice in (None, "back"):
                return
            focus = choice
            if choice == "next":
                snapshot = None
                page_index += 1
            elif choice == "prev":
                snapshot = None
                page_index -= 1
            elif choice == "activity":
                snapshot = None
                activity = not activity
                page_index = 0
            elif choice in filters:
                if choice == "state":
                    states = snapshot["states"] if snapshot else {}
                    choices = list(dict.fromkeys(state for kind, values in states.items()
                                                 if filters["type"] in (None, kind) for state in values))
                    options = [(value, value) for value in choices]
                elif choice == "type":
                    options = list(types.items())
                else:
                    options = [("", "Sin proyecto registrado / no asociado")]
                    options += [(folder, f"{name} — {folder}") for folder, name in registry.items()]
                selected = self.ui.menu("Filtrar por " + {"state": "estado", "type": "tipo", "project": "proyecto"}[choice],
                                        [("all", "Todos"), *options], focus=filters[choice] if filters[choice] is not None else "all")
                if selected is not None:
                    snapshot = None
                    filters[choice] = None if selected == "all" else selected
                    page_index = 0
            elif isinstance(choice, tuple):
                kind, ident = choice
                if kind == "maintenance":
                    self.ui.show("Mantenimiento", self.evidence(query("jobs", "--maintenance", ident)))
                else:
                    self.job_detail(ident, query=query)

    def job_detail(self, ident, *, query=None):
        query = query or self.query
        while True:
            choice = self.ui.menu("Evidencia de Job", [
                ("details", "Resultado y eventos — Estado y evidencia durable"),
                ("stdout", "stdout — Salida estándar"),
                ("stderr", "stderr — Diagnóstico de errores"), ("back", "Volver")],
                descriptions=["Job: " + ident])
            if choice in (None, "back"):
                return
            if choice == "details":
                self.ui.show("Resultado", self.evidence(query("jobs", "--job", ident)))
                continue
            offset = 0
            while True:
                result = query("jobs", "--job", ident, "--stream", choice, "--offset", str(offset))
                if not result:
                    self.ui.show(choice, ["Registro no disponible."])
                    break
                log = result["log"]
                lines = log["text"].splitlines()
                if log["truncated"]:
                    lines.append("Registro truncado.")
                elif result.get("terminal") and not log.get("capture_complete") and not log.get("removed"):
                    lines.append("Captura incompleta. Consulta los artefactos conservados.")
                self.ui.show(choice, lines)
                if not log["has_more"] or not self.ui.confirm("Ver la siguiente página"):
                    break
                offset = log["next_cursor"]

    def update(self, *, startup_status=None):
        startup = startup_status is not None
        status = startup_status if startup else self.status()
        reopen = ("Actualización completada. Vuelve a ejecutar luchtar." if startup
                  else "Distribución actualizada. Reabre la TUI.")
        if startup and status.get("maintenance_state") in ("LOCAL_RECOVERY_REQUIRED", "state_unreadable"):
            self.ui.show("Actualización", ["Revisa la recuperación en Actualización.", status["maintenance_state"]])
            return False
        if status.get("prepared"):
            if startup and (not status.get("maintenance_enabled")
                            or status.get("maintenance_state") in ("ACCEPTED", "RUNNING")):
                return False
            python = self.python()
            if not python:
                return False

            def query(*args):
                # A rollback can retain a newer verified checkout with an
                # older wheel. Use its local admin logic with the bound Python.
                rc, value = self.providers.bridge_local(self.root, self.instance, *args, python=python)
                return value if rc == 0 else None

            previous = query("update-status")
            if startup and not previous:
                return False
            recovery_required = previous and previous["state"] == "LOCAL_RECOVERY_REQUIRED"
            recovered = recovery_required and previous.get("recovery", {}).get("state") == "LOCAL_READY"
            confirm_failure = (recovery_required and not recovered
                               and (previous.get("outcome_pending") or previous.get("diagnostic")))
            if (previous and previous.get("archived") is False
                    and (previous["state"] in ("ACCEPTED", "RUNNING")
                         or recovered or confirm_failure or previous.get("archive_pending")
                         or previous.get("outcome_pending"))):
                ident = previous["id"]
                if startup:
                    self.ui.show("Actualización", ["Revisa la solicitud pendiente en Actualización.", *self.evidence(previous)])
                    return False
                if self.ui.confirm("Reconciliar solicitud local", [
                        f'Solicitud {ident} · {previous["state"]}.',
                        "Confirmar el resultado y su diagnóstico, si la evidencia lo permite.",
                        "Si aparece LOCAL_READY y supera las verificaciones locales, completar el archivo "
                        "de la recuperación y levantar la barrera de mantenimiento.",
                        "La reconciliación usa el mismo ID sin despachar otra actualización."]):
                    result = query("update-reconcile", ident)
                    confirmed = result and result.get("id") == ident
                    lines = self.evidence(result) if confirmed else []
                    if confirmed and result.get("state") == "LOCAL_RECOVERY_REQUIRED":
                        if (result.get("archived") is True and result.get("diagnostic")
                                and result.get("recovery", {}).get("state") == "LOCAL_READY"):
                            lines.insert(0, "Recuperación local verificada y archivada.")
                        elif (result.get("outcome_confirmed") is True and result.get("archived") is False
                              and result.get("diagnostic")):
                            lines.insert(0, "Resultado y diagnóstico confirmados. La recuperación local sigue pendiente.")
                        else:
                            confirmed = False
                    if not confirmed:
                        lines.insert(0, "La reconciliación sigue sin confirmar para " + ident + ".")
                    self.ui.show("Actualización", lines)
                return False
            if not previous or (previous["state"] not in ("NOT_FOUND", "SUCCEEDED", "BLOCKED") and not recovered):
                self.ui.show("Actualización", self.evidence(previous))
                return False
            observed = previous.get("id", "none")
            result = query("update-info")
            if not result or result.get("state") != "available":
                if startup:
                    return False
                actions = {
                    "admission": "Comprueba el receipt y el registro local de mantenimiento.",
                    "github_main": "Comprueba acceso a main canónico con la sesión GitHub nativa.",
                    "github_run": "Comprueba el run de CI de la revisión integrada.",
                    "wheel_evidence": "Comprueba el receipt y digest del wheel de CI.",
                }
                diagnostic = (result or {}).get("diagnostic", {})
                message = actions.get(diagnostic.get("step"))
                current = (result or {}).get("state")
                labels = {"current": "Al día", "not_authorized": "Mantenimiento no habilitado",
                          "busy": "Mantenimiento en curso", "ci_pending_or_unverified": "CI pendiente o no verificado",
                          "unverified": "Evidencia no verificada"}
                self.ui.show("Actualización", [state_row("Versión", labels.get(current, "No verificado")),
                    *([message] if message else []), *self.evidence(result),
                    *(self.evidence(previous) if observed != "none" else [])])
                return False
            if result["after"] != observed:
                self.ui.show("Actualización", ["El registro de mantenimiento cambió. Consulta Actualización nuevamente."])
                return False
            if self.ui.confirm("Instalar revisión integrada" if observed == "none" else "Autorizar un nuevo intento", [
                    *([f'Solicitud anterior {observed}: {previous["state"]}.'] if observed != "none" else []),
                    *(["Recuperación local anterior confirmada."] if recovered else []),
                    "✓ CI integrado verificado por el coordinador",
                    "Actual: " + result["expected_sha"],
                    "Destino: " + result["target_sha"],
                    "Wheel SHA-256: " + result["wheel_sha256"],
                    "CI: " + str(result["ci_run_id"]),
                    "Si hace falta, se reparará el entorno UI instalado.",
                    "El coordinador verifica CI, receipt y quiescencia antes de cambiar el runtime."]):
                ident = result["request_id"]
                try:
                    reply = self.local.distribution_gate("apply_bridge_update", query, result)
                except (self.local.ProjectError, OSError, subprocess.SubprocessError):
                    self.ui.show("Actualización", ["Consulta el estado de la solicitud " + ident + "."])
                    return False
                if reply == {"state": "NOT_FOUND"}:
                    self.ui.show("Actualización", ["Solicitud no registrada para " + ident + "."])
                    return False
                if not reply or reply.get("id") != ident or reply.get("state") == "NOT_FOUND":
                    self.ui.show("Actualización", ["Resultado sin confirmar para " + ident + "."])
                    return False
                if reply.get("state") == "BUSY":
                    self.ui.show("Actualización", ["La unidad de mantenimiento sigue ocupada.",
                                                   "Solicitud no registrada para " + ident + "."])
                    return False
                lines = self.evidence(reply)
                if reply["state"] == "SUCCEEDED":
                    lines.insert(0, reopen)
                elif startup and reply["state"] in ("ACCEPTED", "RUNNING"):
                    lines.insert(0, "Comprueba el resultado en Job Monitor. Tras SUCCEEDED, sal y vuelve a ejecutar luchtar.")
                self.ui.show("Actualización", lines)
                return reply["state"] == "SUCCEEDED"
            return False
        if status.get("unavailable") or os.path.lexists(self.root / "local-bridge/.venv"):
            if not status.get("unavailable") and self.python():
                self.ui.show("Actualización", ["Runtime Bridge verificado sin servicio preparado.",
                    "Reanuda Integraciones → Local Bridge → Configurar. Después revisa Actualización."])
            else:
                self.ui.show("Actualización", ["Consulta la recuperación de la instalación existente."])
            return False
        current = self.local.managed_revision(self.root, clean=True)
        if not current:
            self.ui.show("Actualización", ["El recibo de la distribución y su checkout no coinciden."])
            return False
        try:
            updated = self.local.distribution_gate("install", confirm=self.ui.confirm, startup=startup)
        except (self.local.ProjectError, OSError, subprocess.SubprocessError, KeyboardInterrupt) as exc:
            message = str(exc) if isinstance(exc, self.local.ProjectError) else "Consulta la recuperación local."
            self.ui.show("Actualización", [message])
            if startup and self.local.managed_revision(self.root) != current:
                self.ui.show("Recuperación", ["La instalación cambió. Vuelve a ejecutar luchtar para comprobarla."])
                return True
            return False
        if updated or not startup:
            self.ui.show("Actualización", [reopen if updated else "Se conserva la versión instalada."])
        return updated

    @staticmethod
    def projects_path():
        path = Path.home() / ".config/project-os/projects.json"
        if any(os.path.lexists(parent / ".git") for parent in path.parents):
            raise PermissionError("Private preferences must be outside Git")
        return path

    def projects(self):
        path = self.projects_path()
        while True:
            entries = self.project_entries(path)
            choice = self.ui.menu("Proyectos", [
                ("add", "Agregar carpeta — Agregar proyectos existentes"),
                ("manage", "Administrar proyectos — Consultar y editar proyectos vinculados"),
                ("memory", "Memoria de proyectos — Agrupar repositorios y configurar Browser Chat"),
                ("back", "Volver")],
                descriptions=["Carpetas vinculadas: " + str(len(entries)),
                              "La lista es opcional; no limita el acceso nativo."])
            if choice in (None, "back"):
                return
            if choice == "memory":
                self.memory_projects(entries)
            elif choice == "add":
                self.add_projects(path, entries)
            elif choice == "manage":
                self.manage_projects(path)

    def memory_projects(self, entries):
        title = "Memoria de proyectos"
        while True:
            data = self.query("memory", "projects")
            if not data:
                self.ui.show(title, ["Comprueba la instalación y la configuración local del Bridge."])
                return
            projects = data["projects"]
            options = [(i, item["project"] + (" · Activo" if item["active"] else " · Inactivo"))
                       for i, item in enumerate(projects)]
            choice = self.ui.menu(title, [("new", "Crear proyecto"), *options, ("back", "Volver")],
                                  descriptions=["Un único historial para todos los repositorios del proyecto."])
            if choice in (None, "back"):
                return
            if choice == "new":
                name = self.ui.entry("Nombre del proyecto")
                if not name:
                    continue
                if any(p["project"].casefold() == name.casefold() for p in projects):
                    self.ui.show(title, ["El proyecto ya existe. Selecciónalo para administrarlo."])
                    continue
                action = "edit"
            else:
                item = projects[choice]
                name = item["project"]
                actions = [("bind", "Mostrar referencia de Browser Chat" if item["active"] else "Reactivar"),
                           ("edit", "Editar repositorios — Reemplazar la lista completa")]
                if item["active"]:
                    actions.append(("unbind", "Desactivar — Conservar la memoria"))
                action = self.ui.menu(name, [*actions, ("back", "Volver")], descriptions=item["repositories"])
                if action in (None, "back"):
                    continue
            paths = []
            if action == "edit":
                paths = self.memory_checkouts(entries, name, creating=(choice == "new"))
                if paths is None:
                    continue
            python = self.python()
            if not python:
                self.ui.show(title, ["No se pudo verificar el runtime del Bridge."])
                return
            verb = "unbind" if action == "unbind" else "bind"
            rc = self.providers.bridge_action(python, self.instance, "memory", verb, "--", name, *paths)
            message = ("Copia el JSON en las instrucciones privadas de este proyecto en ChatGPT." if verb == "bind"
                       else "Proyecto desactivado. Se conserva el historial.")
            self.ui.command_result(title, [message if not rc else "Cambio sin confirmar. Revisa el mensaje anterior."])

    def memory_checkouts(self, entries, project_name, *, creating):
        # Folder preferences are suggestions only. The local Bridge verifies each Git origin.
        choices = {item["path"]: item["name"] for item in entries}
        scope = ("Se incorporarán los historiales disponibles de la 2.8. Se conservan los originales."
                 if creating else "La selección reemplazará la lista completa de repositorios.")
        selected = []
        while True:
            options = [(path, f"{name} · {path}") for path, name in choices.items()]
            result = self.ui.menu(f"Repositorios del proyecto · {project_name}", options + [
                ("manual", "Ingresar ruta de repositorio"), ("save", "Guardar proyecto"), ("back", "Volver")],
                descriptions=["Los repositorios marcados compartirán el historial completo.", scope],
                multiple=True, selected=selected, actions=("manual", "save", "back"))
            if not result or result[0] == "back":
                return None
            action, selected = result
            if action == "save":
                if selected:
                    return selected
                self.ui.show("Memoria", ["Elige al menos un repositorio."])
            elif action == "manual":
                value = self.ui.entry("Ruta del repositorio", paths=True)
                if value:
                    path = self.local.path(value)
                    choices[str(path)] = path.name
                    if str(path) not in selected:
                        selected.append(str(path))

    def project_candidate(self, folder, entries, *, previous=None):
        folder = self.local.path(folder)
        if not folder.is_dir():
            raise self.local.ProjectError("La carpeta no está disponible.")
        if self.local.installation_resource(folder, self.root):
            raise self.local.ProjectError("La instalación central se administra en Actualización.")
        root = self.local.git_root(folder, timeout=2)
        folder = root or folder
        central = self.local.path(self.root)
        if self.local.installation_resource(folder, central):
            raise self.local.ProjectError("La instalación central se administra en Actualización.")
        for registered in entries:
            if registered is previous:
                continue
            try:
                existing = self.local.path(registered["path"])
                if existing == folder or (root and root in existing.parents
                        and existing.is_dir() and self.local.git_root(existing, timeout=2) == root):
                    raise self.local.ProjectError("La carpeta ya está vinculada.")
            except OSError:
                # A stale preference may still be removed in Administrar proyectos.
                continue
        branch, repository = self.local.checkout_identity(root) if root else (None, None)
        name = folder.name
        if not name or not name.isprintable() or len(name) > 100:
            raise self.local.ProjectError("Nombre de carpeta no válido.")
        entry = {"name": name, "path": str(folder), "repositories": [repository] if repository else []}
        return entry, branch, repository

    def add_projects(self, path, entries):
        self.ui.progress("Detectando repositorios Git…")
        try:
            roots, truncated = self.local.discover_checkouts(Path.home(), exclude=self.root, automatic=True)
        except (OSError, self.local.ProjectError):
            roots, truncated = [], True
        candidates = {}
        labels = []
        import time
        deadline = time.monotonic() + 5
        for root in roots:
            if time.monotonic() >= deadline or len(candidates) >= 64:
                truncated = True
                break
            try:
                entry, branch, repository = self.project_candidate(root, entries)
            except (OSError, self.local.ProjectError):
                continue
            key = entry["path"]
            if branch is None or key in candidates:
                continue
            candidates[key] = entry
            labels.append((key, entry["name"] + " — " + key + " · " + branch + " · " +
                           (repository or "Sin origin GitHub verificable")))
        selected = []
        while True:
            summary = [str(len(candidates)) + " repositorios Git disponibles para agregar.",
                       "Marca los repositorios y elige Agregar seleccionados, o ingresa una ruta."]
            if truncated:
                summary.append("Detección acotada; puedes ingresar cualquier ruta manualmente.")
            choice = self.ui.menu("Agregar carpeta", labels + [
                ("add", "Agregar seleccionados — Vincular las carpetas marcadas"),
                ("manual", "Ingresar ruta manualmente — Carpeta con o sin Git"),
                ("back", "Volver")], descriptions=summary, multiple=True,
                selected=selected, actions=("add", "manual", "back"))
            if choice is None or choice[0] == "back":
                return
            action, selected = choice
            if action == "manual":
                value = self.ui.entry("Ruta de la carpeta", paths=True)
                if not value:
                    continue
                try:
                    entry, _, _ = self.project_candidate(value, entries)
                except (OSError, self.local.ProjectError) as exc:
                    self.ui.show("Agregar carpeta", [str(exc) if isinstance(exc, self.local.ProjectError)
                                                     else "No se pudo comprobar la carpeta."])
                    continue
                self.save_projects(path, entries, [*entries, entry])
                return
            if not selected:
                self.ui.show("Agregar carpeta", ["Marca al menos un repositorio."])
                continue
            # Revalidate every selected checkout and its identity before the one atomic
            # preference write. No repository is enrolled or modified.
            new = list(entries)
            try:
                for key in selected:
                    entry, branch, _ = self.project_candidate(key, new)
                    if branch is None or entry != candidates[key]:
                        raise self.local.ProjectError("La identidad de un repositorio cambió. Vuelve a detectar.")
                    new.append(entry)
            except (OSError, KeyError, self.local.ProjectError):
                self.ui.show("Agregar carpeta", ["La selección cambió o ya no es verificable. Vuelve a abrir Agregar carpeta."])
                return
            self.save_projects(path, entries, new)
            return

    def manage_projects(self, path):
        while True:
            entries = self.project_entries(path)
            options = []
            for i, entry in enumerate(entries):
                location = entry["path"]
                state = "No verificado"
                try:
                    folder = self.local.path(location)
                    if folder.is_dir():
                        root = self.local.git_root(folder, timeout=2)
                        if root:
                            branch, remote = self.local.checkout_identity(root)
                            state = branch + " · " + (remote or "Sin origin GitHub verificable")
                        else:
                            state = "Sin Git"
                    else:
                        state = "Carpeta no disponible"
                except (OSError, self.local.ProjectError):
                    pass
                options.append((i, entry["name"] + " — " + location + " · " + state))
            choice = self.ui.menu("Administrar proyectos", options + [("back", "Volver")],
                                  descriptions=["Carpetas vinculadas: " + str(len(entries))])
            if choice in (None, "back"):
                return
            active = entries[choice]
            action = self.ui.menu(active["name"], [
                ("edit", "Editar — Cambiar nombre, carpeta o referencias"),
                ("remove", "Quitar de la lista — Conservar archivos y repositorios"),
                ("back", "Volver")], descriptions=[active["path"], *active["repositories"]])
            new = list(entries)
            if action == "edit":
                updated = self.edit_project(active)
                if updated:
                    try:
                        candidate, _, _ = self.project_candidate(updated["path"], entries, previous=active)
                        updated["path"] = candidate["path"]
                    except (OSError, self.local.ProjectError):
                        self.ui.show("Proyectos", ["La carpeta no se pudo vincular o ya está registrada."])
                        continue
                    new[choice] = updated
            elif action == "remove":
                new.pop(choice)
            if new != entries:
                self.save_projects(path, entries, new)

    @staticmethod
    def project_entries(path):
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return []
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_mode & 0o077 or info.st_nlink != 1 or info.st_size > 65536):
                raise PermissionError("Private project list required")
            data = json.loads(stream.read(65537))
        if not isinstance(data, list) or not all(isinstance(entry, dict)
                and set(entry) == {"name", "path", "repositories"}
                and isinstance(entry["name"], str) and isinstance(entry["path"], str)
                and isinstance(entry["repositories"], list)
                and all(isinstance(repo, str) for repo in entry["repositories"]) for entry in data):
            raise ValueError("Invalid project list")
        return data

    def edit_project(self, previous):
        folder = self.ui.entry("Ruta de la carpeta", paths=True, default=previous.get("path", ""))
        if not folder:
            return None
        path = self.local.path(folder)
        if not path.is_dir():
            self.ui.show("Proyectos", ["La carpeta no está disponible."])
            return None
        name = self.ui.entry("Nombre", default=previous.get("name", path.name))
        if not name or not name.isprintable() or len(name) > 100:
            return None
        result = self.ui.entry("Repositorios owner/repo separados por comas (opcional)",
                               default=", ".join(previous.get("repositories", [])))
        if result is None:
            return None
        repositories = [self.local.validate_repository(repo.strip()) for repo in result.split(",") if repo.strip()]
        return {"name": name, "path": str(path), "repositories": list(dict.fromkeys(repositories))}

    def save_projects(self, path, previous, entries):
        if not self.providers.owned_directory(path.parent, create=True, private=True):
            raise PermissionError("Private configuration directory required")
        fd = os.open(path.parent / ".projects.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if self.project_entries(path) != previous:
                raise ValueError("Project list changed")
            encoded = json.dumps(entries, ensure_ascii=True).encode()
            if len(encoded) > 65536:
                raise ValueError("Project list exceeds limit")
            fd_temp, temporary = tempfile.mkstemp(dir=path.parent)
            try:
                with os.fdopen(fd_temp, "wb") as stream:
                    stream.write(encoded)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, path)
            finally:
                Path(temporary).unlink(missing_ok=True)
        finally:
            os.close(fd)
