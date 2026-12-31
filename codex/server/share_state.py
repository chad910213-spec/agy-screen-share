"""Shared state management for the Codex Screen Share plugin."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import json
import math
import msvcrt
import os
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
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
_user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
_user32.GetWindowThreadProcessId.restype = wt.DWORD
_user32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
_user32.ShowWindow.restype = wt.BOOL
_user32.SetForegroundWindow.argtypes = [wt.HWND]
_user32.SetForegroundWindow.restype = wt.BOOL

PLUGIN_DIR = Path(__file__).resolve().parent.parent
INSTANCE_ID = os.environ.get("CODEX_SHARE_INSTANCE", "")
if INSTANCE_ID and uuid.UUID(hex=INSTANCE_ID).hex != INSTANCE_ID:
    raise ValueError("無效的控制列識別碼。")
STATE_DIR = PLUGIN_DIR / "state" / INSTANCE_ID
SETTINGS_FILE = PLUGIN_DIR / "state" / "settings.json"
_SETTINGS = ("interval_ms","adaptive_sampling","event_memory","uia_text","audio_seconds",
             "ocr_interval_ms","buffer_seconds","buffer_max_frames","buffer_max_mb","jpeg_quality","change_threshold")
STATE_FILE = STATE_DIR / "share_state.json"
UI_PID_FILE = STATE_DIR / "ui_pid.json"
LATEST_IMAGE_FILE = STATE_DIR / "latest.jpg"
LATEST_TIMELINE_FILE = STATE_DIR / "latest_timeline.jpg"
LATEST_AUDIO_FILE = STATE_DIR / "latest_audio.wav"

_THREAD_LOCK = threading.Lock()

_EMPTY_SESSION: dict[str, Any] = {
    "active": False,
    "session_id": "",
    "identity": {},
    "redaction": {},
    "buffer_count": 0,
    "buffer_span_sec": 0.0,
    "buffer_bytes": 0,
    "event_count": 0,
    "ocr_lang": "",
    "last_capture_at": 0.0,
    "capture_count": 0,
    "last_sent_kind": "",
    "last_sent_path": "",
    "last_sent_summary": "",
    "last_sent_at": 0.0,
}

DEFAULT_STATE: dict[str, Any] = {
    **_EMPTY_SESSION,
    "mode": "monitor",  # "window" | "monitor" | "all"
    "hwnd": 0,
    "title": "",
    "monitor_index": 1,
    "label": "尚未選擇",
    "interval_ms": 800,
    "adaptive_sampling": True,
    "event_memory": True,
    "uia_text": True,
    "audio_capture": False,
    "audio_seconds": 60,
    "ocr_interval_ms": 2000,
    "buffer_seconds": 120,
    "buffer_max_frames": 300,
    "buffer_max_mb": 128,
    "jpeg_quality": 78,
    "change_threshold": 1.6,
    "last_error": "",
    "updated_at": 0.0,
    "open_viewer_req": 0,
}


def ensure_state_dir() -> Path:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    return STATE_DIR


@contextmanager
def _state_lock() -> Iterator[None]:
    """Serialize the entire read/modify/replace cycle across the MCP worker and UI."""
    # A separate file stays stable when the JSON gets atomically replaced.
    with _THREAD_LOCK, (ensure_state_dir() / "share.lock").open("a+b") as lock:
        lock.seek(0)
        deadline = time.monotonic() + 5.0
        while True:
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except PermissionError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.005)
        try:
            yield
        finally:
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


def _atomic_write(path: Path, payload: bytes) -> None:
    ensure_state_dir()
    tmp = path.with_suffix(f".{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_bytes(payload)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    _atomic_write(path, json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8"))


def _read_locked() -> dict[str, Any]:
    state = DEFAULT_STATE.copy()
    try:
        raw = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            state.update(raw)
    except FileNotFoundError:
        if INSTANCE_ID and SETTINGS_FILE.is_file():
            try:
                settings = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
                if isinstance(settings, dict):
                    state.update(clamp_settings(**{k: settings[k] for k in _SETTINGS if k in settings}))
            except (ValueError, TypeError, OSError, OverflowError):
                pass
    except ValueError:
        pass
    # An older install may have left both an active flag and cached previews.
    if state["active"] is not True or not isinstance(state["session_id"], str) or not state["session_id"]:
        state.update(_EMPTY_SESSION, identity={}, redaction={})
    return state


def read_state() -> dict[str, Any]:
    with _state_lock():
        return _read_locked()


def _save_locked(state: dict[str, Any]) -> dict[str, Any]:
    state["updated_at"] = time.time()
    _atomic_write_json(STATE_FILE, state)
    return state


def write_state(updates: dict[str, Any]) -> dict[str, Any]:
    with _state_lock():
        state = _read_locked()
        state.update(updates)
        return _save_locked(state)


def recommended_event_limit(buffer_seconds: int | float) -> int:
    """Scale OCR text event retention with target duration (text records are small in RAM)."""
    sec = max(10, min(900, int(round(float(buffer_seconds)))))
    return max(600, min(5000, sec * 4))


def recommend_capacity_for(
    buffer_seconds: int | float,
    interval_ms: int | float,
    *,
    jpeg_quality: int | float = 78,
) -> dict[str, int]:
    """Compute matching max_frames and max_mb for a given (buffer_seconds, interval_ms) pair."""
    sec = max(10, min(900, int(round(float(buffer_seconds)))))
    iv_ms = max(50, min(5000, int(round(float(interval_ms)))))
    q = max(50, min(95, int(round(float(jpeg_quality)))))
    raw_frames = int(math.ceil((sec / (iv_ms / 1000.0)) * 1.15))
    frames = max(60, min(3500, int(math.ceil(raw_frames / 50.0) * 50)))
    # Calibrated to live 1080p frames (~0.24-0.26 MiB at q=78, scaling with quality)
    per_frame_mb = (120.0 + (q - 50) * 3.8) / 1024.0
    est_mb = frames * per_frame_mb * 1.08
    max_mb = max(128, min(1024, int(math.ceil(est_mb / 64.0) * 64)))
    if sec >= 120 and frames >= 300 and max_mb < 256:
        max_mb = 256
    return {"buffer_max_frames": frames, "buffer_max_mb": max_mb}


def recommend_settings_for_duration(buffer_seconds: int | float) -> dict[str, Any]:
    """Compute balanced capture/OCR settings using the full 50ms / 3500-frame / 1024-MiB range."""
    sec = max(10, min(900, int(round(float(buffer_seconds)))))
    if sec <= 15:
        interval_ms = 50
    elif sec <= 30:
        interval_ms = 100
    else:
        candidates = (200, 300, 500, 800, 1000, 1500, 2000)
        interval_ms = candidates[-1]
        for iv_ms in candidates:
            if (sec / (iv_ms / 1000.0)) <= 3100:
                interval_ms = iv_ms
                break
    quality = 82 if sec <= 60 else 78
    cap = recommend_capacity_for(sec, interval_ms, jpeg_quality=quality)
    ocr_interval_ms = 1000 if sec <= 120 or sec > 600 else 2000
    return {
        "buffer_seconds": sec,
        "interval_ms": interval_ms,
        "buffer_max_frames": cap["buffer_max_frames"],
        "buffer_max_mb": cap["buffer_max_mb"],
        "ocr_interval_ms": ocr_interval_ms,
        "jpeg_quality": quality,
        "change_threshold": 1.6,
        "event_max_items": recommended_event_limit(sec),
    }


def clamp_settings(
    *,
    interval_ms: int | float | None = None,
    buffer_seconds: int | float | None = None,
    buffer_max_frames: int | float | None = None,
    buffer_max_mb: int | float | None = None,
    adaptive_sampling: bool | None = None,
    event_memory: bool | None = None,
    uia_text: bool | None = None,
    audio_capture: bool | None = None,
    audio_seconds: int | float | None = None,
    ocr_interval_ms: int | float | None = None,
    jpeg_quality: int | float | None = None,
    change_threshold: float | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if interval_ms is not None:
        out["interval_ms"] = max(50, min(5000, int(round(float(interval_ms)))))
    if buffer_seconds is not None:
        out["buffer_seconds"] = max(10, min(900, int(round(float(buffer_seconds)))))
    if buffer_max_frames is not None:
        out["buffer_max_frames"] = max(20, min(3500, int(round(float(buffer_max_frames)))))
    if buffer_max_mb is not None:
        out["buffer_max_mb"] = max(16, min(1024, int(round(float(buffer_max_mb)))))
    if adaptive_sampling is not None:
        out["adaptive_sampling"] = bool(adaptive_sampling)
    if event_memory is not None:
        out["event_memory"] = bool(event_memory)
    if uia_text is not None:
        out["uia_text"] = bool(uia_text)
    if audio_capture is not None:
        out["audio_capture"] = bool(audio_capture)
    if audio_seconds is not None:
        out["audio_seconds"] = max(10, min(120, int(round(float(audio_seconds)))))
    if ocr_interval_ms is not None:
        out["ocr_interval_ms"] = max(1000, min(15000, int(round(float(ocr_interval_ms)))))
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
    buffer_max_mb: int | float | None = None,
    adaptive_sampling: bool | None = None,
    event_memory: bool | None = None,
    uia_text: bool | None = None,
    audio_capture: bool | None = None,
    audio_seconds: int | float | None = None,
    ocr_interval_ms: int | float | None = None,
    jpeg_quality: int | float | None = None,
    change_threshold: float | None = None,
) -> dict[str, Any]:
    updates = clamp_settings(
        interval_ms=interval_ms,
        buffer_seconds=buffer_seconds,
        buffer_max_frames=buffer_max_frames,
        buffer_max_mb=buffer_max_mb,
        adaptive_sampling=adaptive_sampling,
        event_memory=event_memory,
        uia_text=uia_text,
        audio_capture=audio_capture,
        audio_seconds=audio_seconds,
        ocr_interval_ms=ocr_interval_ms,
        jpeg_quality=jpeg_quality,
        change_threshold=change_threshold,
    )
    state = write_state(updates) if updates else read_state()
    if updates.get("audio_capture") is False:
        LATEST_AUDIO_FILE.unlink(missing_ok=True)
    if updates and INSTANCE_ID:
        _atomic_write_json(SETTINGS_FILE, {k: state[k] for k in _SETTINGS})
    return state


def clean_instance() -> None:
    """Remove only this stdio process's temporary state and mirror images."""
    if not INSTANCE_ID or not STATE_DIR.exists():
        return
    try:
        stop_sharing()
        for path in (STATE_FILE, UI_PID_FILE, STATE_DIR / "share.lock"):
            path.unlink(missing_ok=True)
        STATE_DIR.rmdir()
    except OSError:
        # A control bar can hold the lock while exiting. Its poller retries.
        pass


