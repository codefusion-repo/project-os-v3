"""Administration menus for Luchtar."""
import asyncio
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
from functools import cached_property
import json
import os
import tempfile
import stat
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
MAINTENANCE_TITLES = {
    "maintenance-enable": "Habilitar mantenimiento remoto del kit",
    "maintenance-disable": "Deshabilitar mantenimiento remoto del kit",
}


def clean(value):
    return "".join(char for char in str(value) if char.isprintable())


def resource_lines(data):
    if "resources" not in data:
        return []  # A retained runtime may predate the local sampler.
    usage = data["resources"]
    if not usage:
        return ["CPU y RAM · Muestra no disponible"]

    def number(value, unit):
        if value is None:
            return "sin dato"
        return f"{value:.1f}".replace(".", ",") + " " + unit

    lines = []
    for key, label in (("bridge", "Bridge y túneles"), ("jobs", "Jobs globales")):
        cpu = number(usage[key]["cpu_percent"], "%")
        rss = number(usage[key]["rss_mib"], "MiB")
        lines.append(f"{label:<16} · CPU {cpu:>9} · RAM {rss:>12}")
    lines.append("100 % equivale a un núcleo · RAM suma RSS de procesos vivos")
    return lines


@contextmanager
def bridge_events(instance, refresh):
    """Watch atomic replacements in WSL. Only the verified admin reads their contents."""
    import ctypes
    import struct

    loop = asyncio.get_running_loop()
    names = {b"tunnel-controls.json", b"tunnel-status.json", b"tunnels.json", b"runtime-key", b"operators.json",
             b"allow-browser", b"allow-remote-maintenance", b"active.json"}
    header = struct.Struct("iIII")

    last_browser = 0.0

    def changed():
        nonlocal last_browser
        data = os.read(fd, 65536)
        offset = 0
        while offset < len(data):
            wd, _, _, size = header.unpack_from(data, offset)
            offset += header.size
            name = data[offset:offset + size].rstrip(b"\0")
            if name == b"browser-observation.json" and loop.time() - last_browser >= 5:
                last_browser = loop.time()
                refresh.set()
            elif wd == -1 or name in names:
                refresh.set()
                return
            offset += size

    fd = -1
    try:
        libc = ctypes.CDLL(None)
        fd = libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
        # Close-write, moved-from/to, create and delete. Ignore reads and unrelated Job traffic.
        mask = 0x008 | 0x040 | 0x080 | 0x100 | 0x200
        if fd >= 0:
            watches = [libc.inotify_add_watch(fd, os.fsencode(instance / folder), mask)
                       for folder in ("state", "service", "service/maintenance")]
            if max(watches) < 0:
                raise OSError("Bridge files unavailable")
            loop.add_reader(fd, changed)
    except (AttributeError, OSError, NotImplementedError):
        if fd >= 0:
            os.close(fd)
        fd = -1
    try:
        yield 15 if fd >= 0 else 3  # Also reconcile systemd transitions without a file event.
    finally:
        if fd >= 0:
            loop.remove_reader(fd)
            os.close(fd)


class Terminal:
    def menu(self, title, options, *, descriptions=(), multiple=False, selected=(), review_scope=False,
             dismiss=False, focus=None, actions=(), live=None, shortcuts=(), watch=None):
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
            with (watch(refresh) if watch else nullcontext(2)) as interval:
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
                                         len(updated) - 1 if watch else 0)
                        pinned, descriptions, options = new_pinned, new_descriptions, updated
                        first_detail = -len(descriptions)
                        index = max(index, first_detail)
                        app.invalidate()
                    try:
                        await asyncio.wait_for(refresh.wait(), timeout=interval)
                        if watch:
                            await asyncio.sleep(0.15)  # Coalesce one burst of atomic writes.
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

    def markdown(self, title, default):
        keys = KeyBindings()

        @keys.add("c-s")
        def accept(event):
            event.app.exit(result=event.app.current_buffer.text)

        @keys.add("c-g")
        def cancel(event):
            event.app.exit(result=None)

        try:
            return prompt(title + " · Ctrl+S revisar · Ctrl+G cancelar\n", default=default,
                          multiline=True, key_bindings=keys, style=STYLE, enable_open_in_editor=False)
        except (EOFError, KeyboardInterrupt):
            return None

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


ADB_STATUS = {
    "READY": "Conectado", "OFFLINE": "Sin conexión", "WAITING_DEVICE": "Ausente",
    "RSA_PENDING": "Autoriza la depuración USB en el teléfono",
    "AMBIGUOUS": "Destino ambiguo", "UNSTABLE": "Cambió el transporte",
    "UNAVAILABLE": "No disponible", "PENDING": "Inventario USB pendiente",
}


def phone_status(devices, usb, inventory, *, verify=False):
    with usb.enrollment() as current:
        if current is None:
            return None
        if inventory is None:
            return "Servidor ADB no disponible"
        try:
            status = devices.phone(inventory, current, usb.read_hint(current), verify=verify)
        except (OSError, ValueError):
            return "No se pudo verificar el transporte USB"
    return ADB_STATUS[status]


def emulator_key(name, observation):
    return f"{name}/{observation.transport}"


def verify_device(devices, usb, key):
    try:
        inventory = devices.query(b"host:devices-l")
    except OSError:
        return "No se pudo consultar el servidor ADB. Comprueba ADB en Windows."
    if key == "phone":
        status = phone_status(devices, usb, inventory, verify=True)
        return "Teléfono USB · " + (status or "Sin registro")
    for name, state in devices.emulators(inventory).items():
        if key == emulator_key(name, state):
            return emulator_status(name, state)
    return "El emulador cambió o se desconectó. Revisa la lista."


ADB_UNAVAILABLE = "Servidor ADB no disponible. Comprueba ADB en Windows."


def adb_devices(devices, usb):
    # The native adb client can replace the Windows server. Poll only its read API.
    try:
        inventory = devices.query(b"host:devices-l")
    except OSError:
        inventory = None
    options = []
    try:
        phone = phone_status(devices, usb, inventory)
    except (OSError, ValueError):
        summary = "Registro USB sin verificar"
    else:
        summary = "Teléfono USB · " + (f"Registrado · {phone}" if phone else "Sin registro")
        if phone is None:
            options.append(("usb-add", "Agregar dispositivo"))
        else:
            options.extend([("phone", "Verificar conexión USB"),
                            ("usb-remove", "Desconectar dispositivo — Retirar el registro USB")])
    emulators = None if inventory is None else devices.emulators(inventory)
    return summary, options, emulators


def emulator_status(name, state):
    return f"Emulador · {name} · {ADB_STATUS[state.status]}"


def qa_devices(devices, usb):
    phone, _, emulators = adb_devices(devices, usb)
    if emulators is None:
        return [phone, ADB_UNAVAILABLE]
    if not emulators:
        return [phone, "Emulador · No detectado"]
    lines = [phone]
    if len(emulators) > 1:
        lines.append("Para probar en un emulador, deja solo uno abierto.")
    lines.extend(emulator_status(name, state) for name, state in emulators.items())
    return lines


def adb_menu(devices, usb, installed):
    summary, options, emulators = adb_devices(devices, usb)
    for name, state in (emulators or {}).items():
        options.append((emulator_key(name, state), emulator_status(name, state)))
    count = ADB_UNAVAILABLE if emulators is None else f"Emuladores detectados · {len(emulators)}"
    info = [summary, count, state_row("Herramienta", installed)]
    options.append(("configure", "Conectar por TCP"))
    if installed == "Instalado":
        options.extend([("verify", "Verificar otro transporte"), ("disconnect", "Desconectar TCP")])
    options.append(("versions", "Consultar versiones — adb · Instalar o actualizar"))
    return info, options


