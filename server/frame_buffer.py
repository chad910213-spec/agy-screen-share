"""Thread-safe rolling screen-frame buffer with change detection and storyboard export."""

from __future__ import annotations

import io
import math
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from win_capture import TargetUnavailable, capture_target, encode_jpeg


@dataclass
class BufferedFrame:
    seq: int
    timestamp: float
    jpeg_bytes: bytes
    width: int
    height: int
    cursor: dict[str, Any]
    source: str
    change_score: float
    trigger: str = "interval"


def _fingerprint(img: Image.Image) -> bytes:
    """Compute a fast 32x18 grayscale fingerprint for frame-diff detection."""
    return img.convert("L").resize((32, 18), Image.Resampling.BILINEAR).tobytes()


def _change_score(a: bytes | None, b: bytes) -> float:
    """Notice localized popups that a full-screen mean would dilute."""
    if a is None or len(a) != len(b):
        return 255.0
    deltas = [abs(x - y) for x, y in zip(a, b)]
    # At default sensitivity, a 32-level shift in one *downsampled* cell
    # suffices. Individual bright pixels are averaged out by the fingerprint.
    return max(sum(deltas) / len(b), max(deltas) / 20.0)


def _select_frames(frames: list[BufferedFrame], limit: int) -> list[BufferedFrame]:
    """Keep endpoints, then favor clicks, brief changes and temporal coverage."""
    if len(frames) <= limit:
        return frames
    if limit == 1:
        return frames[-1:]

    picked = {0, len(frames) - 1}
    remaining = set(range(1, len(frames) - 1))
    has_click = any(frames[i].trigger == "click" for i in picked)

    # A brief popup changes the picture on both arrival and disappearance.
    # Reward the frame between these changes over the return to baseline.
    def rank(i: int) -> tuple[bool, float, int]:
        frame = frames[i]
        click = frame.trigger == "click"
        pulse = min(frame.change_score, frames[i + 1].change_score)
        gap = min(abs(frame.timestamp - frames[j].timestamp) for j in picked)
        # Reserve one click, then let other clicks compete with visible results.
        score = frame.change_score + pulse + math.log1p(gap) + (2 if click else 0)
        return click and not has_click, score, i

    while len(picked) < limit:
        best = max(remaining, key=rank)
        picked.add(best)
        has_click = has_click or frames[best].trigger == "click"
        remaining.remove(best)
    return [frames[i] for i in sorted(picked)]


def _cursor_dist(prev: dict[str, Any] | None, cur: dict[str, Any]) -> float:
    if not prev or not prev.get("in_frame") or not cur.get("in_frame"):
        return 999.0 if (bool(prev and prev.get("in_frame")) != bool(cur.get("in_frame"))) else 0.0
    return math.hypot(cur["x"] - prev["x"], cur["y"] - prev["y"])


def _load_badge_font(size: int = 16) -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
    for path in (
        r"C:\Windows\Fonts\msjhbd.ttc",
        r"C:\Windows\Fonts\segoeuib.ttf",
        r"C:\Windows\Fonts\arialbd.ttf",
    ):
        try:
            return ImageFont.truetype(path, size)
        except Exception:
            continue
    return ImageFont.load_default()


