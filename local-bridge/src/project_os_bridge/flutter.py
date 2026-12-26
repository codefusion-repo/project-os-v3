"""Use the Job's existing visual channel with an isolated Flutter Web runner."""
from .visual import serve_visual


class FlameClock:
    """Ticks count requested engine steps, not elapsed frames or physics."""
    hz = 60

    def __init__(self, command):
        self.command = command
        self.mode = "normal"
        self.tick = 0

    def wait_seconds(self):
        return .25

    def sync(self, active):
        return active() and self.command("status", 1) == f"{self.mode}:{self.tick}"

    def control(self, command, active):
        action, ticks = command["action"], command["ticks"]
        if type(ticks) is not int or not 1 <= ticks <= 60 or not active():
            return False
        if action == "step":
            if self.mode != "paused":
                return False
            target, tick = "paused", self.tick + ticks
        elif action in ("pause", "resume") and ticks == 1:
            target, tick = ("paused" if action == "pause" else "normal"), self.tick
        else:
            return False
        if self.command(action, ticks) != f"{target}:{tick}":
            return False
        self.mode, self.tick = target, tick
        return True


def serve_flutter(capture, apply_gesture, active, *, flame=None):
    """The scenario pins its page, focus and session before each operation."""
    if flame is None:
        return serve_visual(capture, apply_gesture, active)
    if not active() or flame("bind", 1) != "normal:0":
        raise ValueError("FLAME_NOT_READY")
    try:
        serve_visual(capture, apply_gesture, active, clock=FlameClock(flame))
    finally:
        if active():
            flame("close", 1)
