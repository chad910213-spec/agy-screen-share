"""Floating Teams-style screen-share control bar for Google Antigravity."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import io
import os
import sys
import time
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Any

_user32 = ctypes.windll.user32
_user32.GetParent.argtypes = [wt.HWND]
_user32.GetParent.restype = wt.HWND

from PIL import Image, ImageTk

from share_state import (
    LATEST_IMAGE_FILE,
    LATEST_TIMELINE_FILE,
    clear_ui_info,
    focus_existing_ui,
    read_state,
    set_sharing,
    stop_sharing,
    write_state,
    write_ui_info,
)

INTERVAL_OPTIONS = [
    ("0.2 秒", 200),
    ("0.3 秒", 300),
    ("0.5 秒", 500),
    ("0.8 秒", 800),
    ("1.0 秒", 1000),
    ("2.0 秒", 2000),
]
from win_capture import (
    OWN_BAR_TITLE,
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
        self.last_sent_at = 0.0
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

        self.preview_btn = self._make_btn(top_row, "預覽一幀", self._preview_frame, padx=10)
        self.preview_btn.pack(side="left", padx=(0, 6))

        self.agy_btn = self._make_btn(top_row, "AGY 視角", self._open_agy_viewer, padx=10)
        self.agy_btn.pack(side="left", padx=(0, 6))

        self.collapse_btn = self._make_btn(top_row, "收合", self._toggle_compact, padx=8)
        self.collapse_btn.pack(side="left")

        # Row 2: subtle info bar
        info_row = tk.Frame(self.full_frame, bg=BG)
        info_row.pack(fill="x", pady=(6, 0))
        self.info_lbl = tk.Label(
            info_row,
            text="選擇視窗或螢幕後按「開始分享」；在 AGY 語音模式說「幫我看畫面」即可即時檢視（關閉視窗自動停止）",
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
            text="AGY 未分享",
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
                    "hwnd": 0,
                    "title": "",
                    "label": m["label"],
                }
            )
        if len(monitors) > 1:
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
                    "title": title,
                    "label": f"[視窗] {short}{suffix}",
                }
            )
        return items

    def _refresh_targets(self, preserve_state: bool = False) -> None:
        prev = self._selected_target()
        self.targets = self._build_target_list()
        labels = [t["label"] for t in self.targets]
        self.combo["values"] = labels
        if not labels:
            self.target_var.set("")
            return

        selected_idx = 0
        if preserve_state:
            st = read_state()
            selected_idx = self._find_matching_index(st)
        elif prev:
            selected_idx = self._find_matching_index(prev)

        self.combo.current(selected_idx)

    def _find_matching_index(self, ref: dict[str, Any]) -> int:
        mode = ref.get("mode")
        for idx, t in enumerate(self.targets):
            if t["mode"] != mode:
                continue
            if mode == "all":
                return idx
            if mode == "monitor" and int(t["monitor_index"]) == int(ref.get("monitor_index", 1)):
                return idx
            if mode == "window":
                if ref.get("hwnd") and int(t["hwnd"]) == int(ref["hwnd"]):
                    return idx
                if ref.get("title") and t["title"] == ref["title"]:
                    return idx
        return 0

    def _selected_target(self) -> dict[str, Any] | None:
        idx = self.combo.current()
        if 0 <= idx < len(self.targets):
            return self.targets[idx]
        return None

    def _selected_interval_ms(self) -> int:
        idx = self.interval_combo.current()
        if 0 <= idx < len(INTERVAL_OPTIONS):
            return INTERVAL_OPTIONS[idx][1]
        return 800

    def _on_interval_selected(self, _event: Any = None) -> None:
        ms = self._selected_interval_ms()
        new_st = write_state({"interval_ms": ms})
        self.last_state_ts = float(new_st.get("updated_at", 0.0))
        self._apply_state_to_ui(new_st)

    def _on_target_selected(self, _event: Any = None) -> None:
        target = self._selected_target()
        if not target:
            return
        st = read_state()
        if st.get("active"):
            new_st = set_sharing(
                active=True,
                mode=target["mode"],
                hwnd=target["hwnd"],
                title=target["title"],
                monitor_index=target["monitor_index"],
                label=target["label"],
                interval_ms=self._selected_interval_ms(),
            )
            self.last_state_ts = float(new_st.get("updated_at", 0.0))
            self._apply_state_to_ui(new_st)

    def _toggle_share(self) -> None:
        st = read_state()
        if st.get("active"):
            new_st = stop_sharing()
        else:
            target = self._selected_target()
            if not target:
                self._refresh_targets(False)
                target = self._selected_target()
            if not target:
                messagebox.showwarning(OWN_BAR_TITLE, "找不到可分享的視窗或螢幕。")
                return
            new_st = set_sharing(
                active=True,
                mode=target["mode"],
                hwnd=target["hwnd"],
                title=target["title"],
                monitor_index=target["monitor_index"],
                label=target["label"],
                interval_ms=self._selected_interval_ms(),
            )
        self.last_state_ts = float(new_st.get("updated_at", 0.0))
        self._apply_state_to_ui(new_st)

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
        target = self._selected_target()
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

        # Fit comfortably within 960x580
        preview_img.thumbnail((960, 580), Image.Resampling.LANCZOS)

        if self.preview_win and self.preview_win.winfo_exists():
            self.preview_win.destroy()

        win = tk.Toplevel(self.root)
        self.preview_win = win
        win.title(f"預覽一幀 — {meta['label']} ({meta['orig_width']}x{meta['orig_height']})")
        win.configure(bg=BG)
        win.attributes("-topmost", True)
        self.preview_photo = ImageTk.PhotoImage(preview_img)

        lbl = tk.Label(win, image=self.preview_photo, bg=BG, bd=0)
        lbl.pack(padx=10, pady=(10, 6))

        foot = tk.Frame(win, bg=BG)
        foot.pack(fill="x", padx=10, pady=(0, 10))
        tk.Label(
            foot,
            text=f"來源：{meta['label']} ｜ 傳送尺寸：{w}x{h} ｜ 這就是 AGY 看到的畫面",
            bg=BG,
            fg=MUTED,
            font=("Microsoft JhengHei UI", 8),
        ).pack(side="left")
        self._make_btn(foot, "關閉預覽", win.destroy, padx=10, pady=3).pack(side="right")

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
        win.title("AGY 實際看到的畫面（自動同步・不會被截圖）")
        win.configure(bg=BG)
        win.attributes("-topmost", True)
        win.resizable(False, False)

        # Header controls
        head = tk.Frame(win, bg=BG)
        head.pack(fill="x", padx=10, pady=(10, 6))
        tk.Label(
            head,
            text="每次 AGY 讀取畫面時自動更新：",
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
            text="AGY 尚未讀取任何畫面。\n開始分享並開口問 AGY「幫我看畫面」後，這裡會立即顯示它實際看到的畫面。",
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
        if mode == "single" and LATEST_IMAGE_FILE.exists():
            target_path = LATEST_IMAGE_FILE
            desc = "檢視：最新單張畫面"
        elif mode == "timeline" and LATEST_TIMELINE_FILE.exists():
            target_path = LATEST_TIMELINE_FILE
            desc = "檢視：最新時間軸連環圖"
        else:
            raw_path = str(st.get("last_sent_path") or "")
            if raw_path and os.path.exists(raw_path):
                target_path = raw_path
            elif LATEST_IMAGE_FILE.exists():
                target_path = LATEST_IMAGE_FILE
            elif LATEST_TIMELINE_FILE.exists():
                target_path = LATEST_TIMELINE_FILE
            desc = str(st.get("last_sent_summary") or "最新畫面")

        if not target_path:
            self.agy_photo = None
            self.agy_img_lbl.configure(
                image="",
                text="AGY 尚未讀取任何畫面。\n開始分享並開口問 AGY「幫我看畫面」後，這裡會立即顯示它實際看到的畫面。",
                width=72,
                height=18,
            )
            self.agy_info_lbl.configure(text="尚未有傳送紀錄")
            return

        try:
            with Image.open(target_path) as im:
                view_img = im.convert("RGB")
            view_img.thumbnail((880, 520), Image.Resampling.LANCZOS)
            self.agy_photo = ImageTk.PhotoImage(view_img)
            self.agy_img_lbl.configure(image=self.agy_photo, text="", width=0, height=0)
            sent_at = float(st.get("last_sent_at") or os.path.getmtime(target_path))
            ts = time.strftime("%H:%M:%S", time.localtime(sent_at))
            self.agy_info_lbl.configure(text=f"AGY 於 {ts} 看到：{desc}")
        except Exception as exc:
            self.agy_info_lbl.configure(text=f"讀取畫面失敗：{exc}")

    def _apply_state_to_ui(self, state: dict[str, Any]) -> None:
        active = bool(state.get("active"))
        label = str(state.get("label") or "尚未選擇")
        short_label = label if len(label) <= 28 else label[:25] + "..."
        last_cap = float(state.get("last_capture_at") or 0.0)
        count = int(state.get("capture_count") or 0)
        interval_ms = int(state.get("interval_ms") or 800)
        buf_count = int(state.get("buffer_count") or 0)
        buf_span = float(state.get("buffer_span_sec") or 0.0)

        # Sync interval dropdown display
        for idx, (_, ms) in enumerate(INTERVAL_OPTIONS):
            if ms == interval_ms:
                if self.interval_combo.current() != idx:
                    self.interval_combo.current(idx)
                break

        sec_lbl = f"{interval_ms / 1000:.1f}s"
        if active:
            self.dot.configure(fg=GREEN)
            self.status_lbl.configure(text="連貫錄幀中", fg=GREEN)
            self.toggle_btn.configure(text="停止分享", bg=RED, activebackground=RED_HOVER)
            self.compact_frame.configure(highlightbackground=GREEN)
            self.compact_dot.configure(fg=GREEN)
            self.compact_lbl.configure(text=f"錄幀中({sec_lbl})：{short_label}")
            self.compact_stop_btn.configure(text="停止分享", bg=RED, activebackground=RED_HOVER)
            buf_text = f"緩衝 {buf_count} 幀（涵蓋 {buf_span:.1f} 秒）" if buf_count else "背景錄幀啟動中…"
            if last_cap > 0:
                ts = time.strftime("%H:%M:%S", time.localtime(last_cap))
                self.info_lbl.configure(text=f"每 {sec_lbl} 採樣 ｜ {buf_text} ｜ AGY 上次查看：{ts}（累計 {count} 次）")
            else:
                self.info_lbl.configure(text=f"每 {sec_lbl} 採樣 ｜ {buf_text} ｜ 直接講「這個／剛才這裡」即可查看連貫過程")
        else:
            self.dot.configure(fg=MUTED)
            self.status_lbl.configure(text="未分享", fg=TEXT)
            self.toggle_btn.configure(text="開始分享", bg=BLUE, activebackground=BLUE_HOVER)
            self.compact_frame.configure(highlightbackground=BORDER)
            self.compact_dot.configure(fg=MUTED)
            self.compact_lbl.configure(text="AGY 未分享")
            self.compact_stop_btn.configure(text="開始分享", bg=BLUE, activebackground=BLUE_HOVER)
            self.info_lbl.configure(
                text=f"目前間隔 {sec_lbl} ｜ 選視窗後按「開始分享」即背景持續錄幀（關閉視窗自動停止）"
            )

    def _sync_from_state(self, force: bool = False) -> None:
        st = read_state()
        ts = float(st.get("updated_at") or 0.0)
        if not force and ts == self.last_state_ts:
            return
        self.last_state_ts = ts
        if st.get("active"):
            idx = self._find_matching_index(st)
            if idx == 0 and st.get("mode") == "window":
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
            self._sync_from_state(force=False)
        except Exception:
            pass
        self.root.after(500, self._poll_state)

    def _on_close(self) -> None:
        try:
            stop_sharing()
        except Exception:
            pass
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
