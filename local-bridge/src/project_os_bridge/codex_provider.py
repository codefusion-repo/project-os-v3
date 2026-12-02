"""Bounded Codex CLI provider on an explicitly enrolled existing checkout.

The app-server child is used only for the official capacity read. It is not a
service. Agent execution uses noninteractive codex exec and the existing Jobs
worker; raw provider output, account metadata and credentials are not persisted.
"""
import hashlib
import json
import os
import re
import selectors
import shutil
import subprocess
import sys
import tempfile
import time

from .github_context import SENSITIVE, _text
from .methodology import git, SHA

MODES = frozenset({"auto", "browser", "codex"})
PERMISSION_PROFILES = {"implement": "project-os-implement", "review": "project-os-review"}
CAPACITIES = frozenset({"available", "exhausted", "denied", "unknown", "unavailable"})
LIMIT_TYPES = frozenset({"rate_limit_reached", "workspace_owner_credits_depleted",
                         "workspace_member_credits_depleted", "workspace_owner_usage_limit_reached",
                         "workspace_member_usage_limit_reached"})
MAX_STREAM = 32 * 1024 * 1024
MAX_LINE = 2 * 1024 * 1024
MAX_DIAGNOSTIC = 4096


def valid_branch(branch):
    return (isinstance(branch, str)
            and re.fullmatch(r"work/[A-Za-z0-9][A-Za-z0-9._/-]{0,119}", branch) is not None
            and ".." not in branch and "//" not in branch and not branch.endswith("/")
            and all(not part.startswith(".") and not part.endswith((".", ".lock"))
                    for part in branch.split("/")))