def server_connected() -> bool:
    return bool(INSTANCE_ID and _pid_alive(int(os.environ.get("CODEX_SHARE_PARENT", "0"))))


def set_sharing(
    *,
    active: bool,
    mode: str | None = None,
    hwnd: int | None = None,
    title: str | None = None,
    monitor_index: int | None = None,
    label: str | None = None,
    interval_ms: int | None = None,
    identity: dict[str, Any] | None = None,
    redaction: dict[str, Any] | None = None,
) -> dict[str, Any]:
    updates: dict[str, Any] = {}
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
    with _state_lock():
        state = _read_locked()
        if active and state["active"] and state["redaction"]:
            raise RuntimeError("請先停止目前的遮罩分享，再選擇新的分享來源。")
        state.update(updates)
        _clear_session_locked(state)
        if active:
            if state["last_error"]:
                _save_locked(state)
                raise RuntimeError(state["last_error"])
            state.update(
                active=True,
                session_id=uuid.uuid4().hex,
                identity=dict(identity or {}),
                redaction=dict(redaction or {}),
            )
        return _save_locked(state)


def _clear_session_locked(state: dict[str, Any], last_error: str = "") -> None:
    state.update(_EMPTY_SESSION, identity={}, redaction={}, last_error=last_error)
    failed = []
    for path in (LATEST_IMAGE_FILE, LATEST_TIMELINE_FILE, LATEST_AUDIO_FILE):
        # Windows may briefly hold the file open during viewer refresh.
        for attempt in range(5):
            try:
                path.unlink(missing_ok=True)
                break
            except OSError:
                if attempt == 4:
                    failed.append(path.name)
                else:
                    time.sleep(0.02)
    if failed:
        state["last_error"] = f"{last_error} 無法清除暫存影像：{', '.join(failed)}。".strip()


