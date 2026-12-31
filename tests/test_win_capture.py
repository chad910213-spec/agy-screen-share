"""Synthetic capture tests. These never query the desktop for pixels."""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import win_capture as wc


class CaptureTests(unittest.TestCase):
    def mock(self, module, name, **kwargs):
        p = patch.object(module, name, **kwargs)
        self.addCleanup(p.stop)
        return p.start()

    def setUp(self):
        self.grab = self.mock(wc.ImageGrab, "grab", return_value=Image.new("RGB", (100, 80), "red"))
        self.print_window = self.mock(wc, "_print_window_image", return_value=self.grab.return_value)
        self.cursor = self.mock(wc, "get_cursor_screen_pos", return_value=(-80, 30))
        self.user32 = self.mock(wc, "user32")
        self.user32.IsIconic.return_value = False
        self.user32.GetWindowTextLengthW.return_value = 0
        self.mock(wc, "_is_cloaked", return_value=False)
        self.mock(wc, "_window_rect", return_value=(-100, 0, 0, 80))
        window_id = {"pid": 1, "thread": 42, "class": "Test", "hwnd": 99}
        self.window = {"mode": "window", "hwnd": 99, "title": "App", "identity": window_id}
        self.owner = self.mock(wc, "_window_identity", return_value=window_id)
        monitor_id = {"hmonitor": 20, "device": "Test", "device_path": "123", "bounds": [-100, 0, 0, 80]}
        self.monitor = {"mode": "monitor", "monitor_index": 2, "identity": monitor_id}
        self.displays = self.mock(wc, "list_monitors", return_value=[{"index": 2, "identity": monitor_id}])

    def test_unverified_target_is_never_captured(self):
        for state in ({}, {"mode": "invalid"}, {"mode": "window", "hwnd": 99},
                      {"mode": "monitor", "monitor_index": 2}):
            with self.subTest(state=state), self.assertRaises(wc.TargetUnavailable):
                wc.capture_target(state)
        self.grab.assert_not_called()
        self.print_window.assert_not_called()

    def test_missing_or_replaced_monitor_never_falls_back(self):
        for change in ({"monitor_index": 3}, {"identity": {**self.monitor["identity"], "device_path": "new"}}):
            with self.subTest(change=change), self.assertRaises(wc.TargetUnavailable):
                wc.capture_target({**self.monitor, **change})
        self.grab.assert_not_called()

    def test_binding_does_not_capture_pixels(self):
        self.assertEqual(wc.bind_target({"mode": "window", "hwnd": 99}), self.window["identity"])
        self.assertEqual(wc.bind_target({"mode": "monitor", "monitor_index": 2}), self.monitor["identity"])
        self.assertEqual(wc.bind_target({"mode": "all"}), {})
        self.grab.assert_not_called()
        self.print_window.assert_not_called()

    def test_monitor_change_during_capture_discards_image(self):
        self.displays.side_effect = [self.displays.return_value, []]
        with self.assertRaises(wc.TargetUnavailable):
            wc.capture_target(self.monitor)
        self.grab.assert_called_once_with(bbox=(-100, 0, 0, 80), all_screens=True)

    def test_closed_or_recycled_window_is_not_replaced_by_title(self):
        lookup = self.mock(wc, "find_window_by_title")
        self.user32.IsWindow.return_value = False
        with self.assertRaises(wc.TargetUnavailable):
            wc.capture_target(self.window)
        self.user32.IsWindow.return_value = True
        self.owner.return_value = {**self.window["identity"], "pid": 2}
        with self.assertRaises(wc.TargetUnavailable):
            wc.capture_target(self.window)
        lookup.assert_not_called()
        self.print_window.assert_not_called()
        self.grab.assert_not_called()

    def test_window_selection_rejects_ambiguous_substrings(self):
        wins = [{"title": "Editor"}, {"title": "Editor Settings"}]
        self.mock(wc, "list_windows", return_value=wins)
        self.assertEqual(wc.find_window_by_title("EDITOR"), wins[0])
        with self.assertRaises(RuntimeError):
            wc.find_window_by_title("edit")

    def test_print_failure_never_captures_desktop(self):
        self.print_window.return_value = None
        with self.assertRaises(wc.TargetUnavailable):
            wc.capture_target(self.window)
        self.grab.assert_not_called()

    def test_minimized_window_can_recover(self):
        self.user32.IsIconic.return_value = True
        with self.assertRaises(RuntimeError) as exc:
            wc.capture_target(self.window)
        self.assertNotIsInstance(exc.exception, wc.TargetUnavailable)
        self.print_window.assert_not_called()
        self.user32.IsIconic.return_value = False
        img, meta = wc.capture_target(self.window)
        self.assertEqual(meta["capture_method"], "PrintWindow")
        self.assertEqual(img.getpixel((20, 30)), (255, 255, 255))

    def test_native_crop_uses_unmarked_source_and_clips_at_edges(self):
        img, meta = wc.capture_target(self.monitor, draw_cursor=False)
        self.assertEqual(meta["cursor"], {"in_frame": True, "x": 20, "y": 30})
        crop, info = wc.crop_cursor_region(img, meta["cursor"], radius=25)
        self.assertEqual(crop.size, (45, 50))
        self.assertEqual((info["left"], info["top"]), (0, 5))
        self.assertEqual(info["cursor"], {"in_frame": True, "x": 20, "y": 25})
        self.assertEqual(crop.getpixel((20, 25)), (255, 0, 0))
        for invalid in (0, -1, 1281, 0.5):
            with self.assertRaises(ValueError):
                wc.crop_cursor_region(img, meta["cursor"], radius=invalid)

    def test_off_target_cursor_does_not_reveal_global_location(self):
        self.cursor.return_value = (500, 300)
        img, meta = wc.capture_target(self.window)
        self.assertEqual(meta["cursor"], {"in_frame": False})
        for cursor in (meta["cursor"], {"in_frame": True, "x": 100, "y": 1}):
            with self.assertRaises(RuntimeError):
                wc.crop_cursor_region(img, cursor)

    def test_masks_applied_before_crop_and_size_mismatch_fails_closed(self):
        mask = {"size": [100, 80], "boxes": [[10, 20, 35, 50]]}
        state = {**self.window, "redaction": mask}
        img, meta = wc.capture_target(state)
        crop, _ = wc.crop_cursor_region(img, meta["cursor"], radius=5)
        self.assertIsNone(crop.getbbox())
        mask["size"] = [99, 80]
        with self.assertRaises(wc.TargetUnavailable):
            wc.capture_target(state)


if __name__ == "__main__":
    unittest.main()
