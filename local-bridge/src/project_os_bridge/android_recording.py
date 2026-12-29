"""One silent Android clip and app logs on the phone's clock."""
from contextlib import suppress
import hashlib
import json
from pathlib import Path
import re
import secrets
import socket
import struct
import tempfile
import time

from . import android
from .private_paths import private_directory

MAX_CLIP = 60 * 1024 * 1024
MAX_LOG = 8 * 1024 * 1024
ENTRY = struct.Struct("<HHiiIIII")  # Android logger_entry v4, including buffer and UID.
END = b"LUCHTAR_LOG_END"


def app_uid(window):
    """Do not collect logs from system or shared Android identities."""
    package = window.package.encode("ascii")
    rows = window.shell(b"pm list packages -U --user 0 " + package).splitlines()
    ids = [line.split(b" uid:", 1)[1] for line in rows if line.startswith(b"package:" + package + b" uid:")]
    if len(ids) != 1 or not re.fullmatch(rb"[1-9][0-9]{4}", ids[0]):
        raise ValueError("ANDROID_RECORD_UID")
    owner = window.shell(b"pm list packages --user 0 --uid " + ids[0])
    if owner != b"package:" + package + b" uid:" + ids[0]:
        raise ValueError("ANDROID_RECORD_UID")
    return int(ids[0])


def entries(raw, uid, start_ms, duration_ms):
    offset = 0
    while offset < len(raw):
        if len(raw) - offset < ENTRY.size:
            raise ValueError("ANDROID_LOG_FORMAT")
        size, header, pid, tid, sec, ns, buffer, owner = ENTRY.unpack_from(raw, offset)
        offset += header
        if (header != ENTRY.size or not 3 <= size <= 5120 or offset + size > len(raw)
                or owner != uid or buffer not in (0, 4) or ns >= 1_000_000_000):
            raise ValueError("ANDROID_LOG_FORMAT")
        payload = raw[offset:offset+size]
        offset += size
        delta = sec * 1_000_000 + ns // 1000 - start_ms * 1000
        if not 0 <= delta < duration_ms * 1000:
            continue
        tag, separator, message = payload[1:].partition(b"\0")
        if not separator:
            raise ValueError("ANDROID_LOG_FORMAT")
        yield {"at_ms": delta // 1000, "pid": pid, "tid": tid,
               "level": {2: "V", 3: "D", 4: "I", 5: "W", 6: "E", 7: "F"}.get(payload[0], "?"),
               "buffer": "crash" if buffer == 4 else "main", "tag": tag.decode("utf-8", "replace"),
               "message": message.rstrip(b"\0").decode("utf-8", "replace")}


def read_logs(window, uid, start_ms):
    # Use an explicit completion marker to distinguish a quiet app from a failed logcat.
    since = f"{start_ms // 1000}.{start_ms % 1000:03d}"
    command = f"exec:logcat -B -b main -b crash --uid={uid} -t {since} && printf ".encode("ascii") + END
    with android._transport(window.transport, window.emulator, window.allowed, timeout=10) as stream:
        android._request(stream, command)
        data = stream.read(MAX_LOG + len(END) + 1)
    if not data.endswith(END) or len(data) > MAX_LOG + len(END):
        raise ValueError("ANDROID_LOG_INCOMPLETE")
    return data[:-len(END)]


def clip_header(stream, window, channel):
    deadline = time.monotonic() + 75 + window.grant.seconds
    started = False
    while window.allowed() and time.monotonic() < deadline:
        line = stream.readline(128)
        if line in (b"WAIT\n", b"RECORDING\n"):
            if not started and line == b"RECORDING\n":
                channel.sendall(b"RECORDING")
                started = True
            continue
        if line in (b"ANDROID_CONSENT_DENIED\n", b"ANDROID_RECORD_TIMEOUT\n", b"ANDROID_RECORD_INTERRUPTED\n"):
            raise ValueError(line.strip().decode("ascii"))
        if not re.fullmatch(rb"OK [0-9]{13} [0-9]{1,6} [0-9]{1,6} [0-9]{1,8}\n", line):
            raise ValueError("ANDROID_RECORD_UNAVAILABLE")
        start, duration, elapsed, size = map(int, line.split()[1:])
        requested = window.grant.seconds * 1000
        if (not 32 <= size <= MAX_CLIP or not requested <= elapsed <= requested + 3000
                or duration <= 0 or duration > elapsed + 1000):
            raise ValueError("ANDROID_RECORD_INCOMPLETE")
        return start, duration, elapsed, size
    raise ValueError("ANDROID_RECORD_INTERRUPTED")


