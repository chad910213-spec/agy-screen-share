"""RAM-only Windows WASAPI Loopback audio buffer (never touches microphone, attempts to exclude Codex playback)."""

from __future__ import annotations

import base64
import ctypes
import ctypes.wintypes as wt
import io
import json
import logging
import math
import os
import struct
import subprocess
import threading
import time
import wave
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_CREATE_NO_WINDOW = 0x08000000
_WORKER_SCRIPT = Path(__file__).resolve().with_name("wasapi_loopback.ps1")
SAMPLE_RATE = 16000
CHANNELS = 1
SAMPLE_WIDTH = 2  # 16-bit signed PCM
BYTES_PER_SEC = SAMPLE_RATE * CHANNELS * SAMPLE_WIDTH  # 32,000 bytes/sec

def find_host_codex_pid() -> int:
    """Walk Windows parent processes to find Codex/Electron root PID to exclude its voice."""
    try:
        TH32CS_SNAPPROCESS = 0x00000002

        class PROCESSENTRY32W(ctypes.Structure):
            _fields_ = [
                ("dwSize", wt.DWORD),
                ("cntUsage", wt.DWORD),
                ("th32ProcessID", wt.DWORD),
                ("th32DefaultHeapID", ctypes.c_void_p),
                ("th32ModuleID", wt.DWORD),
                ("cntThreads", wt.DWORD),
                ("th32ParentProcessID", wt.DWORD),
                ("pcPriClassBase", wt.LONG),
                ("dwFlags", wt.DWORD),
                ("szExeFile", wt.WCHAR * 260),
            ]

        k32 = ctypes.windll.kernel32
        k32.CreateToolhelp32Snapshot.argtypes = [wt.DWORD, wt.DWORD]
        k32.CreateToolhelp32Snapshot.restype = wt.HANDLE
        k32.Process32FirstW.argtypes = [wt.HANDLE, ctypes.c_void_p]
        k32.Process32FirstW.restype = wt.BOOL
        k32.Process32NextW.argtypes = [wt.HANDLE, ctypes.c_void_p]
        k32.Process32NextW.restype = wt.BOOL
        k32.CloseHandle.argtypes = [wt.HANDLE]
        k32.CloseHandle.restype = wt.BOOL

        snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if not snap or snap == ctypes.c_void_p(-1).value:
            return 0
        parents: dict[int, tuple[int, str]] = {}
        try:
            entry = PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            if k32.Process32FirstW(snap, ctypes.byref(entry)):
                while True:
                    parents[int(entry.th32ProcessID)] = (int(entry.th32ParentProcessID), entry.szExeFile.lower())
                    if not k32.Process32NextW(snap, ctypes.byref(entry)):
                        break
        finally:
            k32.CloseHandle(snap)

        cur = os.getpid()
        seen: set[int] = set()
        found_pid = 0
        while cur and cur not in seen and cur in parents:
            seen.add(cur)
            ppid, name = parents[cur]
            if name.lower() == "codex.exe":
                found_pid = cur
            cur = ppid
        return found_pid
    except Exception:
        return 0


def pcm16_rms(pcm_bytes: bytes) -> int:
    """Compute RMS amplitude (0..32767) of 16-bit signed mono PCM using stdlib struct."""
    n = len(pcm_bytes) // 2
    if n <= 0:
        return 0
    # Sample every 4th sample for fast O(n/4) energy estimate (<0.1ms per 250ms chunk).
    samples = struct.unpack_from(f"<{n}h", pcm_bytes)
    acc = 0
    count = 0
    for s in samples[::4]:
        acc += s * s
        count += 1
    return int(math.sqrt(acc / max(1, count)))


def pcm_to_wav_bytes(pcm_bytes: bytes, sample_rate: int = SAMPLE_RATE) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(CHANNELS)
        wf.setsampwidth(SAMPLE_WIDTH)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
    return buf.getvalue()


