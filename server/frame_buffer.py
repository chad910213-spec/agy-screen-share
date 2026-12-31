"""Thread-safe rolling screen-frame buffer with change detection and storyboard export."""

from __future__ import annotations

import io
import math
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Any

from PIL import Image, ImageChops, ImageDraw, ImageFont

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
    focus_box: list[int] | None = None
    changed_pct: float = 0.0
    transient: bool = False
    click_box: list[int] | None = None


_GRID = (160, 90)
_VISIBLE = [0] * 14 + [255] * (256 - 14)
_FLASH_SECONDS = 1.5


def _fingerprint(img: Image.Image) -> Image.Image:
    """Reduce in native code before interpolation, retaining color-only changes."""
    small = img.resize(_GRID, Image.Resampling.BILINEAR, reducing_gap=1.0)
    return small if small.mode == "RGB" else small.convert("RGB")


def _delta(a: Image.Image, b: Image.Image) -> Image.Image:
    r, g, blue = ImageChops.difference(a, b).split()
    return ImageChops.lighter(ImageChops.lighter(r, g), blue)


def _ignore_pointer(delta: Image.Image, cursor: dict[str, Any], size: tuple[int, int]) -> None:
    """Suppress just the rendered ring/arrow when the pointer moved."""
    if cursor.get("in_frame"):
        sx, sy = delta.width / size[0], delta.height / size[1]
        x, y = cursor["x"], cursor["y"]
        delta.paste(0, (
            math.floor((x - 19) * sx), math.floor((y - 19) * sy),
            math.ceil((x + 19) * sx), math.ceil((y + 29) * sy),
        ))


def _focus_box(mask: Image.Image) -> list[int]:
    """Choose the most changed connected region, ignoring distant noise."""
    # The 40 by 30 map groups nearby letters and gives the cells a weight
    # proportional to their changed area. Coordinates are normalized below.
    coarse = mask.reduce((4, 3))
    w, h = coarse.size
    cells = bytearray(coarse.tobytes())
    best = 0
    bounds = (0, 0, w, h)
    for start, weight in enumerate(cells):
        if not weight:
            continue
        left = right = start % w
        top = bottom = start // w
        pending = [start]
        cells[start] = 0
        while pending:
            i = pending.pop()
            x, y = i % w, i // w
            left, right = min(left, x), max(right, x)
            top, bottom = min(top, y), max(bottom, y)
            for row in range(max(y - 1, 0), min(y + 2, h)):
                for j in range(row * w + max(x - 1, 0), row * w + min(x + 2, w)):
                    if cells[j]:
                        weight += cells[j]
                        cells[j] = 0
                        pending.append(j)
        if weight > best:
            best, bounds = weight, (left, top, right + 1, bottom + 1)

    def span(a: int, b: int, n: int, pad: int) -> tuple[int, int]:
        width = min(1000, math.ceil((b - a) * 1000 / n) + 2 * pad)
        start = max(0, min(1000 - width, a * 1000 // n - pad))
        return start, start + width

    x0, x1 = span(bounds[0], bounds[2], w, 110)
    y0, y1 = span(bounds[1], bounds[3], h, 75)
    return [x0, y0, x1, y1]


def _energy(delta: Image.Image, mask: Image.Image | None = None) -> int:
    return sum(i * count for i, count in enumerate(delta.histogram(mask=mask)))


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
        if frame.transient:
            score += 12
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
        self._max_frames = max(20, min(3500, int(max_frames)))
        self._frames: deque[BufferedFrame] = deque()
        self._review = None
        self._max_bytes = max(1, int(max_bytes))
        self._buffer_bytes = 0
        self._max_age_sec = max(10.0, min(900.0, float(max_age_sec)))
        self._jpeg_quality = max(50, min(95, int(jpeg_quality)))
        self._change_threshold = max(0.2, min(15.0, float(change_threshold)))
        self._seq = 0
        self._last_fp: Image.Image | None = None
        self._flash_candidate: tuple[BufferedFrame, Image.Image, Image.Image, int] | None = None
        self._last_cursor: dict[str, Any] | None = None
        self._origin = None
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
                self._max_frames = max(20, min(3500, int(max_frames)))
            if max_bytes is not None:
                self._max_bytes = max(1, int(max_bytes))
            if max_age_sec is not None:
                self._max_age_sec = max(10.0, min(900.0, float(max_age_sec)))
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
        self._flash_candidate = None
        self._last_cursor = None
        self._origin = None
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
        if self._flash_candidate:
            frame = self._flash_candidate[0]
            if not self._frames or frame.seq < self._frames[0].seq or now - frame.timestamp > _FLASH_SECONDS:
                self._flash_candidate = None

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
            previous = self._last_fp
            last_cursor = self._last_cursor
            candidate = self._flash_candidate
            dist = _cursor_dist(self._last_cursor, cur)
            elapsed = now - self._last_stored_at
        # Compute the delta on an already masked image, outside the readers' lock.
        diff = 255.0
        delta = None
        if previous is not None:
            delta = _delta(previous, fp)
            if dist and last_cursor:
                _ignore_pointer(delta, last_cursor, img.size)
                _ignore_pointer(delta, cur, img.size)
            diff = max(_energy(delta) / (delta.width * delta.height), delta.getextrema()[1] / 16)

        with self._lock:
            if self._target_key != key or self._last_fp is not previous:
                return False
            self._last_sample_changed = trigger == "click" or diff >= self._change_threshold or dist >= 22.0
            should_store = (
                force
                or not self._frames
                or self._frames[-1].trigger == "click"
                or self._last_sample_changed
                or elapsed >= 3.0
            )
            quality = self._jpeg_quality
            edge = 1920 if self._max_bytes >= 256 * 1024**2 else 1280
            if not should_store:
                self._prune_locked(now)
                return False

        click_box = None
        if trigger == "click" and cur.get("in_frame"):
            # Cursor coordinates belong to the source, before JPEG downscaling.
            x = max(0, min(1000, round(1000 * cur["x"] / img.width)))
            y = max(0, min(1000, round(1000 * cur["y"] / img.height)))
            click_box = [max(0, x-160), max(0, y-140), min(1000, x+160), min(1000, y+140)]
        focus_box = None
        changed_pct = 0.0
        mask = delta.point(_VISIBLE) if delta is not None else None
        if mask is not None:
            changed_pct = round(100 * mask.histogram()[255] / (mask.width * mask.height), 3)
            if changed_pct:
                focus_box = _focus_box(mask) if changed_pct < 30 else [0, 0, 1000, 1000]

        # A -> B -> A: compare against the original pixels only where B changed,
        # so unrelated animation elsewhere need not stop a popup being detected.
        reverted = False
        if candidate and now - candidate[0].timestamp <= _FLASH_SECONDS:
            _, baseline, region, amount = candidate
            reverted = _energy(_delta(baseline, fp), region) <= amount * 0.25

        # Encode outside the lock so readers never block. Skip 2-pass Huffman optimize on the hot path.
        jpeg_bytes, out_w, out_h = encode_jpeg(img, max_edge=edge, quality=quality, optimize=False)
        with self._lock:
            if self._target_key != key or self._last_fp is not previous or now < self._last_stored_at:
                return False
            if len(jpeg_bytes) > self._max_bytes:
                self._last_error = "單張影格超出緩衝區容量。"
                return False
            if self._origin is None:
                self._origin = now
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
                    focus_box=focus_box,
                    changed_pct=changed_pct,
                    click_box=click_box,
                )
            )
            if reverted and candidate and self._flash_candidate is candidate:
                candidate[0].transient = True
                self._flash_candidate = None
            elif changed_pct and previous is not None and mask is not None and delta is not None:
                self._flash_candidate = (self._frames[-1], previous, mask, _energy(delta, mask))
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
        seconds = max(1.0, min(900.0, float(seconds)))
        max_frames = max(1, min(9, int(max_frames)))
        cutoff = now - seconds
        with self._lock:
            if not self._matches_locked(state):
                return []
            self._prune_locked(now)
            candidates = [f for f in self._frames if f.timestamp >= cutoff]
        return _select_frames(candidates, max_frames)

    def frames_since(
        self, state: dict[str, Any], seconds: float = 30.0, now: float | None = None,
    ) -> list[BufferedFrame]:
        """Return all retained frames from this session within [now - seconds, now]."""
        end = time.time() if now is None else now
        start = end - max(0.0, min(900.0, float(seconds)))
        with self._lock:
            if not self._matches_locked(state):
                return []
            self._prune_locked(time.time())
            return [f for f in self._frames if start <= f.timestamp <= end]

    def session_snapshot(self, state, now):
        """Keep the first sample as t=0 even after its JPEG has expired."""
        with self._lock:
            if not self._matches_locked(state):
                return None, []
            self._prune_locked(now)
            return self._origin, [f for f in self._frames if f.timestamp <= now]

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


