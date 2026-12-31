"""Small native Resend client for the installation's sender and explicit recipients."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import html
import hashlib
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
    from .maintenance import read_json, save, private_dir, sync_dir, maintenance_records, transition_evidence

LOG = logging.getLogger("project_os.resend")
JOB_STATES = frozenset({"SUCCEEDED", "FAILED", "CANCELLED", "INTERRUPTED"})
MAINTENANCE_STATES = frozenset({"SUCCEEDED", "BLOCKED", "LOCAL_RECOVERY_REQUIRED"})
DOMAIN_UNVERIFIED = "sender_domain_not_verified"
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


def request(key, method, endpoint, *, payload=None, idempotency=None, expected_domain=None):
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
        elif expected_domain and method == "GET" and result["accepted"]:
            domain = json.loads(raw) if len(raw) <= 16_384 else {}
            result["domain_verified"] = (isinstance(domain, dict)
                                         and domain.get("id") == endpoint.rsplit("/", 1)[-1]
                                         and domain.get("name") == expected_domain
                                         and domain.get("status") == "verified")
        elif not result["accepted"] and len(raw) <= 16_384:
            try:
                received = json.loads(raw)
            except (ValueError, UnicodeError):
                received = None
            if isinstance(received, dict):
                name = received.get("name")
                if method == "GET" and (endpoint == "/domains" or expected_domain):
                    if name in ("restricted_api_key", "invalid_api_key", "missing_api_key"):
                        result["error"] = name
                elif (method == "POST" and endpoint == "/emails" and response.status == 403
                      and name == "validation_error" and isinstance(received.get("message"), str)
                      and "domain is not verified" in received["message"].lower()):
                    # Never persist the provider text: it can include addresses or domains.
                    result["error"] = DOMAIN_UNVERIFIED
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


def verify_domain(session, domain_id):
    """A read-only check of the configured sender's exact domain. Never test by sending."""
    if not re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", domain_id):
        raise ValueError("INVALID_DOMAIN_ID")
    domain = session["sender"].rsplit("@", 1)[1].lower()
    result = request(session["api_key"], "GET", "/domains/" + domain_id, expected_domain=domain)
    matched = result.get("domain_verified") is True
    return {**result, "accepted": matched, "send_verified": False,
            "verification": "sender_domain_verified" if matched else "sender_domain_unconfirmed"}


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


def label_consent(path, prefs, ended=None):
    """Separate opt-in keeps the existing config readable by a rollback runtime."""
    try:
        record = read_json(path.with_name("notification-labels.json"), 1024)
        fingerprint = hashlib.sha256(json.dumps(prefs, sort_keys=True).encode()).hexdigest()
        return (set(record) == {"preferences_sha256", "since"}
                and record["preferences_sha256"] == fingerprint
                and timestamp(record["since"]) <= timestamp(ended or datetime.now(timezone.utc).isoformat()))
    except (OSError, ValueError, TypeError, KeyError):
        return False


def clear_preferences(path):
    path.with_name("notifications.json").unlink(missing_ok=True)
    path.with_name("notification-labels.json").unlink(missing_ok=True)
    sync_dir(path.parent)


def set_preferences(path, recipient, jobs, maintenance, *, include_label=False, expected_session=None):
    if not valid_recipient(recipient):
        raise ValueError("RESEND_INVALID_RECIPIENT")
    if type(jobs) is not bool or type(maintenance) is not bool or type(include_label) is not bool:
        raise ValueError("RESEND_INVALID_PREFERENCES")
    with preference_lock(path):
        current = config(path)
        if expected_session is not None and expected_session != current:
            raise ValueError("RESEND_SESSION_CHANGED")
        try:
            old = preferences(path)
        except (ValueError, TypeError):
            old = None
        desired = {"recipient": recipient, "jobs": jobs, "maintenance": maintenance}
        same = old is not None and all(old[k] == v for k, v in desired.items())
        consent = path.with_name("notification-labels.json")
        # Revoke before changing recipient/preferences. No stale opt-in on failure.
        if not same or not include_label:
            consent.unlink(missing_ok=True)
            if same:
                sync_dir(path.parent)  # No preferences save will sync this revocation.
        if not same:
            old = {**desired, "since": datetime.now(timezone.utc).isoformat()}
            save(path.with_name("notifications.json"), old)
        if include_label and not label_consent(path, old):
            save(consent, {"preferences_sha256": hashlib.sha256(
                json.dumps(old, sort_keys=True).encode()).hexdigest(),
                "since": datetime.now(timezone.utc).isoformat()})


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
                or set(record) - {"outcome", "http_status", "message_id", "error"}
                or ("error" in record and (record["error"] != DOMAIN_UNVERIFIED
                    or record["outcome"] != "REJECTED" or record["http_status"] != 403))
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


