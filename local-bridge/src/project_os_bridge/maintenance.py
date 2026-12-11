"""Bounded single-installation maintenance. The one-shot runner uses host Python.

No tool input selects a command, executable, repository, path, URL, unit or grant.
The runner reuses the reviewed lifecycle and upgrade coordinator. A local
operator remains responsible for recovery if the only MCP transport goes down.
"""
import argparse
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import errno
import fcntl
import hashlib
import http.client
import json
import logging
import os
from pathlib import Path
import re
import ssl
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time

REPO = "codefusion-repo/project-os-v3"
ORIGIN = "https://github.com/" + REPO + ".git"
REPO_ID = 1456935737
WORKFLOW_ID = 417662346
WORKFLOW_PATH = ".github/workflows/selector-ci.yml"
APP_ID = 15368
FLAG = "allow-remote-maintenance"
FLAGS = ("allow-browser",)
SHA = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"[0-9a-f]{64}")
KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")
PATH = re.compile(r"/[A-Za-z0-9_./-]+")
RECEIPT = ".project-os-bridge-install.json"
UNIT = "project-os-bridge-maintenance.service"
# Journal message IDs from systemd's sd-messages.h.
UNIT_STARTED = "39f53479d3a045ac8e11786248231fbf"
UNIT_START_FAILED = "be02cf6855d2428ba40df7e9d022f03d"
UNIT_FAILURE_RESULT = "d9b373ed55a64feb8242e02dbe79a49c"
TERMINAL = {"SUCCEEDED", "BLOCKED"}
OUTCOMES = TERMINAL | {"LOCAL_RECOVERY_REQUIRED"}
STAGES = {"accepted", "preflight", "quiescing", "stopped", "fenced",
          "installing", "restoring", "starting", "complete"}
PRE_RESTORE_STAGES = ("quiescing", "stopped", "fenced")
STATES = {"ACCEPTED", "RUNNING", "SUCCEEDED", "BLOCKED", "LOCAL_RECOVERY_REQUIRED"}
COORDINATOR_STEPS = frozenset({
    "coordinator_preflight", "coordinator_host", "coordinator_guard", "coordinator_install",
    "coordinator_fence", "coordinator_archive", "coordinator_unarchive", "coordinator_upgrade",
    "coordinator_restore", "coordinator_release", "coordinator_recover_release", "coordinator_recover",
    "installer_launch", "installer_preflight", "installer_venv", "installer_source",
    "installer_bootstrap", "installer_download", "installer_dependencies", "installer_wheel_build",
    "installer_wheel_verify", "installer_project_install", "installer_regressions", "installer_receipt",
    "installer_smoke", "candidate_validation",
})
DIAGNOSTIC_STEPS = COORDINATOR_STEPS | frozenset({
    "admission", "lifecycle", "idle_jobs", "checkout", "install_guard", "runtime_profile",
    "github_run", "github_rules", "github_checks", "wheel_evidence", "github_main", "git_fetch",
    "git_ancestry", "rollback_identity", "opt_ins", "final_admission", "recovery_opt_ins",
    "recovery_release", "recovery_start", "recovery_readiness", "recovery_stop",
}) | STAGES
DIAGNOSTIC_CODES = frozenset(["INSTANCE_INSIDE_GIT", "CHECK_FAILED","PERMISSION_DENIED","COMMAND_FAILED","COMMAND_TIMEOUT","COMMAND_UNAVAILABLE","GITHUB_HTTP_ERROR","GITHUB_RATE_LIMIT","GITHUB_AUTH_REQUIRED","GITHUB_CONFIG_UNAVAILABLE","GITHUB_EVIDENCE_INVALID","GITHUB_TRANSPORT_FAILED","INTERNAL_ERROR","IO_ERROR","INVALID_DATA"])
LOG = logging.getLogger("project_os.maintenance")
# Host Python -I runs this installed script outside the venv interpreter.
# Load only fixed sibling stdlib modules; do not change sys.path.
if __package__:
    from .github_transport import gh_request, native_account, native_session_stamp
    from .maintenance_guard import require_no_installation, require_no_local_recovery
else:
    from runpy import run_path
    transport = run_path(str(Path(__file__).with_name("github_transport.py")))
    gh_request = transport["gh_request"]
    native_account = transport["native_account"]
    native_session_stamp = transport["native_session_stamp"]
    guard = run_path(str(Path(__file__).with_name("maintenance_guard.py")))
    require_no_installation = guard["require_no_installation"]
    require_no_local_recovery = guard["require_no_local_recovery"]


class CommandFailure(RuntimeError):
    def __init__(self, code, exit_code=None):
        super().__init__(code)
        self.code = code
        self.exit_code = exit_code


class DispatchRejected(CommandFailure):
    """The launch command did not reach dispatch or the manager refused it."""


class DispatchSlotBusy(ValueError):
    """The user manager confirmed that the unit still owns the slot."""


class TransitionUnconfirmed(RuntimeError):
    """The runner cannot bind a write or outcome to the exact active record."""


class DiagnosticFailure(ValueError):
    def __init__(self, diagnostic, rollback="none"):
        super().__init__(diagnostic["code"])
        self.diagnostic = diagnostic
        self.rollback = rollback


def valid_diagnostic(value):
    return (isinstance(value, dict)
            and set(value) == {"step", "code", "exit_code"}
            and isinstance(value["step"], str) and value["step"] in DIAGNOSTIC_STEPS
            and isinstance(value["code"], str) and value["code"] in DIAGNOSTIC_CODES
            and (value["exit_code"] is None or
                 type(value["exit_code"]) is int and -255 <= value["exit_code"] <= 599))


def valid_recovery(value):
    return (isinstance(value, dict) and set(value) == {"state", "diagnostic"}
            and (value == {"state": "LOCAL_READY", "diagnostic": None}
                 or value["state"] == "UNCONFIRMED" and valid_diagnostic(value["diagnostic"])))


def failure(step, exc):
    if isinstance(exc, DiagnosticFailure) and valid_diagnostic(exc.diagnostic):
        return exc.diagnostic
    code, exit_code = "INTERNAL_ERROR", None
    if isinstance(exc, CommandFailure):
        code, exit_code = exc.code, exc.exit_code
    elif isinstance(exc, subprocess.TimeoutExpired):
        code = "COMMAND_TIMEOUT"
    elif isinstance(exc, PermissionError):
        code = "PERMISSION_DENIED"
    elif isinstance(exc, (OSError, http.client.HTTPException)):
        code = "IO_ERROR"
    elif isinstance(exc, (ValueError, KeyError, TypeError)):
        code = "INVALID_DATA"
    elif isinstance(exc, RuntimeError):
        code = "CHECK_FAILED"
    result = {"step": step, "code": code, "exit_code": exit_code}
    return result if valid_diagnostic(result) else {"step": step, "code": "INTERNAL_ERROR", "exit_code": None}


@contextmanager
def diagnostic_step(step):
    try:
        yield
    except Exception as exc:
        diagnostic = failure(step, exc)
        LOG.warning("maintenance_check outcome=FAIL step=%s code=%s exit_code=%s",
                    diagnostic["step"], diagnostic["code"], diagnostic["exit_code"])
        raise DiagnosticFailure(diagnostic) from None
    else:
        LOG.info("maintenance_check outcome=PASS step=%s", step)


def private_dir(path, *, allow_read=False):
    if not path.is_absolute() or path.resolve(strict=True) != path:
        raise PermissionError("Unsafe maintenance directory")
    info = path.lstat()
    forbidden = 0o022 if allow_read else 0o077
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & forbidden:
        raise PermissionError("Unsafe maintenance directory")


def private_bytes(path, limit, *, allow_parent_read=False):
    private_dir(path.parent, allow_read=allow_parent_read)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_nlink != 1 or info.st_mode & 0o077 or info.st_size > limit):
            raise PermissionError("Unsafe maintenance file")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            data = stream.read(limit + 1)
    finally:
        os.close(fd)
    if len(data) > limit:
        raise ValueError("Maintenance file too large")
    return data


def marker_stamp(path, expected, *, stamp=None, replacement=None):
    def identity(info):
        return (info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns)

    access = os.O_RDONLY if replacement is None else os.O_RDWR
    fd = os.open(path, access | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(fd, "rb" if replacement is None else "r+b", buffering=0) as stream:
        info = os.fstat(fd)
        observed = identity(info)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_nlink != 1 or info.st_mode & 0o077 or info.st_size != len(expected)
                or stamp is not None and observed != stamp or stream.read(len(expected) + 1) != expected
                or identity(path.lstat()) != observed):
            raise PermissionError("Opt-in changed")
        if replacement is not None:
            # Only edit the same file. Concurrent removal cannot recreate it.
            stream.seek(0)
            if stream.write(replacement) != len(replacement):
                raise OSError("Short opt-in write")
            stream.truncate(len(replacement))
            os.fsync(fd)
            observed = identity(os.fstat(fd))
            if identity(path.lstat()) != observed:
                raise PermissionError("Opt-in changed")
        return observed


def revoke_browser(root):
    """Unlink both an enabled and a suspended marker, independent of maintenance."""
    private_dir(root)
    state = root / "state"
    private_dir(state)
    (state / FLAGS[0]).unlink(missing_ok=True)
    sync_dir(state)


def unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate field")
        result[key] = value
    return result


