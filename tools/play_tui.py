"""Interactive Google Play operations. Only named identity pairs persist."""
from argparse import Namespace
import json
import os
from pathlib import Path

TITLE = "Google Play"
GUIDE = (
    "1. Conecta la cuenta de origen en Integraciones → Google Cloud CLI.",
    "2. En Google Cloud revisa las APIs IAM Service Account Credentials y Google Play Android Developer.",
    "https://developers.google.com/android-publisher/getting_started",
    "3. Crea o elige una cuenta de servicio dedicada. No descargues claves JSON.",
    "Comprueba que el origen tenga Service Account Token Creator solo sobre esa cuenta de servicio.",
    "https://cloud.google.com/iam/docs/create-short-lived-credentials-direct",
    "4. Play Console → Usuarios y permisos. Invita al correo de servicio solo para la app elegida.",
    "Ver información de la app (lectura). Para distribuir, Lanzar apps para segmentos de prueba.",
    "https://support.google.com/googleplay/android-developer/answer/9844686",
    "5. Verifica identidad y consulta el track. No se modifican roles ni se prueban escrituras.",
)


def read_profiles(provider, path):
    if not os.path.lexists(path):
        return {}
    if not provider.owned_directory(path.parent, private=True):
        raise PermissionError
    rows = json.loads(provider.private_provider_bytes(path) or b"null")
    if not isinstance(rows, list):
        raise ValueError
    profiles = {}
    for row in rows:
        if (not isinstance(row, list) or len(row) != 3 or not isinstance(row[0], str)
                or not provider.native_profile_name(row[0], "") or row[0] in profiles
                or not provider.play_identity_valid(row[1], row[2])):
            raise ValueError
        profiles[row[0]] = (row[1], row[2])
    return profiles


def save_profiles(provider, path, previous, updated):
    content = json.dumps([[key, *pair] for key, pair in updated.items()])
    if (len(content) > 65536 or any(os.path.lexists(p / ".git") for p in path.parents)
            or not provider.owned_directory(path.parent, create=True, private=True)):
        raise PermissionError
    with provider.private_lock(path.parent / ".profiles.lock"):
        if read_profiles(provider, path) != previous:
            raise BlockingIOError
        provider.write_private_provider_file(path, lambda stream: stream.write(content))


def manual_identity(ui, provider):
    accounts = provider.gcloud_accounts(cwd="/")
    if not accounts:
        ui.show(TITLE, ["Revisa la instalación y las cuentas de Google Cloud CLI."])
        return
    account = (next(iter(accounts)) if len(accounts) == 1 else
               ui.menu("Cuenta de origen de gcloud", [(email, email) for email in accounts]))
    if account not in accounts:
        return
    service = ui.entry("Correo de la cuenta de servicio de Play")
    if not service:
        return
    if provider.play_identity_valid(account, service):
        return account, service
    ui.show(TITLE, ["Revisa el correo de la cuenta de servicio de Play."])


def identity_lines(pair):
    return [f"Origen: {pair[0]}", f"Cuenta de servicio: {pair[1]}"]


def identity(ui, provider, manage=False):
    path = Path.home() / ".config/project-os/play/profiles.json"
    try:
        profiles = read_profiles(provider, path)
        if not manage and not profiles:
            return manual_identity(ui, provider)
        options = [(key, f"{key} · {account} → {service}") for key, (account, service) in profiles.items()]
        options.append(("+", "Crear perfil" if manage else "Usar una identidad sin guardar"))
        key = ui.menu("Perfiles de Google Play", options + [(None, "Volver")],
                      descriptions=["Se guardan solo el nombre y los dos correos. Sin destino predeterminado."])
        if key is None:
            return
        if not manage:
            return manual_identity(ui, provider) if key == "+" else profiles.get(key)
        updated = profiles.copy()
        if key == "+":
            action = "Crear"
            key = ui.entry("Nombre del perfil (letras, números, punto, guion o guion bajo)")
            if not key:
                return
            if not provider.native_profile_name(key, "") or key in profiles:
                ui.show(TITLE, ["Usa un nombre válido y disponible de hasta 64 caracteres."])
                return
        else:
            action = ui.menu(key, [("Editar", "Editar identidad"), ("Eliminar", "Eliminar perfil local"),
                                   (None, "Volver")], descriptions=identity_lines(profiles[key]))
            if not action:
                return
        lines = ["Solo cambia la referencia local. Se conservan las credenciales y permisos."]
        if action == "Eliminar":
            lines.extend(identity_lines(updated.pop(key)))
        else:
            pair = manual_identity(ui, provider)
            if not pair:
                return
            updated[key] = pair
            lines.extend(identity_lines(pair))
        if ui.confirm(f"{action} perfil · {key}", lines):
            save_profiles(provider, path, profiles, updated)
            ui.show(TITLE, ["Perfiles locales actualizados."])
    except BlockingIOError:
        ui.show(TITLE, ["Los perfiles cambiaron o están en uso. Vuelve a abrir el menú."])
    except (ValueError, OSError, RecursionError):
        ui.show(TITLE, ["Revisa el formato, propietario y privacidad de ~/.config/project-os/play/profiles.json."])