COLORS = {"SUCCEEDED": "#047857", "FAILED": "#b91c1c", "BLOCKED": "#b45309",
          "INTERRUPTED": "#b45309", "CANCELLED": "#475569",
          "LOCAL_RECOVERY_REQUIRED": "#b91c1c"}
CLEANUP = {"confirmed": "Confirmed", "not_started": "Not started", "pending": "Pending",
           "unconfirmed": "Unconfirmed", "boot_changed": "Host reboot observed"}
JOB_ERRORS = {"WORKER_INTERRUPTED", "PROCESS_OWNER_LOST", "SERVICE_STOPPED_OR_REVOKED"}


def safe_label(value):
    # Labels are operator-authored descriptions, not a command or log. Consent
    # is mandatory; reject common path, URL, email, token and assignment shapes.
    # This is defense in depth, not a general-purpose secret detector.
    if (not isinstance(value, str) or not 1 <= len(value) <= 80 or not value.isprintable()
            or not re.fullmatch(r"[\w .,:#()–—+-]+", value)
            or re.search(r"\b(?:re_|gh[pousr]_|github_pat_|sk-|eyJ)[\w-]+|[A-Za-z0-9_-]{28,}", value)):
        return None
    return value.strip() or None


def utc_text(value):
    try:
        return timestamp(value).astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    except (ValueError, TypeError, OverflowError):
        return None


