"""Supervise the authenticated loopback Bridge and its HTTPS tunnel."""
import argparse
from contextlib import ExitStack
from dataclasses import dataclass, field
import json
import os
import re
import signal
import socket
import ssl
import subprocess
import sys
import threading
import time
from pathlib import Path

from .diagnostics import STARTUP_FAILURE, WORKER_FAILURE
from .workos_auth import load_config, private_directory, private_file
from .lifecycle import exclusive_lock
from .service_setup import checked_path, valid_runtime_key
from .maintenance import Maintenance, save
from .tunnels import OBSERVATION, additional, controls, reconcile, registered, selected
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
    if key and not valid_runtime_key(key):
        raise ValueError("Invalid runtime key")
    if read_private(service / "tunnel.yaml", 16) != "{}\n":
        raise ValueError("Unexpected tunnel configuration")
    ca, cert, cert_key = (service / name for name in ("ca.pem","server.pem","server-key.pem"))
    private_file(ca)
    from .authenticated import tls_options
    tls_options(cert, cert_key)
    # Trust only this private CA for the readiness probe.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cafile=str(ca))
    home = Path.home()
    providers = home / ".local/share/project-os-v3/providers"
    managed = tuple(providers / name for name in ("node/bin", "npm/bin", "supabase", "aws/bin", "oci/cli-bin", "gcloud/bin",
        "flutter/bin", "jdk/bin", "android/cmdline-tools/latest/bin", "android/platform-tools", "gradle/bin", "unity/bin"))
    # User systemd supplies the installation's native PATH. Relative entries
    # would resolve differently in each Job's working directory.
    native = [Path(entry) for entry in os.get_exec_path() if os.path.isabs(entry)]
    fallback = (home / ".local/bin", Path("/usr/local/bin"), Path("/usr/bin"), Path("/bin"))
    # The installed clients live here. Keep native Python first and preserve
    # the venv path even when sys.executable is a symlink to host Python.
    venv_bin = Path(sys.prefix) / "bin"
    paths = [path for path in (*managed, *native, *fallback) if path != venv_bin]
    local_bin = home / ".local/bin"
    admin_bin = Path("/usr/local/sbin")
    if (local_bin / "luchtar").is_file() and admin_bin in paths:
        paths = [path for path in paths if path != local_bin]
        paths.insert(paths.index(admin_bin), local_bin)
    env = {"PATH": os.pathsep.join(map(str, dict.fromkeys((*paths, venv_bin)))),
           "HOME": str(home), "LC_ALL": "C", "XDG_RUNTIME_DIR": f"/run/user/{os.getuid()}"}
    for name in ("GH_CONFIG_DIR", "XDG_CONFIG_HOME", "XDG_DATA_HOME",
                 "CODEX_HOME", "ANDROID_HOME", "ANDROID_SDK_ROOT", "JAVA_HOME", "LUCHTAR_ADB_ISOLATION"):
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


def stop_children(tunnels, bridge):
    # Signal all children before waiting. A failure must not strand siblings.
    with ExitStack() as waits, ExitStack() as signals:
        for child, timeout in [(bridge, 90), *((tunnel, 10) for tunnel in tunnels)]:
            waits.callback(wait_child, child, timeout)
            signals.callback(request_stop, child)


