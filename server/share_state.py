"""Shared state management for the AGY Screen Share plugin."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import json
import os
import time
from pathlib import Path
from typing import Any

_kernel32 = ctypes.windll.kernel32
_kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
_kernel32.OpenProcess.restype = wt.HANDLE
_kernel32.GetExitCodeProcess.argtypes = [wt.HANDLE, ctypes.POINTER(wt.DWORD)]
_kernel32.GetExitCodeProcess.restype = wt.BOOL
_kernel32.CloseHandle.argtypes = [wt.HANDLE]
_kernel32.CloseHandle.restype = wt.BOOL

_user32 = ctypes.windll.user32
_user32.IsWindow.argtypes = [wt.HWND]
_user32.IsWindow.restype = wt.BOOL
_user32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
_user32.ShowWindow.restype = wt.BOOL
_user32.SetForegroundWindow.argtypes = [wt.HWND]
_user32.SetForegroundWindow.restype = wt.BOOL

PLUGIN_DIR = Path(__file__).resolve().parent.parent
STATE_DIR = PLUGIN_DIR / "state"
STATE_FILE = STATE_DIR / "share_state.json"
UI_PID_FILE = STATE_DIR / "ui_pid.json"
LATEST_IMAGE_FILE = STATE_DIR / "latest.jpg"
LATEST_TIMELINE_FILE = STATE_DIR / "latest_timeline.jpg"

DEFAULT_STATE: dict[str, Any] = {
    "active": False,
    "mode": "monitor",  # "window" | "monitor" | "all"
    "hwnd": 0,
    "title": "",
    "monitor_index": 1,
    "label": "尚未選擇",
    "interval_ms": 800,
    "buffer_seconds": 120,
    "buffer_max_frames": 300,
    "jpeg_quality": 78,
    "change_threshold": 1.6,
    "buffer_count": 0,
    "buffer_span_sec": 0.0,
    "updated_at": 0.0,
    "last_capture_at": 0.0,
    "capture_count": 0,
    "last_sent_kind": "",
    "last_sent_path": "",
    "last_sent_summary": "",
    "last_sent_at": 0.0,
    "open_viewer_req": 0,
}


def ensure_state_dir() -> Path:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    return STATE_DIR


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    ensure_state_dir()
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    payload = json.dumps(data, ensure_ascii=False, indent=2)
    tmp.write_text(payload, encoding="utf-8")
    os.replace(tmp, path)


def read_state() -> dict[str, Any]:
    state = dict(DEFAULT_STATE)
    try:
        if STATE_FILE.exists():
            raw = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                state.update(raw)
    except Exception:
        pass
    return state


def write_state(updates: dict[str, Any]) -> dict[str, Any]:
    state = read_state()
    state.update(updates)
    state["updated_at"] = time.time()
    _atomic_write_json(STATE_FILE, state)
    return state


def clamp_settings(
    *,
    interval_ms: int | float | None = None,
    buffer_seconds: int | float | None = None,
    buffer_max_frames: int | float | None = None,
    jpeg_quality: int | float | None = None,
    change_threshold: float | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if interval_ms is not None:
        out["interval_ms"] = max(200, min(5000, int(round(float(interval_ms)))))
    if buffer_seconds is not None:
        out["buffer_seconds"] = max(10, min(600, int(round(float(buffer_seconds)))))
    if buffer_max_frames is not None:
        out["buffer_max_frames"] = max(20, min(1000, int(round(float(buffer_max_frames)))))
    if jpeg_quality is not None:
        out["jpeg_quality"] = max(50, min(95, int(round(float(jpeg_quality)))))
    if change_threshold is not None:
        out["change_threshold"] = round(max(0.2, min(15.0, float(change_threshold))), 2)
    return out


def update_settings(
    *,
    interval_ms: int | float | None = None,
    buffer_seconds: int | float | None = None,
    buffer_max_frames: int | float | None = None,
    jpeg_quality: int | float | None = None,
    change_threshold: float | None = None,
) -> dict[str, Any]:
    updates = clamp_settings(
        interval_ms=interval_ms,
        buffer_seconds=buffer_seconds,
        buffer_max_frames=buffer_max_frames,
        jpeg_quality=jpeg_quality,
        change_threshold=change_threshold,
    )
    return write_state(updates) if updates else read_state()


def set_sharing(
    *,
    active: bool,
    mode: str | None = None,
    hwnd: int | None = None,
    title: str | None = None,
    monitor_index: int | None = None,
    label: str | None = None,
    interval_ms: int | None = None,
) -> dict[str, Any]:
    updates: dict[str, Any] = {"active": bool(active)}
    if mode is not None:
        updates["mode"] = mode
    if hwnd is not None:
        updates["hwnd"] = int(hwnd)
    if title is not None:
        updates["title"] = str(title)
    if monitor_index is not None:
        updates["monitor_index"] = int(monitor_index)
    if label is not None:
        updates["label"] = str(label)
    if interval_ms is not None:
        updates.update(clamp_settings(interval_ms=interval_ms))
    return write_state(updates)


def stop_sharing() -> dict[str, Any]:
    return write_state({"active": False, "buffer_count": 0, "buffer_span_sec": 0.0})


def update_buffer_stats(buffer_count: int, buffer_span_sec: float) -> None:
    st = read_state()
    if not st.get("active"):
        return
    if int(st.get("buffer_count", 0)) == int(buffer_count) and abs(float(st.get("buffer_span_sec", 0.0)) - float(buffer_span_sec)) < 0.4:
        return
    write_state({"buffer_count": int(buffer_count), "buffer_span_sec": round(float(buffer_span_sec), 1)})


def record_timeline(image_bytes: bytes, summary: str = "") -> Path:
    ensure_state_dir()
    tmp = LATEST_TIMELINE_FILE.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_bytes(image_bytes)
    os.replace(tmp, LATEST_TIMELINE_FILE)
    now = time.time()
    state = read_state()
    write_state(
        {
            "last_capture_at": now,
            "capture_count": int(state.get("capture_count", 0)) + 1,
            "last_sent_kind": "timeline",
            "last_sent_path": str(LATEST_TIMELINE_FILE),
            "last_sent_summary": summary or "時間軸連環圖",
            "last_sent_at": now,
        }
    )
    return LATEST_TIMELINE_FILE


def record_capture(image_bytes: bytes, summary: str = "") -> Path:
    ensure_state_dir()
    tmp = LATEST_IMAGE_FILE.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_bytes(image_bytes)
    os.replace(tmp, LATEST_IMAGE_FILE)
    now = time.time()
    state = read_state()
    write_state(
        {
            "last_capture_at": now,
            "capture_count": int(state.get("capture_count", 0)) + 1,
            "last_sent_kind": "single",
            "last_sent_path": str(LATEST_IMAGE_FILE),
            "last_sent_summary": summary or "單張即時畫面",
            "last_sent_at": now,
        }
    )
    return LATEST_IMAGE_FILE


def request_open_viewer() -> dict[str, Any]:
    state = read_state()
    return write_state({"open_viewer_req": int(state.get("open_viewer_req", 0)) + 1})


def write_ui_info(pid: int, hwnd: int = 0) -> None:
    _atomic_write_json(
        UI_PID_FILE,
        {"pid": int(pid), "hwnd": int(hwnd), "updated_at": time.time()},
    )


def read_ui_info() -> dict[str, Any]:
    try:
        if UI_PID_FILE.exists():
            data = json.loads(UI_PID_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


def clear_ui_info(expected_pid: int | None = None) -> None:
    try:
        if not UI_PID_FILE.exists():
            return
        if expected_pid is not None:
            info = read_ui_info()
            if int(info.get("pid", 0)) != int(expected_pid):
                return
        UI_PID_FILE.unlink(missing_ok=True)
    except Exception:
        pass


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    STILL_ACTIVE = 259
    handle = _kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return False
    try:
        code = wt.DWORD(0)
        if _kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return code.value == STILL_ACTIVE
        return False
    finally:
        _kernel32.CloseHandle(handle)


def focus_existing_ui() -> bool:
    """Return True if an existing control bar process is alive (and bring it to front)."""
    info = read_ui_info()
    pid = int(info.get("pid", 0))
    hwnd = int(info.get("hwnd", 0))
    if not _pid_alive(pid):
        return False
    if hwnd:
        if _user32.IsWindow(wt.HWND(hwnd)):
            SW_RESTORE = 9
            _user32.ShowWindow(wt.HWND(hwnd), SW_RESTORE)
            _user32.SetForegroundWindow(wt.HWND(hwnd))
            return True
    return True
