"""Behavioral checks for a preflight with no package-specific inputs."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import numpy as np

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[2] / 'tools'), *sys.path]):
    import qa_preflight as pf


def screen(selected, count=3, content=True):
    image = np.zeros((320, 180, 3), dtype=np.int16)
    if content:
        image[30:150, 10:90] = (selected * 100 % 255, 90, 70)
    for i, area in enumerate(np.array_split(image[285:305], count, axis=1)):
        x = area.shape[1] // 2
        area[1:10, x-4:x+4] = 230
        area[15:19, x-9:x+9] = 180
        if selected == i:
            area[:12, x-13:x+13] = (80, 170, 130)
    return image


class Navigation(unittest.TestCase):
    def test_detects_layout_and_selected_cell_from_pixels(self):
        for count in (3, 4, 5):
            for i in range(count):
                with self.subTest(count=count, i=i):
                    tabs = pf.tab_strip(screen(i, count))
                    self.assertEqual((tabs.selected, tabs.count), (i, count))
                    x, y = tabs.point(i, 320)
                    self.assertEqual(x * count // 1000, i)
                    self.assertLess(285, y * 320 // 1000)
                    self.assertGreater(305, y * 320 // 1000)

    def test_no_selection_or_uniform_image_is_not_actionable(self):
        self.assertIsNone(pf.tab_strip(screen(-1)))
        self.assertIsNone(pf.tab_strip(np.zeros((200, 160, 3), dtype=np.int16)))

    def test_delayed_content_verifies_one_transition_per_tap_and_return(self):
        class Fake:
            image = screen(1)
            sent = 0
            sequence = []
            def send(self, point):
                self.sent += 1
                self.destination = point[0] * 3 // 1000
                self.sequence.append(self.destination)
            def observe(self):
                self.image = screen(self.destination)
            def record(self, event, **fields):
                pass
        session = Fake()
        report = pf.visit_tabs(session, lambda *args: True)
        self.assertEqual(session.sent, 3)
        self.assertEqual(session.sequence[-1], 1)
        self.assertEqual(set(session.sequence), {0, 1, 2})
        self.assertTrue(report["returned"])

    def test_wrong_tab_and_unchanged_content_both_fail(self):
        from unittest.mock import Mock
        for actual, content in [(2, True), (0, False)]:
            with self.subTest(actual=actual):
                session = Mock(image=screen(1, content=content))
                def send(_):
                    session.image = screen(actual, content=content)
                session.send.side_effect = send
                with self.assertRaisesRegex(pf.Inconclusive, "destination_unverified"):
                    pf.visit_tabs(session, lambda *args: True)
                session.send.assert_called_once()

    def test_reuse_requires_both_similar_context_and_visible_control(self):
        action = {"x": 500, "y": 910}
        scene = screen(1)
        rule = pf.Cue(scene, screen(2), action)
        self.assertTrue(rule.matches(scene.copy()))
        self.assertFalse(rule.matches(screen(2)))
        scene = scene.copy()
        scene[280:, 72:108] = 0
        self.assertFalse(rule.matches(scene))

    def test_small_text_is_grounded_against_strokes_near_hint(self):
        for background, ink in ((0, 248), (248, 0)):
            img = np.full((300, 160, 3), background, dtype=np.int16)
            self.assertIsNone(pf.text_center(img, 500, 500))
            img[137:144, 64:96:2] = ink
            x, y = pf.text_center(img, 500, 500)
            self.assertLess(abs(x - 500), 15)
            self.assertTrue(137 <= round(y * 300 / 1000) < 144)

    def test_trailing_control_must_be_separate_from_switch(self):
        img = np.zeros((300, 160, 3), dtype=np.int16)
        img[110:116, 40:70] = 210
        img[110:116, 125:134] = 210
        img[110:116, 146:152] = 210
        self.assertIsNone(pf.disclosure(img))
        img[110:116, 146:152] = 0
        for row, col in enumerate((0, 1, 2, 1, 0)):
            img[110+row, 146+col] = 230
        self.assertIsNotNone(pf.disclosure(img))

    def test_missing_back_control_never_confirms_nested_view(self):
        self.assertIsNone(pf.back_arrow(screen(2)))

    def test_target_search_is_relative_and_does_not_assume_a_theme(self):
        y, x = np.indices((240, 160))
        for cx, cy in ((40, 75), (94, 140), (80, 120)):
            for sign in (1, -1):
                dist = np.hypot(y - cy, x - cx)
                mask = (dist < 10) & (dist > 6)
                image = np.repeat((120 + 115 * sign * mask[:, :, None]), 3, axis=2)
                point = pf.nearby_target(image, (500, 450))
                self.assertIsNotNone(point)
                self.assertAlmostEqual(point[0] * 160 / 1000, cx, delta=2)
                self.assertAlmostEqual(point[1] * 240 / 1000, cy, delta=2)

    def test_no_marker_on_a_single_edge_or_small_images(self):
        edge = np.zeros((200, 160, 3), dtype=np.int16)
        edge[:, :100] = 255
        self.assertIsNone(pf.nearby_target(edge, (550, 500)))
        self.assertIsNone(pf.nearby_target(edge[:7, :7], (500, 500)))

    def test_contrast_in_color_survives_equal_brightness(self):
        y, x = np.indices((200, 150))
        r = np.hypot(x-70, y-110)
        image = np.zeros((200, 150, 3), dtype=np.int16)
        image[:, :] = (230, 0, 0)
        image[(r >= 5) & (r <= 9)] = (0, 0, 230)
        self.assertTrue((image.mean(axis=2) == image.mean(axis=2)[0, 0]).all())
        px, py = pf.nearby_target(image, (490, 500))
        self.assertAlmostEqual(px * 150 / 1000, 70, delta=2)
        self.assertAlmostEqual(py * 200 / 1000, 110, delta=2)

    def test_moving_target_requires_disappearance_and_a_single_reappearance(self):
        empty = np.zeros((220, 160, 3), dtype=np.int16)
        start = empty.copy()
        start[100:120, 70:90] = (90, 160, 248)
        cue = pf.MovingTarget(start, (500, 500))
        self.assertIsNone(cue.find(start))
        self.assertIsNone(cue.find(empty))
        moved = empty.copy()
        moved[32:52, 110:130] = (90, 160, 248)
        self.assertIsNone(cue.find(start + moved))
        x, y = cue.find(moved)
        self.assertAlmostEqual(x * 160 / 1000, 120, delta=3)
        self.assertAlmostEqual(y * 220 / 1000, 42, delta=3)
        self.assertIsNone(cue.find(empty[1:]))

    def test_sparse_crossings_and_clutter_are_not_circular_targets(self):
        field = np.zeros((240, 160, 3), dtype=np.int16)
        field[:, 32::24] = 235
        field[13::24] = 235
        self.assertIsNone(pf.nearby_target(field, (500, 500)))
        noise = np.random.default_rng(21).integers(0, 256, size=field.shape, dtype=np.int16)
        self.assertIsNone(pf.nearby_target(noise, (500, 500)))
