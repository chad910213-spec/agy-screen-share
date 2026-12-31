"""Offline contract tests for time and OCR retrieval, with no desktop access."""
import io
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import event_memory
import mcp_server as mcp
import share_state as ss
import test_mcp_tools as fixtures


class SessionReviewTests(unittest.TestCase):
    call = fixtures.MCPToolTests.call

    def setUp(self):
        fixtures.MCPToolTests.setUp(self)
        self.now = time.time()
        self.lines = []
        self.memory = event_memory.EventMemory(recognizer=lambda _: {"lines": self.lines})
        worker = patch.object(mcp, "_MEMORY", self.memory)
        worker.start()
        self.addCleanup(worker.stop)
        ss.update_settings(buffer_seconds=900, event_memory=True)
        self.st = ss.set_sharing(active=True, mode="all")
        self.tool = "find_screen_evidence"

    def sample(self, offset, text="", box=None, trigger="interval"):
        img = Image.new("RGB", (400, 200), "#248286")
        self.lines = [{"text":text,"box":box or [350,400,450,500]}] if text else []
        with patch.object(time, "time", return_value=self.now+offset):
            mcp._sample(self.st, captured=(img, {}), force=True, trigger=trigger)
            frame = mcp._BUFFER.latest_frame(state=self.st)
            self.memory.index_frame(self.st, frame, force=True)
            return frame

    def query(self, *queries, images=True):
        return self.call(self.tool, queries=list(queries), include_images=images)

    def test_opening_kept_after_eleven_minutes_and_time_is_first_sample_relative(self):
        self.sample(-660, "Welcome")
        self.sample(-585, "Local time 10:30")
        self.sample(-1, "End")
        info, images = self.query({"order":"first"}, {"at_sec":75}, {"order":"last"})
        self.assertEqual(info["retained_sec"], [0,659])
        self.assertEqual([g["hits"][0]["sec"] for g in info["groups"]], [0,75,659])
        self.assertEqual(len(images),3)
        self.assertEqual(ss.LATEST_IMAGE_FILE.read_bytes(),images[-1])
        self.capture.assert_not_called()

    def test_expiration_does_not_rebase_origin_or_fake_a_nearest_hit(self):
        self.sample(-920,"Expired")
        self.sample(-70,"Current")
        info, images = self.query({"at_sec":1},{"terms":["Expired"]},{"at_sec":850})
        self.assertEqual([len(g["hits"]) for g in info["groups"]], [0,0,1])
        self.assertEqual(info["retained_sec"], [850,850])
        self.assertEqual(len(images),1)

    def test_structured_and_literal_search_with_separate_crop(self):
        self.sample(-50, "ALPHA ALPHA", [600,200,800,300])
        self.sample(-48, "ZX－８８", [5,10,180,90])
        self.sample(-46, "alpha alpha", [12,5,120,40])
        info, images = self.query(
            {"kind":"latin","region":[0,0,300,500],"order":"first"},
            {"kind":"code","crop":[0,0,500,500]},
            {"terms":["不存在","aLpHAALPHA"],"start_sec":0,"end_sec":1},
            {"kind":"number","start_sec":3},
        )
        self.assertEqual([g["hits"][0]["seq"] if g["hits"] else None for g in info["groups"]],[3,2,1,None])
        self.assertEqual(Image.open(io.BytesIO(images[1])).size,(200,100))
        self.assertEqual(info["groups"][2]["hits"][0]["image"],3)
        self.capture.assert_not_called()

    def test_spread_and_duplicate_suppression(self):
        for t in (0,0.1,0.5,10,11,18,20):
            self.sample(-30+t,"Repeat")
        info, images = self.query(
            {"order":"spread","limit":3},
            {"order":"first","terms":["repeat"],"limit":4,"gap_sec":5},images=False)
        self.assertEqual([[h["sec"] for h in g["hits"]] for g in info["groups"]],[[0,10,20],[0,10,18]])
        self.assertFalse(images)
        self.assertFalse(ss.LATEST_IMAGE_FILE.exists())

    def test_no_capture_no_ocr_and_source_switch(self):
        self.assertTrue(mcp._handle_tool_call(self.tool, {"queries":[{}]})["isError"])
        self.sample(-4, "Secret",trigger="click")
        self.sample(-1, "Other").transient = True
        ss.update_settings(event_memory=False)
        info, _ = self.query({"kind":"click"},{"kind":"flash"},{"terms":["secret"]})
        self.assertFalse(info["ocr_enabled"])
        self.assertEqual([len(g["hits"]) for g in info["groups"]],[1,1,0])
        self.st=ss.set_sharing(active=True,mode="all")
        self.assertTrue(mcp._handle_tool_call(self.tool, {"queries":[{}]})["isError"])
        self.capture.assert_not_called()

    def test_masked_crop_never_uses_current_screen(self):
        self.st=ss.set_sharing(active=True, mode="all",redaction={"size":[1920,1080],"boxes":[[864,444,1056,636]]})
        mcp._sample(self.st)
        self.capture.reset_mock()
        _, (jpg,) = self.query({"crop":[480,480,520,520]})
        self.assertLess(max(hi for lo,hi in Image.open(io.BytesIO(jpg)).getextrema()),10)
        self.capture.assert_not_called()

    def test_ocr_only_evidence_after_frame_count_eviction(self):
        ss.update_settings(buffer_max_frames=20)
        self.st=ss.read_state()
        self.sample(-40, "Cached")
        for i in range(22):
            self.sample(-39+i)
        self.assertIsNone(mcp._BUFFER.get_by_seq(1,state=self.st))
        info, images = self.query({"terms":["Cached"]})
        self.assertEqual(info["groups"][0]["hits"][0]["seq"],1)
        self.assertEqual(len(images),1)
        self.call("stop_sharing")
        self.assertFalse(ss.LATEST_IMAGE_FILE.exists())
        self.assertTrue(mcp._handle_tool_call(self.tool, {"queries":[{}]})["isError"])

    def test_model_rank_above_names_adjacent_to_scores(self):
        self.sample(-40, "ZX-88B")
        self.sample(-30, "Q 7 3 A")
        self.sample(-20, "BrightGhost 447")
        self.sample(-10, "0 GhostRangst")
        self.sample(-5, "Player1")
        info, _ = self.query({"kind":"code", "limit":2})
        self.assertEqual([h["text"] for h in info["groups"][0]["hits"]],
                         ["ZX-88B", "Q 7 3 A"])

    def test_invalid_limits_and_types_fail_before_capture(self):
        for queries in [[],[{}]*13,[{"limit":5}]*3,[{"start_sec":4,"end_sec":2}],
                        [{"at_sec":float("nan")}],[{"at_sec":True}],[{"kind":"missing"}],
                        [{"limit":True}],[{"region":[1,2,3,4]}],[{"crop":[1,2,1,4]}],
                        [{"terms":["   "]}],[{"terms":["x"*81]}],[{"terms":[]}],[{"extra":3}]]:
            with self.subTest(queries=queries),self.assertRaises(ValueError):
                self.query(*queries)
        self.capture.assert_not_called()
