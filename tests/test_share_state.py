"""Exercise real Windows file locking using isolated, synthetic session data."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import share_state as ss


def isolated_state(directory: Path):
    return patch.multiple(
        ss,
        STATE_DIR=directory,
        STATE_FILE=directory / "share_state.json",
        LATEST_IMAGE_FILE=directory / "latest.jpg",
        LATEST_TIMELINE_FILE=directory / "latest_timeline.jpg",
    )


def write_requests(directory: Path, count: int) -> None:
    with isolated_state(directory):
        for _ in range(count):
            ss.request_open_viewer()


class ShareStateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        paths = isolated_state(Path(tmp.name))
        paths.start()
        self.addCleanup(paths.stop)

    def test_settings_persist_without_resetting_session(self):
        initial = ss.set_sharing(active=True, mode="monitor", identity={"device": "display1"})
        self.assertTrue(initial["adaptive_sampling"])
        self.assertEqual(initial["buffer_max_mb"], 128)
        ss.update_settings(buffer_max_mb=-1, adaptive_sampling=False)
        current = ss.read_state()
        self.assertEqual(current["identity"], {"device": "display1"})
        self.assertEqual(current["session_id"], initial["session_id"])
        self.assertFalse(current["adaptive_sampling"])
        self.assertEqual(current["buffer_max_mb"], 16)
        self.assertEqual(ss.update_settings(buffer_max_mb=2000)["buffer_max_mb"], 1024)
        self.assertEqual(ss.update_settings(interval_ms=50)["interval_ms"], 50)
        self.assertEqual(ss.update_settings(interval_ms=10)["interval_ms"], 50)

    def test_stop_clears_previews_and_invalidates_delayed_writes(self):
        sid = ss.set_sharing(active=True, mode="all")["session_id"]
        image = ss.record_capture(b"one", session_id=sid)
        timeline = ss.record_timeline(b"two", session_id=sid)
        ss.update_buffer_stats(3, 1.2, session_id=sid, buffer_bytes=123, last_error="error")
        self.assertEqual(image.read_bytes(), b"one")
        self.assertEqual(timeline.read_bytes(), b"two")
        self.assertEqual(ss.read_state()["buffer_bytes"], 123)
        self.assertEqual(ss.read_state()["last_error"], "error")
        stopped = ss.stop_sharing(session_id=sid)
        self.assertFalse(stopped["active"])
        self.assertFalse(stopped["last_sent_path"])
        self.assertFalse(stopped["last_sent_summary"])
        self.assertEqual(stopped["last_sent_at"], 0)
        self.assertEqual(stopped["capture_count"], 0)
        self.assertEqual(stopped["buffer_count"], 0)
        self.assertEqual(stopped["buffer_bytes"], 0)
        with self.assertRaises(RuntimeError):
            ss.record_capture(b"late", session_id=sid)
        self.assertFalse(image.exists())
        self.assertFalse(timeline.exists())

    def test_switch_even_to_same_target_has_fresh_session(self):
        sid = ss.set_sharing(active=True, mode="all")["session_id"]
        ss.record_timeline(b"prior", session_id=sid)
        current = ss.set_sharing(active=True, mode="all")
        self.assertNotEqual(sid, current["session_id"])
        self.assertFalse(ss.LATEST_TIMELINE_FILE.exists())
        ss.update_buffer_stats(99, 300, session_id=sid, buffer_bytes=100)
        ss.stop_sharing(session_id=sid, last_error="delayed")
        with self.assertRaises(RuntimeError):
            ss.record_timeline(b"late", session_id=sid)
        self.assertEqual(current, ss.read_state())
        self.assertFalse(ss.LATEST_TIMELINE_FILE.exists())

    def test_masked_session_must_stop_before_switch(self):
        current = ss.set_sharing(active=True, mode="all", redaction={"left": 1})
        with self.assertRaisesRegex(RuntimeError, "遮罩"):
            ss.set_sharing(active=True, mode="all")
        self.assertEqual(ss.read_state(), current)
        self.assertEqual(ss.stop_sharing()["redaction"], {})
        self.assertTrue(ss.set_sharing(active=True, mode="all")["active"])

    def test_legacy_active_state_cannot_resume_without_session(self):
        legacy = {"active": True, "interval_ms": 500, "last_sent_path": "old.jpg", "last_sent_at": 42}
        ss.STATE_FILE.write_text(json.dumps(legacy), encoding="utf-8")
        state = ss.read_state()
        self.assertFalse(state["active"])
        self.assertEqual(state["interval_ms"], 500)
        self.assertFalse(state["last_sent_path"])
        self.assertFalse(state["last_sent_at"])

    def test_locked_preview_blocks_new_share_but_not_stop(self):
        sid = ss.set_sharing(active=True, mode="all")["session_id"]
        ss.record_capture(b"locked", session_id=sid)
        with ss.LATEST_IMAGE_FILE.open("rb"):
            stopped = ss.stop_sharing()
            self.assertFalse(stopped["active"])
            self.assertIn("latest.jpg", stopped["last_error"])
            with self.assertRaises(RuntimeError):
                ss.set_sharing(active=True, mode="all")
        self.assertFalse(ss.read_state()["active"])
        self.assertTrue(ss.set_sharing(active=True, mode="all")["active"])
        self.assertFalse(ss.LATEST_IMAGE_FILE.exists())

    def test_serialized_thread_and_process_writes(self):
        sid = ss.set_sharing(active=True, mode="all")["session_id"]
        with ProcessPoolExecutor(max_workers=2) as processes, ThreadPoolExecutor(max_workers=3) as threads:
            requests = [processes.submit(write_requests, ss.STATE_DIR, 20) for _ in range(2)]
            records = [threads.submit(ss.record_capture, b"synthetic", session_id=sid) for _ in range(20)]
            for task in requests + records:
                task.result(timeout=15)
        state = ss.read_state()
        self.assertEqual(state["open_viewer_req"], 40)
        self.assertEqual(state["capture_count"], 20)
        self.assertFalse(list(ss.STATE_DIR.glob("*.tmp")))


if __name__ == "__main__":
    unittest.main()
