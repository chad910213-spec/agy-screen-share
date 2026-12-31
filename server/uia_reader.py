"""Zero-dependency Windows UI Automation text reader (visible viewport only, fail-closed)."""

from __future__ import annotations

import base64
import json
import logging
import queue
import subprocess
import threading
import time
from typing import Any

_CREATE_NO_WINDOW = 0x08000000

_PS_UIA_WORKER = r"""
[Console]::InputEncoding = [System.Text.Encoding]::UTF8
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$ProgressPreference = 'SilentlyContinue'
try {
    Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
    [Console]::Out.WriteLine('{"ready":true}')
    [Console]::Out.Flush()
} catch {
    [Console]::Out.WriteLine('{"ready":false,"error":"UIAutomation unavailable"}')
    [Console]::Out.Flush()
    exit 0
}

$walker = [System.Windows.Automation.TreeWalker]::ControlViewWalker
$textPatId = [System.Windows.Automation.TextPattern]::Pattern
$valPatId = [System.Windows.Automation.ValuePattern]::Pattern

while ($true) {
    $line = [Console]::In.ReadLine()
    if ($null -eq $line -or $line -eq '__EXIT__') { break }
    if (-not $line) { continue }
    try {
        $sw = [System.Diagnostics.Stopwatch]::StartNew()
        $hwndVal = [Int64]$line
        $el = [System.Windows.Automation.AutomationElement]::FromHandle([IntPtr]::new($hwndVal))
        $wrect = $el.Current.BoundingRectangle
        $ww = [double]$wrect.Width
        $wh = [double]$wrect.Height
        if ([double]::IsInfinity($ww) -or [double]::IsNaN($ww) -or $ww -lt 40 -or $wh -lt 40) {
            [Console]::Out.WriteLine('{"ms":0,"lines":[]}')
            [Console]::Out.Flush()
            continue
        }
        $wx = [double]$wrect.X
        $wy = [double]$wrect.Y

        $stack = New-Object System.Collections.Stack
        $stack.Push($el)
        $lines = @()
        $seen = New-Object 'System.Collections.Generic.HashSet[string]'
        $visited = 0
        $maxNodes = 240
        $maxLines = 60

        while ($stack.Count -gt 0 -and $visited -lt $maxNodes -and $lines.Count -lt $maxLines -and $sw.ElapsedMilliseconds -lt 220) {
            $node = $stack.Pop()
            $visited++
            try {
                $cur = $node.Current
                if ($cur.IsPassword -or $cur.IsOffscreen) { continue }
                $r = $cur.BoundingRectangle
                $rw = [double]$r.Width; $rh = [double]$r.Height
                if (-not [double]::IsInfinity($rw) -and -not [double]::IsNaN($rw) -and $rw -gt 0 -and $rh -gt 0) {
                    $rx = [double]$r.X; $ry = [double]$r.Y
                    if (($rx + $rw) -le $wx -or $rx -ge ($wx + $ww) -or ($ry + $rh) -le $wy -or $ry -ge ($wy + $wh)) {
                        continue
                    }
                    $l = [int][Math]::Max(0, [Math]::Min(999, [Math]::Floor(($rx - $wx) * 1000.0 / $ww)))
                    $t = [int][Math]::Max(0, [Math]::Min(999, [Math]::Floor(($ry - $wy) * 1000.0 / $wh)))
                    $ri = [int][Math]::Max($l + 1, [Math]::Min(1000, [Math]::Ceiling(($rx + $rw - $wx) * 1000.0 / $ww)))
                    $b = [int][Math]::Max($t + 1, [Math]::Min(1000, [Math]::Ceiling(($ry + $rh - $wy) * 1000.0 / $wh)))
                    $box = @($l, $t, $ri, $b)
                } else {
                    $box = @(0, 0, 1000, 1000)
                }

                $pat = $null
                $extracted = $null
                if ($node.TryGetCurrentPattern($textPatId, [ref]$pat)) {
                    try {
                        $ranges = $pat.GetVisibleRanges()
                        if ($ranges -and $ranges.Length -gt 0) {
                            $parts = @()
                            foreach ($rng in $ranges) {
                                $chunk = $rng.GetText(1500)
                                if ($chunk) { $parts += $chunk }
                                if ($parts.Count -ge 12) { break }
                            }
                            $extracted = ($parts -join "`n")
                        }
                    } catch {}
                } elseif ($node.TryGetCurrentPattern($valPatId, [ref]$pat)) {
                    try {
                        if (-not $pat.Current.IsReadOnly -and $cur.ControlType.Id -eq 50004) {
                            # Skip generic editable boxes only if password-like; normal text is allowed.
                        }
                        $extracted = $pat.Current.Value
                    } catch {}
                } else {
                    $ct = $cur.ControlType.Id
                    # Text(50020), Document(50030), Edit(50004), Hyperlink(50005), ListItem(50007), DataItem(50029), TabItem(50019), Button(50000), HeaderItem(50035)
                    if ($ct -in 50020, 50030, 50004, 50005, 50007, 50029, 50019, 50000, 50035) {
                        $extracted = $cur.Name
                    }
                }

                if ($extracted) {
                    foreach ($seg in ($extracted -split "`r?`n")) {
                        $s = $seg.Trim()
                        if ($s.Length -ge 2 -and $s.Length -le 240) {
                            if ($seen.Add($s)) {
                                $lines += @{ text = $s; box = $box }
                                if ($lines.Count -ge $maxLines) { break }
                            }
                        }
                    }
                }

                # Push children in reverse order so top-down order is preserved on pop.
                $children = New-Object System.Collections.ArrayList
                $child = $walker.GetFirstChild($node)
                $cCount = 0
                while ($null -ne $child -and $cCount -lt 80) {
                    [void]$children.Add($child)
                    $child = $walker.GetNextSibling($child)
                    $cCount++
                }
                for ($i = $children.Count - 1; $i -ge 0; $i--) {
                    $stack.Push($children[$i])
                }
            } catch {}
        }
        $sw.Stop()
        $out = @{ ms = [int]$sw.ElapsedMilliseconds; visited = $visited; lines = $lines }
        [Console]::Out.WriteLine(($out | ConvertTo-Json -Compress -Depth 4))
    } catch {
        [Console]::Out.WriteLine('{"error":"UIA failed","lines":[]}')
    } finally {
        $el = $node = $stack = $lines = $seen = $out = $null
    }
    [Console]::Out.Flush()
}
"""


