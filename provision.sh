#!/bin/sh
# Internal payload of the Windows entry, staged in a root-private directory.
set -eu
cd /
export PATH=/usr/sbin:/usr/bin:/sbin:/bin HOME=/root LC_ALL=C.UTF-8
umask 077
if [ "$(id -u)" != 0 ] || [ ! -t 0 ] || [ ! -t 1 ] || [ ! -t 2 ] ||
   ! grep -qx 'ID=ubuntu' /etc/os-release || ! grep -qx 'VERSION_ID="24.04"' /etc/os-release ||
   ! grep -qi 'microsoft.*WSL2' /proc/sys/kernel/osrelease; then
    echo 'Se requiere Ubuntu 24.04 LTS en WSL2 y preparación desde Windows.' >&2
    exit 1
fi

[ "$#" = 6 ] || exit 1
printf '%s\n' "$5" | grep -Eq '^[0-9a-f]{40}:[0-9a-f]{64}$' || exit 1
case "$6" in new|new-approved|approved:1000) ;; ""|*[!0-9]*) exit 1 ;; esac
if [ "$1" = mirrored ] && { [ "$(wslinfo --networking-mode)" != mirrored ] ||
    ! getent ahosts api.github.com >/dev/null; }; then
    echo 'No se confirmó red mirrored con DNS. Revisa la red o prueba NAT.' >&2
    exit 76
fi

# Ubuntu normally has both. Only these two can be needed to verify the entry.
if [ ! -x /usr/bin/python3.12 ] || [ ! -s /etc/ssl/certs/ca-certificates.crt ]; then
    if [ "$6" = approved:1000 ]; then
        echo 'Cambió la preparación de Ubuntu. Repite la entrada desde Windows.' >&2
        exit 1
    fi
    # We cannot yet run the verified planner. GNU ls marks extended ACLs
    # with "+" after the mode. Stop before even bootstrap APT if uncertain.
    if [ -e /etc/wsl.conf ] && ! ls -dn /etc /etc/wsl.conf | awk -v gid="$(id -g)" '
        length($1) != 10 { exit 1 }
        $1 ~ /^d/ && substr($1, 7, 1) ~ /[sS]/ { gid = $4 }
        $1 ~ /^-/ { file_gid = $4 }
        END { if (NR != 2 || file_gid == "" || file_gid != gid) exit 1 }'
    then
        echo 'Revisa el grupo y las ACL de /etc/wsl.conf y /etc antes de preparar Python y certificados.' >&2
        exit 1
    fi
    # The Windows host already authorized these bootstrap prerequisites.
    echo 'Preparando Python 3.12 y certificados de Ubuntu con APT.'
    apt-get update
    apt-get install --no-install-recommends --no-remove --no-upgrade -y python3.12 ca-certificates
