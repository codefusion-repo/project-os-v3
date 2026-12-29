"""Resolve read-only Android QA access and explicit package operations before a Job starts."""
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


HELPER = "dev.luchtar.window"
PACKAGE_PATTERN = r"^[a-zA-Z][A-Za-z0-9_]*(\.[a-zA-Z][A-Za-z0-9_]*)+$"


class Apk(NamedTuple):
    path: Path
    activity: str


class Grant(NamedTuple):
    digest: str
    frame_channel: str | None
    apk: Apk | None = None


class InstalledGrant(NamedTuple):
    source: str
    version_code: int | None
    apk: None = None
    update: tuple[str, str] | None = None
    seconds: int | None = None
    setup: bool = False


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
    actions = target["actions"]
    if set(actions) != {"installed"} or "receipt_id" in target or "apk_id" in target:
        raise ValueError("ANDROID_INVALID_SESSION")
    spec = actions["installed"]
    # Only local administration constructs this grant. It is absent from the MCP schema.
    if spec == {"action": "setup_helper"} and target["package"] == HELPER:
        return InstalledGrant("local", None, setup=True)
    if spec["action"] == "update_helper":
        if (target["package"] != HELPER or not target.get("usb_id")
                or target.get("emulator") or spec["previous"] == spec["candidate"]):
            raise ValueError("ANDROID_INVALID_SESSION")
        return InstalledGrant("local", None, update=(spec["previous"], spec["candidate"]))
    seconds = spec.get("seconds")
    if spec["action"] == "record":
        if type(seconds) is not int or not 5 <= seconds <= 120 or target["package"] == HELPER:
            raise ValueError("ANDROID_INVALID_SESSION")
    elif spec["action"] != "observe" or "seconds" in spec:
        raise ValueError("ANDROID_INVALID_SESSION")
    return InstalledGrant(spec.get("source", "any"), spec.get("version_code"), seconds=seconds)


def resolve_grant(jobs, job, target):
    """The authenticated caller pins a verified receipt from this project's QA Job."""
    if not {"receipt_id", "actions", "apk_id"}.intersection(target):
        return None
    try:
        if "actions" in target:
            return installed_grant(target)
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
        channel = receipt.get("frame_channel")
        if channel is None and "apk_id" not in target:
            raise ValueError
        if channel is not None and not re.fullmatch("[0-9a-f]{32}", channel):
            raise ValueError
        apk = _apk(store, actor, target["apk_id"], artifact["job_id"], receipt) if "apk_id" in target else None
        return Grant(receipt["sha256"], channel, apk)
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