class UIAReaderWorker:
    """Persistent serialized Windows UI Automation reader with hard deadlines."""

    class _Pipe:
        def __init__(self) -> None:
            self.requests: queue.SimpleQueue[int | None] = queue.SimpleQueue()
            self.replies: queue.SimpleQueue[str | None] = queue.SimpleQueue()
            self.stopped = threading.Event()
            self.proc: subprocess.Popen[str] | None = None
            self.thread = threading.Thread(target=self._serve, name="win-uia-io", daemon=True)
            self.thread.start()

        def _serve(self) -> None:
            try:
                encoded = base64.b64encode(_PS_UIA_WORKER.encode("utf-16le")).decode("ascii")
                with subprocess.Popen(
                    ["powershell", "-NoProfile", "-EncodedCommand", encoded],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    text=True,
                    encoding="utf-8",
                    creationflags=_CREATE_NO_WINDOW,
                ) as proc:
                    self.proc = proc
                    try:
                        if self.stopped.is_set():
                            return
                        assert proc.stdout is not None and proc.stdin is not None
                        self.replies.put(proc.stdout.readline())
                        while not self.stopped.is_set():
                            hwnd = self.requests.get()
                            if hwnd is None or self.stopped.is_set():
                                break
                            proc.stdin.write(f"{int(hwnd)}\n")
                            proc.stdin.flush()
                            self.replies.put(proc.stdout.readline())
                    finally:
                        if proc.poll() is None:
                            proc.kill()
            except Exception as exc:
                logging.debug("UIA transport failed (%s)", type(exc).__name__)
                self.replies.put(None)

        def receive(self, timeout: float) -> dict[str, Any]:
            raw = self.replies.get(timeout=timeout)
            if not raw:
                raise EOFError
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise ValueError
            return data

        def close(self) -> None:
            self.stopped.set()
            self.requests.put(None)
            proc = self.proc
            if proc is not None and proc.poll() is None:
                try:
                    proc.kill()
                except OSError:
                    pass
            self.thread.join(timeout=0.25)

    def __init__(self, *, startup_timeout: float = 5.0, request_timeout: float = 0.45) -> None:
        self._lock = threading.Lock()
        self._pipe: UIAReaderWorker._Pipe | None = None
        self._startup_timeout = startup_timeout
        self._request_timeout = request_timeout
        self._failed_until = 0.0
        self._backoff = 2.0
        self._last_error = ""

    def _close_locked(self) -> None:
        pipe, self._pipe = self._pipe, None
        if pipe is not None:
            pipe.close()

    def close(self) -> None:
        with self._lock:
            self._close_locked()

    def _failure(self, message: str, delay: float | None = None) -> dict[str, Any]:
        self._close_locked()
        self._last_error = message
        self._failed_until = time.monotonic() + (delay or self._backoff)
        self._backoff = min(self._backoff * 2, 20.0)
        return {"lines": [], "ms": 0, "error": message}

    def read_window(self, hwnd: int) -> dict[str, Any]:
        if type(hwnd) is not int or hwnd <= 0:
            return {"lines": [], "ms": 0, "error": ""}
        with self._lock:
            if time.monotonic() < self._failed_until:
                return {"lines": [], "ms": 0, "error": self._last_error}
            phase = "啟動"
            try:
                if self._pipe is None:
                    self._pipe = self._Pipe()
                    ready = self._pipe.receive(self._startup_timeout)
                    if ready.get("ready") is not True:
                        return self._failure("UI Automation 不可用", delay=60.0)
                phase = "讀取"
                self._pipe.requests.put(hwnd)
                data = self._pipe.receive(self._request_timeout)
                if data.get("error") or not isinstance(data.get("lines"), list):
                    raise ValueError
                elapsed = int(data.get("ms") or 0)
            except queue.Empty:
                return self._failure(f"UI Automation {phase}逾時")
            except Exception as exc:
                logging.debug("UIA failure (%s)", type(exc).__name__)
                return self._failure(f"UI Automation {phase}失敗")
            self._last_error = ""
            self._backoff = 2.0
            return {"lines": data["lines"], "ms": elapsed, "error": ""}
