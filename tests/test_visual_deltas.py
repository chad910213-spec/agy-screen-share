"""Synthetic visual changes only. Do not capture anything from the desktop."""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import frame_buffer as fb


class VisualDeltaTests(unittest.TestCase):
    def setUp(self):
        self.now = 1_700_000_000.0
        clock = patch.object(fb.time, "time", side_effect=lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        self.st = {"active": True, "session_id": "demo", "mode": "window", "hwnd": 5}
        self.buf = fb.RollingFrameBuffer(max_age_sec=10)
        self.bg = Image.new("RGB", (1920, 1080), (12, 12, 12))

    def push(self, image, cursor=None, trigger="interval"):
        self.now += 0.2
        return self.buf.sample_once(self.st, trigger=trigger, captured=(image, {"cursor": cursor}))

    def test_color_only_flash_at_1080p(self):
        # Red and green below give identical grayscale values in Pillow.
        old, new = self.bg.copy(), self.bg.copy()
        box = (1764, 960, 1776, 972)
        old.paste((255, 0, 0), box)
        new.paste((0, 130, 0), box)
        self.assertEqual(old.crop(box).convert("L").tobytes(), new.crop(box).convert("L").tobytes())
        self.assertTrue(self.push(old))
        self.assertTrue(self.push(new))
        alert = self.buf.latest_frame(state=self.st)
        self.assertGreater(alert.changed_pct, 0)
        self.assertLess(alert.changed_pct, 1)
        self.assertFalse(alert.transient)
        l, t, r, b = alert.focus_box
        self.assertTrue(0 <= l < 919 < r <= 1000 and 0 <= t < 889 < b <= 1000)
        self.assertGreaterEqual(r-l, 240)
        self.assertGreaterEqual(b-t, 160)
        self.assertTrue(self.push(old))
        self.assertTrue(alert.transient)
        row = fb.compose_storyboard([alert])[-1][0]
        self.assertEqual(row["focus_box"], alert.focus_box)
        self.assertTrue(row["transient"])

    def test_banner_reverts_while_unrelated_area_moves(self):
        msg = self.bg.copy()
        msg.paste("white", (720, 840, 1190, 915))
        msg.paste("white", (40, 30, 58, 48))
        after = self.bg.copy()
        after.paste("blue", (40, 30, 580, 430))
        self.push(self.bg)
        self.push(msg)
        self.push(after)
        start, banner, end = self.buf.frames_since(self.st)
        self.assertIsNone(start.focus_box)
        self.assertTrue(banner.transient)
        l, t, r, b = banner.focus_box
        self.assertTrue(100 < l <= 375 and 500 < t <= 777 and r >= 620 and b >= 848)
        self.assertFalse(end.transient)

    def test_noise_pointer_and_sustained_change_are_not_flashes(self):
        left = {"in_frame": True, "x": 40, "y": 40}
        right = {"in_frame": True, "x": 1500, "y": 600}
        old = self.bg.copy()
        old.paste("red", (40, 40, 55, 66))
        new = self.bg.copy()
        new.paste("red", (1500, 600, 1515, 626))
        self.push(old, left)
        self.push(new, right)
        self.push(old, left)
        self.assertTrue(all(f.focus_box is None and not f.transient for f in self.buf.frames_since(self.st)))
        noisy = old.copy()
        noisy.putpixel((1000, 480), (255, 255, 255))
        self.assertFalse(self.push(noisy, left))
        self.push(Image.new("RGB", old.size, "white"), left)
        previous = self.buf.latest_frame(state=self.st)
        self.assertEqual(previous.changed_pct, 100.0)
        self.now += 2
        self.push(old, left)
        self.assertFalse(previous.transient)

    def test_window_selection_is_inclusive_private_and_respects_expiry(self):
        self.push(self.bg)
        first = self.now
        self.push(self.bg, trigger="click")
        second = self.now
        self.push(self.bg, trigger="click")
        result = self.buf.frames_since(self.st, seconds=second-first, now=second)
        self.assertEqual([f.seq for f in result], [1, 2])
        for change in ({"session_id": "other"}, {"hwnd": 9}, {"active": False}):
            self.assertEqual(self.buf.frames_since({**self.st, **change}), [])
        self.now += 11
        self.assertEqual(self.buf.frames_since(self.st, seconds=30, now=second), [])

    def test_no_reversal_across_sessions(self):
        self.push(self.bg)
        self.push(Image.new("RGB", self.bg.size, "white"))
        held = self.buf.latest_frame(state=self.st)
        self.st = dict(self.st, session_id="next")
        self.push(self.bg)
        self.assertFalse(held.transient)
        self.assertEqual(self.buf.latest_frame(state=self.st).changed_pct, 0)
