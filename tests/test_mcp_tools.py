"""Exercise the MCP handlers against isolated state and synthetic pixels."""

import base64
import io
import json
import sys
import tempfile
import threading
import time
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import frame_buffer
import mcp_server as mcp
import share_state as ss
import win_capture as wc


def synthetic_capture(state, draw_cursor):
    image = Image.new("RGB", (1920, 1080), "white")
    image.paste("red", (880, 460, 1040, 620))
    return image, {
        "label": "Synthetic",
        "mode": state["mode"],
        "orig_width": image.width,
        "orig_height": image.height,
        "cursor": {"in_frame": True, "x": 960, "y": 540},
    }


class MCPToolTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        previews = {
            "LATEST_IMAGE_FILE": root / "latest.jpg",
            "LATEST_TIMELINE_FILE": root / "latest_timeline.jpg",
        }
        stack.enter_context(patch.multiple(
            ss, STATE_DIR=root, STATE_FILE=root / "state.json", UI_PID_FILE=root / "ui.json", **previews
        ))
        stack.enter_context(patch.multiple(mcp, _BUFFER=frame_buffer.RollingFrameBuffer(), **previews))
        self.bar = stack.enter_context(patch.object(mcp, "_launch_share_bar", return_value="synthetic"))
        self.control = stack.enter_context(patch.object(mcp, "current_ui_hwnd", return_value=123))
        self.capture = stack.enter_context(patch.object(wc, "_capture_target", side_effect=synthetic_capture))
        stack.enter_context(patch.object(wc.ImageGrab, "grab", side_effect=AssertionError("real capture")))
        stack.enter_context(patch.object(wc, "_print_window_image", side_effect=AssertionError("real capture")))

    def call(self, name, **args):
        response = mcp._handle_tool_call(name, args)
        self.assertFalse(response.get("isError"))
        content = response["content"]
        info = json.loads(next(item["text"] for item in content if item["type"] == "text"))
        images = [base64.b64decode(item["data"], validate=True) for item in content if item["type"] == "image"]
        return info, images

    def assert_stopped(self):
        status, _ = self.call("get_share_status")
        self.assertFalse(status["active"])
        self.assertEqual(mcp._BUFFER.stats()["buffer_bytes"], 0)
        self.assertFalse(ss.LATEST_IMAGE_FILE.exists())
        self.assertFalse(ss.LATEST_TIMELINE_FILE.exists())
        previous = self.capture.call_count
        for tool in ("get_shared_screen", "get_cursor_region", "get_screen_timeline"):
            self.assertTrue(mcp._handle_tool_call(tool, {})["isError"])
        self.assertEqual(self.capture.call_count, previous)

    def test_start_mirror_and_stop(self):
        self.assert_stopped()
        start, _ = self.call("set_share_target", mode="all")
        self.assertTrue(start["active"])
        self.assertEqual(start["buffer_count"], 1)
        self.bar.assert_called_once()
        self.call("get_shared_screen", include_timeline=True)
        self.assertTrue(ss.LATEST_IMAGE_FILE.exists())
        self.assertTrue(ss.LATEST_TIMELINE_FILE.exists())
        mirror, _ = self.call("show_what_i_saw")
        self.assertTrue(mirror["has_image"])
        self.call("stop_sharing")
        self.assert_stopped()

    def test_pinned_review_preserves_mask_and_time(self):
        st = ss.set_sharing(active=True, mode="all", redaction={"size":[1920,1080],"boxes":[[864,444,1056,636]]})
        now = time.time()
        for n in range(31):
            with patch.object(time, "time", return_value=now-31+n):
                mcp._BUFFER.sample_once(st, force=True)
        with patch.object(time, "time", return_value=now):
            info, (img,) = self.call("review_screen")
        self.assert_masked(img)
        token = info["review_id"]
        self.capture.reset_mock()
        detail, images = self.call("review_screen", review_id=token, seconds_ago=[30,15,0],box=[250,250,750,750])
        self.assertEqual([f["actual_sec"] for f in detail["frames"]], [30,15,0])
        for img in images:
            self.assert_masked(img)
        seen = []
        start = 0
        while start is not None:
            data, images = self.call("review_screen", review_id=token, page_start=start, box=[0,0,200,200])
            seen.extend(f["seq"] for f in data["frames"])
            start = data["next_start"]
        self.assertEqual(seen, list(range(31,0,-1)))
        self.capture.assert_not_called()
        ss.set_sharing(active=False)
        ss.set_sharing(active=True, mode="all")
        with self.assertRaises(RuntimeError):
            self.call("review_screen", review_id=token)

    def test_missing_history_is_not_fabricated(self):
        ss.set_sharing(active=True, mode="all")
        data, images = self.call("review_screen", seconds_ago=[30,15])
        self.assertEqual(images, [])
        self.assertEqual(data["missing_sec"], [30,15])

    def test_native_cursor_crop(self):
        self.call("set_share_target", mode="all")
        info, images = self.call("get_cursor_region", radius=160)
        self.assertFalse(self.capture.call_args.args[1])
        self.assertEqual(info["crop"]["left"], 800)
        self.assertEqual(info["crop"]["top"], 380)
        self.assertEqual(info["cursor"], {"in_frame": True, "x": 160, "y": 160})
        with Image.open(io.BytesIO(images[0])) as img:
            self.assertEqual(img.size, (320, 320))
            self.assertGreater(img.getpixel((160, 160))[0], 240)

    def assert_masked(self, payload, cells=1):
        with Image.open(io.BytesIO(payload)) as img:
            width = img.width // cells
            for cell in range(cells):
                # The central red square must be black, with white context intact.
                center = cell * width + width // 2, img.height // 2
                edge = cell * width + width * 9 // 10, img.height // 2
                self.assertLess(max(img.getpixel(center)), 10)
                self.assertGreater(min(img.getpixel(edge)), 240)

    def test_masks_cover_live_images_history_storyboards_and_disk(self):
        mask = {"size": [1920, 1080], "boxes": [[864, 444, 1056, 636]]}
        ss.set_sharing(active=True, mode="all", redaction=mask)
        status, _ = self.call("get_share_status")
        self.assertEqual(status["mask_count"], 1)
        info, (storyboard,) = self.call("get_screen_timeline", max_frames=1)
        self.assert_masked(storyboard)
        self.assertEqual(storyboard, ss.LATEST_TIMELINE_FILE.read_bytes())
        seq = info["frames"][0]["seq"]

        _, (screen, timeline) = self.call("get_shared_screen", include_timeline=True)
        self.assertEqual(self.capture.call_count, 2)  # Reuse live frame for timeline.
        self.assert_masked(screen)
        self.assert_masked(timeline, cells=2)
        self.assertEqual(screen, ss.LATEST_IMAGE_FILE.read_bytes())
        self.assertEqual(timeline, ss.LATEST_TIMELINE_FILE.read_bytes())

        _, (history,) = self.call("get_screen_timeline", frame_seq=seq)
        self.assert_masked(history)
        self.assertEqual(history, ss.LATEST_IMAGE_FILE.read_bytes())
        _, (crop,) = self.call("get_cursor_region", radius=160)
        self.assert_masked(crop)
        self.assertEqual(crop, ss.LATEST_IMAGE_FILE.read_bytes())

    def test_history_is_inaccessible_after_session_switch(self):
        self.call("set_share_target", mode="all")
        info, _ = self.call("get_screen_timeline", max_frames=1)
        seq = info["frames"][0]["seq"]
        self.call("get_screen_timeline", frame_seq=seq)
        # Simulate the UI switching before the next background sample.
        ss.set_sharing(active=True, mode="all")
        stale = mcp._handle_tool_call("get_screen_timeline", {"frame_seq": seq})
        self.assertTrue(stale["isError"])
        self.assertFalse(ss.LATEST_IMAGE_FILE.exists())
        fresh, _ = self.call("get_screen_timeline", max_frames=1)
        self.assertGreater(fresh["frames"][0]["seq"], seq)

    def test_lost_target_clears_session_and_previews(self):
        self.call("set_share_target", mode="all")
        self.call("get_shared_screen", include_timeline=True)
        self.capture.side_effect = wc.TargetUnavailable("source gone")
        with self.assertRaisesRegex(wc.TargetUnavailable, "source gone"):
            self.call("get_screen_timeline")
        self.assert_stopped()
        self.assertIn("source gone", ss.read_state()["last_error"])

    def test_invalid_target_fails_closed(self):
        with patch.object(wc, "list_monitors", return_value=[]):
            with self.assertRaises(RuntimeError):
                self.call("set_share_target", mode="monitor", monitor_index=9)
        self.capture.assert_not_called()
        self.capture.side_effect = wc.TargetUnavailable("unavailable at start")
        with self.assertRaises(wc.TargetUnavailable):
            self.call("set_share_target", mode="all")
        self.assert_stopped()

    def test_mask_size_change_stops_sharing(self):
        ss.set_sharing(active=True, mode="all", redaction={"size": [800, 600], "boxes": [[1, 2, 3, 4]]})
        with self.assertRaises(wc.TargetUnavailable):
            self.call("get_cursor_region")
        self.assert_stopped()

    def test_missing_bar_blocks_direct_request_before_capture(self):
        self.call("set_share_target", mode="all")
        self.control.return_value = 0
        self.capture.reset_mock()
        with self.assertRaises(wc.TargetUnavailable):
            self.call("get_cursor_region")
        self.capture.assert_not_called()
        self.assert_stopped()

    def test_worker_clears_after_ui_disappears_even_during_long_interval(self):
        ss.update_settings(interval_ms=5000, adaptive_sampling=False)
        ss.set_sharing(active=True, mode="all")
        done = threading.Event()
        with patch.object(mcp, "_STOP_EVENT", done):
            worker = threading.Thread(target=mcp._background_capture_loop, daemon=True)
            worker.start()
            try:
                deadline = time.monotonic() + 3
                while not ss.read_state()["buffer_count"] and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertGreater(ss.read_state()["buffer_bytes"], 0)
                self.control.return_value = 0
                while ss.read_state()["active"] and time.monotonic() < deadline:
                    time.sleep(0.02)
            finally:
                done.set()
                worker.join(3)
            self.assertFalse(worker.is_alive())
            self.assert_stopped()
            self.assertEqual(self.capture.call_count, 1)


if __name__ == "__main__":
    unittest.main()
