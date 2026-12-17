"""Bounded single-instance HTTP admission and sanitized local audit."""
import json
import logging
import os
import stat
import threading
import time
from collections import deque
from datetime import datetime, timezone
from http import HTTPStatus

from starlette.responses import JSONResponse

from .maintenance import sync_dir
from .private_paths import private_directory, private_file
from .service_setup import write_new
from .workos_auth import AuthObservation, AuthOutcome, auth_outcome

MAX_AUDIT_BYTES = 4 * 1024 * 1024


AUDIT_NAME = "security-audit.jsonl"
logger = logging.getLogger(__name__)


class Audit:
    """One bounded HTTP audit with optional local-only OAuth outcomes."""
    def __init__(self, root):
        private_directory(root)
        self.root=root
        self.path=root/AUDIT_NAME
        self.lock=threading.Lock()

    def record(self,status, *, outcome=None):
        # MCP 2.3.0 passes HTTPStatus to Starlette 1.10.0, which
        # forwards it unchanged in ASGI response.start. Accept only the
        # standard enum or exact int, and serialize a plain integer.
        if type(status) not in (int, HTTPStatus) or not 100 <= status <= 599:
            raise ValueError("Invalid HTTP status")
        status = int(status)
        if outcome is not None and (not isinstance(outcome, AuthOutcome) or status < 200):
            raise ValueError("Invalid authentication outcome")
        event = {"at": datetime.now(timezone.utc).isoformat(), "event": "mcp_http", "status": status}
        if outcome is not None:
            event["auth_outcome"] = outcome.value
        data = (json.dumps(event) + "\n").encode()
        with self.lock:
            private_directory(self.root)
            fd = os.open(self.path, os.O_RDWR | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK
                         | os.O_CLOEXEC | os.O_CREAT, 0o600)
            try:
                st = os.fstat(fd)
                if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid()
                        or st.st_nlink != 1 or st.st_mode & 0o077):
                    raise PermissionError("Unsafe audit file")
                if st.st_size + len(data) > MAX_AUDIT_BYTES:
                    # Keep the recent half, dropping only whole old records.
                    # A fixed private staging file is disposable until replace.
                    keep = MAX_AUDIT_BYTES // 2
                    tail = os.pread(fd, keep, st.st_size - keep)
                    if len(tail) != keep:
                        raise OSError("Incomplete audit read")
                    tail = tail.partition(b"\n")[2]
                    tail = tail[:tail.rfind(b"\n") + 1]
                    candidate = self.root / ".security-audit.next"
                    if os.path.lexists(candidate):
                        private_file(candidate)
                        candidate.unlink()
                    write_new(candidate, tail + data)
                    os.replace(candidate, self.path)
                    sync_dir(self.root)
                elif os.write(fd, data) != len(data):
                    os.ftruncate(fd, st.st_size)
                    raise OSError("Incomplete audit")
                else:
                    os.fsync(fd)
                    if status == 100:
                        # Retry directory persistence even after a failed first admission.
                        sync_dir(self.root)
            finally:
                os.close(fd)


class RequestGate:
    """Global in-memory sliding-window rate and concurrency cap (one process)."""
    def __init__(self,app,audit,limit=120):
        if type(limit) is not int or not 1<=limit<=120:
            raise ValueError("Invalid rate limit")
        self.app=app
        self.audit=audit
        self.limit=limit
        self.window=deque()
        self.active=0
        self.last_rejection=float("-inf")
        self.lock=threading.Lock()

    async def __call__(self,scope,receive,send):
        if scope["type"]!="http":
            await self.app(scope,receive,send)
            return
        now=time.monotonic()
        with self.lock:
            while self.window and self.window[0]<=now-60:
                self.window.popleft()
            allowed=len(self.window)<self.limit and self.active<8
            if allowed:
                self.window.append(now)
                self.active+=1
            record_rejection=not allowed and now-self.last_rejection>=60
            if record_rejection:
                self.last_rejection=now
        # Check audit availability before forwarding any admitted request.
        # A 503 here is fail-closed on an actual audit I/O or safety failure.
        if not allowed:
            if record_rejection:
                try:
                    self.audit.record(429)
                except (OSError,ValueError):
                    pass
            await JSONResponse({"error":"rate_limited"},status_code=429,
                               headers={"Retry-After":"60"})(scope,receive,send)
            return
        try:
            # Verify audit availability before any downstream side effect.
            # Admission is itself an event, completion is recorded separately.
            self.audit.record(100)
        except (OSError,ValueError):
            with self.lock:
                self.active-=1
            await JSONResponse({"error":"audit_unavailable"},status_code=503)(scope,receive,send)
            return
        # Only fixed MCP requests carry authentication categories. The SDK
        # may authenticate before routing, including public metadata requests.
        # Default is missing bearer; a presented but unprocessed credential
        # is malformed/unsupported, never treated as verified.
        initial = AuthOutcome.TOKEN_MISSING
        if any(name.lower() == b"authorization" for name, _ in scope.get("headers", ())):
            initial = AuthOutcome.TOKEN_MALFORMED
        observation = AuthObservation(initial) if scope.get("path") == "/mcp" else None
        context = auth_outcome.set(observation)
        async def audited_send(message):
            if message["type"]=="http.response.start":
                try:
                    outcome = observation.outcome if observation is not None else None
                    self.audit.record(message["status"], outcome=outcome if message["status"] >= 200 else None)
                except (OSError,ValueError):
                    # Admission has already occurred. Do not claim an
                    # already performed side effect was undone or log
                    # exception text, paths, headers or request data.
                    logger.warning("HTTP audit completion unavailable")
            await send(message)
        try:
            await self.app(scope,receive,audited_send)
        finally:
            auth_outcome.reset(context)
            with self.lock:
                self.active-=1
