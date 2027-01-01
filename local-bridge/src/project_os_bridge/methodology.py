"""Read the installed PROJECT_OS.md from the canonical Git object store."""
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

from .maintenance import receipt
from . import methodology_store

CANONICAL = "codefusion-repo/project-os-v3"
SHA = re.compile(r"[0-9a-f]{40}")
MAX_DOCUMENT = methodology_store.LIMIT
MAX_RESPONSE = 384 * 1024


def git(root, *args, input_data=None):
    env = {"PATH": "/usr/bin:/bin", "HOME": str(root), "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_NO_REPLACE_OBJECTS": "1",
           "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0"}
    try:
        result = subprocess.run(["git", "-C", str(root), "-c", "core.fsmonitor=false", *args],
                                input=input_data, stdin=subprocess.DEVNULL if input_data is None else None, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, env=env, timeout=5, check=False)
    except (OSError, subprocess.TimeoutExpired):
        raise ValueError("METHODOLOGY_UNAVAILABLE") from None
    if result.returncode:
        raise ValueError("METHODOLOGY_UNAVAILABLE")
    return result.stdout


def checkout(root, repository):
    if not root.is_absolute() or root.resolve(strict=True) != root:
        raise ValueError("METHODOLOGY_UNAVAILABLE")
    if git(root, "rev-parse", "--show-toplevel").decode().strip() != str(root):
        raise ValueError("METHODOLOGY_UNAVAILABLE")
    origin = git(root, "config", "--local", "--get", "remote.origin.url").decode().strip()
    allowed = {"https://github.com/" + repository, "https://github.com/" + repository + ".git",
               "git@github.com:" + repository, "git@github.com:" + repository + ".git"}
    if origin.casefold() not in {item.casefold() for item in allowed}:
        raise ValueError("METHODOLOGY_UNAVAILABLE")


def commit(root, revision):
    if not isinstance(revision, str) or not SHA.fullmatch(revision):
        raise ValueError("METHODOLOGY_UNAVAILABLE")
    if git(root, "rev-parse", "--verify", revision + "^{commit}").decode().strip() != revision:
        raise ValueError("METHODOLOGY_UNAVAILABLE")
    return revision


def document(root, repository, revision, path):
    entry = git(root, "ls-tree", "-z", revision, "--", path)
    match = re.fullmatch(rb"100(?:644|755) blob ([0-9a-f]{40})\t" + re.escape(path.encode()) + rb"\x00", entry)
    if match is None:
        raise ValueError("METHODOLOGY_DOCUMENT_UNAVAILABLE")
    blob = match.group(1).decode()
    size = int(git(root, "cat-file", "-s", blob))
    if not 0 < size <= MAX_DOCUMENT:
        raise ValueError("METHODOLOGY_LIMIT")
    raw = git(root, "cat-file", "blob", blob)
    if len(raw) != size or hashlib.sha1(b"blob " + str(size).encode() + b"\0" + raw).hexdigest() != blob:
        raise ValueError("METHODOLOGY_INTEGRITY")
    content = raw.decode("utf-8")
    if not content.strip():
        raise ValueError("METHODOLOGY_DOCUMENT_UNAVAILABLE")
    return {"repository": repository, "revision": revision, "path": path,
            "blob_sha": blob, "content": content}


def build_context(kit, installed, *, expected_revision=None, official_only=False):
    checkout(kit, CANONICAL)
    installed = commit(kit, installed)
    if expected_revision is not None and expected_revision != installed:
        raise ValueError("METHODOLOGY_VERSION_MISMATCH")
    result = {"complete": True, "methodology_revision": installed,
              "installed_revision": installed,
              "documents": [document(kit, CANONICAL, installed, "PROJECT_OS.md")],
              "provenance": "local_reviewed_installation_git_objects"}
    if official_only:
        return result
    item = result["documents"][0]
    text, identity = methodology_store.effective(item["content"])
    if identity:
        item.update(identity, content=text, official_blob_sha=item.pop("blob_sha"))
        result["provenance"] = "local_customization_over_verified_git_blob"
    if len(json.dumps(result, ensure_ascii=True).encode("ascii")) > MAX_RESPONSE:
        raise ValueError("METHODOLOGY_LIMIT")
    return result


def installed_receipt():
    """Observe the local installation receipt; not an independent attestation."""
    venv = Path(sys.prefix)
    if venv.name != ".venv" or venv.parent.name != "local-bridge":
        raise ValueError("METHODOLOGY_UNAVAILABLE")
    return receipt(venv)


def installed_context(*, expected_revision=None, official_only=False):
    revision = installed_receipt()["sha"]
    return build_context(Path(sys.prefix).parents[1], revision, expected_revision=expected_revision,
                         official_only=official_only)