def stop_sharing(*, session_id: str | None = None, last_error: str = "") -> dict[str, Any]:
    """A delayed capture error must never stop a newer share."""
    with _state_lock():
        state = _read_locked()
        if session_id is not None and state["session_id"] != session_id:
            return state
        _clear_session_locked(state, last_error)
        return _save_locked(state)


def update_buffer_stats(
    buffer_count: int,
    buffer_span_sec: float,
    *,
    session_id: str,
    buffer_bytes: int = 0,
    last_error: str = "",
    event_count: int | None = None,
    ocr_lang: str | None = None,
) -> None:
    with _state_lock():
        state = _read_locked()
        if not state["active"] or state["session_id"] != session_id:
            return
        next_events = state["event_count"] if event_count is None else int(event_count)
        next_lang = state["ocr_lang"] if ocr_lang is None else str(ocr_lang)
        if (
            state["buffer_count"] == buffer_count
            and abs(state["buffer_span_sec"] - buffer_span_sec) < 0.4
            and state["buffer_bytes"] == buffer_bytes
            and state["last_error"] == last_error
            and state["event_count"] == next_events
            and state["ocr_lang"] == next_lang
        ):
            return
        state.update(
            buffer_count=int(buffer_count),
            buffer_span_sec=round(float(buffer_span_sec), 1),
            buffer_bytes=int(buffer_bytes),
            last_error=last_error,
            event_count=next_events,
            ocr_lang=next_lang,
        )
        _save_locked(state)


