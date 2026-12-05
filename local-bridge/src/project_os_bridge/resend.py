"""Small native Resend client for the installation's sender and explicit recipients."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import logging
import stat
import getpass
import http.client
import json
import os
from pathlib import Path
import re
import sys
import warnings

# The maintenance runner loads this reviewed stdlib client before replacing its
# venv. In that path the existing private-file helpers are injected by run_path.
if __package__:
    from .maintenance import read_json, save, private_dir, maintenance_records

LOG = logging.getLogger("project_os.resend")
JOB_STATES = frozenset({"SUCCEEDED", "FAILED", "CANCELLED", "INTERRUPTED"})
MAINTENANCE_STATES = frozenset({"SUCCEEDED", "BLOCKED", "LOCAL_RECOVERY_REQUIRED"})
OUTCOMES = frozenset({"UNCONFIRMED", "ACCEPTED", "REJECTED"})

EMAIL = re.compile(r"[^\s<>@]+@[^\s<>@]+\.[^\s<>@]+")
API_KEY = re.compile(r"re_[A-Za-z0-9_-]{8,256}")
IDEMPOTENCY = re.compile(r"[\x21-\x7e]{1,256}")


def config(path):
    data = read_json(path, 4096)
    if (set(data) != {"api_key", "sender"} or not API_KEY.fullmatch(data["api_key"])
            or not EMAIL.fullmatch(data["sender"])):
        raise ValueError("RESEND_CONFIG_INVALID")
    return data


def request(key, method, endpoint, *, payload=None, idempotency=None):
    conn = http.client.HTTPSConnection("api.resend.com", timeout=12)
    try:
        headers = {"Authorization": "Bearer " + key, "Content-Type": "application/json",
                   "User-Agent": "project-os-bridge"}
        if idempotency:
            headers["Idempotency-Key"] = idempotency
        conn.request(method, endpoint, json.dumps(payload).encode() if payload is not None else None, headers)
        response = conn.getresponse()
        raw = response.read(16_385)
        result = {"status": response.status, "accepted": 200 <= response.status < 300}
        if method == "POST" and result["accepted"] and len(raw) <= 16_384:
            received = json.loads(raw)
            result["message_id"] = received.get("id") if isinstance(received, dict) else None
        elif method == "GET" and endpoint == "/domains" and not result["accepted"] and len(raw) <= 16_384:
            try:
                received = json.loads(raw)
            except (ValueError, UnicodeError):
                received = None
            if isinstance(received, dict):
                name = received.get("name")
                if name in ("restricted_api_key", "invalid_api_key", "missing_api_key"):
                    result["error"] = name
        return result
    finally:
        conn.close()


def verify(key):
    """Read-only probe; a sending-only key need not grant domain administration."""
    result = request(key, "GET", "/domains")
    if result["accepted"]:
        state = "query_allowed"
    elif result.get("error") == "restricted_api_key" and result["status"] in (401, 403):
        state = "query_restricted"
    elif result.get("error") in ("invalid_api_key", "missing_api_key"):
        state = "credentials_rejected"
    else:
        state = "unconfirmed"
    return {**result, "configured": True, "verification": state, "send_verified": False}


def session_path():
    return Path.home() / ".config/project-os/resend/session.json"


def timestamp(value):
    result = datetime.fromisoformat(value)
    if result.tzinfo is None:
        raise ValueError("RESEND_INVALID_TIMESTAMP")
    return result


def valid_recipient(value):
    return (isinstance(value, str) and len(value) <= 254 and value.isprintable()
            and not any(c in value for c in ",;") and EMAIL.fullmatch(value) is not None)


def preferences(path):
    try:
        data = read_json(path.with_name("notifications.json"), 4096)
    except FileNotFoundError:
        return None
    if (not isinstance(data, dict) or set(data) != {"recipient", "jobs", "maintenance", "since"}
            or not valid_recipient(data["recipient"])
            or type(data["jobs"]) is not bool or type(data["maintenance"]) is not bool):
        raise ValueError("RESEND_INVALID_PREFERENCES")
    timestamp(data["since"])
    return data


@contextmanager
def preference_lock(path):
    # Shared by native interactive configuration, worker and maintenance runner.
    # Never hold a Jobs database transaction or a maintenance lock during HTTP.
    private_dir(path.parent)
    fd = os.open(path.with_name("notifications.lock"),
                 os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, 0o600)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_nlink != 1 or info.st_mode & 0o077):
            raise PermissionError("RESEND_UNSAFE_LOCK")
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def set_preferences(path, recipient, jobs, maintenance):
    if not valid_recipient(recipient):
        raise ValueError("RESEND_INVALID_RECIPIENT")
    if type(jobs) is not bool or type(maintenance) is not bool:
        raise ValueError("RESEND_INVALID_PREFERENCES")
    with preference_lock(path):
        config(path)
        try:
            old = preferences(path)
        except (ValueError, TypeError):
            old = None
        desired = {"recipient": recipient, "jobs": jobs, "maintenance": maintenance}
        if old is not None and all(old[k] == v for k, v in desired.items()):
            return
        save(path.with_name("notifications.json"),
             {**desired, "since": datetime.now(timezone.utc).isoformat()})


def event_key(kind, ident, state):
    states = JOB_STATES if kind == "jobs" else MAINTENANCE_STATES if kind == "maintenance" else ()
    length = 32 if kind == "jobs" else 64
    if not isinstance(ident, str) or not re.fullmatch(r"[0-9a-f]{" + str(length) + "}", ident) or state not in states:
        raise ValueError("RESEND_INVALID_EVENT")
    return "project-os-" + kind + "-" + ident + "-" + state.lower()


def receipt_path(root, kind, ident, state):
    return root / "notifications" / (event_key(kind, ident, state) + ".json")


def valid_message_id(value):
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value) is not None


def notification_status(root, kind, ident, state):
    try:
        record = read_json(receipt_path(root, kind, ident, state), 4096)
        if (not isinstance(record, dict) or not {"outcome", "http_status"} <= set(record)
                or set(record) - {"outcome", "http_status", "message_id"}
                or ("message_id" in record and not valid_message_id(record["message_id"]))
                or record["outcome"] not in OUTCOMES
                or (record["http_status"] is not None
                    and (type(record["http_status"]) is not int or not 100 <= record["http_status"] <= 599))):
            raise ValueError("RESEND_INVALID_RECEIPT")
        return {**record, "delivery": "unverified"}
    except FileNotFoundError:
        return None
    except (OSError, ValueError, TypeError, KeyError):
        return {"outcome": "UNCONFIRMED", "http_status": None, "delivery": "unverified"}


def eligible(prefs, kind, ended):
    return prefs is not None and prefs[kind] and timestamp(ended) >= timestamp(prefs["since"])


def notify_event(root, kind, ident, state, ended, *, path=None):
    """One durable attempt per terminal event; an uncertain effect is never replayed.

    The stable provider key is a second line of defence. An attempt marker is
    synced *before* POST; a lost response or crash remains explicitly unconfirmed.
    The recipient is re-read under the same lock and never stored in receipts.
    """
    path = path or session_path()
    try:
        if not eligible(preferences(path), kind, ended):
            return False
        target = receipt_path(root, kind, ident, state)
        if os.path.lexists(target):
            return False
        with preference_lock(path):
            prefs = preferences(path)
            if not eligible(prefs, kind, ended):
                return False
            if os.path.lexists(target):
                return False
            data = config(path)
            private_dir(root)
            target.parent.mkdir(mode=0o700, exist_ok=True)
            private_dir(target.parent)
            # A successful atomic save is required before any external effect.
            save(target, {"outcome": "UNCONFIRMED", "http_status": None})
            title = "Project OS — " + ("Job" if kind == "jobs" else "Maintenance") + " " + state
            result = request(data["api_key"], "POST", "/emails",
                             idempotency=event_key(kind, ident, state),
                             payload={"from": data["sender"], "to": [prefs["recipient"]],
                                      "subject": title,
                                      "text": title + "\nEvent: " + ident + "\nCompleted: " + ended})
            status = result.get("status")
            if type(status) is not int or not 100 <= status <= 599:
                return True
            message_id = result.get("message_id")
            outcome = ("ACCEPTED" if 200 <= status < 300 and result.get("accepted") and valid_message_id(message_id)
                       else "REJECTED" if 400 <= status < 500 and status not in (408, 409, 429)
                       else "UNCONFIRMED")
            receipt = {"outcome": outcome, "http_status": status}
            if outcome == "ACCEPTED":
                receipt["message_id"] = message_id
            save(target, receipt)
            return True
    except Exception:
        # Never fail a Job, maintenance or HTTP service for email; no raw provider
        # data, destination, key, label, cwd, stdout or stderr reaches logging.
        LOG.debug("resend_notification outcome=UNCONFIRMED")
        return False


def notify_maintenance(root, record, *, path=None):
    if record["state"] in MAINTENANCE_STATES:
        return notify_event(root, "maintenance", record["request"]["id"], record["state"],
                            record["updated_at"], path=path)
    return False


def poll_notifications(jobs, *, path=None):
    """Reconcile durable terminal state, not a second queue or execution engine."""
    path = path or session_path()
    try:
        prefs = preferences(path)
        if prefs is None or not (prefs["jobs"] or prefs["maintenance"]):
            return
        if prefs["maintenance"]:
            for record in maintenance_records(jobs.root.parent / "service/maintenance", strict=False):
                if record["state"] in MAINTENANCE_STATES and eligible(prefs, "maintenance", record["updated_at"]):
                    if notify_maintenance(jobs.root, record, path=path):
                        return
        if prefs["jobs"]:
            # Jobs timestamps have canonical UTC microsecond precision.
            since = timestamp(prefs["since"]).astimezone(timezone.utc).isoformat(timespec="microseconds")
            with jobs.transaction(write=False) as conn:
                rows = conn.execute("SELECT id,state,ended_at FROM jobs WHERE ended_at>=? "
                                    "AND state IN ('SUCCEEDED','FAILED','CANCELLED','INTERRUPTED') "
                                    "ORDER BY ended_at", (since,)).fetchall()
            for row in rows:
                if notify_event(jobs.root, "jobs", row["id"], row["state"], row["ended_at"], path=path):
                    return
    except Exception:
        LOG.debug("resend_poll outcome=UNCONFIRMED")


def ask_bool(label, default):
    answer = input(label + (" [S/n]: " if default else " [s/N]: ")).strip().lower()
    if answer not in ("", "s", "n"):
        raise ValueError("RESEND_INVALID_PREFERENCE")
    return default if not answer else answer == "s"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for action in ("status", "configure", "verify", "disconnect", "notifications"):
        commands.add_parser(action)
    send = commands.add_parser("send")
    send.add_argument("--to", required=True)
    send.add_argument("--subject", required=True)
    send.add_argument("--request-key", required=True)
    args = parser.parse_args()
    os.umask(0o077)
    path = session_path()
    try:
        if args.action == "status":
            if path.exists():
                config(path)
            try:
                prefs = preferences(path)
            except (OSError, ValueError, TypeError):
                prefs = None
            result = {"configured": path.is_file(),
                      "notifications": {"jobs": bool(prefs and prefs["jobs"] and path.is_file()),
                                        "maintenance": bool(prefs and prefs["maintenance"] and path.is_file())}}
        elif args.action == "verify":
            # Report native scope limitations of sending-only keys. Never send a
            # message to test credentials.
            result = verify(config(path)["api_key"])
        elif args.action == "send":
            data = config(path)
            message = sys.stdin.read(16385)
            if (not EMAIL.fullmatch(args.to) or len(args.subject) > 256 or not message
                    or len(message) > 16384 or not IDEMPOTENCY.fullmatch(args.request_key)):
                raise ValueError("INVALID_MESSAGE")
            result = request(data["api_key"], "POST", "/emails", idempotency=args.request_key,
                             payload={"from": data["sender"], "to": [args.to],
                                      "subject": args.subject, "text": message})
        else:
            if not sys.stdin.isatty() or os.getuid() == 0 or any(
                    os.path.lexists(parent / ".git") for parent in path.parents):
                raise PermissionError("RESEND_LOCAL_INTERACTIVE_OWNER_REQUIRED")
            if args.action == "notifications":
                config(path)
                try:
                    old = preferences(path)
                except (ValueError, TypeError):
                    old = None
                recipient = input("Destinatario autorizado de avisos"
                                  + (" (vacío conserva el actual)" if old else "") + ": ").strip()
                if not recipient and old:
                    recipient = old["recipient"]
                jobs = ask_bool("Notificar estados terminales de Jobs", bool(old and old["jobs"]))
                maintenance = ask_bool("Notificar resultados de mantenimiento", bool(old and old["maintenance"]))
                print("Se enviarán únicamente identificador, estado y fecha; no logs ni comandos.")
                if input("Guardar preferencias (s/N): ").strip().lower() != "s":
                    raise ValueError("RESEND_NOT_CONFIRMED")
                set_preferences(path, recipient, jobs, maintenance)
                result = {"configured": True, "notifications": {"jobs": jobs, "maintenance": maintenance}}
            elif args.action == "disconnect":
                if path.parent.exists():
                    with preference_lock(path):
                        # Revocation must not depend on parsing a preference or key.
                        path.unlink(missing_ok=True)
                        path.with_name("notifications.json").unlink(missing_ok=True)
                result = {"configured": False}
            else:
                path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                private_dir(path.parent)
                if os.path.lexists(path):
                    config(path)
                sender = input("Remitente verificado en Resend: ").strip()
                with warnings.catch_warnings():
                    warnings.simplefilter("error", getpass.GetPassWarning)
                    key = getpass.getpass("Clave API de Resend (oculta): ").strip()
                if not EMAIL.fullmatch(sender) or not API_KEY.fullmatch(key):
                    raise ValueError("RESEND_CONFIG_INVALID")
                with preference_lock(path):
                    if not os.path.lexists(path):
                        # Do not resurrect a stale opt-in after disconnect.
                        path.with_name("notifications.json").unlink(missing_ok=True)
                    save(path, {"api_key": key, "sender": sender})
                result = {"configured": True}
        print(json.dumps(result))
        if result.get("accepted") is False and result.get("verification") != "query_restricted":
            raise SystemExit(1)
    except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException, Warning, KeyboardInterrupt, EOFError):
        parser.exit(1, "RESEND_UNAVAILABLE: reconcile provider state before retrying a send.\n")


if __name__ == "__main__":
    main()
