"""Supervise the authenticated loopback Bridge and its HTTPS tunnel."""
import argparse
import fcntl
import json
import os
import re
import signal
import ssl
import subprocess
import sys
import threading
import time
import stat
from pathlib import Path

from .workos_auth import load_config, private_directory, private_file
from .authenticated import tls_options
from .service_setup import checked_path
from .readiness import read_metadata, verify_metadata


def read_private(path, limit):
    if private_file(path).st_size > limit:
        raise ValueError("Private configuration too large")
    return path.read_text(encoding="utf-8")


def commands(root):
    checked_path(root)
    private_directory(root)
    verifier = load_config(root / "oauth.json", root / "state")
    service = root / "service"
    private_directory(service)
    config = json.loads(read_private(service / "runtime.json", 64 * 1024))
    if not isinstance(config, dict) or set(config) != {"tunnel", "tunnel_id"}:
        raise ValueError("Invalid service configuration")
    tunnel = checked_path(Path(config["tunnel"]))
    info = tunnel.stat()
    if not tunnel.is_file() or info.st_uid not in (0, os.getuid()) or info.st_mode & 0o022 or not os.access(tunnel, os.X_OK):
        raise PermissionError("Trusted executable required")
    if config["tunnel_id"] != verifier.resource.rsplit("/", 1)[-1]:
        raise ValueError("Tunnel identity mismatch")
    key = read_private(service / "runtime-key", 4096)
    if not re.fullmatch(r"[!-~]{16,4096}", key):
        raise ValueError("Invalid runtime key")
    if read_private(service / "tunnel.yaml", 16) != "{}\n":
        raise ValueError("Unexpected tunnel configuration")
    ca, cert, cert_key = (service / name for name in ("ca.pem","server.pem","server-key.pem"))
    private_file(ca)
    tls_options(cert, cert_key)
    # Trust only this private CA for the readiness probe.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cafile=str(ca))
    home = Path.home()
    providers = home / ".local/share/project-os-v3/providers"
    managed = tuple(providers / name for name in ("node/bin", "npm/bin", "supabase", "aws/bin", "oci/cli-bin", "gcloud/bin",
        "flutter/bin", "jdk/bin", "android/cmdline-tools/latest/bin", "android/platform-tools", "gradle/bin"))
    # User systemd supplies the installation's native PATH. Relative entries
    # would resolve differently in each Job's working directory.
    native = [Path(entry) for entry in os.get_exec_path() if os.path.isabs(entry)]
    fallback = (home / ".local/bin", Path("/usr/local/bin"), Path("/usr/bin"), Path("/bin"))
    # The installed clients live here. Keep native Python first and preserve
    # the venv path even when sys.executable is a symlink to host Python.
    venv_bin = Path(sys.prefix) / "bin"
    paths = [path for path in (*managed, *native, *fallback) if path != venv_bin]
    env = {"PATH": os.pathsep.join(map(str, dict.fromkeys((*paths, venv_bin)))),
           "HOME": str(home), "LC_ALL": "C", "XDG_RUNTIME_DIR": f"/run/user/{os.getuid()}"}
    for name in ("GH_CONFIG_DIR", "XDG_CONFIG_HOME", "XDG_DATA_HOME",
                 "CODEX_HOME", "ANDROID_HOME", "ANDROID_SDK_ROOT", "JAVA_HOME"):
        if os.environ.get(name):
            env[name] = os.environ[name]
    for variable, name, executable in (("JAVA_HOME", "jdk", "bin/javac"),
            ("ANDROID_HOME", "android", "cmdline-tools/latest/bin/sdkmanager"),
            ("ANDROID_SDK_ROOT", "android", "cmdline-tools/latest/bin/sdkmanager")):
        directory = providers / name
        if (directory / executable).is_file():
            env[variable] = str(directory)
        elif env.get(variable) == str(directory):
            env.pop(variable, None)
    bridge = [sys.executable, "-I", "-m", "project_os_bridge.authenticated",
              "--config",str(root/"oauth.json"),"--state-dir",str(root/"state"),
              "--tls-cert",str(cert),"--tls-key",str(cert_key),
              "--supervised-ca",str(ca)]
    tunnel_cmd = [str(tunnel),"run","--config",str(service/"tunnel.yaml"),
                  "--mcp.server-url","https://127.0.0.1:8765/mcp",
                  "--ca-bundle",str(ca),"--mcp.oauth-trusted-origin",verifier.issuer]
    tunnel_env = {"PATH": "/usr/bin:/bin", "HOME": str(home), "LC_ALL": "C",
                  "CONTROL_PLANE_TUNNEL_ID": config["tunnel_id"], "CONTROL_PLANE_API_KEY": key}
    # The private HTTP observation is scoped to this systemd invocation.
    if os.environ.get("INVOCATION_ID"):
        env["INVOCATION_ID"] = os.environ["INVOCATION_ID"]
    return bridge, tunnel_cmd, env, tunnel_env, context, verifier


def request_stop(child):
    if child is not None and child.poll() is None:
        child.terminate()


def wait_child(child, timeout):
    if child is None or child.poll() is not None:
        return
    try:
        child.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        child.kill()
        child.wait(timeout=5)
        raise RuntimeError("Forced child termination; inspect local state")


def stop_child(child, timeout):
    request_stop(child)
    wait_child(child, timeout)


def stop_children(tunnel, bridge):
    # Signal both before waiting: the worker must stop accepting new dispatch
    # while a slow tunnel is exiting. Preserve tunnel-first signal ordering.
    try:
        request_stop(tunnel)
    finally:
        try:
            request_stop(bridge)
        finally:
            try:
                wait_child(tunnel, 10)
            finally:
                wait_child(bridge, 90)


