"""Explicit, application-independent publication to Google Play internal testing."""
import argparse
import hashlib
import http.client
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile


INTERNAL_TRACKS = ("internal", "qa")


class Stop(Exception):
    """Only operator-safe messages, never remote text or local paths."""


def require(ok, message):
    if not ok:
        raise Stop(message)


def prepare(args, root, folder, verifier):
    """Check the exact private copy that will be streamed, not a mutable source path."""
    require(args.aab.endswith(".aab") and re.fullmatch(r"[a-f0-9]{64}", args.sha256)
            and re.fullmatch(r"[a-f0-9]{64}", args.cert_sha256)
            and re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)+", args.package)
            and len(args.package) <= 255 and re.fullmatch(r"[1-9][0-9]{0,9}", args.version_code)
            and int(args.version_code) <= 2100000000, "Revisa paquete, versión y huellas SHA-256.")
    snapshot = folder / "approved.aab"
    fd = os.open(args.aab, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source, snapshot.open("xb") as target:
        require(stat.S_ISREG(os.fstat(fd).st_mode), "Se requiere un archivo AAB regular.")
        shutil.copyfileobj(source, target)
    with snapshot.open("rb") as stream:
        require(hashlib.file_digest(stream, "sha256").hexdigest() == args.sha256, "SHA-256 del AAB incorrecto.")

    java = root / "jdk/bin/java"
    lib = root / "android/cmdline-tools/latest/lib"
    proto = lib / "build-system/aapt2-proto/aapt2-proto.jar"
    runtime = list((lib / "external/com/google/protobuf/protobuf-java").glob("*/*.jar"))
    require(java.is_file() and proto.is_file() and len(runtime) == 1, "Revisa JDK 17 y Android SDK en Luchtar.")
    check = folder / "PlayBundle.java"
    check.write_text(verifier, encoding="utf-8")
    result = subprocess.run([java, "-cp", os.pathsep.join(map(str, (proto, runtime[0]))), check, snapshot,
                             args.package, args.version_code, args.cert_sha256], cwd=folder,
                            env={"HOME": str(folder), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
                            stdin=subprocess.DEVNULL, capture_output=True, timeout=120)
    require(result.returncode == 0 and result.stdout.strip() == b"BUNDLE_VERIFIED",
            "No se pudo verificar el manifiesto, versión, firma o certificado de subida del AAB.")
    return snapshot


def publish(args, provider, bundle, token, report):
    package = "/androidpublisher/v3/applications/" + args.package
    track, version = args.track, args.version_code
    number = int(version)
    stage = "Lectura inicial"
    committing = False

    def request(path, **kwargs):
        return provider._https_json("https://androidpublisher.googleapis.com", path,
                                    token=token, expect_ok=True, **kwargs)

    def read():
        return provider.play_releases(request(f"{package}/tracks/{track}/releases"), track)

    try:
        for state, codes in read():
            require(number not in codes, "La versión ya figura en Play. No se vuelve a subir. Estado " + state)
            require(state == "PUBLISHED" and codes and max(codes) < number,
                    "Hay una versión posterior o una entrega pendiente. Revisa Play Console.")
        stage = "Creación de edición"
        edit = request(package + "/edits", payload={}).get("id")
        require(isinstance(edit, str) and re.fullmatch(r"[A-Za-z0-9_-]+", edit),
                "Edición sin confirmar. Revisa Play Console antes de reintentar.")
        path = f"{package}/edits/{edit}"
        stage = "Verificación del track"
        tracks = request(path + "/tracks").get("tracks")
        require(isinstance(tracks, list) and all(isinstance(t, dict) and isinstance(t.get("track"), str)
                                                for t in tracks), "Lista de tracks incompatible.")
        matches = [t for t in tracks if t["track"] in INTERNAL_TRACKS]
        require(len(matches) == 1 and matches[0]["track"] == track, "Track interno ausente o ambiguo.")
        previous = matches[0].get("releases", [])
        require(isinstance(previous, list) and len(previous) <= 1, "El track contiene varias entregas.")
        for release in previous:
            codes = release.get("versionCodes") if isinstance(release, dict) else None
            require(isinstance(codes, list) and len(codes) == 1 and isinstance(codes[0], str)
                    and codes[0].isascii() and codes[0].isdigit() and int(codes[0]) < number
                    and release.get("status") == "completed", "El track no permite una sustitución simple.")

        stage = "Subida del AAB"
        uploaded = request("/upload" + path + "/bundles?uploadType=media", method="POST", bundle=bundle)
        require(type(uploaded.get("versionCode")) is int and uploaded["versionCode"] == number
                and uploaded.get("sha256") == args.sha256, "Play devolvió un AAB o una versión distintos.")
        stage = "Asignación al track"
        destination = path + "/tracks/" + track
        release = {"status": "completed", "versionCodes": [version]}
        updated = request(destination, method="PUT", payload={"track": track, "releases": [release]})
        items = updated.get("releases")
        require(updated.get("track") == track and isinstance(items, list) and len(items) == 1
                and isinstance(items[0], dict) and all(items[0].get(k) == v for k, v in release.items()),
                "Play no confirmó la asignación exacta.")
        stage = "Validación"
        require(request(path + ":validate", method="POST").get("id") == edit, "Validación sin confirmar.")
        stage = "Commit"
        committing = True
        committed = request(path + ":commit?changesInReviewBehavior=ERROR_IF_IN_REVIEW", method="POST")
        if committed.get("id") != edit:
            raise ValueError
        stage = "Lectura posterior"
        for state, codes in read():
            if number in codes:
                report(f"PLAY_INTERNAL_VERSION_OBSERVED {version} {state} {args.sha256}")
                return 0 if state == "PUBLISHED" else 3
        raise Stop("Commit recibido. Versión todavía sin confirmar. Consulta el track antes de reintentar.")
    except (OSError, http.client.HTTPException, ValueError, RecursionError) as exc:
        if committing and stage == "Commit":
            # Never repeat a write after an ambiguous response.
            try:
                for state, codes in read():
                    if number in codes:
                        report(f"PLAY_INTERNAL_RECONCILIATION {version} {state}")
            except (OSError, http.client.HTTPException, ValueError, RecursionError):
                pass
        raise Stop(provider.play_error(stage, exc) + " Revisa Play Console antes de reintentar.") from None


def command(argv, provider, verifier):
    parser = argparse.ArgumentParser(prog="luchtar play " + argv[0], allow_abbrev=False)
    online = argv[0] == "--publish-internal"
    for name in ("aab", "package", "version-code", "sha256", "cert-sha256"):
        parser.add_argument("--" + name, required=True)
    if online:
        parser.add_argument("--account", required=True)
        parser.add_argument("--service-account", required=True)
        parser.add_argument("--track", required=True, choices=INTERNAL_TRACKS)
    flags = argv[1::2]
    if len(flags) != len(set(flags)) or any(not f.startswith("--") or "=" in f for f in flags):
        print("Usa cada opción una vez y con un valor separado.", file=sys.stderr)
        return 2
    return execute(parser.parse_args(argv[1:]), provider, verifier, online=online)


def execute(args, provider, verifier, *, online, confirm=None, report=print):
    root = provider.provider_directory()
    try:
        if online:
            require(args.track in INTERNAL_TRACKS, "Solo se admiten pruebas internas.")
        require(provider.owned_directory(root, private=True), "Revisa la instalación privada de herramientas.")
        with tempfile.TemporaryDirectory(prefix="luchtar-play-", dir="/tmp") as tmp:
            snapshot = prepare(args, root, Path(tmp), verifier)
            if not online:
                report(f"PLAY_BUNDLE_VERIFIED {args.version_code} {args.sha256}")
                return 0
            if confirm is not None and not confirm():
                report("Publicación cancelada. No se solicitó acceso a Google Play.")
                return 2
            lock = hashlib.sha256(args.package.encode()).hexdigest()
            with provider.private_lock(root / (".play-" + lock + ".lock")), snapshot.open("rb") as bundle:
                snapshot.unlink()
                token, error = provider.play_token(args.account, args.service_account, args.package, args.track)
                if error:
                    raise Stop(error)
                return publish(args, provider, bundle, token, report)
    except Stop as exc:
        message = str(exc)
    except BlockingIOError:
        message = "Otra operación está usando esta aplicación."
    except (OSError, subprocess.SubprocessError):
        message = "Revisa el archivo, espacio disponible y herramientas Android de Luchtar."
    report(message, file=sys.stderr)
    return 1
