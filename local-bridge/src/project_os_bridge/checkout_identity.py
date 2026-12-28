"""Local Git origin checks shared by project discovery and the Bridge."""
import os
import re
import subprocess


def checkout_origin(root):
    """Read a single local origin without inheriting Git overrides or invoking a network client."""
    try:
        if not (root / ".git").is_dir() or (root / ".git").is_symlink():
            raise ValueError("MEMORY_CHECKOUT_REQUIRED")

        def git(*args):
            return subprocess.run(
                ["/usr/bin/git", *args], cwd=root, stdin=subprocess.DEVNULL, capture_output=True,
                env={"PATH": "/usr/bin:/bin", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
                     "GIT_OPTIONAL_LOCKS": "0", "LC_ALL": "C"}, timeout=5, check=True,
            ).stdout

        if git("rev-parse", "--show-toplevel") != os.fsencode(root) + b"\n":
            raise ValueError("MEMORY_CHECKOUT_REQUIRED")
        keys = git("config", "--local", "--no-includes", "--name-only", "-z", "--list").lower().split(b"\0")
        if any(key.startswith((b"include.", b"includeif.", b"url.")) for key in keys):
            raise ValueError("MEMORY_AMBIGUOUS_ORIGIN")
        origin = git("config", "--local", "--no-includes", "-z", "--get-all", "remote.origin.url")
        match = re.fullmatch(
            rb"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)"
            rb"([a-z0-9-]+/[a-z0-9_.-]+?)(?:\.git)?/?\x00", origin, re.I)
        if not match or git("remote", "get-url", "--push", "--all", "origin") != origin[:-1] + b"\n":
            raise ValueError("MEMORY_AMBIGUOUS_ORIGIN")
        return match[1].decode("ascii").lower()
    except (OSError, RuntimeError, subprocess.SubprocessError):
        raise ValueError("MEMORY_CHECKOUT_REQUIRED") from None
