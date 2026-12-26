import unittest
from unittest.mock import Mock, patch

from project_os_bridge.expo import ExpoSession
from project_os_bridge.visual import PNG


class ExpoTests(unittest.TestCase):
    def setUp(self):
        self.driver = Mock(session_id="one", current_package="org.example.qa")
        self.receipt = dict(stage="qa", platform="android", kind="apk", package="org.example.qa")
        self.authorized = Mock(return_value=True)
        self.session = ExpoSession(self.driver, self.receipt, self.authorized)

    def test_disallow_release_and_updates(self):
        for change in ({"stage": "release"}, {"kind": "update"}):
            with self.assertRaises(ValueError):
                ExpoSession(self.driver, self.receipt | change, self.authorized)

    def test_form_validation_then_navigation(self):
        field, button = Mock(), Mock()
        state = {"text": "", "screen": "form"}
        field.send_keys.side_effect = lambda value: state.update(text=value)
        button.click.side_effect = lambda: state.update(
            screen="Done" if len(state["text"]) >= 3 else "Too short")

        def find(strategy, name):
            if (strategy, name) == ("id", "alias"):
                return [field]
            if (strategy, name) == ("accessibility id", "Continue"):
                return [button]
            return [Mock()] if name == state["screen"] else []

        self.driver.find_elements.side_effect = find
        for value, result in (("x", "Too short"), ("demo", "Done")):
            self.session.write(("id", "alias"), value)
            self.session.tap(("accessibility id", "Continue"))
            self.session.wait(("accessibility id", result), timeout=.5)
        self.assertEqual(state, {"text": "demo", "screen": "Done"})
        self.assertEqual(field.clear.call_count, 2)

    def test_focus_loss_after_lookup_requires_new_binding(self):
        item = Mock()

        def lose_focus(*args):
            self.driver.current_package = "another.app"
            return [item]

        self.driver.find_elements.side_effect = lose_focus
        with self.assertRaises(RuntimeError):
            self.session.tap(("id", "next"))
        item.click.assert_not_called()
        self.driver.current_package = self.receipt["package"]
        self.assertFalse(self.session.active())
        self.assertTrue(ExpoSession(self.driver, self.receipt, self.authorized).active())

    def test_ambiguous_and_expired_selectors_do_not_act(self):
        self.driver.find_elements.return_value = [Mock(), Mock()]
        with self.assertRaises(ValueError):
            self.session.tap(("id", "next"))
        self.driver.find_elements.return_value = []
        with self.assertRaises(TimeoutError):
            self.session.wait(("id", "next"), timeout=.01)
        self.driver.session_id = "two"
        self.assertFalse(self.session.active())

    def test_disconnected_observation_requires_new_binding(self):
        item = Mock()
        self.driver.find_elements.return_value = [item]
        for operation in (self.driver.find_elements, item.is_displayed):
            with self.subTest(operation=operation):
                session = ExpoSession(self.driver, self.receipt, self.authorized)
                operation.side_effect = ConnectionError("private driver error")
                with self.assertRaisesRegex(RuntimeError, "^EXPO_OBSERVATION_LOST$"):
                    session.tap(("id", "next"))
                operation.side_effect = None
                self.assertFalse(session.active())
                with self.assertRaisesRegex(RuntimeError, "EXPO_SESSION_LOST"):
                    session.tap(("id", "next"))
                item.click.assert_not_called()
                ExpoSession(self.driver, self.receipt, self.authorized).tap(("id", "next"))
                item.click.assert_called_once()
                item.click.reset_mock()

    def test_empty_observation_keeps_binding(self):
        item = Mock()
        self.driver.find_elements.side_effect = [[], [item]]
        self.session.tap(("id", "next"))
        item.click.assert_called_once()
        self.assertTrue(self.session.active())

    def test_uncertain_action_is_not_retried(self):
        item = Mock()
        item.click.side_effect = TimeoutError
        self.driver.find_elements.return_value = [item]
        with self.assertRaisesRegex(RuntimeError, "UNCONFIRMED"):
            self.session.tap(("id", "next"))
        self.assertFalse(self.session.active())
        item.click.assert_called_once()

    @patch("project_os_bridge.expo.serve_visual")
    def test_visual_uses_existing_channel_and_revocation_disarms_gesture(self, visual):
        capture, apply = Mock(return_value=PNG), Mock()

        def exchange(frame, gesture, active):
            self.assertTrue(active())
            self.assertEqual(frame(), PNG)
            self.authorized.return_value = False
            gesture({"start": {"x": 100, "y": 200}})

        visual.side_effect = exchange
        with self.assertRaises(RuntimeError):
            self.session.serve(capture, apply)
        apply.assert_not_called()
        self.assertFalse(self.session.active())
