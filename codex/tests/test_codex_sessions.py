"""Run two real stdio servers in a disposable installation without capturing pixels."""

import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


class CodexSessionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.state = self.root / "state"
        self.state.mkdir()
        shutil.copytree(Path(__file__).resolve().parents[1] / "server", self.root / "server",
                        ignore=shutil.ignore_patterns("__pycache__"))

    def connect(self):
        process = subprocess.Popen(
            [sys.executable, "-B", str(self.root / "server" / "mcp_server.py")],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, encoding="utf-8",
        )
        self.addCleanup(self.disconnect, process)
        return process

    def disconnect(self, process):
        process.stdin.close()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
            raise
        finally:
            process.stdout.close()
        self.assertEqual(process.returncode, 0)

    def status(self, process):
        req = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "get_share_status"}}
        process.stdin.write(json.dumps(req) + "\n")
        process.stdin.flush()
        reply = json.loads(process.stdout.readline())["result"]
        return json.loads(reply["content"][0]["text"])

    def test_isolation_and_cleanup(self):
        (self.state / "settings.json").write_text(json.dumps({
            "audio_capture": True, "adaptive_sampling": False, "buffer_max_mb": 80,
            "session_id": "ignored", "active": True, "title": "never restore",
        }), encoding="utf-8")
        a = self.connect()
        first = self.status(a)
        self.assertFalse(first["active"])
        self.assertFalse(first["audio_capture"])
        self.assertFalse(first["adaptive_sampling"])
        self.assertEqual(first["buffer_max_bytes"], 80 * 1024 * 1024)
        self.assertEqual(first["title"], "")
        folder, = [d for d in self.state.iterdir() if d.is_dir()]
        (folder / "share_state.json").write_text(json.dumps({
            "session_id": "fake", "active": True, "title": "private test window"
        }), encoding="utf-8")
        (folder / "latest.jpg").write_bytes(b"synthetic")
        (folder / "latest_audio.wav").write_bytes(b"synthetic")
        self.assertEqual(self.status(a)["title"], "private test window")
        b = self.connect()
        second = self.status(b)
        self.assertFalse(second["active"])
        self.assertEqual(second["title"], "")
        self.assertEqual(len(list(self.state.glob("*/share.lock"))), 2)
        self.disconnect(a)
        self.assertFalse(folder.exists())
        self.assertFalse(self.status(b)["active"])
        self.disconnect(b)
        self.assertEqual([p.name for p in self.state.iterdir()], ["settings.json"])