@dataclass
class AudioChunk:
    timestamp: float
    pcm_bytes: bytes
    rms: int
    duration_sec: float


class RollingAudioBuffer:
    """Session-isolated, RAM-only WASAPI loopback audio ring buffer (zero long-term persistence)."""

    def __init__(self, *, max_sec: float = 60.0, speech_rms_threshold: int = 180) -> None:
        self._lock = threading.Lock()
        self._max_sec = max(10.0, min(120.0, float(max_sec)))
        self._speech_rms = int(speech_rms_threshold)
        self._chunks: deque[AudioChunk] = deque()
        self._total_bytes = 0
        self._target_key: tuple[Any, ...] | None = None
        self._audio_mode = "off"
        self._last_error = ""
        self._proc: subprocess.Popen[str] | None = None
        self._reader_thread: threading.Thread | None = None
        self._stop_worker = threading.Event()
        self._generation = 0

    def configure(self, *, max_sec: float | None = None) -> None:
        with self._lock:
            if max_sec is not None:
                self._max_sec = max(10.0, min(120.0, float(max_sec)))
            self._prune_locked(time.time())

    def _key_for(self, state: dict[str, Any]) -> tuple[Any, ...]:
        pid = int((state.get("identity") or {}).get("pid") or 0)
        return (
            state.get("session_id"),
            state.get("mode"),
            pid,
            bool(state.get("audio_capture", False)),
        )

    def _matches_locked(self, state: dict[str, Any] | None) -> bool:
        if state is None:
            return True
        return (
            bool(state.get("active"))
            and bool(state.get("audio_capture", False))
            and self._key_for(state) == self._target_key
        )

    def _prune_locked(self, now: float) -> None:
        cutoff = now - self._max_sec
        max_bytes = int((self._max_sec + 2.0) * BYTES_PER_SEC)
        while self._chunks and (self._chunks[0].timestamp < cutoff or self._total_bytes > max_bytes):
            self._total_bytes -= len(self._chunks.popleft().pcm_bytes)

    def _stop_worker_locked(self) -> None:
        self._stop_worker.set()
        proc, self._proc = self._proc, None
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass

    def clear(self) -> None:
        with self._lock:
            self._generation += 1
            self._stop_worker_locked()
            self._chunks.clear()
            self._total_bytes = 0
            self._target_key = None
            self._audio_mode = "off"
            self._last_error = ""

    def close(self) -> None:
        self.clear()

    def push_pcm(self, state: dict[str, Any], pcm_bytes: bytes, *, now: float | None = None, mode: str = "synthetic") -> bool:
        """Direct RAM push helper (used by unit tests and custom providers)."""
        if not state.get("active") or not state.get("audio_capture", False) or not pcm_bytes:
            return False
        ts = time.time() if now is None else float(now)
        key = self._key_for(state)
        rms = pcm16_rms(pcm_bytes)
        dur = len(pcm_bytes) / float(BYTES_PER_SEC)
        with self._lock:
            if self._target_key != key:
                self._generation += 1
                self._stop_worker_locked()
                self._chunks.clear()
                self._total_bytes = 0
                self._target_key = key
            self._audio_mode = mode
            self._last_error = ""
            self._chunks.append(AudioChunk(timestamp=ts, pcm_bytes=pcm_bytes, rms=rms, duration_sec=dur))
            self._total_bytes += len(pcm_bytes)
            self._prune_locked(ts)
            return True

    def sync_session(self, state: dict[str, Any]) -> None:
        """Ensure background WASAPI loopback matches the active share session (or stops cleanly)."""
        if not state.get("active") or not state.get("audio_capture", False):
            self.clear()
            return
        self.configure(max_sec=min(120.0, float(state.get("audio_seconds") or 60.0)))
        key = self._key_for(state)
        with self._lock:
            if self._target_key == key and self._proc is not None and self._proc.poll() is None:
                return
            self._generation += 1
            gen = self._generation
            self._stop_worker_locked()
            self._chunks.clear()
            self._total_bytes = 0
            self._target_key = key
            self._audio_mode = "starting"
            self._last_error = ""
            self._stop_worker = threading.Event()
            stop_ev = self._stop_worker

        mode_name = state.get("mode")
        target_pid = int((state.get("identity") or {}).get("pid") or 0)
        if mode_name == "window" and target_pid <= 0:
            with self._lock:
                if self._generation == gen:
                    self._audio_mode = "error"
                    self._last_error = "缺少視窗程序識別碼，未擷取聲音。"
            return
        if mode_name == "window":
            req_mode, req_pid = "include", target_pid
        else:
            host_pid = find_host_codex_pid()
            req_mode, req_pid = ("exclude", host_pid) if host_pid > 0 else ("device", 0)

        t = threading.Thread(
            target=self._run_worker,
            args=(gen, key, req_mode, req_pid, stop_ev),
            name="wasapi-loopback",
            daemon=True,
        )
        with self._lock:
            if self._generation == gen:
                self._reader_thread = t
                t.start()

    def _run_worker(
        self,
        gen: int,
        key: tuple[Any, ...],
        req_mode: str,
        req_pid: int,
        stop_ev: threading.Event,
    ) -> None:
        proc: subprocess.Popen[str] | None = None
        try:
            proc = subprocess.Popen(
                [
                    "powershell",
                    "-NoProfile",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    str(_WORKER_SCRIPT),
                    "-Mode",
                    str(req_mode),
                    "-TargetPid",
                    str(int(req_pid)),
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                creationflags=_CREATE_NO_WINDOW,
            )
            with self._lock:
                if self._generation != gen or stop_ev.is_set():
                    proc.kill()
                    return
                self._proc = proc

            assert proc.stdout is not None
            header_line = proc.stdout.readline().strip()
            if not header_line:
                raise RuntimeError("系統音訊擷取程序意外中止。")
            header = json.loads(header_line)
            if not header.get("ready"):
                err = str(header.get("error") or "無法啟動系統音訊擷取")
                with self._lock:
                    if self._generation == gen:
                        self._audio_mode = "error"
                        self._last_error = err
                return

            actual_mode = str(header.get("mode") or "device_loopback")
            with self._lock:
                if self._generation == gen:
                    self._audio_mode = actual_mode
                    self._last_error = ""

            for line in proc.stdout:
                if stop_ev.is_set():
                    break
                b64 = line.strip()
                if not b64:
                    continue
                try:
                    pcm = base64.b64decode(b64, validate=True)
                except Exception:
                    continue
                if not pcm:
                    continue
                ts = time.time()
                rms = pcm16_rms(pcm)
                dur = len(pcm) / float(BYTES_PER_SEC)
                with self._lock:
                    if self._generation != gen or self._target_key != key:
                        break
                    self._chunks.append(AudioChunk(timestamp=ts, pcm_bytes=pcm, rms=rms, duration_sec=dur))
                    self._total_bytes += len(pcm)
                    self._prune_locked(ts)
        except Exception as exc:
            logging.debug("WASAPI loopback worker exited (%s)", type(exc).__name__)
            with self._lock:
                if self._generation == gen and not stop_ev.is_set():
                    self._audio_mode = "error"
                    self._last_error = f"系統音訊擷取異常：{type(exc).__name__}"
        finally:
            if proc is not None:
                if proc.poll() is None:
                    try:
                        proc.kill()
                        proc.wait(timeout=1.0)
                    except Exception:
                        pass
                if proc.stdout is not None:
                    try:
                        proc.stdout.close()
                    except Exception:
                        pass

    def stats(self, *, state: dict[str, Any] | None = None, now: float | None = None) -> dict[str, Any]:
        ref_now = time.time() if now is None else float(now)
        with self._lock:
            matches = self._matches_locked(state)
            if matches:
                self._prune_locked(ref_now)
            chunks = list(self._chunks) if matches else []
            mode = self._audio_mode if matches else "off"
            err = self._last_error if matches else ""
            total_b = self._total_bytes if matches else 0
            max_sec = self._max_sec
        buffered = round(sum(c.duration_sec for c in chunks), 2)
        active = round(sum(c.duration_sec for c in chunks if c.rms >= self._speech_rms), 2)
        peak = max((c.rms for c in chunks), default=0)
        return {
            "audio_enabled": bool(state.get("audio_capture", False)) if state is not None else (mode != "off"),
            "audio_mode": mode,
            "audio_buffered_sec": buffered,
            "audio_max_sec": int(round(max_sec)),
            "audio_bytes": total_b,
            "audio_active_sec": active,
            "audio_has_sound": active > 0.0,
            "audio_peak_rms": peak,
            "audio_error": err,
        }

    def export_wav(
        self,
        state: dict[str, Any],
        *,
        seconds: float = 15.0,
        end_ago_sec: float = 0.0,
        now: float | None = None,
    ) -> tuple[bytes, dict[str, Any]]:
        """Slice [now - end_ago_sec - seconds, now - end_ago_sec] from RAM as 16kHz mono WAV."""
        ref_now = time.time() if now is None else float(now)
        seconds = max(2.0, min(60.0, float(seconds)))
        end_ago_sec = max(0.0, min(120.0, float(end_ago_sec)))
        hi = ref_now - end_ago_sec
        lo = hi - seconds

        with self._lock:
            if not self._matches_locked(state):
                raise RuntimeError("目前沒有對應此分享工作階段的系統音訊緩衝。")
            self._prune_locked(ref_now)
            selected = [c for c in self._chunks if lo <= c.timestamp <= hi]
            mode = self._audio_mode
            err = self._last_error

        if not selected:
            detail = f"（{err}）" if err else ""
            raise RuntimeError(f"指定時段內尚未錄到系統音訊{detail}。")

        pcm = b"".join(c.pcm_bytes for c in selected)
        wav_bytes = pcm_to_wav_bytes(pcm, SAMPLE_RATE)
        duration = round(len(pcm) / float(BYTES_PER_SEC), 2)
        active = round(sum(c.duration_sec for c in selected if c.rms >= self._speech_rms), 2)
        peak = max(c.rms for c in selected)

        # Build compact activity ranges relative to ref_now (seconds ago)
        segments: list[dict[str, float]] = []
        seg_start: float | None = None
        seg_end: float = 0.0
        for c in selected:
            if c.rms >= self._speech_rms:
                if seg_start is None:
                    seg_start = c.timestamp - c.duration_sec
                seg_end = c.timestamp
            elif seg_start is not None:
                segments.append({
                    "start_ago_sec": round(max(0.0, ref_now - seg_start), 1),
                    "end_ago_sec": round(max(0.0, ref_now - seg_end), 1),
                })
                seg_start = None
        if seg_start is not None:
            segments.append({
                "start_ago_sec": round(max(0.0, ref_now - seg_start), 1),
                "end_ago_sec": round(max(0.0, ref_now - seg_end), 1),
            })

        return wav_bytes, {
            "audio_mode": mode,
            "sample_rate": SAMPLE_RATE,
            "duration_sec": duration,
            "active_sound_sec": active,
            "has_sound": active > 0.0,
            "peak_rms": peak,
            "sound_segments": segments[:12],
            "bytes": len(wav_bytes),
            "oldest_age_sec": round(max(0.0, ref_now - (selected[0].timestamp - selected[0].duration_sec)), 1),
            "latest_age_sec": round(max(0.0, ref_now - selected[-1].timestamp), 1),
            "privacy_note": "系統音訊僅暫存於記憶體，停止分享或切換來源時立即清空；不錄麥克風、不干擾語音對話。",
        }
