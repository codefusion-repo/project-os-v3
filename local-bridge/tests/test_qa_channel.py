"""Real queue, child and protected sockets. Only the Android device is simulated."""
import ctypes
import errno
import hashlib
import io
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from project_os_bridge import android, worker
from project_os_bridge.artifacts import Artifacts
from project_os_bridge.core import Jobs
from project_os_bridge.process_owner import identity
from project_os_bridge.visual import MAX_IMAGE, PNG
from visual_target import Target as Scene


PACKAGE = "org.example.test.qa"
NONCE = "d" * 32
DIGEST = "e" * 64
REVISION = "f" * 40
READY = android.Observation("READY", 7)


def packet(number, png, age=1):
    return struct.pack("!iqi", number, age, len(png)) + png


def scenario(expected, port):
    """Runs inside the terminal child. It never receives the ADB transport."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
    import qa_android
    from project_os_bridge.qa import Project, Target, bind, current_job
    from project_os_bridge.qa_actions import Rule

    for number in (5037, int(port)):
        with socket.socket() as probe:
            assert probe.connect_ex(("127.0.0.1", number)) == errno.EACCES
    status, generation = qa_android.current()
    assert status == "READY"
    root = Path.cwd()
    target = Target(current_job(), str(generation), "demo", root, PACKAGE, "android",
                    "qa", REVISION, DIGEST, frozenset({"drag", "inspect"}))

    def current():
        return target if qa_android.current() == ("READY", generation) else None

    def denied(name):
        import time
        request = f"!{generation} {time.monotonic_ns() + 1_000_000_000} {name}".encode()
        assert qa_android._exchange(request) == ("DENIED", generation)

    denied("undeclared")
    session = bind(Project(root, None, "qa"), [target], current=current)
    rule = Rule("drag", lambda data: hashlib.sha256(data).hexdigest() != expected,
                lambda data: hashlib.sha256(data).hexdigest() == expected, max_age_ms=3000)
    session.run("move", rule, lambda: qa_android.frame(generation),
                qa_android.action(generation, lambda _: "move"))
    denied("move")


class ProtectedSessionTests(unittest.TestCase):
    def test_boot_recovery_fresh_grant_one_input_and_observed_effect(self):
        if ctypes.CDLL(None).syscall(444, 0, 0, 1) < 4:
            self.skipTest("Landlock network support required")
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        cwd = root / "app"
        cwd.mkdir()
        registration = root / "registration"
        registration.touch()
        jobs = Jobs(root)
        actor = "tester"
        receipt = {"package": PACKAGE, "revision": REVISION, "sha256": DIGEST, "stage": "qa",
                   "profile": "qa", "frame_channel": NONCE}
        (cwd / "qa.json").write_text(json.dumps(receipt))
        source = jobs.submit(actor, ["true"], str(cwd), "build")["job_id"]
        worker.run_pending(jobs, enabled=lambda: True)
        artifact = Artifacts(jobs).register(actor, source, "qa.json", None)
        target = {"package": PACKAGE, "receipt_id": artifact["artifact_id"], "usb_id": "f00d:1234",
                  "actions": {"move": {"action": "drag", "pixels": [40, 10, 110, 10]}}}
        old = jobs.submit(actor, ["false"], str(cwd), "old", android_qa=target)["job_id"]
        jobs.claim()
        jobs.attach(old, {**identity(os.getpid()), "boot": "old-boot-fixture"}, str(cwd))

        scene = Scene()
        scene.row = 0
        scene.delta = 10
        before = scene.capture()
        scene.swipe({"start": {"x": 40, "y": 10}, "end": {"x": 110, "y": 10}})
        self.assertTrue(scene.last_hit)
        after = scene.capture()
        actions = []
        observations = []

        def shell(transport, command, emulator=None, *, allowed=lambda: True):
            self.assertEqual(transport, READY.transport)
            self.assertTrue(allowed())
            if command == b"cat /proc/uptime":
                return b"10.00 1.00"
            self.assertIn(PACKAGE.encode(), command)
            if b"sha256sum" in command:
                return DIGEST.encode()
            self.assertIn(b"input swipe 40 10 110 10", command)
            actions.append(command)
            return b"SENT"

        def transport(number, emulator, allowed):
            self.assertEqual(number, READY.transport)
            self.assertTrue(allowed())
            png = after if actions else before
            observations.append(png)
            n = len(observations) * 2
            # Reserve space for _request() and respond with two app renders.
            service = b"localabstract:lab" + NONCE.encode()
            return io.BytesIO(bytes(4 + len(service)) + b"OKAY" + packet(n-1, before) + packet(n, png))

        private = self.enterContext(socket.socket())
        private.bind(("127.0.0.1", 0))
        executable = [sys.executable, "-B", str(Path(__file__).resolve()),
                      hashlib.sha256(after).hexdigest(), str(private.getsockname()[1])]
        new = jobs.submit(actor, executable, str(cwd), "fresh", android_qa=target)["job_id"]
        with (patch.dict(os.environ, LUCHTAR_ADB_ISOLATION="0"),
              patch.object(android, "POLICY", registration),
              patch.object(android, "_registered", return_value=b"a" * 64),
              patch.object(android, "_observe", return_value=READY),
              patch.object(android, "_transport", side_effect=transport),
              patch.object(android, "_shell", side_effect=shell)):
            worker.run_pending(Jobs(root), enabled=lambda: True)
        interrupted = jobs.get(actor, old)
        self.assertEqual((interrupted["state"], interrupted["cleanup"], interrupted["effects"]),
                         ("INTERRUPTED", "boot_changed", "verification_required"))
        self.assertEqual(jobs.get(actor, new)["state"], "SUCCEEDED",
                         jobs.evidence(actor, new, "stderr", 0, 2048)["log"]["text"])
        self.assertEqual(len(actions), 1)
        self.assertEqual(observations, [before, after])

    def test_device_checks_consume_full_output_and_preserve_exact_ack(self):
        from project_os_bridge.android_input import unlocked
        # Early exit from grep closes the pipe. Android sends that diagnostic
        # on the same channel as the digest and the input acknowledgement.
        script = """