def compose_storyboard(
    frames: list[BufferedFrame], now: float | None = None, *,
    crops: dict[int, list[int]] | None = None, labels: dict[int, str] | None = None,
) -> tuple[bytes, int, int, list[dict[str, Any]]]:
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
        box = (crops or {}).get(frame.seq)
        if labels and frame.seq in labels:
            label += "  " + labels[frame.seq] + (" · 局部" if box else "")
        elif frame.trigger == "click":
            label += "  點擊"

        # Header strip
        header_bg = (34, 92, 54) if idx == count - 1 else (36, 40, 50)
        draw.rectangle((x0, y0, x0 + cell_w, y0 + header_h), fill=header_bg)
        draw.text((x0 + 8, y0 + 4), label, fill=(243, 244, 246), font=font)

        # Thumbnail fitted inside cell preserving aspect ratio
        img = Image.open(io.BytesIO(frame.jpeg_bytes)).convert("RGB")
        if box:
            img = img.crop((box[0]*img.width//1000, box[1]*img.height//1000,
                            math.ceil(box[2]*img.width/1000), math.ceil(box[3]*img.height/1000)))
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
                **({"crop_box": box} if box else {}),
                "time": ts_str,
                "cursor": frame.cursor,
                "change_score": frame.change_score,
                "changed_pct": frame.changed_pct,
                "focus_box": frame.focus_box,
                "transient": frame.transient,
                "trigger": frame.trigger,
            }
        )

    buf = io.BytesIO()
    canvas.save(buf, format="JPEG", quality=84, optimize=False)
    return buf.getvalue(), canvas.width, canvas.height, meta_list