class RollingFrameBuffer:
    """Continuously samples the shared target in a background daemon thread."""

    def __init__(
        self,
        max_frames: int = 300,
        max_age_sec: float = 120.0,
        jpeg_quality: int = 78,
        change_threshold: float = 1.6,
        max_bytes: int = 128 * 1024 * 1024,
    ) -> None:
        self._lock = threading.Lock()
        self._max_frames = max(20, min(1000, int(max_frames)))
        self._frames: deque[BufferedFrame] = deque()
        self._review = None
        self._max_bytes = max(1, int(max_bytes))
        self._buffer_bytes = 0
        self._max_age_sec = max(10.0, min(600.0, float(max_age_sec)))
        self._jpeg_quality = max(50, min(95, int(jpeg_quality)))
        self._change_threshold = max(0.2, min(15.0, float(change_threshold)))
        self._seq = 0
        self._last_fp: bytes | None = None
        self._last_cursor: dict[str, Any] | None = None
        self._last_stored_at: float = 0.0
        self._target_key: tuple[Any, ...] | None = None
        self._last_error: str = ""
        self._last_sample_changed = False

    def configure(
        self,
        *,
        max_frames: int | None = None,
        max_age_sec: float | None = None,
        jpeg_quality: int | None = None,
        change_threshold: float | None = None,
        max_bytes: int | None = None,
    ) -> None:
        """Update buffer limits live without losing existing buffered frames."""
        with self._lock:
            if max_frames is not None:
                self._max_frames = max(20, min(1000, int(max_frames)))
            if max_bytes is not None:
                self._max_bytes = max(1, int(max_bytes))
            if max_age_sec is not None:
                self._max_age_sec = max(10.0, min(600.0, float(max_age_sec)))
            if jpeg_quality is not None:
                self._jpeg_quality = max(50, min(95, int(jpeg_quality)))
            if change_threshold is not None:
                self._change_threshold = max(0.2, min(15.0, float(change_threshold)))
            self._prune_locked(time.time())

    def clear(self) -> None:
        with self._lock:
            self._reset_locked()

    def _reset_locked(self) -> None:
        self._review = None
        self._frames.clear()
        self._buffer_bytes = 0
        self._last_fp = None
        self._last_cursor = None
        self._last_stored_at = 0.0
        self._target_key = None
        self._last_error = ""
        self._last_sample_changed = False

    def _key_for(self, state: dict[str, Any]) -> tuple[Any, ...]:
        return (
            state.get("session_id"),
            state.get("mode"),
            int(state.get("monitor_index") or 1),
            int(state.get("hwnd") or 0),
            str(state.get("title") or ""),
        )

    def _matches_locked(self, state: dict[str, Any] | None) -> bool:
        return state is None or (bool(state.get("active")) and self._key_for(state) == self._target_key)

    def _prune_locked(self, now: float) -> None:
        cutoff = now - self._max_age_sec
        while self._frames and (
            self._frames[0].timestamp < cutoff
            or len(self._frames) > self._max_frames
            or self._buffer_bytes > self._max_bytes
        ):
            self._buffer_bytes -= len(self._frames.popleft().jpeg_bytes)

    def sample_once(
        self,
        state: dict[str, Any],
        force: bool = False,
        *,
        trigger: str = "interval",
        captured: tuple[Image.Image, dict[str, Any]] | None = None,
    ) -> bool:
        """Capture one frame and store it if changed, cursor moved, or heartbeat elapsed."""
        if not state.get("active"):
            self.clear()
            return False

        key = self._key_for(state)
        with self._lock:
            if self._target_key != key:
                self._reset_locked()
                self._target_key = key

        try:
            img, meta = captured if captured is not None else capture_target(state, draw_cursor=True)
        except TargetUnavailable:
            raise
        except Exception as exc:
            with self._lock:
                if self._target_key == key:
                    self._last_error = str(exc)
                    self._last_sample_changed = False
            return False

        now = time.time()
        fp = _fingerprint(img)
        cur = meta.get("cursor") or {"in_frame": False}

        with self._lock:
            if self._target_key != key or now < self._last_stored_at:
                return False
            self._last_error = ""
            diff = _change_score(self._last_fp, fp)
            dist = _cursor_dist(self._last_cursor, cur)
            elapsed = now - self._last_stored_at
            self._last_sample_changed = trigger == "click" or diff >= self._change_threshold or dist >= 22.0
            should_store = (
                force
                or not self._frames
                or self._last_sample_changed
                or elapsed >= 3.0
            )
            quality = self._jpeg_quality
            if not should_store:
                self._prune_locked(now)
                return False

        # Encode outside the lock so readers never block. Skip 2-pass Huffman optimize on the hot path.
        edge = 1920 if self._max_bytes >= 256 * 1024**2 else 1280
        jpeg_bytes, out_w, out_h = encode_jpeg(img, max_edge=edge, quality=quality, optimize=False)
        with self._lock:
            if self._target_key != key or now < self._last_stored_at:
                return False
            if len(jpeg_bytes) > self._max_bytes:
                self._last_error = "單張影格超出緩衝區容量。"
                return False
            self._seq += 1
            self._frames.append(
                BufferedFrame(
                    seq=self._seq,
                    timestamp=now,
                    jpeg_bytes=jpeg_bytes,
                    width=out_w,
                    height=out_h,
                    cursor=cur,
                    source=str(meta.get("label") or ""),
                    change_score=round(diff, 2),
                    trigger=trigger,
                )
            )
            self._buffer_bytes += len(jpeg_bytes)
            self._last_fp = fp
            self._last_cursor = cur
            self._last_stored_at = now
            self._prune_locked(now)
            return True

    def stats(self, *, state: dict[str, Any] | None = None) -> dict[str, Any]:
        now = time.time()
        with self._lock:
            matches = self._matches_locked(state)
            if matches:
                self._prune_locked(now)
            count = len(self._frames) if matches else 0
            span = (self._frames[-1].timestamp - self._frames[0].timestamp) if count >= 2 else 0.0
            return {
                "buffer_count": count,
                "buffer_bytes": self._buffer_bytes if matches else 0,
                "buffer_max_bytes": self._max_bytes,
                "buffer_span_sec": round(span, 1),
                "buffer_max_frames": self._max_frames,
                "buffer_max_sec": int(round(self._max_age_sec)),
                "last_frame_age_sec": round(now - self._frames[-1].timestamp, 1) if count else None,
                "last_error": self._last_error if matches else "",
                "last_sample_changed": matches and self._last_sample_changed,
            }

    def get_recent(
        self, seconds: float = 15.0, max_frames: int = 6, *, state: dict[str, Any] | None = None
    ) -> list[BufferedFrame]:
        now = time.time()
        seconds = max(1.0, min(600.0, float(seconds)))
        max_frames = max(1, min(9, int(max_frames)))
        cutoff = now - seconds
        with self._lock:
            if not self._matches_locked(state):
                return []
            self._prune_locked(now)
            candidates = [f for f in self._frames if f.timestamp >= cutoff]
        return _select_frames(candidates, max_frames)

    def page(self, state, before):
        with self._lock:
            if not self._matches_locked(state):
                return [], None
            self._prune_locked(time.time())
            eligible = [f for f in self._frames if not before or f.seq < before]
            return eligible[-9:], eligible[-9].seq if len(eligible) > 9 else None

    def discard_other_session(self, state):
        with self._lock:
            if not self._matches_locked(state):
                self._reset_locked()

    def pin(self, state, image, now):
        from uuid import uuid4
        with self._lock:
            if self._target_key != self._key_for(state):
                self._reset_locked()
                self._target_key = self._key_for(state)
            self._prune_locked(now)
            # Keep immutable references, not copies. Cap extra history at 64 MiB.
            history = []
            size = 0
            for f in reversed(self._frames):
                size += len(f.jpeg_bytes)
                if now - f.timestamp > 32 or size > 64 * 1024**2:
                    break
                history.append(f)
            self._review = (uuid4().hex[:12], now, image, history)
            return self._review

    def review(self, state, token):
        with self._lock:
            if not self._matches_locked(state) or not self._review or self._review[0] != token:
                raise RuntimeError("找不到這次定格，可能已切換來源、停止分享或重新定格。")
            return self._review

    def get_by_seq(self, seq: int, *, state: dict[str, Any] | None = None) -> BufferedFrame | None:
        with self._lock:
            if not self._matches_locked(state):
                return None
            self._prune_locked(time.time())
            for f in self._frames:
                if f.seq == seq:
                    return f
            return None

    def latest_frame(self, *, state: dict[str, Any] | None = None) -> BufferedFrame | None:
        with self._lock:
            if not self._matches_locked(state):
                return None
            self._prune_locked(time.time())
            return self._frames[-1] if self._frames else None


