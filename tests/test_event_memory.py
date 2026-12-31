"""Unit and integration tests for v2.3.0 background event memory and historical crop."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image, ImageDraw, ImageFont

SERVER_DIR = Path(__file__).resolve().parent.parent / "server"
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

import event_memory  # noqa: E402
import frame_buffer  # noqa: E402
import mcp_server  # noqa: E402
import redaction  # noqa: E402
import share_state  # noqa: E402


def _make_jpeg(text: str = "", size: tuple[int, int] = (640, 360), bg: tuple[int, int, int] = (20, 24, 30)) -> bytes:
    img = Image.new("RGB", size, bg)
    if text:
        d = ImageDraw.Draw(img)
        try:
            font = ImageFont.truetype(r"C:\Windows\Fonts\msjhbd.ttc", 28)
        except Exception:
            font = ImageFont.load_default()
        d.text((30, 40), text, fill=(255, 255, 255), font=font)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=85)
    return buf.getvalue()


class EventMemoryTests(unittest.TestCase):
    def test_normalize_cjk_and_timestamps(self) -> None:
        self.assertEqual(
            event_memory.normalize_ocr_text("在 找 一 切 能 浮 起 來 的 東 西  05 : 51 / 22 : 16"),
            "在找一切能浮起來的東西 05:51/22:16",
        )
        self.assertEqual(
            event_memory.normalize_ocr_text("NATO  4 : 5  PACT   v 2 . 3"),
            "NATO 4:5 PACT v 2.3",
        )

    def test_diff_search_time_window_and_session_isolation(self) -> None:
        outputs = [
            {"lang": "zh-Hant-TW", "ms": 20, "lines": [
                {"text": "HUD NATO 4 : 5 PACT", "box": [10, 10, 300, 60]},
                {"text": "湖 面 上 干 干 净 净 05 : 00", "box": [200, 800, 700, 900]},
            ]},
            {"lang": "zh-Hant-TW", "ms": 22, "lines": [
                {"text": "HUD NATO 4 : 5 PACT", "box": [10, 10, 300, 60]},
                {"text": "湖 面 上 干 干 净 净 05 : 00", "box": [200, 800, 700, 900]},
            ]},
            {"lang": "zh-Hant-TW", "ms": 21, "lines": [
                {"text": "HUD NATO 4 : 5 PACT", "box": [10, 10, 300, 60]},
                {"text": "在 找 一 切 能 浮 起 來 05 : 51", "box": [200, 800, 750, 900]},
            ]},
        ]
        idx = {"i": 0}

        def fake_ocr(_jpg: bytes) -> dict:
            out = outputs[min(idx["i"], len(outputs) - 1)]
            idx["i"] += 1
            return out

        mem = event_memory.EventMemory(recognizer=fake_ocr, max_age_sec=300.0)
        st1 = {"active": True, "session_id": "sess-1", "mode": "monitor", "monitor_index": 1, "hwnd": 0, "title": ""}
        now = time.time()
        f1 = frame_buffer.BufferedFrame(1, now - 60, b"a", 640, 360, {"in_frame": False}, "m1", 10.0)
        f2 = frame_buffer.BufferedFrame(2, now - 30, b"b", 640, 360, {"in_frame": False}, "m1", 0.5)
        f3 = frame_buffer.BufferedFrame(3, now - 10, b"c", 640, 360, {"in_frame": False}, "m1", 5.0)

        self.assertTrue(mem.index_frame(st1, f1))
        # Identical text & low visual change should not duplicate an event
        self.assertFalse(mem.index_frame(st1, f2))
        self.assertTrue(mem.index_frame(st1, f3))
        self.assertEqual(mem.stats(state=st1)["event_count"], 2)

        # Keyword search finds exact seq and normalized box
        found = mem.search(st1, query="05:51", now=now)
        self.assertEqual(found["total_matches"], 1)
        self.assertEqual(found["events"][0]["seq"], 3)
        self.assertEqual(found["events"][0]["matched_lines"][0]["box"], [200, 800, 750, 900])

        # Time-slice search (between 70s ago and 40s ago) finds only f1
        sliced = mem.search(st1, start_ago_sec=70, end_ago_sec=40, now=now)
        self.assertEqual([e["seq"] for e in sliced["events"]], [1])

        # Different session cannot read sess-1 events
        st2 = {**st1, "session_id": "sess-2"}
        self.assertEqual(mem.search(st2, query="05:51", now=now)["total_matches"], 0)
        mem.clear()
        self.assertEqual(mem.stats(state=st1)["event_count"], 0)

    def test_real_winrt_ocr_respects_privacy_mask(self) -> None:
        """Real Windows WinRT OCR reads visible text and NEVER reads masked regions."""
        img = Image.new("RGB", (1280, 720), (18, 20, 26))
        d = ImageDraw.Draw(img)
        font = ImageFont.truetype(r"C:\Windows\Fonts\msjhbd.ttc", 38)
        d.text((60, 60), "PUBLIC 05:51", fill=(255, 255, 255), font=font)
        d.text((60, 520), "SECRET TOKEN 987654", fill=(255, 255, 255), font=font)
        redaction.apply_redaction(img, {"size": [1280, 720], "boxes": [[40, 490, 720, 620]]})
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=88)

        worker = event_memory.WinRTOcrWorker()
        try:
            res = worker.recognize(buf.getvalue())
            if res.get("error"):
                self.skipTest(f"WinRT OCR unavailable: {res['error']}")
            joined = " ".join(event_memory.normalize_ocr_text(ln["text"]) for ln in res["lines"])
            self.assertIn("05:51", joined)
            self.assertNotIn("987654", joined)
            self.assertNotIn("SECRET", joined.upper())
        finally:
            worker.close()

    def test_mcp_search_and_historical_box_crop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            with (
                mock.patch.object(share_state, "STATE_DIR", tdir),
                mock.patch.object(share_state, "STATE_FILE", tdir / "share_state.json"),
                mock.patch.object(share_state, "UI_PID_FILE", tdir / "ui_pid.json"),
                mock.patch.object(share_state, "LATEST_IMAGE_FILE", tdir / "latest.jpg"),
                mock.patch.object(share_state, "LATEST_TIMELINE_FILE", tdir / "latest_timeline.jpg"),
                mock.patch.object(mcp_server, "current_ui_hwnd", return_value=12345),
            ):
                fake_ocr = mock.MagicMock(
                    return_value={
                        "lang": "zh-Hant-TW",
                        "ms": 15,
                        "lines": [{"text": "TYPEERROR LINE 42", "box": [100, 100, 600, 300]}],
                    }
                )
                old_buf = mcp_server._BUFFER
                old_mem = mcp_server._MEMORY
                mcp_server._BUFFER = frame_buffer.RollingFrameBuffer(max_frames=30, max_age_sec=120.0)
                mcp_server._MEMORY = event_memory.EventMemory(recognizer=fake_ocr, max_age_sec=120.0)
                try:
                    st = share_state.set_sharing(
                        active=True, mode="monitor", monitor_index=1, label="測試螢幕",
                        identity={"kind": "monitor", "bounds": [0, 0, 640, 360]},
                    )
                    img = Image.new("RGB", (640, 360), (20, 24, 30))
                    mcp_server._BUFFER.sample_once(
                        st, force=True,
                        captured=(img, {"label": "測試螢幕", "cursor": {"in_frame": False}, "orig_width": 640, "orig_height": 360}),
                    )
                    res = mcp_server._handle_tool_call("search_screen_memory", {"query": "line 42"})
                    self.assertFalse(res.get("isError", False))
                    payload = json.loads(res["content"][0]["text"])
                    self.assertEqual(payload["total_matches"], 1)
                    seq = payload["events"][0]["seq"]
                    box = payload["events"][0]["matched_lines"][0]["box"]

                    crop_res = mcp_server._handle_tool_call(
                        "get_screen_timeline", {"frame_seq": seq, "box": box}
                    )
                    self.assertFalse(crop_res.get("isError", False))
                    meta = json.loads(crop_res["content"][1]["text"])
                    self.assertEqual(meta["seq"], seq)
                    self.assertEqual(meta["box"], box)
                    self.assertEqual(meta["image_size"], "320x72")

                    mcp_server._handle_tool_call("stop_sharing", {})
                    self.assertEqual(mcp_server._MEMORY.stats()["event_count"], 0)
                finally:
                    mcp_server._BUFFER = old_buf
                    mcp_server._MEMORY = old_mem

    def test_fuzzy_ocr_dedup_suppresses_jitter_but_keeps_numbers_and_short_labels(self) -> None:
        outputs = [
            {"lang": "zh-Hant-TW", "ms": 20, "lines": [
                {"text": "直播游戏中心会员购漫画赛事", "box": [100, 10, 600, 40]},
                {"text": "紅方", "box": [10, 10, 50, 40]},
                {"text": "Score: 3304", "box": [700, 10, 850, 40]},
            ]},
            # Only static navbar has 1-char OCR jitter -> must be suppressed
            {"lang": "zh-Hant-TW", "ms": 20, "lines": [
                {"text": "肖播游戏中心会员购漫画赛事", "box": [102, 11, 598, 41]},
                {"text": "紅方", "box": [10, 10, 50, 40]},
                {"text": "Score: 3304", "box": [700, 10, 850, 40]},
            ]},
            # Numeric score changes by 1 digit -> MUST be recorded
            {"lang": "zh-Hant-TW", "ms": 20, "lines": [
                {"text": "直播游戏中心会员购漫画赛事", "box": [100, 10, 600, 40]},
                {"text": "紅方", "box": [10, 10, 50, 40]},
                {"text": "Score: 3305", "box": [700, 10, 850, 40]},
            ]},
            # Short 2-char label changes -> MUST be recorded
            {"lang": "zh-Hant-TW", "ms": 20, "lines": [
                {"text": "直播游戏中心会员购漫画赛事", "box": [100, 10, 600, 40]},
                {"text": "藍方", "box": [10, 10, 50, 40]},
                {"text": "Score: 3305", "box": [700, 10, 850, 40]},
            ]},
        ]
        idx = {"i": 0}

        def fake_ocr(_jpg: bytes) -> dict:
            out = outputs[idx["i"]]
            idx["i"] += 1
            return out

        mem = event_memory.EventMemory(recognizer=fake_ocr, max_age_sec=300.0)
        st = {"active": True, "session_id": "s-dedup", "mode": "monitor", "monitor_index": 1, "hwnd": 0, "title": ""}
        now = time.time()
        self.assertTrue(mem.index_frame(st, frame_buffer.BufferedFrame(1, now - 40, b"1", 640, 360, {}, "m1", 5.0)))
        # Frame 2 has only 1-char navbar jitter and low change_score -> suppressed!
        self.assertFalse(mem.index_frame(st, frame_buffer.BufferedFrame(2, now - 30, b"2", 640, 360, {}, "m1", 1.0)))
        # Frame 3 has numeric score change -> kept!
        self.assertTrue(mem.index_frame(st, frame_buffer.BufferedFrame(3, now - 20, b"3", 640, 360, {}, "m1", 1.0)))
        # Frame 4 has 2-char team change -> kept!
        self.assertTrue(mem.index_frame(st, frame_buffer.BufferedFrame(4, now - 10, b"4", 640, 360, {}, "m1", 1.0)))
        self.assertEqual(mem.stats(state=st)["event_count"], 3)

    def test_batch_queries_or_operator_and_context_box(self) -> None:
        outputs = [
            {"lang": "zh-Hant-TW", "ms": 15, "lines": [
                {"text": "Ammo stowage is empty", "box": [450, 700, 620, 730]},
            ]},
            {"lang": "zh-Hant-TW", "ms": 15, "lines": [
                {"text": "Leave the Vehicle", "box": [460, 480, 560, 505]},
            ]},
            {"lang": "zh-Hant-TW", "ms": 15, "lines": [
                {"text": "Ground Targets Destroyed 7 Score 3304", "box": [200, 300, 600, 340]},
            ]},
        ]
        idx = {"i": 0}
        mem = event_memory.EventMemory(recognizer=lambda _: outputs[idx.__setitem__("i", idx["i"] + 1) or idx["i"] - 1])
        st = {"active": True, "session_id": "s-batch", "mode": "monitor", "monitor_index": 1, "hwnd": 0, "title": ""}
        now = time.time()
        for seq in (1, 2, 3):
            mem.index_frame(st, frame_buffer.BufferedFrame(seq, now - (40 - seq * 10), b"x", 640, 360, {}, "m1", 6.0))

        # Batch via queries list
        res = mem.search(st, queries=["Ammo stowage", "Leave the Vehicle", "Score 3304", "MissingThing"], now=now)
        self.assertEqual(res["total_matches"], 3)
        self.assertEqual(res["matches_by_query"]["Ammo stowage"][0]["seq"], 1)
        self.assertEqual(res["matches_by_query"]["Leave the Vehicle"][0]["seq"], 2)
        self.assertEqual(res["matches_by_query"]["Score 3304"][0]["seq"], 3)
        self.assertEqual(res["matches_by_query"]["MissingThing"], [])
        cb = res["matches_by_query"]["Leave the Vehicle"][0]["context_box"]
        self.assertTrue(0 <= cb[0] < cb[2] <= 1000 and 0 <= cb[1] < cb[3] <= 1000)
        self.assertGreaterEqual(cb[2] - cb[0], 240)
        self.assertGreaterEqual(cb[3] - cb[1], 160)

        # Batch via pipe '|' OR operator in query
        or_res = mem.search(st, query="Ammo stowage | Score 3304", now=now)
        self.assertEqual([e["seq"] for e in or_res["events"]], [1, 3])
        self.assertIn("matches_by_query", or_res)

        # Batch via pipe '|' OR operator INSIDE queries array elements
        nested_or = mem.search(st, queries=["Ammo stowage|Leave the Vehicle", "Score 3304"], now=now)
        self.assertEqual([e["seq"] for e in nested_or["events"]], [1, 2, 3])
        self.assertEqual(nested_or["matches_by_query"]["Ammo stowage"][0]["seq"], 1)
        self.assertEqual(nested_or["matches_by_query"]["Leave the Vehicle"][0]["seq"], 2)

    def test_mcp_nonblocking_fast_path_and_batch_frames_crop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            with (
                mock.patch.object(share_state, "STATE_DIR", tdir),
                mock.patch.object(share_state, "STATE_FILE", tdir / "share_state.json"),
                mock.patch.object(share_state, "UI_PID_FILE", tdir / "ui_pid.json"),
                mock.patch.object(share_state, "LATEST_IMAGE_FILE", tdir / "latest.jpg"),
                mock.patch.object(share_state, "LATEST_TIMELINE_FILE", tdir / "latest_timeline.jpg"),
                mock.patch.object(mcp_server, "current_ui_hwnd", return_value=12345),
            ):
                fake_ocr = mock.MagicMock(
                    return_value={
                        "lang": "zh-Hant-TW",
                        "ms": 12,
                        "lines": [{"text": "Ammo stowage is empty", "box": [200, 200, 500, 300]}],
                    }
                )
                old_buf = mcp_server._BUFFER
                old_mem = mcp_server._MEMORY
                mcp_server._BUFFER = frame_buffer.RollingFrameBuffer(max_frames=30, max_age_sec=120.0)
                mcp_server._MEMORY = event_memory.EventMemory(recognizer=fake_ocr, max_age_sec=120.0)
                try:
                    st = share_state.set_sharing(
                        active=True, mode="monitor", monitor_index=1, label="測試螢幕",
                        identity={"kind": "monitor", "bounds": [0, 0, 800, 450]},
                    )
                    img1 = Image.new("RGB", (800, 450), (30, 40, 50))
                    img2 = Image.new("RGB", (800, 450), (80, 90, 100))
                    mcp_server._BUFFER.sample_once(
                        st, force=True,
                        captured=(img1, {"label": "測試螢幕", "cursor": {"in_frame": False}, "orig_width": 800, "orig_height": 450}),
                    )
                    # First search triggers initial OCR sync (event_count == 0)
                    r1 = mcp_server._handle_tool_call("search_screen_memory", {"queries": ["Ammo stowage"]})
                    self.assertFalse(r1.get("isError", False))
                    self.assertEqual(fake_ocr.call_count, 1)
                    p1 = json.loads(r1["content"][0]["text"])
                    seq1 = p1["matches_by_query"]["Ammo stowage"][0]["seq"]
                    cb1 = p1["matches_by_query"]["Ammo stowage"][0]["context_box"]

                    # Append a second frame immediately (<0.8s later): search MUST use non-blocking fast path!
                    mcp_server._BUFFER.sample_once(
                        st, force=True,
                        captured=(img2, {"label": "測試螢幕", "cursor": {"in_frame": False}, "orig_width": 800, "orig_height": 450}),
                    )
                    seq2 = mcp_server._BUFFER.latest_frame(state=st).seq
                    r2 = mcp_server._handle_tool_call("search_screen_memory", {"queries": ["Ammo stowage"]})
                    self.assertFalse(r2.get("isError", False))
                    self.assertEqual(fake_ocr.call_count, 1)  # No blocking OCR!

                    # Batch get_screen_timeline(frames=[...]) fetches 2 images + reports 1 missing seq cleanly
                    batch_res = mcp_server._handle_tool_call(
                        "get_screen_timeline",
                        {
                            "frames": [
                                {"seq": seq1, "box": cb1},
                                {"seq": seq2},
                                {"seq": 9999},
                            ]
                        },
                    )
                    self.assertFalse(batch_res.get("isError", False))
                    imgs = [c for c in batch_res["content"] if c["type"] == "image"]
                    meta = json.loads([c for c in batch_res["content"] if c["type"] == "text"][0]["text"])
                    self.assertEqual(len(imgs), 2)
                    self.assertEqual(meta["count"], 2)
                    self.assertEqual([i["seq"] for i in meta["items"]], [seq1, seq2])
                    self.assertEqual(meta["missing_seqs"], [9999])
                    self.assertEqual(meta["items"][1]["image_size"], "800x450")

                    # All missing frames returns isError=True
                    miss_res = mcp_server._handle_tool_call("get_screen_timeline", {"frames": [{"seq": 9999}]})
                    self.assertTrue(miss_res.get("isError", False))

                    mcp_server._handle_tool_call("stop_sharing", {})
                finally:
                    mcp_server._BUFFER = old_buf
                    mcp_server._MEMORY = old_mem

    def test_roi_ocr_maps_coordinates_merges_outside_lines_and_refreshes(self) -> None:
        sizes_seen: list[tuple[int, int]] = []

        def fake_ocr(jpg: bytes) -> dict:
            with Image.open(io.BytesIO(jpg)) as im:
                sizes_seen.append(im.size)
            if len(sizes_seen) == 1:
                return {"lang": "zh-Hant-TW", "ms": 90, "lines": [
                    {"text": "TOP HEADER", "box": [20, 20, 300, 60]},
                    {"text": "OLD STATUS", "box": [500, 700, 750, 740]},
                ]}
            # Local ROI coordinates for [400, 600, 900, 900] -> width 500, height 300
            return {"lang": "zh-Hant-TW", "ms": 20, "lines": [
                {"text": "ERROR 404", "box": [200, 300, 600, 500]},
            ]}

        mem = event_memory.EventMemory(recognizer=fake_ocr, max_age_sec=120.0)
        st = {"active": True, "session_id": "s-roi", "mode": "monitor", "monitor_index": 1, "hwnd": 0, "title": ""}
        jpg = _make_jpeg(size=(1000, 1000))
        now = time.time()

        # Frame 1: full frame
        self.assertTrue(mem.index_frame(st, frame_buffer.BufferedFrame(1, now - 10, jpg, 1000, 1000, {}, "m1", 5.0)))
        self.assertEqual(sizes_seen[0], (1000, 1000))

        # Frame 2..6: ROI scans (area 500*300 = 150000 < 650000)
        roi = [400, 600, 900, 900]
        for seq in range(2, 7):
            f = frame_buffer.BufferedFrame(
                seq, now - (10 - seq), jpg, 1000, 1000, {}, "m1", 3.0,
                focus_box=roi, changed_pct=4.5,
            )
            mem.index_frame(st, f)

        self.assertEqual(mem.stats(state=st)["roi_scans"], 5)
        self.assertEqual(sizes_seen[1], (500, 300))

        # Verify ROI line mapped back to full-frame thousandths [500, 690, 700, 750] AND header preserved
        found_err = mem.search(st, query="ERROR 404", now=now)
        self.assertEqual(found_err["events"][0]["matched_lines"][0]["box"], [500, 690, 700, 750])
        found_hdr = mem.search(st, query="TOP HEADER", now=now)
        self.assertGreaterEqual(found_hdr["total_matches"], 2)

        # Frame 7 (6th after full): MUST trigger full-frame refresh automatically
        f7 = frame_buffer.BufferedFrame(7, now - 2, jpg, 1000, 1000, {}, "m1", 3.0, focus_box=roi, changed_pct=4.5)
        mem.index_frame(st, f7)
        self.assertEqual(sizes_seen[-1], (1000, 1000))
        self.assertEqual(mem.stats(state=st)["last_ocr_mode"], "full")


if __name__ == "__main__":
    unittest.main()
