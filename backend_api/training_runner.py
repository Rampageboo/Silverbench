"""Single-process YOLO training runner with SSE streaming.

One training session at a time. stdout+stderr are buffered in memory so
reconnecting clients receive the full history without a file on disk.
"""
from __future__ import annotations

import asyncio
import itertools
import os
import shlex
import sys
from collections import deque
from dataclasses import dataclass, field
from typing import AsyncGenerator, Deque, Optional

# Cap the in-memory output buffer so a long training run (hours of per-batch
# logging) cannot grow memory without bound. Older lines are dropped; the total
# produced count is tracked separately so SSE clients stay correctly positioned.
_MAX_BUFFERED_LINES = 5000

# Run the pinned console entry point from the same environment as the backend.
# Isolated mode keeps current-directory files and PYTHONPATH out of its imports.
_ULTRALYTICS_CLI = '''\
import sys
try:
    from ultralytics.cfg import entrypoint
except ModuleNotFoundError as exc:
    if exc.name != "ultralytics":
        raise
    print("[error] Ultralytics is not installed in Silverbench's Python runtime.", file=sys.stderr)
    sys.exit(127)
sys.exit(entrypoint())
'''


def _split_command(command: str) -> list[str]:
    if os.name != "nt":
        return shlex.split(command)
    # Match Python's Windows subprocess argv encoding when the UI puts a
    # quoted value after "key=", such as data="C:/My Dataset/data.yaml".
    import ctypes
    from ctypes import wintypes

    parser = ctypes.windll.shell32.CommandLineToArgvW
    parser.argtypes = (wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_int))
    parser.restype = ctypes.POINTER(wintypes.LPWSTR)
    free = ctypes.windll.kernel32.LocalFree
    free.argtypes = (ctypes.c_void_p,)
    free.restype = ctypes.c_void_p
    count = ctypes.c_int()
    parsed = parser(command, ctypes.byref(count))
    if not parsed:
        raise ValueError("Windows could not parse the YOLO command.")
    try:
        return [parsed[i] for i in range(count.value)]
    finally:
        free(parsed)


@dataclass
class _State:
    running: bool = False
    stopped: bool = False
    exit_code: Optional[int] = None
    process: Optional[asyncio.subprocess.Process] = None
    lines: Deque[str] = field(default_factory=lambda: deque(maxlen=_MAX_BUFFERED_LINES))
    produced: int = 0
    command: str = ""
    error: str = ""

    def append_line(self, line: str) -> None:
        self.lines.append(line)
        self.produced += 1


_state = _State()


def get_status() -> dict:
    return {
        "running": _state.running,
        "stopped": _state.stopped,
        "exitCode": _state.exit_code,
        "lineCount": _state.produced,
        "command": _state.command,
        "error": _state.error,
    }


async def start(command: str) -> dict:
    global _state
    if _state.running:
        return {"ok": False, "reason": "already_running", "message": "A training process is already running."}

    stripped = command.strip()
    if not stripped:
        return {"ok": False, "reason": "empty", "message": "Command is empty."}

    try:
        args = _split_command(stripped)
    except ValueError as exc:
        return {"ok": False, "reason": "parse_error", "message": str(exc)}

    exe_name = args[0].lower()
    if exe_name not in {"yolo", "yolo.exe"}:
        return {
            "ok": False,
            "reason": "disallowed",
            "message": f"Only 'yolo' commands are allowed (got '{exe_name}').",
        }

    _state = _State(running=True, command=stripped)

    async def _run() -> None:
        try:
            proc = await asyncio.create_subprocess_exec(
                sys.executable,
                "-I",
                "-u",
                "-X",
                "utf8",
                "-c",
                _ULTRALYTICS_CLI,
                *args[1:],
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
            _state.process = proc
            assert proc.stdout is not None
            async for raw in proc.stdout:
                line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                _state.append_line(line)
            _state.exit_code = await proc.wait()
        except FileNotFoundError:
            _state.append_line(
                "[error] Silverbench's Python executable could not be found. "
                "Repair or reinstall the application's Python runtime."
            )
            _state.exit_code = 127
            _state.error = "python_executable_not_found"
        except Exception as exc:
            _state.append_line(f"[error] {exc}")
            _state.exit_code = -1
            _state.error = str(exc)
        finally:
            _state.running = False

    asyncio.ensure_future(_run())
    return {"ok": True, "message": "Training started."}


async def stop() -> dict:
    if not _state.running:
        return {"ok": False, "reason": "not_running", "message": "No training is running."}
    proc = _state.process
    if proc is None:
        return {"ok": False, "reason": "no_process"}
    try:
        proc.terminate()
        _state.stopped = True
        _state.append_line("[stopped by user]")
        return {"ok": True, "message": "Training terminated."}
    except Exception as exc:
        return {"ok": False, "reason": "error", "message": str(exc)}


async def stream_output() -> AsyncGenerator[str, None]:
    """SSE generator: replay the buffered history then follow live output.

    ``sent`` counts absolute line positions. Because the buffer is bounded, some
    early lines may have been evicted; when that happens we skip forward to the
    oldest line still retained instead of re-reading a shifted list by index.
    """
    # An active SSE session must not switch to a newer job.
    state = _state
    sent = 0
    while True:
        produced = state.produced
        buffered = len(state.lines)
        oldest_retained = produced - buffered  # absolute index of lines[0]
        if sent < oldest_retained:
            sent = oldest_retained
        if sent < produced:
            start = sent - oldest_retained
            for line in itertools.islice(list(state.lines), start, None):
                safe = line.replace("\r", "").replace("\n", " ")
                yield f"data: {safe}\n\n"
                sent += 1

        if not state.running and sent >= state.produced:
            code = state.exit_code if state.exit_code is not None else -1
            yield f"event: done\ndata: {code}\n\n"
            return

        await asyncio.sleep(0.1)
