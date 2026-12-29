from dataclasses import replace
from pathlib import Path
import socket
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from project_os_bridge import visual
from project_os_bridge.qa import Project, Target, bind
from project_os_bridge.qa_actions import Observation, Rule


class SessionTests(unittest.TestCase):
    def setUp(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory())) / "job"
        directory.mkdir()
        self.enterContext(patch.dict("os.environ", PROJECT_OS_JOB_EVIDENCE=str(directory)))
        self.project = Project(Path("/example"), "expo", "preview")
        self.target = Target("job", "session", "mobile", self.project.root, "org.example.qa",
                             "android", "preview", "1" * 40, "2" * 64,
                             frozenset({"inspect", "capture", "text", "tap", "drag"}))
        self.current = Mock(return_value=self.target)
        self.receipt = dict(kind="apk", stage="qa", package=self.target.app, platform="android",
                            profile="preview", revision=self.target.revision, sha256=self.target.sha256)
        self.session = self.bind()
        self.rule = Rule("tap", lambda value: value == "ready", lambda value: value == "saved")
        self.perform = Mock()

    def bind(self, *targets, **options):
        return bind(self.project, targets or [self.target], current=self.current, **options)

    @staticmethod
    def observe(value="ready"):
        return Observation(time.monotonic_ns(), value)

    def test_binding_requires_a_job_even_for_external_access(self):
        with patch.dict("os.environ", PROJECT_OS_JOB_EVIDENCE=""):
            with self.assertRaisesRegex(RuntimeError, "JOB_REQUIRED"):
                self.bind()

    def test_choose_exact_authorized_destination_only(self):
        other = replace(self.target, device="other")
        for targets in ([other, self.target], [replace(self.target, job="wrong")],
                        [replace(self.target, root=Path("/unrelated"))]):
            with self.assertRaisesRegex(ValueError, "NOT_UNIQUE"):
                self.bind(*targets)
        session = self.bind(other, self.target, device="mobile", verified=self.receipt)
        self.assertEqual(session.adapter, "expo")
        for change in ({"stage": "release"}, {"package": "org.other"}, {"sha256": "3" * 64}):
            with self.assertRaisesRegex(ValueError, "MISMATCH"):
                self.bind(verified=self.receipt | change)

    def test_incompatible_installation_retains_only_external_capabilities(self):
        target = replace(self.target, profile="release", external=frozenset({"inspect", "capture"}))
        self.current.return_value = target
        session = self.bind(target)
        self.assertEqual(session.limit, "QA_INCOMPATIBLE_PROFILE")
        self.assertIsNone(session.adapter)
        with self.assertRaisesRegex(ValueError, "UNAVAILABLE"):
            session.run("save", self.rule, self.observe, self.perform)
        with self.assertRaisesRegex(ValueError, "CLOCK_UNAVAILABLE"):
            session.serve(Mock(), Mock(), flame=Mock())
        self.perform.assert_not_called()

    def test_flutter_and_flame_on_play_are_external_without_a_web_clock(self):
        for adapter in ("flutter", "flame"):
            self.project = Project(self.target.root, adapter, "release", "main.dart")
            target = replace(self.target, profile="release")
            self.current.return_value = target
            session = self.bind(target)
            self.assertEqual(session.limit, "QA_EXTERNAL_ONLY")
            self.assertIsNone(session.adapter)
            with self.assertRaisesRegex(ValueError, "CLOCK_UNAVAILABLE"):
                session.serve(Mock(), Mock(), flame=Mock())
            with self.assertRaisesRegex(ValueError, "RECEIPT_MISMATCH"):
                self.bind(target, verified=self.receipt)


    def test_verified_clocks_use_the_existing_adapters(self):
        for adapter, platform in (("unity", "android"), ("flame", "web")):
            self.project = Project(self.target.root, adapter, "qa", "main.dart" if adapter == "flame" else None)
            target = replace(self.target, platform=platform, profile="qa")
            self.current.return_value = target
            receipt = dict(profile="qa", sha256=target.sha256, revision=target.revision)
            if adapter == "unity":
                receipt.update(target="Android", stage="qa", platform="android", kind="apk", package=target.app)
                handler, options = "serve_unity", {"mailbox": Mock()}
            else:
                receipt.update(platform="web", entry="main.dart", app_id=target.app)
                handler, options = "serve_flutter", {"flame": Mock()}
            session = self.bind(target, verified=receipt)
            with patch("project_os_bridge.qa." + handler) as serve:
                session.serve(Mock(), Mock(), **options)
                serve.assert_called_once()
            self.assertFalse(session.active())

    def test_two_scenarios_only_use_fresh_observations(self):
        self.assertEqual(self.session.limit, "QA_EXTERNAL_ONLY")
        for key, action, initial, final in (("form", "text", "empty", "accepted"), ("game", "drag", 3, 5)):
            state = [initial]
            rule = Rule(action, lambda value: value == initial, lambda value: value == final)
            timings = self.session.run(key, rule, lambda: self.observe(state[-1]), lambda value: state.append(final))
            self.assertEqual(state, [initial, final])
            self.assertEqual(set(timings), {"capture_ns", "decision_ns", "action_ns", "effect_ns", "elapsed_ns"})
            self.assertTrue(all(value >= 0 for value in timings.values()))
            with self.assertRaisesRegex(ValueError, "CONSUMED"):
                self.session.run(key, rule, self.observe, self.perform)
        self.perform.assert_not_called()

    def test_timeout_and_stale_decision_never_act(self):
        with self.assertRaisesRegex(TimeoutError, "EXPIRED"):
            self.session.run("absent", replace(self.rule, timeout_ms=5), lambda: self.observe("absent"), self.perform)
        with patch("project_os_bridge.qa_actions.time.monotonic_ns", return_value=10) as now:
            def decide(value):
                now.return_value += 250_000_000
                return True

            with self.assertRaisesRegex(TimeoutError, "STALE"):
                self.session.run("slow", replace(self.rule, ready=decide), self.observe, self.perform)
        self.perform.assert_not_called()

    def test_loss_between_decision_and_action_is_terminal(self):
        for cause in ("locked", "focus", "cancel", "revoked", "device", "session", "job", "sha256"):
            with self.subTest(cause=cause):
                session = self.bind()
                changed = replace(self.target, **{cause: "other"}) if hasattr(self.target, cause) else None

                def invalidate(value):
                    self.current.return_value = changed
                    return True

                with self.assertRaisesRegex(RuntimeError, "SESSION_LOST"):
                    session.run(cause, replace(self.rule, ready=invalidate), self.observe, self.perform)
                self.current.return_value = self.target
                self.assertFalse(session.active())
        self.perform.assert_not_called()

    def test_replayed_or_failed_observation_disarms(self):
        for key, capture in [("stale", lambda: Observation(0, "ready")), ("lost", Mock(side_effect=ConnectionError))]:
            session = self.bind()
            with self.assertRaisesRegex(RuntimeError, "OBSERVATION_LOST"):
                session.run(key, self.rule, capture, self.perform)
            self.assertFalse(session.active())
        self.perform.assert_not_called()

    def test_unknown_outcome_blocks_input_until_reconciliation(self):
        for key, failure in [("timeout", None), ("lost", ConnectionError)]:
            session = self.bind()
            send = Mock(side_effect=failure)
            with self.assertRaisesRegex(RuntimeError, "UNCONFIRMED"):
                session.run(key, replace(self.rule, timeout_ms=10), self.observe, send)
            with self.assertRaisesRegex(RuntimeError, "RECONCILE"):
                session.run("other", self.rule, self.observe, send)
            with self.assertRaisesRegex(RuntimeError, "UNCONFIRMED"):
                session.reconcile(self.observe, self.rule.effect)
            session.reconcile(lambda: self.observe("saved"), self.rule.effect)
            with self.assertRaisesRegex(ValueError, "CONSUMED"):
                session.run(key, self.rule, self.observe, send)
            send.assert_called_once()

    def test_unique_compatible_profile_but_no_guess_between_devices(self):
        installed = replace(self.target, profile="release", app="org.example")
        session = self.bind(installed, self.target)
        self.assertEqual(session.target, self.target)
        with self.assertRaisesRegex(ValueError, "NOT_UNIQUE"):
            self.bind(installed, self.target, replace(self.target, device="second"))

    def test_deadline_includes_capture_and_excludes_late_decisions(self):
        decide = Mock(return_value=True)
        with patch("project_os_bridge.qa_actions.time.monotonic_ns", return_value=1) as now:
            def capture():
                frame = self.observe()
                now.return_value += 20_000_000
                return frame

            rule = replace(self.rule, ready=decide, timeout_ms=10)
            with self.assertRaisesRegex(TimeoutError, "EXPIRED"):
                self.session.run("expired", rule, capture, self.perform)
        decide.assert_not_called()
        self.perform.assert_not_called()

    def test_reconciliation_cannot_accept_stale_state_or_overlap_an_action(self):
        def dispatch(value):
            with self.assertRaisesRegex(RuntimeError, "QA_BUSY"):
                self.session.run("overlap", self.rule, self.observe, self.perform)
            busy.append(True)
            raise ConnectionError

        busy = []
        with self.assertRaisesRegex(RuntimeError, "UNCONFIRMED"):
            self.session.run("first", self.rule, self.observe, dispatch)
        self.assertEqual(busy, [True])
        with patch("project_os_bridge.qa_actions.time.monotonic_ns", return_value=1) as now:
            def late(value):
                now.return_value += 500_000_000
                return True

            with self.assertRaises(TimeoutError):
                self.session.reconcile(self.observe, late)
        with self.assertRaisesRegex(RuntimeError, "RECONCILE"):
            self.session.run("another", self.rule, self.observe, self.perform)
        self.session.reconcile(lambda: self.observe("saved"), self.rule.effect)
        state = ["ready"]
        self.session.run("next", self.rule, lambda: self.observe(state[-1]), lambda _: state.append("saved"))
        self.assertEqual(state, ["ready", "saved"])
        self.perform.assert_not_called()

    def test_rebinding_cannot_replay_uncertain_input(self):
        second = self.bind()
        sends = []

        def disconnect(value):
            sends.append(value)
            with self.assertRaisesRegex(RuntimeError, "BUSY"):
                second.run("other", self.rule, self.observe, self.perform)
            raise ConnectionError

        with self.assertRaisesRegex(RuntimeError, "UNCONFIRMED"):
            self.session.run("once", self.rule, self.observe, disconnect)
        self.session.close()
        for binding in (second, self.bind()):
            with self.assertRaisesRegex(RuntimeError, "RECONCILE"):
                binding.run("once", self.rule, self.observe, self.perform)
        second.reconcile(lambda: self.observe("saved"), self.rule.effect)
        with self.assertRaisesRegex(ValueError, "CONSUMED"):
            self.bind().run("once", self.rule, self.observe, self.perform)
        self.assertEqual(sends, ["ready"])
        self.perform.assert_not_called()

    def visual_gesture(self, failure=None):
        bridge, producer = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        bridge.settimeout(2)
        channel = visual.VisualChannel(bridge, "demo", 3000)
        frame = visual.PNG + b"sample"
        capture = Mock(side_effect=[frame, b"" if failure == "lost" else frame, frame])
        with patch.dict("os.environ", {visual.VISUAL_FD: str(producer.detach())}):
            thread = threading.Thread(target=self.session.serve, args=(capture, self.perform))
            thread.start()
            with bridge:
                before = channel.exchange("demo", None, 1, lambda: 1)
                gesture = {"frame_id": before["frame_id"], "start": {"x": 1, "y": 1}}
                if failure == "lost":
                    with self.assertRaisesRegex(ValueError, "UNCONFIRMED"):
                        channel.exchange("demo", gesture, 1, lambda: 1)
                elif failure == "revoked":
                    with self.assertRaises(PermissionError):
                        channel.exchange("demo", gesture, 1, Mock(side_effect=[1, 1, 2]))
                else:
                    channel.exchange("demo", gesture, 2, lambda: 1, interval_ms=1)
            thread.join(3)
            self.assertFalse(thread.is_alive())
        self.perform.assert_called_once_with(gesture)

    def test_missing_visual_feedback_blocks_run_and_serve_after_rebind(self):
        self.visual_gesture("lost")
        session = self.bind()
        with self.assertRaisesRegex(RuntimeError, "RECONCILE"):
            session.run("next", self.rule, self.observe, self.perform)
        with self.assertRaisesRegex(RuntimeError, "RECONCILE"):
            self.bind().serve(Mock(), self.perform)
        session.reconcile(lambda: self.observe("saved"), self.rule.effect)
        self.perform.assert_called_once()
        self.assertFalse(session._actions.pending.exists())

    def test_post_capture_revocation_never_acknowledges_a_gesture(self):
        self.visual_gesture("revoked")
        with self.assertRaisesRegex(RuntimeError, "RECONCILE"):
            self.bind().run("next", self.rule, self.observe, self.perform)

    def test_complete_visual_exchange_releases_the_reservation(self):
        self.visual_gesture()
        self.assertFalse(self.bind()._actions.pending.exists())

    def test_visual_expires_during_final_focus_lookup(self):
        request = {"gesture": {"start": {"x": 500, "y": 500}}, "deadline_ns": 100}

        def exchange(capture, dispatch, active, *, actions):
            with patch("time.monotonic_ns", return_value=10) as now:
                def slow_focus():
                    now.return_value = 110
                    return self.target

                self.current.side_effect = slow_focus
                self.assertFalse(visual._apply(request, dispatch, active, None, actions))

        with patch("project_os_bridge.qa.serve_visual", side_effect=exchange):
            self.session.serve(Mock(), self.perform)
        self.perform.assert_not_called()

    def test_visual_never_dispatches_after_a_redundant_provider_check(self):
        sent = []

        def exchange(capture, dispatch, active, *, actions):
            request = {"gesture": {"start": {"x": 500, "y": 500}}, "deadline_ns": 100}
            with patch("time.monotonic_ns", return_value=10) as now:
                def focus():
                    now.return_value += 50
                    return self.target

                self.current.side_effect = focus
                visual._apply(request, dispatch, active, None, actions)

        with patch("project_os_bridge.qa.serve_visual", side_effect=exchange):
            self.session.serve(Mock(), lambda event: sent.append(time.monotonic_ns()))
        self.assertEqual(sent, [60])

    def test_timing_excludes_provider_checks_from_capture_and_decision(self):
        saved = False
        with patch("time.monotonic_ns", return_value=1) as now:
            def current():
                now.return_value += 10_000_000
                return self.target

            def capture():
                frame = self.observe(saved)
                now.return_value += 1_000_000
                return frame

            def decide(value):
                now.return_value += 2_000_000
                return not value

            def send(value):
                nonlocal saved
                now.return_value += 3_000_000
                saved = True

            self.current.side_effect = current
            timings = self.session.run("measure", Rule("tap", decide, bool), capture, send)
        self.assertEqual(timings["capture_ns"], 1_000_000)
        self.assertEqual(timings["decision_ns"], 2_000_000)
        self.assertEqual(timings["action_ns"], 3_000_000)
        self.assertEqual(timings["effect_ns"], 11_000_000)
        self.assertGreater(timings["elapsed_ns"], sum(v for k, v in timings.items() if k != "elapsed_ns"))

    def test_installed_app_without_sources_cannot_acquire_a_clock(self):
        self.project = Project(self.target.root, None, self.target.profile)
        session = self.bind()
        self.assertEqual(session.limit, "QA_EXTERNAL_ONLY")
        with self.assertRaisesRegex(ValueError, "RECEIPT_MISMATCH"):
            self.bind(verified=self.receipt)
        with self.assertRaisesRegex(ValueError, "CLOCK_UNAVAILABLE"):
            session.serve(Mock(), Mock(), mailbox=Mock())
