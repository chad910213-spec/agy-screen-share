"""Use local pipe peers to simulate blocked PowerShell without capturing any pixels."""
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
from event_memory import WinRTOcrWorker

READY = """print('{"ready":true,"lang":"test"}', flush=True)\n"""
HANG = "import time; time.sleep(30)"
HEALTHY = READY + """input(); print('{"lines":[],"ms":3}',flush=True)\n""" + HANG


class OcrDeadlineTests(unittest.TestCase):
    def make_worker(self, *scripts, startup_timeout=3):
        self.processes = []
        commands = iter(scripts)
        popen = subprocess.Popen

        def spawn(_command, **kwargs):
            proc = popen([sys.executable, "-u", "-c", next(commands)], **kwargs)
            self.processes.append(proc)
            return proc

        guard = patch.object(subprocess, "Popen", side_effect=spawn)
        guard.start()
        self.addCleanup(guard.stop)
        worker = WinRTOcrWorker(startup_timeout=startup_timeout, request_timeout=0.15)
        self.addCleanup(worker.close)
        return worker

    def test_missing_ready_times_out(self):
        worker = self.make_worker(HANG, startup_timeout=0.25)
        result = worker.recognize(b"frame")
        self.assertIn("啟動逾時", result["error"])
        self.assertIsNotNone(self.processes[0].poll())

    def test_blocked_write_has_deadline(self):
        worker = self.make_worker(READY + HANG)
        start = time.monotonic()
        result = worker.recognize(b"x" * (2 * 1024 * 1024))
        self.assertLess(time.monotonic() - start, 5)
        self.assertIn("辨識逾時", result["error"])
        self.assertIsNotNone(self.processes[0].poll())

    def test_blocked_reply_then_recovery(self):
        worker = self.make_worker(READY + "input()\n" + HANG, HEALTHY)
        result = worker.recognize(b"frame")
        self.assertIn("辨識逾時", result["error"])
        self.assertIsNotNone(self.processes[0].poll())
        self.assertEqual(result, worker.recognize(b"again"))
        self.assertEqual(len(self.processes), 1)
        worker._failed_until = 0  # Simulate retry deadline without a sleep.
        self.assertEqual(worker.recognize(b"new")["ms"], 3)
        self.assertEqual(len(self.processes), 2)
        worker.close()
        self.assertIsNotNone(self.processes[1].poll())

    def test_malformed_response_does_not_disclose_input(self):
        worker = self.make_worker(READY + "print(input(),flush=True)\n" + HANG)
        with self.assertLogs(level="DEBUG") as logs:
            result = worker.recognize(b"secret")
        self.assertIn("辨識失敗", result["error"])
        self.assertNotIn("c2VjcmV0", str(logs.output) + str(result))
