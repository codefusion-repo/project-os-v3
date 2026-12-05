"""Administration menus for the Project OS installation."""
import json
import os
import tempfile
import stat
import fcntl
import platform
import shutil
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
    "": "fg:#e5e9f2 bg:#1b202b", "panel": "fg:#e5e9f2 bg:#1b202b",
    "title": "bold fg:#a6c8ff", "section": "bold fg:#f3f6ff",
    "hint": "#a9b6cb", "rule": "#52627b", "footer": "fg:#b3c1d8 bg:#273142",
    "active": "bold fg:#dceaff bg:#374a65", "success": "#9dd8b1",
    "pending": "#f0ce8b", "error": "#f0a89d",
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
                    ("class:rule", "─" * min(width, 52) + "\n"), ("class:section", clean(title))]
        header = Window(FormattedTextControl(head), style="class:panel", height=lambda: min(4, max(2, self.terminal_rows() // 3)),
                        wrap_lines=True)
        instructions = "↑ ↓ mover   Espacio marcar   Enter aplicar   Esc volver" if multiple else "↑ ↓ mover   Enter elegir   Esc volver"
        if descriptions:
            instructions += "   PgUp detalles · PgDn opciones"
        body = Window(FormattedTextControl(lambda: list(rows()), focusable=True), style="class:panel", wrap_lines=True, always_hide_cursor=True)
        panels = [header, body, Window(FormattedTextControl([("class:hint", instructions)]),
                                       style="class:footer", height=lambda: min(3, max(1, (len(instructions) + max(1, self.terminal_columns()) - 1)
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

    def entry(self, label, *, paths=False, default="", secret=False):
        keys = KeyBindings()

        @keys.add("escape", eager=True)
        def cancel(event):
            event.app.exit(result="")

        try:
            return prompt(clean(label) + "  › ", default=default, key_bindings=keys, is_password=secret,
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
                                  "Sesión verificada", "Identidad verificada"} else "●")
    return f"{icon} {name} · {state}"


class Administration:
    def __init__(self, selector, providers, *, ui=None):
        self.local = selector.project_local
        self.root = selector.ROOT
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
        python = self.python()
        if python:
            status = self.providers.bridge_query(python, self.instance, "status")
            if status:
                return status
        rc, native = self.providers.bridge_local(self.root, self.instance, "status")
        native = native if rc == 0 else {}
        return {**native, "unavailable": True, "reason": (
            "runtime_receipt_unverified" if not python else "instance_or_service_unverified")}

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
        rc = self.providers.bridge_action(python, self.instance, *args) if python else 1
        self.ui.show("Local Bridge", ["Operación registrada. Consulta el estado." if rc == 0
                                      else "Resultado sin confirmar. Consulta el diagnóstico local."])
        return rc == 0

    def run(self):
        self.providers.use_service_environment()
        self.providers.activate_native_paths(self.root)
        actions = {"projects": self.projects, "integrations": self.integrations,
                   "diagnostics": self.diagnostics, "jobs": self.monitor, "update": self.update}
        while True:
            choice = self.ui.menu("Project OS", [
                ("projects", "Proyectos (opcional)"), ("integrations", "Integraciones"),
                ("diagnostics", "Entorno y diagnóstico"), ("jobs", "Job Monitor"),
                ("update", "Actualización"), ("exit", "Salir")])
            if choice in (None, "exit"):
                return 0
            try:
                if actions[choice]() and choice == "update":
                    return 0
            except (OSError, ValueError, RuntimeError, EOFError, KeyboardInterrupt):
                self.ui.show("Operación pendiente", ["Consulta el estado local antes de reintentar."])

    def integrations(self):
        while True:
            choice = self.ui.menu("Integraciones", [(name, name) for name in self.providers.INTEGRATIONS]
                                  + [("back", "Volver")])
            if choice in (None, "back"):
                return
            if choice == "Local Bridge":
                self.bridge()
            elif choice in {"Google Drive", "Resend"}:
                self.api_provider(choice)
            else:
                self.native(choice)

    def native(self, name):
        github = name == "Git y GitHub"
        provider = self.providers.NATIVE["GitHub CLI" if github else name]
        native_name = "GitHub CLI" if github else name
        while True:
            installed = self.providers.native_detect(provider)
            options = [("configure", "Configurar"), ("repair", "Reconectar")]
            if github and shutil.which("git"):
                options.append(("author", "Editar autor Git"))
            info = [state_row("Herramienta", installed)]
            if installed == "Instalado":
                info.append(state_row("Estado", self.providers.native_session_state(native_name, provider)))
                options += [("verify", "Verificar"), ("disconnect", "Desconectar")]
            choice = self.ui.menu(name, options + [("back", "Volver")], descriptions=info)
            if choice in (None, "back"):
                return
            if choice in ("configure", "repair"):
                if self.providers.native_setup(native_name, provider, self.ui, root=self.root,
                                               edit=choice == "repair") and github:
                    self.providers.native_setup("Git", self.providers.NATIVE["Git"], self.ui,
                                                root=self.root)
            elif choice == "author":
                self.providers.native_setup("Git", self.providers.NATIVE["Git"], self.ui, root=self.root, edit=True)
            elif choice == "verify":
                self.providers.native_verify(native_name, provider, self.ui, root=self.root)
                if github:
                    self.providers.native_verify("Git", self.providers.NATIVE["Git"], self.ui, root=self.root)
            else:
                self.providers.native_disconnect(native_name, provider, self.ui, root=self.root)

    def api_provider(self, name):
        python = self.python()
        if not python:
            self.ui.show(name, ["Instala el runtime revisado desde Integraciones → Local Bridge."])
            return
        module = "drive_setup" if name == "Google Drive" else "resend"
        cmd = [str(python), "-I", "-m", "project_os_bridge." + module]
        while True:
            rc, output = self.providers.probe([*cmd, "status"])
            state = "Estado local sin confirmar" if rc else (
                "Sesión guardada" if json.loads(output)["configured"] else "Sin configurar")
            choice = self.ui.menu(name, [("configure", "Configurar"),
                ("repair", "Reconectar"), ("verify", "Verificar"),
                ("disconnect", "Desconectar"), ("back", "Volver")],
                descriptions=[state_row("Estado local", state)])
            if choice in (None, "back"):
                return
            if choice == "disconnect" and not self.ui.confirm("Desconectar " + name, [
                    "Retira la sesión guardada de esta instalación. Los recursos permanecen en el proveedor."]):
                continue
            if choice == "configure" and state == "Sesión guardada":
                self.ui.show(name, ["La sesión ya está guardada. Usa Verificar o Reconectar."])
                continue
            extra = []
            if choice == "repair":
                choice = "configure"
            if choice == "configure" and module == "drive_setup":
                source = self.ui.menu(name, [("import", "Importar cliente OAuth Desktop"),
                                             ("reuse", "Reutilizar cliente guardado"), ("back", "Volver")])
                if source in (None, "back"):
                    continue
                if source == "import":
                    directory = self.providers.drive_import_directory()
                    if not directory or not self.ui.guide("Cliente OAuth Desktop", [
                            "Copia el JSON del cliente autorizado a " + str(directory),
                            "Completa el flujo nativo con la cuenta dedicada del agente."]):
                        continue
                    path = self.ui.menu("Seleccionar JSON", [(p, p.name) for p in
                                        self.providers.drive_import_candidates(directory)] + [("back", "Volver")])
                    if path in (None, "back"):
                        continue
                    extra = ["--client-json", str(path)]
            self.ui.clear()
            rc = self.providers.execute([*cmd, choice, *extra])
            self.ui.show(name, ["Operación confirmada." if not rc else "Operación sin confirmar. Revisa el resultado nativo."])

    def bridge(self):
        while True:
            status = self.status()
            service = status.get("service") or {}
            unavailable = status.get("unavailable")
            prepared = status.get("prepared")
            maintenance = status.get("maintenance_state")
            busy = maintenance not in (None, "idle", "SUCCEEDED", "BLOCKED")
            options = []
            info = [state_row("Servicio local", service.get("active", "Sin confirmar")),
                    self.connection(status)]
            if unavailable:
                info.append("Comprueba el receipt del runtime y el checkout canónico."
                            if status.get("reason") == "runtime_receipt_unverified" else
                            "Comprueba la instancia privada y la unidad systemd de usuario.")
            else:
                options.append(("configure", "Configurar"))
                if not prepared:
                    info.append("Instancia aún no preparada.")
            options.append(("diagnose", "Verificar"))
            if prepared and not unavailable and not busy:
                options.append(("reconnect", "Reconectar"))
            # Withdrawal remains available even if the installed runtime cannot
            # be trusted or the service/maintenance outcome is uncertain.
            if unavailable or status.get("browser_marker") or status.get("browser_enabled") or (
                    prepared and (service.get("active") != "inactive" or service.get("pending_job"))):
                options.append(("disconnect", "Desconectar"))
            if prepared and not unavailable:
                options.append(("advanced", "Opciones avanzadas"))
            if service.get("pending_job"):
                info.append("Transición de systemd pendiente.")
            if busy:
                info.append("Mantenimiento: " + maintenance + " · consulta Job Monitor.")
            if status.get("unconfirmed_process_trees"):
                info.append("Limpieza de procesos pendiente · revisa Job Monitor y la unidad de usuario.")
            choice = self.ui.menu("Local Bridge", options + [("back", "Volver")], descriptions=info)
            if choice in (None, "back"):
                return
            if choice == "configure":
                if prepared:
                    self.ui.show("Local Bridge", [
                        "La instancia HTTPS y el túnel ya están configurados.",
                        "Reconectar reutiliza esta configuración. No reemplaza la identidad ni los datos locales."])
                else:
                    self.prepare_bridge()
            elif choice == "diagnose":
                self.diagnostics()
            elif choice == "advanced":
                self.bridge_advanced()
            elif choice == "reconnect":
                self.reconnect_bridge()
            elif choice == "disconnect":
                if self.ui.confirm("Desconectar", [
                        "Retira el acceso de Browser y detiene el servicio local.",
                        "Puede interrumpir Jobs activos. Conserva la configuración y el historial.",
                        "Consulta Job Monitor para comprobar los resultados."]):
                    self.action("service", "stop")

    def reconnect_bridge(self):
        if not self.ui.confirm("Reconectar", [
                "Reutiliza la instancia HTTPS, el túnel y la identidad WorkOS configurados.",
                "Si el servicio está activo, lo detiene y vuelve a iniciar; puede interrumpir Jobs.",
                "Autoriza terminal remoto para esa identidad con los permisos del usuario WSL."]):
            return False
        # Re-read after consent; never start on top of a pending or unverified
        # stop. Native admin holds its own lifecycle/maintenance guards.
        status = self.status()
        service = status.get("service") or {}
        if (status.get("unavailable") or not status.get("prepared") or not service
                or service.get("pending_job") or service.get("active") in ("activating", "deactivating")
                or status.get("maintenance_state") not in (None, "idle", "SUCCEEDED", "BLOCKED")):
            self.ui.show("Local Bridge", ["No se confirmó un estado apto para reconectar. Consulta Verificar."])
            return False
        if service.get("active") != "inactive" or status.get("browser_marker") or status.get("browser_enabled"):
            if not self.action("service", "stop"):
                return False
        return self.action("connect")

    def bridge_advanced(self):
        while True:
            status = self.status()
            if not status.get("prepared") or status.get("unavailable"):
                return
            enabled = status.get("maintenance_enabled")
            choice = self.ui.menu("Opciones avanzadas · Local Bridge", [
                ("maintenance", ("Deshabilitar" if enabled else "Habilitar") + " mantenimiento remoto del kit"),
                ("back", "Volver")], descriptions=[
                    state_row("Mantenimiento remoto", "Habilitado" if enabled else "Deshabilitado")])
            if choice in (None, "back"):
                return
            if self.ui.confirm("Cambiar acceso al mantenimiento remoto", [
                    "La opción permite solicitar reemplazo del runtime de Project OS con revisión y CI verificados."]):
                self.action("maintenance-access", "disable" if enabled else "enable")

    @staticmethod
    def connection(status):
        if status.get("browser_connection"):
            return "Browser autenticado · " + status["browser_connection"]
        if status.get("browser_enabled"):
            return "Acceso autorizado · verifica health autenticado en Browser"
        if status.get("unavailable"):
            return "Conexión Browser no verificable"
        return "Acceso Browser desconectado"

    def prepare_bridge(self):
        python = self.python()
        if python is None:
            if os.path.lexists(self.root / "local-bridge/.venv"):
                self.ui.show("Local Bridge", ["El entorno existente se conserva. Revisa el receipt y el runbook."])
                return
            sha = self.providers.installed_revision(self.root)
            if not sha:
                self.ui.show("Local Bridge", ["Se requiere el checkout limpio de main canónico."])
                return
            try:
                self.local.verify_canonical(self.root, sha)
            except (OSError, ValueError, RuntimeError):
                self.ui.show("Local Bridge", ["main canónico sin confirmar. Revisa el remoto y el estado del checkout."])
                return
            try:
                wheel = self.local.bootstrap_wheel(sha)
            except (OSError, ValueError, RuntimeError):
                self.ui.show("Local Bridge", ["Wheel de CI sin confirmar. Comprueba el run integrado, su receipt y digest."])
                return
            if not self.ui.confirm("Instalar runtime verificado", ["Revisión " + sha]):
                return
            if self.providers.execute(["bash", str(self.root / "local-bridge/scripts/install.sh"), sha, wheel]):
                self.ui.show("Local Bridge", ["Instalación sin confirmar. Consulta la salida y conserva los datos."])
                return
            python = self.python()
            if not python:
                self.ui.show("Local Bridge", ["Receipt sin confirmar."])
                return
        args = [str(python), "-I", "-m", "project_os_bridge.setup_instance", "--root", str(self.instance), "--guided"]
        if not os.path.lexists(self.instance) and self.providers.execute(args):
            return
        status = self.status()
        if status.get("prepared") or status.get("unavailable"):
            return
        tunnel = self.providers.ensure_tunnel(self.ui)
        if tunnel:
            self.providers.execute([*args, "--prepare-service", "--tunnel-client", str(tunnel)])

    def diagnostics(self):
        labels = {"host": "Sistema y entorno WSL", "security": "Seguridad del entorno",
                  "runtime": "Runtime y herramientas", "service": "Servicio local",
                  "network": "Red y HTTPS local", "jobs": "Estado de Jobs",
                  "audit": "Auditoría del Bridge"}
        options = [("sdk", "SDKs y herramientas de build"), *labels.items()]
        while True:
            status = self.status()
            service = status.get("service") or {}
            summary = [platform.release(), "Python " + platform.python_version(),
                       state_row("Servicio local", service.get("active", "Sin confirmar")),
                       self.connection(status),
                       "Las observaciones locales no requieren una conexión Browser."]
            choice = self.ui.menu("Entorno y diagnóstico", options + [("back", "Volver")], descriptions=summary)
            if choice in (None, "back"):
                return
            if choice == "sdk":
                tools = ("node", "npm", "npx", "flutter", "dart", "java", "javac", "adb", "sdkmanager", "gradle")
                lines = [tool + (" · en PATH" if shutil.which(tool) else " · fuera de PATH") for tool in tools]
                self.ui.show("SDKs y herramientas de build", [*lines, "",
                    "Flutter/Dart · usa el SDK Flutter, añade su bin al PATH y ejecuta flutter doctor.",
                    "Android · usa el JDK y SDK requeridos por el proyecto. Revisa JAVA_HOME y ANDROID_HOME. "
                    "Usa el gestor nativo del SDK para preparar plataformas y build-tools.",
                    "Gradle · usa ./gradlew si el proyecto lo incluye, aunque gradle no figure en PATH.",
                    "Expo / React Native · usa Node y las dependencias y CLI locales del proyecto.",
                    "Consulta local-bridge/WSL-VALIDATION.md para preparar las rutas del servicio y verificar desde un Job."])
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
        cursor, state = None, None
        while True:
            args = (["--cursor", str(cursor)] if cursor else []) + (["--state", state] if state else [])
            page = self.query("jobs", *args)
            if page is None:
                self.ui.show("Job Monitor", ["Prepara el Bridge o verifica la base privada de esta instalación."])
                return
            jobs = [(j["job_id"], f'{j["state"]} · {j["label"] or j["cwd"]} · {j["job_id"][:8]}')
                    for j in page["jobs"]]
            maintenance = [("maintenance:" + str(i), f'Mantenimiento · {m["action"]} · {m["state"]}')
                           for i, m in enumerate(page.get("maintenance", []))]
            nav = [("refresh", "Actualizar"), ("filter", "Filtrar por estado"), ("back", "Volver")]
            if page["next_cursor"]:
                nav.insert(0, ("next", "Página siguiente"))
            choice = self.ui.menu("Job Monitor", maintenance + jobs + nav)
            if choice in (None, "back"):
                return
            if choice == "next":
                cursor = page["next_cursor"]
            elif choice == "refresh":
                cursor = None
            elif choice == "filter":
                values = ("QUEUED", "RUNNING", "SUCCEEDED", "FAILED", "CANCELLED", "INTERRUPTED")
                choice = self.ui.menu("Estado", [(s, s) for s in values] + [("all", "Todos")])
                if choice is not None:
                    state, cursor = (None if choice == "all" else choice), None
            elif choice.startswith("maintenance:"):
                self.ui.show("Mantenimiento", self.evidence(page["maintenance"][int(choice.split(":")[1])]))
            else:
                self.job_detail(choice)

    def job_detail(self, ident):
        while True:
            choice = self.ui.menu("Evidencia de Job", [("details", "Resultado y eventos"), ("stdout", "stdout"),
                                                     ("stderr", "stderr"), ("back", "Volver")])
            if choice in (None, "back"):
                return
            if choice == "details":
                self.ui.show("Resultado", self.evidence(self.query("jobs", "--job", ident)))
                continue
            offset = 0
            while True:
                result = self.query("jobs", "--job", ident, "--stream", choice, "--offset", str(offset))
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

    def update(self):
        status = self.status()
        if status.get("prepared"):
            result = self.query("update-info")
            if not result or result["state"] != "available":
                actions = {
                    "admission": "Comprueba el receipt y el registro local de mantenimiento.",
                    "github_main": "Comprueba acceso a main canónico con la sesión GitHub nativa.",
                    "github_run": "Comprueba el run de CI de la revisión integrada.",
                    "github_checks": "Comprueba los checks requeridos de la revisión integrada.",
                    "github_rules": "Comprueba las reglas y los checks requeridos de main.",
                    "wheel_evidence": "Comprueba el receipt y digest del wheel de CI.",
                }
                diagnostic = (result or {}).get("diagnostic", {})
                message = actions.get(diagnostic.get("step"))
                self.ui.show("Actualización", ([message] if message else []) + self.evidence(result))
                return False
            if self.ui.confirm("Instalar revisión integrada", [
                    "Versión " + result["target_sha"],
                    "El coordinador verifica CI, receipt y quiescencia antes de cambiar el runtime."]):
                return self.action("update-apply", result["expected_sha"], result["target_sha"],
                                   result["wheel_sha256"], str(result["ci_run_id"]))
            return False
        if status.get("unavailable") or os.path.lexists(self.root / "local-bridge/.venv"):
            self.ui.show("Actualización", ["Consulta la recuperación de la instalación existente."])
            return False
        target = self.local.canonical_json("git/ref/heads/main")["object"]["sha"]
        if self.ui.confirm("Actualizar metodología y TUI", ["Versión " + target]):
            return self.providers.execute(["sh", str(self.root / "install.sh"), target]) == 0
        return False

    def projects(self):
        # These are local preferences only. No project checkout is modified.
        path = Path.home() / ".config/project-os/projects.json"
        if any(os.path.lexists(parent / ".git") for parent in path.parents):
            raise PermissionError("Private preferences must be outside Git")
        while True:
            entries = self.project_entries(path)
            options = [(i, entry["name"] + " · " + entry["path"]) for i, entry in enumerate(entries)]
            choice = self.ui.menu("Proyectos (opcional)", options + [("add", "Agregar carpeta"), ("back", "Volver")])
            if choice in (None, "back"):
                return
            if choice == "add":
                entry = self.edit_project({})
                if entry:
                    self.save_projects(path, entries, [*entries, entry])
                continue
            active = entries[choice]
            action = self.ui.menu(active["name"], [("edit", "Editar"), ("remove", "Quitar de la lista"),
                                                   ("back", "Volver")], descriptions=active["repositories"])
            new = list(entries)
            if action == "edit":
                updated = self.edit_project(active)
                if updated:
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