def compose_storyboard(frames: list[BufferedFrame], now: float | None = None) -> tuple[bytes, int, int, list[dict[str, Any]]]:
    """Compose up to 9 buffered frames into a crisp labeled storyboard JPEG."""
    if not frames:
        raise RuntimeError("緩衝區目前沒有可用的影格。")
    ref_now = now if now is not None else time.time()
    count = len(frames)
    if count == 1:
        cols, rows = 1, 1
        cell_w, cell_h = 1280, 720
    elif count == 2:
        cols, rows = 2, 1
        cell_w, cell_h = 840, 472
    elif count <= 4:
        cols, rows = 2, 2
        cell_w, cell_h = 800, 450
    elif count <= 6:
        cols, rows = 3, 2
        cell_w, cell_h = 640, 360
    else:
        cols, rows = 3, 3
        cell_w, cell_h = 560, 315

    pad = 8
    header_h = 28
    canvas_w = cols * cell_w + (cols + 1) * pad
    canvas_h = rows * (cell_h + header_h) + (rows + 1) * pad
    canvas = Image.new("RGB", (canvas_w, canvas_h), (20, 22, 28))
    draw = ImageDraw.Draw(canvas)
    font = _load_badge_font(15)

    meta_list: list[dict[str, Any]] = []
    for idx, frame in enumerate(frames):
        r = idx // cols
        c = idx % cols
        x0 = pad + c * (cell_w + pad)
        y0 = pad + r * (cell_h + header_h + pad)

        age = max(0.0, ref_now - frame.timestamp)
        ts_str = time.strftime("%H:%M:%S", time.localtime(frame.timestamp))
        age_str = "最新" if idx == count - 1 and age < 1.5 else f"-{age:.1f}s"
        label = f"#{frame.seq}  {age_str} ({ts_str})"
        if frame.trigger == "click":
            label += "  點擊"

        # Header strip
        header_bg = (34, 92, 54) if idx == count - 1 else (36, 40, 50)
        draw.rectangle((x0, y0, x0 + cell_w, y0 + header_h), fill=header_bg)
        draw.text((x0 + 8, y0 + 4), label, fill=(243, 244, 246), font=font)

        # Thumbnail fitted inside cell preserving aspect ratio
        img = Image.open(io.BytesIO(frame.jpeg_bytes)).convert("RGB")
        img.thumbnail((cell_w, cell_h), Image.Resampling.LANCZOS)
        ox = x0 + (cell_w - img.width) // 2
        oy = y0 + header_h + (cell_h - img.height) // 2
        draw.rectangle((x0, y0 + header_h, x0 + cell_w, y0 + header_h + cell_h), fill=(12, 14, 18))
        canvas.paste(img, (ox, oy))
        draw.rectangle((x0, y0, x0 + cell_w, y0 + header_h + cell_h), outline=(62, 68, 82), width=1)

        meta_list.append(
            {
                "seq": frame.seq,
                "age_sec": round(age, 1),
                "time": ts_str,
                "cursor": frame.cursor,
                "change_score": frame.change_score,
                "trigger": frame.trigger,
            }
        )

    buf = io.BytesIO()
    canvas.save(buf, format="JPEG", quality=84, optimize=False)
    return buf.getvalue(), canvas.width, canvas.height, meta_list
