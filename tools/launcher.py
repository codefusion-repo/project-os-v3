#!/usr/bin/python3 -IB
"""Verified launch of the UI and independent host-side Bridge recovery."""
import hashlib
import os
import re
import stat
import subprocess
import sys
from pathlib import Path

INSTALL_REF = "refs/project-os/installed-v1"
INTEGRATED_REF = "refs/project-os/integrated-main-v1"
SOURCE = "tools/launcher.py"
ORIGIN = b"https://github.com/codefusion-repo/project-os-v3.git"


def main():
    home = Path.home()
    kit = home / ".local/share/luchtar"
    if kit.resolve(strict=True) != kit:
        raise ValueError()
    for directory in (home, home / ".local", kit.parent):
        info = directory.lstat()
        if info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise ValueError()
    for directory in (kit, kit / ".git"):
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError()

    def git(*args):
        return subprocess.check_output(
            ["/usr/bin/git", "-C", str(kit), "-c", "core.fsmonitor=false", *args],
            env={"PATH": "/usr/bin:/bin", "HOME": str(home), "LC_ALL": "C",
                 "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
                 "GIT_NO_REPLACE_OBJECTS": "1", "GIT_NO_LAZY_FETCH": "1", "GIT_OPTIONAL_LOCKS": "0"},
            stderr=subprocess.DEVNULL, timeout=10)

    keys = git("config", "--local", "--no-includes", "--name-only", "--list").lower().splitlines()
    bound = git("show-ref", "--verify", "--hash", INSTALL_REF).rstrip(b"\n")
    integrated = git("show-ref", "--verify", "--hash", INTEGRATED_REF).rstrip(b"\n")
    if (not re.fullmatch(b"[0-9a-f]{40}", integrated)
            or any(key.startswith((b"url.", b"include.", b"includeif.", b"http.", b"filter.")) for key in keys)
            or git("rev-parse", "--show-toplevel").rstrip(b"\n") != os.fsencode(kit)
            or git("config", "--local", "--get-all", "remote.origin.url").rstrip(b"\n") != ORIGIN
            or not re.fullmatch(b"[0-9a-f]{40}", bound)
            or bound not in git("rev-list", "--first-parent", integrated.decode("ascii")).splitlines()):
        raise ValueError()
    revision = bound.decode("ascii")

    def blob(relative, sha=revision):
        entry = git("ls-tree", "-z", sha, "--", relative)
        if not entry.startswith((b"100644 blob ", b"100755 blob ")) or not entry.endswith(
                b"\t" + relative.encode("ascii") + b"\0"):
            raise ValueError()
        source = git("show", sha + ":" + relative)
        oid = hashlib.sha1(b"blob " + str(len(source)).encode() + b"\0" + source).hexdigest()
        if entry.partition(b"\t")[0].split()[-1] != oid.encode():
            raise ValueError()
        return source

    launcher = Path(__file__)
    if launcher == home / ".local/bin/luchtar" and launcher.is_symlink():
        if os.readlink(launcher) != "project-os":
            raise ValueError()
        launcher = launcher.with_name("project-os")
    info = launcher.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o700:
        raise ValueError()
    actual = launcher.read_bytes()
    bound_launcher = actual == blob(SOURCE)
    if not bound_launcher and (integrated == bound or actual != blob(SOURCE, integrated.decode("ascii"))):
        raise ValueError()

    args = sys.argv[1:]
    if args[:1] == ["bridge-local"]:
        action = args[1:]
        if action == ["status"]:
            action = ["--local-only", "status"]
        elif action == ["stop"]:
            action = ["service", "stop"]
        elif action != ["disconnect"] and not (
                len(action) == 2 and action[0] in ("update-status", "update-reconcile", "update-recover")
                and re.fullmatch(r"[0-9a-f]{64}", action[1])):
            raise SystemExit("Uso: luchtar bridge-local status|disconnect|stop|update-status ID|update-reconcile ID|update-recover ID")
        if action[0] == "update-status":
            action.insert(1, "--id")
        # Reuse the host-side admin loader even when HEAD, the UI and the
        # installed wheel are unavailable.
        relative = "tools/provider_setup.py"
        filename = str(kit / relative)
        provider = {"__file__": filename, "__name__": "provider_setup"}
        exec(compile(blob(relative), filename, "exec"), provider)
        argv = provider["local_source_command"](kit, revision, "project_os_bridge.admin", sys.executable)
        os.execv(argv[0], [*argv, "--root", str(home / ".project-os-bridge"), *action])

    relative = "local-bridge/src/project_os_bridge/distribution.py"
    filename = str(kit / relative)
    policy = {"__file__": filename, "__name__": "distribution"}
    exec(compile(blob(relative), filename, "exec"), policy)
    pending = kit / policy["PENDING"]
    if (not args and os.environ.get("LUCHTAR_CONSOLE") == "1"
            and (os.path.lexists(pending) or os.environ.get("LUCHTAR_RETURN") == "repair")):
        # Only installed policy, even if a cut already replaced this launcher.
        if policy["main"](recover=revision):
            os.environ.pop("LUCHTAR_RETURN", None)
            sys.stdout.flush()
            os.execv(launcher, [str(launcher)])
        return

    selector = kit / "tools/select.py"
    if (not bound_launcher or git("rev-parse", "HEAD").rstrip(b"\n") != bound
            or os.path.lexists(pending)
            or selector.resolve(strict=True) != selector or selector.read_bytes() != blob("tools/select.py")):
        raise ValueError()
    policy["publish_public_launcher"](kit, launcher, revision)
    ui = policy["load_blob"](kit, revision, policy["UI"])
    python = ui.environment(kit, revision)
    os.execv(python, [str(python), "-I", "-B", str(selector), *args])


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.SubprocessError):
        raise SystemExit("No se pudo verificar la distribución instalada. Revisa refs, permisos y launcher. "
                         "Para la interfaz usa luchtar -Reparar. Si hay mantenimiento pendiente, "
                         "conserva el ID y consulta la recuperación local de Bridge.") from None