def validate_task(task):
    if (not isinstance(task, dict) or not {"mode", "issue", "pr", "branch", "prompt"} <= set(task)
            or set(task) - {"mode", "issue", "pr", "branch", "prompt", "target_branch", "target_base_sha", "model", "reasoning_effort", "operation"}
            or task.get("operation", "implement") not in ("implement", "review")
            or (task.get("operation") == "review" and ("target_branch" in task or "target_base_sha" in task))
            or task["mode"] not in {"auto", "codex"}
            or type(task["issue"]) is not int or not 0 < task["issue"] <= 2147483647
            or (task["pr"] is not None and
                (type(task["pr"]) is not int or not 0 < task["pr"] <= 2147483647))
            or (not valid_branch(task["branch"])
                and not (task["branch"] == "main" and (task.get("operation") == "review" or valid_branch(task.get("target_branch")))))
            or ("target_branch" in task and not valid_branch(task["target_branch"]))
            or ("target_base_sha" in task and ("target_branch" not in task
                or task["target_branch"] == task["branch"]
                or not isinstance(task["target_base_sha"], str) or not SHA.fullmatch(task["target_base_sha"])))
            or any(not isinstance(task[k], str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", task[k]) for k in ("model", "reasoning_effort") if k in task)
            or not isinstance(task["prompt"], str) or not task["prompt"].strip()
            or len(task["prompt"].encode("utf-8")) > 16384
            or any(ord(c) < 32 and c not in "\n\t" for c in task["prompt"])
            or SENSITIVE.search(task["prompt"])):
        raise ValueError("INVALID_CODEX_TASK")
    return task


def select_executor(mode, capacity):
    if mode not in MODES or capacity not in CAPACITIES:
        raise ValueError("INVALID_CODEX_ROUTE")
    if mode == "browser":
        return "browser"
    if capacity == "available":
        return "codex"
    return "browser" if mode == "auto" else "blocked"


def capacity_from_response(result):
    """Only provider-owned structured fields; never parse message strings."""
    if not isinstance(result, dict):
        return "unknown"
    ordinary = result.get("ordinaryUsageAllowed")
    limits = result.get("rateLimits")
    reached = limits.get("rateLimitReachedType") if isinstance(limits, dict) else None
    if ordinary is True:
        return "available"
    if reached in LIMIT_TYPES:
        return "exhausted"
    return "denied" if ordinary is False else "unknown"


def checkout_state(root):
    head = git(root, "rev-parse", "--verify", "HEAD").decode("ascii").strip()
    branch = git(root, "rev-parse", "--abbrev-ref", "HEAD").decode("utf-8").strip()
    if not SHA.fullmatch(head):
        raise ValueError("CODEX_HEAD_UNAVAILABLE")
    status = git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all")
    diff = git(root, "diff", "--no-ext-diff", "--no-textconv", "--binary", "HEAD", "--")
    staged = git(root, "diff", "--cached", "--no-ext-diff", "--no-textconv", "--binary", "HEAD", "--")
    if len(status) > 1024 * 1024 or len(diff) > MAX_STREAM or len(staged) > MAX_STREAM:
        raise ValueError("CODEX_EVIDENCE_LIMIT")
    return {"head": head, "branch": branch, "dirty": bool(status),
            "status_sha256": hashlib.sha256(status).hexdigest(),
            "tracked_diff_sha256": hashlib.sha256(diff).hexdigest(),
            "staged_diff_sha256": hashlib.sha256(staged).hexdigest()}


def require_checkout(root, expected_sha, branch):
    state = checkout_state(root)
    if state["head"] != expected_sha or state["branch"] != branch:
        raise ValueError("CODEX_CHECKOUT_CHANGED")
    return state


def unchanged_clean_entry(before, after, task, expected_sha):
    """A known local outcome, not proof that remote actions did not occur."""
    return (isinstance(before, dict) and before == after
            and before.get("dirty") is False
            and before.get("head") == expected_sha
            and before.get("branch") == task["branch"])


class _Child:
    """Own one CLI invocation and its descendants through a short-lived subreaper."""
    def __init__(self, argv, cwd, env, *, stdin=subprocess.PIPE):
        control_read, control_write = os.pipe()
        status_read, status_write = os.pipe()
        try:
            self.process = subprocess.Popen(
                [sys.executable, "-I", "-m", "project_os_bridge.codex_child",
                 str(control_read), str(status_write), *argv],
                cwd=cwd, env=env, stdin=stdin, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, start_new_session=True, umask=0o077,
                pass_fds=(control_read, status_write))
        except BaseException:
            os.close(control_write)
            os.close(status_read)
            raise
        finally:
            os.close(control_read)
            os.close(status_write)
        self.control = control_write
        self.status = status_read
        self.pending = b""
        self.total = 0
        self.eof = False
        self.stderr_eof = False
        self.stderr_bytes = bytearray()
        self.stderr_truncated = False

    def stderr_summary(self):
        if self.stderr_truncated:
            return "[OMITTED: STDERR_LIMIT]"
        if not self.stderr_bytes:
            return None
        return _summary(self.stderr_bytes.decode("utf-8", errors="replace").strip())

    def _capture_stderr(self, chunk):
        room = MAX_DIAGNOSTIC - len(self.stderr_bytes)
        self.stderr_bytes.extend(chunk[:room])
        self.stderr_truncated |= len(chunk) > room

    def send(self, value):
        data = json.dumps(value, separators=(",", ":")).encode() + b"\n"
        self.process.stdin.write(data)
        self.process.stdin.flush()

    def event(self, deadline, enabled):
        # A deadline bounds RPC probes, not a durable implementation turn.
        with selectors.DefaultSelector() as selector:
            if not self.eof:
                selector.register(self.process.stdout, selectors.EVENT_READ, "stdout")
            if not self.stderr_eof:
                selector.register(self.process.stderr, selectors.EVENT_READ, "stderr")
            while True:
                if not enabled():
                    raise TimeoutError("CODEX_STOPPED")
                if deadline is not None and time.monotonic() >= deadline:
                    raise TimeoutError("CODEX_RPC_TIMEOUT")
                if b"\n" in self.pending:
                    raw, self.pending = self.pending.split(b"\n", 1)
                    if len(raw) > MAX_LINE:
                        raise ValueError("CODEX_STREAM_LIMIT")
                    event = json.loads(raw)
                    if not isinstance(event, dict):
                        raise ValueError("CODEX_PROTOCOL_INVALID")
                    return event
                if self.eof and self.pending:
                    raise ValueError("CODEX_PROTOCOL_INVALID")
                if self.eof and self.stderr_eof:
                    return None
                interval = 0.25 if deadline is None else min(0.25, max(0, deadline-time.monotonic()))
                for key, _ in selector.select(timeout=interval):
                    chunk = os.read(key.fd, 65536)
                    if key.data == "stderr":
                        if not chunk:
                            self.stderr_eof = True
                            selector.unregister(key.fileobj)
                        else:
                            self._capture_stderr(chunk)
                        continue
                    if not chunk:
                        self.eof = True
                        selector.unregister(key.fileobj)
                        continue
                    self.total += len(chunk)
                    self.pending += chunk
                    if ((deadline is not None and self.total > MAX_STREAM)
                            or (len(self.pending) > MAX_LINE and b"\n" not in self.pending)):
                        raise ValueError("CODEX_STREAM_LIMIT")

    def response(self, request_id, deadline, enabled):
        while True:
            event = self.event(deadline, enabled)
            if event is None:
                raise ValueError("CODEX_PROTOCOL_ENDED")
            if "method" in event and "id" in event:
                # No approval, login or other server-initiated request is accepted.
                raise ValueError("CODEX_UNEXPECTED_SERVER_REQUEST")
            if type(event.get("id")) is int and event["id"] == request_id:
                if "error" in event or not isinstance(event.get("result"), dict):
                    raise ValueError("CODEX_RPC_FAILED")
                return event["result"]

    def stop(self):
        process = self.process
        try:
            os.close(self.control)
            if process.stdin is not None:
                try:
                    process.stdin.close()
                except BrokenPipeError:
                    pass
            try:
                process.wait(timeout=12)
            except subprocess.TimeoutExpired:
                # Do not kill the owner before its descendants are reconciled.
                return False
            os.set_blocking(self.status, False)
            try:
                return os.read(self.status, 2) == b"1"
            except BlockingIOError:
                return False
        finally:
            os.close(self.status)
            process.stdout.close()
            try:
                # A malformed event or cancellation can end event() before
                # stderr is read. Collect buffered bytes without waiting for EOF.
                if not self.stderr_eof and not self.stderr_truncated:
                    fd = process.stderr.fileno()
                    os.set_blocking(fd, False)
                    while not self.stderr_truncated:
                        chunk = os.read(fd, MAX_DIAGNOSTIC - len(self.stderr_bytes) + 1)
                        if not chunk:
                            break
                        self._capture_stderr(chunk)
            except OSError:
                pass  # A diagnostic read cannot replace the owner's cleanup result.
            finally:
                process.stderr.close()


def probe_capacity(executable, root, env, enabled):
    child = None
    capacity = "unknown"
    clean = True
    try:
        if not enabled():
            return "unavailable", True
        child = _Child([executable, "app-server"], root, env)
        deadline = time.monotonic() + 30
        child.send({"id": 1, "method": "initialize", "params": {
            "clientInfo": {"name": "project_os", "version": "1", "title": "Project OS"}}})
        child.response(1, deadline, enabled)
        child.send({"method": "initialized"})
        child.send({"id": 2, "method": "account/rateLimits/read"})
        capacity = capacity_from_response(child.response(2, deadline, enabled))
    except (OSError, ValueError, TypeError):
        # A malformed/unavailable read is not a quota signal.
        capacity = "unknown"
    finally:
        if child is not None:
            clean = child.stop()
    return capacity, clean


def provider_catalog(executable, root, env, enabled):
    """Read bounded public catalog fields and quota windows; omit account metadata."""
    child = None
    clean = True
    result = {"capacity": "unknown", "models": None, "windows": None, "model_windows": None}
    try:
        if not enabled():
            return result, True
        child = _Child([executable, "app-server"], root, env)
        deadline = time.monotonic() + 30
        child.send({"id": 1, "method": "initialize", "params": {"clientInfo": {"name": "project_os", "version": "1", "title": "Project OS"}}})
        child.response(1, deadline, enabled)
        child.send({"method": "initialized"})
        child.send({"id": 2, "method": "account/rateLimits/read"})
        limits = child.response(2, deadline, enabled)
        result["capacity"] = capacity_from_response(limits)
        snapshot = limits.get("rateLimits")
        if isinstance(snapshot, dict):
            windows = {}
            for name in ("primary", "secondary"):
                window = snapshot.get(name)
                if isinstance(window, dict) and type(window.get("usedPercent")) is int and 0 <= window["usedPercent"] <= 100:
                    windows[name] = {"used_percent": window["usedPercent"],
                        "window_minutes": window.get("windowDurationMins") if type(window.get("windowDurationMins")) is int and window["windowDurationMins"] >= 0 else None,
                        "resets_at": window.get("resetsAt") if type(window.get("resetsAt")) is int and window["resetsAt"] >= 0 else None}
            result["windows"] = windows or None
        buckets = limits.get("rateLimitsByLimitId")
        if isinstance(buckets, dict) and len(buckets) <= 100:
            model_windows = []
            for bucket in buckets.values():
                if not isinstance(bucket, dict):
                    continue
                slug = bucket.get("normalModelSlug")
                if not isinstance(slug, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", slug):
                    continue
                windows = {}
                for name in ("primary", "secondary"):
                    window = bucket.get(name)
                    if isinstance(window, dict) and type(window.get("usedPercent")) is int and 0 <= window["usedPercent"] <= 100:
                        windows[name] = {"used_percent": window["usedPercent"],
                            "window_minutes": window.get("windowDurationMins") if type(window.get("windowDurationMins")) is int and window["windowDurationMins"] >= 0 else None,
                            "resets_at": window.get("resetsAt") if type(window.get("resetsAt")) is int and window["resetsAt"] >= 0 else None}
                if windows:
                    model_windows.append({"model": slug, "windows": windows})
            result["model_windows"] = model_windows or None
        models, cursor, seen = [], None, set()
        for page in range(20):
            child.send({"id": 3 + page, "method": "model/list", "params": {"limit": 100, "cursor": cursor, "includeHidden": False}})
            data = child.response(3 + page, deadline, enabled)
            if not isinstance(data.get("data"), list):
                raise ValueError("CODEX_CATALOG_INVALID")
            for item in data["data"]:
                if not isinstance(item, dict) or item.get("hidden") is not False:
                    continue
                model = item.get("model")
                efforts = item.get("supportedReasoningEfforts")
                if not isinstance(model, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", model) or not isinstance(efforts, list):
                    raise ValueError("CODEX_CATALOG_INVALID")
                values = [x.get("reasoningEffort") for x in efforts if isinstance(x, dict)]
                if len(values) != len(efforts) or any(not isinstance(v, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", v) for v in values):
                    raise ValueError("CODEX_CATALOG_INVALID")
                models.append({"model": model, "reasoning_efforts": values, "default": item.get("isDefault") is True})
                if len(models) > 1000:
                    raise ValueError("CODEX_CATALOG_INVALID")
            cursor = data.get("nextCursor")
            if cursor is None:
                result["models"] = models
                break
            if not isinstance(cursor, str) or not cursor or len(cursor) > 1024 or cursor in seen:
                raise ValueError("CODEX_CATALOG_INVALID")
            seen.add(cursor)
    except (OSError, ValueError, TypeError, TimeoutError):
        pass
    finally:
        if child is not None:
            clean = child.stop()
    return result, clean


def selection_valid(task, models):
    if not isinstance(models, list):
        return False
    # The catalog default need not match the user's configured CLI default.
    if not task.get("model"):
        return False
    matches = [m for m in models if m["model"] == task["model"]]
    return len(matches) == 1 and ("reasoning_effort" not in task or task["reasoning_effort"] in matches[0]["reasoning_efforts"])


def _summary(value):
    clean, changed = _text(value)
    if (changed or not isinstance(clean, str) or len(clean) > 4096
            or re.search(r"(?:/home/|/mnt/|/root/|[A-Za-z]:\\|[\w.+-]+@[\w.-]+\.[A-Za-z]{2,})", clean)):
        return "[OMITTED: PRIVATE_OR_UNBOUNDED]"
    return clean


def _useful_error(summary):
    return (isinstance(summary, str) and not summary.startswith("[OMITTED:")
            and summary.strip().rstrip(".!").casefold() not in {
                "", "error", "internal error", "unknown error", "turn failed", "startup failed",
                "something went wrong",
            })


def execute_turn(executable, root, env, task, expected_sha, enabled):
    child = None
    clean = False
    complete = False
    failed = False
    started = False
    message = None
    provider_error = None
    command_results = []
    code = 125
    failure = None
    task_text = (
        "Project OS task. Follow repository AGENTS.md and the verified central "
        "PROJECT_OS.md and terminal-agent adapter identified by the applicable methodology. "
        "Work only in this existing checkout, entering on branch " + task["branch"] +
        " starting from " + expected_sha + ". GitHub issue #" + str(task["issue"]) +
        ("; PR #" + str(task["pr"]) if task["pr"] is not None else "") +
        (". Review only: preserve the checkout, branch and remote state; use temporary files for tests, remove only your own temporaries and report findings"
         if task.get("operation") == "review" else
         ". Prepare and finish on the explicitly authorized branch " + task["target_branch"] +
         " based on commit " + task.get("target_base_sha", expected_sha) +
         ". Inspect Git state and create or reuse a compatible target yourself. "
         "Preserve existing work; never reset or overwrite a branch. "
         "Switch to the target before making changes; report incompatible state without overwriting it"
         if task.get("target_branch") else ". Stay on the entry branch") +
        ".\n\n" + task["prompt"]
    )
    try:
        if not enabled():
            return {"started": False, "exit_code": 130, "cleanup_verified": True,
                    "effects_reconciled": True, "reason": "CODEX_REVOKED_BEFORE_START"}
        with tempfile.TemporaryFile(mode="w+b") as prompt:
            prompt.write(task_text.encode("utf-8"))
            prompt.seek(0)
            permission_profile = PERMISSION_PROFILES[task.get("operation", "implement")]
            argv = [executable, "--ask-for-approval", "never", "exec", "--json",
                    "--config", "default_permissions=" + json.dumps(permission_profile)]
            if task.get("model"):
                argv += ["--model", task["model"]]
            if task.get("reasoning_effort"):
                argv += ["--config", "model_reasoning_effort=" + json.dumps(task["reasoning_effort"])]
            child = _Child(argv + ["-"], root, env, stdin=prompt)
            started = True
            # The worker owns the turn; MCP wait expiration never controls it.
            while True:
                event = child.event(None, enabled)
                if event is None:
                    break
                kind = event.get("type")
                if kind == "turn.completed":
                    complete = True
                elif kind in {"turn.failed", "error"}:
                    failed = True
                    detail = event.get("error")
                    if isinstance(detail, dict):
                        detail = detail.get("message")
                    summary = _summary(event.get("message") or detail)
                    if not _useful_error(summary) and detail:
                        nested = _summary(detail)
                        if _useful_error(nested):
                            summary = nested
                    if _useful_error(summary) or not provider_error:
                        provider_error = summary
                elif kind == "item.completed":
                    item = event.get("item")
                    if isinstance(item, dict) and item.get("type") == "agent_message":
                        message = _summary(item.get("text"))
                    elif isinstance(item, dict) and item.get("type") == "command_execution":
                        value = item.get("exit_code")
                        if type(value) is int and len(command_results) < 128:
                            command_results.append(value)
            code = child.process.wait(timeout=5)
    except TimeoutError:
        failed = True
        failure = "CODEX_STOPPED"
    except (OSError, ValueError, TypeError, RecursionError, subprocess.TimeoutExpired):
        failed = True
        failure = "CODEX_PROTOCOL_OR_PROCESS_FAILED"
    finally:
        if child is not None:
            clean = child.stop()
    # A failed turn does not prove its authorized remote actions succeeded.
    # Local process ownership and checkout identity are verified separately.
    # Browser reviews remote outcomes before continuing; never replay blindly.
    verified = started and clean and complete and not failed and code == 0
    reason = None if verified else ("CODEX_EFFECT_UNCERTAIN" if not clean else
                                    failure or "CODEX_TURN_FAILED")
    if not verified and child is not None and not _useful_error(provider_error):
        diagnostic = child.stderr_summary()
        if _useful_error(diagnostic) or (not provider_error and isinstance(diagnostic, str)):
            provider_error = diagnostic
    return {"started": started, "exit_code": code if verified or code != 0 else 125,
            "cli_exit_code": code if started else None,
            "cleanup_verified": clean, "effects_reconciled": verified,
            "process_group_stopped": clean, "descendants_stopped": clean,
            "turn_completed": complete, "reason": reason,
            "agent_message": message, "provider_error": provider_error,
            "command_exit_codes": command_results}


def run_codex(root, env, request, *, enabled):
    task = validate_task(request["codex_task"])
    before = require_checkout(root, request["expected_sha"], task["branch"])
    result = {"execution_id": request["execution_id"], "execution_environment": "wsl-direct",
              "before": before, "started": False, "cleanup_verified": True}
    executable = shutil.which("codex", path=env["PATH"])
    catalog = None
    if executable and ("model" in task or "reasoning_effort" in task):
        catalog, clean = provider_catalog(executable, root, env, enabled)
        capacity = catalog["capacity"]
    else:
        capacity, clean = probe_capacity(executable, root, env, enabled) if executable else ("unavailable", True)
    selected = select_executor(task["mode"], capacity)
    result.update(capacity=capacity, executor=selected, exit_code=125)
    if not clean:
        return {**result, "executor": "blocked", "cleanup_verified": False,
                "reason": "CODEX_PROBE_UNCERTAIN"}
    if not enabled():
        return {**result, "executor": "blocked", "reason": "CODEX_AUTHORIZATION_REVOKED"}
    try:
        observed = require_checkout(root, request["expected_sha"], task["branch"])
        if observed != before:
            raise ValueError("CODEX_CHECKOUT_CHANGED")
    except (OSError, ValueError):
        return {**result, "executor": "blocked", "effects_reconciled": False,
                "reason": "CODEX_CHECKOUT_CHANGED"}
    if selected != "codex":
        return {**result, "after": observed, "reason": "CODEX_NOT_SELECTED",
                "handoff_verified": False}
    if catalog is not None and not selection_valid(task, catalog["models"]):
        return {**result, "executor": "blocked", "reason": "CODEX_SELECTION_UNAVAILABLE"}
    base = task.get("target_base_sha", before["head"])
    # The agent prepares the explicitly authorized target. The Bridge does not
    # inspect its existence or switch branches before dispatch.
    if task.get("operation", "implement") == "implement" and before["dirty"] and (before["branch"] == "main" or base != before["head"]):
        return {**result, "executor": "blocked", "reason": "CODEX_ENTRY_DIRTY"}
    result["operation"] = task.get("operation", "implement")
    result["requested_permission_profile"] = PERMISSION_PROFILES[result["operation"]]
    result["requested_model"] = task.get("model")
    result["effective_model"] = None
    # execute_turn checks revocation again immediately before spawning.
    result.update(execute_turn(executable, root, env, task, request["expected_sha"], enabled))
    # Completion of a CLI turn proves neither implementation acceptance nor
    # reconciliation of possible external effects. Browser owns that review.
    result["effects_reconciled"] = result.get("started") is False and result.get("cleanup_verified") is True
    result["checkout_verified"] = False
    try:
        result["after"] = checkout_state(root)
        # Observe the actual checkout. Target compliance, ancestry, branch
        # preservation and implementation acceptance belong to Browser review.
        result["checkout_verified"] = True
    except (OSError, ValueError):
        result.update(effects_reconciled=False, reason="CODEX_CHECKOUT_UNCERTAIN")
    # The fence represents local process ownership and observable effects,
    # never acceptance of an implementation or a particular Git branch.
    result["local_execution_released"] = (
        result.get("started") is True and result.get("cleanup_verified") is True
        and result.get("process_group_stopped") is True
        and result.get("descendants_stopped") is True
        and result["checkout_verified"] is True)
    result["external_review_required"] = result.get("started") is True
    return result
