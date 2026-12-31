"""Manual Windows timing check. Uses synthetic input and the real scheduler + WinRT OCR.

    python tests/demo_replay.py [--save-board recap.jpg]

This is a measurement, not a deterministic unit test. Run as a separate process.
"""
import argparse
import base64
import json
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


FLASHES = {2.10: "7319", 5.10: "4682", 8.10: "3597"}
DURATION = 0.20


def scene(code=""):
    img = Image.new("RGB", (1280, 720), "#eef2f7")
    draw = ImageDraw.Draw(img)
    bold = ImageFont.truetype("segoeuib.ttf", 32)
    normal = ImageFont.truetype("segoeui.ttf", 26)
    draw.rectangle((0, 0, 1280, 88), fill="#142238")
    draw.text((58, 21), "Build console", fill="white", font=bold)
    draw.rounded_rectangle((60, 152, 1220, 548), radius=20, fill="#ffffff")
    draw.text((110, 205), "Release preview", fill="#203554", font=bold)
    draw.text((110, 276), "Local workspace", fill="#46586f", font=normal)
    draw.rounded_rectangle((110, 354, 350, 436), radius=10, fill="#1755ba")
    draw.text((149, 372), "Run build", fill="white", font=bold)
    draw.polygon([(290,400),(300,437),(305,425),(317,438),(322,432),(309,420),(323,418)],
                 fill="white", outline="#111827", width=2)
    if code:
        draw.rounded_rectangle((705, 585, 1220, 681), radius=12, fill="#ae202c")
        draw.text((772, 606), "ERROR " + code, font=ImageFont.truetype("segoeuib.ttf", 40), fill="white")
    return img


def measure(root, board):
    server = root / "server"
    shutil.copytree(Path(__file__).resolve().parents[1] / "server", server,
                    ignore=shutil.ignore_patterns("__pycache__"))
    sys.path.insert(0, str(server))
    import mcp_server as m
    import sampling
    import share_state as ss
    import win_capture as wc

    if not ss.STATE_DIR.resolve().is_relative_to(root):
        raise RuntimeError("Expected isolated test storage")

    def forbidden(*args, **kwargs):
        raise AssertionError("desktop access prohibited")

    inputs = {key: scene(key) for key in ["", *FLASHES.values()]}
    sampled = []
    def capture(state, draw_cursor):
        elapsed = time.perf_counter() - start
        code = next((v for t, v in FLASHES.items() if t <= elapsed < t+DURATION), "")
        if code:
            sampled.append(code)
        return inputs[code].copy(), dict(mode="all", label="Demo", orig_width=1280, orig_height=720,
                                          cursor={"in_frame": True, "x":290, "y":400})

    wc.ImageGrab.grab = wc._print_window_image = m._launch_share_bar = forbidden
    wc._capture_target = capture
    wc.get_cursor_screen_pos = lambda: (290, 400)
    sampling._user32.GetAsyncKeyState = lambda k: 0x8000 if k == 1 and 1.20 < time.perf_counter()-start < 1.36 else 0
    m.current_ui_hwnd = lambda: 1
    ss.update_settings(interval_ms=200, buffer_seconds=60, buffer_max_frames=300, buffer_max_mb=256,
                       adaptive_sampling=True, event_memory=True, jpeg_quality=82, ocr_interval_ms=1000)
    st = ss.set_sharing(active=True, mode="all", label="Synthetic build console")
    threads = [threading.Thread(target=fn, daemon=True) for fn in (m._background_capture_loop, m._event_memory_loop)]
    start = time.perf_counter()
    try:
        for thread in threads:
            thread.start()
        time.sleep(10)
        reply = m._handle_tool_call("get_demo_recap", {"seconds": 11})
        if reply.get("isError"):
            raise RuntimeError(reply["content"][-1]["text"])
        info = json.loads(reply["content"][-1]["text"])
        if board:
            board.write_bytes(base64.b64decode(reply["content"][0]["data"]))
        matched = [code for code in FLASHES.values() if m._MEMORY.search(st, query=code)["events"]]
        print(json.dumps(dict(offered=list(FLASHES.values()), sampled=sampled, matched=matched,
                              frames=info["frame_count"], clicks=info["click_count"],
                              flashes=info["flash_candidates"], panels=info["panels"],
                              queue=info["ocr_queue"], error=info["ocr_error"]), indent=2))
    finally:
        m._STOP_EVENT.set()
        for thread in threads:
            thread.join(timeout=8)
        m._handle_tool_call("stop_sharing", {})
        m._MEMORY.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--save-board", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as temp:
        measure(Path(temp).resolve(), args.save_board)
