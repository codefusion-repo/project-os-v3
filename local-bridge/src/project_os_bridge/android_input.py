"""Resolve a private QA receipt and one-shot input names before a Job starts."""
import base64
import errno
import json
import re
import shlex

from .artifacts import Artifacts


def _input(spec):
    kind = spec["action"]
    if kind == "text" and re.fullmatch(r"[a-zA-Z0-9 ]{1,120}", spec["value"]):
        return "text " + spec["value"].replace(" ", "%s")
    coords = spec["pixels"]
    size = {"tap": 2, "drag": 4}.get(kind)
    if (not size or len(coords) != size
            or not all(type(x) is int and 0 <= x <= 16383 for x in coords)):
        raise ValueError
    return ("tap " if kind == "tap" else "swipe ") + " ".join(map(str, coords))


def inputs(jobs, job, target):
    """The authenticated caller pins a verified receipt from this project's QA Job."""
    if "receipt_id" not in target and "actions" not in target:
        return None
    try:
        actor = job["principal"]
        artifact = Artifacts(jobs).get(actor, target["receipt_id"])
        source = jobs.get(actor, artifact["job_id"])
        if source["state"] != "SUCCEEDED" or source["cwd"] != job["cwd"]:
            raise ValueError
        receipt = json.loads(base64.b64decode(artifact["inline_base64"]))
        if (receipt["stage"] != "qa" or receipt["profile"] != "qa"
                or receipt["package"] != target["package"]
                or not re.fullmatch(r"[0-9a-f]{40}", receipt["revision"])
                or not re.fullmatch(r"[0-9a-f]{64}", receipt["sha256"])):
            raise ValueError
        commands = {key: _input(spec) for key, spec in target["actions"].items()}
        if not commands or not all(re.fullmatch(r"[\w.-]{1,48}", k, re.ASCII) for k in commands):
            raise ValueError
        return receipt["sha256"], commands
    except (KeyError, ValueError, TypeError, AttributeError):
        raise OSError(errno.EACCES, "Invalid Android QA grant") from None


def integrity_check(package):
    # No split APKs. An absent, ambiguous or unreadable path fails closed.
    return ("p=$(pm path --user 0 " + shlex.quote(package) + ") && "
            'sha256sum "${p#package:}"').encode("ascii")


def guarded_input(package, command):
    # Recheck on the device immediately before input. No command comes from the socket.
    focus = shlex.quote(" u0 " + package + "/")
    return ("test \"$(am get-current-user)\" = 0 && "
            "dumpsys power | grep -qF 'mWakefulness=Awake' && "
            "dumpsys window policy | grep -m1 'showing=' | grep -qF 'showing=false' && "
            "dumpsys window | grep -F 'mCurrentFocus=' | grep -qF " + focus + " && "
            "input " + command + " && echo SENT").encode("ascii")