def verify(ui, provider, releases):
    pair = identity(ui, provider)
    if not pair:
        return
    info = identity_lines(pair)
    package = track = None
    if releases:
        package = ui.entry("ID de aplicación Android (packageName)")
        if not package:
            return
        track = ui.entry("Identificador del track")
        if not track:
            return
        info.extend([f"Aplicación: {package}", f"Track: {track}", "Solo se consultarán lanzamientos."])
    if not ui.confirm("Solicitar acceso temporal", info):
        return
    result, error = provider.play_verify(*pair, package, track)
    if error:
        ui.show(TITLE, [error, "Consulta la guía de configuración según la etapa indicada."])
    elif result is None:
        ui.show(TITLE, ["IAM emitió un token temporal. Acceso a aplicaciones sin comprobar."])
    else:
        ui.show(TITLE, [f"Lectura confirmada · {package} · {track}", "Permiso de publicación sin comprobar.",
                        *(result or ["Sin lanzamientos visibles."])])


def bundle(ui, provider, selector, online):
    revision = selector.project_local.managed_revision(selector.ROOT, clean=True)
    if not revision:
        ui.show(TITLE, ["Revisa la instalación gestionada de Luchtar."])
        return
    publisher = selector.load_tool("play_publish")
    verifier = selector.project_local.git_document(selector.ROOT, revision, "tools/PlayBundle.java", isolated=True)
    args = Namespace()
    if online:
        pair = identity(ui, provider)
        if not pair:
            return
        args.account, args.service_account = pair
        args.track = ui.menu("Identificador de pruebas internas",
                             [(t, t) for t in publisher.INTERNAL_TRACKS] + [(None, "Volver")],
                             descriptions=["Confirma el ID real en Play Console. No uses un track personalizado."])
        if args.track not in publisher.INTERNAL_TRACKS:
            return
    for field, label in (("aab", "Ruta absoluta del AAB firmado de distribución"),
                         ("package", "ID de aplicación Android (packageName)"),
                         ("version_code", "versionCode aprobado"),
                         ("sha256", "SHA-256 del AAB aprobado (hexadecimal en minúsculas)"),
                         ("cert_sha256", "SHA-256 del certificado de subida (minúsculas sin separadores)")):
        value = ui.entry(label)
        if not value:
            return
        if field == "aab" and (not Path(value).is_absolute() or not value.isprintable()):
            ui.show(TITLE, ["Usa una ruta absoluta válida."])
            return
        setattr(args, field, value)

    def confirm():
        return ui.confirm("Publicar en pruebas internas", [
            "Se subirá el AAB validado y se enviará la versión a Google Play para distribución a testers.",
            "Confirma autorización y ausencia de cambios pendientes. Puede invalidar otra edición.",
            *identity_lines(pair), f"Aplicación: {args.package}", f"Track: {args.track}",
            f"versionCode: {args.version_code}", f"AAB: {args.aab}", f"SHA-256: {args.sha256}",
            f"Certificado de subida: {args.cert_sha256}"])

    lines = []
    ui.progress("Validando el AAB localmente…")
    code = publisher.execute(args, provider, verifier, online=online, confirm=confirm if online else None,
                             report=lambda message, **kwargs: lines.append(message))
    if code == 0:
        lines.insert(0, "Versión publicada en pruebas internas." if online else "AAB verificado localmente.")
    elif code == 3:
        lines.insert(0, "Versión observada sin publicación confirmada. Consulta el track antes de reintentar.")
    ui.show(TITLE, lines)


def run(ui, provider, selector):
    choice = ui.menu(TITLE, [
        ("guide", "Guía de configuración y permisos"),
        ("profiles", "Administrar perfiles"),
        ("identity", "Verificar identidad · IAM"),
        ("releases", "Consultar lanzamientos y diagnosticar acceso"),
        ("check", "Validar AAB firmado · sin conexión"),
        ("publish", "Publicar en pruebas internas"),
        ("back", "Volver")], descriptions=provider.PROVIDER_GUIDANCE[TITLE])
    if choice == "guide":
        ui.show("Configurar Google Play", GUIDE)
    elif choice == "profiles":
        identity(ui, provider, manage=True)
    elif choice in ("identity", "releases"):
        verify(ui, provider, choice == "releases")
    elif choice in ("check", "publish"):
        bundle(ui, provider, selector, choice == "publish")
