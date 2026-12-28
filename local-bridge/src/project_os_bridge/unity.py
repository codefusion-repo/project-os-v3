"""Bind one Unity QA Player to the Job's existing visual channel."""
import os
from pathlib import Path
import re
import secrets
import time

from .visual import MAX_IMAGE, MODES, PNG, serve_visual


class DirectoryMailbox:
    """Created by the Job before launch. Pass only to its child as LUCHTAR_QA_DIR."""

    def __init__(self, directory):
        self.root = Path(directory).resolve()
        self.root.mkdir(mode=0o700)

    def read(self, name):
        try:
            with (self.root / name).open("rb") as stream:
                return stream.read(MAX_IMAGE + 1 if name == "frame.png" else 128)
        except FileNotFoundError:
            return b""

    def submit(self, request):
        staged = self.root / "request.tmp"
        staged.write_bytes(request)
        # Never overwrite a command whose completion is uncertain.
        os.link(staged, self.root / "in")
        staged.unlink()


class AndroidMailbox:
    """run_as is a private callback pinned to one verified QA package, PID and transport."""

    def __init__(self, run_as):
        self.run_as = run_as

    def read(self, name):
        if name not in ("ready", "out", "frame.png"):
            raise ValueError("UNITY_INVALID_FILE")
        return self.run_as("cat", "files/luchtar/" + name)

    def submit(self, request):
        if not re.fullmatch(rb"[0-9a-f]{32} [0-9a-f]{32} (capture|resume|pause|step|slow) [1-9][0-9]?", request):
            raise ValueError("UNITY_INVALID_COMMAND")
        # Android may deny hard links. Rename within the private directory, then
        # check the source: mv -n can report success after skipping a busy inbox.
        publish = """
            cd files/luchtar || exit 1
            trap 'rm -f "$2"' EXIT
            printf %s "$1" > "$2" && mv -nT "$2" in && [ ! -e "$2" ]
        """
        self.run_as("sh", "-c", publish, "qa", request.decode("ascii"), secrets.token_hex(16))


class UnityPlayer:
    """One request in flight. hz describes stepped Update, never FixedUpdate."""
    hz = 60

    def __init__(self, mailbox, active):
        self.mailbox = mailbox
        self.active = active
        self.mode = "normal"
        self.tick = 0
        self.session = mailbox.read("ready") if active() else b""
        if not re.fullmatch(rb"[0-9a-f]{32}", self.session):
            raise ValueError("UNITY_NOT_READY")

    def sync(self, active):
        return active() and self.mailbox.read("ready") == self.session

    def wait_seconds(self):
        return .25

    def _request(self, action, steps=1):
        if not self.sync(self.active):
            raise ValueError("UNITY_STALE_SESSION")
        token = secrets.token_hex(16).encode()
        self.mailbox.submit(b" ".join((self.session, token, action.encode(), str(steps).encode())))
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline and self.active():
            reply = self.mailbox.read("out").split()
            if reply[:1] != [token]:
                time.sleep(.01)
                continue
            if len(reply) != 4 or reply[1] != b"ok" or not self.sync(self.active):
                raise ValueError("UNITY_UNCONFIRMED")
            mode, tick = reply[2].decode("ascii"), int(reply[3])
            if mode not in MODES or not self.tick <= tick < 2**64:
                raise ValueError("UNITY_INVALID_CLOCK")
            self.mode, self.tick = mode, tick
            return
        raise TimeoutError("UNITY_UNCONFIRMED")

    def control(self, command, active):
        action, steps = command["action"], command["ticks"]
        if type(steps) is not int or not 1 <= steps <= 60 or not active():
            return False
        if action not in ("pause", "resume", "slow", "step") or (action != "step" and steps != 1):
            return False
        before = self.tick if action == "step" and self.mode == "paused" else None
        self._request(action, steps)
        expected = {"pause": "paused", "step": "paused", "resume": "normal", "slow": "slow"}
        return self.mode == expected[action] and (before is None or self.tick == before + steps)

    def capture(self):
        self._request("capture")
        frame = self.mailbox.read("frame.png")
        if not self.sync(self.active) or not frame.startswith(PNG) or len(frame) > MAX_IMAGE:
            raise ValueError("UNITY_FRAME_UNAVAILABLE")
        return frame

    def close(self):
        if self.mode != "normal" and self.sync(self.active):
            self._request("resume")


def serve_unity(mailbox, apply_gesture, active, *, actions=None):
    """The scenario supplies target/focus checks and input scoped to its Player."""
    player = UnityPlayer(mailbox, active)
    try:
        serve_visual(player.capture, apply_gesture, active, clock=player, actions=actions)
    finally:
        player.close()
