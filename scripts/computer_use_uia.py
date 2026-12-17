"""A session-owned Windows UI Automation worker with line-delimited JSON."""
import json
import os
import queue
import subprocess
import threading
import time
from pathlib import Path

from computer_use_batch import BatchStopped
from winjob import ProcessJob


def windows_powershell():
    return str(Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe")


class UiaWorker:
    def __init__(self):
        self.job = None
        self.lines = None
        self.reader = None
        self.lock = threading.Lock()

    def _start(self):
        path = Path(__file__).with_name("windows_uia.ps1")
        job = ProcessJob([windows_powershell(), "-NoProfile", "-NonInteractive", "-Mta", "-File", str(path)],
                         cwd=None, env=None, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
        lines = queue.Queue()

        def read():
            try:
                for line in job.proc.stdout:
                    lines.put(line)
            finally:
                lines.put(None)

        self.job, self.lines = job, lines
        self.reader = threading.Thread(target=read, daemon=True)
        self.reader.start()

    def request(self, request, stop, on_pointer, on_dispatch=None):
        payload = json.dumps(request, ensure_ascii=True, separators=(",", ":")).encode("ascii") + b"\n"
        with self.lock:
            if stop.is_set():
                raise BatchStopped()
            if self.job is None:
                self._start()
            job, lines = self.job, self.lines

        def write():
            try:
                job.proc.stdin.write(payload)
                job.proc.stdin.flush()
            except (OSError, ValueError):
                lines.put(None)

        writer = threading.Thread(target=write, daemon=True)
        if on_dispatch is not None:
            on_dispatch()
        writer.start()
        deadline = time.monotonic() + request.get("timeoutMs", 9000) / 1000 + 3
        try:
            while True:
                try:
                    line = lines.get(timeout=max(0, deadline - time.monotonic()))
                except queue.Empty:
                    raise TimeoutError("UI Automation 响应超时") from None
                if stop.is_set():
                    raise BatchStopped()
                if line is None:
                    raise ConnectionError("Windows UI Automation 辅助程序没有返回结果")
                result = json.loads(line)
                if set(result) == {"pointer"}:
                    on_pointer(tuple(result["pointer"]))
                    continue
                break
        except BaseException:
            self.close()
            raise
        finally:
            writer.join(1)
        if result.get("error"):
            if on_dispatch is not None and result.get("dispatchStarted") is False:
                on_dispatch(False)
            raise OSError(result["error"])
        return result

    def interrupt(self):
        with self.lock:
            if self.job is not None:
                self.job.terminate(0)

    def close(self):
        with self.lock:
            job, self.job = self.job, None
            reader, self.reader = self.reader, None
        if job is not None:
            job.close()
            reader.join(1)
            job.proc.stdin.close()
            job.proc.stdout.close()
