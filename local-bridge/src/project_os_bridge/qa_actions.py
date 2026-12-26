"""One local decision per action, with independent observation and effect checks."""
from collections.abc import Callable
from dataclasses import dataclass
import time


@dataclass(frozen=True)
class Observation:
    started_ns: int
    value: object


@dataclass(frozen=True)
class Rule:
    action: str
    ready: Callable[[object], bool]
    effect: Callable[[object], bool]
    timeout_ms: int = 5000
    max_age_ms: int = 250

    def __post_init__(self):
        if self.action not in {"tap", "drag", "text"}:
            raise ValueError("QA_INVALID_ACTION")


def _duration(milliseconds):
    if type(milliseconds) is not int or not 1 <= milliseconds <= 30_000:
        raise ValueError("QA_INVALID_LIMIT")
    return milliseconds * 1_000_000


def _sample(session, observe):
    session.require_active()
    requested = time.monotonic_ns()
    try:
        frame = observe()
        if (not isinstance(frame, Observation) or type(frame.started_ns) is not int
                or not requested <= frame.started_ns <= time.monotonic_ns() or frame.value is None):
            raise ValueError
    except Exception:
        session.close()
        raise RuntimeError("QA_OBSERVATION_LOST") from None
    session.require_active()
    return frame


def _evaluate(session, observe, predicate, deadline, age):
    frame = _sample(session, observe)
    observed = time.monotonic_ns()
    expires = frame.started_ns + age
    _check_time(observed, deadline, expires)
    matched = predicate(frame.value)
    session.require_active()
    _check_time(time.monotonic_ns(), deadline, expires)
    return matched is True, frame, observed


def _check_time(now, deadline, expires):
    if now >= deadline:
        raise TimeoutError("QA_EXPIRED")
    if now >= expires:
        raise TimeoutError("QA_STALE_FRAME")


def check_state(session, observe, predicate, max_age_ms):
    age = _duration(max_age_ms)
    matched, _, _ = _evaluate(session, observe, predicate, time.monotonic_ns() + age, age)
    return matched


def _wait(session, observe, predicate, deadline, age):
    while time.monotonic_ns() < deadline:
        matched, frame, observed = _evaluate(session, observe, predicate, deadline, age)
        if matched:
            return frame, observed
        remaining = deadline - time.monotonic_ns()
        if remaining > 0:
            time.sleep(min(.02, remaining / 1e9))
    raise TimeoutError("QA_EXPIRED")


def execute(rule, observe, perform, session):
    start = time.monotonic_ns()
    deadline = start + _duration(rule.timeout_ms)
    age = _duration(rule.max_age_ms)
    frame, observed = _wait(session, observe, rule.ready, deadline, age)
    session.require_active()
    sent = time.monotonic_ns()
    _check_time(sent, deadline, frame.started_ns + age)
    try:
        perform(frame.value)
        completed = time.monotonic_ns()
        session.require_active()
        _, visible = _wait(session, observe, rule.effect, deadline, age)
    except Exception:
        # The provider may have already applied the input. Never call it again.
        raise RuntimeError("QA_UNCONFIRMED") from None
    return {"capture_ns": observed - frame.started_ns, "decision_ns": sent - observed,
            "action_ns": completed - sent, "effect_ns": visible - completed,
            "elapsed_ns": visible - start}