fi
exec /usr/bin/python3.12 -ISB -c '
import base64, configparser, hashlib, json, re, runpy, stat, subprocess, sys, tempfile, urllib.request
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
    sha, expected_digest = sys.argv[6].split(":")
    if not re.fullmatch("[0-9a-f]{40}", sha) or not re.fullmatch("[0-9a-f]{64}", expected_digest):
        raise ValueError()
    if sys.argv[7] == "approved:1000":
        # Same Windows invocation, after its authorized restart. The protected
        # entry already contains the exact administrative code and policy.
        entry = Path("/usr/local/sbin/luchtar")
        for ancestor in reversed(entry.parents):
            info = ancestor.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
                raise SystemExit("Directorio de entrada protegido inseguro. Repite desde Windows.")
        info = entry.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o755 or info.st_size > 524288):
            raise SystemExit("Entrada administrativa insegura. Repite desde Windows.")
        data = entry.read_bytes()
        administrative, marker, binding = data.rpartition(b"\n# Luchtar SHA256 ")
        if (not marker or hashlib.sha256(administrative + b"\n").hexdigest() != expected_digest
                or binding != hashlib.sha256(b"projectos\0" + administrative).hexdigest().encode() + b"\n"):
            raise SystemExit("La entrada administrativa cambió. Repite desde Windows.")
        scope = {"__name__": "wsl_continuation", "__file__": str(entry)}
        exec(compile(administrative, str(entry), "exec"), scope)
        with tempfile.TemporaryDirectory(dir="/opt") as directory:
            source = Path(directory)
            verifier = source / "local-bridge/src/project_os_bridge/distribution.py"
            verifier.parent.mkdir(parents=True)
            verifier.write_bytes(scope["POLICY"])
            admin = source / "wsl.py"
            admin.write_bytes(administrative)
            for path in source.rglob("*"):
                path.chmod(0o755 if path.is_dir() else 0o644)
            source.chmod(0o755)
            scope["provision"](source, sha, None, sys.argv[2:6] + sys.argv[7:])
        return
    if json.loads(get("https://api.github.com/repos/" + repo + "/git/ref/heads/main"))["object"]["sha"] != sha:
        raise SystemExit("main cambió durante la preparación. Repite la entrada.")
    def official(path, revision=sha):
        return get("https://raw.githubusercontent.com/" + repo + "/" + revision + "/" + path)

    if Path(sys.argv[1]).read_bytes() != official("provision.sh"):
        raise SystemExit("La entrada no coincide con main. Vuelve a obtenerla del remoto oficial.")
    name = "local-bridge/src/project_os_bridge/distribution.py"
    policy = official(name)
    code = official("tools/wsl.py")
    first, rest = code.split(b"\n", 1)
    administrative = (first + b"\nPOLICY = __import__(\"base64\").b64decode(\""
                      + base64.b64encode(policy) + b"\")\n" + rest)
    # Compare the source approved by Windows before executing downloaded code.
    if hashlib.sha256(administrative + b"\n").hexdigest() != expected_digest:
        raise SystemExit("La fuente administrativa cambió. Repite el registro oficial.")
    with tempfile.TemporaryDirectory(dir="/opt") as directory:
        source = Path(directory)
        verifier = source / name
        verifier.parent.mkdir(parents=True)
        verifier.write_bytes(policy)
        admin = source / "wsl.py"
        admin.write_bytes(administrative)
        gate = runpy.run_path(str(verifier))
        try:
            run, wheel = gate["evidence"](sha)
        except gate["ProjectError"] as error:
            raise SystemExit(str(error)) from None
        print(f"main {sha} · CI {run} · wheel {wheel}", flush=True)
        # The operator can read but cannot edit the verified stage.
        for path in source.rglob("*"):
            path.chmod(0o755 if path.is_dir() else 0o644)
        source.chmod(0o755)
        runpy.run_path(str(admin))["provision"](source, sha, gate["atomic_file"], sys.argv[2:6] + sys.argv[7:],
                                               verify_previous=lambda previous:
                                                   gate["previous_administrative_source"](previous, sha, official))

try:
    bootstrap()
except urllib.error.HTTPError as error:
    remaining = error.headers.get("X-RateLimit-Remaining")
    reset = error.headers.get("X-RateLimit-Reset", "")
    retry = error.headers.get("Retry-After", "")
    detail = ""
    if error.code in (403, 429) and remaining == "0":
        detail = " Cuota pública agotada." + (" Reset Unix UTC: " + reset if reset.isdecimal() else "")
    elif error.code == 429 or error.code == 403 and retry:
        detail = " Límite de solicitudes." + (" Retry-After: " + retry + " s" if retry.isdecimal() else "")
    raise SystemExit(f"GitHub HTTP {error.code}.{detail} Conserva la preparación y repite cuando corresponda.") from None
except (OSError, ValueError, KeyError, IndexError, KeyboardInterrupt, EOFError,
        configparser.Error, subprocess.SubprocessError):
    raise SystemExit("Preparación interrumpida. Revisa red, main, CI y requisitos de Ubuntu antes de repetir.") from None
' "$0" "$@"
