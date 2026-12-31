"""Private, immutable editions. A Job pins an ID, never a copy of the instructions."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile

LIMIT = 64 * 1024
OFFICIAL = "official"
PIN = "LUCHTAR_METHODOLOGY_VERSION"
VERSION = re.compile("[0-9a-f]{64}")


def directory():
    return Path.home() / ".luchtar-methodology"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def validate(text):
    if not isinstance(text, str) or not text.strip():
        raise ValueError("METHODOLOGY_EMPTY")
    if len(text.encode()) > LIMIT:
        raise ValueError("METHODOLOGY_LIMIT")
    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]", text):
        raise ValueError("METHODOLOGY_INVALID")


def render(sections, column=1):
    """Each section has a heading and blocks, each a pair of original and current text."""
    parts = []
    for heading, blocks in sections:
        if heading[column] is not None:
            parts.append(heading[column])
            parts.extend(pair[column] for pair in blocks if pair[column] is not None)
    output = []
    for part in parts:
        if part and output and not output[-1].endswith(("\n", "\r")):
            output.append("\n")
        if part:
            output.append(part)
    return "".join(output)


def check_directory(path):
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077
            or path.resolve(strict=True) != path):
        raise ValueError("METHODOLOGY_PRIVATE_DIRECTORY")


def read_file(path, limit):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077
                or info.st_nlink != 1 or not 0 < info.st_size <= limit):
            raise ValueError("METHODOLOGY_INTEGRITY")
        data = stream.read(limit + 1)
        if len(data) != info.st_size:
            raise ValueError("METHODOLOGY_INTEGRITY")
        return data


def current():
    path = directory()
    try:
        check_directory(path)
    except FileNotFoundError:
        return OFFICIAL
    try:
        token = read_file(path / "current", 64).decode("ascii")
    except FileNotFoundError:
        if any(VERSION.fullmatch(p.name) for p in path.iterdir()):
            raise ValueError("METHODOLOGY_INTEGRITY") from None
        return OFFICIAL
    if token != OFFICIAL and not VERSION.fullmatch(token):
        raise ValueError("METHODOLOGY_INTEGRITY")
    return token


def validate_ids(sections, ids):
    """A move may occur once on each side, never twice in the same document."""
    for side in (0, 1):
        seen = set()
        for (heading, blocks), (uid, keys) in zip(sections, ids, strict=True):
            if heading[side] is None:
                continue
            for pair, key in [(heading, uid), *zip(blocks, keys, strict=True)]:
                if pair[side] is not None:
                    if not isinstance(key, str) or not re.fullmatch("[0-9a-f]{32}", key) or key in seen:
                        raise ValueError("METHODOLOGY_INTEGRITY")
                    seen.add(key)


def edition(token):
    if token == OFFICIAL:
        return None
    if not VERSION.fullmatch(token):
        raise ValueError("METHODOLOGY_INTEGRITY")
    path = directory()
    check_directory(path)
    data = read_file(path / token, LIMIT * 12)
    if digest(data) != token:
        raise ValueError("METHODOLOGY_INTEGRITY")
    record = json.loads(data)
    if record["sections"] is not None:
        validate(render(record["sections"]))
        if "ids" in record:
            validate_ids(record["sections"], record["ids"])
    return record


def effective(original, *, token=None):
    token = current() if token is None else token
    record = edition(token)
    if not record or record["sections"] is None:
        return original, None
    sections = record["sections"]
    if render(sections, 0) != original:
        raise ValueError("METHODOLOGY_BASE_CHANGED")
    text = render(sections)
    return text, {"local_version": token, "effective_sha256": digest(text.encode()),
                  "edited_at_revision": record["revision"]}


def publish(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def save(sections, expected, revision, original, verify, *, ids=None):
    # A reset has no local Markdown. The verified original may be outside the editor's grammar.
    if sections is not None:
        text = render(sections)
        validate(text)
        if render(sections, 0) != original:
            raise ValueError("METHODOLOGY_BASE_CHANGED")
        if text == original:
            sections = None
    record = {"revision": revision, "parent": expected, "sections": sections}
    if sections is not None and ids is not None:
        validate_ids(sections, ids)
        record["ids"] = ids
    payload = json.dumps(record, ensure_ascii=False, separators=(",", ":")).encode()
    if len(payload) > LIMIT * 12:
        raise ValueError("METHODOLOGY_LIMIT")
    token = digest(payload)
    path = directory()
    if any(os.path.lexists(folder / ".git") for folder in (path, *path.parents)):
        raise ValueError("METHODOLOGY_PRIVATE_DIRECTORY")
    path.mkdir(mode=0o700, exist_ok=True)
    check_directory(path)
    fd = os.open(path, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        if current() != expected:
            raise ValueError("METHODOLOGY_CONCURRENT_EDIT")
        edition(expected)
        if expected == OFFICIAL:
            publish(path / "current", OFFICIAL.encode())
        publish(path / token, payload)
        os.fsync(fd)
        if verify() != (revision, original):
            raise ValueError("METHODOLOGY_BASE_CHANGED")
        publish(path / "current", token.encode())
        os.fsync(fd)
    finally:
        os.close(fd)
    return token
