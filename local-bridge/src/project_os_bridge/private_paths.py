"""Owner-private filesystem checks shared with the host-side operator."""
import os
import re
import stat

SAFE_PATH = re.compile(r"/[A-Za-z0-9_./-]+")


def checked_path(path):
    if not SAFE_PATH.fullmatch(str(path)) or path.resolve(strict=True) != path:
        raise ValueError("Canonical path without shell or systemd metacharacters required")
    return path


def private_file(path):
    st = path.lstat()
    if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077 or st.st_nlink != 1:
        raise PermissionError("Private regular file required")
    return st


def private_directory(path):
    if not path.is_absolute() or path.resolve(strict=True) != path:
        raise ValueError("Canonical absolute directory required")
    st = path.stat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise PermissionError("Private directory required")
