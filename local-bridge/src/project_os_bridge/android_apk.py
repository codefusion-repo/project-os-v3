"""Identity shared by Android QA build adapters and the Job dispatcher."""
import os
from pathlib import Path
import re
import subprocess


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
