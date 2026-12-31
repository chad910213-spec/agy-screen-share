"""Tests for v2.6.0 UI Automation dual-track reading and RAM-only WASAPI audio buffer."""

from __future__ import annotations

import os
import io
import json
import math
import struct
import subprocess
import sys
import tempfile
import time
import unittest
import wave
from pathlib import Path
from unittest import mock

SERVER_DIR = Path(__file__).resolve().parent.parent / "server"
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

import audio_buffer  # noqa: E402
import event_memory  # noqa: E402
import frame_buffer  # noqa: E402
import mcp_server  # noqa: E402
import share_state  # noqa: E402


def _tone_pcm(duration_sec: float, freq: float = 440.0, amp: int = 8000) -> bytes:
    n = int(audio_buffer.SAMPLE_RATE * duration_sec)
    samples = [int(amp * math.sin(2.0 * math.pi * freq * i / audio_buffer.SAMPLE_RATE)) for i in range(n)]
    return struct.pack(f"<{n}h", *samples)


def _silence_pcm(duration_sec: float) -> bytes:
    return b"\x00" * int(audio_buffer.BYTES_PER_SEC * duration_sec)


class UIADualTrackTests(unittest.TestCase):
    def test_uia_used_for_unmasked_window_and_blocked_when_masked(self) -> None:
        fake_ocr = mock.MagicMock(
            return_value={"lang": "zh-Hant-TW", "ms": 40, "lines": [{"text": "OCR FALLBACK TEXT", "box": [10, 10, 200, 50]}]}
        )
        fake_uia = mock.MagicMock(
            return_value={
                "ms": 12,
                "error": "",
                "lines": [
                    {"text": "Attention Is All You Need", "box": [100, 80, 600, 120]},
                    {"text": "Section 3.2 Scaled Dot-Product Attention", "box": [100, 150, 720, 190]},
                ],
            }
        )
        mem = event_memory.EventMemory(recognizer=fake_ocr, uia_reader=fake_uia, max_age_sec=120.0)
        now = time.time()

        # 1) Unmasked window -> UIA succeeds, OCR is skipped!
        st_win = {
            "active": True, "session_id": "s-uia-1", "mode": "window",
            "monitor_index": 1, "hwnd": 4242, "title": "Paper.pdf - Edge",
            "uia_text": True, "redaction": {},
        }
        f1 = frame_buffer.BufferedFrame(1, now, b"jpg", 1280, 720, {}, "Paper", 5.0)
        self.assertTrue(mem.index_frame(st_win, f1))
        self.assertEqual(fake_uia.call_count, 1)
        self.assertEqual(fake_ocr.call_count, 0)
        self.assertEqual(mem.stats(state=st_win)["uia_scans"], 1)
        self.assertEqual(mem.stats(state=st_win)["last_ocr_mode"], "uia")
        hit = mem.search(st_win, query="Dot-Product Attention", now=now)
        self.assertEqual(hit["total_matches"], 1)

        # Delayed work must inspect the stored JPEG, not a later UI tree.
        delayed = event_memory.EventMemory(recognizer=fake_ocr, uia_reader=fake_uia)
        delayed.index_frame(st_win, frame_buffer.BufferedFrame(1, now - 5, b"old", 1280, 720, {}, "Old", 1.0))
        fake_ocr.assert_called_once_with(b"old")
        self.assertEqual(fake_uia.call_count, 1)

        # 2) Privacy mask present -> UIA MUST NEVER be called (fail-closed privacy!)
        fake_uia.reset_mock()
        fake_ocr.reset_mock()
        st_masked = {
            **st_win, "session_id": "s-uia-masked",
            "redaction": {"size": [1280, 720], "boxes": [[0, 0, 400, 400]]},
        }
        f2 = frame_buffer.BufferedFrame(2, time.time(), b"jpg", 1280, 720, {}, "Paper", 5.0)
        self.assertTrue(mem.index_frame(st_masked, f2))
        fake_uia.assert_not_called()
        self.assertEqual(fake_ocr.call_count, 1)
        self.assertEqual(mem.stats(state=st_masked)["last_ocr_mode"], "full")

        # 3) Game/video window returns empty UIA twice -> backs off and uses OCR
        empty_uia = mock.MagicMock(return_value={"ms": 5, "error": "", "lines": []})
        fake_ocr.reset_mock()
        mem2 = event_memory.EventMemory(recognizer=fake_ocr, uia_reader=empty_uia, max_age_sec=120.0)
        st_game = {**st_win, "session_id": "s-game"}
        for seq in (1, 2, 3):
            mem2.index_frame(st_game, frame_buffer.BufferedFrame(seq, time.time(), b"jpg", 1280, 720, {}, "Game", 5.0))
        self.assertEqual(empty_uia.call_count, 2)  # Skipped on seq 3 due to backoff!
        self.assertEqual(fake_ocr.call_count, 3)


