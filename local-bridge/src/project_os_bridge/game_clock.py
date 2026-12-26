"""Fixed-step simulation owned by a single cooperative QA session."""
import time


class GameClock:
    """Call advance once per simulation tick, never change a host or device clock."""

    def __init__(self, advance, *, hz=60, paused=False):
        if type(hz) is not int or not 10 <= hz <= 240:
            raise ValueError("Invalid tick rate")
        self.advance = advance
        self.hz = hz
        self.tick = 0
        self.mode = "paused" if paused else "normal"
        self.last_ns = time.monotonic_ns()

    @property
    def period_ns(self):
        return (4 if self.mode == "slow" else 1) * 1_000_000_000 // self.hz

    def wait_seconds(self):
        if self.mode == "paused":
            return 0.25
        remaining = self.last_ns + self.period_ns - time.monotonic_ns()
        return max(0.001, remaining / 1_000_000_000)

    def sync(self, active):
        if self.mode == "paused":
            return True
        due = (time.monotonic_ns() - self.last_ns) // self.period_ns
        self.last_ns += due * self.period_ns
        # Skip excess wall time after a stall instead of starving input with catch-up.
        return self._advance(min(due, 4), active)

    def control(self, command, active):
        self.mode = {"pause": "paused", "resume": "normal", "slow": "slow", "step": "paused"}[command["action"]]
        self.last_ns = time.monotonic_ns()
        return command["action"] != "step" or self._advance(command["ticks"], active)

    def _advance(self, count, active):
        for _ in range(count):
            if not active():
                return False
            self.advance()
            self.tick += 1
        return True
