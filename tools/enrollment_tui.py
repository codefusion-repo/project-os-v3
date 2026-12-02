"""Installation, administration and enrollment menus for Project OS."""
import os
import platform
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from prompt_toolkit import Application, prompt
from prompt_toolkit.completion import PathCompleter
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.layout import HSplit, Layout, Window
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.styles import Style

STYLE = Style.from_dict({
    "": "fg:#e3e5ed bg:#252830", "panel": "fg:#e3e5ed bg:#252830", "title": "bold #87adf0", "hint": "#a9aec3", "rule": "#555b70",
    "active": "bold fg:#a6c8ff bg:#363f52", "success": "#86c99a", "pending": "#d0bd85", "error": "#e89b91",
})
TITLE = "PROJECT OS v3"
SUBTITLE = "Agent Development Environment"


def clean(value):
    return "".join(char for char in str(value) if char.isprintable())


class Terminal:
    def menu(self, title, options, *, descriptions=(), multiple=False, selected=(), review_scope=False, dismiss=False, focus=None):
        options = list(options)
        from textwrap import wrap
        descriptions = [part for line in descriptions
                        for part in (wrap(clean(line), width=max(10, self.terminal_columns() - 1)) or [""])]
        if not options:
            return [] if multiple else None
        # Negative indices focus informational rows, never an action. Review
        # screens start at the first scope row rather than scrolling it away.
        first_detail = -len(descriptions)
        index = first_detail if review_scope else next((i for i, (key, _) in enumerate(options) if key == focus), 0)
        checked = set(selected)
        keys = KeyBindings()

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
            if multiple and index >= 0:
                checked.symmetric_difference_update({options[index][0]})

        @keys.add("enter")
        def accept(event):
            nonlocal index
            if index < 0:
                # Las instrucciones son texto, incluso al desplazar su vista.
                return
            result = ([key for key, _ in options if key in checked] if multiple else options[index][0])
            event.app.exit(result=result)

        @keys.add("escape", eager=True)
        @keys.add("c-c")
        @keys.add("c-d")
        def cancel(event):
            event.app.exit(result=None)

        def rows():
            for row, line in enumerate(descriptions, first_detail):
                style = {"✓": "success", "●": "pending", "×": "error"}.get(line[:1], "hint")
                if row == index:
                    yield "[SetCursorPosition]", ""
                yield "class:" + style, line + "\n"
            if descriptions:
                yield "class:rule", "─" * min(self.terminal_columns(), 36) + "\n"
            for row, (key, label) in enumerate(options):
                prefix = "❯ " if index == row else "  "
                if multiple:
                    prefix += "[✓] " if key in checked else "[ ] "
                name, separator, description = clean(label).partition(" — ")
                yield ("class:active" if index == row else ""), prefix + name
                if separator:
                    yield "", "\n"
                    yield "class:hint", "    " + description
                if row == index:
                    yield "[SetCursorPosition]", ""
                yield "", "\n"

        def head():
            width = max(1, self.terminal_columns())
            return [("class:title", TITLE + "\n"), ("class:hint", SUBTITLE + "\n"),
                    ("class:rule", "─" * min(width, 52) + "\n"), ("", clean(title))]
        header = Window(FormattedTextControl(head), style="class:panel", height=lambda: min(4, max(2, self.terminal_rows() // 3)),
                        wrap_lines=True)
        instructions = "↑ ↓ mover   Espacio marcar   Enter aplicar   Esc volver" if multiple else "↑ ↓ mover   Enter elegir   Esc volver"
        if descriptions:
            instructions += "   PgUp detalles · PgDn opciones"
        body = Window(FormattedTextControl(lambda: list(rows()), focusable=True), style="class:panel", wrap_lines=True, always_hide_cursor=True)
        panels = [header, body, Window(FormattedTextControl([("class:hint", instructions)]),
                                       style="class:panel", height=lambda: min(3, max(1, (len(instructions) + max(1, self.terminal_columns()) - 1)
                                                                // max(1, self.terminal_columns()))), wrap_lines=True)]
        return Application(layout=Layout(HSplit(panels), focused_element=body),
                           key_bindings=keys, style=STYLE, full_screen=True).run()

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
            prompt("Enter · Volver  ", key_bindings=keys)
        except (EOFError, KeyboardInterrupt):
            pass

    def entry(self, label, *, paths=False, default=""):
        keys = KeyBindings()

        @keys.add("escape", eager=True)
        def cancel(event):
            event.app.exit(result="")

        try:
            return prompt(clean(label) + "  › ", default=default, key_bindings=keys,
                          completer=PathCompleter(expanduser=True, only_directories=True) if paths else None).strip()
        except (EOFError, KeyboardInterrupt):
            return ""

    def progress(self, label):
        print(clean(label), flush=True)


def state_row(name, state):
    icon = "×" if state in {"Incompatible", "Error", "No verificado", "Sesión no verificada"} else ("✓" if state in {"Verificado", "Disponible", "Activo", "Configurado", "Sesión verificada", "Identidad verificada"} else "●")
    return f"{icon} {name:<32} {state}"


class Enrollment:
    def __init__(self, selector, providers, *, project=None, output_dir=None, ui=None):
        self.selector = selector
        self.providers = providers
        self.local = selector.project_local
        self.root = selector.ROOT
        self.explicit = project
        self.output_dir = output_dir
        self.ui = ui or Terminal()
        self.instance = Path.home() / ".project-os-bridge"
        self.known = set()
        self.native_observations = {}

    def status(self):
        python = self.providers.bridge_runtime(self.root)
        if not os.path.lexists(self.instance):
            return {}
        if not python:
            return {"unavailable": True}
        result = self.providers.bridge_query(python, self.instance, "status")
        return result if isinstance(result, dict) else {"unavailable": True}

    def query(self, *args):
        python = self.providers.bridge_runtime(self.root)
        if not python:
            return None
        self.ui.progress("Consultando evidencia local…")
        return self.providers.bridge_query(python, self.instance, *args)

    def action(self, title, args, description):
        python = self.providers.bridge_runtime(self.root)
        if not python:
            self.ui.show(title, ["Bridge revisado ausente. Abre Integraciones → Local Bridge."])
            return False
        # The existing owner-local executor asks for explicit confirmation.
        # Show scope immediately before that confirmation; do not ask twice.
        self.ui.clear()
        self.ui.progress(title)
        for line in description:
            self.ui.progress(line)
        rc = self.providers.bridge_action(python, self.instance, *args)
        result = getattr(self.ui, "command_result", self.ui.show)
        if rc == 2:
            result(title, ["Cancelado. No se aplicó la operación."])
            return False
        if rc:
            result(title, ["La operación no se confirmó. Consulta el código de error mostrado.",
                           "Los pasos independientes guardados se conservan."])
            return False
        result(title, ["Operación confirmada por el ejecutor local. Consulta el estado actualizado."])
        return True

    def bridge_state(self, status):
        if status.get("unavailable"):
            return "No verificado"
        if not status.get("prepared"):
            return "Pendiente" if status.get("revision") else "Sin configurar"
        service = status["service"]
        if service["pending_job"] or service["active"] in {"activating", "deactivating"}:
            return "En transición"
        return {"active": "Activo", "inactive": "Detenido", "failed": "Error"}.get(
            service["active"], "No verificado")

    def integration_states(self, status, *, refresh=False):
        if refresh:
            self.native_observations.clear()
        observed = dict(self.native_observations)
        for name, config in self.providers.NATIVE.items():
            if name in observed:
                continue
            self.ui.progress("Comprobando " + name + "…")
            state = self.providers.native_detect(config)
            if state == "Instalado" and "verify" in config:
                if name == "Git":
                    identity = self.providers.git_identity(lambda args: self.providers.probe(args, cwd=self.root))
                    state = "Identidad configurada" if (self.providers.valid_git_name(identity[0]) and
                                                          self.providers.valid_git_email(identity[1])) else "Identidad pendiente"
                elif name == "Codex":
                    with self.providers.codex_environment(status.get("codex_home")):
                        if self.providers.probe(list(config["verify"]), cwd=self.root)[0] != 0:
                            state = "Sesión no verificada"
                        elif self.providers.codex_permissions_ready(self.root):
                            state = "Sesión verificada"
                        else:
                            state = "Sesión verificada; perfiles pendientes"
                else:
                    state = "Sesión verificada" if self.providers.probe(list(config["verify"]), cwd=self.root)[0] == 0 else "Sesión no verificada"
            observed[name] = state
            self.native_observations[name] = state
        observed.update({
            "Local Bridge": self.bridge_state(status),
            "Infisical": ("Configurado" if status.get("infisical", {}).get("reader_configured")
                          else "Desconectado" if status.get("infisical", {}).get("policy") else "Sin configurar"),
            "Resend": ("Configurado" if status.get("resend", {}).get("configured") else
                       "Desconectado" if status.get("resend", {}).get("disconnected") else "Sin configurar"),
            "Google Drive": ("Configurado" if status.get("drive", {}).get("configured")
                             and status.get("drive", {}).get("credential_present") else
                             "Desconectado" if status.get("drive", {}).get("configured") else
                             "Pendiente" if any(status.get("drive", {}).values()) else "Sin configurar"),
        })
        for name, key in (("Infisical", "infisical"), ("Resend", "resend"), ("Google Drive", "drive")):
            if status.get("unavailable") or status.get(key, {}).get("unverified"):
                observed[name] = "No verificado"
        return observed

    def environment(self, status):
        return [state_row("WSL2", "Disponible" if "wsl2" in platform.release().casefold() else "No verificado"),
                state_row("Systemd", "Disponible" if Path("/run/systemd/system").is_dir() else "No verificado"),
                state_row("Python", ".".join(map(str, sys.version_info[:3]))),
                state_row("prompt_toolkit", "Disponible"),
                state_row("Local Bridge", self.bridge_state(status)),
                state_row("HTTPS local", status.get("local_https", "No verificado" if status.get("unavailable") else "Pendiente" if status.get("revision") or status.get("prepared") else "Sin configurar")),
                self.browser_row(status),
                "Jobs activos: " + str(status.get("active_jobs", "no verificado"))]

    def browser_row(self, status):
        if status.get("unavailable"):
            return state_row("Acceso Browser", "No verificado")
        if status.get("consent", {}).get("browser"):
            observed = status.get("browser_connection")
            if observed:
                return "✓ Conexión remota comprobada · última verificación: " + observed
            return "✓ Acceso Browser autorizado · conexión remota no comprobada"
        return "● Acceso Browser pendiente" if status.get("prepared") else "● Acceso Browser sin configurar"

    def bridge_actions(self, status):
        state = self.bridge_state(status)
        if state == "Activo":
            return [("restart", "Reiniciar Local Bridge — Restablecer servicio y conexión"),
                    ("stop", "Detener Local Bridge — Desconectar acceso remoto")]
        if state == "Detenido":
            return [("start", "Iniciar Local Bridge — Iniciar servicio y túnel")]
        if state == "Error":
            return [("restart", "Reiniciar Local Bridge — Intentar restablecer servicio"),
                    ("diagnose-bridge", "Diagnosticar Local Bridge — Consultar estado")]
        if state == "En transición":
            return [("diagnose-bridge", "Consultar progreso del Bridge — Ver estado actual")]
        if state == "No verificado":
            return [("diagnose-bridge", "Diagnosticar Local Bridge — Consultar estado no confirmado")]
        return [("configure-bridge", "Configurar Local Bridge — Preparar acceso remoto")]

    def run(self):
        self.providers.activate_native_paths()
        self.ui.progress("Detectando herramientas instaladas…")
        status = self.status()
        try:
            configured = self.local.discover_projects(Path.cwd(), exclude=self.root)
        except self.local.ProjectError:
            configured = []
        first = not self.explicit and not status.get("prepared") and not status.get("unavailable") and not configured
        if first:
            choice = self.ui.menu("Bienvenido. Configuremos tu entorno.",
                [("setup", "Seleccionar herramientas — Configurar las integraciones necesarias"),
                 ("projects", "Buscar repositorios — Incorporar proyectos existentes"),
                 ("skip", "Omitir por ahora — Abrir el menú principal")], descriptions=self.environment(status))
            if choice == "setup":
                self.integrations(status)
            elif choice == "projects":
                self.add_projects()
            elif choice is None:
                return 0
        focus = None
        while True:
            status = self.status()
            action = self.ui.menu("Menú principal", [
                *self.bridge_actions(status),
                ("projects", "Proyectos — Agregar proyectos y administrar permisos"),
                ("integrations", "Integraciones — Instalar y conectar proveedores"),
                ("environment", "Entorno y diagnóstico — Comprobar funcionamiento"),
                ("jobs", "Job Monitor — Consultar ejecuciones y resultados"),
                ("update", "Actualización — Consultar e instalar versiones"),
                ("exit", "Salir — Cerrar la interfaz sin detener el servicio"),
            ], descriptions=[state_row("Local Bridge", self.bridge_state(status)), self.browser_row(status)], focus=focus)
            if action in (None, "exit"):
                return 0
            focus = action
            try:
                if action in {"start", "stop", "restart"}:
                    accepted = self.action({"start": "Iniciar", "stop": "Detener", "restart": "Reiniciar"}[action] + " Local Bridge",
                                ["service", action], ["Para iniciar o reiniciar, confirma que no hay otra instancia conectada al mismo túnel.",
                                "El servicio protege Jobs activos antes de detenerse.",
                                "El estado local no acredita conexión remota de Browser."])
                elif action == "complete-bridge":
                    self.complete_browser()
                elif action == "configure-bridge":
                    self.bridge_setup(status)
                elif action == "diagnose-bridge":
                    self.diagnostics()
                elif action == "projects":
                    self.projects()
                elif action == "integrations":
                    self.integrations(self.status())
                elif action == "environment":
                    self.diagnostics()
                elif action == "jobs":
                    self.monitor()
                elif self.update():
                    return 0
            except (OSError, ValueError, RuntimeError) as exc:
                message = str(exc) if isinstance(exc, (self.local.ProjectError, self.selector.InputError)) else "Operación bloqueada. Revisa los requisitos y vuelve a intentarlo."
                self.ui.show("Operación pendiente", [message])
            except (self.selector.Cancel, self.selector.Back, EOFError, KeyboardInterrupt):
                continue

    def integrations(self, status):
        catalog = self.providers.PROVIDERS
        focus = None
        while True:
            status = self.status()
            states = self.integration_states(status)
            options = [(key, f"{model['name']} · {states[model['states'][-1]]} — {model['purpose']}")
                       for key, model in catalog.items()]
            options += [("refresh", "Actualizar observaciones"), ("back", "Volver")]
            name = self.ui.menu("Integraciones", options, focus=focus)
            if name in (None, "back"):
                return
            focus = name
            if name == "refresh":
                self.integration_states(self.status(), refresh=True)
                continue
            try:
                if name == "git":
                    self.github_menu()
                elif name in self.providers.NATIVE:
                    verified = self.native_provider(name)
                    if name == "Codex" and verified:
                        if self.status().get("prepared"):
                            self.action("Entorno de Codex para el Bridge", ["codex-toolchain"], [
                                "Reutiliza la CLI local autenticada. Los proyectos requieren permisos propios."])
                        else:
                            self.ui.show("Codex", ["Sesión local verificada. Prepara Local Bridge para usar Jobs."])
                else:
                    self.bridge_provider(name, self.status())
                    if name == "Local Bridge" and not status.get("prepared"):
                        prepared = self.status()
                        if prepared.get("prepared"):
                            with self.providers.codex_environment(prepared.get("codex_home")):
                                if (self.providers.codex_session(self.root)
                                        and self.providers.native_setup("Codex", self.providers.NATIVE["Codex"],
                                            self.ui, root=self.root, reconnect=False)):
                                    self.action("Entorno de Codex para el Bridge", ["codex-toolchain"], [
                                        "Reutiliza la sesión local existente; no concede permisos de proyectos."])
                            self.native_observations.pop("Codex", None)
            except (OSError, ValueError, RuntimeError, EOFError, KeyboardInterrupt):
                self.ui.show(name, ["Operación interrumpida o bloqueada. Puedes volver a seleccionarla."])

    def provider_menu(self, name):
        model = self.providers.PROVIDERS[name]
        focus = None
        verified = False
        while True:
            status = self.status()
            if model.get("requires_bridge") and not status.get("prepared"):
                self.ui.show(model["name"], ["Prepara Local Bridge para usar esta integración."])
                return False
            states = self.integration_states(status)
            state = states[model["states"][-1]]
            configured = state in {"Sesión verificada", "Sesión verificada; perfiles pendientes", "Configurado", "Activo", "Detenido", "Error", "Instalado"}
            if name == "Local Bridge":
                configured = bool(status.get("prepared"))
            extra = list(model.get("extra", ()))
            if name == "Local Bridge":
                extra = [(key, label) for key, label in extra if configured and
                         (key != "complete" or not all(status.get("consent", {}).get(name, False)
                             for name in ("browser", "github", "admin", "diagnostics", "maintenance")))]
            options = ([extra.pop(0)] if extra and extra[0][0] == "complete" else [])
            options.append(("configure", "Editar configuración" if configured else "Configurar"))
            if state not in {"Ausente", "Incompatible"}:
                options.append(("verify", "Verificar conexión"))
            # Una sesión no verificada puede conservar credenciales locales.
            disconnectable = configured or (state == "Sesión no verificada" and
                                            (name == "git" or name in self.providers.NATIVE))
            if model["disconnect"] and disconnectable and (name != "Local Bridge" or state == "Activo"):
                options.append(("disconnect", "Desconectar"))
            options += extra + [("back", "Volver")]
            choice = self.ui.menu(model["name"], options,
                descriptions=[state_row(key, states[key]) for key in model["states"]], focus=focus)
            if choice in (None, "back"):
                return verified
            focus = choice
            try:
                result = getattr(self, model["handler"])(name, choice, status, configured)
                if choice in {"configure", "verify"}:
                    verified = bool(result)
                elif choice == "disconnect":
                    verified = False
            except (OSError, ValueError, RuntimeError, EOFError, KeyboardInterrupt):
                self.ui.show(model["name"], ["Operación interrumpida o bloqueada. Revisa la configuración."])
            finally:
                for key in model["states"]:
                    self.native_observations.pop(key, None)

    def native_provider(self, name):
        return self.provider_menu(name)

    def github_menu(self):
        return self.provider_menu("git")

    def bridge_provider(self, name, status):
        if name == "Local Bridge":
            return self.bridge_setup(status)
        return self.provider_menu(name)

    def native_operation(self, name, choice, status, configured):
        self.ui.clear()
        provider = self.providers.NATIVE[name]
        if name == "Codex":
            with self.providers.codex_environment(status.get("codex_home")):
                if choice == "configure":
                    reconnect = False
                    if configured:
                        session = self.ui.menu("Sesión Codex", [
                            ("keep", "Conservar sesión actual y configurar perfiles"),
                            ("reconnect", "Reconectar o cambiar cuenta"), ("back", "Volver")])
                        if session in (None, "back"):
                            return False
                        reconnect = session == "reconnect"
                    return self.providers.native_setup(name, provider, self.ui, root=self.root,
                                                       edit=configured, reconnect=reconnect)
                if choice == "verify":
                    return self.providers.native_verify(name, provider, self.ui, root=self.root)
                return self.providers.native_disconnect(name, provider, self.ui, root=self.root)
        if choice == "configure":
            return self.providers.native_setup(name, provider, self.ui, root=self.root, edit=configured)
        if choice == "verify":
            return self.providers.native_verify(name, provider, self.ui, root=self.root)
        return self.providers.native_disconnect(name, provider, self.ui, root=self.root)

    def github_operation(self, name, choice, status, configured):
        self.ui.clear()
        native = self.providers.NATIVE
        if choice == "configure":
            reconnect = not configured
            if configured:
                session = self.ui.menu("Sesión GitHub", [
                    ("keep", "Conservar sesión actual"), ("reconnect", "Reconectar o cambiar cuenta"),
                    ("back", "Volver")])
                if session in (None, "back"):
                    return False
                reconnect = session == "reconnect"
            if self.providers.native_setup("GitHub CLI", native["GitHub CLI"], self.ui,
                                           root=self.root, edit=configured, reconnect=reconnect):
                return self.providers.native_setup("Git", native["Git"], self.ui, root=self.root, edit=configured)
            return False
        if choice == "verify":
            connected = self.providers.native_verify("GitHub CLI", native["GitHub CLI"], self.ui, root=self.root)
            identity = self.providers.native_verify("Git", native["Git"], self.ui, root=self.root)
            return connected and identity
        return self.providers.native_disconnect("GitHub CLI", native["GitHub CLI"], self.ui, root=self.root)

    def infisical_operation(self, name, choice, status, configured):
        if choice == "configure":
            return self.action("Infisical · Universal Auth", ["infisical"], [
                "Client ID y Client Secret ocultos. Se valida la autenticación antes de guardar.",
                "Roles, vigencia y rotación se administran en Infisical. No se conceden permisos."])
        if choice == "disconnect":
            return self.disconnect_provider("Infisical", "infisical")
        observed = self.query("verify-infisical")
        ok = bool(observed and observed.get("authenticated"))
        self.ui.show(name, ["Autenticación verificada; el acceso depende del recurso." if ok else
                            "No se confirmó autenticación. Revisa región, organización e identidad."])
        return ok

    def resend_operation(self, name, choice, status, configured):
        if choice == "recipients":
            observed = self.query("resend-recipients")
            if observed is None:
                self.ui.show("Destinatarios autorizados", ["No se pudo consultar la configuración privada."])
                return False
            lines = ["Remitente y destinatarios son distintos. Ámbitos autorizados:"]
            for item in observed["recipients"]:
                lines.append(item["email"] + " — " + ", ".join(
                    "Mantenimiento" if scope == "installation" else scope for scope in item["scopes"]))
            if not observed["recipients"]:
                lines.append("No hay destinatarios autorizados.")
            if not observed["configured"]:
                lines.append("Resend no está conectado; no se realizan envíos.")
            self.ui.show("Destinatarios autorizados", lines)
            return True
        if choice == "disconnect":
            return self.disconnect_provider("Resend", "resend")
        if choice == "verify":
            self.ui.show(name, ["Configuración local válida; no se ha realizado un envío." if configured else
                                "Configuración local pendiente o inválida."])
            return configured
        return self.action("Configurar Resend", ["resend", "installation", choice], [
            "Remitente y API Key de envío se editan juntos.",
            "Ámbito de destinatarios: mantenimiento de esta instalación.",
            "Guardado no prueba envío. No se modifican permisos en Resend."])

    def disconnect_provider(self, title, provider):
        return self.action("Desconectar " + title, ["disconnect-provider", provider], [
            "Retira la credencial de acceso local, conserva recursos, permisos y demás configuración.",
            "Detén Local Bridge y reconcilia sus Jobs antes de desconectar.",
            "La revocación de credenciales en el proveedor se administra por separado."])

    def drive_operation(self, name, choice, status, configured):
        if choice == "disconnect":
            return self.disconnect_provider("Google Drive", "drive")
        if choice == "verify":
            observed = self.query("verify-drive")
            self.ui.show(name, ["✓ Cuenta y carpeta privada verificadas." if observed else
                                "× No se confirmó la carpeta privada. Revisa sesión y permisos."])
            return bool(observed)
        state = status.get("drive", {})
        args = ["--root", str(self.instance)]
        if state.get("credential_present"):
            choice = self.ui.menu("Cliente OAuth", [("reuse", "Reutilizar cliente guardado"),
                ("replace", "Usar JSON Desktop"), ("back", "Volver")])
            if choice in (None, "back"):
                return False
            args.append("--edit")
        else:
            choice = "replace"
            if state.get("configured"):
                args.append("--edit")
        if not self.ui.confirm("Configurar Google Drive", [
                "OAuth drive.file. La cuenta y carpeta existentes se verifican antes de reemplazar credenciales.",
                "Si importas un JSON, se restringen sus permisos a 0600 antes de leerlo.",
                "No se elimina ni comparte ninguna carpeta."]):
            return False
        python = self.providers.bridge_runtime(self.root)
        if not python:
            self.ui.show(name, ["Bridge revisado ausente."])
            return False
        directory = self.providers.drive_import_directory() if choice == "replace" else None
        while True:
            selected_args = list(args)
            if directory is not None:
                if not self.ui.guide("Cliente OAuth de Google Drive", [
                        "Google Cloud Console: habilita Google Drive API.",
                        "Google Auth Platform → Clients: descarga un cliente Desktop app.",
                        "Copia el JSON de forma privada en " + str(directory),
                        "La carpeta es privada; no necesitas chmod, automount ni interop.",
                        "No pegues credenciales en el chat. Se usará OAuth drive.file."]):
                    return False
                candidates = self.providers.drive_import_candidates(directory)
                if not candidates:
                    self.ui.show(name, ["No se encontró un archivo JSON. Copia el cliente Desktop y reintenta."])
                    continue
                path = candidates[0] if len(candidates) == 1 else self.ui.menu(
                    "Seleccionar cliente Desktop", [(p, p.name) for p in candidates] + [("back", "Volver")])
                if path in (None, "back"):
                    return False
                selected_args.extend(["--client-json", str(path), "--import-client"])
            self.ui.clear()
            rc = self.providers.execute([str(python), "-I", "-m", "project_os_bridge.drive_enroll", *selected_args])
            result = getattr(self.ui, "command_result", self.ui.show)
            if rc == 3 and directory is not None:
                result(name, ["JSON rechazado antes de OAuth. Corrige o reemplaza el archivo y vuelve a seleccionar."])
                continue
            if rc:
                result(name, ["Enrolamiento pendiente. Conserva la configuración anterior.",
                              "Retoma solo la misma operación después de comprobar sus efectos."])
                return False
            result(name, ["Cuenta y carpeta privada verificadas."])
            return True

    def bridge_setup(self, status):
        if not status.get("prepared") and not status.get("unavailable"):
            self.prepare_bridge(status)
            return
        return self.provider_menu("Local Bridge")

    def bridge_operation(self, name, choice, status, configured):
        if choice == "complete":
            return self.complete_browser()
        if choice == "consent":
            return self.consents(status)
        if choice == "verify":
            return self.diagnostics()
        if choice == "disconnect":
            return self.action("Desconectar Local Bridge", ["service", "stop"], [
                "Detiene el servicio y túnel; protege Jobs activos y conserva la configuración.",
                "Revoca el acceso Browser desde Permisos de instalación si quieres retirar su autorización."])
        if not configured:
            return self.prepare_bridge(status)
        if status["service"]["active"] not in {"inactive", "failed"}:
            self.ui.show("Editar Local Bridge", ["Detén el servicio desde el menú principal antes de editar."])
            return False
        return self.action("Editar Local Bridge", ["bridge-edit"], [
            "Edita WorkOS, túnel, clave runtime y TLS local; no inicia el servicio.",
            "Si cambia la identidad o el túnel, revoca primero los permisos de instalación.",
            "Si cambia el sujeto o emisor, desvincula también proyectos y revoca sus permisos.",
            "La configuración local no prueba conectividad remota."])

    def complete_browser(self, *, initial=False, start=False):
        current = self.status()
        if not current.get("prepared"):
            return False
        accepted = self.consents(current, initial=initial, start=start)
        if accepted:
            self.ui.show("Local Bridge", [self.browser_row(self.status())])
        return accepted

    def prepare_bridge(self, status):
        python = self.providers.bridge_runtime(self.root)
        if python is None:
            venv = self.root / "local-bridge/.venv"
            if os.path.lexists(venv):
                self.ui.show("Local Bridge", ["El entorno existente no coincide con la instalación revisada.",
                                             "Conserva el entorno y usa la recuperación de WSL-VALIDATION.md."])
                return
            sha = self.providers.installed_revision(self.root)
            if not sha:
                self.ui.show("Local Bridge", ["No se pudo verificar la versión instalada. Revisa Actualización y el checkout central."])
                return
            self.ui.progress("Verificando revisión y evidencia CI…")
            self.local.verify_canonical(self.root, sha)
            wheel = self.local.bootstrap_wheel(sha)
        if not self.ui.confirm("Configurar Local Bridge", [
                "Instalar solo runtime y cliente del túnel faltantes, desde CI integrado y fuentes oficiales verificadas.",
                "Crear o reutilizar la instancia privada y preparar HTTPS; no iniciar servicio ni conceder permisos.",
                "Necesitarás el dominio AuthKit, URL MCP, ID de usuario y clave runtime del túnel.",
                "Puedes cancelar y retomar los pasos ya guardados."]):
            return
        if python is None:
            self.ui.progress("Instalando runtime verificado…")
            if self.providers.execute(["bash", str(self.root / "local-bridge/scripts/install.sh"), sha, wheel]):
                self.ui.show("Local Bridge", ["Instalación inconclusa. Conserva el entorno parcial para inspección."])
                return
            python = self.providers.bridge_runtime(self.root)
        if not python:
            self.ui.show("Local Bridge", ["No se verificó el runtime instalado."])
            return
        args = [str(python), "-I", "-m", "project_os_bridge.setup_instance", "--root", str(self.instance)]
        if not os.path.lexists(self.instance):
            if self.providers.execute(args + ["--guided"]):
                self.ui.show("Configuración pendiente", ["No se guardó una instancia válida. Revisa los campos o retoma la configuración."])
                return
        current = self.status()
        if current.get("unavailable"):
            self.ui.show("Configuración pendiente", ["La instancia existente no se puede verificar. Conserva sus archivos y consulta Diagnóstico."])
            return
        if not current.get("prepared"):
            self.ui.progress("Verificando cliente del túnel…")
            tunnel = self.providers.ensure_tunnel(self.ui)
            if not tunnel:
                return
            self.ui.progress("Preparando HTTPS y túnel privado…")
            if self.providers.execute([*args, "--prepare-service", "--guided", "--tunnel-client", str(tunnel)]):
                self.ui.show("Configuración pendiente", ["No se completó HTTPS y túnel. La instancia privada se conserva.",
                                                       "Retoma la configuración; si hay preparación parcial, consulta WSL-VALIDATION.md."])
                return
        current = self.status()
        if not current.get("prepared"):
            self.ui.show("Configuración pendiente", ["No se confirmó la preparación del servicio. Consulta Diagnóstico."])
            return
        if current["service"]["active"] in {"active", "inactive"}:
            self.complete_browser(initial=not status.get("prepared"), start=current["service"]["active"] == "inactive")
        else:
            self.ui.show("Local Bridge preparado", ["Consulta el estado del servicio antes de completar los permisos."])

    def consents(self, status, *, initial=False, start=False):
        capabilities = {
            "browser": "Acceso Browser al sujeto WorkOS configurado",
            "github": "Lectura GitHub de los repositorios registrados",
            "admin": "Administración WSL acotada · diagnóstico y enrolamiento Infisical con grants vigentes",
            "diagnostics": "Diagnóstico del host",
            "maintenance": "Mantenimiento remoto explícito · afecta la instalación",
        }
        if not status.get("prepared"):
            self.ui.show("Autoridad de instalación", ["Prepara primero la instancia HTTPS supervisada."])
            return False
        observed = {key for key in capabilities if status["consent"].get(key)}
        selected = self.ui.menu("Autoridad de instalación", list(capabilities.items()), multiple=True,
            selected=set(capabilities) if initial else observed, descriptions=[
                "Selecciona las capacidades de instalación. Puedes desmarcar cualquiera.",
                "La escritura requiere además la autorización normal de la superficie.",
                "Los grants del proyecto y los permisos del proveedor limitan cada operación."])
        if selected is None:
            return False
        selected = set(selected)
        if selected == observed and not start:
            return True
        return self.action("Aplicar permisos de instalación", ["installation-set",
            "--selected", *sorted(selected), "--expected", *sorted(observed), *(["--start"] if start else [])],
            ["Autorizar: " + (", ".join(capabilities[key] for key in capabilities if key in selected - observed) or "ninguna"),
             "Revocar: " + (", ".join(capabilities[key] for key in capabilities if key in observed - selected) or "ninguna"),
             "Iniciar servicio y túnel exclusivo: " + ("sí" if start else "no"),
             "Verifica que no haya otra instancia conectada al túnel antes de iniciar.",
             "Cada capacidad conserva sus controles TLS, identidad y permisos; no se conceden accesos upstream."])

    def diagnostics(self):
        while True:
            status = self.status()
            rows = self.environment(status)
            rows.append("Proyectos registrados: " + str(len(status.get("projects", {}))))
            rows.append("Conexión remota: comprobar health autenticado desde ChatGPT.")
            if status.get("prepared"):
                rows.append("Permisos de instalación autorizados: " +
                            str(sum(bool(v) for v in status.get("consent", {}).values())))
            choice = self.ui.menu("Entorno y diagnóstico", [
                ("refresh", "Actualizar diagnóstico — Actualizar observaciones"),
                ("details", "Consultar detalles técnicos — Ver estados de proveedores"),
                ("instance", "Recuperación avanzada — Seleccionar una instancia existente"),
                ("back", "Volver")], descriptions=rows)
            if choice in (None, "back"):
                return
            if choice == "refresh":
                self.integration_states(self.status(), refresh=True)
                self.ui.show("Diagnóstico", ["Observaciones actualizadas."])
            elif choice == "details":
                states = self.integration_states(status)
                self.ui.show("Detalles técnicos", [state_row(name, state) for name, state in states.items()
                                                     if name != "Local Bridge"])
            elif choice == "instance":
                value = self.ui.entry("Ruta de instancia privada existente (solo recuperación)", paths=True)
                if value:
                    previous = self.instance
                    candidate = self.local.path(value)
                    if not candidate.is_dir():
                        self.ui.show("Recuperación", ["La instancia no existe; se conserva la selección actual."])
                        continue
                    self.instance = candidate
                    observed = self.status()
                    if not observed.get("prepared") and not observed.get("revision"):
                        self.instance = previous
                        self.ui.show("Recuperación", ["No se pudo verificar esa instancia; se conserva la selección anterior."])
                    else:
                        self.ui.show("Recuperación", ["Instancia existente seleccionada para esta sesión; no se modifica su estado."])

    def update(self):
        while True:
            status = self.status()
            revision = status.get("revision") or self.providers.installed_revision(self.root) or "no verificado"
            choice = self.ui.menu("Actualización", [
                ("search", "Buscar actualizaciones — Consultar la revisión central disponible"),
                ("back", "Volver — Regresar al menú principal")],
                descriptions=["Runtime instalado: " + revision, "Dependencia TUI: disponible"])
            if choice != "search":
                return False
            if self.search_update(status, revision):
                return True

    def search_update(self, status, revision):
        self.ui.progress("Consultando main canónico…")
        current = revision if re.fullmatch(r"[0-9a-f]{40}", revision) else self.providers.installed_revision(self.root)
        try:
            target = self.local.canonical_json("git/ref/heads/main").get("object", {}).get("sha", "")
        except (self.local.ProjectError, AttributeError):
            self.ui.show("Actualización pendiente", ["No se pudo consultar main canónico. Revisa el acceso a GitHub y vuelve a buscar."])
            return False
        if not current or not isinstance(target, str) or not re.fullmatch(r"[0-9a-f]{40}", target):
            self.ui.show("Actualización", ["No se confirmó la revisión local o remota."])
            return False
        if current == target:
            self.ui.show("Actualización", ["La revisión instalada coincide con main."])
            return False
        try:
            wheel = self.local.bootstrap_wheel(target)
        except self.local.ProjectError:
            self.ui.show("Actualización pendiente", ["Main: " + target, "La evidencia de CI o el receipt no están disponibles. No se instalará."])
            return False
        self.ui.show("Actualización disponible", ["Instalada: " + current, "Disponible: " + target, "CI integrado y recibo verificados."])
        if status.get("prepared") or status.get("unavailable") or (self.root / "local-bridge/.venv").exists():
            if self.bridge_state(status) != "Activo":
                self.ui.show("Actualización", ["La consulta está completa. Inicia el Bridge solo si deseas aplicar la actualización."])
                return False
            preview = self.query("update-info")
            if not preview:
                self.ui.show("Actualización", ["No se confirmó la evidencia autenticada. Revisa la sesión HTTPS en Git y GitHub; no se aplicó la actualización."])
                return False
            if preview["state"] == "current":
                self.ui.show("Actualización", ["La revisión instalada coincide con main."])
                return False
            if preview["state"] != "available":
                self.ui.show("Actualización", ["La versión o el mantenimiento no están disponibles. Revisa el estado antes de continuar."])
                return False
            if (preview.get("expected_sha"), preview.get("target_sha"), preview.get("wheel_sha256")) != (current, target, wheel):
                self.ui.show("Actualización", ["La versión o evidencia cambió durante la consulta. Busca actualizaciones nuevamente."])
                return False
            accepted = self.action("Instalar versión verificada",
                                   ["update-apply", preview["expected_sha"], preview["target_sha"],
                                    preview["wheel_sha256"], str(preview["ci_run_id"])],
                                   ["Versión actual: " + preview["expected_sha"],
                                    "Versión nueva: " + preview["target_sha"],
                                    "CI verificado: " + str(preview["ci_run_id"]),
                                    "Actualiza metodología, launcher, TUI y Bridge. Puede interrumpir la conexión.",
                                    "Se utiliza el mantenimiento durable existente, sin modificar permisos."])
            if accepted:
                self.ui.show("Actualización", ["Solicitud registrada. Cierra la TUI durante la actualización.",
                             "Al volver, verifica estado y versión; ACCEPTED no significa instalación completada."])
            return accepted
        if self.ui.confirm("Actualizar metodología y TUI", ["Versión verificada: " + target, "Prepara el launcher.",
                           "Todavía no hay runtime Bridge instalado."]):
            if self.providers.execute(["sh", str(self.root / "install.sh"), target]):
                self.ui.show("Actualización", ["El instalador no confirmó la actualización."])
            else:
                self.ui.show("Actualización", ["Abre de nuevo project-os-v3 para cargar la revisión instalada."])
                return True
        return False

    def project_candidates(self, status):
        if self.explicit:
            location = self.local.path(self.explicit)
            if not location.is_dir():
                raise self.local.ProjectError("La ruta explícita no está disponible.")
            return [location]
        here = Path.cwd()
        candidates = [root for root, _ in self.local.discover_projects(here, exclude=self.root)]
        current = self.local.git_root(here)
        if current and current != self.root and current not in candidates:
            candidates.insert(0, current)
        for entry in status.get("projects", {}).values():
            self.known.add(Path(entry["config"]).parent.parent)
        return list(dict.fromkeys([*candidates, *sorted(self.known)]))

    def project_label(self, root, status):
        if not root.is_dir():
            return root.name + " · ruta no disponible"
        if self.local.git_root(root) != root:
            cfg = self.selector.project_preferences(root) or {}
            return (cfg.get("name") or root.name) + " · workspace"
        repo, adopted, tech = self.local.checkout_details(root)
        registered = any(Path(entry["config"]).parent.parent == root
                         for entry in status.get("projects", {}).values())
        return " · ".join([repo or root.name, "adoptado" if adopted else "nuevo",
                           "registrado" if registered else "sin registro", ", ".join(tech)]).rstrip(" ·")

    def projects(self):
        focus = None
        while True:
            status = self.status()
            candidates = self.project_candidates(status)
            options = [(path, self.project_label(path, status)) for path in candidates if path != self.root]
            rows = ["Instalación central administrada por Actualización; no se registra como proyecto normal."]
            if not options:
                rows.append("Todavía no tienes proyectos incorporados.")
            options = [("add", "Añadir carpeta o repositorio — Buscar proyectos Git")] + options + [("back", "Volver")]
            choice = self.ui.menu("Proyectos", options, descriptions=rows, focus=focus)
            if choice in (None, "back"):
                return
            focus = choice
            if choice == "add":
                self.add_projects()
            elif isinstance(choice, Path):
                if not choice.is_dir():
                    self.ui.show("Ruta no disponible", ["Selecciona la ruta correcta desde Añadir carpeta. Se conserva la identidad registrada."])
                else:
                    self.project_menu(choice)

    def add_projects(self):
        found = set()
        while True:
            choice = self.ui.menu("Descubrir repositorios Git", [
                ("folder", "Seleccionar carpeta de trabajo — Buscar checkouts en esta carpeta"),
                ("select", "Ver y seleccionar repositorios — Elegir qué proyectos incorporar"),
                ("back", "Omitir o volver — Cancelar el descubrimiento")],
                descriptions=[f"{len(found)} repositorios detectados hasta ahora."])
            if choice in (None, "back"):
                return
            if choice == "select":
                if not found:
                    self.ui.show("Sin repositorios", ["No hay repositorios seleccionables. Elige otra carpeta; la instalación central se administra en Actualización."])
                    continue
                status = self.status()
                choices = self.ui.menu("Seleccionar checkouts", [(path, self.project_label(path, status))
                                       for path in sorted(found)], multiple=True)
                if choices is None:
                    continue
                if not choices:
                    self.ui.show("Selección vacía", ["No se incorporó ningún repositorio. Puedes volver a buscar."])
                    continue
                known = [(path, self.local.github_origin(path)) for path in choices]
                names = [repo.casefold() for _, repo in known if repo]
                if len(names) != len(set(names)):
                    self.ui.show("Repositorios ambiguos", ["Encontré varios checkouts del mismo remoto. Selecciona uno por identidad."])
                    continue
                self.known.update(choices)
                break
            value = self.ui.entry("Carpeta de trabajo o checkout", paths=True, default=str(Path.cwd()))
            if not value:
                continue
            self.ui.progress("Buscando repositorios en la carpeta seleccionada…")
            try:
                paths, truncated = self.local.discover_checkouts(value, exclude=self.root)
            except self.local.ProjectError as exc:
                self.ui.show("Carpeta no disponible", [str(exc)])
                continue
            found.update(paths)
            if not paths:
                self.ui.show("Sin repositorios", ["No se detectaron checkouts seleccionables. La instalación central se excluye deliberadamente."])
            if truncated:
                self.ui.show("Búsqueda acotada", ["Para encontrar más repositorios, elige una subcarpeta más específica."])
        for path, repo in known:
            if repo:
                self.enroll(path)
            elif repo is None and self.ui.confirm("Abrir " + path.name, [
                    "Checkout local sin origin GitHub verificable. El enrolamiento remoto requiere un origin verificable."]):
                self.project_menu(path)
        if len(known) > 1 and all(repo for _, repo in known):
            if self.ui.confirm("Agrupar en un workspace lógico", ["Elige una carpeta contenedora distinta de los checkouts."]):
                value = self.ui.entry("Carpeta del workspace", paths=True)
                if value:
                    folder = self.local.path(value)
                    if not folder.is_dir() or self.local.git_root(folder) is not None:
                        raise self.local.ProjectError("Selecciona un directorio existente fuera de los checkouts.")
                    self.local.save_workspace(folder, known)
                    self.known.add(folder)
                    self.project_menu(folder)

    def project_menu(self, root):
        host = self.local.git_root(root)
        if host and host != root and not self.selector.project_preferences(root):
            root = host
            host = root
        while True:
            choices = []
            config = self.selector.project_preferences(root)
            if host == root:
                status = self.status()
                aliases = [alias for alias, entry in status.get("projects", {}).items()
                           if Path(entry["config"]).parent.parent == root]
                if len(aliases) == 1:
                    self.project_capabilities(aliases[0])
                    return
                choices.append(("enroll", "Incorporar proyecto — Verificar identidad y configurar permisos"))
            elif config:
                choices += [(repo, "Abrir checkout · " + repo) for repo in config.get("checkouts", {})]
            choices.append(("back", "Volver"))
            choice = self.ui.menu("Proyecto " + root.name, choices)
            if choice in ("back", None):
                return
            if choice == "enroll":
                self.enroll(root)
            else:
                checkout = self.local.path(config["checkouts"][choice])
                if not checkout.is_dir() or self.local.git_root(checkout) != checkout or (self.local.github_origin(checkout) or "").casefold() != choice.casefold():
                    self.ui.show("Checkout no verificado", ["Conserva la asociación y comprueba la ruta y el remoto."])
                else:
                    self.project_menu(checkout)

    def adopt(self, root):
        self.selector.choose_sources()
        revision = self.selector.SOURCE_VERSION
        if not revision:
            self.ui.show("Adopción", ["Falta una revisión central verificable."])
            return False
        if not self.local.adopt_checkout(root, self.root, revision, preview=True):
            return True
        if self.ui.confirm("Preparar adopción local", [revision, "Conserva reglas y prepara un diff de AGENTS.md y .gitignore."]):
            self.ui.progress("Comprobando objetos Git y referencia canónica…")
            changed = self.local.adopt_checkout(root, self.root, revision)
            self.ui.show("Adopción local", [("Revisa el diff de " + ", ".join(changed)) if changed
                         else "El bootstrap y la exclusión están presentes.", "SHA de metodología: " + revision])
            return True
        return False

    def enroll(self, root):
        status = self.status()
        repository = self.local.github_origin(root)
        if not status.get("prepared") or not repository:
            self.ui.show("Enrolar repositorio", ["Se requiere instancia Bridge preparada y un origin GitHub inequívoco."])
            return
        entries = status["projects"]
        aliases = [name for name, entry in entries.items() if Path(entry["config"]).parent.parent == root]
        if len(aliases) > 1:
            self.ui.show("Registro ambiguo", ["Hay varios alias asociados al checkout. Revisa antes de cambiar permisos."])
            return
        if aliases:
            self.project_capabilities(aliases[0])
            return
        ident = self.query("identity", repository)
        if type(ident) is not int or ident <= 0:
            self.ui.show("Identidad pendiente", ["Verifica el acceso al repositorio con la sesión HTTPS de GitHub CLI.",
                "Consulta Integraciones → Git y GitHub. No se requiere otra credencial."])
            return
        conflicts = [name for name, entry in entries.items() if entry["repository_id"] == ident]
        if conflicts:
            self.ui.show("Identidad ya registrada", ["La identidad corresponde a otro checkout. Conserva el registro hasta revocarlo explícitamente."])
            return
        if not self.adopt(root):
            return
        config = self.local.read_config(root) or {}
        existing = config.get("github_context")
        if existing and (existing["repository"].casefold() != repository.casefold() or existing["repository_id"] != ident):
            self.ui.show("Binding local inconsistente", ["La identidad guardada no coincide. Selecciona el checkout original."])
            return
        alias = existing["project"] if existing else repository.split("/", 1)[1]
        if not self.valid_alias(alias, entries):
            alias = self.ui.entry("Alias único para " + repository)
            if not self.valid_alias(alias, entries):
                self.ui.show("Alias no disponible", ["Elige un alias válido y único para esta identidad."])
                return
        self.choose_grants(alias, {"grants": [], "resend_scopes": 0},
                           initial=(root, repository, status, ident))

    @staticmethod
    def valid_alias(alias, entries):
        return (re.fullmatch(r"[A-Za-z0-9_-]{1,80}", alias)
                and alias.casefold() not in {"installation", *(name.casefold() for name in entries)})

    def project_capabilities(self, alias):
        while True:
            entry = self.status().get("projects", {}).get(alias)
            if entry is None:
                return
            verified = self.query("verify-project", alias)
            choice = self.ui.menu("Proyecto: " + alias, [
                ("permissions", "Administrar permisos — Consultar y modificar capacidades"),
                *([("infisical", "Infisical — Preparar o verificar un entorno")]
                  if set(entry["grants"]) & {"infisical_create", "infisical_enroll"} else []),
                ("unregister", "Desvincular proyecto — Retirar acceso de agentes"),
                ("back", "Volver")], descriptions=[
                    "✓ Identidad verificada" if verified and verified.get("identity") else "● Identidad no verificada",
                    "Permisos guardados: " + str(len(entry["grants"])) if entry.get("grants_readable", True)
                    else "× Permisos no verificables",
                    "La disponibilidad efectiva se comprueba desde Browser."])
            if choice in (None, "back"):
                return
            if choice == "unregister":
                if self.action("Desvincular " + alias, ["unregister", alias], [
                    "Revoca acceso de agentes; conserva archivos, firmas, credenciales e historial."]):
                    return
            elif verified and verified.get("identity") and entry.get("grants_readable", True):
                if choice == "infisical":
                    self.infisical_project(alias, entry)
                else:
                    self.choose_grants(alias, entry)
            else:
                self.ui.show("Permisos", ["Verifica identidad y configuración antes de cambiar permisos."])

    def choose_grants(self, alias, entry, *, initial=None):
        capabilities = self.query("capabilities")
        if not isinstance(capabilities, dict):
            self.ui.show("Permisos", ["Catálogo no verificable."])
            return
        labels = {"prepare": "Contexto del repositorio", "git-read": "Consultar estado Git",
                  "git-fetch": "Actualizar referencias Git", "dirty": "Leer cambios locales",
                  "changes": "Modificar código local", "infisical-enroll": "Vincular variables Infisical",
                  "infisical-create": "Preparar proyecto Infisical", "infisical-read": "Consultar metadata Infisical",
                  "infisical-write": "Modificar valores públicos Infisical", "drive-delivery": "Entrega privada QA",
                  "codex-implement": "Codex · implementación local"}
        granted = set(entry["grants"])
        complete = {key for key, ops in capabilities.items() if set(ops) <= granted}
        # Show existing sensitive operations even when prerequisites are missing.
        shared = {"workspace_prepare", "workspace_materialize", "workspace_context", "workspace_execute"}
        partial = {key for key, ops in capabilities.items()
                   if key not in complete and (set(ops) - shared) & granted}
        if "workspace_context" in granted and "prepare" not in complete and "prepare" in capabilities:
            partial.add("prepare")
        active = complete | partial
        if entry["resend_scopes"]:
            active.add("notifications")
        purposes = {"prepare": "Leer contexto y preparar el checkout", "git-read": "Consultar rama y estado local",
                    "git-fetch": "Descargar referencias remotas", "dirty": "Consultar cambios sin commit",
                    "changes": "Aplicar cambios tipados autorizados", "infisical-enroll": "Enrolar y usar secretos sin exponerlos",
                    "infisical-create": "Autorizar reserva dev/QA", "infisical-read": "Consultar carpetas y metadata",
                    "infisical-write": "Autorizar escritura de valores públicos", "drive-delivery": "Entregar APK al propietario",
                    "codex-implement": "Delegar cambios al agente local"}
        profiles = {"flutter-analyze": "Testing · Flutter analyze", "flutter-test": "Testing · Flutter test",
                    "expo-typecheck": "Testing · Expo typecheck", "expo-test": "Testing · Expo test",
                    "flutter-apk-debug": "Compilar APK debug Flutter", "expo-apk-debug": "Compilar APK debug Expo",
                    "flutter-apk-qa": "Compilación QA · Flutter", "expo-apk-qa": "Compilación QA · Expo"}
        available = set(capabilities) | {"notifications"}
        unavailable = []
        if initial:
            root, repository, _, ident = initial
            proposed = self.query("eligible-project", str(root), alias, repository, str(ident))
            if (not isinstance(proposed, list) or not all(isinstance(key, str) for key in proposed)
                    or not set(proposed) <= available):
                self.ui.show("Permisos", ["No se verificaron las capacidades aplicables. Conserva el proyecto sin registrar."])
                return
            available = set(proposed)
            unavailable = sorted((set(capabilities) | {"notifications"}) - available)
        options = [(key, labels.get(key, profiles.get(key, key)) +
                    (" · parcial" if key in partial else "") + " — " +
                    purposes.get(key, "Ejecutar este perfil registrado sobre el proyecto"))
                   for key in capabilities if key in available]
        options.extend(("complete:" + key, "Completar explícitamente · " + labels.get(key, profiles.get(key, key))) for key in sorted(partial))
        if "notifications" in available:
            options.append(("notifications", "Notificaciones — Recibir resultados internos de Jobs (" +
                            str(entry["resend_scopes"]) + " destinatarios autorizados)"))
        selected = self.ui.menu("Permisos de " + alias, options, multiple=True,
                                selected=available if initial else active,
                                descriptions=["Espacio marca; Enter revisa los cambios. Las capacidades parciales se pueden retirar o completar.",
                                              "Las dependencias compartidas se conservan cuando otra capacidad las necesita.",
                                              "No se modifican permisos de otros proyectos.",
                                              *(["No aplicables o requisitos pendientes: " + ", ".join(unavailable)] if unavailable else [])])
        if selected is None:
            return
        selected = set(selected)
        if initial:
            root, repository, _, ident = initial
            if self.action("Registrar y autorizar " + repository,
                           ["register", str(root / ".project-os/config.json"), "--alias", alias,
                            "--repository", repository, "--repository-id", str(ident), "--groups",
                            *sorted(selected - {"notifications"}), *(["--notifications"] if "notifications" in selected else [])],
                           [repository + " → " + alias, "Verifica ID y vincula este repositorio.",
                            "Autorizar: " + (", ".join(labels.get(k, profiles.get(k, k)) for k in sorted(selected)) or "ninguna capacidad adicional"),
                            "Los requisitos no verificados quedan pendientes; no se conceden permisos externos."]):
                self.project_capabilities(alias)
            return
        explicit_complete = {key for key in partial if "complete:" + key in selected and key in selected}
        selected &= set(capabilities) | {"notifications"}
        remove = sorted((active - selected) - {"notifications"})
        add = sorted(((selected - active) | explicit_complete) - {"notifications"})
        retained = sorted((active & selected) - {"notifications"})
        notifications = ("enable" if "notifications" in selected else "revoke") if (
            ("notifications" in active) != ("notifications" in selected)) else "keep"
        if not (remove or add or notifications != "keep"):
            return
        self.action("Aplicar cambios de permisos", ["project-edit", alias,
            "--add", *add, "--remove", *remove, "--retain", *retained,
            "--expected", *sorted(granted), "--notifications", notifications,
            "--expected-count", str(entry["resend_scopes"])],
            ["Autorizar o completar: " + (", ".join(add) or "ninguna"),
             "Retirar: " + (", ".join(remove) or "ninguna"),
             "Conservar: " + (", ".join(retained) or "ninguna"),
             "Notificaciones: " + notifications,
             "Los requisitos no verificados permanecen pendientes."])

    def infisical_project(self, alias, entry):
        operations = [("back", "Volver")]
        if "infisical_enroll" in entry["grants"]:
            operations.insert(0, ("enroll", "Verificar reserva y activar binding"))
        if "infisical_create" in entry["grants"]:
            operations.insert(0, ("create", "Preparar reserva dev/QA y carpetas seleccionadas"))
        mode = self.ui.menu("Infisical · " + alias, operations, descriptions=[
            "Autoriza primero los perfiles y permisos de Infisical que requiere este repositorio.",
            "La identidad lectora requiere acceso efectivo a la reserva antes de activarla."
        ])
        if mode in ("create", "enroll"):
            environments = ("dev", "staging") if mode == "create" else ("dev", "staging", "prod")
            environment = self.ui.menu("Entorno de esta operación", [(env, env) for env in environments] + [("back", "Volver")],
                                       descriptions=["El proyecto conserva un registro único. Solo se verifican permisos efectivos."])
            if environment not in environments:
                return
            self.action("Infisical · " + mode, ["infisical-project", alias, mode, "--environment", environment], [
                "Entorno: " + environment,
                "Destino derivado de la identidad GitHub verificada de " + alias,
                "Reutiliza la reserva, carpetas, política e identidades existentes.",
                "Si el proveedor deniega acceso, revisa la membresía en Infisical."
            ])

    @staticmethod
    def evidence(value):
        if not isinstance(value, dict):
            return []
        lines = []
        for name, item in value.items():
            if isinstance(item, list):
                lines.extend(name + "  " + (" · ".join(str(v) for v in row.values()) if isinstance(row, dict) else str(row))
                             for row in item)
            else:
                lines.append(name + "  " + str(item))
        return lines

    def monitor(self):
        options = {name: None for name in ("project", "resource", "state", "since")}
        cursor = None
        while True:
            args = [part for key, value in options.items() if value for part in ("--" + key, value)]
            if cursor:
                args += ["--cursor", cursor]
            status = self.status()
            if not status.get("prepared"):
                self.ui.show("Job Monitor", ["Prepara Local Bridge para consultar su base de Jobs."])
                return
            result = self.query("jobs", *args)
            if result is None:
                self.ui.show("Job Monitor", ["No se pudo leer la evidencia autorizada.",
                             "Verifica la instancia privada, la base de Jobs y los permisos del recurso. Una denegación no equivale a una lista vacía."])
                return
            rows = [(job["id"], f'{job["state"]:<12} '
                     + (f'{job["elapsed_seconds"]:>5}s' if job["elapsed_seconds"] is not None else "     —")
                     + f'  {job["project"] or job["resource"]}  {job["operation"]}') for job in result["jobs"]]
            controls = [("refresh", "Actualizar — Consultar estados recientes"),
                        ("filter", "Filtros — Acotar la lista de Jobs"), ("back", "Volver — Regresar al menú principal")]
            if result.get("next_cursor"):
                controls.insert(0, ("next", "Página siguiente — Consultar más Jobs"))
            selection = self.ui.menu("Job Monitor · solo lectura", rows + controls,
                                     descriptions=["Duración desde la creación, incluida la espera.",
                                                   "Mantenimiento: orden por última actualización; duración no registrada.",
                                                   "Filtros: " + (", ".join(str(v) for v in options.values() if v) or "todos"),
                                                   f"{len(rows)} Jobs autorizados en esta página. Los recursos sin permiso no se muestran."])
            if selection in ("back", None):
                return
            if selection == "next":
                cursor = result["next_cursor"]
            elif selection == "refresh":
                cursor = None
            elif selection == "filter":
                options = self.monitor_filters(options)
                cursor = None
            else:
                evidence = self.query("jobs", "--job", selection)
                lines = self.evidence(evidence) if evidence else ["Evidencia no disponible o acceso revocado."]
                self.ui.show("Evidencia de Job", lines)

    def monitor_filters(self, options):
        statuses = ["QUEUED", "RUNNING", "SUCCEEDED", "FAILED", "BLOCKED", "INTERRUPTED", "CANCELLED",
                    "ACCEPTED", "LOCAL_RECOVERY_REQUIRED"]
        while True:
            field = self.ui.menu("Filtros de Jobs", [
                ("project", "Proyecto — Elegir repositorio"),
                ("resource", "Recurso — Elegir ámbito de ejecución"),
                ("state", "Estado — Elegir resultado o progreso"),
                ("since", "Periodo — Elegir intervalo de tiempo"),
                ("back", "Aplicar filtros — Regresar a la lista")])
            if field in (None, "back"):
                return options
            values = {"project": [*self.status().get("projects", {}), "installation"],
                      "resource": ["workspace", "remote-wsl", "disposable", "maintenance"], "state": statuses,
                      "since": ["Última hora", "Últimas 24 horas", "Últimos 7 días"]}[field]
            selected = self.ui.menu("Filtrar " + field, [("all", "Todos")] + [(value, value) for value in values])
            if selected == "all":
                options[field] = None
            elif selected:
                if field == "since":
                    hours = {"Última hora": 1, "Últimas 24 horas": 24, "Últimos 7 días": 168}[selected]
                    selected = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
                options[field] = selected