am() { printf '0\\n'; }
dumpsys() {
    case "$1 $2" in
        "power ") echo mWakefulness=Awake ;;
        "window policy") echo "showing=$LOCKED"; echo showing=false ;;
        "window ") echo "mCurrentFocus=Window{x u0 org.example.test.qa/.Game}" ;;
    esac
    head -c 262144 /dev/zero | tr '\\000' x || echo 'writer failed' >&2
}
"""
        for locked in ("false", "true"):
            reply = subprocess.run(["sh", "-c", f"LOCKED={locked}\n" + script
                                    + unlocked(PACKAGE).decode() + " && echo SENT"],
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=5)
            self.assertEqual(reply.stdout, b"SENT\n" if locked == "false" else b"")

    def test_slow_final_focus_never_sends_an_expired_tap(self):
        from project_os_bridge.android_input import Grant
        script = """
am() { echo 0; }
dumpsys() {
    case "$1 $2" in
        "power ") echo mWakefulness=Awake ;;
        "window policy") echo showing=false ;;
        "window ") sleep "$DELAY"; echo "mCurrentFocus=Window{x u0 org.example.test.qa/.Game}" ;;
    esac
}
input() { echo tap >&2; }
"""
        def shell(transport, command, emulator=None, *, allowed=lambda: True):
            if b"sha256sum" in command:
                return DIGEST.encode()
            if command == b"cat /proc/uptime":
                return Path("/proc/uptime").read_bytes().strip()
            reply = subprocess.run(["sh", "-c", f"DELAY={delay}\n" + script + command.decode()],
                                   capture_output=True, timeout=4)
            calls.append(reply.stderr)
            return reply.stdout.strip()

        for delay, budget, expected in (("0.30", 150, b""), ("0", 3000, b"tap\n")):
            calls = []
            grant = Grant(DIGEST, {"one": "tap 1 2"}, None)
            with patch.object(android, "_shell", side_effect=shell):
                packet = f"!1 {time.monotonic_ns()+budget*1000000} one".encode()
                status = android._dispatch(packet, READY, 1, {"package": PACKAGE}, lambda: True, grant)
            self.assertEqual(calls, [expected])
            self.assertEqual(status, "SENT" if expected else "UNCONFIRMED")

    def test_stale_repeated_incomplete_and_oversized_renders_stop(self):
        for invalid in (packet(3, PNG), packet(4, PNG, 300_000_001), packet(4, PNG)[:-1],
                        packet(4, PNG + bytes(MAX_IMAGE)), packet(4, b"other"), b""):
            with self.assertRaises(OSError):
                android._read_frame(io.BytesIO(invalid), 3)

    def test_frame_withheld_if_revoked_or_focus_changes_during_capture(self):
        from project_os_bridge.android_input import Grant
        grant = Grant(DIGEST, {}, NONCE)
        target = {"package": PACKAGE, "usb_id": "f00d:1234"}
        for state in (android.Observation("INACTIVE"), android.Observation("APP_NOT_READY"),
                      android.Observation("READY", 8)):
            with (patch.object(android, "_verified", return_value=True),
                  patch.object(android, "_transport", return_value=io.BytesIO(packet(1, PNG) + packet(2, PNG))),
                  patch.object(android, "_request") as request,
                  patch.object(android, "observe", return_value=state), self.assertRaises(OSError)):
                android._frame(READY, target, lambda: True, grant, 0)
            self.assertEqual(request.call_args.args[1], b"localabstract:lab" + NONCE.encode())


if __name__ == "__main__":
    scenario(*sys.argv[1:])
