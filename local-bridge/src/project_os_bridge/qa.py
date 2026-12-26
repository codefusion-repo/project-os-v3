"""Job-scoped QA over an already authorized provider. No device discovery or I/O here."""
from contextlib import contextmanager
from dataclasses import dataclass
import os
from pathlib import Path
import re
from threading import Lock

from .flutter import serve_flutter
from .qa_actions import check_state, execute
from .unity import serve_unity
from .visual import serve_visual

PLATFORMS = {"unity": {"android", "linux"}, "flutter": {"web"}, "flame": {"web"}, "expo": {"android"}}
EXTERNAL = frozenset({"capture", "inspect", "tap", "drag", "text"})


@dataclass(frozen=True)
class Project:
    root: Path
    adapter: str
    profile: str
    entry: str | None = None

    def compatible(self, target):
        return (target.profile == self.profile and target.platform in PLATFORMS[self.adapter]
                and (self.adapter == "expo" or target.profile == "qa"))


@dataclass(frozen=True)
class Target:
    """Identity from the provider, including the currently installed artifact."""
    job: str
    session: str
    device: str
    root: Path
    app: str
    platform: str
    profile: str
    revision: str
    sha256: str
    external: frozenset[str]


def _matches_receipt(project, target, receipt):
    if not re.fullmatch("[0-9a-f]{40}", target.revision) or not re.fullmatch("[0-9a-f]{64}", target.sha256):
        return False
    common = {"revision": target.revision, "sha256": target.sha256, "profile": target.profile}
    if project.adapter == "unity":
        expected = {"target": {"linux": "Linux", "android": "Android"}[target.platform]}
    elif project.adapter == "expo":
        expected = {"platform": "android", "stage": "qa", "kind": "apk", "package": target.app}
    else:
        expected = {"platform": "web", "entry": project.entry, "app_id": target.app}
    return all(receipt.get(k) == v for k, v in (common | expected).items())


def current_job():
    """The worker creates one private evidence directory per Job."""
    directory = os.environ.get("PROJECT_OS_JOB_EVIDENCE")
    if not directory or not Path(directory).name:
        raise RuntimeError("QA_JOB_REQUIRED")
    return Path(directory).name


def _select(project, targets, device, app):
    job = current_job()
    matches = [t for t in targets if t.job == job and t.root == project.root
               and (device is None or t.device == device) and (app is None or t.app == app)]
    if len(matches) > 1:
        matches = [target for target in matches if project.compatible(target)]
    if len(matches) != 1:
        raise ValueError("QA_TARGET_NOT_UNIQUE")
    target = matches[0]
    if not all((job, target.session, target.device, target.app, project.profile, target.profile)):
        raise ValueError("QA_INCOMPLETE_IDENTITY")
    if not isinstance(target.external, frozenset) or not target.external <= EXTERNAL:
        raise ValueError("QA_INVALID_CAPABILITIES")
    return target


def bind(project, targets, *, current, device=None, app=None, verified=None):
    """Only pass a receipt after the corresponding adapter has verified its bytes."""
    target = _select(project, targets, device, app)
    if verified is not None:
        if not project.compatible(target) or not _matches_receipt(project, target, verified):
            raise ValueError("QA_RECEIPT_MISMATCH")
    return Session(project, target, current, verified is not None)


class Session:
    """current() must return None on lock, lost focus, cancellation, expiry or revocation."""

    def __init__(self, project, target, current, verified):
        self.target = target
        self._current = current
        self._closed = False
        self._lock = Lock()
        self._used = set()
        self._pending = False
        self.adapter = project.adapter if verified else None
        self.limit = None if verified else "QA_EXTERNAL_ONLY"
        if not project.compatible(target):
            self.limit = "QA_INCOMPATIBLE_PROFILE"
        self.require_active()

    def active(self):
        if self._closed:
            return False
        try:
            if self._current() == self.target and not self._closed:
                return True
        except Exception:
            pass
        self.close()
        return False

    def require_active(self):
        if not self.active():
            raise RuntimeError("QA_SESSION_LOST")

    def close(self):
        self._closed = True

    @contextmanager
    def _exclusive(self, *, reconcile=False):
        if not self._lock.acquire(blocking=False):
            raise RuntimeError("QA_BUSY")
        try:
            self.require_active()
            if self._pending != reconcile:
                raise RuntimeError("QA_RECONCILE_REQUIRED" if self._pending else "QA_NOT_PENDING")
            yield
        finally:
            self._lock.release()

    def _require(self, operation):
        if operation not in self.target.external:
            raise ValueError("QA_UNAVAILABLE")

    def run(self, key, rule, observe, perform):
        """Consume a scenario key even when the condition never arrives."""
        with self._exclusive():
            self._require("inspect")
            self._require(rule.action)
            if not isinstance(key, str) or not key or key in self._used:
                raise ValueError("QA_ALREADY_CONSUMED")
            self._used.add(key)

            def apply(value):
                self._pending = True
                perform(value)

            result = execute(rule, observe, apply, self)
            self._pending = False
            return result

    def reconcile(self, observe, resolved, *, max_age_ms=250):
        """Require a fresh, operator-defined state check. Never replay the previous action."""
        with self._exclusive(reconcile=True):
            if not check_state(self, observe, resolved, max_age_ms):
                raise RuntimeError("QA_UNCONFIRMED")
            self._pending = False

    def serve(self, capture, gesture, *, mailbox=None, flame=None):
        """Use the existing visual_exchange socket; never infer clock support from source files."""
        with self._exclusive():
            self._require("capture")
            if mailbox is not None and self.adapter != "unity":
                raise ValueError("QA_CLOCK_UNAVAILABLE")
            if flame is not None and self.adapter != "flame":
                raise ValueError("QA_CLOCK_UNAVAILABLE")

            def dispatch(event):
                self._require("drag" if event.get("end") is not None else "tap")
                self.require_active()
                gesture(event)

            try:
                if mailbox is not None:
                    return serve_unity(mailbox, dispatch, self.active)
                if flame is not None:
                    return serve_flutter(capture, dispatch, self.active, flame=flame)
                return serve_visual(capture, dispatch, self.active)
            finally:
                self.close()
