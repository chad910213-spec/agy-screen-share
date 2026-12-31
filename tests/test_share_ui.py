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
