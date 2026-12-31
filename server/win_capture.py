"""Windows DPI-aware window & monitor enumeration and screen capture."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import io
from typing import Any

from PIL import Image, ImageDraw, ImageGrab

# Win32 constants
DWMWA_EXTENDED_FRAME_BOUNDS = 9
DWMWA_CLOAKED = 14
GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_APPWINDOW = 0x00040000
PW_RENDERFULLCONTENT = 0x00000002
DIB_RGB_COLORS = 0
BI_RGB = 0
WDA_EXCLUDEFROMCAPTURE = 0x00000011
MONITORINFOF_PRIMARY = 0x00000001
SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
CURSOR_SHOWING = 0x00000001

OWN_BAR_TITLE = "AGY 螢幕分享"

user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32
dwmapi = ctypes.windll.dwmapi

# Explicit 64-bit safe Win32 function signatures (prevents handle truncation)
user32.IsWindow.argtypes = [wt.HWND]
user32.IsWindow.restype = wt.BOOL
user32.IsWindowVisible.argtypes = [wt.HWND]
user32.IsWindowVisible.restype = wt.BOOL
user32.IsIconic.argtypes = [wt.HWND]
user32.IsIconic.restype = wt.BOOL
user32.GetWindowTextLengthW.argtypes = [wt.HWND]
user32.GetWindowTextLengthW.restype = ctypes.c_int
user32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
user32.GetWindowTextW.restype = ctypes.c_int
user32.GetWindowLongW.argtypes = [wt.HWND, ctypes.c_int]
user32.GetWindowLongW.restype = wt.LONG
user32.GetWindowRect.argtypes = [wt.HWND, ctypes.c_void_p]
user32.GetWindowRect.restype = wt.BOOL
user32.GetWindowDC.argtypes = [wt.HWND]
user32.GetWindowDC.restype = wt.HDC
user32.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
user32.ReleaseDC.restype = ctypes.c_int
user32.PrintWindow.argtypes = [wt.HWND, wt.HDC, wt.UINT]
user32.PrintWindow.restype = wt.BOOL
user32.SetWindowDisplayAffinity.argtypes = [wt.HWND, wt.DWORD]
user32.SetWindowDisplayAffinity.restype = wt.BOOL
user32.GetMonitorInfoW.argtypes = [wt.HMONITOR, ctypes.c_void_p]
user32.GetMonitorInfoW.restype = wt.BOOL
user32.EnumDisplayMonitors.argtypes = [wt.HDC, ctypes.c_void_p, ctypes.c_void_p, wt.LPARAM]
user32.EnumDisplayMonitors.restype = wt.BOOL
user32.EnumWindows.argtypes = [ctypes.c_void_p, wt.LPARAM]
user32.EnumWindows.restype = wt.BOOL
user32.GetSystemMetrics.argtypes = [ctypes.c_int]
user32.GetSystemMetrics.restype = ctypes.c_int
user32.GetCursorPos.argtypes = [ctypes.c_void_p]
user32.GetCursorPos.restype = wt.BOOL
user32.GetCursorInfo.argtypes = [ctypes.c_void_p]
user32.GetCursorInfo.restype = wt.BOOL

gdi32.CreateCompatibleDC.argtypes = [wt.HDC]
gdi32.CreateCompatibleDC.restype = wt.HDC
gdi32.DeleteDC.argtypes = [wt.HDC]
gdi32.DeleteDC.restype = wt.BOOL
gdi32.CreateDIBSection.argtypes = [
    wt.HDC,
    ctypes.c_void_p,
    wt.UINT,
    ctypes.POINTER(ctypes.c_void_p),
    wt.HANDLE,
    wt.DWORD,
]
gdi32.CreateDIBSection.restype = wt.HBITMAP
gdi32.SelectObject.argtypes = [wt.HDC, wt.HGDIOBJ]
gdi32.SelectObject.restype = wt.HGDIOBJ
gdi32.DeleteObject.argtypes = [wt.HGDIOBJ]
gdi32.DeleteObject.restype = wt.BOOL

dwmapi.DwmGetWindowAttribute.argtypes = [wt.HWND, wt.DWORD, ctypes.c_void_p, wt.DWORD]
dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long

_dpi_initialized = False


def enable_dpi_awareness() -> None:
    global _dpi_initialized
    if _dpi_initialized:
        return
    _dpi_initialized = True
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        return
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return
    except Exception:
        pass
    try:
        user32.SetProcessDPIAware()
    except Exception:
        pass


enable_dpi_awareness()


class RECT(ctypes.Structure):
    _fields_ = [
        ("left", wt.LONG),
        ("top", wt.LONG),
        ("right", wt.LONG),
        ("bottom", wt.LONG),
    ]


class POINT(ctypes.Structure):
    _fields_ = [
        ("x", wt.LONG),
        ("y", wt.LONG),
    ]


class CURSORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.DWORD),
        ("flags", wt.DWORD),
        ("hCursor", wt.HANDLE),
        ("ptScreenPos", POINT),
    ]


class MONITORINFOEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.DWORD),
        ("rcMonitor", RECT),
        ("rcWork", RECT),
        ("dwFlags", wt.DWORD),
        ("szDevice", wt.WCHAR * 32),
    ]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wt.DWORD),
        ("biWidth", wt.LONG),
        ("biHeight", wt.LONG),
        ("biPlanes", wt.WORD),
        ("biBitCount", wt.WORD),
        ("biCompression", wt.DWORD),
        ("biSizeImage", wt.DWORD),
        ("biXPelsPerMeter", wt.LONG),
        ("biYPelsPerMeter", wt.LONG),
        ("biClrUsed", wt.DWORD),
        ("biClrImportant", wt.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [
        ("bmiHeader", BITMAPINFOHEADER),
        ("bmiColors", wt.DWORD * 3),
    ]


def exclude_window_from_capture(hwnd: int) -> bool:
    """Make a window (e.g., our floating share bar) invisible to screen captures."""
    try:
        return bool(user32.SetWindowDisplayAffinity(wt.HWND(hwnd), wt.DWORD(WDA_EXCLUDEFROMCAPTURE)))
    except Exception:
        return False


def list_monitors() -> list[dict[str, Any]]:
    """List physical display monitors with exact physical pixel bounds."""
    monitors: list[dict[str, Any]] = []

    MONITORENUMPROC = ctypes.WINFUNCTYPE(
        wt.BOOL, wt.HMONITOR, wt.HDC, ctypes.POINTER(RECT), wt.LPARAM
    )

    def _cb(hmon: int, _hdc: int, _lprc: Any, _data: int) -> bool:
        info = MONITORINFOEXW()
        info.cbSize = ctypes.sizeof(MONITORINFOEXW)
        if user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
            r = info.rcMonitor
            monitors.append(
                {
                    "device": info.szDevice,
                    "left": int(r.left),
                    "top": int(r.top),
                    "right": int(r.right),
                    "bottom": int(r.bottom),
                    "width": int(r.right - r.left),
                    "height": int(r.bottom - r.top),
                    "primary": bool(info.dwFlags & MONITORINFOF_PRIMARY),
                }
            )
        return True

    user32.EnumDisplayMonitors(0, 0, MONITORENUMPROC(_cb), 0)
    # Sort primary monitor first, then left-to-right, top-to-bottom.
    monitors.sort(key=lambda m: (not m["primary"], m["left"], m["top"]))
    for idx, m in enumerate(monitors, start=1):
        m["index"] = idx
        tag = "主螢幕" if m["primary"] else f"副螢幕"
        m["label"] = f"螢幕 {idx}（{tag} {m['width']}x{m['height']}）"
    return monitors


def _is_cloaked(hwnd: int) -> bool:
    cloaked = wt.DWORD(0)
    hr = dwmapi.DwmGetWindowAttribute(
        wt.HWND(hwnd),
        wt.DWORD(DWMWA_CLOAKED),
        ctypes.byref(cloaked),
        ctypes.sizeof(cloaked),
    )
    return hr == 0 and cloaked.value != 0


def _window_rect(hwnd: int, extended: bool = True) -> tuple[int, int, int, int]:
    rect = RECT()
    if extended:
        hr = dwmapi.DwmGetWindowAttribute(
            wt.HWND(hwnd),
            wt.DWORD(DWMWA_EXTENDED_FRAME_BOUNDS),
            ctypes.byref(rect),
            ctypes.sizeof(rect),
        )
        if hr == 0 and rect.right > rect.left and rect.bottom > rect.top:
            return int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)
    user32.GetWindowRect(wt.HWND(hwnd), ctypes.byref(rect))
    return int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)


def list_windows() -> list[dict[str, Any]]:
    """Enumerate visible top-level application windows."""
    windows: list[dict[str, Any]] = []

    WNDENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

    def _cb(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        if _is_cloaked(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if not title or title == OWN_BAR_TITLE or title == "Program Manager":
            return True
        exstyle = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        if (exstyle & WS_EX_TOOLWINDOW) and not (exstyle & WS_EX_APPWINDOW):
            return True
        minimized = bool(user32.IsIconic(hwnd))
        left, top, right, bottom = _window_rect(hwnd, extended=True)
        w, h = right - left, bottom - top
        if not minimized and (w < 80 or h < 60):
            return True
        windows.append(
            {
                "hwnd": int(hwnd),
                "title": title,
                "left": left,
                "top": top,
                "right": right,
                "bottom": bottom,
                "width": max(0, w),
                "height": max(0, h),
                "minimized": minimized,
            }
        )
        return True

    user32.EnumWindows(WNDENUMPROC(_cb), 0)
    return windows


def find_window_by_title(query: str) -> dict[str, Any] | None:
    """Find best-matching visible window by case-insensitive substring."""
    q = query.strip().lower()
    if not q:
        return None
    wins = list_windows()
    for w in wins:
        if w["title"].lower() == q:
            return w
    for w in wins:
        if q in w["title"].lower():
            return w
    return None


def _print_window_image(hwnd: int) -> Image.Image | None:
    """Capture a window using Win32 PrintWindow (works even when partially obscured)."""
    w_left, w_top, w_right, w_bottom = _window_rect(hwnd, extended=False)
    width = w_right - w_left
    height = w_bottom - w_top
    if width <= 0 or height <= 0:
        return None

    hwnd_dc = user32.GetWindowDC(wt.HWND(hwnd))
    if not hwnd_dc:
        return None
    mem_dc = gdi32.CreateCompatibleDC(hwnd_dc)
    if not mem_dc:
        user32.ReleaseDC(wt.HWND(hwnd), hwnd_dc)
        return None

    bmi = BITMAPINFO()
    bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    bmi.bmiHeader.biWidth = width
    bmi.bmiHeader.biHeight = -height  # top-down DIB
    bmi.bmiHeader.biPlanes = 1
    bmi.bmiHeader.biBitCount = 32
    bmi.bmiHeader.biCompression = BI_RGB

    bits_ptr = ctypes.c_void_p()
    dib = gdi32.CreateDIBSection(
        mem_dc,
        ctypes.byref(bmi),
        DIB_RGB_COLORS,
        ctypes.byref(bits_ptr),
        None,
        0,
    )
    if not dib or not bits_ptr.value:
        gdi32.DeleteDC(mem_dc)
        user32.ReleaseDC(wt.HWND(hwnd), hwnd_dc)
        return None

    old_obj = gdi32.SelectObject(mem_dc, dib)
    try:
        ok = user32.PrintWindow(wt.HWND(hwnd), mem_dc, PW_RENDERFULLCONTENT)
        if not ok:
            ok = user32.PrintWindow(wt.HWND(hwnd), mem_dc, 0)
        if not ok:
            return None
        raw = ctypes.string_at(bits_ptr.value, width * height * 4)
        img = Image.frombuffer("RGB", (width, height), raw, "raw", "BGRX", 0, 1).copy()
    finally:
        gdi32.SelectObject(mem_dc, old_obj)
        gdi32.DeleteObject(dib)
        gdi32.DeleteDC(mem_dc)
        user32.ReleaseDC(wt.HWND(hwnd), hwnd_dc)

    # Crop invisible Win11 drop-shadow borders if DWM extended bounds are narrower.
    e_left, e_top, e_right, e_bottom = _window_rect(hwnd, extended=True)
    c_left = max(0, e_left - w_left)
    c_top = max(0, e_top - w_top)
    c_right = min(width, e_right - w_left)
    c_bottom = min(height, e_bottom - w_top)
    if c_right - c_left >= 40 and c_bottom - c_top >= 40:
        img = img.crop((c_left, c_top, c_right, c_bottom))

    # Reject completely blank/black captures so caller falls back to ImageGrab.
    extrema = img.getextrema()
    if all(lo == 0 and hi == 0 for lo, hi in extrema):
        return None
    return img


def get_cursor_screen_pos() -> tuple[int, int] | None:
    """Return current global physical screen cursor (x, y), or None if hidden."""
    try:
        ci = CURSORINFO()
        ci.cbSize = ctypes.sizeof(CURSORINFO)
        if user32.GetCursorInfo(ctypes.byref(ci)):
            if ci.flags & CURSOR_SHOWING:
                return int(ci.ptScreenPos.x), int(ci.ptScreenPos.y)
            return None
    except Exception:
        pass
    try:
        pt = POINT()
        if user32.GetCursorPos(ctypes.byref(pt)):
            return int(pt.x), int(pt.y)
    except Exception:
        pass
    return None


def draw_cursor_overlay(
    img: Image.Image,
    origin_x: int,
    origin_y: int,
) -> tuple[Image.Image, dict[str, Any]]:
    """Draw a high-visibility cursor pointer & highlight ring if cursor is inside frame."""
    pos = get_cursor_screen_pos()
    if pos is None:
        return img, {"in_frame": False}
    cx, cy = pos
    rx, ry = cx - origin_x, cy - origin_y
    if not (0 <= rx < img.width and 0 <= ry < img.height):
        return img, {"in_frame": False, "screen_x": cx, "screen_y": cy}

    base = img.convert("RGBA")
    overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    # Subtle spotlight ring centered on the exact cursor hotspot (rx, ry)
    r = 18
    draw.ellipse(
        (rx - r, ry - r, rx + r, ry + r),
        fill=(255, 200, 0, 55),
        outline=(255, 220, 40, 220),
        width=2,
    )

    # Classic pointer arrow polygon anchored with its tip at (rx, ry)
    pts = [
        (rx, ry),
        (rx, ry + 24),
        (rx + 6, ry + 18),
        (rx + 11, ry + 28),
        (rx + 15, ry + 26),
        (rx + 10, ry + 16),
        (rx + 18, ry + 16),
    ]
    # Dark outer outline + crisp white rim + vivid red-orange arrow fill for dark & light themes
    draw.polygon(pts, fill=(239, 68, 68, 255), outline=(255, 255, 255, 255))
    draw.line(pts + [pts[0]], fill=(255, 255, 255, 255), width=2)
    draw.ellipse((rx - 2, ry - 2, rx + 2, ry + 2), fill=(255, 255, 255, 255))

    composited = Image.alpha_composite(base, overlay).convert("RGB")
    return composited, {"in_frame": True, "x": rx, "y": ry}


def capture_target(state: dict[str, Any], draw_cursor: bool = True) -> tuple[Image.Image, dict[str, Any]]:
    """Capture the currently configured target (window, monitor, or all screens)."""
    mode = state.get("mode", "monitor")

    if mode == "all":
        img = ImageGrab.grab(all_screens=True)
        origin_x = int(user32.GetSystemMetrics(SM_XVIRTUALSCREEN))
        origin_y = int(user32.GetSystemMetrics(SM_YVIRTUALSCREEN))
        cursor_meta: dict[str, Any] = {"in_frame": False}
        if draw_cursor:
            img, cursor_meta = draw_cursor_overlay(img, origin_x, origin_y)
        return img, {
            "mode": "all",
            "label": "整個桌面（全部螢幕）",
            "orig_width": img.width,
            "orig_height": img.height,
            "cursor": cursor_meta,
        }

    if mode == "monitor":
        monitors = list_monitors()
        if not monitors:
            raise RuntimeError("找不到可用的顯示器。")
        idx = int(state.get("monitor_index", 1))
        mon = next((m for m in monitors if m["index"] == idx), monitors[0])
        bbox = (mon["left"], mon["top"], mon["right"], mon["bottom"])
        img = ImageGrab.grab(bbox=bbox, all_screens=True)
        cursor_meta = {"in_frame": False}
        if draw_cursor:
            img, cursor_meta = draw_cursor_overlay(img, mon["left"], mon["top"])
        return img, {
            "mode": "monitor",
            "monitor_index": mon["index"],
            "label": mon["label"],
            "orig_width": img.width,
            "orig_height": img.height,
            "cursor": cursor_meta,
        }

    if mode == "window":
        hwnd = int(state.get("hwnd", 0))
        saved_title = str(state.get("title", ""))
        if not hwnd or not user32.IsWindow(wt.HWND(hwnd)) or not user32.IsWindowVisible(wt.HWND(hwnd)):
            fallback = find_window_by_title(saved_title) if saved_title else None
            if not fallback:
                raise RuntimeError(
                    f"原本分享的視窗「{saved_title or hwnd}」已關閉或找不到，請在螢幕分享控制列重新選擇視窗。"
                )
            hwnd = fallback["hwnd"]

        if user32.IsIconic(wt.HWND(hwnd)):
            raise RuntimeError(
                f"分享的視窗「{saved_title or hwnd}」目前處於最小化狀態，請先還原視窗再請我查看。"
            )

        length = user32.GetWindowTextLengthW(wt.HWND(hwnd))
        title_buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(wt.HWND(hwnd), title_buf, length + 1)
        live_title = title_buf.value.strip() or saved_title

        rect = _window_rect(hwnd, extended=True)
        img = _print_window_image(hwnd)
        method = "PrintWindow"
        if img is None:
            if rect[2] <= rect[0] or rect[3] <= rect[1]:
                raise RuntimeError(f"無法取得視窗「{live_title}」的有效畫面區域。")
            img = ImageGrab.grab(bbox=rect, all_screens=True)
            method = "ImageGrab"

        cursor_meta = {"in_frame": False}
        if draw_cursor:
            img, cursor_meta = draw_cursor_overlay(img, rect[0], rect[1])

        return img, {
            "mode": "window",
            "hwnd": hwnd,
            "title": live_title,
            "label": f"視窗：{live_title}",
            "capture_method": method,
            "orig_width": img.width,
            "orig_height": img.height,
            "cursor": cursor_meta,
        }

    raise RuntimeError(f"不支援的分享模式：{mode}")


def crop_region(img: Image.Image, region: str = "full") -> Image.Image:
    """Optionally zoom into a quadrant/half for reading small text."""
    region = (region or "full").strip().lower()
    if region == "full":
        return img
    w, h = img.width, img.height
    boxes = {
        "left": (0, 0, int(w * 0.55), h),
        "right": (int(w * 0.45), 0, w, h),
        "top": (0, 0, w, int(h * 0.55)),
        "bottom": (0, int(h * 0.45), w, h),
        "center": (int(w * 0.2), int(h * 0.2), int(w * 0.8), int(h * 0.8)),
        "top_left": (0, 0, int(w * 0.55), int(h * 0.55)),
        "top_right": (int(w * 0.45), 0, w, int(h * 0.55)),
        "bottom_left": (0, int(h * 0.45), int(w * 0.55), h),
        "bottom_right": (int(w * 0.45), int(h * 0.45), w, h),
    }
    box = boxes.get(region)
    return img.crop(box) if box else img


def encode_jpeg(img: Image.Image, max_edge: int = 1600, quality: int = 85) -> tuple[bytes, int, int]:
    """Resize preserving aspect ratio and encode as crisp JPEG."""
    max_edge = max(480, min(2560, int(max_edge)))
    quality = max(50, min(95, int(quality)))
    out = img.convert("RGB")
    longest = max(out.width, out.height)
    if longest > max_edge:
        scale = max_edge / longest
        new_w = max(1, int(round(out.width * scale)))
        new_h = max(1, int(round(out.height * scale)))
        out = out.resize((new_w, new_h), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    out.save(buf, format="JPEG", quality=quality, optimize=True)
    return buf.getvalue(), out.width, out.height
