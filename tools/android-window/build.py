"""Build the optional Luchtar window provider from the local Android SDK, offline."""
import argparse
import hashlib
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import zipfile

SOURCE = Path(__file__).resolve().parent
sys.path.insert(0, str(SOURCE.parents[1] / "local-bridge/src"))
from project_os_bridge.android_apk import build_tools, identity
from project_os_bridge.private_paths import private_directory, private_file


def run(*cmd):
    subprocess.run(cmd, check=True, timeout=120)


def unsigned(work, tools, sdk):
    jar = sdk / "platforms/android-35/android.jar"
    classes = work / "classes"
    classes.mkdir()
    run(tools / "aapt2", "compile", "--dir", SOURCE / "res", "-o", work / "resources.zip")
    run(tools / "aapt2", "link", "-I", jar, "--manifest", SOURCE / "AndroidManifest.xml",
        "-o", work / "unsigned.apk", work / "resources.zip")
    run("javac", "-encoding", "UTF-8", "--release", "11", "-classpath", jar,
        "-d", classes, *sorted(SOURCE.glob("*.java")))
    run(tools / "d8", "--lib", jar, "--min-api", "34", "--output", work, *sorted(classes.rglob("*.class")))
    with zipfile.ZipFile(work / "unsigned.apk", "a") as apk:
        apk.write(work / "classes.dex", "classes.dex")
    run(tools / "zipalign", "-p", "4", work / "unsigned.apk", work / "aligned.apk")


def sign(work, tools, keys):
    # Dedicated local identity for updates. Never use a project or Play key.
    keys.mkdir(mode=0o700, parents=True, exist_ok=True)
    private_directory(keys)
    key = keys / "window.p12"
    phrase = keys / "window.password"
    if not os.path.lexists(key) and not os.path.lexists(phrase):
        with phrase.open("x") as out:
            out.write(secrets.token_hex(32))
        run("keytool", "-genkeypair", "-alias", "window", "-keystore", key, "-storetype", "PKCS12",
            "-storepass:file", phrase, "-keyalg", "RSA", "-keysize", "3072", "-validity", "3650",
            "-dname", "CN=Luchtar QA local", "-noprompt")
    private_file(key)
    private_file(phrase)
    apk = work / "window.apk"
    run(tools / "apksigner", "sign", "--ks", key, "--ks-pass", "file:" + str(phrase),
        "--out", apk, work / "aligned.apk")
    fields, _ = identity(apk, tools)
    if fields["package"] != "dev.luchtar.window":
        raise ValueError("Unexpected package")
    return apk.read_bytes()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, help="New private APK outside Git. Omit to compile only.")
    keys = Path.home() / ".local/state/luchtar/window-signing"
    args = parser.parse_args()
    os.umask(0o077)
    sdk = Path(os.environ["ANDROID_HOME"])
    tools = build_tools(sdk)
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        unsigned(work, tools, sdk)
        if args.out:
            dest = args.out.absolute()
            private_directory(dest.parent)
            if any((p / ".git").exists() for p in (*dest.parents, keys, *keys.parents)):
                raise ValueError("Choose a private directory outside Git")
            data = sign(work, tools, keys)
            with dest.open("xb") as out:
                out.write(data)
            if dest.read_bytes() != data:
                raise ValueError("APK write failed")
            digest = hashlib.sha256(data).hexdigest()
            (keys / (digest + ".approved")).touch(mode=0o600, exist_ok=True)
            print(len(data), digest)


if __name__ == "__main__":
    main()
