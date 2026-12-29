"""Local Android setup and recording on the normal Job queue."""
import json
import os
import re
import sys
import uuid

from .android import pin_target
from .android_grants import HELPER, PACKAGE_PATTERN, installed_grant
from .android_recording import digest
from .core import ID, Jobs
from .lifecycle import prepared_unit, snapshot
from .maintenance import TERMINAL
from .private_paths import private_directory, private_file

LABEL = "QA Android · "


def start(verifier, maintenance, device, package, seconds):
    return _submit(verifier, maintenance, device, package, {"action": "record", "seconds": seconds})


def setup_helper(verifier, maintenance, device):
    return _submit(verifier, maintenance, device, HELPER, {"action": "setup_helper"})


def _submit(verifier, maintenance, device, package, spec):
    if ("PROJECT_OS_JOB_EVIDENCE" in os.environ or device not in ("usb", "emulator")
            or len(package) > 255 or not re.fullmatch(PACKAGE_PATTERN, package)):
        raise ValueError("ANDROID_INVALID_SESSION")
    target = {"usb_id" if device == "usb" else "emulator": "auto", "package": package,
              "actions": {"installed": spec}}
    grant = installed_grant(target)
    stamp = verifier.access_stamp()

    def authorize():
        if stamp is None or verifier.access_stamp() != stamp:
            raise ValueError("ANDROID_INACTIVE")

    authorize()
    with maintenance.locked():
        pending = maintenance.current()
        if pending and pending["state"] not in TERMINAL:
            raise ValueError("MAINTENANCE_BUSY_OR_UNCONFIRMED")
        service = snapshot(prepared_unit(maintenance.root))
        if service["active"] != "active" or service["pending_job"]:
            raise ValueError("ANDROID_INACTIVE")
        queue = Jobs(verifier.state_dir, create=False)
        mode = "--helper-result" if grant.setup else "--record"
        command = [sys.executable, "-IB", str(maintenance.kit / "tools/qa_android.py"), mode]
        return queue.submit(verifier.subject, command, str(maintenance.kit), "qa-" + uuid.uuid4().hex,
                            label=(LABEL + package)[:80], android_qa=target,
                            resolve_android=pin_target, authorize=authorize)


def summary(queue, job, *, verify=False):
    """Only inspect an owner's Job returned by Jobs.list or Jobs.evidence."""
    ident = job["job_id"]
    if job["state"] != "SUCCEEDED" or not ID.fullmatch(ident):
        return None
    folder = queue.logs / ident / "android-qa"
    path = folder / "session.json"
    if not os.path.lexists(folder):
        return None
    try:
        private_directory(folder)
        if private_file(path).st_size > 16384:
            raise ValueError
        data = json.loads(path.read_text(encoding="utf-8"))
        package = data["app"]["package"]
        if not re.fullmatch(PACKAGE_PATTERN, package) or len(package) > 255:
            raise ValueError
        result = {k: data[k] for k in ("duration_ms", "elapsed_ms", "events")}
        # Older sessions have no request length. Never infer full coverage.
        if "requested_ms" in data:
            result.update(requested_ms=data["requested_ms"], events_after_video=data["events_after_video"])
        if not all(type(n) is int and 0 <= n <= 2**31 for n in result.values()):
            raise ValueError
        if not result["duration_ms"] or not result["elapsed_ms"]:
            raise ValueError
        if "requested_ms" in result and (not 5000 <= result["requested_ms"] <= 120000
                                        or result["events_after_video"] > result["events"]):
            raise ValueError
        if verify:
            for name in ("video.mp4", "video.srt", "logcat.jsonl"):
                file = folder / name
                if private_file(file).st_size > 64 * 1024 * 1024 or digest(file) != data["sha256"][name]:
                    raise ValueError
            result["folder"] = str(folder)
        return dict(result, package=package)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError):
        return {"unverified": True}


def recent(queue, actor):
    sessions, active = [], []
    for job in queue.list(actor, {}, None, 50)["jobs"]:
        if not job["terminal"]:
            label = job["label"] or ""
            if label.startswith(LABEL):
                active.append(dict(job_id=job["job_id"], state=job["state"], package=label.removeprefix(LABEL)))
            continue
        info = summary(queue, job)
        if info and not info.get("unverified"):
            sessions.append(dict(info, job_id=job["job_id"], created_at=job["created_at"]))
    return {"sessions": sessions, "active": active}
