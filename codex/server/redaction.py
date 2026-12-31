"""Map preview selections to source pixels and mask them before any export."""

from __future__ import annotations

from typing import Any

from PIL import Image


def source_box(
    start: tuple[int, int],
    end: tuple[int, int],
    preview: tuple[int, int],
    source: tuple[int, int],
) -> list[int] | None:
    """Scale outwards so a fractionally covered source pixel is never exposed."""
    pw, ph = preview
    w, h = source
    x0, x1 = sorted(max(0, min(pw, x)) for x in (start[0], end[0]))
    y0, y1 = sorted(max(0, min(ph, y)) for y in (start[1], end[1]))
    if x0 == x1 or y0 == y1:
        return None
    return [x0 * w // pw, y0 * h // ph, (x1 * w + pw - 1) // pw, (y1 * h + ph - 1) // ph]


def apply_redaction(img: Image.Image, redaction: dict[str, Any] | None) -> None:
    if redaction is None or redaction == {}:
        return
    if not isinstance(redaction, dict) or redaction.get("size") != list(img.size):
        raise ValueError("分享尺寸改變，請重新預覽並設定遮罩。")
    boxes = redaction.get("boxes")
    if not isinstance(boxes, list) or not boxes:
        raise ValueError("遮罩清單無效，請重新設定。")
    for box in boxes:
        if not (
            isinstance(box, list) and len(box) == 4 and all(type(v) is int for v in box)
            and 0 <= box[0] < box[2] <= img.width and 0 <= box[1] < box[3] <= img.height
        ):
            raise ValueError("遮罩範圍無效，請重新設定。")
        img.paste("black", tuple(box))
