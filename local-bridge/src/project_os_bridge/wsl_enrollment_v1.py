"""Reviewed operation: converge one operator-selected WSL project enrollment.

This module is a registered handler. The caller selects an approved project
alias and the exact operation digest. Destinations and values are local only.
"""
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import tempfile

from .core import Policy, now
from .github import GitHubReadError, GitHubReader
from .github_operational import CONFIG_DIR, FLAG, MAX_BINDING, read_project_binding, registry_entries
from .infisical import ENROLL, ENROLLMENT, MAX_BINDINGS, PROJECT_ENROLLMENT, READ, InfisicalError
from .lifecycle import exclusive_lifecycle
from .maintenance import command, private_bytes, sync_dir, unique
from .maintenance_guard import require_no_installation
from .methodology import checkout
from .notifications import NotificationSender, config, receipt_key, scope_start, validate_config
from .project_enrollment import next_runtime
from .remote_wsl import fingerprint, protected_targets, sha256
from .workspace_profiles import CODEX_PROFILE, PROFILES, execution_route
from .workos_auth import private_file

SOURCE_SHA256 = sha256(Path(__file__).read_bytes())
OFFICIAL_GIT = Path("/usr/bin/git")
BEGINNING = "0001-01-01T00:00:00+00:00"


class EnrollmentBlocked(ValueError):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def raw_config(path, limit, *, missing=False):
    try:
        raw = private_bytes(path, limit)
    except FileNotFoundError:
        if missing and not os.path.lexists(path):
            return None, {}
        raise
    data = json.loads(raw, object_pairs_hook=unique)
    if not isinstance(data, dict):
        raise ValueError("Invalid existing configuration")
    return raw, data


