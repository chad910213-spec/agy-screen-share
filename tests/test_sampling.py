"""Time and pointer fixtures for the capture scheduler and mask geometry."""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import sampling
from redaction import apply_redaction, source_box


class SamplingTests(unittest.TestCase):
    def setUp(self):
        self.st = dict(mode="monitor", identity={"bounds": [-100, 0, 0, 200]},
                       interval_ms=800, adaptive_sampling=True)
        self.plan = sampling.SamplingPlan(self.st)
        self.mouse = patch.object(sampling._user32, "GetAsyncKeyState", return_value=0)
        self.keys = self.mouse.start()
        self.addCleanup(self.mouse.stop)
        self.pointer = patch.object(sampling.win_capture, "get_cursor_screen_pos", return_value=(-50, 100))
        self.pos = self.pointer.start()
        self.addCleanup(self.pointer.stop)

    def test_idle_and_motion(self):
        for _ in range(6):
            now = self.plan.due
            self.assertEqual(self.plan.poll(self.st, now), "interval")
            self.plan.sampled(now, False, "interval")
        self.assertAlmostEqual(self.plan.due - now, 3)
        self.pos.return_value = (10, 50)
        self.assertIsNone(self.plan.poll(self.st, now + 0.4))
        self.pos.return_value = (-80, 50)
        self.assertEqual(self.plan.poll(self.st, now + 0.5), "interval")

    def test_fast_demo_does_not_slow_during_a_short_wait(self):
        plan = sampling.SamplingPlan(dict(self.st, interval_ms=200))
        for i in range(149):
            plan.sampled(i * 0.2, False, "interval")
            self.assertAlmostEqual(plan.due, (i+1) * 0.2)
        plan.sampled(30, False, "interval")
        self.assertAlmostEqual(plan.due, 30.4)
        plan.sampled(30.4, True, "interval")
        self.assertAlmostEqual(plan.due, 30.6)

    def test_click_and_follow_up(self):
        self.plan.poll(self.st, 0)
        self.plan.sampled(0, True, "interval")
        self.keys.return_value = 0x8000
        self.assertIsNone(self.plan.poll(self.st, 0.05))
        self.keys.return_value = 0
        self.assertEqual(self.plan.poll(self.st, 0.2), "click")
        self.plan.sampled(0.2, True, "click")
        self.assertEqual(self.plan.poll(self.st, 0.4), "interval")

    def test_ignore_click_outside_source_or_over_other_window(self):
        self.pos.return_value = (10, 50)
        self.plan.poll(self.st, 0)
        self.plan.sampled(0, True, "interval")
        self.keys.return_value = 0x8000
        self.assertIsNone(self.plan.poll(self.st, 0.3))
        with patch.object(sampling._user32, "WindowFromPoint", return_value=34), \
                patch.object(sampling._user32, "GetAncestor", return_value=8):
            self.assertFalse(sampling._in_source({"mode": "window", "hwnd": 7}, (10, 20)))
            self.assertTrue(sampling._in_source({"mode": "window", "hwnd": 8}, (10, 20)))

    def test_fixed_mode_does_not_poll_mouse(self):
        self.st.update(adaptive_sampling=False)
        plan = sampling.SamplingPlan(self.st)
        for _ in range(10):
            now = plan.due
            self.assertEqual(plan.poll(self.st, now), "interval")
            plan.sampled(now, False, "interval")
            self.assertAlmostEqual(plan.due - now, 0.8)
        self.keys.assert_not_called()
        self.pos.assert_not_called()


class MaskTests(unittest.TestCase):
    def test_drag_backwards_clip_and_round_outwards(self):
        box = source_box((7, 2), (1, -1), (3, 3), (10, 10))
        self.assertEqual(box, [3, 0, 10, 7])
        self.assertIsNone(source_box((1, 1), (1, 2), (3, 3), (10, 10)))
        image = Image.new("RGB", (10, 10), "white")
        apply_redaction(image, {"size": [10, 10], "boxes": [box, [0, 9, 1, 10]]})
        self.assertEqual(image.getpixel((3, 6)), (0, 0, 0))
        self.assertEqual(image.getpixel((0, 9)), (0, 0, 0))
        self.assertEqual(image.getpixel((2, 6)), (255, 255, 255))

    def test_invalid_mask_is_never_ignored(self):
        for boxes in ([], [[0, 0, 11, 10]], [[2, 0, 1, 2]], [[1.1, 2, 3, 4]], [None]):
            with self.assertRaises(ValueError):
                apply_redaction(Image.new("RGB", (10, 10)), {"size": [10, 10], "boxes": boxes})
