"""Verify the pinned bootstrap wheel before executing its Python code."""
import hashlib
import json
import re
import sys
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

LEGACY_VERSION = "26.3"  # Historical artifact-specific applicability decision.
MAX_WHEEL = 5_000_000


def lock_identity(lock):
    # Both the original single-line locks and uv/pip-tools continuations.
    text = " ".join(line.strip().removesuffix("\\").strip()
                    for line in lock.read_text(encoding="utf-8").splitlines()
                    if line.strip() and not line.lstrip().startswith("#"))
    tokens = text.split()
    if (len(tokens) < 2 or not re.fullmatch(r"pip==[0-9]+(?:\.[0-9]+){1,3}", tokens[0])
            or any(not re.fullmatch(r"--hash=sha256:[0-9a-f]{64}", token) for token in tokens[1:])):
        raise ValueError("Invalid bootstrap lock")
    return tokens[0].split("==", 1)[1], {token.split(":", 1)[1] for token in tokens[1:]}


def fetch(url, limit):
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args):
            return None
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    with opener.open(url, timeout=120) as response:
        data = response.read(limit + 1)
        if response.status != 200 or response.geturl() != url or len(data) > limit:
            raise ValueError("Invalid bootstrap response")
        return data


def download(directory, lock):
    version, digests = lock_identity(lock)
    filename = f"pip-{version}-py3-none-any.whl"
    release = json.loads(fetch("https://pypi.org/pypi/pip/" + version + "/json", 2_000_000))
    candidates = [item for item in release["urls"] if item["filename"] == filename]
    if len(candidates) != 1:
        raise ValueError("Bootstrap wheel not uniquely published")
    item = candidates[0]
    digest, url = item["digests"]["sha256"], item["url"]
    parts = urllib.parse.urlsplit(url)
    if (digest not in digests or item.get("yanked") or parts.scheme != "https"
            or parts.netloc != "files.pythonhosted.org" or parts.query or parts.fragment
            or not parts.path.startswith("/packages/") or not parts.path.endswith("/" + filename)):
        raise ValueError("Bootstrap wheel not in reviewed lock or official origin")
    data = fetch(url, MAX_WHEEL)
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("Bootstrap wheel hash mismatch")
    wheel = directory / filename
    with wheel.open("xb") as stream:
        stream.write(data)
    verify(wheel, lock)
    return wheel


def verify(wheel, lock):
    version, digests = lock_identity(lock)
    if wheel.is_symlink() or wheel.name != f"pip-{version}-py3-none-any.whl" or wheel.stat().st_size > MAX_WHEEL:
        raise ValueError("Invalid bootstrap wheel identity or size")
    if hashlib.sha256(wheel.read_bytes()).hexdigest() not in digests:
        raise ValueError("Bootstrap wheel hash mismatch")
    with zipfile.ZipFile(wheel) as archive:
        entries = archive.namelist()
        names = set(entries)
        if len(entries) != len(names):
            raise ValueError("Duplicate wheel member")
        if "pip/_vendor/vendor.txt" not in names:
            raise ValueError("Missing vendor inventory")
        if version != LEGACY_VERSION:
            return []
        if "pip/_vendor/pkg_resources/__init__.py" not in names:
            raise ValueError("Unexpected setuptools vendoring layout")
        # The cited advisories affect package_index, sdist/MANIFEST.in and
        # legacy wheel install in setuptools, not the retained pkg_resources.
        # This is component evidence, NOT a scanner exception or risk acceptance.
        if any(n.startswith(("pip/_vendor/setuptools/", "setuptools/"))
               or n in {"pip/_vendor/setuptools.py", "setuptools.py"}
               or (n.startswith("pip/_vendor/pkg_resources/") and
                   n.rsplit("/", 1)[-1] in {"package_index.py", "sdist.py", "manifest.py", "wheel.py"})
               for n in names):
            raise ValueError("Unexpected setuptools implementation in bootstrap wheel")
        retained = sorted(n for n in names if n.startswith("pip/_vendor/pkg_resources/") and not n.endswith("/"))
        if set(retained) != {"pip/_vendor/pkg_resources/LICENSE", "pip/_vendor/pkg_resources/__init__.py"}:
            raise ValueError("Unexpected retained setuptools files")
    return retained


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--download":
        print(download(Path(sys.argv[2]), Path(sys.argv[3])))
    elif len(sys.argv) == 3:
        for name in verify(Path(sys.argv[1]), Path(sys.argv[2])):
            print("BOOTSTRAP_RETAINED_COMPONENT", name)
        print("BOOTSTRAP_WHEEL_VERIFIED")
    else:
        raise SystemExit("Usage: bootstrap_verify.py [--download] WHEEL_OR_DIRECTORY LOCK")
