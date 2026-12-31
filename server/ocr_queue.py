"""Bounded OCR admission policy for masked frames. The consumer always sees time order."""

from __future__ import annotations

import threading

from frame_buffer import BufferedFrame


class IndexQueue:
    """Retain click/flash evidence under load without reordering OCR text diffs."""

    def __init__(self, capacity=8, max_bytes=8 * 1024**2):
        self._ready = threading.Condition()
        self._capacity = capacity
        self._max_bytes = max_bytes
        self._jobs: list[tuple[int, BufferedFrame]] = []
        self._session = None
        self.reset()

    def reset(self, session=None):
        with self._ready:
            if session and session == self._session:
                return
            self._session = session
            self._jobs.clear()
            self._last_frame = None
            self._last_offered_at = float("-inf")
            self._claimed = self._done = self._drops = 0
            self._ready.notify_all()

    def _admit(self, frame, priority):
        if frame.seq <= self._claimed:
            return
        for i, (old, pending) in enumerate(self._jobs):
            if pending.seq == frame.seq:
                self._jobs[i] = (max(priority, old), frame)
                return
        self._jobs.append((priority, frame))
        self._jobs.sort(key=lambda job: job[1].seq)
        while (len(self._jobs) > self._capacity or
               sum(len(job[1].jpeg_bytes) for job in self._jobs) > self._max_bytes):
            victim = min(range(len(self._jobs)), key=lambda i: self._jobs[i][0])
            self._jobs.pop(victim)
            self._drops += 1
        self._last_offered_at = max(self._last_offered_at, frame.timestamp)
        self._ready.notify_all()

    def offer(self, state, frame, *, request=False):
        with self._ready:
            if not state.get("active") or not state.get("event_memory", True):
                return
            sid = state["session_id"]
            if request:
                # A query may race a source switch. Never let it switch the producer back.
                if sid == self._session:
                    self._admit(frame, 1)
                return
            self.reset(sid)
            prev = self._last_frame
            if prev and prev.seq >= frame.seq:
                return
            self._last_frame = frame
            click = frame.trigger == "click"
            if prev and (click or prev.transient):
                self._admit(prev, 4 if prev.transient else 2)
            elapsed = frame.timestamp - self._last_offered_at
            # Keep brief on-screen text in fast-changing demos when OCR is keeping up.
            fast = (state.get("ocr_interval_ms", 2000) <= 1000
                    and not self._jobs and self._claimed == self._done)
            if click:
                self._admit(frame, 4)
            elif prev and (prev.trigger == "click" or prev.transient):
                self._admit(frame, 3)
            elif frame.transient:
                self._admit(frame, 4)
            elif prev is None:
                self._admit(frame, 1)
            elif frame.focus_box and 0 < frame.changed_pct < 15 and elapsed >= 0.35:
                self._admit(frame, 2)
            elif frame.change_score >= 8 and elapsed >= (0.28 if fast else 0.6):
                self._admit(frame, 1)
            elif elapsed >= state.get("ocr_interval_ms", 2000) / 1000:
                self._admit(frame, 0)

    def take(self, timeout=0.25):
        with self._ready:
            if not self._jobs:
                self._ready.wait(timeout)
            if not self._jobs:
                return None
            _, frame = self._jobs.pop(0)
            self._claimed = frame.seq
            return self._session, frame

    def complete(self, sid, seq):
        with self._ready:
            if sid == self._session:
                self._done = max(self._done, seq)
                self._ready.notify_all()

    def wait_for(self, sid, seq, timeout):
        with self._ready:
            self._ready.wait_for(lambda: self._session != sid or self._done >= seq, timeout=timeout)

    def stats(self, sid):
        with self._ready:
            same = self._session == sid
            return {
                "queued_frames": len(self._jobs) if same else 0,
                "dropped_jobs": self._drops if same else 0,
                "busy": bool(same and self._claimed > self._done),
            }
