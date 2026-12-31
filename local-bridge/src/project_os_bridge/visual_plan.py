"""Drive an opted-in producer inside a terminal Job. No listener or Android grant."""
import base64
import hashlib
import json
import os
import re
import subprocess
import sys
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, TypeAdapter

from .visual import VISUAL_FD, producer_channel, validate_playback


Coordinate = Annotated[StrictInt, Field(ge=0, le=1000)]


class Point(BaseModel):
    model_config = ConfigDict(extra="forbid")
    x: Coordinate
    y: Coordinate


class Motion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    start: Point
    end: Point | None = None


class Control(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["pause", "resume", "slow", "step"]
    ticks: Annotated[StrictInt, Field(ge=1, le=60)] = 1


class Step(BaseModel):
    model_config = ConfigDict(extra="forbid")
    gesture: Motion | None = None
    playback: Control | None = None


def command(folder, argv, payload):
    if not argv or not argv[0]:
        raise ValueError("INVALID_ARGV")
    parse_plan(folder, payload)
    # The standalone loader pins the reviewed Git objects across queue restarts.
    launch = getattr(__spec__.loader, "module_command", None)
    prefix = launch(__name__) if launch else [sys.executable, "-I", "-B", "-m", __name__]
    return [*prefix, folder, *argv]


def parse_plan(folder, payload):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,79}", folder):
        raise ValueError("INVALID_VISUAL_DIRECTORY")
    try:
        plan = TypeAdapter(Annotated[list[Step], Field(max_length=32)]).validate_json(payload)
    except ValueError:
        raise ValueError("INVALID_VISUAL_PLAN") from None
    for step in plan:
        if step.playback:
            validate_playback(step.playback.action, step.playback.ticks, step.gesture)
    return plan


def capture(channel, directory, plan):
    frame_id = None
    for index, step in enumerate([Step(), *plan]):
        gesture = step.gesture and dict(step.gesture.model_dump(), frame_id=frame_id)
        playback = step.playback and dict(step.playback.model_dump(), frame_id=frame_id)
        result = channel.exchange(None, gesture, 1, lambda: None, playback=playback)
        frame_id = result["frame_id"]
        frame = result["frames"][0]
        data = base64.b64decode(frame.pop("png_base64"), validate=True)
        name = f"{index:02}.png"
        # Keep writes anchored to the original directory even if the producer renames it.
        fd = os.open(name, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=directory)
        with os.fdopen(fd, "wb") as output:
            output.write(data)
        print(json.dumps(dict(frame, name=name, size=len(data), sha256=hashlib.sha256(data).hexdigest())),
              flush=True)


def run(folder, command, plan):
    os.mkdir(folder, 0o700)
    directory = os.open(folder, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        with producer_channel(binding=None, ttl_ms=5000) as (channel, producer):
            env = dict(os.environ)
            env.pop("LUCHTAR_MEMORY_BINDING", None)
            env[VISUAL_FD] = str(producer.fileno())
            with subprocess.Popen(command, env=env, pass_fds=(producer.fileno(),), stdin=subprocess.DEVNULL,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as child:
                producer.close()
                try:
                    capture(channel, directory, plan)
                    channel.connection.close()
                    return child.wait(timeout=6)
                finally:
                    if child.poll() is None:
                        child.kill()
    finally:
        os.close(directory)


if __name__ == "__main__":
    try:
        steps = parse_plan(sys.argv[1], sys.stdin.buffer.read(16385))
        sys.exit(run(sys.argv[1], sys.argv[2:], steps))
    except (OSError, ValueError, subprocess.TimeoutExpired):
        sys.exit("VISUAL_UNCONFIRMED")
