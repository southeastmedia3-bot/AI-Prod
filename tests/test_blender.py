import sys
import threading
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from ai_production_pipeline_studio.integrations.blender import (
    BlenderConnectionError,
    BlenderTaskCancelled,
    _run_blender_process,
    inspect_blender,
    render_headphones_cg_campaign,
)


def test_inspect_blender_extracts_version(tmp_path: Path) -> None:
    executable = tmp_path / "blender.exe"
    executable.touch()
    completed = type(
        "Completed",
        (),
        {"returncode": 0, "stdout": "Blender 5.2.0\n", "stderr": ""},
    )()

    with patch(
        "ai_production_pipeline_studio.integrations.blender.subprocess.run",
        return_value=completed,
    ):
        result = inspect_blender(executable)

    assert result.version == "5.2.0"
    assert result.executable == executable.resolve()


def test_inspect_blender_surfaces_invalid_version(tmp_path: Path) -> None:
    executable = tmp_path / "blender.exe"
    executable.touch()
    completed = type(
        "Completed",
        (),
        {"returncode": 0, "stdout": "not Blender", "stderr": ""},
    )()

    with (
        patch(
            "ai_production_pipeline_studio.integrations.blender.subprocess.run",
            return_value=completed,
        ),
        pytest.raises(BlenderConnectionError, match="recognizable version"),
    ):
        inspect_blender(executable)


def test_render_campaign_invokes_bundled_script_and_writes_video(tmp_path, monkeypatch) -> None:
    executable = tmp_path / "blender.exe"
    ffmpeg = tmp_path / "ffmpeg.exe"
    output = tmp_path / "campaign.mp4"
    executable.touch()
    ffmpeg.touch()
    captured = {}

    reported_frames = []
    reported_status = []

    def fake_run(command, timeout_seconds, cancel_event, *, on_output=None):
        captured["command"] = command
        captured["timeout_seconds"] = timeout_seconds
        captured["cancel_event"] = cancel_event
        if on_output is not None:
            on_output("Saved: 'frame_0001.png'\n")
            on_output("Saved: 'frame_0002.png'\n")
            on_output("BLENDER_CG_ENCODING_STARTED\n")
            on_output("BLENDER_CG_ENCODING_COMPLETED\n")
        output.write_bytes(b"mp4")
        return "campaign render complete"

    monkeypatch.setattr(
        "ai_production_pipeline_studio.integrations.blender._run_blender_process",
        fake_run,
    )
    result = render_headphones_cg_campaign(
        executable,
        output,
        ffmpeg,
        timeout_seconds=3600,
        on_progress=reported_frames.append,
        on_status=reported_status.append,
    )

    command = captured["command"]
    assert command[:3] == [str(executable), "--background", "--python"]
    assert command[3].endswith("scripts\\render_headphones_cg_campaign.py")
    assert command[command.index("--frames") + 1] == "900"
    assert command[command.index("--width") + 1] == "1920"
    assert command[command.index("--height") + 1] == "1080"
    assert result.artifact == output.resolve()
    assert result.log == "campaign render complete"
    assert captured["timeout_seconds"] == 3600
    assert reported_frames == [1, 2]
    assert reported_status == ["encoding", "encoded"]


def test_blender_process_streams_output_lines() -> None:
    output_lines = []
    result = _run_blender_process(
        [
            sys.executable,
            "-c",
            "print('frame_0001.png'); print('frame_0002.png')",
        ],
        5,
        None,
        on_output=output_lines.append,
    )

    assert "frame_0001.png" in result
    assert "frame_0002.png" in result
    assert any("frame_0001.png" in line for line in output_lines)
    assert any("frame_0002.png" in line for line in output_lines)


def test_blender_process_terminates_when_cancelled() -> None:
    cancel_event = threading.Event()
    threading.Timer(0.2, cancel_event.set).start()
    started = time.monotonic()

    with pytest.raises(BlenderTaskCancelled, match="cancelled"):
        _run_blender_process(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            10,
            cancel_event,
        )

    assert time.monotonic() - started < 5