class AudioBufferTests(unittest.TestCase):
    def test_windows_worker_script_loads_without_recording(self):
        script = Path(audio_buffer.__file__).with_name("wasapi_loopback.ps1")
        # Only parse the PowerShell script. Do not open a device.
        check = ("$tokens=$null; $errors=$null; "
                 "$tree=[System.Management.Automation.Language.Parser]::ParseFile("
                 "$env:WORKER_CHECK,[ref]$tokens,[ref]$errors); "
                 "if ($errors.Count -or $tree.ParamBlock.Parameters.Count -ne 2) {exit 1}")
        subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", check],
                       check=True, timeout=10, env=dict(os.environ, WORKER_CHECK=str(script)))

    def test_missing_window_pid_fails_closed(self):
        buf = audio_buffer.RollingAudioBuffer()
        with mock.patch.object(audio_buffer, "find_host_codex_pid") as host:
            st = dict(active=True, session_id="demo", audio_capture=True, mode="window", identity={})
            buf.sync_session(st)
            host.assert_not_called()
            self.assertEqual(buf.stats(state=st)["audio_mode"], "error")
        buf.close()

    def test_ram_ring_buffer_wav_export_and_session_isolation(self) -> None:
        buf = audio_buffer.RollingAudioBuffer(max_sec=10.0)
        st1 = {"active": True, "session_id": "aud-1", "mode": "window", "identity": {"pid": 1234}, "audio_capture": True}
        now = 1_700_000_100.0
        buf.push_pcm(st1, _silence_pcm(1.0), now=now - 4.0)
        buf.push_pcm(st1, _tone_pcm(1.0, amp=6000), now=now - 2.0)
        buf.push_pcm(st1, _silence_pcm(1.0), now=now - 0.5)

        stats = buf.stats(state=st1, now=now)
        self.assertTrue(stats["audio_has_sound"])
        self.assertAlmostEqual(stats["audio_buffered_sec"], 3.0, places=1)
        self.assertAlmostEqual(stats["audio_active_sec"], 1.0, places=1)

        wav_bytes, meta = buf.export_wav(st1, seconds=5.0, now=now)
        self.assertTrue(meta["has_sound"])
        self.assertEqual(len(meta["sound_segments"]), 1)
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            self.assertEqual(wf.getnchannels(), 1)
            self.assertEqual(wf.getframerate(), 16000)
            self.assertEqual(wf.getsampwidth(), 2)
            self.assertEqual(wf.getnframes(), 16000 * 3)

        # Different session cannot read aud-1 audio
        st2 = {**st1, "session_id": "aud-2"}
        with self.assertRaises(RuntimeError):
            buf.export_wav(st2, seconds=5.0, now=now)
        buf.clear()
        self.assertEqual(buf.stats(state=st1, now=now)["audio_bytes"], 0)

    def test_mcp_get_shared_audio_and_stop_wipe(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            with (
                mock.patch.object(share_state, "STATE_DIR", tdir),
                mock.patch.object(share_state, "STATE_FILE", tdir / "share_state.json"),
                mock.patch.object(share_state, "UI_PID_FILE", tdir / "ui_pid.json"),
                mock.patch.object(share_state, "LATEST_IMAGE_FILE", tdir / "latest.jpg"),
                mock.patch.object(share_state, "LATEST_TIMELINE_FILE", tdir / "latest_timeline.jpg"),
                mock.patch.object(share_state, "LATEST_AUDIO_FILE", tdir / "latest_audio.wav"),
                mock.patch.object(mcp_server, "LATEST_AUDIO_FILE", tdir / "latest_audio.wav"),
                mock.patch.object(mcp_server, "current_ui_hwnd", return_value=12345),
            ):
                old_audio = mcp_server._AUDIO
                mcp_server._AUDIO = audio_buffer.RollingAudioBuffer(max_sec=30.0)
                try:
                    share_state.update_settings(audio_capture=True)
                    st = share_state.set_sharing(
                        active=True, mode="monitor", monitor_index=1, label="測試螢幕",
                        identity={"bounds": [0, 0, 1280, 720]},
                    )
                    mcp_server._AUDIO.push_pcm(st, _tone_pcm(1.0, amp=5000))
                    res = mcp_server._handle_tool_call("get_shared_audio", {"seconds": 10})
                    self.assertFalse(res.get("isError", False))
                    self.assertEqual(len(res["content"]), 1)
                    meta = json.loads(res["content"][0]["text"])
                    self.assertTrue(Path(meta["saved_path"]).read_bytes().startswith(b"RIFF"))
                    self.assertTrue(meta["has_sound"])
                    self.assertTrue((tdir / "latest_audio.wav").exists())

                    # Stop sharing wipes RAM buffer AND ephemeral wav file!
                    mcp_server._handle_tool_call("stop_sharing", {})
                    self.assertFalse((tdir / "latest_audio.wav").exists())
                    self.assertEqual(mcp_server._AUDIO.stats()["audio_bytes"], 0)
                finally:
                    mcp_server._AUDIO.close()
                    mcp_server._AUDIO = old_audio

    @unittest.skipUnless(os.environ.get("CODEX_TEST_LOOPBACK") == "1", "live system audio requires opt-in")
    def test_real_windows_wasapi_loopback_lifecycle(self) -> None:
        """Smoke-test real Windows WASAPI Loopback worker starts, streams RAM PCM, and stops cleanly."""
        buf = audio_buffer.RollingAudioBuffer(max_sec=10.0)
        st = {
            "active": True, "session_id": "live-wasapi", "mode": "monitor",
            "identity": {"bounds": [0, 0, 1920, 1080]}, "audio_capture": True, "audio_seconds": 15,
        }
        try:
            buf.sync_session(st)
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                s = buf.stats(state=st)
                if s["audio_mode"] in ("process_exclude", "device_loopback") and s["audio_buffered_sec"] >= 0.2:
                    break
                if s["audio_mode"] == "error":
                    self.skipTest(f"WASAPI unavailable in test environment: {s['audio_error']}")
                time.sleep(0.1)
            s = buf.stats(state=st)
            self.assertIn(s["audio_mode"], ("process_exclude", "device_loopback"))
            self.assertGreaterEqual(s["audio_buffered_sec"], 0.2)
            wav_bytes, meta = buf.export_wav(st, seconds=5.0)
            self.assertTrue(wav_bytes.startswith(b"RIFF"))
            self.assertEqual(meta["sample_rate"], 16000)
        finally:
            buf.close()
            self.assertEqual(buf.stats()["audio_bytes"], 0)


if __name__ == "__main__":
    unittest.main()