def _record(image_bytes: bytes, summary: str, session_id: str, kind: str, path: Path) -> Path:
    with _state_lock():
        state = _read_locked()
        if not state["active"] or state["session_id"] != session_id:
            raise RuntimeError("分享已停止或已切換來源，已捨棄本次影像。")
        _atomic_write(path, image_bytes)
        now = time.time()
        state.update(
            last_capture_at=now,
            capture_count=int(state["capture_count"]) + 1,
            last_sent_kind=kind,
            last_sent_path=str(path),
            last_sent_summary=summary,
            last_sent_at=now,
        )
        _save_locked(state)
    return path


def record_timeline(image_bytes: bytes, summary: str = "", *, session_id: str) -> Path:
    return _record(image_bytes, summary or "時間軸連環圖", session_id, "timeline", LATEST_TIMELINE_FILE)


def record_capture(image_bytes: bytes, summary: str = "", *, session_id: str) -> Path:
    return _record(image_bytes, summary or "單張即時畫面", session_id, "single", LATEST_IMAGE_FILE)


def record_audio(wav_bytes: bytes, *, session_id: str) -> Path:
    """Write ephemeral session-bound WAV snippet (wiped on stop/switch; never alters image mirror)."""
    with _state_lock():
        state = _read_locked()
        if not state["active"] or state["session_id"] != session_id:
            raise RuntimeError("分享已停止或已切換來源，已捨棄本次音訊。")
        if not state["audio_capture"]:
            raise RuntimeError("音訊已關閉。")
        _atomic_write(LATEST_AUDIO_FILE, wav_bytes)
    return LATEST_AUDIO_FILE


def request_open_viewer() -> dict[str, Any]:
    with _state_lock():
        state = _read_locked()
        state["open_viewer_req"] = int(state["open_viewer_req"]) + 1
        return _save_locked(state)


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


def current_ui_hwnd() -> int:
    """Require a live control bar, even if the OS has recycled a stale PID."""
    info = read_ui_info()
    pid = int(info.get("pid", 0))
    hwnd = int(info.get("hwnd", 0))
    owner = wt.DWORD()
    if not hwnd or not _user32.IsWindow(hwnd):
        return 0
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
    return hwnd if owner.value == pid and _pid_alive(pid) else 0


def focus_existing_ui() -> bool:
    """Return True if an existing control bar process is alive (and bring it to front)."""
    hwnd = current_ui_hwnd()
    if not hwnd:
        return False
    _user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    _user32.SetForegroundWindow(hwnd)
    return True
