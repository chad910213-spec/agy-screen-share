"""Synthetic frames only. Never acquire desktop pixels in these tests."""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import frame_buffer as fb


class FrameBufferTests(unittest.TestCase):
    def setUp(self):
        self.state = {"active": True, "mode": "monitor", "monitor_index": 1, "session_id": "A"}
        self.buf = fb.RollingFrameBuffer()
        self.background = Image.new("RGB", (320, 180), "black")
        self.now = 1_700_000_000.0
        clock = patch.object(fb.time, "time", side_effect=lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        capture = patch.object(fb, "capture_target", return_value=(self.background, {}))
        self.capture = capture.start()
        self.addCleanup(capture.stop)

    def test_598_second_continuous_playback(self):
        self.buf.configure(max_frames=1000, max_age_sec=600, max_bytes=512*1024**2)
        for i in range(2990):
            self.now += 0.2
            self.buf.sample_once(self.state, force=True, captured=(self.background, {}))
        self.assertEqual(len(self.buf.get_recent(600, 9)), 9)
        seen = []
        cursor = 0
        while cursor is not None:
            frames, cursor = self.buf.page(self.state, cursor)
            seen.extend(f.seq for f in reversed(frames))
        self.assertEqual(seen, list(range(2990,1990,-1)))
        self.assertAlmostEqual(self.buf.stats()["buffer_span_sec"],199.8)

    def test_local_flash_preserved_among_unchanged_frames(self):
        flash = self.background.copy()
        flash.paste("white", (100, 80, 120, 90))
        # Only two of 576 fingerprint cells change significantly. The full
        # image mean changes by <1, below the default threshold of 1.6.
        for i in range(8):
            self.now += 0.5
            image = flash if i == 2 else self.background
            self.assertTrue(self.buf.sample_once(
                self.state, force=i not in (2, 3), captured=(image, {})
            ))
        self.capture.assert_not_called()
        self.assertEqual([f.seq for f in self.buf.get_recent(max_frames=1)], [8])
        self.assertEqual([f.seq for f in self.buf.get_recent(max_frames=2)], [1, 8])
        self.assertEqual([f.seq for f in self.buf.get_recent(max_frames=3)], [1, 3, 8])

    def test_click_heartbeat_and_storyboard(self):
        self.assertTrue(self.buf.sample_once(self.state))
        self.now += 1
        self.assertFalse(self.buf.sample_once(self.state))
        self.assertFalse(self.buf.stats()["last_sample_changed"])
        self.now += 2
        self.assertTrue(self.buf.sample_once(self.state))
        self.assertFalse(self.buf.stats()["last_sample_changed"])
        self.now += 0.2
        self.assertTrue(self.buf.sample_once(self.state, trigger="click"))
        self.assertTrue(self.buf.stats()["last_sample_changed"])
        self.now += 0.2
        self.assertTrue(self.buf.sample_once(self.state, force=True))
        self.assertFalse(self.buf.stats()["last_sample_changed"])
        frames = self.buf.get_recent(max_frames=3, state=self.state)
        self.assertEqual([f.seq for f in frames], [1, 3, 4])
        _, _, _, metadata = fb.compose_storyboard(frames)
        self.assertEqual(metadata[1]["trigger"], "click")

    def test_repeated_clicks_leave_room_for_visual_result(self):
        for trigger in ["interval", "click", "click", "click"]:
            self.now += 0.2
            self.buf.sample_once(self.state, trigger=trigger)
        self.now += 0.2
        self.buf.sample_once(self.state, captured=(Image.new("RGB", (320, 180), "white"), {}))
        self.now += 0.2
        self.buf.sample_once(self.state)
        frames = self.buf.get_recent(max_frames=4)
        self.assertEqual(frames[1].trigger, "click")
        self.assertEqual([f.seq for f in frames[2:]], [5, 6])

    def test_jpeg_byte_budget_and_live_limits(self):
        self.buf.sample_once(self.state)
        size = len(self.buf.get_by_seq(1).jpeg_bytes)
        self.assertEqual(self.buf.stats()["buffer_max_bytes"], 128 * 1024 * 1024)
        self.buf.configure(max_frames=20)
        for i in range(21):
            self.buf.sample_once(self.state, force=True)
        self.assertEqual(self.buf.stats()["buffer_bytes"], size * 20)
        self.buf.configure(max_bytes=2 * size)
        self.assertEqual(self.buf.stats()["buffer_count"], 2)
        self.assertEqual(self.buf.stats()["buffer_bytes"], size * 2)
        self.assertTrue(self.buf.sample_once(self.state, force=True))
        self.assertEqual([f.seq for f in self.buf.get_recent()], [22, 23])
        self.buf.configure(max_bytes=size - 1)
        self.assertFalse(self.buf.sample_once(self.state, force=True))
        self.assertEqual(self.buf.stats()["buffer_bytes"], 0)
        self.assertTrue(self.buf.stats()["last_error"])

    def test_expiry_by_sequence_and_clear(self):
        self.buf = fb.RollingFrameBuffer(max_age_sec=10)
        self.buf.sample_once(self.state)
        self.now += 11
        self.assertIsNone(self.buf.get_by_seq(1, state=self.state))
        self.assertEqual(self.buf.stats()["buffer_bytes"], 0)
        self.buf.sample_once(self.state)
        self.buf.clear()
        self.assertEqual(self.buf.stats()["buffer_bytes"], 0)
        self.assertFalse(self.buf.stats()["last_sample_changed"])

    def test_session_and_target_isolation(self):
        self.buf.sample_once(self.state)
        next_session = dict(self.state, session_id="B")
        for other in [next_session, dict(self.state, active=False), dict(self.state, monitor_index=2)]:
            self.assertFalse(self.buf.get_recent(state=other))
            self.assertIsNone(self.buf.get_by_seq(1, state=other))
            self.assertEqual(self.buf.stats(state=other)["buffer_bytes"], 0)
        self.assertEqual(self.buf.stats(state=self.state)["buffer_count"], 1)
        self.buf.sample_once(next_session)
        self.assertIsNone(self.buf.get_by_seq(1))
        self.assertIsNone(self.buf.get_by_seq(2, state=self.state))
        self.assertEqual(self.buf.stats(state=next_session)["buffer_count"], 1)

    def test_stop_during_capture_does_not_restore_frame(self):
        def interrupted(*args, **kwargs):
            self.buf.clear()
            return self.background, {}

        self.capture.side_effect = interrupted
        self.assertFalse(self.buf.sample_once(self.state))
        self.assertEqual(self.buf.stats()["buffer_count"], 0)

    def test_target_loss_propagates(self):
        self.capture.side_effect = fb.TargetUnavailable("window closed")
        with self.assertRaises(fb.TargetUnavailable):
            self.buf.sample_once(self.state)


if __name__ == "__main__":
    unittest.main()
