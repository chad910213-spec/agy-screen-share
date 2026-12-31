"""Bounded adaptive sampling. Poll mouse button state only during active sharing."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
from typing import Any

import win_capture

_user32 = ctypes.windll.user32
_user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
_user32.GetAsyncKeyState.restype = wt.SHORT
_user32.WindowFromPoint.argtypes = [wt.POINT]
_user32.WindowFromPoint.restype = wt.HWND
_user32.GetAncestor.argtypes = [wt.HWND, wt.UINT]
_user32.GetAncestor.restype = wt.HWND


def _in_source(st: dict[str, Any], pos: tuple[int, int]) -> bool:
    if st["mode"] == "all":
        return True
    if st["mode"] == "monitor":
        left, top, right, bottom = st["identity"]["bounds"]
        return left <= pos[0] < right and top <= pos[1] < bottom
    hwnd = _user32.WindowFromPoint(wt.POINT(*pos))
    return bool(hwnd and _user32.GetAncestor(hwnd, 2) == st["hwnd"])  # GA_ROOT


class SamplingPlan:
    """Per-session timer with a short follow-up after an observed mouse press."""

    def __init__(self, st: dict[str, Any]) -> None:
        self.interval = max(0.05, min(5.0, st["interval_ms"] / 1000))
        self.adaptive = st["adaptive_sampling"]
        self.due = 0.0
        self.unchanged = 0
        self._buttons: int | None = None
        self._last_pos: tuple[int, int] | None = None
        self._pending_click = False
        self._earliest = 0.0

    def poll(self, st: dict[str, Any], now: float) -> str | None:
        if self.adaptive:
            buttons = sum(1 << i for i in (1, 2) if _user32.GetAsyncKeyState(i) & 0x8000)
            pressed = self._buttons is not None and buttons & ~self._buttons
            self._buttons = buttons
            pos = win_capture.get_cursor_screen_pos()
            if pos and (pressed or (self.unchanged and self._last_pos != pos)) and _in_source(st, pos):
                if pressed:
                    self._pending_click = True
                self.unchanged = 0
                self.due = min(self.due, now)
            self._last_pos = pos
        if now < max(self.due, self._earliest):
            return None
        trigger = "click" if self._pending_click else "interval"
        self._pending_click = False
        return trigger

    def sampled(self, started: float, changed: bool, trigger: str) -> None:
        self._earliest = started + min(0.2, self.interval)
        delay = self.interval
        if self.adaptive:
            self.unchanged = 0 if changed or trigger == "click" else self.unchanged + 1
            # At fast demo settings (<=0.2s) keep observing through a 30 s demo, even
            # if the user is waiting for a delayed, single-frame notification.
            idle_after = int(round(30.0 / self.interval)) if self.interval <= 0.2 else 3
            if trigger == "click":
                delay = min(0.2, self.interval)
            elif self.unchanged >= idle_after:
                delay = max(self.interval, min(3.0, self.interval * (2 if self.unchanged < idle_after+3 else 4)))
        self.due = started + delay