def email_body(kind, ident, state, ended, *, metadata=None, include_label=False):
    """Shared HTML/plain renderer, adapted from the MVP's email_body only.

    Metadata is a selected durable snapshot, not commands, logs or raw provider
    output. Only authorized recorded Drive locators; no arbitrary URLs or remote assets.
    """
    metadata = metadata or {}
    operation = "Terminal Job" if kind == "jobs" else {
        "update": "Installation update", "rollback": "Installation rollback"
    }.get(metadata.get("action"), "Maintenance")
    details = []
    links = {}
    def add(key, value):
        if value is not None:
            details.append((key, str(value)))
    if kind == "jobs":
        label = safe_label(metadata.get("label")) if include_label else None
        add("Description", label or "Terminal execution (description not shared)")
        add("Execution mode", {"argv": "Arguments", "shell": "Shell"}.get(metadata.get("mode")))
        add("Started", utc_text(metadata.get("started_at")))
        try:
            elapsed = (timestamp(ended) - timestamp(metadata.get("started_at"))).total_seconds()
            if elapsed >= 0:
                add("Elapsed (execution)", f"{elapsed:.2f} s")
        except (ValueError, TypeError, OverflowError):
            pass
        for key, title in (("exit_code", "Exit code"), ("signal", "Signal")):
            if type(metadata.get(key)) is int:
                add(title, metadata[key])
        add("Process cleanup", CLEANUP.get(metadata.get("cleanup")))
        error = metadata.get("error")
        if isinstance(error, str) and (error in JOB_ERRORS or re.fullmatch(r"START_ERRNO_[0-9]{1,4}", error)):
            add("Diagnostic", error)
        elif error:
            add("Diagnostic", "See private Job evidence")
        count = metadata.get("artifact_count")
        if type(count) is int and count > 0:
            add("Registered artifacts", count)
        for artifact in metadata.get("apks", []):
            # Names/labels/paths may be sensitive; only fixed identifiers and
            # registered integrity metadata are included. No byte reread here.
            if (re.fullmatch(r"[0-9a-f]{32}", artifact["id"])
                    and re.fullmatch(r"[0-9a-f]{64}", artifact["sha256"])
                    and type(artifact["size"]) is int and artifact["size"] >= 0):
                add("Registered APK", artifact["id"])
                add("Size (bytes)", artifact["size"])
                add("SHA-256 (registered)", artifact["sha256"])
        if metadata.get("apks"):
            add("APK delivery", "Private delivery / recipient receipt not established by Job record")
        for item in metadata.get("deliveries", []) if state == "SUCCEEDED" else []:
            if (not isinstance(item.get("folder"), str)
                    or not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", item["folder"])):
                continue
            url = "https://drive.google.com/drive/folders/" + item["folder"]
            if set(item) == {"folder"}:
                links[url] = "Open Google Drive folder"
                continue
            if (not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", item["file_id"])
                    or not re.fullmatch(r"[0-9a-f]{64}", item["sha256"])
                    or type(item["size"]) is not int or item["size"] <= 0):
                continue
            name = safe_label(item["name"]) or "Private artifact"
            add("Verified Drive copy (recorded)", name)
            add("Size (bytes)", item["size"])
            add("SHA-256 (verified at delivery)", item["sha256"])
            links[url] = "Open Google Drive folder"
        if links:
            operation = "Artifact delivery"
            add("Recipient receipt", "Unverified — use your authorized Drive account")
        note = ("Recorded terminal outcome. Successful execution does not establish "
                "a verified deployment, review, merge, artifact availability or recipient delivery. "
                "Consult private Luchtar evidence.")
    else:
        for key,title in (("expected_sha","Previous revision"),("target_sha","Target revision")):
            value=metadata.get(key)
            if isinstance(value,str) and re.fullmatch(r"[0-9a-f]{40}",value):
                add(title,value)
        stage=metadata.get("stage")
        if stage in {"accepted","preflight","quiescing","stopped","fenced","installing","restoring","starting","complete"}:
            add("Stage",stage)
        diagnostic=metadata.get("diagnostic")
        if diagnostic:
            add("Diagnostic", diagnostic["step"] + " / " + diagnostic["code"])
            if diagnostic["exit_code"] is not None:
                add("Diagnostic exit code", diagnostic["exit_code"])
        note = ("Recorded maintenance outcome. Target revision is not proof of installation on failure. "
                "A successful result records local TLS readiness and anonymous 401, not remote delivery.")
    add("Job / request",ident)
    add("Completed",utc_text(ended))
    rows = "".join('<tr><td style="padding:8px 0;color:#64748b;font-size:12px">'
                   + html.escape(k) + '</td></tr><tr><td style="padding:0 0 12px;'
                   'color:#0f172a;word-break:break-word;overflow-wrap:anywhere">' + html.escape(v) + '</td></tr>'
                   for k,v in details)
    buttons = "".join('<p style="margin:16px 0"><a style="display:inline-block;background:#047857;'
                      'color:#ffffff;padding:12px 16px;border-radius:8px;text-decoration:none" href="'
                      + html.escape(url, quote=True) + '">' + html.escape(name)
                      + '</a></p>' for url,name in links.items())
    body = ('<!doctype html><html lang="en"><body style="margin:0;background:#f1f5f9;'
            'font-family:Arial,sans-serif;color:#0f172a"><table role="presentation" width="100%" '
            'style="padding:24px 12px"><tr><td align="center"><table role="presentation" '
            'width="100%" style="max-width:560px;background:#ffffff;border-radius:16px;'
            'border:1px solid #e2e8f0"><tr><td style="padding:28px">'
            '<p style="font-size:12px;font-weight:bold;letter-spacing:2px;color:#475569">LUCHTAR by CodeFusion</p>'
            '<span style="font-weight:bold;color:' + COLORS[state] + '">' + html.escape(state)
            + '</span><h1 style="font-size:24px;line-height:1.3">' + html.escape(operation)
            + '</h1><table role="presentation" width="100%">' + rows + '</table>' + buttons + '<hr style="border:0;'
            'border-top:1px solid #e2e8f0"><p style="font-size:13px;line-height:1.6;color:#475569">'
            + html.escape(note) + '</p></td></tr></table></td></tr></table></body></html>')
    return {"subject":"Luchtar | " + state + " | " + operation,
            "html":body,"text":"Luchtar — " + state + " | " + operation + "\n"
            + "\n".join(k + ": " + v for k,v in details)
            + "".join("\n" + name + ": " + url for url,name in links.items()) + "\n\n" + note}


def notify_event(root, kind, ident, state, ended, *, path=None, metadata=None):
    """One durable attempt per terminal event; an uncertain effect is never replayed.

    The stable provider key is a second line of defence. An attempt marker is
    synced *before* POST; a lost response or crash remains explicitly unconfirmed.
    The recipient is re-read under the same lock and never stored in receipts.
    """
    path = path or session_path()
    try:
        target = receipt_path(root, kind, ident, state)
        if os.path.lexists(target) or not os.path.lexists(path.with_name("notifications.json")):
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
            sync_dir(root)
            if kind == "jobs" and state == "SUCCEEDED":
                # Lazy import: the stdlib maintenance sender never needs Drive.
                from .drive_delivery import notification_deliveries
                metadata = {**(metadata or {}), "deliveries": notification_deliveries(root, ident, prefs)}
            content = email_body(kind, ident, state, ended, metadata=metadata,
                                 include_label=kind == "jobs" and label_consent(path,prefs,ended))
            # A successful atomic save is required before any external effect.
            save(target, {"outcome": "UNCONFIRMED", "http_status": None})
            result = request(data["api_key"], "POST", "/emails",
                             idempotency=event_key(kind, ident, state),
                             payload={"from": data["sender"], "to": [prefs["recipient"]], **content})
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
            elif status == 403 and result.get("error") == DOMAIN_UNVERIFIED:
                receipt["error"] = DOMAIN_UNVERIFIED
            save(target, receipt)
            return True
    except Exception:
        # Never fail a Job, maintenance or HTTP service for email; no raw provider
        # data, destination, key, label, cwd, stdout or stderr reaches logging.
        LOG.debug("resend_notification outcome=UNCONFIRMED")
        return False


def notify_maintenance(root, record, *, path=None):
    if record["state"] in MAINTENANCE_STATES:
        req=record["request"]
        evidence=transition_evidence(root.parent / "service/maintenance",record,"diagnostic")
        metadata={"action":req["action"],"expected_sha":req["expected_sha"],
                  "target_sha":req["target_sha"],"stage":record["stage"],"diagnostic":evidence}
        return notify_event(root, "maintenance", req["id"], record["state"],
                            record["updated_at"], path=path, metadata=metadata)
    return False


def reconcile_notifications(jobs, *, path=None, stopping=lambda: False):
    """Attempt each eligible terminal event once per reconciliation."""
    path = path or session_path()
    try:
        prefs = preferences(path) or {}
        if prefs.get("maintenance"):
            for record in maintenance_records(jobs.root.parent / "service/maintenance", strict=False):
                if stopping():
                    return
                if (record["state"] in MAINTENANCE_STATES and eligible(prefs, "maintenance", record["updated_at"])
                        and not os.path.lexists(receipt_path(jobs.root, "maintenance", record["request"]["id"], record["state"]))):
                    notify_maintenance(jobs.root, record, path=path)
        if prefs.get("jobs"):
            # Jobs timestamps have canonical UTC microsecond precision.
            since = timestamp(prefs["since"]).astimezone(timezone.utc).isoformat(timespec="microseconds")
            # Scan the existing sequence in short reads. Keep only pending
            # events and release SQLite before touching receipts or the network.
            with jobs.transaction(write=False) as conn:
                last = conn.execute("SELECT max(sequence) FROM jobs").fetchone()[0] or 0
            cursor = 0
            pending = []
            while cursor < last:
                with jobs.transaction(write=False) as conn:
                    rows = conn.execute("SELECT sequence,id,state,ended_at FROM jobs "
                                        "WHERE sequence>? AND sequence<=? AND ended_at>=? "
                                        "AND state IN ('SUCCEEDED','FAILED','CANCELLED','INTERRUPTED') "
                                        "ORDER BY sequence LIMIT 256", (cursor, last, since)).fetchall()
                if not rows:
                    break
                cursor = rows[-1]["sequence"]
                for row in rows:
                    if stopping():
                        return
                    if not os.path.lexists(receipt_path(jobs.root, "jobs", row["id"], row["state"])):
                        pending.append(row)
            pending.sort(key=lambda row: row["ended_at"])
            for row in pending:
                if stopping():
                    return
                with jobs.transaction(write=False) as conn:
                    metadata=dict(conn.execute("SELECT label,mode,started_at,exit_code,signal,error,cleanup "
                                               "FROM jobs WHERE id=?",(row["id"],)).fetchone())
                    metadata["artifact_count"]=conn.execute(
                        "SELECT count(*) FROM artifacts WHERE job_id=?",(row["id"],)).fetchone()[0]
                    metadata["apks"]=[dict(a) for a in conn.execute(
                        "SELECT id,size,sha256 FROM artifacts WHERE job_id=? AND lower(substr(name,-4))='.apk' "
                        "ORDER BY id LIMIT 5",(row["id"],))]
                notify_event(jobs.root, "jobs", row["id"], row["state"], row["ended_at"],
                             path=path, metadata=metadata)
    except Exception:
        LOG.debug("resend_reconcile outcome=UNCONFIRMED")


def ask_bool(label, default):
    answer = input(label + (" [S/n]: " if default else " [s/N]: ")).strip().lower()
    if answer not in ("", "s", "n"):
        raise ValueError("RESEND_INVALID_PREFERENCE")
    return default if not answer else answer == "s"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("verify").add_argument("--domain-id")
    for action in ("status", "configure", "disconnect", "notifications"):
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
                                        "maintenance": bool(prefs and prefs["maintenance"] and path.is_file()),
                                        "include_label": bool(prefs and path.is_file() and label_consent(path,prefs))}}
        elif args.action == "verify":
            # Report native scope limitations of sending-only keys. Never send a
            # message to test credentials.
            data = config(path)
            result = verify_domain(data, args.domain_id) if args.domain_id is not None else verify(data["api_key"])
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
                session = config(path)
                try:
                    old = preferences(path)
                except (ValueError, TypeError):
                    old = None
                recipient = input("Destinatario autorizado de avisos"
                                  + (" (vacío conserva el actual)" if old else "") + ": ").strip()
                if not recipient and old:
                    recipient = old["recipient"]
                initial = old is None and not os.path.lexists(path.with_name("notifications.json"))
                jobs = ask_bool("Notificar estados terminales de Jobs", old["jobs"] if old else initial)
                maintenance = ask_bool("Notificar resultados de mantenimiento", old["maintenance"] if old else initial)
                print("Se enviarán estado, identificador, fechas, resultado técnico y metadatos de APK, "
                      "sin comandos, rutas locales, logs ni secretos.")
                print("Una entrega de Drive autorizada con --notify o notify-folder puede incluir "
                      "enlaces a carpetas y, para archivos verificados, nombre, tamaño y SHA-256.")
                print("Compartir descripción es opcional. Usa labels sin datos personales ni secretos.")
                labels = ask_bool("Incluir el label del Job en el correo",
                                  initial or bool(old and old["recipient"] == recipient and label_consent(path,old)))
                if input("Guardar preferencias (s/N): ").strip().lower() != "s":
                    raise ValueError("RESEND_NOT_CONFIRMED")
                set_preferences(path, recipient, jobs, maintenance, include_label=labels, expected_session=session)
                result = {"configured": True, "notifications": {"jobs": jobs, "maintenance": maintenance,
                                                               "include_label": labels}}
            elif args.action == "disconnect":
                if path.parent.exists():
                    with preference_lock(path):
                        # Revocation must not depend on parsing a preference or key.
                        path.unlink(missing_ok=True)
                        clear_preferences(path)
                result = {"configured": False}
            else:
                path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                private_dir(path.parent)
                print("Cambiar de clave o remitente desactiva los avisos. Vuelve a autorizarlos en Notificaciones.",
                      file=sys.stderr)
                sender = input("Remitente verificado en Resend: ").strip()
                with warnings.catch_warnings():
                    warnings.simplefilter("error", getpass.GetPassWarning)
                    key = getpass.getpass("Clave API de Resend (oculta): ").strip()
                if not EMAIL.fullmatch(sender) or not API_KEY.fullmatch(key):
                    raise ValueError("RESEND_CONFIG_INVALID")
                with preference_lock(path):
                    session = {"api_key": key, "sender": sender}
                    if not os.path.lexists(path) or config(path) != session:
                        clear_preferences(path)
                    save(path, session)
                result = {"configured": True}
        print(json.dumps(result))
        if result.get("accepted") is False and result.get("verification") != "query_restricted":
            raise SystemExit(1)
    except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException, Warning, KeyboardInterrupt, EOFError):
        parser.exit(1, "RESEND_UNAVAILABLE: reconcile provider state before retrying a send.\n")


if __name__ == "__main__":
    main()
