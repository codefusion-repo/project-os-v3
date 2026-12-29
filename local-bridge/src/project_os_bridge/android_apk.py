"""Identity shared by Android QA build adapters and the Job dispatcher."""
import os
from pathlib import Path
import re
import subprocess
from typing import NamedTuple


def build_tools(sdk=None):
    if sdk is None:
        sdk = Path(os.environ["ANDROID_HOME"])
    versions = [d for d in (sdk / "build-tools").iterdir()
                if re.fullmatch(r"\d+\.\d+\.\d+", d.name)
                and all((d / tool).is_file() for tool in ("aapt", "apksigner"))]
    if not versions:
        raise ValueError("Faltan aapt y apksigner en el SDK")
    return max(versions, key=lambda d: tuple(map(int, d.name.split("."))))


def tool_output(*args):
    return subprocess.run(args, text=True, capture_output=True, check=True, timeout=60).stdout


def identity(apk, tools, run=tool_output):
    signatures = run(tools / "apksigner", "verify", "--print-certs", apk)
    signers = re.findall(r"^Signer #\d+ certificate SHA-256 digest: ([a-f0-9]+)$", signatures, re.M)
    if len(signers) != 1 or not re.fullmatch("[a-f0-9]{64}", signers[0]):
        raise ValueError("Se requiere un firmante Android verificable")
    badge = run(tools / "aapt", "dump", "badging", apk)
    match = re.match(r"package: name='([a-zA-Z]\w*(?:\.[a-zA-Z]\w*)+)' versionCode='(\d+)'", badge, re.ASCII)
    if not match:
        raise ValueError("Paquete o versión Android sin verificar")
    return {"package": match[1], "version_code": match[2], "signer": signers[0]}, badge


def matches_qa(receipt, package):
    """Stage selects the QA policy. Expo may give its build profile another name."""
    profile = receipt.get("profile")
    return (receipt.get("stage") == "qa" and receipt.get("package") == package
            and isinstance(profile, str) and bool(profile.strip())
            and profile.casefold() not in ("release", "production")
            and receipt.get("platform", "android") == "android" and receipt.get("kind", "apk") == "apk"
            and (profile == "qa" or (receipt.get("platform") == "android" and receipt.get("kind") == "apk")))


class Installation(NamedTuple):
    package: str
    activity: str
    api: int
    version_name: str
    version_code: int
    source: str
    paths: tuple[str, ...]

    def public(self):
        return dict(package=self.package, activity=self.activity, api=self.api, version_name=self.version_name,
                    version_code=self.version_code, source=self.source, apks=len(self.paths))


def focused_activity(package, focus):
    """Validate the foreground app, user and activity before exposing a sample."""
    match = re.fullmatch(rb"mCurrentFocus=Window\{[0-9a-f]+ u0 " + re.escape(package.encode("ascii"))
                         + rb"/([a-zA-Z0-9_.$]+)\}", focus.strip())
    if not match:
        raise ValueError("ANDROID_FOCUS")
    activity = match[1].decode("ascii")
    if re.search("auth|billing|payment|credential|password|checkout|login|signin|consent|biometric", activity, re.I):
        raise ValueError("ANDROID_SENSITIVE")
    return activity


def identify(package, metadata, focus, grant):
    """Parse only the requested third-party package. Do not disclose installation paths."""
    return installation(package, metadata, focused_activity(package, focus), grant)


def installation(package, metadata, activity, grant):
    lines = metadata.decode("ascii", errors="replace").splitlines()
    if not lines or lines[-1] != "END" or not re.fullmatch("[0-9]{1,3}", lines[0]):
        raise ValueError("ANDROID_METADATA")
    api = int(lines[0])
    if api < 34:
        raise ValueError("ANDROID_API_34_REQUIRED")

    def read(field, pattern):
        values = [line.strip().split("=", 1)[1].split(" ")[0] for line in lines
                  if line.strip().startswith(field + "=")]
        if len(values) != 1 or not re.fullmatch(pattern, values[0]):
            raise ValueError("ANDROID_METADATA")
        return values[0]

    version = int(read("versionCode", "[0-9]{1,19}"))
    name = read("versionName", r"[A-Za-z0-9.()+_-]{1,100}")
    installer = read("installerPackageName", r"[A-Za-z0-9._]+")
    source = "play" if installer == "com.android.vending" else "local"
    if grant.version_code is not None and grant.version_code != version:
        raise ValueError("ANDROID_VERSION_CHANGED")
    if grant.source not in ("any", source):
        raise ValueError("ANDROID_SOURCE_MISMATCH")
    paths = tuple(sorted(s[8:] for s in lines if s.startswith("package:")))
    if (not paths or len(paths) > 64 or len(set(paths)) != len(paths)
            or len({Path(s).parent for s in paths}) != 1
            or sum(Path(s).name == "base.apk" for s in paths) != 1
            or any(not re.fullmatch(r"/data/app/(?:[A-Za-z0-9_~=+-]+/)?"
                                    + re.escape(package) + r"-[A-Za-z0-9_~=+-]+/"
                                    r"(?:base|split_[A-Za-z0-9_.-]+)\.apk", s) for s in paths)):
        raise ValueError("ANDROID_APK_SET")
    return Installation(package, activity, api, name, version, source, paths)