class BridgeExited(RuntimeError):
    """A stopped child, with an explicit transient/configuration distinction."""
    def __init__(self, message, *, retryable=True):
        super().__init__(message)
        self.retryable = retryable


def drain_bridge_stderr(stream):
    """Drain the pipe without retaining raw text, secrets or arbitrary logs."""
    known = re.compile(rb"BRIDGE_STARTUP_FAILURE stage=(configuration|receipt|tls|oauth|worker)\n")
    emitted = 0
    continued = False
    try:
        with stream:
            while True:
                line = stream.readline(4096)
                if not line:
                    return
                if not continued and emitted < 12 and known.fullmatch(line):
                    print(line.decode("ascii").strip(), flush=True)
                    emitted += 1
                continued = not line.endswith(b"\n")
    except OSError:
        print("BRIDGE_DIAGNOSTIC_UNAVAILABLE", flush=True)


def supervise(bridge_cmd, tunnel_cmd, env, tunnel_env, context, verifier, stop):
    bridge = tunnel = reader = None
    # Check the port before starting the child; never reuse an existing listener.
    import socket
    try:
        with socket.socket() as listener:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind(("127.0.0.1",8765))
    except OSError:
        print("BRIDGE_LOCAL_PORT_UNAVAILABLE", flush=True)
        raise
    try:
        if stop.is_set():
            return
        try:
            bridge = subprocess.Popen(bridge_cmd, env=env, stdin=subprocess.DEVNULL,
                                      stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        except OSError as exc:
            print(f"BRIDGE_START_FAILED errno={exc.errno}", flush=True)
            raise
        reader = threading.Thread(target=drain_bridge_stderr, args=(bridge.stderr,), daemon=True)
        reader.start()
        deadline = time.monotonic()+30
        while not stop.is_set():
            code = bridge.poll()
            if code is not None:
                print(f"BRIDGE_EXIT phase=startup code={code}", flush=True)
                if code == 2:
                    print("BRIDGE_STARTUP_CONFIGURATION_ERROR", flush=True)
                raise BridgeExited("Bridge exited during startup", retryable=code != 2)
            if time.monotonic() >= deadline:
                print("BRIDGE_TLS_READINESS_TIMEOUT", flush=True)
                raise RuntimeError("Local TLS readiness failed")
            try:
                metadata = read_metadata(context)
                verify_metadata(metadata, verifier)
                break
            except (OSError, ValueError):
                stop.wait(0.25)
        if stop.is_set():
            return
        failures = 0
        retry_at = 0.0
        launched_at = 0.0
        while not stop.is_set():
            code = bridge.poll()
            if code is not None:
                print(f"BRIDGE_EXIT phase=running code={code}", flush=True)
                raise BridgeExited("Bridge exited")
            now = time.monotonic()
            if tunnel is not None:
                code = tunnel.poll()
                if code is not None:
                    print(f"TUNNEL_EXIT code={code}; bridge retained", flush=True)
                    tunnel = None
                    if now - launched_at >= 60:
                        failures = 0
                    failures += 1
                    retry_at = now + (60 if failures >= 3 else 2)
            if tunnel is None and now >= retry_at:
                try:
                    tunnel = subprocess.Popen(tunnel_cmd, env=tunnel_env, stdin=subprocess.DEVNULL,
                                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    launched_at = now
                    print("HTTPS_BRIDGE_READY; TUNNEL_STARTED (remote readiness unverified)", flush=True)
                except OSError as exc:
                    print(f"TUNNEL_START_FAILED errno={exc.errno}; bridge retained", flush=True)
                    failures += 1
                    retry_at = now + (60 if failures >= 3 else 2)
            stop.wait(0.5)
    finally:
        try:
            stop_children(tunnel, bridge)
        finally:
            if reader is not None:
                reader.join(timeout=2)


def run(root):
    if os.getuid() == 0:
        raise PermissionError("Unprivileged account required")
    checked_path(root)
    private_directory(root / "service")
    fd = os.open(root/"service"/"supervisor.lock",os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW|os.O_NONBLOCK,0o600)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_nlink != 1 or info.st_mode & 0o077):
            raise PermissionError("Unsafe supervisor lock")
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        from .maintenance_guard import require_no_installation
        require_no_installation(Path(sys.executable))
        try:
            bridge_cmd, tunnel_cmd, env, tunnel_env, context, verifier = commands(root)
        except (OSError, ValueError, RuntimeError, KeyError, TypeError):
            print("BRIDGE_STARTUP_FAILURE stage=configuration", flush=True)
            raise
        stop = threading.Event()
        for sig in (signal.SIGINT, signal.SIGTERM):
            signal.signal(sig, lambda *_:stop.set())
        for attempt in range(3):
            try:
                supervise(bridge_cmd, tunnel_cmd, env, tunnel_env, context, verifier, stop)
                return
            except BridgeExited as exc:
                if stop.is_set():
                    return
                if not exc.retryable or attempt == 2:
                    raise
                print(f"BRIDGE_RECOVERY attempt={attempt + 1}", flush=True)
                if stop.wait(2):
                    return
    finally:
        os.close(fd)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root",type=Path,required=True)
    args=parser.parse_args()
    os.umask(0o077)
    try:
        run(args.root)
    except (OSError, ValueError, RuntimeError, KeyError, TypeError):
        print("SUPERVISOR_BLOCKED_OR_FAILED; inspect local configuration",file=sys.stderr)
        raise SystemExit(1)


if __name__=="__main__":
    main()
