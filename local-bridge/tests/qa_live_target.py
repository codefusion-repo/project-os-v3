"""Autonomous synthetic scene. Emit timing counters only, never the answer or image."""
import json
from pathlib import Path
import secrets
import threading
import time

from project_os_bridge.qa import Project, Target, bind, current_job
from project_os_bridge.visual import FrameStream
from visual_target import Target as Scene


class Render(bytes):
    """Keep sequence and producer time local to the fixture."""


def main():
    root = Path.cwd()
    target = Target(current_job(), secrets.token_hex(16), "fixture", root, "example", "linux",
                    "qa", "", "", frozenset({"capture", "drag"}))
    scene = Scene()
    stop = threading.Event()
    lock = threading.Lock()
    expires = time.monotonic() + 120
    sent = None

    def active():
        return target if not stop.is_set() and time.monotonic() < expires else None

    def render():
        sequence = 0
        publish_at = published = 0
        while active():
            with lock:
                started = time.monotonic_ns()
                # Keep the direction stable across client delays. Wrap within the lane.
                scene.x = 12 + (scene.x - 12 + (1 if scene.delta > 0 else -1)) % 136
                picture = Render(scene.capture())
                sequence += 1
                picture.tick = sequence
                picture.started = started
                picture.capture_ns = time.monotonic_ns() - started
            # The game runs independently. Publish a bounded rate for the remote reader.
            if started >= publish_at:
                published += 1
                picture.published = published
                feed.publish(started, picture)
                publish_at = started + 1_500_000_000
            stop.wait(0.1)

    def capture():
        picture = feed.capture()
        print(json.dumps({"frame": picture.tick, "published": picture.published,
                          "start_ns": picture.started, "capture_ns": picture.capture_ns,
                          "queue_ns": time.monotonic_ns() - picture.started - picture.capture_ns,
                          "action_ns": sent}), flush=True)
        return picture

    def swipe(gesture):
        nonlocal sent, expires
        with lock:
            if sent is not None:
                raise ValueError("Already acted")
            sent = time.monotonic_ns()
            scene.swipe(gesture)
            expires = min(expires, time.monotonic() + 18)

    feed = FrameStream(swipe, max_age_ms=30000)
    producer = threading.Thread(target=render)
    session = bind(Project(root, None, "qa"), [target], current=active)
    producer.start()
    try:
        session.serve(capture, feed.apply)
    finally:
        stop.set()
        producer.join()


if __name__ == "__main__":
    main()
