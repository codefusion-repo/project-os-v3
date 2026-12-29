"""Resolve a private QA receipt and one-shot input names before a Job starts."""
import base64
import errno
import json
from pathlib import Path
import re
import shlex
import subprocess
from typing import NamedTuple

from .android_apk import build_tools, identity, matches_qa
from .artifacts import Artifacts


class Apk(NamedTuple):
    path: Path
    activity: str


class Grant(NamedTuple):
    digest: str
    commands: dict[str, str]
    frame_channel: str | None
    apk: Apk | None = None


class LiveGrant(NamedTuple):
    taps: dict[str, list[int]] | None
    limit: int

    @property
    def dynamic(self):
        return self.taps is None


class InstalledGrant(NamedTuple):
    source: str
    version_code: int | None
    interactive: bool
    texts: dict[str, str]
    apk: None = None
    live: LiveGrant | None = None
    update: tuple[str, str] | None = None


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


def _apk(store, actor, ident, source, receipt):
    artifact = store.get(actor, ident)
    if (artifact["job_id"] != source or artifact["sha256"] != receipt["sha256"]
            or receipt["kind"] != "apk" or receipt["platform"] != "android"):
        raise ValueError
    path = Path(artifact["location"])
    fields, badge = identity(path, build_tools())
    activities = re.findall(r"^launchable-activity: name='([a-zA-Z0-9_.$]+)'", badge, re.M)
    if len(activities) != 1 or not all(receipt[key] == value for key, value in fields.items()):
        raise ValueError
    return Apk(path, activities[0])


def installed_grant(target):
    actions = dict(target.get("actions", {}))
    modes = {name for name, spec in actions.items() if spec.get("action") in ("observe", "interact", "live", "explore", "update_helper")}
    if not modes:
        return None
    if modes != {"installed"} or "receipt_id" in target or "apk_id" in target:
        raise ValueError("ANDROID_INVALID_SESSION")
    spec = actions.pop("installed")
    if spec["action"] == "update_helper":
        if (actions or target["package"] != "dev.luchtar.window" or not target.get("usb_id")
                or target.get("emulator") or spec["previous"] == spec["candidate"]):
            raise ValueError("ANDROID_INVALID_SESSION")
        return InstalledGrant("local", None, False, {}, update=(spec["previous"], spec["candidate"]))
    if spec["action"] == "explore":
        if (actions or set(spec) != {"action", "limit"} or type(spec["limit"]) is not int
                or not 1 <= spec["limit"] <= 100 or target["package"] == "dev.luchtar.window"):
            raise ValueError("ANDROID_INVALID_SESSION")
        return InstalledGrant("any", None, False, {}, live=LiveGrant(None, spec["limit"]))
    if spec["action"] == "live":
        if actions or not spec.get("taps") or not all(k in spec for k in ("version_code", "limit", "source")):
            raise ValueError("ANDROID_INVALID_SESSION")
        return InstalledGrant(spec["source"], spec["version_code"], False, {},
                              live=LiveGrant(spec["taps"], spec["limit"]))
    interactive = spec["action"] == "interact"
    if actions and (not interactive or any(item.get("action") != "text" for item in actions.values())):
        raise ValueError("ANDROID_INVALID_ACTION")
    return InstalledGrant(spec.get("source", "any"), spec.get("version_code"), interactive,
                          {key: _input(item) for key, item in actions.items()})


def inputs(jobs, job, target):
    """The authenticated caller pins a verified receipt from this project's QA Job."""
    if not {"receipt_id", "actions", "apk_id"}.intersection(target):
        return None
    try:
        if installed := installed_grant(target):
            return installed
        actor = job["principal"]
        store = Artifacts(jobs)
        artifact = store.get(actor, target["receipt_id"])
        source = jobs.get(actor, artifact["job_id"])
        if source["state"] != "SUCCEEDED" or source["cwd"] != job["cwd"]:
            raise ValueError
        receipt = json.loads(base64.b64decode(artifact["inline_base64"]))
        if (not matches_qa(receipt, target["package"])
                or not re.fullmatch(r"[0-9a-f]{40}", receipt["revision"])
                or not re.fullmatch(r"[0-9a-f]{64}", receipt["sha256"])):
            raise ValueError
        commands = {key: _input(spec) for key, spec in target.get("actions", {}).items()}
        if (not commands and "apk_id" not in target) or not all(re.fullmatch(r"[\w.-]{1,48}", k, re.ASCII) for k in commands):
            raise ValueError
        channel = receipt.get("frame_channel")
        if channel is not None and not re.fullmatch("[0-9a-f]{32}", channel):
            raise ValueError
        apk = _apk(store, actor, target["apk_id"], artifact["job_id"], receipt) if "apk_id" in target else None
        return Grant(receipt["sha256"], commands, channel, apk)
    except (KeyError, ValueError, TypeError, AttributeError, subprocess.SubprocessError):
        raise OSError(errno.EACCES, "Invalid Android QA grant") from None


def integrity_check(package):
    # No split APKs. An absent, ambiguous or unreadable path fails closed.
    return ("p=$(pm path --user 0 " + shlex.quote(package) + ") && "
            'sha256sum "${p#package:}"').encode("ascii")


def unlocked(package=None):
    # Drain dumpsys fully. Broken pipes would contaminate replies from Android.
    check = ("test \"$(am get-current-user)\" = 0 && "
             "dumpsys power | grep -F 'mWakefulness=Awake' >/dev/null && "
             "dumpsys window policy | grep 'showing=' | sed -n '1p' | grep -F 'showing=false' >/dev/null")
    if package is not None:
        focus = shlex.quote(" u0 " + package + "/")
        check += " && dumpsys window | grep -F 'mCurrentFocus=' | grep -F " + focus + " >/dev/null"
    return check.encode("ascii")


def guarded_input(package, command, until, *, verify=b""):
    return unlocked(package) + b" && " + verify + timed_input(command, until)


def timed_input(command, until):
    # Read uptime after dumpsys. Prefix hundredths with 1 to avoid octal 08/09.
    seconds, fraction = divmod(until, 100)
    check = ("IFS=' .' read -r s f idle </proc/uptime && "
             'case "$s:$f" in *[!0-9:]*|:*) false ;; *:[0-9][0-9]) true ;; *) false ;; esac && '
             f'{{ test "$s" -lt {seconds} || '
             f'{{ test "$s" -eq {seconds} && test "1$f" -lt {100 + fraction}; }}; }}')
    return check.encode("ascii") + b" && input " + command.encode("ascii") + b" && echo SENT"