@dataclass
class Tunnel:
    command: list
    env: dict = field(repr=False)
    port: int
    resource: str
    child: subprocess.Popen | None = None
    failures: int = 0
    retry_at: float = 0
    launched_at: float = 0

    def tick(self, now, enabled=True):
        if not enabled:
            if self.child is not None:
                try:
                    stop_child(self.child, 10)
                except (OSError, RuntimeError, subprocess.TimeoutExpired):
                    # Never take down the Bridge or a sibling on a failed stop.
                    return
                self.child = None
            self.failures = self.retry_at = 0
            return
        if self.child is not None:
            code = self.child.poll()
            if code is None:
                return
            print(f"TUNNEL_EXIT code={code}; bridge retained port={self.port}", flush=True)
            self.child = None
            if now - self.launched_at >= 60:
                self.failures = 0
        elif now < self.retry_at:
            return
        else:
            try:
                self.child = subprocess.Popen(self.command, env=self.env, stdin=subprocess.DEVNULL,
                                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                self.launched_at = now
                print("HTTPS_BRIDGE_READY; TUNNEL_STARTED (remote readiness unverified)", flush=True)
                return
            except OSError as exc:
                print(f"TUNNEL_START_FAILED errno={exc.errno}; bridge retained port={self.port}", flush=True)
        self.failures += 1
        self.retry_at = now + (60 if self.failures >= 3 else 2)


class BridgeExited(RuntimeError):
    """A stopped child, with an explicit transient/configuration distinction."""
    def __init__(self, message, *, retryable=True):
        super().__init__(message)
        self.retryable = retryable


def drain_bridge_stderr(stream):
    """Drain the pipe without retaining raw text, secrets or arbitrary logs."""
    known = re.compile(f"({STARTUP_FAILURE}|{WORKER_FAILURE})\n".encode("ascii"))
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


def start_bridge(bridge_cmd, tunnel_cmd, env, tunnel_env, verifier, extra):
    tunnels = []
    if tunnel_env.get("CONTROL_PLANE_API_KEY") != "":
        tunnels.append(Tunnel(tunnel_cmd, tunnel_env, 8765, verifier.resource))
    # Reserve every loopback socket until the Bridge inherits it. The
    # ephemeral ports are local transport details, never OAuth identities.
    with ExitStack() as sockets:
        fds = []
        for resource, key in [(verifier.resource, None), *extra.items()]:
            listener = sockets.enter_context(socket.socket())
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                listener.bind(("127.0.0.1", 8765 if key is None else 0))
            except OSError:
                print("BRIDGE_LOCAL_PORT_UNAVAILABLE", flush=True)
                raise
            fds.append(listener.fileno())
            if key is not None:
                port = listener.getsockname()[1]
                cmd = tunnel_cmd.copy()
                cmd[cmd.index("--mcp.server-url") + 1] = f"https://127.0.0.1:{port}/mcp"
                cmd[cmd.index("--mcp.oauth-trusted-origin") + 1] = verifier.for_resource(resource).issuer
                cmd.extend(["--health.listen-addr", "127.0.0.1:0"])
                client_env = dict(tunnel_env, CONTROL_PLANE_TUNNEL_ID=resource.rsplit("/", 1)[-1],
                                  CONTROL_PLANE_API_KEY=key)
                tunnels.append(Tunnel(cmd, client_env, port, resource))
        args = [f"--listener-fd={fd}" for fd in fds]
        try:
            bridge = subprocess.Popen(bridge_cmd + args, env=env, pass_fds=fds, stdin=subprocess.DEVNULL,
                                      stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        except OSError as exc:
            print(f"BRIDGE_START_FAILED errno={exc.errno}", flush=True)
            raise
    return bridge, tunnels


def tick_clients(tunnels, now, stop, state, previous):
    try:
        settings = controls(state) if state else {}
    except (OSError, ValueError):
        settings = None  # Fail closed without interrupting the worker.
    clients = {}
    for tunnel in tunnels:
        if stop.is_set():
            return
        enabled = settings is not None and selected(settings, tunnel.resource)
        tunnel.tick(now, enabled)
        status = "running" if tunnel.child is not None else "retrying" if enabled else "stopped"
        clients[tunnel.resource] = [status, tunnel.port]
    if state and clients != previous:
        try:
            save(state / OBSERVATION, {"invocation": os.environ.get("INVOCATION_ID"), "clients": clients})
        except (OSError, ValueError):
            return  # A diagnostic write must not terminate running Jobs.
    return clients


def supervise(bridge_cmd, tunnel_cmd, env, tunnel_env, context, verifier, stop, *, extra=None, state=None):
    if stop.is_set():
        return
    bridge, tunnels = start_bridge(bridge_cmd, tunnel_cmd, env, tunnel_env, verifier, extra or {})
    reader = None
    try:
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
                # The maintenance probe survives removal of the first client.
                verify_metadata(read_metadata(context, 8765), verifier)
                for tunnel in tunnels:
                    if tunnel.port == 8765:
                        continue
                    verify_metadata(read_metadata(context, tunnel.port), verifier, resource=tunnel.resource)
                break
            except (OSError, ValueError):
                stop.wait(0.25)
        if stop.is_set():
            return
        previous = None
        while not stop.is_set():
            code = bridge.poll()
            if code is not None:
                print(f"BRIDGE_EXIT phase=running code={code}", flush=True)
                raise BridgeExited("Bridge exited")
            previous = tick_clients(tunnels, time.monotonic(), stop, state, previous)
            stop.wait(0.5)
    finally:
        try:
            stop_children([t.child for t in tunnels], bridge)
        finally:
            if reader is not None:
                reader.join(timeout=2)


def run(root):
    if os.getuid() == 0:
        raise PermissionError("Unprivileged account required")
    checked_path(root)
    private_directory(root / "service")
    with exclusive_lock(root / "service/supervisor.lock"):
        from .maintenance_guard import require_no_installation, require_no_local_recovery
        require_no_installation(Path(sys.executable))
        try:
            require_no_local_recovery(root)
            bridge_cmd, tunnel_cmd, env, tunnel_env, context, verifier = commands(root)
            with Maintenance(root, Path(sys.prefix).parent.parent).locked():
                reconcile(root / "state", registered(root, verifier.resource))
            extra = additional(root, verifier.resource)
        except (OSError, ValueError, RuntimeError, KeyError, TypeError):
            print("BRIDGE_STARTUP_FAILURE stage=configuration", flush=True)
            raise
        stop = threading.Event()
        for sig in (signal.SIGINT, signal.SIGTERM):
            signal.signal(sig, lambda *_:stop.set())
        for attempt in range(3):
            try:
                supervise(bridge_cmd, tunnel_cmd, env, tunnel_env, context, verifier, stop, extra=extra, state=root / "state")
                return
            except BridgeExited as exc:
                if stop.is_set():
                    return
                if not exc.retryable or attempt == 2:
                    raise
                print(f"BRIDGE_RECOVERY attempt={attempt + 1}", flush=True)
                if stop.wait(2):
                    return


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
