"""Private observations and one-step experiments for Android QA."""
import json
import struct
import time
from types import SimpleNamespace

import qa_android
from qa_explore import decision, png
from qa_preflight import Inconclusive, difference, pixels


def save_frame(directory, name, frame):
    """Use a new directory per sequence. Never store session capabilities."""
    stem = directory / name
    with stem.with_suffix(".png").open("xb") as output:
        output.write(png(frame))
    with stem.with_suffix(".raw").open("xb") as output:
        output.write(frame.pixels)


def read_frame(directory, name):
    stem = directory / name
    if any(stem.with_suffix(suffix).is_symlink() for suffix in (".png", ".raw")):
        raise ValueError("INVALID_REFERENCE")
    width, height = struct.unpack(">II", stem.with_suffix(".png").read_bytes()[16:24])
    raw = stem.with_suffix(".raw").read_bytes()
    if not 0 < width * height <= 65536 or len(raw) != width * height * 2:
        raise ValueError("INVALID_SAMPLE")
    return SimpleNamespace(width=width, height=height, pixels=raw)


def experiment(directory, reference, proposal, samples=14):
    """Measure a single intervention. No recovery tap if its effect is uncertain."""
    if not proposal.get("tap"):
        raise Inconclusive("no_safe_probe")
    point = proposal["tap"]
    if not isinstance(point, list) or len(point) != 2:
        raise ValueError("INVALID_PROBE")
    x, y = point
    decision(dict(label="Probe", x=x, y=y))
    expected = pixels(reference)
    directory.mkdir(mode=0o700)
    frame = qa_android.live_frame()
    if difference(expected, pixels(frame)) > 0.05:
        raise Inconclusive("changed_before_probe")
    save_frame(directory, "before", frame)
    start = time.monotonic()
    frame = frame.gesture(x, y)
    report = {}
    for n in range(samples):
        if n:
            frame = qa_android.live_frame()
        name = f"after{n:02d}"
        report[name] = round(1000 * (time.monotonic() - start))
        save_frame(directory, name, frame)
    (directory / "events.json").write_text(json.dumps(dict(probe=proposal, elapsed_ms=report)))
    return report


def play(pilot, directory, *, seconds=55, limit=None):
    """Run the same interpreter on all targets. A stop never certifies success."""
    from qa_explore import Session

    directory.mkdir(mode=0o700)
    allowance = qa_android.describe()["gesture_limit"]
    session = Session(allowance if limit is None else min(limit, allowance))
    start = time.monotonic()
    previous = last = effect = None
    x = y = -1
    actions = []
    elapsed = {}
    status = "timeout"
    try:
        while time.monotonic() - start < seconds and len(elapsed) < 150:
            now = time.monotonic()
            name = f"step{len(elapsed):03d}"
            elapsed[name] = round(1000 * (now - start))
            save_frame(directory, name, session.frame)
            op, args = pilot.decide(session.image, previous, t=now-start, n=session.sent,
                                    age=999 if last is None else now-last, x=x, y=y, effect=effect)
            previous = session.image
            if op == "stop":
                status = "stopped"
                break
            if op == "wait":
                session.observe()
                continue
            if session.sent >= session.limit:
                status = "gesture_limit"
                break
            effect = session.image
            last = time.monotonic()
            x, y = args[:2]
            if op == "tap":
                session.send((x, y))
            else:
                session.send((x, y), args[2:4], args[4])
            actions.append([name, op, *args])
        save_frame(directory, "last", session.frame)
    except Inconclusive as exc:
        status = str(exc)
    finally:
        data = dict(elapsed_ms=elapsed, actions=actions)
        (directory / "events.json").write_text(json.dumps(data))
    return dict(status=status, sent=session.sent, observed=len(elapsed))


def pilot_from(data, directory, variant=0, target=1):
    from qa_pilot import Pilot

    names = data["references"]
    if not 0 < len(names) <= 32:
        raise ValueError("INVALID_REFERENCES")
    references = []
    for name in names:
        path = (directory / data["series"] / name).resolve()
        if not path.is_relative_to(directory.resolve()) or path.suffix:
            raise ValueError("INVALID_REFERENCE")
        references.append(pixels(read_frame(path.parent, path.name)))
    return Pilot(data["program"], references, variant=variant, target=target)


def replay(pilot, directory, indices=None):
    """Reconstruct only information available at each decision, never send a gesture."""
    recording = json.loads((directory / "events.json").read_text())
    elapsed = recording["elapsed_ms"]
    issued = {step: args for step, _, *args in recording["actions"]}
    previous = last = effect = None
    x = y = -1
    n = 0
    result = {}
    for name, stamp in elapsed.items():
        image = pixels(read_frame(directory, name))
        if indices is None or name in indices:
            values = {}
            op, args = pilot.decide(image, previous, t=stamp/1000, n=n, x=x, y=y,
                                    age=999 if last is None else (stamp-last)/1000, trace=values, effect=effect)
            result[name] = dict(predicted=[op, *args], actual=issued.get(name),
                                values={k: round(v, 4) for k, v in values.items()})
        if name in issued:
            n += 1
            effect = image
            last = stamp
            x, y = issued[name][:2]
        previous = image
    return result


def learn_route(directory, goal, model):
    """Compile a verified local demonstration. Never transmit app data."""
    from qa_explore import Session, explore

    directory.mkdir(mode=0o700)
    references = []
    rules = []

    class Demonstration(Session):
        def send(self, point, end=None, duration_ms=None):
            name = f"source{self.sent:03d}"
            save_frame(directory, name, self.frame)
            references.append(name)
            left, top = (max(0, q-45) for q in point)
            right, bottom = (min(1000, q+45) for q in point)
            local = f"diff({self.sent},{left},{top},{right},{bottom})"
            view = f"diff({self.sent},0,0,1000,1000)"
            gesture = f"tap{tuple(point)}" if end is None else f"swipe{(*point, *end, duration_ms or 300)}"
            rules.append(f"if n=={self.sent} and {view}<0.045 and {local}<0.05:\n    return {gesture}")
            super().send(point, end, duration_ms)

    proof = explore(goal, model, session_type=Demonstration)
    if proof["status"] != "verified" or not references:
        raise Inconclusive("unverified_demonstration")
    # The first frame after Back can still show the departing panel.
    rules.append(f"if age>2 or (n>={len(references)} and diff(0,0,0,1000,1000)<0.01):\n"
                 "    return stop()\nreturn wait()")
    return dict(series=directory.name, references=references, program="\n".join(rules), evidence=proof)


def add_entry(data, reference, point):
    """Learn a new entry gesture without replacing the policy for the rest of the session."""
    if data["series"] != ".":
        raise ValueError("Expected study-relative captures")
    x, y = point
    decision(dict(label="Navigate", x=x, y=y))
    index = len(data["references"])
    if index >= 32:
        raise Inconclusive("reference_limit")
    local = (max(0, x-42), max(0, y-42), min(1000, x+42), min(1000, y+42))
    area = ",".join(map(str, local))
    rule = (f"if diff({index},0,0,1000,1000)<0.12 and diff({index},{area})<0.05:\n"
            f"    if n==0:\n        return tap({x},{y})\n"
            "    if age<2:\n        return wait()\n    return stop()\n")
    return dict(data, references=data["references"]+[reference], program=rule+data["program"])
