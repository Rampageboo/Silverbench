from __future__ import annotations

import asyncio
import os
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient

from backend_api import training_runner as runner
from backend_api.multimodal_main import app


@pytest.fixture(autouse=True)
def reset_runner(monkeypatch):
    monkeypatch.setattr(runner, "_state", runner._State())


def test_training_http_endpoint_uses_backend_python_and_streams_output(monkeypatch):
    seen = []

    class FakeProcess:
        def __init__(self):
            self.stdout = asyncio.StreamReader()
            self.stdout.feed_data("✓ training output\r\n".encode())
            self.stdout.feed_eof()

        async def wait(self):
            return 0

    async def fake_spawn(*args, **kwargs):
        seen.append((args, kwargs))
        return FakeProcess()

    monkeypatch.setattr(runner.asyncio, "create_subprocess_exec", fake_spawn)

    # This is the text produced by Train Prep for paths with spaces.
    command = 'yolo detect train data="C:/My Dataset/data.yaml" name="two words"'
    with TestClient(app) as client:
        assert client.post("/api/train/start", json={"command": command}).json()["ok"]
        stream = client.get("/api/train/stream")
        assert stream.status_code == 200
        assert "data: ✓ training output\n\n" in stream.text
        assert "event: done\ndata: 0\n\n" in stream.text
        status = client.get("/api/train/status").json()
        assert status["command"] == command
        assert status["exitCode"] == 0

    args, kwargs = seen[0]
    assert args == (
        sys.executable, "-I", "-u", "-X", "utf8", "-c", runner._ULTRALYTICS_CLI,
        "detect", "train", "data=C:/My Dataset/data.yaml", "name=two words",
    )
    assert kwargs["stderr"] == asyncio.subprocess.STDOUT


def test_training_rejects_a_path_as_its_command():
    with TestClient(app) as client:
        for command in ("other detect train", "/path/to/yolo detect train", "yolo.bat train"):
            response = client.post("/api/train/start", json={"command": command}).json()
            assert response["ok"] is False
            assert response["reason"] == "disallowed"


def test_training_reports_missing_backend_interpreter(monkeypatch):
    async def missing(*args, **kwargs):
        raise FileNotFoundError

    monkeypatch.setattr(runner.asyncio, "create_subprocess_exec", missing)
    with TestClient(app) as client:
        assert client.post("/api/train/start", json={"command": "yolo export"}).json()["ok"]
        assert "event: done\ndata: 127" in client.get("/api/train/stream").text
        status = client.get("/api/train/status").json()
        assert status["error"] == "python_executable_not_found"
        assert status["running"] is False


def test_training_cli_ignores_working_directory_and_pythonpath(tmp_path):
    # Substitute a fake local package that must never be imported. -S ensures
    # this test exercises missing dependencies even on a full dev installation.
    fake_package = tmp_path / "ultralytics"
    fake_package.mkdir()
    (fake_package / "__init__.py").write_text("raise AssertionError('shadow import')\n")
    result = subprocess.run(
        [sys.executable, "-I", "-S", "-u", "-X", "utf8", "-c", runner._ULTRALYTICS_CLI, "export"],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(tmp_path)},
        text=True,
        capture_output=True,
        timeout=10,
    )
    assert result.returncode == 127
    assert "Ultralytics is not installed in Silverbench's Python runtime." in result.stderr
    assert "shadow import" not in result.stderr


@pytest.mark.skipif(os.name != "nt", reason="Windows argv fidelity")
def test_windows_training_parses_escaped_quotes_and_backslashes():
    expected = ["yolo.exe", "project=C:\\My Projects\\", 'name=one "quoted" label', "workers=0"]
    assert runner._split_command(subprocess.list2cmdline(expected)) == expected




def test_sse_stream_does_not_replay_a_newer_training_run(monkeypatch):
    async def exercise():
        previous = runner._State(running=True)
        previous.append_line("old output")
        monkeypatch.setattr(runner, "_state", previous)
        stream = runner.stream_output()
        assert await anext(stream) == "data: old output\n\n"

        previous.exit_code = 0
        previous.running = False
        newer = runner._State(running=True)
        newer.append_line("new output")
        monkeypatch.setattr(runner, "_state", newer)

        assert await asyncio.wait_for(anext(stream), timeout=1) == "event: done\ndata: 0\n\n"
        with pytest.raises(StopAsyncIteration):
            await anext(stream)

    asyncio.run(exercise())