def read_json(path, limit=16384):
    return json.loads(private_bytes(path, limit), object_pairs_hook=unique)


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def save(path, data):
    private_dir(path.parent)
    if os.path.lexists(path):
        private_bytes(path, 16384)
    fd, tmp = tempfile.mkstemp(prefix=".request-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(data, stream, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
        sync_dir(path.parent)
    finally:
        if os.path.lexists(tmp):
            os.unlink(tmp)


def receipt(venv):
    data = read_json(venv / RECEIPT, 1024)
    if (not isinstance(data, dict) or set(data) != {"sha", "wheel_sha256"}
            or not isinstance(data["sha"], str) or not SHA.fullmatch(data["sha"])
            or not isinstance(data["wheel_sha256"], str) or not DIGEST.fullmatch(data["wheel_sha256"])):
        raise ValueError("Invalid receipt")
    return data


def request_id(key):
    if not isinstance(key, str) or not KEY.fullmatch(key):
        raise ValueError("INVALID_MAINTENANCE_REQUEST")
    return hashlib.sha256(key.encode("ascii")).hexdigest()


def tui_update_key(expected, target, wheel, run_id, after):
    # Consent is tied to the observed predecessor, even if a reply is lost.
    material = json.dumps([expected, target, wheel, run_id, after], separators=(",", ":"))
    return "tui-" + hashlib.sha256(material.encode("ascii")).hexdigest()


def request(action, expected, target, wheel, run_id, ident):
    if (action not in ("update", "rollback") or not isinstance(expected, str)
            or not SHA.fullmatch(expected) or not isinstance(target, str) or not SHA.fullmatch(target)
            or expected == target or not isinstance(wheel, str) or not DIGEST.fullmatch(wheel)
            or not isinstance(ident, str) or not DIGEST.fullmatch(ident)
            or (action == "update" and (type(run_id) is not int or not 0 < run_id < 2**63))
            or (action == "rollback" and run_id is not None)):
        raise ValueError("INVALID_MAINTENANCE_REQUEST")
    return {"id": ident, "action": action, "expected_sha": expected,
            "target_sha": target, "wheel_sha256": wheel, "ci_run_id": run_id}


def validate_record(record):
    if not isinstance(record, dict) or set(record) != {"request", "state", "stage", "flags", "previous", "updated_at"}:
        raise ValueError("Invalid maintenance record")
    req = record["request"]
    if req != request(req["action"], req["expected_sha"], req["target_sha"],
                      req["wheel_sha256"], req["ci_run_id"], req["id"]):
        raise ValueError("Invalid maintenance request")
    if (record["state"] not in STATES or record["stage"] not in STAGES
            or type(record["flags"]) is not list or len(set(record["flags"])) != len(record["flags"])
            or not set(record["flags"]) <= set(FLAGS)
            or not isinstance(record["previous"], dict)
            or set(record["previous"]) != {"sha", "wheel_sha256"}
            or record["previous"]["sha"] != req["expected_sha"]
            or not isinstance(record["previous"]["wheel_sha256"], str)
            or not DIGEST.fullmatch(record["previous"]["wheel_sha256"])
            or not isinstance(record["updated_at"], str)):
        raise ValueError("Invalid maintenance state")
    return record


def maintenance_records(directory, *, strict=True):
    """Read the existing private history; never create, migrate or replay records.

    A monitor must report an unreadable history, not an empty page. The sender
    can continue with valid unrelated events and must never send a corrupt one.
    """
    try:
        private_dir(directory)
    except FileNotFoundError:
        return
    seen = set()
    for path in sorted(directory.iterdir()):
        if path.name != "active.json" and not re.fullmatch(r"[0-9a-f]{64}\.json", path.name):
            continue
        try:
            record = validate_record(read_json(path))
            ident = record["request"]["id"]
            if path.name not in {"active.json", ident + ".json"}:
                raise ValueError("Invalid historical request")
        except FileNotFoundError:
            # A concurrent archival can move active.json. Refresh observes it.
            continue
        except (OSError, ValueError, KeyError, TypeError):
            if strict:
                raise ValueError("INVALID_MAINTENANCE_HISTORY") from None
            continue
        if ident not in seen:
            seen.add(ident)
            yield record


def recovery_diagnostic_matches(record, diagnostic):
    stage, step = record["stage"], diagnostic["step"]
    if step == stage or step in COORDINATOR_STEPS:
        return True
    # If publishing RUNNING failed before replace, the original diagnostic
    # names the attempted next stage and the outcome keeps the durable stage.
    installation = "restoring" if record["request"]["action"] == "rollback" else "installing"
    next_stage = {"quiescing": "stopped", "stopped": "fenced", "fenced": installation,
                  installation: "starting"}.get(stage)
    return (step == next_stage and diagnostic["exit_code"] is None
            and diagnostic["code"] in {"IO_ERROR", "PERMISSION_DENIED", "INVALID_DATA"})


def transition_evidence(store, record, kind, *, strict=False, diagnostic=None):
    """Read only evidence bound to the exact persisted transition."""
    path = store / (record["request"]["id"] + "." + kind + ".json")
    try:
        evidence = read_json(path, 1024)
        fields = {"state", "stage", "updated_at"}
        value = evidence[kind]
        valid = valid_diagnostic(value) if kind == "diagnostic" else valid_recovery(value)
        if set(evidence) != fields | {kind} or not valid:
            raise ValueError("Invalid maintenance evidence")
        if any(evidence[key] != record[key] for key in fields):
            return None
        # A confirmed recovery must have the original failure on disk too.
        if kind == "recovery" and value["state"] == "LOCAL_READY":
            if record["state"] != "LOCAL_RECOVERY_REQUIRED" or FLAGS[0] not in record["flags"]:
                return None
            if diagnostic is None:
                diagnostic = transition_evidence(store, record, "diagnostic", strict=strict)
            if diagnostic is None:
                return None
            if not recovery_diagnostic_matches(record, diagnostic):
                raise ValueError("Invalid maintenance recovery diagnostic")
        return value
    except FileNotFoundError:
        pass
    except (OSError, ValueError, TypeError, KeyError):
        if strict:
            raise
        LOG.warning("maintenance_evidence outcome=UNAVAILABLE")
    return None


def public(record):
    # No raw exception messages, command arguments, paths, markers or secrets.
    result = {**record["request"], "state": record["state"], "stage": record["stage"],
            "updated_at": record["updated_at"],
            "readiness_basis": "local_tls_and_anonymous_401" if record["state"] == "SUCCEEDED" else None}
    return result


def clean_env():
    uid = os.getuid()
    return {"PATH": "/usr/bin:/bin", "HOME": str(Path.home()), "LC_ALL": "C",
            "XDG_RUNTIME_DIR": f"/run/user/{uid}",
            "DBUS_SESSION_BUS_ADDRESS": f"unix:path=/run/user/{uid}/bus",
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_NO_REPLACE_OBJECTS": "1", "GIT_NO_LAZY_FETCH": "1",
            "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0"}


def coordinator_failure(stderr, returncode):
    if returncode != 1 or len(stderr) > 1024:
        return None
    lines = [line for line in stderr.splitlines() if line.startswith(b"BRIDGE_DIAGNOSTIC ")]
    if len(lines) != 1:
        return None
    match = re.fullmatch(rb"BRIDGE_DIAGNOSTIC ([a-z_]{1,40}) ([A-Z_]{1,40}) (-|-?[0-9]{1,3}) "
                         rb"(none|restored|restore_unconfirmed)", lines[0])
    if not match:
        return None
    step, code, raw_exit, rollback = (field.decode("ascii") for field in match.groups())
    diagnostic = {"step": step, "code": code, "exit_code": None if raw_exit == "-" else int(raw_exit)}
    if step in COORDINATOR_STEPS and valid_diagnostic(diagnostic):
        return DiagnosticFailure(diagnostic, rollback)
    return None


def command(*args, timeout=60, coordinator=False):
    try:
        result = subprocess.run(args, env=clean_env(), stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL if coordinator else subprocess.PIPE,
                                stderr=subprocess.PIPE if coordinator else subprocess.DEVNULL,
                                timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        raise CommandFailure("COMMAND_TIMEOUT") from None
    except FileNotFoundError:
        raise CommandFailure("COMMAND_UNAVAILABLE") from None
    except OSError:
        raise CommandFailure("COMMAND_UNAVAILABLE") from None
    if result.returncode:
        if coordinator and (diagnostic := coordinator_failure(result.stderr, result.returncode)):
            raise diagnostic
        raise CommandFailure("COMMAND_FAILED", result.returncode)
    return result.stdout


def git(kit, *args):
    return command("/usr/bin/git", "-C", str(kit), "-c", "core.hooksPath=/dev/null",
                   "-c", "core.fsmonitor=false", "-c", "credential.helper=",
                   "-c", "submodule.recurse=false", "-c", "http.followRedirects=false",
                   *args, timeout=90).decode().strip()


def api(path, config_dir):
    # Only canonical read-only verification endpoints. No caller URL,
    # credential extraction, inherited token or anonymous fallback.
    if not re.fullmatch(r"/(?:actions/runs/[1-9][0-9]*(?:/artifacts\?per_page=100)?|"
                        r"actions/runs\?head_sha=[0-9a-f]{40}&event=push&per_page=100|"
                        r"rules/branches/main|commits/[0-9a-f]{40}/check-runs\?per_page=100|"
                        r"git/ref/heads/main)", path):
        raise ValueError("Invalid maintenance GitHub endpoint")
    result = gh_request(config_dir, "repos/" + REPO + path, strict=True)
    if result.get("complete") is not True:
        code = {
            "GH_RATE_LIMIT": "GITHUB_RATE_LIMIT",
            "GH_AUTH_REQUIRED": "GITHUB_AUTH_REQUIRED",
            "GH_CONFIG_UNAVAILABLE": "GITHUB_CONFIG_UNAVAILABLE",
            "GH_HTTP_ERROR": "GITHUB_HTTP_ERROR",
            "GH_INCOMPLETE_RESPONSE": "GITHUB_EVIDENCE_INVALID",
            "INVALID_RESPONSE": "GITHUB_EVIDENCE_INVALID",
            "RESPONSE_LIMIT": "GITHUB_EVIDENCE_INVALID",
        }.get(result.get("error"), "GITHUB_TRANSPORT_FAILED")
        raise CommandFailure(code, result.get("http_status"))
    return result["data"]


def approved_wheel(req, run, config_dir):
    # The successful probe publishes its validated install receipt under an
    # immutable artifact name containing the attempt and wheel digest.
    # Authenticated artifact metadata is sufficient; no ZIP download or CI
    # log parsing. The archive digest is NOT the wheel digest.
    attempt = run["run_attempt"]
    if type(attempt) is not int or attempt < 1:
        raise ValueError("Invalid CI attempt")
    prefix = f"maintenance-wheel-{attempt}-"
    evidence = api("/actions/runs/" + str(req["ci_run_id"]) + "/artifacts?per_page=100", config_dir)
    artifacts = evidence["artifacts"]
    if evidence["total_count"] != len(artifacts):
        raise ValueError("Incomplete wheel evidence")
    matches = [a for a in artifacts if a["name"].startswith(prefix)]
    if len(matches) != 1:
        raise ValueError("Missing or ambiguous wheel evidence")
    artifact = matches[0]
    identity = artifact["workflow_run"]
    if (artifact["expired"] is not False
            or identity["id"] != req["ci_run_id"]
            or identity["repository_id"] != REPO_ID
            or identity["head_repository_id"] != REPO_ID
            or identity["head_branch"] != "main"
            or identity["head_sha"] != req["target_sha"]
            or artifact["name"] != prefix + req["wheel_sha256"]):
        raise ValueError("Unapproved wheel digest")


def approved_main(req, config_dir=None):
    stamp = native_session_stamp() if config_dir is None else None
    account = native_account() if config_dir is None else None
    sha = req["target_sha"]
    with diagnostic_step("github_run"):
        run = api("/actions/runs/" + str(req["ci_run_id"]), config_dir)
        if (run["id"] != req["ci_run_id"] or run["workflow_id"] != WORKFLOW_ID
                or run["path"].split("@", 1)[0] != WORKFLOW_PATH
                or run["repository"]["id"] != REPO_ID or run["head_repository"]["id"] != REPO_ID
                or run["event"] != "push" or run["head_branch"] != "main" or run["head_sha"] != sha
                or run["status"] != "completed" or run["conclusion"] != "success"):
            raise ValueError("Unapproved CI run")
    with diagnostic_step("github_rules"):
        rules = api("/rules/branches/main", config_dir)
        required = set()
        if not isinstance(rules, list) or not any(r["type"] == "pull_request" for r in rules):
            raise ValueError("Missing branch protection")
        for rule in rules:
            if rule["type"] == "required_status_checks":
                for check in rule["parameters"]["required_status_checks"]:
                    required.add((check["context"], check["integration_id"]))
        # The existing CI's tests and installation probe must remain required.
        if not {("tests", APP_ID), ("probe", APP_ID)} <= required:
            raise ValueError("Missing required CI checks")
    with diagnostic_step("github_checks"):
        result = api("/commits/" + sha + "/check-runs?per_page=100", config_dir)
        checks = result["check_runs"]
        if result["total_count"] != len(checks):
            raise ValueError("Incomplete checks")
        passed = {(c["name"], c["app"]["id"]) for c in checks
                  if c["head_sha"] == sha and c["check_suite"]["id"] == run["check_suite_id"]
                  and c["status"] == "completed" and c["conclusion"] == "success"}
        if not required <= passed:
            raise ValueError("Required CI check failed")
    with diagnostic_step("wheel_evidence"):
        approved_wheel(req, run, config_dir)
    with diagnostic_step("github_main"):
        if api("/git/ref/heads/main", config_dir)["object"]["sha"] != sha:
            raise ValueError("Target is not current main")
    if config_dir is None and (native_account() != account or native_session_stamp() != stamp):
        raise PermissionError("GH_SESSION_CHANGED")


class Maintenance:
    def __init__(self, root, kit):
        self.root, self.kit = root, kit
        self.state = root / "state"
        self.store = root / "service" / "maintenance"
        self.active = self.store / "active.json"
        self.outcome = self.store / ".outcome.json"
        self.venv = kit / "local-bridge/.venv"
        self.python = self.venv / "bin/python"
        self.notification_sender = None

    def enabled(self):
        try:
            private_dir(self.root)
            private_dir(self.state)
            return all(private_bytes(self.state / name, 0) == b"" for name in (FLAG, FLAGS[0]))
        except (OSError, ValueError):
            return False

    @contextmanager
    def locked(self, *, read_only=False):
        mode = os.O_RDONLY if read_only else os.O_CREAT | os.O_RDWR
        if not read_only:
            private_dir(self.store.parent)
            self.store.mkdir(mode=0o700, exist_ok=True)
        try:
            private_dir(self.store)
            fd = os.open(self.store / "lock", mode | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        except FileNotFoundError:
            if not read_only:
                raise
            yield
            return
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1 or info.st_mode & 0o077:
                raise PermissionError("Unsafe maintenance lock")
            fcntl.flock(fd, fcntl.LOCK_SH if read_only else fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)

    def current(self):
        try:
            return validate_record(read_json(self.active))
        except FileNotFoundError:
            # The initial read may race the same-directory archival rename.
            return None

    def tui_predecessor(self, active):
        # A verified recovery or an interruption between archive and publish
        # can leave only history. Keep the last observed request as the epoch.
        return active or max(maintenance_records(self.store),
                             key=lambda record: datetime.fromisoformat(record["updated_at"]),
                             default=None)

    def lookup(self, ident):
        active = self.current()
        if active and active["request"]["id"] == ident:
            return active
        path = self.history_path(ident)
        if os.path.lexists(path):
            result = validate_record(read_json(path))
            if result["request"]["id"] != ident:
                raise ValueError("Invalid historical request")
            return result
        return None

    def history_path(self, ident):
        return self.store / (ident + ".json")

    def archive_active(self, record):
        # A failed copy/sync leaves active.json as the admission fence. An
        # identical copy from an interrupted attempt can be synced again.
        history = self.history_path(record["request"]["id"])
        existing = os.path.lexists(history)
        if existing and validate_record(read_json(history)) != record:
            raise RuntimeError("Maintenance history conflict")
        staged = self.staged_outcome(record)
        if staged is not None:
            self.confirm_outcome(record, staged)
        if existing:
            sync_dir(self.store)
        else:
            save(history, record)
        self.active.unlink()
        # Retirement already has a durable history copy. If the unlink is
        # lost on restart, the original fence can be retired again by ID.
        sync_dir(self.store)

    def public_status(self, record, *, evidence=None):
        result = public(record)
        if record["state"] in {"SUCCEEDED", "BLOCKED", "LOCAL_RECOVERY_REQUIRED"} and __package__:
            from .resend import notification_status
            notice = notification_status(self.state, "maintenance", record["request"]["id"], record["state"])
            if notice is not None:
                result["notification"] = notice
        if record["state"] not in {"BLOCKED", "LOCAL_RECOVERY_REQUIRED", "ACCEPTED"}:
            return result
        evidence = {} if evidence is None else evidence
        for kind in ("diagnostic", "recovery"):
            value = (evidence[kind] if kind in evidence else
                     transition_evidence(self.store, record, kind, diagnostic=evidence.get("diagnostic")))
            if value is not None:
                result[kind] = value
        return result

    def status(self, key):
        ident = request_id(key)
        try:
            with self.locked(read_only=True):
                record = self.lookup(ident)
                return self.public_status(record) if record else {"state": "NOT_FOUND"}
        except (OSError, ValueError, KeyError, TypeError, RuntimeError):
            raise ValueError("MAINTENANCE_STATUS_UNAVAILABLE") from None

    def write_evidence(self, record, kind, value):
        # Status joins only the exact transition and keeps the old record schema.
        path = self.store / (record["request"]["id"] + "." + kind + ".json")
        try:
            save(path, {"state": record["state"], "stage": record["stage"],
                        "updated_at": record["updated_at"], kind: value})
        except (OSError, ValueError):
            LOG.warning("maintenance_evidence outcome=UNAVAILABLE")
            return False
        return True

    def publish_outcome(self, record, diagnostic):
        # The outcome must already be durable under .outcome.json. Publish
        # its matching evidence before exposing it to readers of active.json.
        if diagnostic is not None:
            if not self.write_evidence(record, "diagnostic", diagnostic):
                raise OSError("Maintenance diagnostic not durable")
        save(self.active, record)
        self.outcome.unlink()

    def staged_outcome(self, active):
        try:
            staged = read_json(self.outcome)
        except FileNotFoundError:
            return None
        if (not isinstance(staged, dict) or set(staged) != {"schema", "before", "record", "diagnostic"}
                or type(staged["schema"]) is not int or staged["schema"] != 1):
            raise ValueError("Invalid staged maintenance outcome")
        before = validate_record(staged["before"])
        record = validate_record(staged["record"])
        if active != before and active != record:
            if active["request"]["id"] in (before["request"]["id"], record["request"]["id"]):
                raise ValueError("Conflicting staged maintenance outcome")
            return None  # A previously retired outcome can reappear after a restart.
        diagnostic = staged["diagnostic"]
        if (record["request"] != before["request"] or record["previous"] != before["previous"]
                or record["flags"] != before["flags"] or before["state"] not in {"ACCEPTED", "RUNNING"}
                or record["state"] not in OUTCOMES
                or record["state"] == "LOCAL_RECOVERY_REQUIRED" and (
                    before["state"] != "RUNNING" or record["stage"] != before["stage"] or diagnostic is None)
                or diagnostic is not None and not valid_diagnostic(diagnostic)):
            raise ValueError("Invalid staged maintenance outcome")
        evidence = transition_evidence(self.store, record, "diagnostic", strict=True)
        # Publication writes the correlated diagnostic before replacing active.
        if evidence != diagnostic and (active == record or evidence is not None):
            raise ValueError("Unconfirmed staged maintenance diagnostic")
        return record, diagnostic

    def confirm_outcome(self, active, staged):
        record, diagnostic = staged
        # The rename of either the preparation or the projection may be visible
        # after a failed sync. Its file was synced before the rename.
        sync_dir(self.store)
        if active == record:
            self.outcome.unlink()
        else:
            self.publish_outcome(record, diagnostic)
        return staged

    def reconciled_outcome(self, record, evidence):
        result = {**self.public_status(record, evidence=evidence), "archived": False}
        if record["state"] == "LOCAL_RECOVERY_REQUIRED":
            # Confirmation establishes the failure, leaving recovery separate.
            if result.get("diagnostic") is None:
                raise RuntimeError("Maintenance outcome unconfirmed")
            if result.get("recovery", {}).get("state") == "LOCAL_READY":
                del result["recovery"]
            result["outcome_confirmed"] = True
        return result

    def transition(self, record, state, stage, diagnostic=None, *, flags=None):
        # The caller holds the maintenance lock across comparison and publication.
        updated = validate_record({**record, "state": state, "stage": stage,
                                   "flags": record["flags"] if flags is None else flags,
                                   "updated_at": datetime.now(timezone.utc).isoformat()})
        if state == "ACCEPTED":
            sync_dir(self.store.parent)  # The store may have just been created.
            save(self.active, updated)
        elif self.transition_record() != record:
            raise TransitionUnconfirmed("Maintenance record changed before transition")
        elif state in OUTCOMES:
            if diagnostic is not None and not valid_diagnostic(diagnostic):
                raise ValueError("Invalid diagnostic")
            # Confirm the exact result before replacing the active fence. This
            # also protects readers in an older runtime without lock changes.
            save(self.outcome, {"schema": 1, "before": record, "record": updated, "diagnostic": diagnostic})
            self.publish_outcome(updated, diagnostic)
        else:
            try:
                save(self.active, updated)
            except (OSError, ValueError) as exc:
                # A failed save may already have replaced active.json. Align
                # only to bind the failure outcome, never to resume effects.
                visible = self.transition_record()
                if visible == updated:
                    record.update(updated)
                elif visible != record:
                    raise TransitionUnconfirmed("Maintenance record changed during transition") from exc
                raise DiagnosticFailure(failure(stage, exc)) from exc
        record.update(updated)

    def transition_record(self):
        try:
            return self.current()
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise TransitionUnconfirmed("Maintenance record unavailable during transition") from exc

    def require_dispatch_slot(self):
        from .lifecycle import systemctl, unit_missing, unit_properties

        result, fields, pending = unit_properties(UNIT, lambda *args: systemctl(*args, timeout=5))
        # show can return 1 with full not-found properties. A loaded service
        # still owns the name after terminal publication and during notification.
        if result.returncode == 0 and (fields["LoadState"] == "loaded" or pending):
            raise DispatchSlotBusy("MAINTENANCE_REQUEST_BLOCKED_OR_UNCONFIRMED")
        if result.returncode not in (0, 1) or not unit_missing(fields, pending):
            raise RuntimeError("Maintenance unit busy or unconfirmed")

    def dispatch_description(self, record):
        # A fixed unit name can have many invocations. Bind the manager's
        # description to this installed instance and the durable acceptance.
        identity = json.dumps([str(self.root), record["request"]["id"], record["updated_at"]])
        return "Project OS maintenance " + hashlib.sha256(identity.encode()).hexdigest()

    def launch(self, record):
        # This is a transient SERVICE, never a scope of the MCP service.
        # Host interpreter and script bytes are loaded before the venv moves.
        try:
            for path in (self.root, self.kit, Path(__file__)):
                if not PATH.fullmatch(str(path)) or path.resolve(strict=True) != path:
                    raise ValueError("Invalid maintenance installation path")
            client_env = clean_env()
        except (OSError, RuntimeError, ValueError) as exc:
            raise DispatchRejected(failure("accepted", exc)["code"]) from None
        env = client_env.copy()
        # Keep the native gh session selected for preflight across the hop to
        # the transient unit. Its executable and all other subprocess inputs
        # still come from the fixed maintenance environment.
        for name in ("GH_CONFIG_DIR", "XDG_CONFIG_HOME"):
            if os.environ.get(name):
                env[name] = os.environ[name].replace("$", "$$")  # systemd command-line expansion
        args = ("/usr/bin/systemd-run", "--user", "--collect", "--no-block",
                "--unit=" + UNIT, "--description=" + self.dispatch_description(record),
                "--property=Type=exec", "--property=Restart=no", "--property=UMask=0077", "--property=WorkingDirectory=/",
                "--property=StandardOutput=null", "--property=StandardError=journal", "/usr/bin/env", "-i",
                *(key + "=" + value for key, value in env.items()), "/usr/bin/python3", "-I", "-B",
                str(Path(__file__)), "--run", str(self.root), str(self.kit), record["request"]["id"])
        try:
            client = subprocess.Popen(args, env=client_env, stdin=subprocess.DEVNULL,
                                      stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        except PermissionError:
            raise DispatchRejected("PERMISSION_DENIED") from None
        except OSError as exc:
            if exc.errno in (errno.ENOENT, errno.ENOTDIR, errno.ENOEXEC, errno.ETXTBSY, errno.ELOOP, errno.E2BIG,
                             errno.EAGAIN, errno.EMFILE, errno.ENFILE, errno.ENOMEM):
                raise DispatchRejected("COMMAND_UNAVAILABLE") from None
            raise
        with client:
            try:
                _, stderr = client.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                client.kill()
                raise
        if client.returncode:
            if stderr.rstrip(b"\n") == (
                    f"Failed to start transient service unit: Unit {UNIT} "
                    "was already loaded or has a fragment file.").encode("ascii"):
                # This manager reply precedes creation of a transient unit.
                raise DispatchRejected("COMMAND_FAILED", client.returncode)
            raise CommandFailure("COMMAND_FAILED", client.returncode)

    def dispatch_failed(self, record):
        # No negative inference from garbage collection or missing logs.
        # Match the manager's start-job message for this acceptance and a
        # failed service result for that invocation, even after --collect.
        uid = str(os.getuid())
        manager = {"_UID": uid, "_EXE": "/usr/lib/systemd/systemd",
                   "_SYSTEMD_UNIT": f"user@{uid}.service", "_SYSTEMD_USER_UNIT": "init.scope",
                   "USER_UNIT": UNIT}
        fields = (*manager, "_BOOT_ID", "USER_INVOCATION_ID", "MESSAGE_ID", "MESSAGE",
                  "JOB_TYPE", "JOB_RESULT", "UNIT_RESULT")
        output = command("/usr/bin/journalctl", "--user", "--no-pager", "--quiet",
                         "--output=json", "--output-fields=" + ",".join(fields), "--lines=32",
                         *(f"{name}={value}" for name, value in manager.items()),
                         *(f"MESSAGE_ID={value}" for value in (UNIT_STARTED, UNIT_START_FAILED, UNIT_FAILURE_RESULT)),
                         timeout=5).splitlines()
        description = self.dispatch_description(record)
        names = (description, f"{UNIT} - {description}")
        dispositions = {(UNIT_STARTED, "done"): {f"Started {name}." for name in names},
                        (UNIT_START_FAILED, "failed"): {f"Failed to start {name}." for name in names}}
        invocations, failures = set(), set()
        for line in output:
            entry = json.loads(line, object_pairs_hook=unique)
            if not isinstance(entry, dict) or any(entry.get(name) != value for name, value in manager.items()):
                return False
            message_id = entry.get("MESSAGE_ID")
            job_result, message = entry.get("JOB_RESULT"), entry.get("MESSAGE")
            correlated = (entry.get("JOB_TYPE") == "start" and isinstance(message, str)
                          and any((message_id, job_result) == key and message in messages
                                  for key, messages in dispositions.items()))
            boot, invocation = entry.get("_BOOT_ID"), entry.get("USER_INVOCATION_ID")
            if not all(isinstance(value, str) and re.fullmatch(r"[0-9a-f]{32}", value)
                       and value != "0" * 32 for value in (boot, invocation)):
                if correlated:
                    return False
                continue
            identity = (boot, invocation)
            if message_id == UNIT_FAILURE_RESULT and entry.get("UNIT_RESULT") in (
                    "resources", "protocol", "exit-code", "signal", "core-dump",
                    "timeout", "watchdog", "start-limit-hit", "oom-kill"):
                failures.add(identity)
            if correlated:
                invocations.add(identity)
        return len(invocations) == 1 and invocations <= failures

    def reconcile_local(self, ident):
        """Resolve an exact request under the admission lock, without dispatch."""
        if not DIGEST.fullmatch(ident):
            raise ValueError("Invalid maintenance ID")
        with self.locked():
            active = self.current()
            record = self.lookup(ident)
            if record is None:
                raise ValueError("Maintenance request not found")
            historical = active != record
            staged = None if historical else self.staged_outcome(record)
            if staged is not None:
                self.require_dispatch_slot()
                record, diagnostic = self.confirm_outcome(record, staged)
                return self.reconciled_outcome(record, {"diagnostic": diagnostic})
            evidence = None
            ready = False
            if record["state"] == "LOCAL_RECOVERY_REQUIRED":
                diagnostic = transition_evidence(self.store, record, "diagnostic", strict=True)
                if diagnostic is None:
                    raise RuntimeError("Maintenance outcome unconfirmed")
                recovery = transition_evidence(self.store, record, "recovery", strict=True, diagnostic=diagnostic)
                evidence = {"diagnostic": diagnostic, "recovery": recovery}
                ready = recovery is not None and recovery["state"] == "LOCAL_READY"
            if record["state"] in TERMINAL or historical and ready:
                if not historical and os.path.lexists(self.history_path(ident)):
                    self.require_dispatch_slot()
                    self.archive_active(record)
                    historical = True
                else:
                    # A previous process could have died after the rename or unlink.
                    sync_dir(self.store)
                return {**self.public_status(record, evidence=evidence), "archived": historical}
            if historical:
                raise ValueError("Maintenance request is not active")
            self.require_dispatch_slot()
            if record["state"] == "ACCEPTED" and self.dispatch_failed(record):
                diagnostic = {"step": "accepted", "code": "COMMAND_FAILED", "exit_code": None}
                self.transition(record, "BLOCKED", "accepted", diagnostic)
                evidence = {"diagnostic": diagnostic}
            elif ready:
                self.verify_local_recovery(record)
                if record["request"]["action"] == "rollback" and record["stage"] in PRE_RESTORE_STAGES:
                    # Recheck the intact transaction under the coordinator's
                    # locks. This path cannot perform a physical restore.
                    self.coordinator(record["request"]["expected_sha"], "recover",
                                     "--maintenance-request", ident)
                sync_dir(self.store)  # Persist the prior transition evidence before retirement.
                self.archive_active(record)
                historical = True
            elif record["state"] == "LOCAL_RECOVERY_REQUIRED":
                # Outcome publication synced both records before retirement.
                # Confirm the directory again on retry; recovery still needs
                # its own verified LOCAL_READY evidence before archival.
                sync_dir(self.store)
                return self.reconciled_outcome(record, evidence)
            else:
                raise RuntimeError("Maintenance outcome unconfirmed")
            return {**self.public_status(record, evidence=evidence), "archived": historical}

    def recover_local(self, ident):
        """Recover an update or confirm the stopped runtime of an interrupted rollback."""
        if not DIGEST.fullmatch(ident):
            raise ValueError("Invalid maintenance ID")
        with self.locked():
            record = self.current()
            if record is None or record["request"]["id"] != ident:
                history = self.lookup(ident)
                if history is not None and history["state"] == "LOCAL_RECOVERY_REQUIRED":
                    status = self.public_status(history)
                    if status.get("recovery", {}).get("state") == "LOCAL_READY":
                        sync_dir(self.store)
                        return {**status, "archived": True}
            if (not record or record["request"]["id"] != ident
                    or record["state"] not in ("RUNNING", "LOCAL_RECOVERY_REQUIRED")
                    or FLAGS[0] not in record["flags"] or self.staged_outcome(record) is not None
                    or any(os.path.lexists(self.state / name) for name in FLAGS)):
                raise RuntimeError("Stopped maintenance recovery is unconfirmed")
            self.require_dispatch_slot()
            if self.kit != Path.home() / "project-os-v3" or self.kit.resolve(strict=True) != self.kit:
                raise RuntimeError("Recovery distribution is unverified")
            private_dir(self.kit / ".git")
            head, branch = self.checkout()
            bound = git(self.kit, "show-ref", "--verify", "--hash", "refs/project-os/installed-v1")
            req = record["request"]
            rollback = req["action"] == "rollback"
            if bound not in git(self.kit, "rev-list", "--first-parent",
                                "refs/project-os/integrated-main-v1").splitlines():
                raise RuntimeError("Recovery revision is unverified")
            if rollback:
                if (head != bound or head != req["expected_sha"]
                        or record["stage"] not in (*PRE_RESTORE_STAGES, "restoring", "starting")):
                    raise RuntimeError("Rollback recovery is unconfirmed")
            elif (head not in (bound, req["target_sha"])
                    or bound not in git(self.kit, "rev-list", "--first-parent", req["target_sha"]).splitlines()
                    or record["previous"]["sha"] not in git(self.kit, "rev-list", "--first-parent", bound).splitlines()):
                raise RuntimeError("Recovery revision is unverified")
            self.verify_launcher(bound)
            if record["state"] == "RUNNING":
                self.transition(record, "LOCAL_RECOVERY_REQUIRED", record["stage"],
                                {"step": "coordinator_recover", "code": "CHECK_FAILED", "exit_code": None})
            diagnostic = transition_evidence(self.store, record, "diagnostic", strict=True)
            if diagnostic is None or not recovery_diagnostic_matches(record, diagnostic):
                raise RuntimeError("Maintenance outcome unconfirmed")
            audit_paths = [self.state / "security-audit.jsonl", self.state / "oauth-audit.jsonl"]
            if rollback:
                audit_paths.append(self.store / ("oauth-" + ident + ".jsonl"))
            audit = {path: private_bytes(path, 4 * 1024 * 1024) if os.path.lexists(path) else None
                     for path in audit_paths}
            self.coordinator(head, "recover", "--maintenance-request", ident)
            if not rollback:
                self.reconcile_restored_distribution(record, head, branch, bound)
            self.verify_local_recovery(record, stopped=True)
            for path, before in audit.items():
                if (private_bytes(path, 4 * 1024 * 1024) if os.path.lexists(path) else None) != before:
                    raise RuntimeError("Audit changed during recovery")
            recovery = {"state": "LOCAL_READY", "diagnostic": None}
            if not self.write_evidence(record, "recovery", recovery):
                raise RuntimeError("Recovery evidence unconfirmed")
            self.archive_active(record)
            return {**self.public_status(record), "archived": True}

    def submit(self, action, expected, target, wheel, run_id, key, *, authorize, tui_after=None):
        req = request(action, expected, target, wheel, run_id, request_id(key))
        try:
            with self.locked():
                authorize()
                if not self.enabled():
                    raise PermissionError("DENIED")
                existing = self.lookup(req["id"])
                if existing:
                    if existing["request"] != req:
                        raise ValueError("REQUEST_KEY_CONFLICT")
                    return self.public_status(existing)
                old = self.current()
                if old and old["state"] not in TERMINAL:
                    raise RuntimeError("MAINTENANCE_BUSY_OR_UNCONFIRMED")
                if tui_after is not None:
                    predecessor = self.tui_predecessor(old)
                    if tui_after != (predecessor["request"]["id"] if predecessor else "none"):
                        raise RuntimeError("MAINTENANCE_OBSERVATION_CHANGED")
                previous = receipt(self.venv)
                if previous["sha"] != expected:
                    raise ValueError("INSTALLED_SHA_MISMATCH")
                self.require_dispatch_slot()
                if old:
                    self.archive_active(old)
                record = {"request": req, "previous": previous, "flags": [],
                          "updated_at": "", "state": "ACCEPTED", "stage": "accepted"}
                self.transition(record, "ACCEPTED", "accepted")
                try:
                    authorize()
                except PermissionError as exc:
                    self.transition(record, "BLOCKED", "accepted", failure("accepted", exc))
                    raise
                if not self.enabled():
                    diagnostic = {"step": "accepted", "code": "PERMISSION_DENIED", "exit_code": None}
                    self.transition(record, "BLOCKED", "accepted", diagnostic)
                    return self.public_status(record)
                # A lost reply or systemd timeout is not evidence that launch failed.
                # Leave ACCEPTED durable; runner or local reconciliation may resolve it.
                try:
                    self.launch(record)
                except DispatchRejected as exc:
                    self.transition(record, "BLOCKED", "accepted", failure("accepted", exc))
                except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
                    # Keep the original acceptance identity for manager evidence.
                    self.write_evidence(record, "diagnostic", failure("accepted", exc))
                return self.public_status(record)
        except DispatchSlotBusy:
            raise
        except PermissionError:
            raise PermissionError("DENIED") from None
        except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError):
            raise ValueError("MAINTENANCE_REQUEST_BLOCKED_OR_UNCONFIRMED") from None

    def update_info(self):
        """Read canonical main and reuse the existing maintenance evidence gate."""
        with diagnostic_step("admission"):
            current = receipt(self.venv)["sha"]
        config = None
        with diagnostic_step("github_main"):
            target = api("/git/ref/heads/main", config)["object"]["sha"]
            if not SHA.fullmatch(target):
                raise ValueError("Invalid main SHA")
        if current == target:
            return {"state": "current"}
        if not self.enabled():
            return {"state": "not_authorized"}
        with diagnostic_step("admission"):
            with self.locked(read_only=True):
                active = self.current()
                if active and active["state"] not in TERMINAL:
                    return {"state": "busy", "maintenance_state": active["state"]}
                predecessor = self.tui_predecessor(active)
        with diagnostic_step("github_run"):
            result = api("/actions/runs?head_sha=" + target + "&event=push&per_page=100", config)
            runs = result["workflow_runs"]
            if result["total_count"] != len(runs):
                raise ValueError("Incomplete CI evidence")
        candidates = [run for run in runs if run["workflow_id"] == WORKFLOW_ID
                      and run["head_sha"] == target and run["event"] == "push"]
        if len(candidates) != 1 or candidates[0]["status"] != "completed" or candidates[0]["conclusion"] != "success":
            return {"state": "ci_pending_or_unverified"}
        run = candidates[0]
        if type(run["id"]) is not int or run["id"] <= 0 or type(run["run_attempt"]) is not int or run["run_attempt"] < 1:
            raise ValueError("Invalid CI identity")
        prefix = f"maintenance-wheel-{run['run_attempt']}-"
        with diagnostic_step("wheel_evidence"):
            evidence = api("/actions/runs/" + str(run["id"]) + "/artifacts?per_page=100", config)
            matches = [artifact["name"][len(prefix):] for artifact in evidence["artifacts"]
                       if artifact["name"].startswith(prefix)]
            if evidence["total_count"] != len(evidence["artifacts"]) or len(matches) != 1:
                raise ValueError("Unconfirmed wheel evidence")
            after = predecessor["request"]["id"] if predecessor else "none"
            key = tui_update_key(current, target, matches[0], run["id"], after)
            req = request("update", current, target, matches[0], run["id"], request_id(key))
        approved_main(req, config)
        return {"state": "available", "expected_sha": current, "target_sha": target,
                "wheel_sha256": matches[0], "ci_run_id": run["id"],
                "request_id": req["id"], "after": after}

    def checkout(self):
        keys = git(self.kit, "config", "--local", "--name-only", "--list").splitlines()
        if (git(self.kit, "rev-parse", "--show-toplevel") != str(self.kit)
                or git(self.kit, "config", "--local", "--get-all", "remote.origin.url") != ORIGIN
                or any(key.startswith(("url.", "include.", "includeif.", "http.", "filter.")) for key in keys)
                or git(self.kit, "status", "--porcelain", "--untracked-files=normal")
                or any(os.path.lexists(self.kit / ".git" / name) for name in
                       ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply", "BISECT_LOG"))):
            raise ValueError("Checkout unavailable")
        branch = git(self.kit, "rev-parse", "--abbrev-ref", "HEAD")
        if branch not in ("HEAD", "main"):
            raise ValueError("Unsupported maintenance branch")
        return git(self.kit, "rev-parse", "HEAD"), branch

    def bound_checkout(self, installed):
        """Authenticate the source checkout before loading a tracked helper."""
        if self.kit != Path.home() / "project-os-v3" or self.kit.resolve(strict=True) != self.kit:
            raise PermissionError("Managed distribution required")
        for path in (self.kit, self.kit / ".git", self.kit / ".venv"):
            private_dir(path)
        if (private_bytes(self.kit / ".venv/.project-os-v3", 64) != b"project-os-v3 isolated environment\n"
                or os.path.lexists(self.kit / ".git/project-os-ui-pending")):
            raise PermissionError("Incomplete distribution")
        head, branch = self.checkout()
        if (git(self.kit, "show-ref", "--verify", "--hash", "refs/project-os/installed-v1") != head
                or head not in git(self.kit, "rev-list", "--first-parent",
                                   "refs/project-os/integrated-main-v1").splitlines()
                or any(not row.startswith("H ") for row in git(self.kit, "ls-files", "-v").splitlines())):
            raise PermissionError("Unverified distribution checkout")
        from runpy import run_path

        helper = self.kit / "tools/project_local.py"
        if helper.resolve(strict=True) != helper:
            raise PermissionError("Unverified distribution helper")
        git(self.kit, "ls-files", "--error-unmatch", "--", "tools/project_local.py")
        local = run_path(str(helper))
        if (local["managed_revision"](self.kit, clean=True) != head
                or installed["sha"] != head and not local["retained_rollback"](
                    self.kit, installed, head, self.root)):
            raise PermissionError("Unverified installed revision")
        return head, branch

    def verify_launcher(self, head):
        launcher = Path.home() / ".local/bin/project-os-v3"
        if launcher.resolve(strict=True) != launcher or launcher.lstat().st_mode & 0o7777 != 0o700:
            raise RuntimeError("Launcher publication incomplete")
        for parent in launcher.parents:
            info = parent.lstat()
            if (not stat.S_ISDIR(info.st_mode) or
                    (info.st_mode & 0o022 and not (info.st_uid == 0 and info.st_mode & stat.S_ISVTX))):
                raise PermissionError("Unsafe launcher directory")
        relative = "tools/launcher.py"
        entry = git(self.kit, "ls-tree", head, "--", relative)
        if not entry.startswith(("100644 blob ", "100755 blob ")) or not entry.endswith("\t" + relative):
            raise RuntimeError("Unverified launcher source")
        expected = command("/usr/bin/git", "-C", str(self.kit), "-c", "core.fsmonitor=false",
                           "show", head + ":" + relative)
        if private_bytes(launcher, 16384, allow_parent_read=True) != expected:
            raise RuntimeError("Launcher publication incomplete")

    def lifecycle(self, action, *, active_states=None):
        raw = command(str(self.python), "-I", "-m", "project_os_bridge.lifecycle",
                      "--root", str(self.root), action, timeout=160).decode().strip()
        if active_states is None:
            active_states = ("inactive",) if action == "stop" else ("active",)
        if raw not in {f"linked=True active={state} enabled=False pending_job=False" for state in active_states}:
            raise RuntimeError("Unexpected lifecycle state")

    def coordinator(self, head, action, *args):
        relative = "local-bridge/scripts/upgrade.py"
        script = self.kit / relative
        source = command("/usr/bin/git", "-C", str(self.kit), "-c", "core.fsmonitor=false",
                         "show", head + ":" + relative)
        if script.resolve(strict=True) != script or script.read_bytes() != source:
            raise PermissionError("Unverified coordinator source")
        command("/usr/bin/python3", "-I", "-B", str(script), action, head, "--root", str(self.root),
                "--bound-python", str(self.python), *args, timeout=1800, coordinator=True)

    def rollback_tx(self):
        return read_json(self.venv.parent / ".venv-install.rollback/transaction.json")

    def idle_jobs(self, *, check_schema=False):
        # Early read-only check to avoid a predictable service outage. The
        # existing coordinator repeats the authoritative check after stop.
        db = self.state / "jobs.sqlite3"
        info = db.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_nlink != 1 or info.st_mode & 0o077 or info.st_size > 128 * 1024 * 1024):
            raise PermissionError("Unsafe jobs database")
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=1)) as conn:
            conn.execute("PRAGMA query_only=ON")
            conn.execute("BEGIN")
            if check_schema:
                if __package__:
                    from .core import verify_jobs_schema
                else:
                    verify_jobs_schema = run_path(str(Path(__file__).with_name("core.py")))["verify_jobs_schema"]
                verify_jobs_schema(conn)
            if conn.execute("SELECT 1 FROM jobs WHERE state IN ('QUEUED','RUNNING') "
                            "OR cleanup='unconfirmed' LIMIT 1").fetchone():
                raise RuntimeError("Pending local process or unconfirmed cleanup")

    def preflight(self, record):
        req = record["request"]
        with diagnostic_step("admission"):
            if not self.enabled() or receipt(self.venv) != record["previous"]:
                raise PermissionError("Maintenance admission changed")
        with diagnostic_step("install_guard"):
            require_no_installation(self.python)
        with diagnostic_step("lifecycle"):
            if any(os.path.lexists(path / ".git") for path in (self.root, *self.root.parents)):
                raise DiagnosticFailure({"step": "lifecycle", "code": "INSTANCE_INSIDE_GIT", "exit_code": None})
        with diagnostic_step("checkout"):
            head, branch = self.bound_checkout(record["previous"])
        with diagnostic_step("lifecycle"):
            # Only the exact running, linked, disabled instance.
            self.lifecycle("status")
        with diagnostic_step("idle_jobs"):
            self.idle_jobs(check_schema=True)
        with diagnostic_step("runtime_profile"):
            profile = read_json(self.root / "service/runtime.json", 65536)
            if set(profile) != {"tunnel", "tunnel_id"}:
                raise ValueError("Unexpected service configuration")
        target = req["target_sha"]
        if req["action"] == "update":
            approved_main(req)
            with diagnostic_step("git_fetch"):
                git(self.kit, "fetch", "--no-tags", "--no-recurse-submodules", ORIGIN, "refs/heads/main")
                if git(self.kit, "rev-parse", "FETCH_HEAD") != target:
                    raise ValueError("Main moved")
            with diagnostic_step("git_ancestry"):
                from runpy import run_path
                coordinator = run_path(str(self.kit / "local-bridge/scripts/upgrade.py"))
                coordinator["require_production_revision"](self.kit, target)
                git(self.kit, "merge-base", "--is-ancestor", head, target)
                if head != req["expected_sha"]:
                    git(self.kit, "merge-base", "--is-ancestor", req["expected_sha"], target)
                self.verify_launcher(head)
                if git(self.kit, "ls-tree", head, "--", "tools/launcher.py") != git(
                        self.kit, "ls-tree", target, "--", "tools/launcher.py"):
                    raise RuntimeError("Launcher requires explicit maintenance")
        else:
            # Do not fetch or choose an arbitrary historical revision. The
            # existing transaction identifies the only eligible predecessor.
            with diagnostic_step("rollback_identity"):
                tx = self.rollback_tx()
                if (head != req["expected_sha"] or tx["sha"] != head or tx["phase"] != "installed"
                        or tx["root"] != str(self.root) or tx["wheel"] != record["previous"]["wheel_sha256"]
                        or tx["prior"]["reviewed"] != {"sha": target, "wheel_sha256": req["wheel_sha256"]}):
                    raise ValueError("Rollback identity mismatch")
                # A rollback that removes the remote maintenance API needs local
                # recovery instead; don't strand the operator without status.
                git(self.kit, "cat-file", "-e", target + ":local-bridge/src/project_os_bridge/maintenance.py")
                # Exact clean reviewed checkout, same coordinator as the
                # stopped-unit restore. Reject incompatibility before quiescing.
                self.verify_launcher(head)
                from runpy import run_path
                guard = run_path(str(self.kit / "local-bridge/scripts/upgrade.py"))
                guard["require_production_revision"](self.kit, target)
        with diagnostic_step("opt_ins"):
            flags = [name for name in FLAGS if os.path.lexists(self.state / name)]
            for name in flags:
                if private_bytes(self.state / name, 0) != b"":
                    raise ValueError("Invalid opt-in")
            if FLAGS[0] not in flags or not self.enabled() or self.checkout() != (head, branch):
                raise PermissionError("Maintenance admission changed")
        return head, branch, flags

    def archive_oauth(self, ident):
        path = self.state / "oauth-audit.jsonl"
        if not os.path.lexists(path):
            return
        raw = private_bytes(path, 4 * 1024 * 1024)
        for line in raw.splitlines():
            entry = json.loads(line, object_pairs_hook=unique)
            if (set(entry) != {"at", "event", "status", "auth_outcome"}
                    or entry["event"] != "mcp_http" or type(entry["status"]) is not int
                    or not 200 <= entry["status"] <= 599
                    or not isinstance(entry["auth_outcome"], str)
                    or not re.fullmatch(r"(?:TOKEN_[A-Z_]{1,64}|JWKS_UNAVAILABLE)", entry["auth_outcome"])
                    or datetime.fromisoformat(entry["at"]).utcoffset() is None):
                raise ValueError("Invalid OAuth audit")
        archive = self.store / ("oauth-" + ident + ".jsonl")
        if os.path.lexists(archive):
            raise RuntimeError("OAuth archive exists")
        path.rename(archive)
        sync_dir(self.state)
        sync_dir(self.store)
        if hashlib.sha256(private_bytes(archive, 4 * 1024 * 1024)).digest() != hashlib.sha256(raw).digest():
            raise RuntimeError("OAuth archive mismatch")

    def readiness(self):
        cfg = read_json(self.root / "oauth.json", 16384)
        ca = self.root / "service/ca.pem"
        private_bytes(ca, 65536)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.load_verify_locations(cafile=str(ca))
        deadline = time.monotonic() + 35
        while time.monotonic() < deadline:
            conn = http.client.HTTPSConnection("127.0.0.1", 8765, timeout=2, context=context)
            try:
                conn.request("GET", "/.well-known/oauth-protected-resource/mcp")
                response = conn.getresponse()
                body = response.read(16385)
                if response.status == 200 and len(body) <= 16384:
                    data = json.loads(body)
                    if data.get("resource") == cfg["resource"] and data.get("authorization_servers") == [cfg["issuer"]]:
                        conn.close()
                        conn = http.client.HTTPSConnection("127.0.0.1", 8765, timeout=2, context=context)
                        conn.request("POST", "/mcp", body=b"{}", headers={"Content-Type": "application/json"})
                        if conn.getresponse().status == 401:
                            self.lifecycle("status")
                            return
            except (OSError, ValueError, http.client.HTTPException):
                pass
            finally:
                conn.close()
            time.sleep(0.25)
        raise RuntimeError("Local readiness unconfirmed")

    def verify_local_recovery(self, record, *, stopped=False):
        req = record["request"]
        target = req["target_sha"]
        rollback = req["action"] == "rollback"
        allowed = (record["previous"],)
        if rollback and record["stage"] not in PRE_RESTORE_STAGES:
            allowed = ({"sha": target, "wheel_sha256": req["wheel_sha256"]},)
            if record["stage"] == "restoring":
                allowed += (record["previous"],)

        def verify_installation(allowed_receipts):
            require_no_installation(self.python)
            require_no_local_recovery(self.root)
            installed = receipt(self.venv)
            if installed not in allowed_receipts:
                raise RuntimeError("Recovery receipt changed")
            head, _ = self.bound_checkout(installed)
            self.verify_launcher(head)
            if rollback:
                if head != req["expected_sha"]:
                    raise RuntimeError("Rollback recovery checkout changed")
            elif head != target:
                git(self.kit, "merge-base", "--is-ancestor", head, target)
            return installed

        private_dir(self.state)
        installed = verify_installation(allowed)
        stamps = {}
        for name in (FLAG, *record["flags"]):
            path = self.state / name
            if os.path.lexists(path):
                stamps[name] = marker_stamp(path, b"")
        if stopped or rollback:
            self.lifecycle("status", active_states=("inactive",))
            if any(os.path.lexists(self.state / name) for name in FLAGS):
                raise RuntimeError("Recovered access is not withdrawn")
        elif FLAGS[0] in stamps:
            self.readiness()
        else:
            # A later local withdrawal can already have stopped the exact
            # restored service. Verify its binding without restoring access.
            self.lifecycle("status", active_states=("active", "inactive"))
        verify_installation((installed,))
        for name, stamp in stamps.items():
            marker_stamp(self.state / name, b"", stamp=stamp)

    def check_opt_ins(self, stamps, suspended, token):
        private_dir(self.state)
        for name, stamp in stamps.items():
            marker_stamp(self.state / name, token if name in suspended else b"", stamp=stamp)

    def resume_opt_ins(self, record, stamps, token):
        suspended = set(record["flags"])
        try:
            # Keep authentication suspended until every other opt-in is verified.
            for name in reversed(record["flags"]):
                self.check_opt_ins(stamps, suspended, token)
                stamps[name] = marker_stamp(self.state / name, token, stamp=stamps[name], replacement=b"")
                suspended.remove(name)
            self.check_opt_ins(stamps, suspended, token)
        except Exception:
            if FLAGS[0] not in suspended:
                try:
                    marker_stamp(self.state / FLAGS[0], b"", stamp=stamps[FLAGS[0]], replacement=token)
                except (OSError, ValueError):
                    LOG.warning("maintenance_admission outcome=UNCONFIRMED")
            raise

    @contextmanager
    def suspended_start(self, record, stamps, token):
        # Local stop first revokes admission, then serializes with this start.
        with self.locked():
            self.check_opt_ins(stamps, set(record["flags"]), token)
            yield

    def reconcile_restored_distribution(self, record, head, branch, previous_head):
        """Align the checkout with the already verified, stable installed ref."""
        if self.kit != Path.home() / "project-os-v3" or self.kit.resolve(strict=True) != self.kit:
            raise PermissionError("Managed distribution required")
        private_dir(self.kit / ".git")
        fd = os.open(self.kit / ".git", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            target = record["request"]["target_sha"]
            if (self.checkout() != (head, branch)
                    or head not in (target, previous_head)
                    or receipt(self.venv) != record["previous"]
                    or any(not row.startswith("H ") for row in git(self.kit, "ls-files", "-v").splitlines())
                    or os.path.lexists(self.kit / ".git/project-os-ui-pending")):
                raise RuntimeError("Restored distribution changed")
            bound = git(self.kit, "show-ref", "--verify", "--hash", "refs/project-os/installed-v1")
            integrated = git(self.kit, "rev-list", "--first-parent", "refs/project-os/integrated-main-v1").splitlines()
            if bound not in integrated or bound not in (previous_head, target):
                raise RuntimeError("Unexpected distribution binding")
            self.verify_launcher(bound)
            if bound != head:
                if head != target or bound not in git(self.kit, "rev-list", "--first-parent", target).splitlines():
                    raise RuntimeError("Prior distribution unverified")
                if branch == "main":
                    git(self.kit, "checkout", "--no-overwrite-ignore", "-B", "main", bound)
                else:
                    git(self.kit, "checkout", "--detach", "--no-overwrite-ignore", bound)
            if self.bound_checkout(record["previous"]) != (bound, branch):
                raise RuntimeError("Restored distribution unverified")
            return bound
        finally:
            os.close(fd)

    def recover_failed_update(self, record, head, branch, stamps, token, *, previous_head):
        req = record["request"]
        suspended = set(record["flags"])
        start_attempted = False
        try:
            with diagnostic_step("recovery_opt_ins"):
                self.check_opt_ins(stamps, suspended, token)
            with diagnostic_step("recovery_release"):
                self.coordinator(head, "recover-release", "--maintenance-request", req["id"])
                require_no_installation(self.python)
                if self.checkout() != (head, branch) or receipt(self.venv) != record["previous"]:
                    raise RuntimeError("Restore changed after release")
                head = self.reconcile_restored_distribution(record, head, branch, previous_head)
            with diagnostic_step("recovery_opt_ins"):
                self.check_opt_ins(stamps, suspended, token)
            with diagnostic_step("recovery_start"):
                with self.suspended_start(record, stamps, token):
                    start_attempted = True
                    self.lifecycle("start")
            with diagnostic_step("recovery_readiness"):
                self.readiness()
                if (receipt(self.venv) != record["previous"]
                        or self.bound_checkout(record["previous"]) != (head, branch)):
                    raise RuntimeError("Restored binding changed")
                self.verify_launcher(head)
            with diagnostic_step("recovery_opt_ins"):
                self.resume_opt_ins(record, stamps, token)
        except DiagnosticFailure as exc:
            if start_attempted:
                try:
                    with diagnostic_step("recovery_stop"):
                        self.lifecycle("stop")
                except DiagnosticFailure:
                    pass  # preserve the earlier failure and deny authenticated admission
            return {"state": "UNCONFIRMED", "diagnostic": exc.diagnostic}
        return {"state": "LOCAL_READY", "diagnostic": None}

    def notify_result(self, record):
        try:
            if self.notification_sender is not None:
                self.notification_sender(self.state, record)
        except Exception:
            LOG.debug("maintenance_notification outcome=UNCONFIRMED")

    def run(self, ident):
        try:
            return self.run_request(ident)
        finally:
            # The persisted outcome, not an exception or an in-memory record,
            # controls notification, including recovery failures after persistence.
            if self.notification_sender is not None:
                try:
                    with self.locked():
                        record = self.lookup(ident)
                    if record is not None:
                        self.notify_result(record)
                except Exception:
                    LOG.debug("maintenance_notification outcome=UNCONFIRMED")

    def run_request(self, ident):
        # The lock is held only while recording state. ACCEPTED/RUNNING and
        # the fixed systemd service serialize requests through the outage.
        record = None
        mutated = False
        start_attempted = False
        try:
            with self.locked():
                pending = self.current()
                if (not pending or pending["request"]["id"] != ident or pending["state"] != "ACCEPTED"
                        or self.staged_outcome(pending) is not None):
                    raise ValueError("Maintenance request not pending")
                record = pending
                self.transition(record, "RUNNING", "preflight")
            req = record["request"]
            request_arg = ("--maintenance-request", ident)
            token = ("maintenance:" + ident + "\n").encode("ascii")
            head, branch, flags = self.preflight(record)
            previous_head = head
            if req["action"] == "update":
                with diagnostic_step("git_fetch"):
                    remote = git(self.kit, "ls-remote", "--exit-code", ORIGIN, "refs/heads/main")
                    if remote != f'{req["target_sha"]}\trefs/heads/main':
                        raise ValueError("Main moved")
            with diagnostic_step("final_admission"):
                self.idle_jobs()
                if not self.enabled() or receipt(self.venv) != record["previous"]:
                    raise PermissionError("Maintenance admission changed")
                stamps = {name: marker_stamp(self.state / name, b"") for name in (FLAG, *flags)}
                self.check_opt_ins(stamps, set(), token)
            with self.locked():
                self.transition(record, "RUNNING", "quiescing", flags=flags)
            mutated = True
            for name in record["flags"]:
                # Global first; no new authenticated admissions during stop.
                stamps[name] = marker_stamp(self.state / name, b"", stamp=stamps[name], replacement=token)
            self.check_opt_ins(stamps, set(record["flags"]), token)
            self.lifecycle("stop")
            with self.locked():
                self.transition(record, "RUNNING", "stopped")
            if self.checkout() != (head, branch):
                raise RuntimeError("Checkout changed")
            # After quiescence the local coordinator must still verify locks,
            # stopped unit, all-principal jobs and the persistent fence.
            if req["action"] == "update":
                target = req["target_sha"]
                if branch == "main":
                    git(self.kit, "merge", "--ff-only", "--no-overwrite-ignore", target)
                else:
                    git(self.kit, "checkout", "--detach", "--no-overwrite-ignore", target)
                if self.checkout() != (target, branch):
                    raise RuntimeError("Unexpected updated checkout")
                head = target
            self.coordinator(head, "fence", *request_arg)
            with self.locked():
                self.transition(record, "RUNNING", "fenced")
            if req["action"] == "update":
                with self.locked():
                    self.transition(record, "RUNNING", "installing")
                self.coordinator(head, "upgrade", *request_arg, "--expected-wheel", req["wheel_sha256"],
                                 "--previous-sha", record["previous"]["sha"],
                                 "--previous-wheel", record["previous"]["wheel_sha256"])
            else:
                with self.locked():
                    self.transition(record, "RUNNING", "restoring")
                # Preserve active audit bytes before invoking the existing restore.
                primary = self.state / "security-audit.jsonl"
                before = private_bytes(primary, 4 * 1024 * 1024) if primary.exists() else None
                self.archive_oauth(ident)
                self.coordinator(head, "restore", *request_arg)
                if (private_bytes(primary, 4 * 1024 * 1024) if primary.exists() else None) != before:
                    raise RuntimeError("Primary audit changed during restore")
            if receipt(self.venv) != {"sha": req["target_sha"], "wheel_sha256": req["wheel_sha256"]}:
                raise RuntimeError("Installation receipt mismatch")
            self.coordinator(head, "release", *request_arg)
            with self.locked():
                self.transition(record, "RUNNING", "starting")
            with self.suspended_start(record, stamps, token):
                start_attempted = True
                self.lifecycle("start")
            self.readiness()
            self.resume_opt_ins(record, stamps, token)
        except TransitionUnconfirmed:
            raise
        except Exception as exc:
            if record is None:
                raise
            if start_attempted and not os.path.lexists(self.state / FLAGS[0]):
                try:
                    self.lifecycle("stop")
                except (OSError, RuntimeError, subprocess.SubprocessError):
                    LOG.warning("maintenance_stop outcome=UNCONFIRMED")
            diagnostic = failure(record["stage"], exc)
            LOG.warning("maintenance_failure step=%s code=%s exit_code=%s",
                        diagnostic["step"], diagnostic["code"], diagnostic["exit_code"])
            with self.locked():
                self.transition(record, "LOCAL_RECOVERY_REQUIRED" if mutated else "BLOCKED", record["stage"], diagnostic)
            if (record["request"]["action"] == "update" and record["stage"] == "installing"
                    and isinstance(exc, DiagnosticFailure)):
                recovery = None
                if exc.rollback == "restored":
                    recovery = self.recover_failed_update(record, head, branch, stamps, token,
                                                          previous_head=previous_head)
                elif exc.rollback == "restore_unconfirmed":
                    recovery = {"state": "UNCONFIRMED", "diagnostic": {
                        "step": "coordinator_restore", "code": "CHECK_FAILED", "exit_code": None}}
                if recovery is not None:
                    with self.locked():
                        if self.current() != record:
                            raise RuntimeError("Maintenance record changed during recovery")
                        persisted = self.write_evidence(record, "recovery", recovery)
                        if (persisted and recovery["state"] == "LOCAL_READY"
                                and self.public_status(record).get("diagnostic") == diagnostic):
                            try:
                                self.archive_active(record)
                            except (OSError, RuntimeError, ValueError):
                                LOG.warning("maintenance_history outcome=UNCONFIRMED")
            return False
        # A persistence failure here leaves the last state or the staged
        # success for reconciliation. It is not an installation failure.
        with self.locked():
            self.transition(record, "SUCCEEDED", "complete")
        return True


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", nargs=3, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        if os.getuid() == 0 or sys.prefix != sys.base_prefix or sys.version_info[:2] != (3, 12):
            raise PermissionError("Unprivileged host Python required")
        root, kit, ident = args.run
        if not DIGEST.fullmatch(ident) or not all(PATH.fullmatch(p) for p in (root, kit)):
            raise ValueError("Invalid local runner identity")
        service = Maintenance(Path(root), Path(kit))
        # Capture the reviewed stdlib sender and private-file helpers before the
        # coordinator moves the old runtime. Never depend on the target venv.
        try:
            from runpy import run_path
            service.notification_sender = run_path(str(Path(__file__).with_name("resend.py")),
                init_globals={"read_json": read_json, "save": save, "private_dir": private_dir,
                              "maintenance_records": maintenance_records,
                              "transition_evidence": transition_evidence})["notify_maintenance"]
        except Exception:
            LOG.debug("maintenance_notification outcome=UNAVAILABLE")
        if not service.run(ident):
            raise SystemExit(1)
    except Exception:
        raise SystemExit("MAINTENANCE_BLOCKED_OR_UNCONFIRMED") from None


if __name__ == "__main__":
    main()
