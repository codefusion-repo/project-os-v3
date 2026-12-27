"""One local decision per action, with independent observation and effect checks."""
from collections.abc import Callable
from dataclasses import dataclass
import time


@dataclass(frozen=True)
class Observation:
    started_ns: int
    value: object


@dataclass(frozen=True)
class TimedAction:
    """Pass the original frame deadline through a blocking transport."""
    send: Callable[[object, int], None]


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


@dataclass(frozen=True)
class _Reading:
    frame: Observation
    received: int
    decision_ns: int
    matched: bool


def _sample(session, observe):
    session.require_active()
    requested = time.monotonic_ns()
    try:
        frame = observe()
        received = time.monotonic_ns()
        if (not isinstance(frame, Observation) or type(frame.started_ns) is not int
                or not requested <= frame.started_ns <= received or frame.value is None):
            raise ValueError
    except Exception:
        session.close()
        raise RuntimeError("QA_OBSERVATION_LOST") from None
    session.require_active()
    return frame, received


def _evaluate(session, observe, predicate, deadline, age):
    frame, received = _sample(session, observe)
    expires = frame.started_ns + age
    started = time.monotonic_ns()
    _check_time(started, deadline, expires)
    matched = predicate(frame.value)
    decision_ns = time.monotonic_ns() - started
    session.require_active()
    _check_time(time.monotonic_ns(), deadline, expires)
    return _Reading(frame, received, decision_ns, matched is True)


def _check_time(now, deadline, expires):
    if now >= deadline:
        raise TimeoutError("QA_EXPIRED")
    if now >= expires:
        raise TimeoutError("QA_STALE_FRAME")


def check_state(session, observe, predicate, max_age_ms):
    age = _duration(max_age_ms)
    return _evaluate(session, observe, predicate, time.monotonic_ns() + age, age).matched


def _wait(session, observe, predicate, deadline, age):
    while time.monotonic_ns() < deadline:
        reading = _evaluate(session, observe, predicate, deadline, age)
        if reading.matched:
            return reading
        remaining = deadline - time.monotonic_ns()
        if remaining > 0:
            time.sleep(min(.02, remaining / 1e9))
    raise TimeoutError("QA_EXPIRED")


def execute(rule, observe, perform, session, actions):
    start = time.monotonic_ns()
    deadline = start + _duration(rule.timeout_ms)
    age = _duration(rule.max_age_ms)
    before = _wait(session, observe, rule.ready, deadline, age)
    # Reserve before dispatch so even a producer crash cannot cause an automatic replay.
    actions.begin()
    try:
        session.require_active()
        sent = time.monotonic_ns()
        _check_time(sent, deadline, before.frame.started_ns + age)
    except Exception:
        actions.confirm()  # No input was attempted.
        raise
    try:
        if isinstance(perform, TimedAction):
            perform.send(before.frame.value, min(deadline, before.frame.started_ns + age))
        else:
            perform(before.frame.value)
        completed = time.monotonic_ns()
        after = _wait(session, observe, rule.effect, deadline, age)
    except Exception:
        raise RuntimeError("QA_UNCONFIRMED") from None
    actions.confirm()
    return {"capture_ns": before.received - before.frame.started_ns, "decision_ns": before.decision_ns,
            "action_ns": completed - sent, "effect_ns": after.received - completed,
            "elapsed_ns": time.monotonic_ns() - start}