class Administration:
    def __init__(self, selector, providers, *, ui=None):
        self.load_tool = selector.load_tool
        self.local = selector.project_local
        self.memory_command = selector.memory_command
        self.verified_methodology = getattr(selector, "verified_methodology", None)
        self.admin_command = getattr(selector, "admin_command", None)
        self.root = selector.ROOT
        # Keep the verified predicate for this TUI session, not a mutable path.
        self.installation_pending = selector.load_tool(
            "maintenance_guard", relative="local-bridge/src/project_os_bridge/maintenance_guard.py"
        ).installation_pending
        self.checkout_origin = selector.load_tool(
            "checkout_identity", relative="local-bridge/src/project_os_bridge/checkout_identity.py"
        ).checkout_origin
        self.providers = providers
        self.ui = ui or Terminal()
        self.instance = Path.home() / ".project-os-bridge"

    def python(self):
        return self.providers.bridge_runtime(self.root)

    def query(self, *args):
        if args[0] == "memory":
            return self.providers.query_json(self.memory_command(*args[1:]))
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
            error = (self.service_message(result["reason"]) if result.get("reason") else
                     "Cambio sin confirmar. Revisa los túneles y su estado actual.")
            self.ui.show("Local Bridge", ["Cambio guardado." if ok else error])
            return ok
        if python and args[0] in ("start-service", "recover-reconnect", "pause"):
            recovery = args[0] == "recover-reconnect"
            rc, result = self.providers.bridge_local(self.root, self.instance, *args, python=python)
            pause = args[0] == "pause"
            expected = "fence_withdrawn" if recovery else "paused" if pause else "started"
            success = rc == 0 and result.get("state") == expected
            message = self.service_message(result.get("reason")) if result.get("state") == "deferred" else None
            outcome = ("Parada confirmada y acceso retirado. Concede acceso de nuevo por túnel." if recovery else
                       "Servicio detenido. Permisos conservados." if pause else
                       "Servicio iniciado. Verifica el estado de los túneles.")
            self.ui.show("Local Bridge", [message or (outcome if success else
                         "Resultado sin confirmar. Comprueba el servicio y si hay una recuperación pendiente.")])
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
        actions = {"codex": lambda: self.open_agent("Codex"), "claude": lambda: self.open_agent("Claude Code"),
                   "agy": lambda: self.open_agent("Antigravity CLI"),
                   "projects": self.projects, "methodology": self.methodology, "integrations": self.integrations,
                   "diagnostics": self.diagnostics, "jobs": self.monitor, "qa": self.android_qa, "update": self.update}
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
                ("codex", "Abrir Codex — Trabajar en un proyecto de Ubuntu"),
                ("claude", "Abrir Claude Code — Trabajar en un proyecto de Ubuntu"),
                ("agy", "Abrir Antigravity CLI — Trabajar en un proyecto de Ubuntu"),
                ("projects", "Proyectos — Gestionar la memoria de los agentes"),
                ("methodology", "Project OS — Editar o restaurar la metodología local"),
                ("integrations", "Integraciones — Instalar y conectar proveedores"),
                ("diagnostics", "Entorno y diagnóstico — Comprobar herramientas, seguridad y servicios"),
                ("jobs", "Job Monitor — Consultar ejecuciones y resultados"),
                ("qa", "QA Android — Instalar Luchtar QA y gestionar sesiones"),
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

    def methodology(self):
        title = "Project OS"
        if "PROJECT_OS_JOB_EVIDENCE" in os.environ or not self.verified_methodology:
            self.ui.show(title, ["Abre el editor desde la consola local de Luchtar."])
            return
        try:
            editor = self.load_tool("methodology_editor")
            store = self.load_tool("methodology_store",
                                   relative="local-bridge/src/project_os_bridge/methodology_store.py")
            editor.edit(self.ui, store, self.verified_methodology)
        except (OSError, ValueError) as exc:
            message = {
                "METHODOLOGY_CONCURRENT_EDIT": "Otra sesión guardó cambios. Vuelve a abrir el editor.",
                "METHODOLOGY_BASE_CHANGED": "Cambió la base. Vuelve a abrir el editor para comparar.",
                "METHODOLOGY_LIMIT": "El documento supera el límite de 64 KiB.",
                "METHODOLOGY_EMPTY": "El documento no puede quedar vacío.",
            }.get(str(exc), "No se confirmó la edición. Comprueba la instalación y la copia privada antes de reintentar.")
            self.ui.show(title, [message])

    def agent_folder(self, name):
        repos, _ = self.project_candidates()
        options = [(repo, f"{repo} · {path}") for repo, path in repos.items()]
        info = [f"Elige una carpeta de confianza. {name} podrá editar el proyecto y conectarse a internet."]
        if name == "Codex":
            info.append("También podrá actualizar la configuración local de Google Cloud, Firebase, Netlify y Sentry.")
        else:
            info.append("Al elegir el proyecto, permites a esta CLI consultar su memoria con tus aprobaciones.")
            if name == "Antigravity CLI":
                info.append("Al abrir, Antigravity recibe la instrucción inicial de Terminal Agent y puede consumir cuota.")
        info.append("Los datos que compartas pueden salir del equipo. Al salir volverás al menú.")
        choice = self.ui.menu("Abrir " + name, options + [
            ("start", "Abrir ~/MiProyecto — Crear la carpeta si falta"),
            ("manual", "Elegir otra carpeta de Ubuntu"), ("back", "Volver")], descriptions=info)
        if choice in (None, "back"):
            return None
        if choice == "manual":
            value = self.ui.entry("Carpeta del proyecto", paths=True)
            if not value:
                return None
        else:
            value = Path.home() / "MiProyecto" if choice == "start" else repos[choice]
        try:
            folder = self.local.path(value)
            if choice == "start":
                folder.mkdir(mode=0o700, exist_ok=True)
            if (not folder.is_dir() or folder in (Path("/"), Path.home())
                    or self.local.installation_resource(folder, self.root)):
                raise ValueError()
            return folder
        except (OSError, ValueError):
            self.ui.show("Abrir " + name, ["Elige una carpeta de trabajo disponible fuera de la instalación."])
            return None

    @cached_property
    def agents(self):
        return self.load_tool("terminal_agents")

    def open_agent(self, name):
        folder = self.agent_folder(name)
        if folder is None:
            return
        tools = self.providers
        provider = tools.NATIVE[name]
        try:
            revision = self.local.managed_revision(self.root, clean=True)
            command = self.agents.interactive(name, tools, self.local, self.root, revision)
        except (OSError, ValueError):
            self.ui.show("Abrir " + name, ["No se pudo verificar Terminal Agent. Revisa la instalación de Luchtar."])
            return
        if not shutil.which(provider["tool"]) and not tools.prepare_native_tool(
                name, provider, self.ui, run=tools.probe, launch=tools.execute, which=shutil.which):
            return
        if name in tools.TERMINAL_AGENTS and not tools.agent_session(provider, lambda args: tools.probe(args, cwd="/")):
            self.ui.show(name, [f"Sesión sin confirmar. Ve a Integraciones → {name} → Iniciar sesión."])
            return
        self.ui.clear()
        env = tools.terminal_environment()
        env["LUCHTAR_TERMINAL_AGENT"] = provider["tool"]
        for key in ("LUCHTAR_CONSOLE", "PROJECT_OS_JOB_EVIDENCE", "LUCHTAR_MEMORY_BINDING"):
            env.pop(key, None)
        try:
            code = tools.execute(command, cwd=folder, env=env)
        except KeyboardInterrupt:
            return
        except OSError:
            code = 1
        if code:
            self.ui.show("Abrir " + name, [f"{name} terminó con un error. Revisa Integraciones → {name} → Verificar."])

    def agent_settings(self, name):
        tools = self.providers
        provider = tools.NATIVE[name]
        tool = provider["tool"]
        while True:
            version = tools.binary_version(tool, tool) if shutil.which(tool) else None
            try:
                permissions = self.agents.grants(tools, tool)
            except (OSError, ValueError, KeyError, TypeError):
                self.ui.show(name, ["Permisos de delegación ilegibles. Revisa ~/.config/project-os/delegations."])
                return
            info = [state_row("Versión", version or "Sin confirmar"),
                    state_row("Delegaciones de ChatGPT", str(len(permissions)) + " permisos por proyecto"),
                    "Verifica la sesión y consulta la cuota. La apertura interactiva no crea un Job.",
                    *tools.PROVIDER_GUIDANCE[name]]
            options = [("install", "Instalar — Usar el instalador oficial")]
            if version:
                options = [("login", "Iniciar sesión — Reutilizar el acceso disponible"),
                           ("verify", "Verificar — Comprobar la sesión nativa"),
                           ("logout", "Cerrar sesión — Desconectar esta CLI"),
                           ("update", "Actualizar — Usar el actualizador oficial")]
            if permissions or version:
                options.append(("delegate", "Delegaciones de ChatGPT — Autorizar o retirar por proyecto"))
            choice = self.provider_menu(name, options, info)
            if choice in (None, "back"):
                return
            try:
                if choice == "install":
                    tools.prepare_native_tool(name, provider, self.ui, run=tools.probe,
                                              launch=tools.execute, which=shutil.which)
                elif choice == "verify":
                    tools.native_verify(name, provider, self.ui, root="/")
                elif choice == "delegate":
                    self.agents.change_permission(tools, name, self.ui, permissions, self.query("memory", "projects"))
                else:
                    self.change_agent_session(name, choice)
            except (KeyboardInterrupt, EOFError, OSError, ValueError, subprocess.SubprocessError):
                self.ui.show(name, ["Operación sin confirmar. Verifica el estado antes de reintentar."])

    def change_agent_session(self, name, action):
        tools = self.providers
        provider = tools.NATIVE[name]
        tool = provider["tool"]
        if action == "login" and tools.agent_session(provider, lambda args: tools.probe(args, cwd="/")):
            self.ui.show(name, ["La sesión ya está disponible. Se conserva el acceso actual."])
            return
        labels = {"logout": "Cerrar sesión", "login": "Iniciar sesión", "update": "Actualizar"}
        if not self.ui.confirm(labels[action] + " · " + name, [
                "La acción afecta a la CLI de este usuario de Ubuntu y desactiva sus nuevas delegaciones.",
                "Completa el flujo oficial en la terminal. No compartas códigos ni enlaces de acceso."]):
            return
        status = self.status()
        if (status.get("unavailable") or status.get("mutation_reason") or status.get("jobs_unverified")
                or status.get("active_jobs") or status.get("unconfirmed_process_trees")
                or (os.path.lexists(self.instance) and status.get("prepared") is not False
                    and (status.get("active_jobs") != 0 or status.get("unconfirmed_process_trees") != 0))):
            self.ui.show(name, ["Hay Jobs activos o sin verificar. Revisa Job Monitor antes de cambiar la sesión."])
            return
        self.agents.save_grants(tools, tool, None, {})
        argv = [tool, "update"] if action == "update" else list(provider[action])
        self.ui.clear()
        if tools.execute(argv, cwd=Path.home()):
            self.ui.show(name, ["No se confirmó el cambio. Revisa la versión y la sesión antes de reintentar."])
        elif action == "login":
            tools.native_verify(name, provider, self.ui, root="/")
        elif action == "logout":
            self.ui.show(name, ["La CLI completó el cierre. Comprueba el estado con Verificar."])

    @cached_property
    def provider_skills(self):
        try:
            return self.load_tool("provider_skills")
        except (OSError, ValueError):
            return None

    def provider_menu(self, name, options, info, *, refresh=None):
        # Returning from a connection refreshes the offer without another login or a modal.
        guides = self.provider_skills
        while True:
            label = guides.offer(name) if guides else "No disponibles · revisa la instalación"
            tail = [("skills", "Guías oficiales — " + label)]
            if name == "Google Cloud CLI":
                tail.append(("play-skills", "Guías oficiales de Google Play"))
            tail.append(("back", "Volver"))

            async def live(focus):
                details, rows = await refresh(focus)
                return details, rows + tail

            choice = self.ui.menu(name, options + tail, descriptions=info, live=live if refresh else None)
            if choice not in ("skills", "play-skills"):
                return choice
            if guides:
                guides.manage("Google Play" if choice == "play-skills" else name, self.providers, self.ui)
            else:
                self.ui.show(name, ["No se pudo verificar el gestor de guías de Luchtar."])

    def integrations(self):
        details = {"Git y GitHub": "Identidad Git y sesión GitHub CLI",
                   "Codex": "Agente CLI opcional",
                   "Claude Code": "Agente de Anthropic",
                   "Antigravity CLI": "Agente de Google",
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
            choice = self.provider_menu("Sentry", options, info)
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

    def adb_module(self, name):
        return self.load_tool(name, relative=f"local-bridge/src/project_os_bridge/{name}.py")

    def hold_adb_change(self, action):
        """Windows closes stdin after the USB operation. No prompts under the lock."""
        usb = self.adb_module("android_usb")
        with self.adb_disconnect_guard() as idle:
            if not idle:
                return 1
            with usb.enrollment(reserve=True) as current:
                if (current is None) != (action == "add"):
                    return 1
                sys.stdout.buffer.write(b".")
                sys.stdout.buffer.flush()
                sys.stdin.buffer.read(1)
        return 0

    def adb(self):
        devices = self.adb_module("android_devices")
        usb = self.adb_module("android_usb")
        provider = self.providers.NATIVE["ADB"]
        while True:
            installed = self.providers.native_detect(provider)

            async def refresh(_focus):
                return await asyncio.to_thread(adb_menu, devices, usb, installed)

            info, options = adb_menu(devices, usb, installed)
            choice = self.provider_menu("ADB", options, info, refresh=refresh)
            if choice in (None, "back"):
                return
            try:
                if choice == "versions":
                    self.versions("ADB", provider)
                elif choice == "phone" or choice.startswith("emulator-"):
                    self.ui.show("ADB", [verify_device(devices, usb, choice)])
                elif choice in ("usb-add", "usb-remove"):
                    self.request_usb_change(choice)
                elif choice == "disconnect":
                    self.providers.native_disconnect("ADB", provider, self.ui, root=self.root,
                                                     adb_guard=self.adb_disconnect_guard)
                elif choice == "verify":
                    self.providers.native_verify("ADB", provider, self.ui, root=self.root)
                elif choice == "configure":
                    self.providers.native_setup("ADB", provider, self.ui, root=self.root)
            except (KeyboardInterrupt, EOFError):
                self.ui.command_result("ADB", ["Operación cancelada."])
            except (OSError, ValueError, subprocess.SubprocessError):
                self.ui.show("ADB", ["Operación sin confirmar. Comprueba el estado del dispositivo."])

    def request_usb_change(self, choice):
        if os.environ.get("LUCHTAR_CONSOLE") != "1":
            self.ui.show("ADB", ["Abre Luchtar desde Windows para administrar el teléfono."])
            return
        with self.adb_disconnect_guard() as idle:
            if idle:
                # Only fixed requests cross the console boundary. Windows selects
                # the physical device and rechecks Job admission after consent.
                raise SystemExit(71 if choice == "usb-add" else 72)
        self.ui.show("ADB", ["Hay Jobs activos o sin verificar. Se conserva el registro."])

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
        if name in self.providers.TERMINAL_AGENTS:
            return self.agent_settings(name)
        if name == "ADB":
            return self.adb()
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
            if vercel:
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
                if not (github or oci or gcloud or firebase or supabase or netlify or cloudflare or infisical) and name not in ("AWS CLI v2", "Vercel"):
                    options += [("verify", "Verificar — Consultar estado y sesión"),
                                ("disconnect", "Desconectar — Retirar sesión local")]
            if netlify and os.path.lexists(self.providers.netlify_reference_path()):
                options.insert(-1, ("pat", "Servicio · PAT en Infisical"))
            options.append(("versions", "Consultar versiones — " + provider["tool"] + " · Instalar o actualizar"))
            if name == "Codex":
                info.append("Sesión y permiso por proyecto independientes. Cuota sin confirmar. Abrir no crea un Job.")
                options.append(("delegate", "Delegaciones de ChatGPT — Autorizar o retirar por proyecto"))
            if github:
                options.append(("git-versions", "Consultar versiones — git · Instalar o actualizar"))
            info.extend(self.providers.PROVIDER_GUIDANCE[name])
            choice = self.provider_menu(name, options, info)
            if choice in (None, "back"):
                return
            if name == "Codex" and choice != "verify":
                try:
                    permissions = self.agents.grants(self.providers, "codex")
                    if choice == "delegate":
                        self.agents.change_permission(self.providers, name, self.ui, permissions,
                                                      self.query("memory", "projects"))
                        continue
                    if permissions:
                        self.ui.show(name, ["Retira las delegaciones de Codex antes de cambiar la sesión o la versión."])
                        continue
                except (OSError, ValueError, TypeError, KeyError, EOFError, KeyboardInterrupt):
                    self.ui.show(name, ["Permisos de Codex sin confirmar. Revisa la configuración de delegaciones."])
                    continue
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
        module = "drive_setup" if name == "Google Drive" else "resend"
        cmd = ([str(python), "-I", "-m", "project_os_bridge." + module]
               if python else self.providers.local_client(self.root, module))
        if not cmd:
            self.ui.show(name, ["No se pudo verificar el cliente. Revisa la instalación de Luchtar."])
            return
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
            options.append(("disconnect", "Desconectar — Retirar sesión local"))
            choice = self.provider_menu(name, options, descriptions)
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
            if python and module == "resend":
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

    def bridge_snapshot(self):
        status = self.status()
        if ("browser_global" not in status or not status.get("prepared") or status.get("unavailable")
                or status.get("mutation_reason")):
            return status, None
        rows = self.query("tunnels")
        # A retained runtime can still report the original {primary, extra} inventory.
        if not isinstance(rows, dict) or not all(
                isinstance(row, dict) and isinstance(row.get("name"), str) and isinstance(row.get("state"), str)
                and isinstance(row.get("enabled"), bool) and isinstance(row.get("browser"), bool)
                for row in rows.values()):
            return status, None
        return status, rows

    def service_options(self, status):
        service = status.get("service") or {}
        reason = self.service_blocker(status)
        options = []
        if not reason and "browser_global" in status:
            if service.get("active") == "active":
                options.append(("pause", "Detener servicio y conservar permisos"))
            elif service.get("active") in ("inactive", "failed"):
                options.append(("start-service", "Iniciar servicio — Mantener selección y permisos"))
        elif reason == "reconnect_fenced":
            options.append(("recover-reconnect", "Confirmar parada y retirar el bloqueo de recuperación"))
        # Withdrawal must remain reachable even without a trusted runtime.
        if status.get("unavailable") or status.get("browser_marker") or status.get("browser_enabled") or (
                status.get("prepared") and (service.get("active") != "inactive" or service.get("pending_job"))):
            options.append(("disconnect", "Detener servicio y retirar acceso" if status.get("prepared") else "Desconectar"))
        return options

    def bridge_view(self, status, rows, target, advanced):
        info = self.bridge_summary(status)
        options = []
        reason = self.service_blocker(status)
        prepared = status.get("prepared")
        back = ("back", "Volver")
        if target is not None:
            if not rows or target not in rows:
                return ["Túnel sin confirmar. Vuelve a la lista."], [back]
            info = [self.tunnel_label(target, rows[target]), info[0], *self.tunnel_access(rows[target])]
            options = [("verify-tunnel", "Verificar"), *self.tunnel_controls(status, [rows[target]]),
                       ("diagnose-tunnel", "Diagnóstico del túnel"), ("manage-tunnel", "Opciones avanzadas")]
        elif advanced:
            options.append(("diagnose", "Diagnóstico del entorno"))
            if prepared and not status.get("unavailable") and not status.get("mutation_reason"):
                # Live focus follows the action key. Opposite actions must never share one.
                key = "maintenance-disable" if status.get("maintenance_enabled") else "maintenance-enable"
                options.append((key, MAINTENANCE_TITLES[key]))
            options.extend(self.service_options(status))
        elif rows is not None:
            running = sum(row["state"] == "running" for row in rows.values())
            granted = sum(row["browser"] for row in rows.values())
            info[1] = f"{running} de {len(rows)} en ejecución · {granted} con permiso"
            if status.get("browser_connection"):
                info[1] += " · Última conexión Browser del servicio " + status["browser_connection"]
            options = [(url, self.tunnel_label(url, row)) for url, row in rows.items()]
            if not rows:
                info.append("Sin túneles registrados.")
            if len(rows) > 1:
                options.extend(self.tunnel_controls(status, list(rows.values())))
                options.append(("diagnose-tunnel", "Diagnóstico de todos los túneles"))
            options.extend([("advanced", "Opciones avanzadas"), ("add-tunnel", "Agregar túnel")])
            if len(rows) > 1:
                options.append(("verify-tunnel", "Verificar todos"))
        else:
            if status.get("unavailable"):
                info.append("Comprueba el receipt del runtime y el checkout canónico."
                            if status.get("reason") == "runtime_receipt_unverified" else
                            "Comprueba la instancia privada y la unidad systemd de usuario.")
            elif not prepared:
                options.append(("configure", "Configurar — Preparar instancia, HTTPS y túnel"))
                info.extend(self.providers.PROVIDER_GUIDANCE["Local Bridge"])
            else:
                info.append("Registro de túneles sin verificar.")
            options.append(("diagnose", "Verificar"))
            options.extend(self.service_options(status))
            if prepared and not status.get("unavailable") and not status.get("mutation_reason"):
                options.append(("advanced", "Opciones avanzadas"))
        if prepared and reason and (advanced or not rows or reason != "jobs_or_cleanup_unconfirmed"):
            info.append(self.service_message(reason))
        if (status.get("service") or {}).get("active") == "failed" and not advanced:
            info.append("Falló el servicio común. Revisa el diagnóstico antes de elegir Iniciar.")
        if reason == "maintenance_pending":
            info.append("Mantenimiento · " + str(status.get("maintenance_state") or "sin confirmar") + " · consulta Job Monitor.")
        if status.get("unconfirmed_process_trees"):
            info.append("Limpieza pendiente. Revisa Job Monitor y la unidad de usuario.")
        if target is None and not advanced:
            options.append(("versions", "Consultar versiones"))
        return info, [*options, back]

    def bridge(self, target=None, *, advanced=False):
        title = "Túnel" if target else "Opciones avanzadas · Local Bridge" if advanced else "Local Bridge"
        focus = None
        while True:
            status, rows = self.bridge_snapshot()

            async def refresh(_focus):
                nonlocal status, rows
                status, rows = await asyncio.to_thread(self.bridge_snapshot)
                return self.bridge_view(status, rows, target, advanced)

            info, options = self.bridge_view(status, rows, target, advanced)
            choice = self.ui.menu(title, options, descriptions=info, focus=focus, live=refresh,
                                  watch=lambda event: bridge_events(self.instance, event))
            if choice in (None, "back"):
                return
            focus = choice
            if choice == "versions":
                self.versions("tunnel-client", self.providers.TUNNEL)
            elif choice == "configure" and not status.get("prepared"):
                self.prepare_bridge()
            elif choice == "diagnose":
                self.diagnostics()
            elif choice == "advanced":
                self.bridge(advanced=True)
            elif rows is not None and choice in rows:
                self.bridge(choice)
            elif rows is not None and choice.endswith("-tunnel"):
                self.tunnel_action(choice, status, target, rows)
            elif choice in MAINTENANCE_TITLES:
                setting = choice.removeprefix("maintenance-")
                effect = ("Permite solicitar actualizaciones desde Browser con revisión y CI verificados."
                          if setting == "enable" else "Bloquea nuevas solicitudes de mantenimiento desde Browser.")
                if self.ui.confirm(MAINTENANCE_TITLES[choice], [effect]):
                    self.action("maintenance-access", setting)
            elif choice == "pause":
                if self.ui.confirm("Detener servicio", [
                        "Cierra los clientes y conserva su selección y permisos Browser.",
                        "Si hay Jobs pendientes, se aplaza la parada."]):
                    self.action("pause", status["revision"])
            elif choice == "start-service":
                self.start_bridge(status)
            elif choice == "recover-reconnect":
                if self.ui.confirm("Recuperar servicio", [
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
    def service_blocker(status):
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
    def service_message(reason):
        return {
            "instance_or_service_unverified": "Instancia privada o unidad systemd sin verificar.",
            "distribution_unverified": "El checkout de distribución no cumple las guardas para modificar el servicio.",
            "runtime_changed": "La revisión instalada o la barrera cambió. Vuelve a consultar el estado.",
            "reconnect_fenced": "Hay una recuperación pendiente. Confirma la parada antes de volver a dar permiso.",
            "service_transition": "El estado del servicio cambió o está en transición. Revisa la lista.",
            "maintenance_pending": "Mantenimiento en curso o sin confirmar. Operación aplazada.",
            "jobs_or_cleanup_unconfirmed": "Hay Jobs pendientes o su limpieza no está confirmada. Operación aplazada.",
        }.get(reason, "No se confirmó un estado apto para la operación.")

    def start_bridge(self, observed):
        if (observed.get("service") or {}).get("active") not in ("inactive", "failed"):
            return False
        if not self.ui.confirm("Iniciar servicio", [
                "Reutiliza la instancia HTTPS y conserva los clientes seleccionados y sus permisos Browser.",
                "Solo se inicia con la cola libre y la limpieza confirmada."]):
            return False
        status = self.status()
        reason = self.service_blocker(status)
        if not reason and status.get("revision") != observed.get("revision"):
            reason = "runtime_changed"
        if not reason and status["service"].get("active") != (observed.get("service") or {}).get("active"):
            reason = "service_transition"
        if reason:
            self.ui.show("Local Bridge", [self.service_message(reason)])
            return False
        return self.action("start-service", status["revision"])

    @staticmethod
    def tunnel_label(url, row):
        label = row["name"] or url.rsplit("/", 1)[-1]
        state = {"running": "En ejecución", "retrying": "Reintentando", "stopped": "Detenido",
                 "stopping": "Desconexión pendiente",
                 "verified": "En ejecución · HTTPS y recurso verificados",
                 "failed": "En ejecución · Falló la verificación HTTPS"}.get(row["state"], "Sin confirmar")
        return label + " · " + state + (" · Browser autorizado" if row["browser"] else " · Browser sin acceso")

    @staticmethod
    def tunnel_access(row):
        if "configured" not in row:
            return []  # Retained runtime.
        kind = "configurable" if row["configured"] else "principal"
        lines = [f"Identidad {kind} · {row['issuer']} · {row['subject']}"]
        operator = row["operator"]
        if operator and operator["revoked"]:
            lines.append("Acceso revocado en todos sus túneles")
        if operator and operator["restricted"]:
            projects = [repr(path) + (" · socket disponible" if path in operator["prepared"]
                                     else " · pendiente de preparación")
                        for path in operator["projects"]]
            lines.extend(["Restringido · Linux " + operator["linux_user"] + " · Sin administración",
                          "Proyectos · " + (", ".join(projects) or "Ninguno"),
                          "Integraciones autorizadas, inactivas sin perfil aislado · "
                          + (", ".join(operator["integrations"]) or "Ninguna")])
            if operator.get("github_ready"):
                lines.append("GitHub · Perfil separado para consultar issues. Se valida en cada consulta.")
        else:
            lines.append("Compartido · Cuenta Linux principal, proyectos y credenciales compartidos")
        return lines

    def tunnel_controls(self, status, rows):
        many = len(rows) > 1
        service = (status.get("service") or {}).get("active")
        live = service == "active"
        reason = self.service_blocker(status)
        if reason and not (live and reason == "jobs_or_cleanup_unconfirmed" and not status.get("reconnect_fenced")):
            return []
        options = []
        revoked = any((row.get("operator") or {}).get("revoked") for row in rows)
        if not revoked and service in ("active", "inactive", "failed") and all(
                row["state"] == "stopped" and not row["enabled"] for row in rows):
            options.append(("start-tunnel", "Iniciar todos" if many else "Iniciar"))
        elif live and all(row["enabled"] and row["state"] in ({"running"} if many else {"running", "retrying"})
                          for row in rows):
            options.append(("stop-tunnel", "Detener todos" if many else "Detener"))
        if all(row["browser"] for row in rows):
            options.append(("revoke-tunnel", "Quitar permiso a todos" if many else "Quitar permiso"))
        elif not revoked and not any(row["browser"] for row in rows) and (not reason or status.get("browser_global")):
            options.append(("grant-tunnel", "Conceder permiso a todos" if many else "Conceder permiso"))
        return options

    def shared_service_report(self):
        result = self.query("diagnostics", "service") or {}
        if result.get("status") != "observed":
            return ["Servicio compartido sin verificar."]
        service = result["data"]
        lines = [state_row("Servicio compartido", service.get("active", "Sin confirmar"))]
        lines.extend(resource_lines(service))
        supervisor = service.get("supervisor") or {}
        if supervisor.get("status") != "observed":
            lines.append("Sin eventos confirmados del supervisor.")
        else:
            stage = supervisor.get("last_startup_stage")
            failure = supervisor.get("last_worker_failure")
            exit_info = supervisor.get("last_bridge_exit")
            if stage:
                lines.append("Última fase de fallo en este arranque · " + stage)
            if failure:
                phase = {"readiness": "preparación", "dispatch": "despacho"}.get(failure.get("phase"), "sin fase")
                reason = {"sqlite_busy": "SQLite ocupado", "database": "error de base de datos",
                          "io": "error de entrada o salida", "internal": "error interno"}
                cause = reason.get(failure.get("kind"), "causa sin confirmar")
                lines.append(f"Último fallo del worker · {phase} · {cause}")
            if exit_info:
                lines.append(f"Última salida del Bridge · {exit_info['phase']} · código {exit_info['code']}")
        return lines

    def tunnel_report(self, target, *, diagnose):
        rows = self.query("verify-tunnel", *([target] if target else []))
        lines = []
        for url, row in (rows or {}).items():
            if target and target != url:
                continue
            lines.append(self.tunnel_label(url, row))
            if diagnose:
                advice = {
                    "stopped": "Con el servicio disponible, inicia el túnel para comprobar HTTPS.",
                    "stopping": "Espera a que termine de detenerse el cliente.",
                    "retrying": "Revisa la salida de red y la clave del cliente.",
                    "failed": "Revisa la CA local, la vigencia del certificado y la URL MCP.",
                    "verified": ("Comprueba health desde la cuenta de ChatGPT correspondiente." if row["browser"]
                                 else "Concede permiso si quieres habilitar Browser."),
                }
                lines.append("  " + advice.get(row["state"], "Revisa la unidad en el diagnóstico del entorno."))
        if not lines:
            lines.append("Estado sin confirmar. Revisa el servicio en Opciones avanzadas.")
        elif not diagnose:
            lines.append("Comprueba la conexión remota con health desde cada cuenta de ChatGPT.")
        if diagnose:
            lines.extend(["", *self.shared_service_report()])
        self.ui.show("Diagnóstico de túneles" if diagnose else "Verificar", lines)

    def tunnel_action(self, choice, status, target, rows):
        if choice in ("verify-tunnel", "diagnose-tunnel"):
            self.tunnel_report(target, diagnose=choice == "diagnose-tunnel")
            return
        if target and target not in rows:
            self.ui.show("Túneles", ["Túnel sin confirmar. Vuelve a la lista."])
            return
        if choice == "manage-tunnel":
            row = rows[target]
            operator = [("operator-tunnel", "Permisos y revocación del operador")] if row.get("operator") else []
            choice = self.ui.menu("Administrar túnel", [
                *operator,
                ("rename-tunnel", "Asignar nombre local"), ("renew-tunnel", "Renovar API key"),
                ("remove-tunnel", "Eliminar túnel"), ("back", "Volver")],
                descriptions=[self.tunnel_label(target, row), *self.tunnel_access(row)])
            if choice in (None, "back"):
                return
            if choice == "rename-tunnel":
                self.action(choice, target)
                return
        if choice in ("add-tunnel", "renew-tunnel", "remove-tunnel", "operator-tunnel"):
            self.tunnel_credentials(choice, status, target)
            return

        urls = [target] if target else list(rows)
        controls = dict(self.tunnel_controls(status, [rows[url] for url in urls]))
        if choice not in controls or (not target and len(urls) < 2):
            self.ui.show("Túneles", ["Cambió el estado. Revisa la lista."])
            return
        operation = choice.removesuffix("-tunnel")
        effect = {
            "grant": "Autoriza terminal, Jobs y evidencias con los permisos de cada operador.",
            "revoke": "Bloquea solicitudes nuevas e interrumpe Jobs de identidades distintas de la principal.",
            "start": "Inicia los clientes seleccionados con sus permisos actuales.",
            "stop": "Detiene clientes e interrumpe sus Jobs de identidades distintas de la principal.",
        }
        lines = []
        for url in urls:
            lines.append(url)
            if operation == "grant":
                lines.extend(self.tunnel_access(rows[url]))
        if self.ui.confirm(controls[choice], [*lines, effect[operation]]):
            args = urls if target else ["--all", *urls]
            self.action("control-tunnel", status["revision"], operation, *args)

    def tunnel_credentials(self, choice, status, target):
        title = {"add-tunnel": "Agregar túnel", "renew-tunnel": "Renovar API key",
                 "operator-tunnel": "Administrar operador",
                 "remove-tunnel": "Eliminar túnel"}[choice]
        active = status["service"]["active"]
        reason = self.service_blocker(status)
        if reason or active not in ("active", "inactive"):
            self.ui.show(title, [self.service_message(reason or "service_transition")])
            return
        effects = {"remove-tunnel": "Retira la clave y el permiso local. Conserva operador, proyectos e historial.",
                   "operator-tunnel": "Los cambios se aplican a todos los túneles de este operador."}
        lines = [target or "Elige la identidad WorkOS y registra la URL MCP.",
                 effects.get(choice, "Usa una clave restringida a Tunnels Read + Use. Se guardará en la instancia privada.")]
        if active == "active":
            lines.append("Se detendrá el servicio con todos sus túneles si la cola está libre. "
                         "Los permisos se conservan. Vuelve a iniciarlo al terminar.")
        if not self.ui.confirm(title, lines):
            return
        if active == "active":
            if not self.action("pause", status["revision"]):
                return
            stopped = self.status()
            if (self.service_blocker(stopped) or stopped.get("revision") != status["revision"]
                    or stopped["service"]["active"] != "inactive"):
                self.ui.show(title, ["Parada sin confirmar. Revisa el servicio antes de continuar."])
                return
        self.action(choice, *([target] if target else []))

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
                   "runtime": "Versiones y herramientas disponibles", "service": "CPU y RAM del Bridge y los Jobs",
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
                  "last_worker_failure": "Último fallo del worker",
                  "last_bridge_exit": "Última salida Bridge", "last_tunnel_exit_code": "Última salida del túnel",
                  "native_tools_available": "Herramientas en PATH", "metadata_verified": "Metadata TLS verificada",
                  "unauthenticated_401": "HTTP 401 sin credencial", "external_reachability": "Alcance remoto"}
        values = {"active": "Activo", "failed": "Error", "inactive": "Inactivo",
                  "not_prepared": "Sin preparar", "not_assessed": "No evaluado",
                  "observed": "Observado", "unavailable": "No disponible"}
        lines = resource_lines(data)
        def visit(items, depth=0):
            for key, value in items.items():
                if not depth and key == "resources":
                    continue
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

    @staticmethod
    def job_context(job):
        origin = {"chatgpt": "ChatGPT", "local": "Local"}.get(job.get("origin"))
        if not job.get("agent"):
            return origin or ""
        if job.get("agent_source") == "declared":
            return f'{origin} · {job["agent"]} (declarado)'
        requested = " / ".join(job.get("requested_" + k) or "?" for k in ("model", "effort"))
        observed = " / ".join(job.get("observed_" + k) or "sin confirmar" for k in ("model", "effort"))
        prior = job.get("preflight_effort")
        return (f'{origin or "Origen sin confirmar"} · {job["agent"]} · Pedido {requested} · Observado {observed}'
                + (f" · Esfuerzo previo {prior}" if prior else ""))

    def monitor(self):
        local = not os.path.lexists(self.instance)
        python = None if local else self.python()
        if not (self.admin_command if local else python):
            self.ui.show("Job Monitor", ["× Bridge no disponible. Verifica la instalación y su receipt."])
            return

        filters = dict(state=None, type=None, project=None, agent=None, origin=None)
        activity = False
        page_index = 0
        focus = None
        snapshot = None
        projects = {}
        types = {"terminal": "Terminal", "maintenance": "Mantenimiento"}

        def query(*args, page=None):
            if not local:
                return self.providers.bridge_query(python, self.instance, *args)
            try:
                command = self.admin_command(*args, expected_local=True)
                code, data = self.providers.probe(command, input_text=json.dumps(page) if page else None)
                return None if code else json.loads(data)
            except (OSError, ValueError):
                return None

        def refresh(focused):
            request = dict(page=page_index, focus=focused[1] if isinstance(focused, tuple) else None,
                           activity=activity, kind=filters["type"], status=filters["state"],
                           project=filters["project"])
            request.update({k: filters[k] for k in ("agent", "origin") if filters[k]})
            if local:
                return query("jobs", "--snapshot", "--page", page=request)
            # As for maintenance, use the installed admin code even after a wheel rollback.
            rc, result = self.providers.bridge_local(self.root, self.instance, "jobs", "--snapshot", "--page",
                                                      python=python, page=request)
            return None if rc else result

        errors = []

        def render():
            nav = [("refresh", "Actualizar"), ("state", "Filtrar por estado"),
                   ("type", "Filtrar por tipo"), ("project", "Filtrar por proyecto"),
                   ("agent", "Filtrar por agente"), ("origin", "Filtrar por origen"),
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
            project_name = "Todos" if project is None else project or "Sin proyecto"
            def totals(kind, title, values):
                return " · ".join([f"{title} {sum(values.values())}",
                                   *(f"{state} {values[state]}" for state in snapshot["states"][kind] if values.get(state))])

            summary = [
                f'Ocupación {reserved}/{slots} · Cola {counts.get("QUEUED", 0)} · Slots libres {max(0, slots - reserved)}',
                *resource_lines(snapshot),
                f"En ejecución {running} · Limpieza pendiente {unconfirmed}",
                totals("terminal", "Terminal global", counts),
                totals("maintenance", "Mantenimiento global", maintenance_counts),
                f'{filters["state"] or "Todos"} · {types.get(filters["type"], "Todos")} · {project_name}',
            ]
            if filters["agent"] or filters["origin"]:
                summary.append(f'Agente {filters["agent"] or "Todos"} · Origen {filters["origin"] or "Todos"}')
            if local:
                summary.append("Historial local · Las sesiones interactivas no crean Jobs.")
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
                label = job["label"] or "Ejecución"
                if details := self.job_context(job):
                    label = details + " · " + label
                context = job["cwd"] or "Global"
                if job.get("project"):
                    context = f'{job["project"]} · {context}'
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
            nonlocal snapshot, projects, errors, page_index
            page = await asyncio.to_thread(refresh, focused_key())
            errors = []
            if not page or "counts" not in page:
                if snapshot is not None:
                    errors.append("× Datos de Jobs desactualizados.")
                errors.append("× No se pudo actualizar Job Monitor. Reintenta con Actualizar.")
            else:
                snapshot = page
                page_index = page["page"]
                projects = page.get("projects", {})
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
                elif choice == "agent":
                    options = [("codex", "Codex"), ("claude", "Claude Code"), ("agy", "Antigravity CLI")]
                elif choice == "origin":
                    options = [("local", "Local"), ("chatgpt", "ChatGPT")]
                else:
                    options = [("", "Sin proyecto")]
                    options += [(name, self.project_label(name, count)) for name, count in projects.items()]
                selected = self.ui.menu("Filtrar por " + {"state": "estado", "type": "tipo", "project": "proyecto",
                                                            "agent": "agente", "origin": "origen"}[choice],
                                        [((), "Todos"), *options], focus=filters[choice] if filters[choice] is not None else ())
                if selected is not None:
                    snapshot = None
                    filters[choice] = None if selected == () else selected
                    page_index = 0
            elif isinstance(choice, tuple):
                kind, ident = choice
                if kind == "maintenance":
                    self.ui.show("Mantenimiento", self.evidence(query("jobs", "--maintenance", ident)))
                else:
                    self.job_detail(ident, query=query)

    @staticmethod
    def qa_lines(job):
        if not job:
            return ["● Sin respuesta del Bridge. Consulta Job Monitor antes de repetir."]
        info = job.get("recording")
        if info and not info.get("unverified"):
            actual = info["duration_ms"]
            requested = info.get("requested_ms")
            if requested is None:
                status = "● Sesión anterior · cobertura desconocida"
            elif actual < requested:
                status = "● Vídeo parcial · falta imagen al final del intervalo"
            else:
                status = "✓ Vídeo completo según la duración solicitada"
            lines = [status, info["package"],
                     f"Vídeo {actual / 1000:.3f} s · transcurrido {info['elapsed_ms'] / 1000:.3f} s"
                     + (f" · solicitados {requested / 1000:g} s" if requested else ""),
                     f"Eventos registrados {info['events']}"]
            if info.get("events_after_video"):
                lines.append(f"● {info['events_after_video']} eventos posteriores al vídeo en logcat.jsonl")
            lines.extend(["SHA-256 comprobado · video.mp4 · video.srt · logcat.jsonl", info["folder"]])
            return lines
        if info:
            return ["× No se pudieron comprobar los archivos de esta sesión."]
        output = job.get("log", {}).get("text", "").splitlines()
        last = output[-1] if output else ""
        if job.get("label") == "QA Android · dev.luchtar.window":
            if not job.get("terminal"):
                if job["state"] == "QUEUED":
                    return ["● Luchtar QA en cola."]
                return ["● Verificando Luchtar QA. Si falta, se está preparando la instalación.",
                        "Mantén el dispositivo desbloqueado y acepta el aviso de instalación si aparece."]
            if job["state"] == "SUCCEEDED" and last in ("HELPER_PRESENT", "HELPER_INSTALLED"):
                status = "ya estaba instalado" if last == "HELPER_PRESENT" else "instalado"
                return [f"✓ Luchtar QA {status} · huella verificada",
                        "En Android comprueba Ajustes → Accesibilidad → Luchtar QA.",
                        "Abre la app que quieras probar y pide al agente que inicie el QA asistido."]
            errors = {"HELPER_OLD": "Versión anterior verificada. Actualiza el auxiliar para grabar.",
                      "HELPER_BUILD_FAILED": "Comprueba Luchtar, JDK, Android SDK 35 y Build Tools.",
                      "HELPER_LOCKED": "Desbloquea Android 14 o posterior con el usuario principal.",
                      "HELPER_UNVERIFIED": "No se pudo verificar el auxiliar. Se conserva la instalación.",
                      "HELPER_DEVICE_CHANGED": "Cambió el destino o el paquete. Revisa el dispositivo.",
                      "HELPER_UNAVAILABLE": "Comprueba la conexión ADB y el aviso de instalación en Android."}
            return ["× Luchtar QA sin confirmar.",
                    errors.get(last, "Comprueba el estado del dispositivo y el Job antes de repetir.")]
        if job.get("terminal"):
            reason = job.get("error") or last
            if reason == "ANDROID_CONSENT_DENIED":
                return ["● Permiso rechazado. No hay grabación confirmada."]
            if reason in ("ANDROID_TIMEOUT", "ANDROID_USB_INVENTORY_PENDING"):
                return ["× Comprueba ADB en Windows y usa Integraciones → ADB → Verificar conexión USB."]
            if reason == "ANDROID_FOCUS":
                return ["× Se perdió el foco. Abre solo la aplicación elegida antes de repetir."]
            return ["× Grabación sin confirmar. Consulta la evidencia en Job Monitor."]
        if job["state"] == "QUEUED":
            return ["● En cola. Espera antes de empezar."]
        if last == "CONSENT":
            return ["● En Android elige Una sola aplicación y selecciona la app solicitada.",
                    "Si solo ofrece pantalla completa, cancela."]
        if last == "RECORDING":
            return ["● Grabando. Realiza la prueba sin cambiar de aplicación."]
        if last.startswith(("COMPLETE ", "PARTIAL ")):
            return ["● Comprobando el resultado."]
        return ["● Preparando la sesión. Mantén abierta la app."]

    def qa_session(self, query, ident):
        options = [("back", "Volver — El Job continúa si todavía está activo")]
        final = None

        async def refresh(_focus):
            nonlocal final
            if final is None:
                job = await asyncio.to_thread(query, "jobs", "--job", ident, "--stream", "stdout")
                if job and job.get("terminal"):
                    final = job
            else:
                job = final
            lines = self.qa_lines(job)
            if job and job.get("cleanup") == "unconfirmed":
                lines.append("× Limpieza sin confirmar. Consulta Job Monitor antes de repetir.")
            return lines + ["Job " + ident], options

        self.ui.menu("QA Android", options, descriptions=["● Consultando sesión…", "Job " + ident], live=refresh)

    def qa_request(self, choice, sessions):
        if choice == "helper":
            device = self.ui.menu("Instalar o verificar Luchtar QA", [
                ("usb", "Teléfono USB registrado — Verificar e instalar si falta"),
                ("emulator", "Emulador único — Verificar e instalar si falta"), ("back", "Volver")],
                descriptions=["Android 14 o posterior. Desbloquea el dispositivo.",
                              "Si falta Luchtar QA se compilará y firmará en este equipo. "
                              "Se instalará solo el auxiliar para el usuario principal.",
                              "Se conservan las instalaciones existentes. Accesibilidad se habilita manualmente.",
                              "No se grabará la pantalla."], review_scope=True)
            if device in ("usb", "emulator"):
                return ("qa-helper", device)
            return None
        packages = list(dict.fromkeys(s["package"] for s in sessions))
        package = "other"
        if packages:
            choices = [(p, p) for p in packages] + [("other", "Otro paquete"), ("back", "Volver")]
            package = self.ui.menu("Aplicación", choices)
        if package == "other":
            package = self.ui.entry("Paquete Android de la app abierta (ej. org.example.app)")
        if not package or package == "back":
            return None
        if package.startswith("-"):
            self.ui.show("QA Android", ["× Introduce el paquete de Android, por ejemplo org.example.app."])
            return None
        seconds = self.ui.menu("Duración", [(str(n), f"Grabar {n} s") for n in (30, 15, 60, 120)] +
                               [("back", "Volver")], descriptions=[
                                   package, "Vídeo sin audio y logs privados. Usa datos de prueba.",
                                   "Abre la app. Comparte solo esa aplicación cuando Android lo pida."])
        if seconds in (None, "back"):
            return None
        return ("qa-record", choice, package, seconds)

    def android_qa(self):
        python = self.python()
        if not python or not os.path.lexists(self.instance):
            self.ui.show("QA Android", ["× Comprueba la instalación del Bridge."])
            return

        def query(*args):
            return self.providers.bridge_query(python, self.instance, *args)

        devices = self.adb_module("android_devices")
        usb = self.adb_module("android_usb")
        hints = ["Sesiones asistidas de los últimos 50 Jobs.",
                 "Si ya inició la prueba un agente, abre esa sesión."]

        async def refresh(_focus):
            status = await asyncio.to_thread(qa_devices, devices, usb)
            return status + hints, options

        while True:
            recent = query("qa-recent")
            if not recent:
                self.ui.show("QA Android", ["× No se pudo consultar el historial. Comprueba el Bridge."])
                return
            sessions = recent["sessions"]
            options = [(s["job_id"], f"{s['state']} · {s['package']}") for s in recent["active"]]
            if not options:
                options.extend([("helper", "Instalar o verificar Luchtar QA"),
                                ("usb", "Grabar en el teléfono USB"), ("emulator", "Grabar en el emulador")])
            for s in sessions:
                date = s["created_at"][:19].replace("T", " ")
                options.append((s["job_id"], f"{date} UTC · {s['package']} · {s['duration_ms'] / 1000:.3f} s"))
            options.append(("back", "Volver"))
            choice = self.ui.menu("QA Android", options, live=refresh,
                                  descriptions=["Consultando dispositivos Android…"])
            if choice in (None, "back"):
                return
            if choice not in ("helper", "usb", "emulator"):
                self.qa_session(query, choice)
                continue
            request = self.qa_request(choice, sessions)
            if not request:
                continue
            result = query(*request)
            if result and result.get("job_id"):
                self.qa_session(query, result["job_id"])
            elif result and result.get("error"):
                self.ui.show("QA Android", ["× No se inició el Job · " + result["error"],
                                            "Comprueba el paquete, el servicio local, el acceso Browser y ADB."])
            else:
                self.ui.show("QA Android", ["× Sin confirmación. Consulta Job Monitor antes de repetir."])
                return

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
                result = query("jobs", "--job", ident)
                summary = self.qa_lines(result) if result and result.get("recording") else []
                if result and (details := self.job_context(result)):
                    summary.insert(0, details)
                self.ui.show("Resultado", summary + self.evidence(result))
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

    @staticmethod
    def project_label(name, count):
        return f"{name} · {count} {'repositorio' if count == 1 else 'repositorios'}"

    def projects(self):
        title = "Proyectos"
        while True:
            data = self.query("memory", "projects")
            if not data:
                self.ui.show(title, ["No se pudo abrir la memoria. Revisa la instalación de Luchtar."])
                return
            projects = data["projects"]
            local = data.get("local", False)
            if any("revision" not in item for item in projects):
                self.ui.show(title, ["Actualiza el Bridge para gestionar proyectos desde esta versión."])
                return
            options = [(i, self.project_label(item["project"], len(item["repositories"])) +
                        (" · Memoria activa" if item["active"] else " · Memoria inactiva"))
                       for i, item in enumerate(projects)]
            description = ["Todos los repositorios de un proyecto comparten una memoria."]
            if local:
                description.append("Memoria local de los agentes de terminal. Al conectar Local Bridge podrás compartir el historial con ChatGPT.")
            choice = self.ui.menu(title, [("new", "Crear proyecto"), *options, ("back", "Volver")],
                                  descriptions=description)
            if choice in (None, "back"):
                return
            if choice == "new":
                name = self.ui.entry("Nombre del proyecto")
                if not name:
                    continue
                if any(p["project"].casefold() == name.casefold() for p in projects):
                    self.ui.show(title, ["El proyecto ya existe. Selecciónalo para administrarlo."])
                    continue
                members = []
                revision = 0
                action = "edit"
            else:
                item = projects[choice]
                name = item["project"]
                members = item["repositories"]
                revision = item["revision"]
                actions = []
                if not local or not item["active"]:
                    actions.append(("bind", "Mostrar referencia de Browser Chat" if item["active"] else "Reactivar memoria"))
                actions.append(("edit", "Editar repositorios" if item["active"] else "Editar repositorios y reactivar"))
                if item["active"]:
                    actions.append(("unbind", "Desactivar memoria — Conservar el historial"))
                action = self.ui.menu(name, [*actions, ("back", "Volver")], descriptions=members)
                if action in (None, "back"):
                    continue
            paths = {}
            if action == "edit":
                paths = self.memory_checkouts(name, members)
                if paths is None:
                    continue
            verb = "unbind" if action == "unbind" else "bind"
            expected = ["--expect-revision", str(revision)]
            for repository in paths:
                expected.extend(["--expect-origin", repository])
            command = self.memory_command(verb, *expected, "--", name, *paths.values(), expected_local=local)
            rc = self.providers.execute(command)
            message = "Proyecto desactivado. Se conserva el historial."
            if verb == "bind":
                message = ("Memoria activa. Abre Codex, Claude Code o Antigravity en un repositorio seleccionado." if local else
                           "Para usar ChatGPT, copia el JSON en las instrucciones privadas del proyecto.")
            self.ui.command_result(title, [message if not rc else "Cambio sin confirmar. Revisa el mensaje anterior."])

    def project_checkout(self, value):
        folder = self.local.path(value)
        if not folder.is_dir() or self.local.installation_resource(folder, self.root):
            raise ValueError("Unavailable checkout")
        root = self.local.git_root(folder, timeout=2)
        if not root or self.local.installation_resource(root, self.root):
            raise ValueError("Unavailable checkout")
        return self.local.validate_repository(self.checkout_origin(root)), str(root)

    def project_candidates(self):
        self.ui.progress("Detectando repositorios Git…")
        try:
            paths, truncated = self.local.discover_checkouts(Path.home(), exclude=self.root, automatic=True)
        except (OSError, self.local.ProjectError):
            paths, truncated = [], True
        # Legacy folders are optional search hints. Never trust their names or memberships.
        try:
            paths.extend(item["path"] for item in self.project_entries(self.projects_path()))
        except (OSError, ValueError, RuntimeError):
            truncated = True
        choices = {}
        deadline = time.monotonic() + 5
        for path in paths:
            if time.monotonic() >= deadline or len(choices) >= 64:
                truncated = True
                break
            try:
                repository, root = self.project_checkout(path)
                choices.setdefault(repository, root)
            except (OSError, ValueError, RuntimeError):
                continue
        return choices, truncated

    def memory_checkouts(self, project_name, members):
        choices, truncated = self.project_candidates()
        selected = list(members)
        for repository in members:
            choices.setdefault(repository, None)
        summary = ["Los repositorios marcados compartirán el historial completo.",
                   "La selección reemplazará la lista completa de repositorios." if members else
                   "Se incorporarán los historiales disponibles de la 2.8. Se conservan los originales."]
        if truncated:
            summary.append("Detección parcial. También puedes ingresar una ruta.")
        while True:
            options = [(repo, f"{repo} · {path or 'Sin ruta local. Ingresa la ruta o desmarca para quitar.'}")
                       for repo, path in choices.items()]
            result = self.ui.menu(f"Repositorios del proyecto · {project_name}", options + [
                ("manual", "Ingresar ruta de repositorio"), ("save", "Guardar proyecto"), ("back", "Volver")],
                descriptions=summary, multiple=True, selected=selected, actions=("manual", "save", "back"))
            if not result or result[0] == "back":
                return None
            action, selected = result
            if action == "manual":
                value = self.ui.entry("Ruta del repositorio", paths=True)
                if not value:
                    continue
                try:
                    repository, root = self.project_checkout(value)
                except (OSError, ValueError, RuntimeError):
                    self.ui.show("Proyectos", ["Elige un checkout de trabajo con un origen de GitHub verificable."])
                    continue
                choices[repository] = root
                if repository not in selected:
                    selected.append(repository)
            elif not selected:
                self.ui.show("Proyectos", ["Elige al menos un repositorio."])
            elif any(not choices.get(repo) for repo in selected):
                self.ui.show("Proyectos", ["Ingresa la ruta de los miembros sin localizar o desmárcalos para quitarlos."])
            else:
                try:
                    if all(self.project_checkout(choices[repo]) == (repo, choices[repo]) for repo in selected):
                        return {repo: choices[repo] for repo in selected}
                except (OSError, ValueError, RuntimeError):
                    pass
                self.ui.show("Proyectos", ["La selección cambió o ya no es verificable. Vuelve a abrir el proyecto."])
                return None
