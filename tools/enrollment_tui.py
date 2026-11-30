"""Installation, administration and enrollment menus for Project OS."""
import os
import platform
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from prompt_toolkit import Application, prompt
from prompt_toolkit.completion import PathCompleter
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.layout import HSplit, Layout, Window
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.styles import Style

STYLE = Style.from_dict({
    "title": "bold #80baff", "hint": "#a7b9cd", "rule": "#53657b",
    "active": "bold reverse", "success": "#71d4a1", "pending": "#f1c36c", "error": "#ff858b",
})
TITLE = "PROJECT OS v3"
SUBTITLE = "Agent Development Environment"


def clean(value):
    return "".join(char for char in str(value) if char.isprintable())


class Terminal:
    def menu(self, title, options, *, descriptions=(), multiple=False, selected=()):
        options = list(options)
        if not options:
            return [] if multiple else None
        index = 0
        checked = set(selected)
        keys = KeyBindings()

        @keys.add("down")
        @keys.add("c-n")
        def down(_):
            nonlocal index
            index = (index + 1) % len(options)

        @keys.add("up")
        @keys.add("c-p")
        def up(_):
            nonlocal index
            index = (index - 1) % len(options)

        @keys.add(" ")
        def toggle(_):
            if multiple:
                checked.symmetric_difference_update({options[index][0]})

        @keys.add("enter")
        def accept(event):
            result = ([key for key, _ in options if key in checked] if multiple else options[index][0])
            event.app.exit(result=result)

        @keys.add("escape", eager=True)
        @keys.add("c-c")
        @keys.add("c-d")
        def cancel(event):
            event.app.exit(result=None)

        def rows():
            for row, (key, label) in enumerate(options):
                if row == index:
                    yield "[SetCursorPosition]", ""
                prefix = "❯ " if index == row else "  "
                if multiple:
                    prefix += "[✓] " if key in checked else "[ ] "
                yield ("class:active" if index == row else ""), prefix + clean(label) + "\n"

        head = [("class:title", TITLE + "\n"), ("class:hint", SUBTITLE + "\n"),
                ("class:rule", "─" * 52 + "\n"), ("", clean(title))]
        styles = {"✓": "success", "●": "pending", "×": "error"}
        header = Window(FormattedTextControl(head), height=4, wrap_lines=False)
        details = [("class:" + styles.get(line[:1], "hint"), clean(line))
                   for line in list(descriptions)[:9]]
        instructions = "↑ ↓ mover   Espacio marcar   Enter aplicar   Esc volver" if multiple else "↑ ↓ mover   Enter elegir   Esc volver"
        body = Window(FormattedTextControl(lambda: list(rows()), focusable=True), wrap_lines=False, always_hide_cursor=True)
        panels = [header]
        if details:
            panels.append(Window(FormattedTextControl(
                [(style, line + "\n") for style, line in details]), height=lambda: min(len(details), max(1, self.terminal_rows() - 8)), wrap_lines=False))
        panels.extend((body, Window(FormattedTextControl([("class:hint", instructions)]), height=1)))
        return Application(layout=Layout(HSplit(panels), focused_element=body),
                           key_bindings=keys, style=STYLE, full_screen=True).run()

    def terminal_rows(self):
        from shutil import get_terminal_size
        return get_terminal_size().lines

    def confirm(self, title, descriptions=()):
        return self.menu(title, [(False, "Omitir"), (True, "Continuar")], descriptions=descriptions) is True

    def show(self, title, lines):
        lines = list(lines)
        self.menu(title, [("back", "Volver")] + [(index, line) for index, line in enumerate(lines)])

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
    icon = {"Ausente": "●", "Incompatible": "×", "Pendiente": "●"}.get(state, "✓")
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

    def status(self):
        python = self.providers.bridge_runtime(self.root)
        if not python or not self.instance.is_dir():
            return {}
        return self.providers.bridge_query(python, self.instance, "status") or {}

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
        choice = self.ui.menu(title, [(False, "Atrás"), (True, "Revisar y confirmar en terminal")],
                              descriptions=description)
        if choice is not True:
            return False
        self.ui.progress(title)
        rc = self.providers.bridge_action(python, self.instance, *args)
        if rc == 2:
            return False
        if rc:
            self.ui.show(title, ["La operación no se confirmó. Consulta el código de error mostrado.",
                                 "Los pasos independientes guardados se conservan y se pueden verificar desde el menú."])
            return False
        return True

    def environment(self, status):
        systemd = Path("/run/systemd/system").is_dir()
        wsl = "wsl2" in platform.release().casefold()
        result = [state_row("WSL2", "Configurado" if wsl else "Pendiente"),
                  state_row("Systemd", "Disponible" if systemd else "Pendiente"),
                  state_row("Python", ".".join(map(str, sys.version_info[:3])))]
        for label in ("Git", "GitHub CLI", "Codex"):
            result.append(state_row(label, self.providers.native_detect(self.providers.NATIVE[label])))
        result.append(state_row("Local Bridge", "Configurado" if status.get("prepared") else "Pendiente"))
        return result

    def run(self):
        self.providers.activate_native_paths()
        self.ui.progress("Detectando herramientas instaladas…")
        status = self.status()
        try:
            configured = self.local.discover_projects(Path.cwd(), exclude=self.root)
        except self.local.ProjectError:
            configured = []
        first = not self.explicit and not status.get("prepared") and not configured
        if first:
            choice = self.ui.menu("Bienvenido. Configuremos tu entorno.",
                [("setup", "Seleccionar herramientas"), ("projects", "Buscar repositorios"),
                 ("skip", "Omitir por ahora")], descriptions=self.environment(status))
            if choice == "setup":
                self.integrations(status)
            elif choice == "projects":
                self.add_projects()
            elif choice is None:
                return 0
        while True:
            action = self.ui.menu("Menú principal", [
                ("projects", "Proyectos"), ("integrations", "Integraciones"),
                ("environment", "Entorno y diagnóstico"), ("jobs", "Job Monitor"),
                ("update", "Actualización"), ("exit", "Salir"),
            ])
            if action in (None, "exit"):
                return 0
            try:
                if action == "projects":
                    self.projects()
                elif action == "integrations":
                    self.integrations(self.status())
                elif action == "environment":
                    self.diagnostics()
                elif action == "jobs":
                    self.monitor()
                else:
                    self.update()
            except (OSError, ValueError, RuntimeError) as exc:
                message = str(exc) if isinstance(exc, (self.local.ProjectError, self.selector.InputError)) else "Operación bloqueada. Revisa los requisitos y vuelve a intentarlo."
                self.ui.show("Operación pendiente", [message])
            except (self.selector.Cancel, self.selector.Back, EOFError, KeyboardInterrupt):
                continue

    def integrations(self, status):
        native = self.providers.NATIVE
        options = [(name, name + " · " + self.providers.native_detect(config)) for name, config in native.items()]
        options.extend((name, name) for name in self.providers.BRIDGE_PROVIDERS)
        selected = self.ui.menu("Seleccionar integraciones", options, multiple=True,
                                descriptions=["Elige las herramientas que necesitas. Se reutilizan sesiones y herramientas válidas."])
        selected = set(selected or ())
        codex_verified = False
        for name in (*native, *self.providers.BRIDGE_PROVIDERS):
            if name not in selected:
                continue
            try:
                if name in native:
                    config = native[name]
                    if name == "GitHub CLI" and "Git SSH" in selected:
                        config = {**config, "login": (*config["login"], "--scopes", "write:public_key")}
                    verified = self.providers.native_setup(name, config, self.ui, root=self.root)
                    if name == "Codex":
                        codex_verified = verified
                else:
                    self.bridge_provider(name, self.status())
            except (OSError, ValueError, RuntimeError, KeyboardInterrupt):
                self.ui.show(name, ["Operación interrumpida o bloqueada. Puedes volver a seleccionarla."])
        if codex_verified or ("Local Bridge" in selected and "Codex" not in selected
                             and self.providers.codex_session(self.root)):
            if self.status().get("prepared"):
                self.action("Entorno de Codex para el Bridge", ["codex-toolchain"], [
                    "Reutiliza la CLI local autenticada para la instalación.",
                    "Los Jobs sobre repositorios requieren su grant y perfil específicos.",
                ])
            else:
                self.ui.show("Codex", ["Sesión local verificada. Al preparar Local Bridge podrás reutilizarla."])

    def bridge_provider(self, name, status):
        if name == "Local Bridge":
            self.bridge_setup(status)
        elif not status.get("prepared"):
            self.ui.show(name, ["Prepara la instancia Local Bridge para usar esta integración."])
        elif name == "Infisical":
            self.action("Infisical · Universal Auth", ["infisical"],
                ["Verifica identidades existentes, o configura política dev/QA e identidades privadas de la instalación."])
        elif name == "Resend":
            mode = self.ui.menu("Resend · notificaciones internas", [
                ("configure", "Verificar o preparar remitente y credencial"),
                ("enable", "Autorizar destinatario para mantenimiento"),
                ("revoke", "Revocar destinatario para mantenimiento")],
                descriptions=[f"Scopes de instalación: {status['resend']['installation_scope']}",
                              "ACCEPTED indica aceptación del proveedor. La recepción se comprueba en la bandeja."])
            if mode:
                self.action("Configurar Resend", ["resend", "installation", mode],
                    ["Ámbito: mantenimiento de esta instalación. Los proyectos autorizan sus propios destinatarios."])
        else:
            self.drive(status)

    def drive(self, status):
        if status["drive"]["configured"]:
            observed = self.query("verify-drive")
            self.ui.show("Google Drive", ["✓ Cuenta y carpeta privada verificadas." if observed
                         else "× No se confirmó la carpeta privada. Revisa la sesión y permisos de Drive."])
            return
        args = ["--root", str(self.instance)]
        if not status["drive"]["credential_present"]:
            path = self.ui.entry("Ruta del JSON OAuth Desktop privado (vacío omite)")
            if not path:
                return
            args.extend(["--client-json", str(self.local.path(path))])
        if self.ui.confirm("Enrolar Google Drive", ["OAuth drive.file y carpeta privada del propietario."]):
            python = self.providers.bridge_runtime(self.root)
            if not python or self.providers.execute([str(python), "-I", "-m", "project_os_bridge.drive_enroll", *args]):
                self.ui.show("Google Drive", ["Enrolamiento pendiente. Reutiliza la misma instancia para retomar."])

    def bridge_setup(self, status):
        choice = self.ui.menu("Local Bridge", [
            ("instance", "Seleccionar instancia privada existente"),
            ("prepare", "Instalar o preparar instancia supervisada"),
            ("consent", "Consultar y cambiar permisos de instalación"),
            ("reader", "Configurar credencial GitHub de lectura dedicada"),
            ("lifecycle", "Consultar ciclo de vida de la unidad"),
        ], descriptions=["Usa WORKOS.md para AuthKit, HTTPS y el túnel autorizado.",
                         "Verifica la sesión de Browser con health después de consentir."])
        if choice == "instance":
            value = self.ui.entry("Ruta de la instancia", paths=True, default=str(self.instance))
            if value:
                self.instance = self.local.path(value)
                self.ui.show("Local Bridge", ["✓ Instancia detectada." if self.status() else "● Instancia no preparada o instalación no verificable."])
        if choice == "prepare":
            self.prepare_bridge(status)
        if choice == "consent":
            self.consents(status)
        if choice == "reader":
            self.action("Lector GitHub dedicado", ["github-reader"], [
                "Usa una credencial existente con repositorios limitados y permisos de lectura.",
                "El inicio de sesión personal de GitHub CLI permanece separado.",
            ])
        if choice == "lifecycle":
            self.bridge_lifecycle(status)

    def bridge_lifecycle(self, status):
        python = self.providers.bridge_runtime(self.root)
        if not python or not status.get("prepared"):
            self.ui.show("Local Bridge", ["Prepara la instancia supervisada."])
            return
        service = status["service"]
        options = [("status", "Consultar")]
        if not service["linked"]:
            options.append(("link", "Vincular unidad preparada sin iniciarla"))
        elif service["active"] == "inactive":
            options.append(("start", "Iniciar la unidad supervisada"))
        elif service["active"] == "failed":
            options.append(("reset-failed", "Limpiar estado fallido de la unidad"))
        action = self.ui.menu("Ciclo de vida de Local Bridge", options,
                              descriptions=["Estado observado: " + service["active"],
                                            "Sigue los controles del runbook WSL para inicio y recuperación."])
        if not action:
            return
        if action != "status" and not self.ui.confirm("Ejecutar " + action, [
                "Unidad exacta project-os-bridge.service de la instancia seleccionada."]):
            return
        rc = self.providers.execute([str(python), "-I", "-m", "project_os_bridge.lifecycle",
                                     "--root", str(self.instance), action])
        self.ui.show("Ciclo de vida", ["Operación no confirmada. Revisa el estado de la unidad." if rc
                     else "Estado: " + self.status().get("service", {}).get("active", "no confirmado")])

    def prepare_bridge(self, status):
        python = self.providers.bridge_runtime(self.root)
        if python is None:
            venv = self.root / "local-bridge/.venv"
            if os.path.lexists(venv):
                self.ui.show("Local Bridge", ["El entorno existente no coincide con la instalación revisada.",
                                             "Conserva el entorno y usa la recuperación de WSL-VALIDATION.md."])
                return
            sha = self.ui.entry("SHA completo integrado y revisado del Bridge")
            if not sha or not self.providers.reviewed_checkout(self.root, sha):
                return
            self.local.verify_canonical(self.root, sha)
            if not self.ui.confirm("Instalar Local Bridge", ["Instalador oficial por SHA y dependencias fijadas."]):
                return
            if self.providers.execute(["bash", str(self.root / "local-bridge/scripts/install.sh"), sha]):
                self.ui.show("Local Bridge", ["Instalación inconclusa. Conserva el entorno parcial para inspección."])
                return
            python = self.providers.bridge_runtime(self.root)
        if not python:
            return
        args = [str(python), "-I", "-m", "project_os_bridge.setup_instance", "--root", str(self.instance)]
        if not self.instance.exists() and self.ui.confirm("Crear instancia privada",
                ["Ten a mano issuer, recurso MCP y sujeto WorkOS. Usa el consentimiento externo del proveedor."]):
            if self.providers.execute(args):
                return
        if self.instance.exists() and not status.get("prepared") and self.ui.confirm("Preparar HTTPS y túnel",
                ["Usa configuración de WORKOS.md. Esta preparación no abre el servicio."]):
            self.providers.execute([*args, "--prepare-service"])

    def consents(self, status):
        capabilities = {
            "browser": "Acceso Browser al sujeto WorkOS configurado",
            "github": "Lectura GitHub de los repositorios registrados",
            "admin": "Administración WSL acotada · diagnóstico y enrolamiento Infisical con grants vigentes",
            "diagnostics": "Diagnóstico del host",
            "maintenance": "Mantenimiento remoto explícito · afecta la instalación",
        }
        while status.get("prepared"):
            observed = status["consent"]
            key = self.ui.menu("Autoridad de instalación", [(key, ("✓ " if observed[key] else "● ") + value)
                               for key, value in capabilities.items()],
                               descriptions=["La escritura requiere además la autorización normal de la superficie.",
                                             "Los grants del proyecto y los permisos del proveedor limitan cada operación."])
            if not key:
                return
            mode = "revoke" if observed[key] else "enable"
            self.action("Revocar" if observed[key] else "Autorizar", ["installation", key, mode],
                        [capabilities[key], "El alcance se conserva hasta que lo revoques."])
            status = self.status()
        self.ui.show("Autoridad de instalación", ["Prepara primero la instancia HTTPS supervisada."])

    def diagnostics(self):
        status = self.status()
        choice = self.ui.menu("Entorno y diagnóstico", [("instance", "Revisar instancia y permisos"),
            ("recovery", "Recuperación y ciclo de vida"), ("back", "Volver")],
            descriptions=self.environment(status) + ([
                "Bridge " + status["service"]["active"] + " · " + status["revision"][:12]
            ] if status.get("prepared") else []))
        if choice == "instance":
            self.bridge_setup(status)
        if choice == "recovery":
            self.ui.show("Recuperación", ["Comprueba la unidad exacta en local-bridge/README.md → Single-installation maintenance.",
                  "En caso de enrolamiento parcial, vuelve a seleccionar el recurso y verifica la misma identidad."])

    def update(self):
        if self.ui.confirm("Revisar actualización central", ["Ejecuta install.sh sobre main con verificación del origen y avance limpio.",
                 "El mantenimiento Bridge se ejecuta por su ciclo de vida revisado y separado."]):
            if self.providers.execute(["sh", str(self.root / "install.sh")]):
                self.ui.show("Actualización", ["El instalador no confirmó la actualización."])
            else:
                self.ui.show("Actualización", ["Abre de nuevo project-os-v3 para cargar la revisión instalada."])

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
        status = self.status()
        candidates = self.project_candidates(status)
        options = [(path, self.project_label(path, status)) for path in candidates]
        options += [("add", "Añadir carpeta o repositorio")]
        choice = self.ui.menu("Proyectos", options)
        if choice == "add":
            self.add_projects()
        elif isinstance(choice, Path):
            if not choice.is_dir():
                self.ui.show("Ruta no disponible", ["Selecciona la ruta correcta desde Añadir carpeta.",
                    "Se conserva la identidad registrada. Revoca el registro anterior antes de asociar otro checkout."])
            else:
                self.project_menu(choice)

    def add_projects(self):
        found = set()
        while True:
            choice = self.ui.menu("Descubrir repositorios Git", [
                ("folder", "Seleccionar carpeta de trabajo"), ("select", "Ver y seleccionar repositorios"),
                ("back", "Omitir o volver")],
                descriptions=[f"{len(found)} repositorios detectados hasta ahora."])
            if choice in (None, "back"):
                return
            if choice == "select":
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
            if truncated:
                self.ui.show("Búsqueda acotada", ["Para encontrar más repositorios, elige una subcarpeta más específica."])
        status = self.status()
        choices = self.ui.menu("Seleccionar checkouts", [(path, self.project_label(path, status))
                               for path in sorted(found)], multiple=True)
        if not choices:
            return
        self.known.update(choices)
        known = [(path, self.local.github_origin(path)) for path in choices]
        names = [repo.casefold() for _, repo in known if repo]
        if len(names) != len(set(names)):
            self.ui.show("Repositorios ambiguos", ["Encontré varios checkouts del mismo remoto. Selecciona uno por identidad."])
            return
        for path, repo in known:
            if repo and self.ui.confirm("Incorporar " + repo, ["Conservar preferencias y reglas técnicas.",
                               "Guardar contexto local y revisar adopción, permisos y recursos."]):
                self.local.save_workspace(path, [(path, repo)])
                self.project_menu(path)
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
                choices.extend([("adopt", "Adoptar o verificar instrucciones centrales"),
                                ("enroll", "Enrolamiento y reparación de capacidades")])
            elif config:
                choices += [(repo, "Abrir checkout · " + repo) for repo in config.get("checkouts", {})]
            choices.append(("back", "Volver"))
            choice = self.ui.menu("Proyecto " + root.name, choices)
            if choice in ("back", None):
                return
            if choice == "adopt":
                self.adopt(root)
            elif choice == "enroll":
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
            return
        if self.ui.confirm("Preparar adopción local", [revision, "Conserva reglas y prepara un diff de AGENTS.md y .gitignore."]):
            self.ui.progress("Comprobando objetos Git y referencia canónica…")
            changed = self.local.adopt_checkout(root, self.root, revision)
            self.ui.show("Adopción local", [("Revisa el diff de " + ", ".join(changed)) if changed
                         else "El bootstrap y la exclusión están presentes.", "SHA de metodología: " + revision])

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
            self.ui.show("Identidad pendiente", ["Verifica acceso de lectura al repositorio con la credencial dedicada del Bridge.",
                "Consulta Local Bridge → LB-06 credential rotation and revocation."])
            return
        conflicts = [name for name, entry in entries.items() if entry["repository_id"] == ident]
        if conflicts:
            self.ui.show("Identidad ya registrada", ["La identidad corresponde a otro checkout. Conserva el registro hasta revocarlo explícitamente."])
            return
        self.local.save_workspace(root, [(root, repository)])
        config = self.local.read_config(root)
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
        binding = {"project": alias, "repository": repository, "repository_id": ident}
        if config.get("github_context") != binding:
            self.local.save_config(root, {**config, "github_context": binding}, expected=config)
        if self.action("Registrar " + repository, ["register", str(root / ".project-os/config.json")],
                       [repository + " → " + alias, "Verifica ID y vincula la lectura GitHub de este recurso.",
                        "La autorización global de lectura se administra en Local Bridge."]):
            self.project_capabilities(alias)

    @staticmethod
    def valid_alias(alias, entries):
        return (re.fullmatch(r"[A-Za-z0-9_-]{1,80}", alias)
                and alias.casefold() not in {"installation", *(name.casefold() for name in entries)})

    def repair_binding(self, alias, entry):
        folder = Path(entry["config"]).parent.parent
        expected = entry["repository"]
        remote = self.local.github_origin(folder)
        if not remote or remote.casefold() != expected.casefold():
            raise self.local.ProjectError("El checkout y su remoto no coinciden con la identidad registrada.")
        ident = self.query("identity", expected)
        if type(ident) is not int or ident != entry["repository_id"]:
            self.ui.show("Reparación pendiente", ["El lector dedicado no confirmó el ID registrado."])
            return
        config = self.selector.project_preferences(folder)
        if config and (config.get("_blocked") or config.get("_migration_source")):
            raise self.local.ProjectError("Resuelve la privacidad o migración del archivo antes de reparar el binding.")
        binding = (config or {}).get("github_context")
        if binding and (binding["repository"].casefold() != expected.casefold() or binding["repository_id"] != ident):
            raise self.local.ProjectError("Las identidades difieren. Se conserva el binding de otro recurso.")
        restored = {"project": alias, "repository": expected, "repository_id": ident}
        if binding == restored:
            self.ui.show("Reparar binding", ["La identidad local ya coincide con el registro."])
            return
        if self.ui.confirm("Reparar binding de " + expected, [
                "Vincula la misma identidad GitHub con su alias registrado. Conserva los permisos."]):
            self.local.save_workspace(folder, [(folder, remote)])
            current = self.local.read_config(folder)
            if current.get("github_context") != binding:
                raise self.local.ProjectError("El binding cambió durante la reparación. Revisa antes de repetir.")
            self.local.save_config(folder, {**current, "github_context": restored}, expected=current)
            self.ui.show("Reparar binding", ["Identidad restaurada. Usa Verificar identidad para confirmar acceso."])

    def project_capabilities(self, alias):
        while True:
            entry = self.status().get("projects", {}).get(alias)
            if entry is None:
                return
            choice = self.ui.menu("Capacidades de " + alias, [
                ("verify", "Verificar identidad y permisos guardados"),
                ("repair", "Reparar asociación del alias"),
                *([("legacy", "Reconciliar binding legado QA o Infisical")]
                  if entry.get("legacy_pending") else []),
                ("enable", "Autorizar o reparar capacidades seleccionadas"),
                ("revoke", "Revocar capacidades seleccionadas"),
                ("resend", "Notificaciones internas Resend"),
                ("qa", "Entrega QA privada"),
                ("infisical", "Infisical · reserva y binding"),
                ("unregister", "Revocar todo acceso al repositorio registrado"),
                ("back", "Volver"),
            ], descriptions=[
                ("Operaciones registradas: " + (", ".join(entry["grants"]) or "ninguna")
                 if entry.get("grants_readable", True) else "× Archivo de grants no verificable."),
                "Infisical: " + ("binding local" if entry["infisical"] else "sin binding"),
                f"Scopes internos Resend: {entry['resend_scopes']}",
            ])
            if choice in (None, "back"):
                return
            elif choice == "verify":
                value = self.query("verify-project", alias)
                self.ui.show("Verificación", [*self.evidence(value),
                    f"Para comprobar la admisión del servicio activo, consulta health(project={alias!r}) en Browser."] if value else [
                    "× Identidad, configuración o credencial dedicada no verificadas.",
                    "Comprueba origin, checkout y acceso del lector GitHub. Conserva el binding existente."])
            elif choice == "repair":
                self.repair_binding(alias, entry)
            elif choice == "legacy":
                labels = {"expo-apk-qa": "Firma y perfil Expo QA",
                          "flutter-apk-qa": "Firma y perfil Flutter QA",
                          "infisical": "Binding Infisical dev/QA"}
                resource = self.ui.menu("Reconciliar binding legado", [
                    (key, labels[key]) for key in entry.get("legacy_pending", []) if key in labels
                ] + [("back", "Volver")])
                if resource not in (None, "back"):
                    self.action("Verificar y reconciliar binding existente",
                                ["reconcile-legacy", alias, resource], [
                        entry["repository"] + " · ID " + str(entry["repository_id"]),
                        "Se comprueba el vínculo histórico y la identidad del recurso.",
                        "No se crean firmas, credenciales, grants ni recursos nuevos.",
                        "Si la evidencia es insuficiente, se conserva el binding bloqueado.",
                    ])
            elif choice == "resend":
                if alias.casefold() == "installation":
                    self.ui.show("Resend", ["Este alias está reservado para mantenimiento."])
                    continue
                mode = self.ui.menu("Resend · " + alias,
                                    [("enable", "Autorizar correo interno"), ("revoke", "Revocar correo interno")])
                if mode:
                    self.action("Scope interno Resend", ["resend", alias, mode],
                                ["Scope exacto: " + alias, "Se conservan receipts y scopes de otros proyectos."])
            elif choice == "qa":
                self.private_qa(alias, entry)
            elif choice == "infisical":
                self.infisical_project(alias, entry)
            elif choice == "unregister":
                if self.action("Revocar registro", ["unregister", alias],
                               ["Corta acceso al repositorio y perfiles vinculados.",
                                "Se conservan historial, archivos, bindings y credenciales."]):
                    return
            else:
                self.choose_grants(alias, choice)

    def choose_grants(self, alias, mode):
        capabilities = self.query("capabilities")
        if not capabilities:
            self.ui.show("Capacidades", ["Catálogo de la instalación no accesible."])
            return
        descriptions = {"prepare": "Preparar y leer contexto", "git-read": "Consultar estado Git",
                        "git-fetch": "Fetch Git tipado", "dirty": "Leer cambios locales",
                        "changes": "Aplicar cambios locales tipados",
                        "infisical-enroll": "Vincular reserva Infisical y usarla en el perfil",
                        "infisical-create": "Autorizar la operación de preparar una reserva Infisical",
                        "infisical-read": "Verificar carpetas y metadata Infisical",
                        "infisical-write": "Escribir valores públicos Infisical permitidos",
                        "drive-delivery": "Entregar APK al propietario en Drive"}
        selected = self.ui.menu("Autorizar capacidades" if mode == "enable" else "Revocar capacidades",
                                [(key, descriptions.get(key, key)) for key in capabilities], multiple=True,
                                descriptions=["Los perfiles ejecutan comandos registrados. Codex puede modificar el checkout autorizado.",
                                              "Revocar preparación también revoca operaciones y perfiles que dependen de ella."])
        if selected and self.action("Permisos de " + alias, ["project", alias, mode, *selected],
                                   [alias + " · " + mode, ", ".join(selected),
                                    "Vincular Infisical verifica y activa una reserva existente."
                                    if "infisical-enroll" in selected and mode == "enable" else ""]):
            if mode == "enable":
                self.ui.show("Permisos preparados", ["Permisos guardados en la instancia seleccionada.",
                            f"Consulta health(project={alias!r}) en Browser para comprobar la admisión activa."])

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
            self.action("Infisical · " + mode, ["infisical-project", alias, mode], [
                "Destino derivado de la identidad GitHub verificada de " + alias,
                "Reutiliza la reserva, carpetas, política e identidades existentes.",
                "Si el proveedor deniega acceso, revisa la membresía en Infisical."
            ])

    def private_qa(self, alias, entry):
        active = "workspace_delivery" in entry["grants"]
        mode = self.ui.menu("Entrega QA privada", [
            ("revoke" if active else "enable", "Revocar entrega" if active else "Autorizar entrega al propietario"),
            ("back", "Volver")
        ], descriptions=["Requiere perfil APK QA, firma, Drive verificado y PR privada.",
                         "Los destinatarios internos de Resend se configuran por separado.",
                         "Compartir, revocar y reenviar a testers requieren la operación específica de #72, aún no integrada."])
        if mode in ("enable", "revoke"):
            self.action("Entrega privada en Drive", ["project", alias, mode, "drive-delivery"],
                        ["Alcance: APK QA de " + alias + " y carpeta privada del propietario."])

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
            result = self.query("jobs", *args)
            if result is None:
                self.ui.show("Job Monitor", ["No se pudo leer la evidencia autorizada.",
                             "Verifica instancia, autorización Browser y base de Jobs existente."])
                return
            rows = [(job["id"], f'{job["state"]:<12} {job["elapsed_seconds"]:>5}s  '
                     f'{job["project"] or job["resource"]}  {job["operation"]}') for job in result["jobs"]]
            controls = [("refresh", "Actualizar"), ("filter", "Filtros"), ("back", "Volver")]
            if result.get("next_cursor"):
                controls.insert(0, ("next", "Página siguiente"))
            selection = self.ui.menu("Job Monitor · solo lectura", rows + controls,
                                     descriptions=["Duración desde la creación, incluida la espera.",
                                                   "Filtros: " + (", ".join(str(v) for v in options.values() if v) or "todos"),
                                                   f"{len(rows)} Jobs autorizados en esta página."])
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
                self.ui.menu("Evidencia de Job", [("back", "Volver")] + [(str(i), line) for i, line in enumerate(lines)])

    def monitor_filters(self, options):
        statuses = ["QUEUED", "RUNNING", "SUCCEEDED", "FAILED", "BLOCKED", "INTERRUPTED", "CANCELLED"]
        while True:
            field = self.ui.menu("Filtros de Jobs", [
                ("project", "Proyecto"), ("resource", "Recurso"), ("state", "Estado"),
                ("since", "Periodo"), ("back", "Aplicar filtros")])
            if field in (None, "back"):
                return options
            values = {"project": list(self.status().get("projects", {})),
                      "resource": ["workspace", "remote-wsl", "disposable"], "state": statuses,
                      "since": ["Última hora", "Últimas 24 horas", "Últimos 7 días"]}[field]
            selected = self.ui.menu("Filtrar " + field, [("all", "Todos")] + [(value, value) for value in values])
            if selected == "all":
                options[field] = None
            elif selected:
                if field == "since":
                    hours = {"Última hora": 1, "Últimas 24 horas": 24, "Últimos 7 días": 168}[selected]
                    selected = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
                options[field] = selected
