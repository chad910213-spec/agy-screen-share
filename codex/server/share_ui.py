"""Floating Teams-style screen-share control bar for Codex."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import io
import math
import os
import sys
import time
import tkinter as tk
from collections import Counter
from tkinter import messagebox, ttk
from typing import Any

_user32 = ctypes.windll.user32
_user32.GetParent.argtypes = [wt.HWND]
_user32.GetParent.restype = wt.HWND

from PIL import Image, ImageTk

from redaction import source_box
from share_state import (
    clean_instance, server_connected, INSTANCE_ID,
    LATEST_IMAGE_FILE,
    LATEST_TIMELINE_FILE,
    clear_ui_info,
    current_ui_hwnd,
    focus_existing_ui,
    read_state,
    recommend_capacity_for,
    recommend_settings_for_duration,
    recommended_event_limit,
    set_sharing,
    stop_sharing,
    update_settings,
    write_ui_info,
)

INTERVAL_OPTIONS = [
    ("0.05 秒", 50),
    ("0.1 秒", 100),
    ("0.2 秒", 200),
    ("0.3 秒", 300),
    ("0.5 秒", 500),
    ("0.8 秒", 800),
    ("1.0 秒", 1000),
    ("2.0 秒", 2000),
]
from win_capture import (
    OWN_BAR_TITLE,
    bind_target,
    capture_target,
    enable_dpi_awareness,
    encode_jpeg,
    exclude_window_from_capture,
    list_monitors,
    list_windows,
)

enable_dpi_awareness()

BG = "#16181d"
SURFACE = "#23262f"
BORDER = "#343946"
TEXT = "#f3f4f6"
MUTED = "#9ca3af"
GREEN = "#22c55e"
RED = "#dc2626"
RED_HOVER = "#ef4444"
BLUE = "#2563eb"
BLUE_HOVER = "#3b82f6"
BTN_BG = "#2c313d"
BTN_HOVER = "#394050"


def _top_hwnd(widget: tk.Misc) -> int:
    """Resolve the real top-level Win32 HWND of a Tk window."""
    widget.update_idletasks()
    hwnd = widget.winfo_id()
    parent = _user32.GetParent(wt.HWND(hwnd))
    return int(parent) if parent else int(hwnd)


class ShareBarApp:
    def __init__(self) -> None:
        previous = read_state()
        if previous["active"] and not current_ui_hwnd():
            stop_sharing(session_id=previous["session_id"], last_error="先前控制列已關閉，請重新開始分享。")
        self.root = tk.Tk()
        self.root.title(OWN_BAR_TITLE)
        self.root.configure(bg=BG)
        self.root.attributes("-topmost", True)
        self.root.resizable(False, False)

        self.targets: list[dict[str, Any]] = []
        self.compact = False
        self.last_state_ts = 0.0
        self.preview_win: tk.Toplevel | None = None
        self.preview_photo: ImageTk.PhotoImage | None = None
        self.agy_win: tk.Toplevel | None = None
        self.agy_photo: ImageTk.PhotoImage | None = None
        self.agy_img_lbl: tk.Label | None = None
        self.agy_info_lbl: tk.Label | None = None
        self.agy_view_mode = "auto"  # "auto" | "single" | "timeline"
        self.settings_win: tk.Toplevel | None = None
        self.last_sent_at = 0.0
        self.session_id = ""
        self.last_viewer_req = int(read_state().get("open_viewer_req") or 0)
        self._drag_x = 0
        self._drag_y = 0

        self._configure_styles()
        self._build_ui()
        self._refresh_targets(preserve_state=True)
        self._sync_from_state(force=True)
        self._position_top_center()

        hwnd = _top_hwnd(self.root)
        exclude_window_from_capture(hwnd)
        write_ui_info(os.getpid(), hwnd)

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(500, self._poll_state)

    def _configure_styles(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure(
            "Dark.TCombobox",
            fieldbackground=SURFACE,
            background=BTN_BG,
            foreground=TEXT,
            arrowcolor=TEXT,
            bordercolor=BORDER,
            lightcolor=BORDER,
            darkcolor=BORDER,
            padding=(8, 4),
        )
        style.map(
            "Dark.TCombobox",
            fieldbackground=[("readonly", SURFACE)],
            foreground=[("readonly", TEXT)],
            selectbackground=[("readonly", SURFACE)],
            selectforeground=[("readonly", TEXT)],
        )
        self.root.option_add("*TCombobox*Listbox.background", SURFACE)
        self.root.option_add("*TCombobox*Listbox.foreground", TEXT)
        self.root.option_add("*TCombobox*Listbox.selectBackground", BLUE)
        self.root.option_add("*TCombobox*Listbox.selectForeground", TEXT)

    def _make_btn(
        self,
        parent: tk.Widget,
        text: str,
        command: Any,
        bg: str = BTN_BG,
        fg: str = TEXT,
        padx: int = 10,
        pady: int = 4,
    ) -> tk.Button:
        btn = tk.Button(
            parent,
            text=text,
            command=command,
            bg=bg,
            fg=fg,
            activebackground=BTN_HOVER,
            activeforeground=TEXT,
            relief="flat",
            bd=0,
            cursor="hand2",
            font=("Microsoft JhengHei UI", 9, "bold" if bg in (BLUE, RED) else "normal"),
            padx=padx,
            pady=pady,
        )
        return btn

    def _build_ui(self) -> None:
        # Full toolbar frame
        self.full_frame = tk.Frame(
            self.root, bg=BG, highlightbackground=BORDER, highlightthickness=1, padx=10, pady=8
        )
        self.full_frame.pack(fill="both", expand=True)

        # Row 1: status dot + target combobox + action buttons
        top_row = tk.Frame(self.full_frame, bg=BG)
        top_row.pack(fill="x")

        self.dot = tk.Label(top_row, text="●", bg=BG, fg=MUTED, font=("Segoe UI", 11))
        self.dot.pack(side="left", padx=(0, 6))

        self.status_lbl = tk.Label(
            top_row, text="未分享", bg=BG, fg=TEXT, font=("Microsoft JhengHei UI", 9, "bold")
        )
        self.status_lbl.pack(side="left", padx=(0, 10))

        self.target_var = tk.StringVar()
        self.combo = ttk.Combobox(
            top_row,
            textvariable=self.target_var,
            state="readonly",
            width=36,
            style="Dark.TCombobox",
            font=("Microsoft JhengHei UI", 9),
        )
        self.combo.pack(side="left", padx=(0, 6))
        self.combo.bind("<<ComboboxSelected>>", self._on_target_selected)

        self.refresh_btn = self._make_btn(top_row, "↻", lambda: self._refresh_targets(False), padx=8)
        self.refresh_btn.pack(side="left", padx=(0, 6))

        self.interval_var = tk.StringVar(value="0.8 秒")
        self.interval_combo = ttk.Combobox(
            top_row,
            textvariable=self.interval_var,
            state="readonly",
            width=6,
            values=[lbl for lbl, _ in INTERVAL_OPTIONS],
            style="Dark.TCombobox",
            font=("Microsoft JhengHei UI", 9),
        )
        self.interval_combo.pack(side="left", padx=(0, 6))
        self.interval_combo.bind("<<ComboboxSelected>>", self._on_interval_selected)

        self.toggle_btn = self._make_btn(top_row, "開始分享", self._toggle_share, bg=BLUE, padx=12)
        self.toggle_btn.pack(side="left", padx=(0, 6))

        self.preview_btn = self._make_btn(top_row, "預覽與遮罩", self._preview_frame, padx=10)
        self.preview_btn.pack(side="left", padx=(0, 6))

        self.agy_btn = self._make_btn(top_row, "Codex 視角", self._open_agy_viewer, padx=10)
        self.agy_btn.pack(side="left", padx=(0, 6))

        self.settings_btn = self._make_btn(top_row, "設定", self._open_settings, padx=10)
        self.settings_btn.pack(side="left", padx=(0, 6))

        self.collapse_btn = self._make_btn(top_row, "收合", self._toggle_compact, padx=8)
        self.collapse_btn.pack(side="left")

        # Row 2: subtle info bar
        info_row = tk.Frame(self.full_frame, bg=BG)
        info_row.pack(fill="x", pady=(6, 0))
        self.info_lbl = tk.Label(
            info_row,
            text="選擇視窗或螢幕後按「開始分享」；在 Codex 對話說「幫我看畫面」即可即時檢視（關閉視窗自動停止）",
            bg=BG,
            fg=MUTED,
            font=("Microsoft JhengHei UI", 8),
            anchor="w",
        )
        self.info_lbl.pack(side="left", fill="x", expand=True)

        # Compact floating pill frame (hidden by default)
        self.compact_frame = tk.Frame(
            self.root, bg=BG, highlightbackground=GREEN, highlightthickness=1, padx=10, pady=5
        )
        self.compact_dot = tk.Label(self.compact_frame, text="●", bg=BG, fg=MUTED, font=("Segoe UI", 10))
        self.compact_dot.pack(side="left", padx=(0, 6))
        self.compact_lbl = tk.Label(
            self.compact_frame,
            text="Codex 未分享",
            bg=BG,
            fg=TEXT,
            font=("Microsoft JhengHei UI", 9, "bold"),
        )
        self.compact_lbl.pack(side="left", padx=(0, 10))
        self.compact_expand_btn = self._make_btn(self.compact_frame, "展開", self._toggle_compact, padx=8, pady=2)
        self.compact_expand_btn.pack(side="left", padx=(0, 6))
        self.compact_agy_btn = self._make_btn(self.compact_frame, "視角", self._open_agy_viewer, padx=8, pady=2)
        self.compact_agy_btn.pack(side="left", padx=(0, 6))
        self.compact_stop_btn = self._make_btn(
            self.compact_frame, "停止分享", self._toggle_share, bg=RED, padx=8, pady=2
        )
        self.compact_stop_btn.pack(side="left")

        # Allow dragging the compact bar cleanly
        for widget in (self.compact_frame, self.compact_dot, self.compact_lbl):
            widget.bind("<ButtonPress-1>", self._start_drag)
            widget.bind("<B1-Motion>", self._on_drag)

    def _start_drag(self, event: tk.Event[Any]) -> None:
        self._drag_x = event.x
        self._drag_y = event.y

    def _on_drag(self, event: tk.Event[Any]) -> None:
        x = self.root.winfo_x() + event.x - self._drag_x
        y = self.root.winfo_y() + event.y - self._drag_y
        self.root.geometry(f"+{x}+{y}")

    def _position_top_center(self) -> None:
        self.root.update_idletasks()
        w = self.root.winfo_reqwidth()
        sw = self.root.winfo_screenwidth()
        x = max(20, (sw - w) // 2)
        self.root.geometry(f"+{x}+16")

    def _build_target_list(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        monitors = list_monitors()
        for m in monitors:
            items.append(
                {
                    "mode": "monitor",
                    "monitor_index": m["index"],
                    "identity": m["identity"],
                    "hwnd": 0,
                    "title": "",
                    "label": m["label"],
                }
            )
        if monitors:
            items.append(
                {
                    "mode": "all",
                    "monitor_index": 0,
                    "hwnd": 0,
                    "title": "",
                    "label": "整個桌面（全部螢幕）",
                }
            )
        for win in list_windows():
            title = win["title"]
            short = title if len(title) <= 44 else title[:41] + "..."
            suffix = "（已最小化）" if win["minimized"] else ""
            items.append(
                {
                    "mode": "window",
                    "monitor_index": 1,
                    "hwnd": win["hwnd"],
                    "identity": win["identity"],
                    "title": title,
                    "label": f"[視窗] {short}{suffix}",
                }
            )
        return items

    def _refresh_targets(self, preserve_state: bool = False) -> None:
        prev = self._selected_target()
        self.targets = self._build_target_list()
        labels = [t["label"] for t in self.targets]
        # Tk resolves identical (including truncated) labels to the first row.
        counts = Counter(labels)
        labels = [f"{s} (#{t['hwnd']})" if counts[s] > 1 else s for s, t in zip(labels, self.targets)]
        self.combo["values"] = labels
        if not labels:
            self.target_var.set("")
            return

        selected_idx = -1
        if preserve_state:
            st = read_state()
            selected_idx = self._find_matching_index(st)
        elif prev:
            selected_idx = self._find_matching_index(prev)

        if selected_idx < 0:
            self.target_var.set("")
        else:
            self.combo.current(selected_idx)

    def _find_matching_index(self, ref: dict[str, Any]) -> int:
        mode = ref.get("mode")
        for idx, t in enumerate(self.targets):
            if t["mode"] != mode:
                continue
            if mode == "all":
                return idx
            if ref.get("identity") and ref["identity"] != t.get("identity"):
                continue
            if mode == "monitor" and int(t["monitor_index"]) == int(ref.get("monitor_index", 1)):
                return idx
            if mode == "window":
                if ref.get("hwnd") and int(t["hwnd"]) == int(ref["hwnd"]):
                    return idx
        return -1

    def _selected_target(self) -> dict[str, Any] | None:
        idx = self.combo.current()
        if 0 <= idx < len(self.targets):
            return self.targets[idx]
        return None

    def _selected_interval_ms(self) -> int:
        idx = self.interval_combo.current()
        if 0 <= idx < len(INTERVAL_OPTIONS):
            return INTERVAL_OPTIONS[idx][1]
        return int(read_state()["interval_ms"])

    def _on_interval_selected(self, _event: Any = None) -> None:
        ms = self._selected_interval_ms()
        update_settings(interval_ms=ms)
        self._sync_from_state(force=True)

    def _on_target_selected(self, _event: Any = None) -> None:
        target = self._selected_target()
        if not target:
            return
        st = read_state()
        if st.get("active"):
            self._start_target(target)

    def _start_target(self, target: dict[str, Any], redaction: dict[str, Any] | None = None) -> None:
        try:
            identity = bind_target(target)
            set_sharing(
                active=True, mode=target["mode"], hwnd=target["hwnd"], title=target["title"],
                monitor_index=target["monitor_index"], label=target["label"], identity=identity,
                interval_ms=self._selected_interval_ms(), redaction=redaction,
            )
        except RuntimeError as exc:
            messagebox.showwarning(OWN_BAR_TITLE, str(exc), parent=self.root)
        self._sync_from_state(force=True)

    def _toggle_share(self) -> None:
        st = read_state()
        if st.get("active"):
            stop_sharing()
            self._sync_from_state(force=True)
        else:
            target = self._selected_target()
            if not target:
                messagebox.showwarning(OWN_BAR_TITLE, "請先重新選擇要分享的視窗或螢幕。")
                return
            self._start_target(target)

    def _toggle_compact(self) -> None:
        self.compact = not self.compact
        if self.compact:
            self.full_frame.pack_forget()
            self.compact_frame.pack(fill="both", expand=True)
            self.root.overrideredirect(True)
        else:
            self.compact_frame.pack_forget()
            self.full_frame.pack(fill="both", expand=True)
            self.root.overrideredirect(False)
        self.root.update_idletasks()
        hwnd = _top_hwnd(self.root)
        exclude_window_from_capture(hwnd)
        write_ui_info(os.getpid(), hwnd)

    def _preview_frame(self) -> None:
        st = read_state()
        active = st["active"]
        target = st if active else self._selected_target()
        if not target:
            messagebox.showwarning(OWN_BAR_TITLE, "請先選擇要預覽的視窗或螢幕。")
            return
        try:
            img, meta = capture_target(target)
            jpg, w, h = encode_jpeg(img, max_edge=1280, quality=85)
            preview_img = Image.open(io.BytesIO(jpg))
        except Exception as exc:
            messagebox.showerror(OWN_BAR_TITLE, f"無法預覽畫面：\n{exc}")
            return

        source_size = img.size
        preview_img.thumbnail((960, 580), Image.Resampling.LANCZOS)

        if self.preview_win and self.preview_win.winfo_exists():
            self.preview_win.destroy()

        win = tk.Toplevel(self.root)
        self.preview_win = win
        win.title(f"預覽一幀 — {meta['label']} ({meta['orig_width']}x{meta['orig_height']})")
        win.configure(bg=BG)
        win.attributes("-topmost", True)
        self.preview_photo = ImageTk.PhotoImage(preview_img)

        canvas = tk.Canvas(
            win, width=preview_img.width, height=preview_img.height,
            cursor="arrow" if active else "crosshair", highlightthickness=0, bd=0, bg=BG,
        )
        canvas.pack(padx=10, pady=(10, 6))
        canvas.create_image(0, 0, anchor="nw", image=self.preview_photo)

        foot = tk.Frame(win, bg=BG)
        foot.pack(fill="x", padx=10, pady=(0, 10))
        hint = tk.Label(foot, bg=BG, fg=TEXT, font=("Microsoft JhengHei UI", 9))
        hint.pack(side="left", padx=(0, 10))
        self._make_btn(foot, "關閉預覽", win.destroy, padx=10, pady=3).pack(side="right")
        if active:
            hint.configure(text=f"預覽 {w}×{h} ｜ 需修改遮罩時，請先停止分享")
        else:
            # Prevent starting an unmasked share from the toolbar behind the editor.
            win.grab_set()
            boxes: list[list[int]] = []
            start = (0, 0)

            def begin(event: tk.Event) -> None:
                nonlocal start
                start = event.x, event.y

            def drag(event: tk.Event) -> None:
                canvas.delete("draft")
                canvas.create_rectangle(*start, event.x, event.y, fill="black", outline="", tags="draft")

            def finish(event: tk.Event) -> None:
                canvas.delete("draft")
                box = source_box(start, (event.x, event.y), preview_img.size, source_size)
                if box:
                    boxes.append(box)
                    canvas.create_rectangle(*start, event.x, event.y, fill="black", outline="", tags=f"mask{len(boxes)}")
                    update_hint()

            def undo() -> None:
                if boxes:
                    canvas.delete(f"mask{len(boxes)}")
                    boxes.pop()
                    update_hint()

            def share_masked() -> None:
                if boxes:
                    self._start_target(target, {"size": list(source_size), "boxes": boxes})

            def update_hint() -> None:
                hint.configure(text=f"拖曳框選遮罩（{len(boxes)}）｜ 僅本次有效，位置固定")
                share.configure(state="normal" if boxes else "disabled")
                remove.configure(state="normal" if boxes else "disabled")

            canvas.bind("<ButtonPress-1>", begin)
            canvas.bind("<B1-Motion>", drag)
            canvas.bind("<ButtonRelease-1>", finish)
            share = self._make_btn(foot, "套用遮罩並分享", share_masked, bg=BLUE, pady=3)
            share.pack(side="right", padx=6)
            remove = self._make_btn(foot, "復原", undo, pady=3)
            remove.pack(side="right")
            update_hint()

        def release_preview(event: tk.Event) -> None:
            if event.widget == win:
                self.preview_photo = None

        win.bind("<Destroy>", release_preview)

        exclude_window_from_capture(_top_hwnd(win))

    def _set_agy_view_mode(self, mode: str) -> None:
        self.agy_view_mode = mode
        self._refresh_agy_viewer()

    def _open_agy_viewer(self) -> None:
        if self.agy_win and self.agy_win.winfo_exists():
            self.agy_win.deiconify()
            self.agy_win.lift()
            self._refresh_agy_viewer()
            return

        win = tk.Toplevel(self.root)
        self.agy_win = win
        win.title("Codex 實際看到的畫面（自動同步・不會被截圖）")
        win.configure(bg=BG)
        win.attributes("-topmost", True)
        win.resizable(False, False)

        # Header controls
        head = tk.Frame(win, bg=BG)
        head.pack(fill="x", padx=10, pady=(10, 6))
        tk.Label(
            head,
            text="每次 Codex 讀取畫面時自動更新：",
            bg=BG,
            fg=TEXT,
            font=("Microsoft JhengHei UI", 9, "bold"),
        ).pack(side="left")

        self._make_btn(head, "最新送出", lambda: self._set_agy_view_mode("auto"), padx=8, pady=2).pack(
            side="left", padx=(8, 4)
        )
        self._make_btn(head, "單張", lambda: self._set_agy_view_mode("single"), padx=8, pady=2).pack(
            side="left", padx=(0, 4)
        )
        self._make_btn(head, "時間軸", lambda: self._set_agy_view_mode("timeline"), padx=8, pady=2).pack(
            side="left", padx=(0, 4)
        )

        self.agy_img_lbl = tk.Label(
            win,
            text="Codex 尚未讀取任何畫面。\n開始分享並問 Codex「幫我看畫面」後，這裡會立即顯示它實際看到的畫面。",
            bg="#0d0f13",
            fg=MUTED,
            font=("Microsoft JhengHei UI", 10),
            width=72,
            height=18,
            justify="center",
        )
        self.agy_img_lbl.pack(padx=10, pady=(0, 6))

        foot = tk.Frame(win, bg=BG)
        foot.pack(fill="x", padx=10, pady=(0, 10))
        self.agy_info_lbl = tk.Label(
            foot,
            text="待機中",
            bg=BG,
            fg=MUTED,
            font=("Microsoft JhengHei UI", 8),
            anchor="w",
        )
        self.agy_info_lbl.pack(side="left", fill="x", expand=True)
        self._make_btn(foot, "關閉視窗", win.destroy, padx=10, pady=3).pack(side="right")

        win.update_idletasks()
        exclude_window_from_capture(_top_hwnd(win))
        self._refresh_agy_viewer()

    def _refresh_agy_viewer(self) -> None:
        if not self.agy_win or not self.agy_win.winfo_exists() or not self.agy_img_lbl or not self.agy_info_lbl:
            return

        st = read_state()
        mode = self.agy_view_mode
        target_path = None
        if st["active"] and st["last_sent_at"]:
            kind = st["last_sent_kind"] if mode == "auto" else mode
            target_path = LATEST_TIMELINE_FILE if kind == "timeline" else LATEST_IMAGE_FILE
            desc = "最新時間軸連環圖" if kind == "timeline" else "最新單張畫面"
            if kind == st["last_sent_kind"]:
                desc = st["last_sent_summary"]

        if not target_path or not target_path.exists():
            self.agy_photo = None
            self.agy_img_lbl.configure(
                image="",
                text="本次分享尚未送出這類畫面。",
                width=72,
                height=18,
            )
            self.agy_info_lbl.configure(text="尚未有傳送紀錄")
            return

        try:
            with Image.open(io.BytesIO(target_path.read_bytes())) as im:
                view_img = im.convert("RGB")
            view_img.thumbnail((880, 520), Image.Resampling.LANCZOS)
            if read_state()["session_id"] != st["session_id"]:
                return
            self.agy_photo = ImageTk.PhotoImage(view_img)
            self.agy_img_lbl.configure(image=self.agy_photo, text="", width=0, height=0)
            sent_at = os.path.getmtime(target_path)
            ts = time.strftime("%H:%M:%S", time.localtime(sent_at))
            self.agy_info_lbl.configure(text=f"Codex 於 {ts} 看到：{desc}")
        except Exception as exc:
            self.agy_photo = None
            self.agy_img_lbl.configure(image="", text="無法載入畫面", width=72, height=18)
            self.agy_info_lbl.configure(text=f"讀取畫面失敗：{exc}")

    def _open_settings(self) -> None:
        if self.settings_win and self.settings_win.winfo_exists():
            self.settings_win.deiconify()
            self.settings_win.lift()
            return

        st = read_state()
        win = tk.Toplevel(self.root)
        self.settings_win = win
        win.title("Codex 螢幕分享 — 設定")
        win.configure(bg=BG)
        win.attributes("-topmost", True)
        win.resizable(False, False)

        body = tk.Frame(win, bg=BG, padx=18, pady=14)
        body.pack(fill="both", expand=True)

        tk.Label(
            body,
            text="錄幀與緩衝設定（按「套用並儲存」後生效）",
            bg=BG,
            fg=TEXT,
            font=("Microsoft JhengHei UI", 10, "bold"),
        ).grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 12))

        interval_var = tk.StringVar(value=f"{st['interval_ms'] / 1000:g}")
        adaptive_var = tk.BooleanVar(value=st["adaptive_sampling"])
        event_mem_var = tk.BooleanVar(value=bool(st.get("event_memory", True)))
        uia_text_var = tk.BooleanVar(value=bool(st.get("uia_text", True)))
        audio_cap_var = tk.BooleanVar(value=bool(st.get("audio_capture", False)))
        auto_tune_var = tk.BooleanVar(value=True)
        ocr_iv_var = tk.StringVar(value=f"{int(st.get('ocr_interval_ms') or 2000) / 1000:g}")
        max_mb_var = tk.StringVar(value=str(st["buffer_max_mb"]))
        buf_sec_var = tk.StringVar(value=str(int(st.get("buffer_seconds") or 120)))
        max_frames_var = tk.StringVar(value=str(int(st.get("buffer_max_frames") or 300)))
        quality_var = tk.StringVar(value=str(int(st.get("jpeg_quality") or 78)))
        threshold_var = tk.StringVar(value=str(float(st.get("change_threshold") or 1.6)))
        est_var = tk.StringVar(value="")
        syncing_auto = {"active": False}

        def _make_entry(parent: tk.Widget, var: tk.StringVar, width: int = 8) -> tk.Entry:
            return tk.Entry(
                parent,
                textvariable=var,
                width=width,
                bg=SURFACE,
                fg=TEXT,
                insertbackground=TEXT,
                relief="flat",
                highlightbackground=BORDER,
                highlightthickness=1,
                font=("Microsoft JhengHei UI", 9),
                justify="center",
            )

        est_label = tk.Label(
            body, textvariable=est_var, bg=BG, fg="#60a5fa", font=("Microsoft JhengHei UI", 8), anchor="w"
        )

        def _update_estimate(*_args: Any) -> None:
            try:
                sec = max(10.0, min(900.0, float(buf_sec_var.get())))
                frames = max(20, min(3500, int(max_frames_var.get())))
                q = max(50, min(95, int(quality_var.get())))
                cap = max(16, min(1024, int(max_mb_var.get())))
                iv = max(0.05, min(5.0, float(interval_var.get())))
                est_kb = 120 + (q - 50) * 3.8  # calibrated to ~1080p frames (~0.23 MiB at q=78)
                if cap < 256:
                    est_kb *= 0.55  # 1280px cap when <256 MiB
                est_mb = (frames * est_kb) / 1024.0
                max_cov_frames = int(min(frames, (cap * 1024.0) / max(1.0, est_kb)))
                cov_sec = int(round(max_cov_frames * iv))
                ev_limit = recommended_event_limit(sec)
                rec = recommend_settings_for_duration(sec)
                if cov_sec < int(sec * 0.9):
                    est_label.configure(fg="#fbbf24")
                    est_var.set(
                        f"⚠ 預估只留約 {cov_sec} 秒影像（目標 {int(sec)} 秒），"
                        f"建議間隔 {rec['interval_ms'] / 1000:g}s／{rec['buffer_max_frames']} 幀／{rec['buffer_max_mb']} MiB"
                    )
                else:
                    est_label.configure(fg="#60a5fa")
                    est_var.set(
                        f"預估涵蓋約 {min(int(sec), cov_sec)} 秒影像｜文字事件上限 {ev_limit} 筆｜"
                        f"預估 JPEG 約 {min(cap, est_mb):.0f} / {cap} MiB"
                    )
            except Exception:
                est_label.configure(fg="#f87171")
                est_var.set("請輸入有效數字")

        def _auto_tune_from_duration(*_args: Any, force: bool = False) -> None:
            if syncing_auto["active"] or (not force and not auto_tune_var.get()):
                return
            try:
                raw_sec = float(buf_sec_var.get())
                if not math.isfinite(raw_sec) or raw_sec < 10:
                    return
            except Exception:
                return
            rec = recommend_settings_for_duration(raw_sec)
            syncing_auto["active"] = True
            try:
                interval_var.set(f"{rec['interval_ms'] / 1000:g}")
                max_frames_var.set(str(rec["buffer_max_frames"]))
                max_mb_var.set(str(rec["buffer_max_mb"]))
                ocr_iv_var.set(f"{rec['ocr_interval_ms'] / 1000:g}")
                quality_var.set(str(rec["jpeg_quality"]))
                threshold_var.set(str(rec["change_threshold"]))
            finally:
                syncing_auto["active"] = False
            _update_estimate()

        def _set_duration_preset(val: str) -> None:
            buf_sec_var.set(val)
            if auto_tune_var.get():
                _auto_tune_from_duration(force=True)

        def _auto_tune_from_interval(*_args: Any) -> None:
            if syncing_auto["active"] or not auto_tune_var.get():
                return
            try:
                raw_sec = float(buf_sec_var.get())
                raw_iv = float(interval_var.get())
                raw_q = float(quality_var.get())
                if not (math.isfinite(raw_sec) and math.isfinite(raw_iv) and raw_sec >= 10 and raw_iv >= 0.05):
                    return
            except Exception:
                return
            cap = recommend_capacity_for(raw_sec, raw_iv * 1000.0, jpeg_quality=raw_q)
            syncing_auto["active"] = True
            try:
                max_frames_var.set(str(cap["buffer_max_frames"]))
                max_mb_var.set(str(cap["buffer_max_mb"]))
            finally:
                syncing_auto["active"] = False
            _update_estimate()

        def _set_interval_preset(val: str) -> None:
            interval_var.set(val)
            _auto_tune_from_interval()

        # Row 1: Buffer retention seconds (Primary knob!)
        tk.Label(body, text="緩衝時長（秒）★：", bg=BG, fg=TEXT, font=("Microsoft JhengHei UI", 9, "bold")).grid(
            row=1, column=0, sticky="w", pady=6
        )
        buf_entry = _make_entry(body, buf_sec_var)
        buf_entry.grid(row=1, column=1, sticky="w", padx=(6, 8), pady=6)
        buf_entry.bind("<FocusOut>", lambda _e: _auto_tune_from_duration())
        buf_entry.bind("<Return>", lambda _e: _auto_tune_from_duration())
        sec_btns = tk.Frame(body, bg=BG)
        sec_btns.grid(row=1, column=2, sticky="w", pady=6)
        for lbl, val in [("15s", "15"), ("30s", "30"), ("60s", "60"), ("120s", "120"), ("300s", "300"), ("600s", "600"), ("900s", "900")]:
            self._make_btn(sec_btns, lbl, lambda v=val: _set_duration_preset(v), padx=6, pady=2).pack(side="left", padx=2)

        # Row 2: Sampling interval (auto-tuned from duration, still manually editable)
        tk.Label(body, text="取樣間隔（秒）：", bg=BG, fg=TEXT, font=("Microsoft JhengHei UI", 9)).grid(
            row=2, column=0, sticky="w", pady=6
        )
        iv_entry = _make_entry(body, interval_var)
        iv_entry.grid(row=2, column=1, sticky="w", padx=(6, 8), pady=6)
        iv_entry.bind("<FocusOut>", lambda _e: _auto_tune_from_interval())
        iv_entry.bind("<Return>", lambda _e: _auto_tune_from_interval())
        iv_btns = tk.Frame(body, bg=BG)
        iv_btns.grid(row=2, column=2, sticky="w", pady=6)
        for lbl, val in [("0.05s", "0.05"), ("0.1s", "0.1"), ("0.2s", "0.2"), ("0.5s", "0.5"), ("0.8s", "0.8"), ("1.0s", "1.0")]:
            self._make_btn(iv_btns, lbl, lambda v=val: _set_interval_preset(v), padx=5, pady=2).pack(side="left", padx=2)

        # Row 3: Max frames
        tk.Label(body, text="最大影格數：", bg=BG, fg=TEXT, font=("Microsoft JhengHei UI", 9)).grid(
            row=3, column=0, sticky="w", pady=6
        )
        _make_entry(body, max_frames_var).grid(row=3, column=1, sticky="w", padx=(6, 8), pady=6)
        self._make_btn(body, "依緩衝時長自動配平", lambda: _auto_tune_from_duration(force=True), padx=8, pady=2).grid(
            row=3, column=2, sticky="w", pady=6
        )

        # Row 4: JPEG quality
        tk.Label(body, text="壓縮品質 (50–95)：", bg=BG, fg=TEXT, font=("Microsoft JhengHei UI", 9)).grid(
            row=4, column=0, sticky="w", pady=6
        )
        _make_entry(body, quality_var).grid(row=4, column=1, sticky="w", padx=(6, 8), pady=6)
        tk.Label(body, text="越高越清晰，記憶體略增（預設 78）", bg=BG, fg=MUTED, font=("Microsoft JhengHei UI", 8)).grid(
            row=4, column=2, sticky="w", pady=6
        )

        # Row 5: Change sensitivity
        tk.Label(body, text="變化靈敏度 (0.2–15)：", bg=BG, fg=TEXT, font=("Microsoft JhengHei UI", 9)).grid(
            row=5, column=0, sticky="w", pady=6
        )
        _make_entry(body, threshold_var).grid(row=5, column=1, sticky="w", padx=(6, 8), pady=6)
        tk.Label(body, text="越小越敏感，靜止時仍會定期留幀", bg=BG, fg=MUTED, font=("Microsoft JhengHei UI", 8)).grid(
            row=5, column=2, sticky="w", pady=6
        )

        tk.Label(body, text="JPEG 上限 (MiB)：", bg=BG, fg=TEXT, font=("Microsoft JhengHei UI", 9)).grid(
            row=6, column=0, sticky="w", pady=6
        )
        _make_entry(body, max_mb_var).grid(row=6, column=1, sticky="w", padx=(6, 8), pady=6)
        tk.Label(body, text="16–1024，超出上限時移除最舊影格", bg=BG, fg=MUTED, font=("Microsoft JhengHei UI", 8)).grid(
            row=6, column=2, sticky="w", pady=6
        )
        # Keep adaptive_sampling as the first Checkbutton for deterministic UI tests.
        tk.Checkbutton(
            body, text="動態取樣（閒置時放慢，偵測到分享範圍內的滑鼠點擊時加快）",
            variable=adaptive_var, bg=BG, fg=TEXT, activebackground=BG, activeforeground=TEXT,
            selectcolor=SURFACE, font=("Microsoft JhengHei UI", 9),
        ).grid(row=7, column=0, columnspan=3, sticky="w", pady=4)
        tk.Checkbutton(
            body, text="背景事件記憶（本機離線 WinRT OCR，支援 0 圖 Token 搜尋過去畫面文字）",
            variable=event_mem_var, bg=BG, fg=TEXT, activebackground=BG, activeforeground=TEXT,
            selectcolor=SURFACE, font=("Microsoft JhengHei UI", 9),
        ).grid(row=8, column=0, columnspan=3, sticky="w", pady=4)
        tk.Checkbutton(
            body, text="文件／網頁精準讀字（Windows UI Automation，有隱私黑框時自動停用）",
            variable=uia_text_var, bg=BG, fg=TEXT, activebackground=BG, activeforeground=TEXT,
            selectcolor=SURFACE, font=("Microsoft JhengHei UI", 9),
        ).grid(row=9, column=0, columnspan=3, sticky="w", pady=4)
        tk.Checkbutton(
            body, text="播放聲音緩衝（視窗限程式，螢幕含系統聲音，匯出會暫存 WAV）",
            variable=audio_cap_var, bg=BG, fg=TEXT, activebackground=BG, activeforeground=TEXT,
            selectcolor=SURFACE, font=("Microsoft JhengHei UI", 9),
        ).grid(row=10, column=0, columnspan=3, sticky="w", pady=4)
        tk.Checkbutton(
            body, text="修改緩衝時長時自動配平其他參數（配平後仍可隨時手動微調）",
            variable=auto_tune_var, bg=BG, fg=TEXT, activebackground=BG, activeforeground=TEXT,
            selectcolor=SURFACE, font=("Microsoft JhengHei UI", 9),
        ).grid(row=11, column=0, columnspan=3, sticky="w", pady=4)
        tk.Label(body, text="事件記憶間隔（秒）：", bg=BG, fg=TEXT, font=("Microsoft JhengHei UI", 9)).grid(
            row=12, column=0, sticky="w", pady=4
        )
        _make_entry(body, ocr_iv_var).grid(row=12, column=1, sticky="w", padx=(6, 8), pady=4)
        tk.Label(body, text="1–15 秒，點擊與短暫變化優先記錄", bg=BG, fg=MUTED, font=("Microsoft JhengHei UI", 8)).grid(
            row=12, column=2, sticky="w", pady=4
        )
        est_label.grid(row=13, column=0, columnspan=3, sticky="w", pady=(8, 4))

        for var in (interval_var, buf_sec_var, max_frames_var, quality_var, max_mb_var):
            var.trace_add("write", _update_estimate)
        _update_estimate()

        # Footer buttons
        foot = tk.Frame(body, bg=BG)
        foot.grid(row=14, column=0, columnspan=3, sticky="ew", pady=(10, 0))

        def _load_preset(*, demo: bool = False) -> None:
            syncing_auto["active"] = True
            try:
                interval_var.set("0.2" if demo else "0.8")
                buf_sec_var.set("60" if demo else "120")
                max_frames_var.set("300")
                quality_var.set("82" if demo else "78")
                threshold_var.set("1.6")
                max_mb_var.set("256" if demo else "128")
                adaptive_var.set(True)
                event_mem_var.set(True)
                uia_text_var.set(True)
                if not demo:
                    audio_cap_var.set(False)
                ocr_iv_var.set("1" if demo else "2")
            finally:
                syncing_auto["active"] = False
            _update_estimate()

        def _save_and_apply() -> None:
            try:
                iv_ms = float(interval_var.get()) * 1000.0
                sec = int(float(buf_sec_var.get()))
                frames = int(float(max_frames_var.get()))
                q = int(float(quality_var.get()))
                thr = float(threshold_var.get())
                mb = int(max_mb_var.get())
                ocr_ms = float(ocr_iv_var.get()) * 1000.0
                if not math.isfinite(iv_ms) or not math.isfinite(thr) or not math.isfinite(ocr_ms):
                    raise ValueError
            except Exception:
                messagebox.showwarning("設定格式錯誤", "請確認所有欄位都是有效的數字。", parent=win)
                return

            update_settings(
                interval_ms=iv_ms,
                buffer_seconds=sec,
                buffer_max_frames=frames,
                jpeg_quality=q,
                change_threshold=thr,
                adaptive_sampling=adaptive_var.get(),
                event_memory=event_mem_var.get(),
                uia_text=uia_text_var.get(),
                audio_capture=audio_cap_var.get(),
                ocr_interval_ms=ocr_ms,
                buffer_max_mb=mb,
            )
            self._sync_from_state(force=True)
            win.destroy()

        self._make_btn(foot, "恢復預設", _load_preset, padx=10, pady=4).pack(side="left")
        self._make_btn(foot, "即時演示", lambda: _load_preset(demo=True), padx=10, pady=4).pack(
            side="left", padx=(6, 0)
        )
        self._make_btn(foot, "取消", win.destroy, padx=10, pady=4).pack(side="right")
        self._make_btn(foot, "套用並儲存", _save_and_apply, bg=BLUE, padx=14, pady=4).pack(side="right", padx=(0, 6))

        win.update_idletasks()
        exclude_window_from_capture(_top_hwnd(win))

    def _apply_state_to_ui(self, state: dict[str, Any]) -> None:
        active = bool(state.get("active"))
        if self.session_id != state["session_id"]:
            self.session_id = state["session_id"]
            if self.preview_win and self.preview_win.winfo_exists():
                self.preview_win.destroy()
            self._refresh_agy_viewer()
        self.combo.configure(state="disabled" if state["redaction"] else "readonly")
        self.preview_btn.configure(text="預覽一幀" if active else "預覽與遮罩")
        label = str(state.get("label") or "尚未選擇")
        short_label = label if len(label) <= 28 else label[:25] + "..."
        last_cap = float(state.get("last_capture_at") or 0.0)
        count = int(state.get("capture_count") or 0)
        interval_ms = int(state.get("interval_ms") or 800)
        buf_count = int(state.get("buffer_count") or 0)
        buf_span = float(state.get("buffer_span_sec") or 0.0)
        buf_sec_limit = int(state.get("buffer_seconds") or 120)
        buf_max_frames = int(state.get("buffer_max_frames") or 300)

        # Sync interval dropdown display
        for idx, (_, ms) in enumerate(INTERVAL_OPTIONS):
            if ms == interval_ms:
                if self.interval_combo.current() != idx:
                    self.interval_combo.current(idx)
                break
        else:
            self.interval_var.set(f"{interval_ms / 1000:g} 秒")

        sec_lbl = f"{interval_ms / 1000:g}s"
        sampling = ("動態 " if state["adaptive_sampling"] else "固定 ") + sec_lbl
        error = state["last_error"]
        if active:
            masks = len(state["redaction"].get("boxes", []))
            status = f"遮罩 {masks} 區" if masks else "分享中"
            if state.get("audio_capture"):
                status += " · 含聲音"
            color = "#fbbf24" if error else GREEN
            self.dot.configure(fg=color)
            self.status_lbl.configure(text="擷取暫停" if error else status, fg=color)
            self.toggle_btn.configure(text="停止分享", bg=RED, activebackground=RED_HOVER)
            self.compact_frame.configure(highlightbackground=GREEN)
            self.compact_dot.configure(fg=color)
            self.compact_lbl.configure(text=f"{'擷取暫停' if error else status} ｜ {short_label}")
            self.compact_stop_btn.configure(text="停止分享", bg=RED, activebackground=RED_HOVER)
            ev_count = int(state.get("event_count") or 0)
            ev_tag = f" ・ 事件 {ev_count} 筆" if ev_count else ""
            buf_text = (
                f"{buf_count}/{buf_max_frames} 幀 ・ {buf_span:.1f}s ・ "
                f"{state['buffer_bytes']/1048576:.1f}/{state['buffer_max_mb']} MiB{ev_tag}"
                if buf_count
                else "背景錄幀啟動中…"
            )
            if error:
                self.info_lbl.configure(text=error[:85], fg=color)
            elif last_cap > 0:
                ts = time.strftime("%H:%M:%S", time.localtime(last_cap))
                self.info_lbl.configure(text=f"{sampling} ｜ {buf_text} ｜ Codex 上次查看 {ts}（累計 {count} 次）", fg=MUTED)
            else:
                self.info_lbl.configure(text=f"{sampling} ｜ {buf_text} ｜ 可詢問「滑鼠指的這裡」或「剛才發生什麼」", fg=MUTED)
        else:
            self.dot.configure(fg=MUTED)
            self.status_lbl.configure(text="未分享", fg=TEXT)
            self.toggle_btn.configure(text="開始分享", bg=BLUE, activebackground=BLUE_HOVER)
            self.compact_frame.configure(highlightbackground=BORDER)
            self.compact_dot.configure(fg=MUTED)
            self.compact_lbl.configure(text="已停止，請展開查看原因" if error else "Codex 未分享")
            self.compact_stop_btn.configure(text="開始分享", bg=BLUE, activebackground=BLUE_HOVER)
            self.info_lbl.configure(
                text=error[:85] or f"{sampling} ｜ 緩衝上限 {buf_sec_limit}s / {buf_max_frames} 幀 ｜ 需要遮住敏感資訊時，請先按「預覽與遮罩」",
                fg="#fbbf24" if error else MUTED,
            )

    def _sync_from_state(self, force: bool = False) -> None:
        st = read_state()
        ts = float(st.get("updated_at") or 0.0)
        if not force and ts == self.last_state_ts:
            return
        self.last_state_ts = ts
        if st.get("active"):
            idx = self._find_matching_index(st)
            if idx < 0:
                self._refresh_targets(preserve_state=True)
            elif 0 <= idx < len(self.targets):
                self.combo.current(idx)
        self._apply_state_to_ui(st)
        sent_at = float(st.get("last_sent_at") or 0.0)
        if sent_at != self.last_sent_at:
            self.last_sent_at = sent_at
            self._refresh_agy_viewer()
        req = int(st.get("open_viewer_req") or 0)
        if req != self.last_viewer_req:
            self.last_viewer_req = req
            self._open_agy_viewer()

    def _poll_state(self) -> None:
        try:
            if INSTANCE_ID and not server_connected():
                clean_instance()
                self.root.destroy()
                return
            self._sync_from_state(force=False)
        except Exception as exc:
            self.info_lbl.configure(text=f"無法同步分享狀態：{exc}", fg="#fbbf24")
        self.root.after(500, self._poll_state)

    def _on_close(self) -> None:
        try:
            stopped = stop_sharing()
            if stopped["last_error"]:
                messagebox.showwarning(OWN_BAR_TITLE, stopped["last_error"])
        except Exception as exc:
            messagebox.showerror(OWN_BAR_TITLE, f"停止分享失敗：{exc}")
            return
        clear_ui_info(os.getpid())
        self.root.destroy()

    def run(self) -> None:
        self.root.mainloop()


def main() -> None:
    if focus_existing_ui():
        return
    app = ShareBarApp()
    app.run()


if __name__ == "__main__":
    main()
