"""Disposable producer for the end-to-end QA session example. No Android access."""
import json
from pathlib import Path
import secrets
import sys
import tempfile
import time

from visual_target import Target as Scene
from project_os_bridge.qa import Target, bind, current_job
from project_os_bridge.qa_actions import Observation, Rule

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
from qa import discover


def demo_project(root):
    for folder in ("Assets", "ProjectSettings", "Packages"):
        (root / folder).mkdir()
    (root / "ProjectSettings/ProjectVersion.txt").write_text("m_EditorVersion: 6000.3.0f1\n")
    return discover(root)


def form(session):
    saved = []

    def observe():
        return Observation(time.monotonic_ns(), bool(saved))

    submit = Rule("text", lambda filled: not filled, lambda filled: filled)
    return session.run("form", submit, observe, lambda _: saved.append("demo"))


def game(session):
    scene = Scene()

    def observe():
        return Observation(time.monotonic_ns(), (scene.row, scene.delta, scene.last_hit))

    def swipe(state):
        row, velocity, _ = state
        scene.swipe({"start": {"x": 500, "y": (2 * row + 1) * 1000 // 6},
                     "end": {"x": 800 if velocity > 0 else 200, "y": 500}})

    move = Rule("drag", lambda state: state[2] is None, lambda state: state[2] is True)
    return session.run("game", move, observe, swipe)


def main():
    with tempfile.TemporaryDirectory() as folder:
        project = demo_project(Path(folder).resolve())
        target = Target(current_job(), secrets.token_hex(16), "synthetic", project.root, "example",
                        "linux", "qa", "", "", frozenset({"capture", "inspect", "drag", "text"}))
        deadline = time.monotonic() + 120
        session = bind(project, [target], current=lambda: target if time.monotonic() < deadline else None)
        print(json.dumps({"mode": session.limit, "form": form(session), "game": game(session)}), flush=True)
        # A new, unrelated round. Its answer is visible only in the frames.
        scene = Scene()
        def reply(event):
            nonlocal deadline
            scene.swipe(event)
            deadline = min(deadline, time.monotonic() + 4)

        session.serve(scene.sample, reply)


if __name__ == "__main__":
    main()
