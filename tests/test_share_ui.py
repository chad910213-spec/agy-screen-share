"""Exercise hidden Tk widgets using a synthetic display and a private state directory."""

import sys
import tempfile
import tkinter as tk
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import share_state as ss
import share_ui as ui


class HiddenRoot(tk.Tk):
    def __init__(self):
        super().__init__()
        self.withdraw()


class HiddenDialog(tk.Toplevel):
    def __init__(self, parent):
        super().__init__(parent)
        self.withdraw()


def descendants(widget):
    for child in widget.winfo_children():
        yield child
        yield from descendants(child)


def button(window, text):
    return next(w for w in descendants(window) if isinstance(w, tk.Button) and w.cget("text") == text)


class ShareBarTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        folder = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(patch.multiple(
            ss, STATE_DIR=folder, STATE_FILE=folder / "state.json", UI_PID_FILE=folder / "ui.json",
            LATEST_IMAGE_FILE=folder / "single.jpg", LATEST_TIMELINE_FILE=folder / "story.jpg",
        ))
        stack.enter_context(patch.multiple(tk, Tk=HiddenRoot, Toplevel=HiddenDialog))
        stack.enter_context(patch.multiple(ui.messagebox, showwarning=self.fail_dialog, showerror=self.fail_dialog))
        monitor = dict(index=1, label="Test", identity={"bounds": [0, 0, 1920, 1080]})
        stack.enter_context(patch.object(ui, "list_monitors", return_value=[monitor]))
        stack.enter_context(patch.object(ui, "list_windows", return_value=[]))
        stack.enter_context(patch.object(ui, "bind_target", return_value=monitor["identity"]))
        stack.enter_context(patch.object(ui, "capture_target", return_value=(
            Image.new("RGB", (1920, 1080), "white"),
            {"label": "Test", "orig_width": 1920, "orig_height": 1080},
        )))
        self.app = ui.ShareBarApp()
        self.addCleanup(self.app.root.destroy)
        self.app.root.report_callback_exception = lambda kind, err, tb: self.fail(str(err))

    def fail_dialog(self, title, detail, **kwargs):
        self.fail(detail)

    def test_settings_custom_interval(self):
        self.assertEqual(ss.current_ui_hwnd(), ui._top_hwnd(self.app.root))
        ss.update_settings(interval_ms=1350)
        self.app._sync_from_state()
        self.app._open_settings()
        dialog = self.app.settings_win
        next(w for w in descendants(dialog) if isinstance(w, tk.Checkbutton)).invoke()
        button(dialog, "套用並儲存").invoke()
        self.app._toggle_share()
        self.assertFalse(ss.read_state()["adaptive_sampling"])
        self.assertEqual(ss.read_state()["interval_ms"], 1350)
        self.app._toggle_share()
        self.assertFalse(ss.read_state()["active"])

    def test_demo_preset_requires_save(self):
        previous = ss.update_settings(
            interval_ms=1350, adaptive_sampling=False, event_memory=False,
            buffer_max_frames=80, change_threshold=2.4, ocr_interval_ms=9000,
        )
        self.app._open_settings()
        dialog = self.app.settings_win
        button(dialog, "即時演示").invoke()
        self.assertEqual(ss.read_state(), previous)
        button(dialog, "取消").invoke()
        self.assertEqual(ss.read_state(), previous)

        self.app._open_settings()
        dialog = self.app.settings_win
        button(dialog, "即時演示").invoke()
        button(dialog, "套用並儲存").invoke()
        stored = ss.read_state()
        expected = dict(
            interval_ms=200, buffer_seconds=60, buffer_max_frames=300, buffer_max_mb=256,
            adaptive_sampling=True, event_memory=True, ocr_interval_ms=1000,
            change_threshold=1.6, jpeg_quality=82,
        )
        self.assertEqual({key: stored[key] for key in expected}, expected)
        self.assertFalse(stored["active"])

    def test_preview_mask_and_stop(self):
        # Withdrawn windows don't receive OS events. Invoke the registered callbacks.
        handlers = {}
        with patch.object(tk.Canvas, "bind", side_effect=handlers.__setitem__):
            self.app._preview_frame()
        dialog = self.app.preview_win
        start = button(dialog, "套用遮罩並分享")
        self.assertEqual(str(start.cget("state")), "disabled")
        for _ in range(2):
            handlers["<ButtonPress-1>"](SimpleNamespace(x=100, y=50))
            handlers["<B1-Motion>"](SimpleNamespace(x=180, y=90))
            handlers["<ButtonRelease-1>"](SimpleNamespace(x=200, y=100))
        button(dialog, "復原").invoke()
        self.assertEqual(str(start.cget("state")), "normal")
        start.invoke()
        self.assertEqual(ss.read_state()["redaction"], {"size": [1920, 1080], "boxes": [[200, 100, 400, 200]]})
        self.assertIsNone(self.app.preview_photo)
        self.assertEqual(str(self.app.combo.cget("state")), "disabled")
        self.app._toggle_share()
        self.assertEqual(str(self.app.combo.cget("state")), "readonly")
        self.assertFalse(ss.read_state()["active"])

    def test_fifteen_minute_preset_keeps_audio_disabled_when_opted_out(self):
        ss.update_settings(audio_capture=False)
        self.app._open_settings()
        dialog = self.app.settings_win
        button(dialog, "900s").invoke()
        button(dialog, "套用並儲存").invoke()
        stored = ss.read_state()
        self.assertEqual(stored["buffer_seconds"],900)
        self.assertEqual(stored["interval_ms"],300)
        self.assertEqual(stored["buffer_max_frames"],3450)
        self.assertEqual(stored["buffer_max_mb"],832)
        self.assertEqual(stored["ocr_interval_ms"],1000)
        self.assertFalse(stored["audio_capture"])
        self.assertFalse(stored["active"])

    def test_fifteen_minute_preset_preserves_enabled_audio(self):
        ss.update_settings(audio_capture=True)
        self.app._open_settings()
        dialog = self.app.settings_win
        button(dialog, "900s").invoke()
        button(dialog, "套用並儲存").invoke()
        self.assertTrue(ss.read_state()["audio_capture"])
        self.assertFalse(ss.read_state()["active"])

    def test_duration_auto_tunes_other_settings_and_allows_manual_override(self):
        self.assertEqual(ss.recommended_event_limit(600), 2400)
        rec15 = ss.recommend_settings_for_duration(15)
        self.assertEqual(rec15["interval_ms"], 50)
        self.assertEqual(rec15["buffer_max_frames"], 350)
        rec600 = ss.recommend_settings_for_duration(600)
        self.assertEqual(rec600["interval_ms"], 200)
        self.assertEqual(rec600["buffer_max_frames"], 3450)
        self.assertGreaterEqual(rec600["buffer_max_mb"], 832)
        # Verify raised hard caps allow full 600s @ 0.2s (3500 frames / 1024 MiB)
        high = ss.update_settings(buffer_seconds=600, interval_ms=200, buffer_max_frames=3500, buffer_max_mb=1024)
        self.assertEqual(high["buffer_max_frames"], 3500)
        self.assertEqual(high["buffer_max_mb"], 1024)

        self.app._open_settings()
        dialog = self.app.settings_win
        button(dialog, "600s").invoke()
        # Changing sampling interval to 0.5s re-balances max_frames & max_mb for (600s, 0.5s)
        button(dialog, "0.5s").invoke()
        button(dialog, "套用並儲存").invoke()
        stored = ss.read_state()
        expected_cap = ss.recommend_capacity_for(600, 500, jpeg_quality=78)
        self.assertEqual(stored["buffer_seconds"], 600)
        self.assertEqual(stored["interval_ms"], 500)
        self.assertEqual(stored["buffer_max_frames"], expected_cap["buffer_max_frames"])
        self.assertEqual(stored["buffer_max_mb"], expected_cap["buffer_max_mb"])
