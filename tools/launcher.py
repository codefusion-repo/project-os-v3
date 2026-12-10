#!/usr/bin/python3 -IB
"""Stable entry point for the private distribution. Ordinary updates leave it in place."""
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
    kit = Path.home() / "project-os-v3"
    if kit.resolve(strict=True) != kit:
        raise ValueError()
    for directory in (kit, kit / ".git"):
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError()

    def git(*args):
        return subprocess.check_output(
            ["/usr/bin/git", "-C", str(kit), "-c", "core.fsmonitor=false", *args],
            env={"PATH": "/usr/bin:/bin", "HOME": str(kit.parent), "LC_ALL": "C",
                 "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
                 "GIT_NO_REPLACE_OBJECTS": "1", "GIT_NO_LAZY_FETCH": "1", "GIT_OPTIONAL_LOCKS": "0"},
            stderr=subprocess.DEVNULL, timeout=10)

    keys = git("config", "--local", "--no-includes", "--name-only", "--list").lower().splitlines()
    bound = git("show-ref", "--verify", "--hash", INSTALL_REF).rstrip(b"\n")
    if (any(key.startswith((b"url.", b"include.", b"includeif.", b"http.", b"filter.")) for key in keys)
            or git("rev-parse", "--show-toplevel").rstrip(b"\n") != os.fsencode(kit)
            or git("config", "--local", "--get-all", "remote.origin.url").rstrip(b"\n") != ORIGIN
            or not re.fullmatch(b"[0-9a-f]{40}", bound)
            or bound not in git("rev-list", "--first-parent", INTEGRATED_REF).splitlines()):
        raise ValueError()
    revision = bound.decode("ascii")

    def blob(relative):
        entry = git("ls-tree", "-z", revision, "--", relative)
        if not entry.startswith((b"100644 blob ", b"100755 blob ")) or not entry.endswith(
                b"\t" + relative.encode("ascii") + b"\0"):
            raise ValueError()
        return git("show", revision + ":" + relative)

    if Path(__file__).read_bytes() != blob(SOURCE):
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
            raise SystemExit("Uso: project-os-v3 bridge-local status|disconnect|stop|update-status ID|update-reconcile ID|update-recover ID")
        if action[0] == "update-status":
            action.insert(1, "--id")
        # Reuse the host-side admin loader even when HEAD, the UI and the
        # installed wheel are unavailable.
        relative = "tools/provider_setup.py"
        filename = str(kit / relative)
        provider = {"__file__": filename, "__name__": "provider_setup"}
        exec(compile(blob(relative), filename, "exec"), provider)
        argv = provider["local_source_command"](kit, revision, "project_os_bridge.admin", sys.executable)
        os.execv(argv[0], [*argv, "--root", str(kit.parent / ".project-os-bridge"), *action])

    selector = kit / "tools/select.py"
    if (git("rev-parse", "HEAD").rstrip(b"\n") != bound
            or os.path.lexists(kit / ".git/project-os-ui-pending")
            or selector.resolve(strict=True) != selector or selector.read_bytes() != blob("tools/select.py")):
        raise ValueError()
    venv = kit / ".venv"
    info = venv.lstat()
    marker = venv / ".project-os-v3"
    marker_info = marker.lstat()
    expected_marker = b"project-os-v3 isolated environment\n"
    python = venv / "bin/python"
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077
            or not stat.S_ISREG(marker_info.st_mode) or marker_info.st_uid != os.getuid()
            or marker_info.st_nlink != 1 or marker_info.st_mode & 0o077 or marker_info.st_size != len(expected_marker)
            or marker.read_bytes() != expected_marker
            or (venv / "bin").is_symlink()
            or python.resolve(strict=True) != Path("/usr/bin/python3").resolve(strict=True)):
        raise ValueError()
    os.execv(python, [str(python), "-I", "-B", str(selector), *args])


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.SubprocessError):
        raise SystemExit("No se pudo verificar la distribución instalada. Consulta la recuperación local.") from None
