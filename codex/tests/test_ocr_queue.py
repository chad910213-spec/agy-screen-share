"""Queue timing and isolation with deterministic synthetic frame references."""
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
from event_memory import EventMemory
from frame_buffer import BufferedFrame
from ocr_queue import IndexQueue


STATE = dict(active=True, session_id="one", event_memory=True, ocr_interval_ms=2000)
OTHER = dict(STATE, session_id="two")


def frame(seq, t=None, trigger="interval"):
    return BufferedFrame(seq, time.time() if t is None else t, b"jpeg", 80, 60, {}, "demo", 0, trigger)


def sequences(queue):
    result = []
    while (job := queue.take(timeout=0)) is not None:
        sid, f = job
        result.append(f.seq)
        queue.complete(sid, f.seq)
    return result


class QueueTests(unittest.TestCase):
    def test_fast_ocr_checks_capacity_before_admitting_rapid_scene_changes(self):
        q = IndexQueue()
        state = dict(STATE, ocr_interval_ms=1000)
        q.offer(state, frame(1, 0))
        self.assertEqual(sequences(q), [1])
        for i in range(2, 4):
            f = frame(i, 0.3 * (i-1))
            f.change_score = 12.0
            q.offer(state, f)
        self.assertEqual(sequences(q), [2])
        self.assertEqual(q.stats("one")["dropped_jobs"], 0)

    def test_click_and_post_click_survive_overload_in_order(self):
        q = IndexQueue(capacity=3)
        for i in range(1, 5):
            q.offer(STATE, frame(i, i*3))
        q.offer(STATE, frame(5, 12.2, "click"))
        q.offer(STATE, frame(6, 12.4))
        q.offer(STATE, frame(7, 15))
        self.assertEqual(sequences(q), [4, 5, 6])
        self.assertEqual(q.stats("one")["dropped_jobs"], 4)

    def test_catch_up_flash_and_ignore_stale_queries(self):
        q = IndexQueue()
        q.offer(STATE, frame(1, 0))
        f = frame(2, 0.2)
        q.offer(STATE, f)
        self.assertEqual(sequences(q), [1])
        f.transient = True
        q.offer(STATE, frame(3, 0.4))
        q.offer(STATE, f, request=True)
        q.offer(OTHER, frame(7, 1), request=True)
        self.assertEqual(sequences(q), [2, 3])
        q.offer(STATE, frame(1), request=True)
        self.assertIsNone(q.take(0))

    def test_reset_drops_previous_jobs_and_rejects_late_completions(self):
        q = IndexQueue(max_bytes=8)
        for i in range(1, 4):
            q.offer(STATE, frame(i, i, "click"))
        self.assertEqual(q.stats("one")["queued_frames"], 2)
        sid, old = q.take(0)
        q.offer(OTHER, frame(1))
        self.assertEqual(q.take(0)[0], "two")
        q.complete(sid, old.seq)
        self.assertTrue(q.stats("two")["busy"])
        q.complete("two", 1)
        self.assertFalse(q.stats("two")["busy"])
        self.assertIsNone(q.take(0))

    def test_fault_keeps_last_success_and_does_not_duplicate_text(self):
        lines = {"lines":[{"text":"Save project", "box":[1,2,30,40]}]}
        outputs = iter([lines, {"error":"timeout"}, lines])
        mem = EventMemory(recognizer=lambda jpeg: next(outputs))
        first = frame(1)
        mem.index_frame(STATE, first)
        self.assertFalse(mem.index_frame(STATE, frame(2)))
        self.assertEqual(mem.last_indexed_timestamp(STATE), first.timestamp)
        self.assertEqual(mem.stats(state=STATE)["last_ocr_error"], "timeout")
        self.assertFalse(mem.index_frame(STATE, frame(3)))
        stats = mem.stats(state=STATE)
        self.assertEqual(stats["ocr_failures"], 1)
        self.assertEqual(stats["indexed_frames"], 2)
        self.assertEqual(stats["event_count"], 1)
        self.assertFalse(stats["last_ocr_error"])

    def test_clear_and_switch_during_ocr_never_restore_stale_session(self):
        def recognize(_):
            mem.clear()
            mem._recognize = lambda _: {"lines":[]}
            mem.index_frame(OTHER, frame(7))
            return {"lines":[{"text":"stale", "box":[1,2,30,40]}]}
        mem = EventMemory(recognizer=recognize)
        self.assertFalse(mem.index_frame(STATE, frame(1)))
        self.assertFalse(mem.index_frame(STATE, frame(2), session_valid=lambda: False))
        self.assertEqual(mem.last_seq(OTHER), 7)
        self.assertEqual(mem.stats(state=STATE)["event_count"], 0)
        self.assertEqual(mem.stats(state=OTHER)["event_count"], 1)

    def test_evidence_expires_with_age_and_has_independent_byte_limit(self):
        now = time.time()
        mem = EventMemory(recognizer=lambda _: {"lines":[]}, max_age_sec=10)
        mem._evidence_limit = 8
        for i in range(1, 4):
            mem.index_frame(STATE, frame(i, now-4+i, "click"))
        events, evidence = mem.snapshot(STATE, 0, now)
        self.assertEqual(list(events), [1, 2, 3])
        self.assertEqual(list(evidence), [2, 3])
        self.assertEqual(mem.snapshot(OTHER, 0, now), ({}, {}))
        self.assertEqual(mem.snapshot(STATE, 0, now+11), ({}, {}))
        self.assertEqual(mem.stats(state=STATE)["evidence_bytes"], 0)
