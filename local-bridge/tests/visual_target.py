"""Synthetic target for visual_exchange. No Android or game assets."""
import secrets
import struct
import sys
import time
import zlib

from project_os_bridge.visual import serve_visual


def chunk(kind, body):
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))


class Target:
    def __init__(self):
        self.last_hit = None
        self.start_round()

    def start_round(self):
        self.row = secrets.randbelow(3)
        self.delta = secrets.choice((-1, 1)) * (8 + secrets.randbelow(6))
        self.x = 80
        self.remaining = 3

    def swipe(self, gesture):
        start = gesture["start"]
        end = gesture["end"]
        self.last_hit = bool(end and start["y"] * 3 // 1000 == self.row
                             and (end["x"] - start["x"]) * self.delta > 0)
        self.start_round()

    def advance(self):
        self.x += self.delta
        if self.x < 22 or self.x > 138:
            self.delta = -self.delta

    def sample(self):
        if self.remaining:
            self.advance()
            self.remaining -= 1
        return self.capture()

    def capture(self):
        pixels = [bytearray(b"\x10\x20\x38" * 160) for _ in range(120)]
        for y in (39, 79):
            pixels[y] = b"\x48\x64\x82" * 160
        if self.last_hit is not None:
            color = b"\x37\xee\x8d" if self.last_hit else b"\xf2\x46\x54"
            pixels[:5] = [color * 160] * 5
        for dy in range(-9, 10):
            width = int((81 - dy * dy) ** 0.5)
            line = pixels[20 + self.row * 40 + dy]
            line[(self.x - width)*3:(self.x + width + 1)*3] = b"\xff\xbe\x43" * (2*width + 1)
        body = b"".join(b"\0" + line for line in pixels)
        return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 160, 120, 8, 2, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(body)) + chunk(b"IEND", b""))


if __name__ == "__main__":
    target = Target()
    deadline = time.monotonic() + 120
    clock = None
    if "--game" in sys.argv:
        from project_os_bridge.game_clock import GameClock
        clock = GameClock(target.advance, hz=30, paused=True)
    serve_visual(target.capture if clock else target.sample, target.swipe,
                 lambda: time.monotonic() < deadline, clock=clock)