def replace_config(path, original, data, limit, check, mark):
    payload = (json.dumps(data, indent=2) + "\n").encode()
    if len(payload) > limit:
        raise EnrollmentBlocked("CONFIG_CAPACITY")
    mode = 0o600 if original is None else stat.S_IMODE(private_file(path).st_mode)
    fd, tmp = tempfile.mkstemp(prefix=".enrollment-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            os.fchmod(stream.fileno(), mode)
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        check()
        if raw_config(path, limit, missing=True)[0] != original:
            raise EnrollmentBlocked("CONFIG_CHANGED")
        mark("pending")
        if original is None:
            os.link(tmp, path, follow_symlinks=False)
            os.unlink(tmp)
        else:
            os.replace(tmp, path)
        sync_dir(path.parent)
        if private_bytes(path, limit) != payload:
            raise EnrollmentBlocked("CONFIG_CHANGED")
        mark("verified")
    finally:
        if os.path.lexists(tmp):
            os.unlink(tmp)


def git_status():
    try:
        st = OFFICIAL_GIT.lstat()
        if not stat.S_ISREG(st.st_mode) or st.st_uid != 0 or st.st_mode & 0o022:
            return {"installed": True, "verified": False}
        raw = command(str(OFFICIAL_GIT), "--version", timeout=3)
        match = re.fullmatch(rb"git version ([0-9]{1,4}(?:\.[0-9]{1,4}){1,3})\n?", raw)
        if match is not None:
            return {"installed": True, "verified": True, "version": match[1].decode("ascii")}
    except FileNotFoundError:
        return {"installed": False, "verified": False}
    except (OSError, ValueError, RuntimeError):
        pass
    return {"installed": True, "verified": False}


def repository(admin, actor, project, plan, check, *, preparing=False):
    entry = plan["entry"]
    path = Path(entry["config"])
    binding = (project, entry["repository"], entry["repository_id"])
    result = {"registered": registry_entries(admin.policy.runtime).get(project) == entry,
              "identity_verified": False,
              "github": {"installed": shutil.which("gh", path="/usr/bin:/bin") is not None,
                         "authorized": False, "verified": False,
                         "authenticated": "unverified"}}
    try:
        check()
        if read_project_binding(path) != binding:
            return result
        checkout(path.parent.parent, binding[1])
        result["identity_verified"] = True
        if not result["registered"] and not preparing:
            return result

        def reader_check():
            check()
            if private_bytes(admin.policy.root / FLAG, 0) != b"":
                raise PermissionError("DENIED")

        reader_check()
        result["github"]["authorized"] = True
        reader = GitHubReader(Policy([(actor, "github_read", project)]), {project: binding[1]},
                              admin.policy.root.parent / CONFIG_DIR, repository_ids={project: binding[2]})
        reader._verify_identity(actor, project, reader_check)
        result["github"].update(verified=True, authenticated="verified_for_repository")
    except PermissionError:
        check()
        result["github"]["authorized"] = False
    except (OSError, ValueError, GitHubReadError):
        check()
    return result


def profiles(admin, actor, project, plan):
    from .workspace_jobs import SUPERVISED_EXECUTION

    policy = admin.policy
    live = policy.current().get(project, frozenset())
    requested = set(plan["grants_after"])
    bound_profiles = set()
    try:
        execution_unchanged = (policy.backend is not None and
            private_bytes(policy.root / SUPERVISED_EXECUTION, 65536) == policy.execution_binding)
    except (OSError, ValueError):
        execution_unchanged = False
    if execution_unchanged:
        for profile in (*PROFILES, CODEX_PROFILE):
            if profile in requested and execution_route(profile, project) in policy.backend.routes:
                bound_profiles.add(profile)
    effective = []
    for op in sorted(live & policy.initial.get(project, frozenset())):
        try:
            policy.require(actor, op, project)
        except PermissionError:
            continue
        effective.append(op)
    return {"effective_grants": effective, "selected_grants": sorted(requested),
            "bound_profiles": sorted(bound_profiles), "selected_profiles": sorted(requested & {*PROFILES, CODEX_PROFILE})}


def resend_scope(root, recipient, project):
    try:
        cfg = config(root)
    except (OSError, ValueError, TypeError):
        return None, {"configured": False, "scope": "unavailable"}
    if recipient not in cfg["recipients"]:
        return cfg, {"configured": True, "scope": "recipient_not_preconfigured"}
    scope = "configured" if scope_start(cfg, recipient, project) is not None else "absent"
    return cfg, {"configured": True, "scope": scope}


def receipt_status(jobs, actor, project, job_id, cfg, recipient, check):
    from .workspace_jobs import require_workspace_job

    try:
        request = require_workspace_job(jobs, actor, job_id, allow_execute=True)
    except PermissionError:
        request = jobs.policy.admin.access_job(jobs, actor, job_id)
    if request["project"] != project:
        raise PermissionError("DENIED")
    sender = NotificationSender(jobs, actor, lambda: True)
    items = list(sender.events(BEGINNING, job_id=job_id))
    check()
    statuses = []
    with jobs.transaction() as conn:
        table = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='notification_receipts'").fetchone()
        start = scope_start(cfg, recipient, project) if cfg is not None else None
        for item in items:
            row = (conn.execute("SELECT state,ambiguous FROM notification_receipts WHERE key=?",
                                (receipt_key(item["identity"], recipient),)).fetchone()
                   if table is not None else None)
            if row is None:
                state = "pending" if start is not None and item["at"] >= start else "absent"
            else:
                state = {"ACCEPTED": "accepted", "FAILED": "failed", "UNCERTAIN": "uncertain"}.get(row["state"])
                if state is None:
                    state = "uncertain" if row["ambiguous"] or row["state"] == "SENDING" else "pending"
            kind = {"sign": "signing", "delivery": "delivery"}.get(
                item["identity"].split("/", 1)[0], item["operation"])
            statuses.append({"kind": kind, "event_state": item["state"],
                             "at": item["at"], "receipt": state})
    return {"job_id": job_id, "events": statuses, "inbox_receipt": "not_observed"}


def infisical_status(admin, actor, project, check):
    bindings = admin.policy.infisical
    if bindings is None:
        return {"configured": False, "verified": False, "reason": "INFISICAL_CONFIG_UNAVAILABLE"}
    data = bindings.read()
    result = {"configured": project in data, "verified": False,
              "policy_configured": bool(data.get(PROJECT_ENROLLMENT, {}).get(project, data.get(ENROLLMENT)))}
    if result["configured"]:
        def reader_check():
            check()
            admin.policy.require(actor, READ, project)

        try:
            bindings.inspect(project, reader_check, names=False)
            result["verified"] = True
        except PermissionError:
            check()
            result["reason"] = "INFISICAL_READ_DENIED"
        except InfisicalError as exc:
            result["reason"] = exc.code
    return result


def observe(admin, jobs, actor, project, plan, check, *, job_id=None):
    check()
    result = {"project": project, "git": git_status(),
              "repository": repository(admin, actor, project, plan, check),
              "workspace": profiles(admin, actor, project, plan)}
    if "infisical" in plan:
        try:
            result["infisical"] = infisical_status(admin, actor, project, check)
        except (OSError, ValueError, TypeError):
            result["infisical"] = {"configured": "unavailable", "verified": False}
    if "resend_recipient" in plan:
        recipient = plan["resend_recipient"]
        cfg, result["resend"] = resend_scope(admin.policy.root, recipient, project)
        if job_id is not None:
            if result["resend"]["scope"] != "configured":
                raise PermissionError("DENIED")
            result["resend"]["job"] = receipt_status(jobs, actor, project, job_id, cfg, recipient, check)
            # A concurrent recipient/scope revocation must not disclose its receipts.
            if resend_scope(admin.policy.root, recipient, project)[0] != cfg:
                raise PermissionError("DENIED")
    elif job_id is not None:
        raise PermissionError("DENIED")
    return result


def recipient_scope(cfg, recipient, project):
    return {"recipient_configured": recipient in cfg["recipients"],
            "cutoff": cfg.get("scope_since", {}).get(recipient, {}).get(project),
            "effective_since": scope_start(cfg, recipient, project)}


def local_targets(admin, project, plan, *, required=None):
    from .workspace_jobs import SUPERVISED_GRANTS

    policy = admin.policy
    result = {}

    def read(names, observe):
        try:
            result.update(zip(names, observe()))
        except (OSError, ValueError, KeyError, AttributeError, TypeError, InfisicalError):
            if required is None or required.intersection(names):
                raise

    def grants():
        ops = raw_config(policy.root / SUPERVISED_GRANTS, 65536)[1].get(project, [])
        if not isinstance(ops, list) or not all(isinstance(op, str) for op in ops):
            raise ValueError("INVALID_REMOTE_WSL_GRANTS")
        return (sorted(ops),)

    def infisical():
        if policy.infisical is None:
            raise EnrollmentBlocked("INFISICAL_CONFIG_UNAVAILABLE")
        data = policy.infisical.read()
        scoped = data.get(PROJECT_ENROLLMENT, {})
        enrollment = None
        if project in scoped:
            enrollment = {"scope": "project", "policy": scoped[project]}
        elif ENROLLMENT in data:
            enrollment = {"scope": "global", "policy": data[ENROLLMENT]}
        return data.get(project), enrollment

    def resend():
        raw, cfg = raw_config(policy.root / "resend.json", 16384, missing=True)
        return (recipient_scope(validate_config(cfg), plan["resend_recipient"], project)
                if raw is not None else None,)

    read(("registry",), lambda: (registry_entries(policy.runtime).get(project),))
    read(("grants",), grants)
    if "infisical" in plan:
        read(("infisical_binding", "infisical_policy"), infisical)
    if "resend_recipient" in plan:
        read(("resend_scope",), resend)
    return result


def register(admin, project, plan, check, record, *, previously_present):
    path = admin.policy.runtime
    original, data = raw_config(path, MAX_BINDING)
    entry = plan["entry"]
    if registry_entries(path).get(project) == entry:
        return "present"
    if not plan["register"] or previously_present:
        raise EnrollmentBlocked("OPERATOR_REGISTRATION_REQUIRED")
    updated, migrated = next_runtime(data, config=entry["config"],
                                     binding=(project, entry["repository"], entry["repository_id"]))
    if migrated:
        raise EnrollmentBlocked("OPERATOR_REGISTRY_MIGRATION_REQUIRED")
    replace_config(path, original, updated, MAX_BINDING, check,
                   lambda state: record("registry", entry, state))
    return "applied"


def apply_grants(admin, project, plan, check, record, guard):
    from .workspace_jobs import SUPERVISED_GRANTS

    path = admin.policy.root / SUPERVISED_GRANTS
    original, data = raw_config(path, 65536)
    guard("grants", sorted(data.get(project, [])))
    current = set(data.get(project, []))
    before, after = set(plan["grants_before"]), set(plan["grants_after"])
    if current == after:
        return "present"
    if current != before or not admin.observed_grants.get(project, frozenset()) <= current:
        raise EnrollmentBlocked("GRANTS_CHANGED")
    data[project] = sorted(after)
    replace_config(path, original, data, 65536, check,
                   lambda state: record("grants", sorted(after), state))
    return "applied"


def enroll_infisical(admin, actor, project, template, check, record):
    bindings = admin.policy.infisical
    if bindings is None:
        raise EnrollmentBlocked("INFISICAL_CONFIG_UNAVAILABLE")

    def enroll_check():
        check()
        admin.policy.require(actor, ENROLL, project)

    enroll_check()
    existing = bindings.read()
    if project not in existing:
        with bindings.write_lock:
            original, data = raw_config(bindings.path, MAX_BINDINGS, missing=bindings.allow_missing)
            scoped = data.get(PROJECT_ENROLLMENT, {})
            current = scoped.get(project, data.get(ENROLLMENT))
            if current is None:
                if template is None:
                    raise EnrollmentBlocked("INFISICAL_POLICY_OPERATOR_REQUIRED")
                if bindings.project_enrollment.get(project) is not None or bindings.enrollment is not None:
                    raise EnrollmentBlocked("INFISICAL_POLICY_CHANGED")
                data[PROJECT_ENROLLMENT] = dict(scoped, **{project: template})
                expected = {"scope": "project", "policy": template}
                replace_config(bindings.path, original, data, MAX_BINDINGS, enroll_check,
                               lambda state: record("infisical_policy", expected, state))
                bindings.project_enrollment[project] = template
            elif template is not None and current != template:
                raise EnrollmentBlocked("INFISICAL_POLICY_CHANGED")
            elif template is not None and scoped.get(project) == template:
                bindings.project_enrollment[project] = template

    def scope(eligible, *, verify):
        return admin.policy.enrollment_scope(actor, project, eligible, verify=verify)

    try:
        bindings.enroll(project, enroll_check, scope=scope,
                        mark=lambda binding, state: record("infisical_binding", binding, state))
    except InfisicalError as exc:
        raise EnrollmentBlocked(exc.code) from None
    return "verified"


def apply_resend(admin, project, recipient, check, record, guard):
    path = admin.policy.root / "resend.json"
    try:
        original, data = raw_config(path, 16384)
        cfg = validate_config(data)
    except (OSError, ValueError, TypeError):
        raise EnrollmentBlocked("RESEND_CONFIG_OPERATOR_REQUIRED") from None
    guard("resend_scope", recipient_scope(cfg, recipient, project))
    targets = cfg["recipients"].get(recipient)
    if targets is None:
        raise EnrollmentBlocked("RESEND_RECIPIENT_OPERATOR_REQUIRED")
    if project in targets:
        return "present"
    if project in admin.observed_mail:
        raise EnrollmentBlocked("RESEND_SCOPE_REVOKED")
    if any(alias.casefold() == project.casefold() for alias in targets):
        raise EnrollmentBlocked("RESEND_ALIAS_CONFLICT")
    targets.append(project)
    cutoff = now()
    cfg.setdefault("scope_since", {}).setdefault(recipient, {})[project] = cutoff
    validate_config(cfg)
    scope = recipient_scope(cfg, recipient, project)
    replace_config(path, original, cfg, 16384, check,
                   lambda state: record("resend_scope", scope, state))
    return "applied"


def apply_enrollment(admin, actor, project, check, steps, record, journal, target):
    with exclusive_lifecycle():
        try:
            require_no_installation(Path(sys.executable))
        except RuntimeError:
            raise EnrollmentBlocked("INSTALLATION_RECONCILIATION_REQUIRED") from None
        check()
        plan = admin.require(actor, project, script=True)
        live = local_targets(admin, project, plan)

        def guard(name, value):
            if name in journal and journal[name]["digest"] != fingerprint([target, value]):
                raise EnrollmentBlocked("RECONCILED_TARGET_CHANGED")

        for name, value in live.items():
            guard(name, value)
        # Remember existing effects across worker restarts, even if a later
        # prerequisite blocks before we reach their individual steps.
        protected = protected_targets(live, target)
        for name in protected.keys() - journal.keys():
            record(name, live[name], "protected")
        journal = protected | journal
        if not git_status()["verified"]:
            raise EnrollmentBlocked("GIT_UNAVAILABLE_OPERATOR_REQUIRED")
        steps["git"] = "verified"
        observed = repository(admin, actor, project, plan, check, preparing=True)
        if not observed["identity_verified"] or not observed["github"]["verified"]:
            raise EnrollmentBlocked("REPOSITORY_OR_PROVIDER_UNVERIFIED")
        steps["repository"] = "verified"
        selected = profiles(admin, actor, project, plan)
        if selected["bound_profiles"] != selected["selected_profiles"]:
            raise EnrollmentBlocked("PROFILE_BINDING_OPERATOR_REQUIRED")
        steps["profiles"] = "verified"

        def repository_current():
            check()
            entry = plan["entry"]
            path = Path(entry["config"])
            if (private_bytes(admin.policy.root / FLAG, 0) != b""
                    or read_project_binding(path) != (project, entry["repository"], entry["repository_id"])):
                raise PermissionError("DENIED")

        steps["registry"] = register(admin, project, plan, repository_current, record,
                                     previously_present=observed["registered"])
        admin.registered.add(project)

        def registered():
            repository_current()
            if registry_entries(admin.policy.runtime).get(project) != plan["entry"]:
                raise PermissionError("DENIED")

        steps["grants"] = apply_grants(admin, project, plan, registered, record, guard)
        admin.observed_grants[project] = frozenset(plan["grants_after"])

        def current():
            registered()
            for op in plan["grants_after"]:
                admin.policy.require(actor, op, project)

        current()
        if "infisical" in plan:
            steps["infisical"] = enroll_infisical(admin, actor, project, plan["infisical"], current, record)
        if "resend_recipient" in plan:
            steps["resend"] = apply_resend(admin, project, plan["resend_recipient"], current, record, guard)
            admin.observed_mail.add(project)
        current()