def capture(window, channel, destination):
    token = secrets.token_hex(16)
    command = ("am start -W --user 0 -n dev.luchtar.window/.CaptureActivity "
               f"--es session {token} --es target {window.package} --ei seconds {window.grant.seconds}")
    if b"Status: ok" not in window.shell(command.encode("ascii")):
        raise ValueError("ANDROID_RECORDER_REQUIRED")
    channel.sendall(b"CONSENT")
    uri = f"content://dev.luchtar.window/record/{token}"
    with android._transport(window.transport, window.emulator, window.allowed, timeout=10) as stream:
        android._request(stream, f"exec:content read --user 0 --uri {uri}".encode("ascii"))
        start, duration, elapsed, size = clip_header(stream, window, channel)
        with destination.open("xb") as out:
            remaining = size
            while remaining and window.allowed():
                block = stream.read(min(65536, remaining))
                if not block or (remaining == size and block[4:8] != b"ftyp"):
                    raise ValueError("ANDROID_RECORD_INCOMPLETE")
                out.write(block)
                remaining -= len(block)
            if remaining or stream.read(1):
                raise ValueError("ANDROID_RECORD_INCOMPLETE")
    return start, duration, elapsed


def timestamp(ms):
    seconds, milliseconds = divmod(ms, 1000)
    return f"{seconds//3600:02}:{seconds//60%60:02}:{seconds%60:02},{milliseconds:03}"


def subtitles(path, cues, duration):
    """One representative event per second. The JSONL retains every observed message."""
    with path.open("x", encoding="utf-8") as output:
        ordered = sorted(cues.values(), key=lambda item: item["at_ms"])
        for index, item in enumerate(ordered, 1):
            start = item["at_ms"]
            end = min(duration, start + 1800)
            if index < len(ordered):
                end = min(end, ordered[index]["at_ms"])
            text = f'{item["level"]} {item["tag"]}  {item["message"]}'
            # Untrusted log lines cannot introduce markup or extra subtitle cues.
            plain = re.sub(r"[<>{}\\\x00-\x1f]", " ", text)
            output.write(f"{index}\n{timestamp(start)} --> {timestamp(end)}\n")
            output.write(" ".join(plain.split())[:140] + "\n\n")


def digest(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def collect(window, channel, evidence):
    private_directory(evidence)
    identity = window.verify()
    uid = app_uid(window)
    with tempfile.TemporaryDirectory(dir=evidence) as temporary:
        folder = Path(temporary)
        video, logs = folder / "video.mp4", folder / "logcat.jsonl"
        start, duration, elapsed = capture(window, channel, video)
        window.verify()
        if app_uid(window) != uid:
            raise ValueError("ANDROID_RECORD_UID")
        data = read_logs(window, uid, start)
        # A static surface can stop producing frames before the recorder stops.
        # The requested interval bounds log access even when stop() runs late.
        requested = window.grant.seconds * 1000
        count = after_video = 0
        cues = {}
        levels = "?VDIWEF"
        with logs.open("x", encoding="utf-8") as output:
            for item in entries(data, uid, start, requested):
                output.write(json.dumps(item, ensure_ascii=False) + "\n")
                count += 1
                if item["at_ms"] >= duration:
                    after_video += 1
                    continue
                second = item["at_ms"] // 1000
                if second not in cues or levels.index(item["level"]) > levels.index(cues[second]["level"]):
                    cues[second] = item
        captions = folder / "video.srt"
        subtitles(captions, cues, duration)
        result = dict(requested_ms=requested, duration_ms=duration, elapsed_ms=elapsed,
                      coverage="partial" if duration < requested else "complete",
                      events=count, events_after_video=after_video)
        details = {**result, "app": identity.public(), "start_epoch_ms": start,
                   "duration_gap_ms": elapsed - duration, "clock": "device-recorder-start",
                   "logs": "logcat-snapshot", "sha256": {file.name: digest(file) for file in (video, logs, captions)}}
        (folder / "session.json").write_text(json.dumps(details, indent=2) + "\n", encoding="utf-8")
        if not window.allowed():
            raise ValueError("ANDROID_REVOKED")
        folder.rename(evidence / "android-qa")
    return result


def record(channel, window, evidence):
    """A single request on the Job's private socket. Never send media or logs to stdout."""
    try:
        if channel.recv(32) != b"record":
            raise ValueError("ANDROID_INVALID_SESSION")
        result = collect(window, channel, evidence)
        status = b"PARTIAL " if result["coverage"] == "partial" else b"COMPLETE "
        channel.sendall(status + json.dumps(result).encode("ascii"))
    except (OSError, RuntimeError, ValueError) as exc:
        reason = str(exc) if re.fullmatch("ANDROID_[A-Z0-9_]{1,64}", str(exc)) else "ANDROID_RECORD_INTERRUPTED"
        with suppress(OSError):
            channel.sendall(reason.encode("ascii"))
    finally:
        window.closed = True
        with suppress(OSError):
            channel.shutdown(socket.SHUT_RDWR)
