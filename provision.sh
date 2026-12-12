#!/bin/sh
# Run only from a trusted administrator terminal, in a root-private directory.
set -eu
cd /
export PATH=/usr/sbin:/usr/bin:/sbin:/bin HOME=/root LC_ALL=C.UTF-8
umask 077
if [ "$(id -u)" != 0 ] || [ ! -t 0 ] || [ ! -t 1 ] || [ ! -t 2 ] ||
   ! grep -qx 'ID=ubuntu' /etc/os-release || ! grep -qx 'VERSION_ID="24.04"' /etc/os-release ||
   ! grep -qi 'microsoft.*WSL2' /proc/sys/kernel/osrelease; then
    echo 'Usa una consola administrativa local de Ubuntu 24.04 LTS en WSL2.' >&2
    exit 1
fi

if [ "$#" != 0 ]; then
    [ "$#" = 5 ] || exit 1
    # Reject a still-running VM even on a retry with an unchanged file.
    if [ "$5" -gt "$(($(date +%s) - $(cut -d. -f1 /proc/uptime) + 1))" ]; then
        echo 'Cambio global pendiente. Guarda el trabajo y reinicia la VM WSL.' >&2
        exit 1
    fi
    if [ "$1" = mirrored ] && { [ "$(wslinfo --networking-mode)" != mirrored ] ||
        ! getent ahosts api.github.com >/dev/null; }; then
        echo 'No se confirmó red mirrored con DNS. Revisa la red o prueba NAT.' >&2
        exit 76
    fi
fi

# Ubuntu normally has both. Only these two can be needed to verify the entry.
if [ ! -x /usr/bin/python3.12 ] || [ ! -s /etc/ssl/certs/ca-certificates.crt ]; then
    printf 'Se necesitan Python 3.12 y certificados de Ubuntu para verificar main. ¿Preparar con APT? [s/N] '
    read -r answer
    [ "$answer" = s ] || exit 1
    apt-get update
    apt-get install --no-install-recommends --no-upgrade -y python3.12 ca-certificates
fi
exec /usr/bin/python3.12 -ISB -c '
import configparser, hashlib, json, re, runpy, stat, subprocess, sys, tempfile, urllib.request
from pathlib import Path

repo = "codefusion-repo/project-os-v3"
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None

def get(url):
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    with client.open(url, timeout=25) as response:
        data = response.read(262145)
        if response.status != 200 or response.geturl() != url or len(data) > 262144:
            raise ValueError()
        return data

def bootstrap():
    parent = Path("/opt").lstat()
    if not stat.S_ISDIR(parent.st_mode) or parent.st_uid != 0 or parent.st_mode & 0o022:
        raise SystemExit("Se requiere /opt de root sin escritura de grupo ni de terceros.")
    sha = json.loads(get("https://api.github.com/repos/" + repo + "/git/ref/heads/main"))["object"]["sha"]
    if not re.fullmatch("[0-9a-f]{40}", sha):
        raise ValueError()
    def official(path):
        return get("https://raw.githubusercontent.com/" + repo + "/" + sha + "/" + path)

    if Path(sys.argv[1]).read_bytes() != official("provision.sh"):
        raise SystemExit("La entrada no coincide con main. Vuelve a obtenerla del remoto oficial.")
    # Use exactly the same trust anchor and policy as the public installer.
    entry = official("install.sh")
    name = "local-bridge/src/project_os_bridge/distribution.py"
    policy = official(name)
    digest = hashlib.sha256(policy).hexdigest()
    if entry.count(b"sha256(policy).hexdigest() != \"" + digest.encode() + b"\"") != 1:
        raise SystemExit("El verificador no coincide con install.sh.")
    with tempfile.TemporaryDirectory(dir="/opt") as directory:
        source = Path(directory)
        verifier = source / name
        verifier.parent.mkdir(parents=True)
        verifier.write_bytes(policy)
        gate = runpy.run_path(str(verifier))
        run, wheel = gate["evidence"](sha)
        print(f"main {sha} · CI {run} · wheel {wheel}", flush=True)
        (source / "install.sh").write_bytes(entry)
        admin = source / "wsl.py"
        code = official("tools/wsl.py")
        metadata = gate["canonical_json"]("contents/tools/wsl.py?ref=" + sha)
        oid = hashlib.sha1(b"blob " + str(len(code)).encode() + b"\0" + code).hexdigest()
        if metadata["type"] != "file" or metadata["sha"] != oid:
            raise SystemExit("El código administrativo no coincide con el blob de main.")
        admin.write_bytes(code)
        if len(sys.argv) == 2:
            launcher = official("provision.ps1")
            print("SHA256 de Luchtar.ps1 para Windows:", hashlib.sha256(launcher).hexdigest(), flush=True)
        if gate["canonical_main"]() != sha:
            raise SystemExit("main cambió durante la preparación. Repite la entrada.")
        # Only the installer needs execute permission. The operator cannot edit this source.
        for path in source.rglob("*"):
            path.chmod(0o755 if path.is_dir() or path.name == "install.sh" else 0o644)
        source.chmod(0o755)
        runpy.run_path(str(admin))["provision"](source, sha, gate["atomic_file"], sys.argv[2:])

try:
    bootstrap()
except (OSError, ValueError, KeyError, IndexError, KeyboardInterrupt, EOFError,
        configparser.Error, subprocess.SubprocessError):
    raise SystemExit("Preparación interrumpida. Revisa red, main, CI y requisitos de Ubuntu antes de repetir.") from None
' "$0" "$@"
