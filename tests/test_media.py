from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from ai_production_pipeline_studio.config import AppSettings
from ai_production_pipeline_studio.desktop import StudioWindow
from ai_production_pipeline_studio.media import (
    assemble_video_clips,
    build_ffmpeg_export_command,
    detect_media_tools,
    normalize_video_clip,
    validate_media_tool,
)


def _fake_popen(monkeypatch, ffmpeg: Path, fake_process: type) -> None:
    """Fake only this test's FFmpeg.

    subprocess is shared by the whole process, so a background tool check from an
    earlier UI test must still reach the real Popen instead of writing files.
    """
    real_popen = subprocess.Popen

    def popen(command, *args, **kwargs):
        if command[0] == str(ffmpeg):
            return fake_process(command, **kwargs)
        return real_popen(command, *args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", popen)


def test_detect_media_tools_uses_explicit_paths() -> None:
    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    if ffmpeg is None or ffprobe is None:
        pytest.skip("FFmpeg/FFprobe suite not found on PATH")

    detected_ffmpeg, detected_ffprobe = detect_media_tools(ffmpeg, ffprobe)

    assert detected_ffmpeg == Path(ffmpeg).resolve()
    assert detected_ffprobe == Path(ffprobe).resolve()


def test_build_ffmpeg_export_command_contains_expected_segments() -> None:
    command = build_ffmpeg_export_command(
        output_path="C:/tmp/result.mp4",
        frame_pattern="C:/tmp/frames/frame_%04d.png",
        frame_rate=24.0,
        codec="libx264",
        pixel_format="yuv420p",
        ffmpeg_executable="C:/ffmpeg/bin/ffmpeg.exe",
    )

    assert command[0].endswith("ffmpeg.exe")
    assert "-framerate" in command
    assert "24.0" in command
    assert "libx264" in command
    assert "C:/tmp/result.mp4" in command


def test_normalize_video_clip_pads_latent_frame_shortfall(tmp_path, monkeypatch) -> None:
    from ai_production_pipeline_studio import media

    source = tmp_path / "shot.mp4"
    source.write_bytes(b"generated-clip")
    ffmpeg = tmp_path / "ffmpeg.exe"
    ffmpeg.touch()
    monkeypatch.setattr(media, "find_media_executable", lambda *_args: ffmpeg)
    monkeypatch.setattr(
        media,
        "probe_media_file",
        lambda path, **_kwargs: {
            "path": str(path),
            "has_video": True,
            "has_audio": False,
            "frame_count": 149 if Path(path) == source else 150,
            "frame_rate": 30.0,
            "video_codec": "h264",
        },
    )
    commands = []

    class FakeProcess:
        returncode = 0

        def __init__(self, command, **_kwargs):
            commands.append(command)
            Path(command[-1]).write_bytes(b"normalized-clip")

        def communicate(self, timeout=None):
            del timeout
            return "", ""

    _fake_popen(monkeypatch, ffmpeg, FakeProcess)

    metadata = normalize_video_clip(
        source,
        expected_frame_count=150,
        frame_rate_numerator=30,
        frame_rate_denominator=1,
        ffmpeg_executable=ffmpeg,
        ffprobe_executable=tmp_path / "ffprobe.exe",
    )

    filter_graph = commands[0][commands[0].index("-vf") + 1]
    assert "tpad=stop_mode=clone:stop=1" in filter_graph
    assert "trim=end_frame=150" in filter_graph
    assert metadata["frame_count"] == 150
    assert metadata["frame_rate"] == 30.0
    assert metadata["path"] == str((tmp_path / "shot.validated.mp4").resolve())
    assert Path(metadata["path"]).read_bytes() == b"normalized-clip"


def test_normalize_video_clip_rejects_unexpected_frame_shortfall(tmp_path, monkeypatch) -> None:
    from ai_production_pipeline_studio import media

    source = tmp_path / "shot.mp4"
    source.write_bytes(b"generated-clip")
    monkeypatch.setattr(
        media,
        "probe_media_file",
        lambda *_args, **_kwargs: {
            "has_video": True,
            "frame_count": 146,
            "frame_rate": 30.0,
        },
    )

    with pytest.raises(ValueError, match="Only a shortfall of up to three"):
        normalize_video_clip(
            source,
            expected_frame_count=150,
            frame_rate_numerator=30,
            frame_rate_denominator=1,
        )


@pytest.mark.parametrize(
    ("output_frames", "expect_success"),
    [(300, True), (299, False)],
)
def test_assemble_video_clips_builds_and_validates_exact_delivery(
    tmp_path,
    monkeypatch,
    output_frames,
    expect_success,
) -> None:
    from ai_production_pipeline_studio import media

    clip_a = tmp_path / "shot_a.mp4"
    clip_b = tmp_path / "shot_b.mp4"
    clip_a.write_bytes(b"clip-a")
    clip_b.write_bytes(b"clip-b")
    ffmpeg = tmp_path / "ffmpeg.exe"
    ffmpeg.touch()
    monkeypatch.setattr(
        media,
        "find_media_executable",
        lambda _name, _configured=None: ffmpeg,
    )

    def fake_probe(path, *, ffprobe_executable=None):
        del ffprobe_executable
        path = Path(path)
        if path in {clip_a, clip_b}:
            return {
                "has_video": True,
                "frame_count": 150,
                "frame_rate": 30.0,
            }
        return {
            "path": str(path),
            "file_size": 1024,
            "has_video": True,
            "has_audio": False,
            "frame_count": output_frames,
            "frame_rate": 30.0,
            "width": 1920,
            "height": 1080,
            "video_codec": "h264",
        }

    monkeypatch.setattr(media, "probe_media_file", fake_probe)
    commands = []

    class FakeProcess:
        returncode = 0

        def __init__(self, command, **_kwargs):
            commands.append(command)
            if command[-1].endswith(".mp4"):
                Path(command[-1]).write_bytes(b"encoded-video")

        def communicate(self, timeout=None):
            del timeout
            return "", ""

    _fake_popen(monkeypatch, ffmpeg, FakeProcess)
    monkeypatch.setattr(
        media.subprocess,
        "run",
        lambda *_args, **_kwargs: SimpleNamespace(returncode=0, stderr=""),
    )
    destination = tmp_path / "final.mp4"
    if expect_success:
        metadata = assemble_video_clips(
            [(clip_a, 150), (clip_b, 150)],
            output_path=destination,
            width=1920,
            height=1080,
            frame_rate_numerator=30,
            frame_rate_denominator=1,
            total_frames=300,
            ffmpeg_executable=ffmpeg,
            ffprobe_executable=tmp_path / "ffprobe.exe",
        )
        assert metadata["frame_count"] == 300
        assert metadata["path"] == str(destination.resolve())
        assert destination.read_bytes() == b"encoded-video"
        assert "concat=n=2:v=1:a=0[outv]" in commands[0][commands[0].index("-filter_complex") + 1]
        assert commands[0][commands[0].index("-frames:v") + 1] == "300"
        assert "-an" in commands[0]
    else:
        with pytest.raises(ValueError, match="failed delivery validation"):
            assemble_video_clips(
                [(clip_a, 150), (clip_b, 150)],
                output_path=destination,
                width=1920,
                height=1080,
                frame_rate_numerator=30,
                frame_rate_denominator=1,
                total_frames=300,
                ffmpeg_executable=ffmpeg,
                ffprobe_executable=tmp_path / "ffprobe.exe",
            )
        assert not destination.exists()
        assert not list(tmp_path.glob(".*.tmp.mp4"))


def test_assemble_video_clips_mixes_and_validates_optional_soundtrack(
    tmp_path,
    monkeypatch,
) -> None:
    from ai_production_pipeline_studio import media

    clip = tmp_path / "shot.mp4"
    soundtrack = tmp_path / "music.wav"
    clip.write_bytes(b"video")
    soundtrack.write_bytes(b"audio")
    ffmpeg = tmp_path / "ffmpeg.exe"
    ffmpeg.touch()
    monkeypatch.setattr(media, "find_media_executable", lambda *_args: ffmpeg)

    def fake_probe(path, *, ffprobe_executable=None):
        del ffprobe_executable
        path = Path(path)
        if path == clip:
            return {"has_video": True, "frame_count": 300, "frame_rate": 30.0}
        if path == soundtrack:
            return {"has_audio": True}
        return {
            "path": str(path),
            "file_size": 1024,
            "has_video": True,
            "has_audio": True,
            "frame_count": 300,
            "frame_rate": 30.0,
            "width": 1920,
            "height": 1080,
            "video_codec": "h264",
            "audio_codec": "aac",
            "audio_streams": [{"duration": "10.000000"}],
        }

    monkeypatch.setattr(media, "probe_media_file", fake_probe)
    commands = []

    class FakeProcess:
        returncode = 0

        def __init__(self, command, **_kwargs):
            commands.append(command)
            Path(command[-1]).write_bytes(b"video with audio")

        def communicate(self, timeout=None):
            del timeout
            return "", ""

    _fake_popen(monkeypatch, ffmpeg, FakeProcess)
    monkeypatch.setattr(
        media.subprocess,
        "run",
        lambda *_args, **_kwargs: SimpleNamespace(returncode=0, stderr=""),
    )
    destination = tmp_path / "soundtracked.mp4"

    metadata = media.assemble_video_clips(
        [(clip, 300)],
        output_path=destination,
        width=1920,
        height=1080,
        frame_rate_numerator=30,
        frame_rate_denominator=1,
        total_frames=300,
        ffmpeg_executable=ffmpeg,
        soundtrack_path=soundtrack,
    )

    command = commands[0]
    filter_graph = command[command.index("-filter_complex") + 1]
    assert metadata["has_audio"] is True
    assert command[command.index("-stream_loop") + 1] == "-1"
    assert command[command.index("-stream_loop") + 2] == "-i"
    assert str(soundtrack.resolve()) in command
    assert "[1:a:0]atrim=duration=10.000000000" in filter_graph
    assert "afade=t=out:st=8.000000000:d=2.000000000[outa]" in filter_graph
    assert command[command.index("-map", command.index("[outv]")) + 1] == "[outa]"
    assert command[command.index("-c:a") + 1] == "aac"
    assert "-an" not in command
    assert destination.read_bytes() == b"video with audio"


def test_media_tool_validation_skips_if_ffmpeg_available() -> None:
    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    if ffmpeg is None and ffprobe is None:
        pytest.skip("FFmpeg/FFprobe not installed in this environment")

    ffmpeg_status = validate_media_tool("ffmpeg", ffmpeg)
    ffprobe_status = validate_media_tool("ffprobe", ffprobe)
    assert ffmpeg_status["connected"] is True
    assert ffprobe_status["connected"] is True


def test_import_image_ui_action_persists_verified_asset(tmp_path) -> None:
    application = QApplication.instance() or QApplication([])
    image_path = tmp_path / "source.png"
    image = QImage(3, 2, QImage.Format.Format_RGB32)
    image.fill(0xFF336699)
    assert image.save(str(image_path))

    window = StudioWindow(AppSettings(data_dir=tmp_path / "studio"), start_services=False)
    with patch(
        "ai_production_pipeline_studio.desktop.QFileDialog.getOpenFileName",
        return_value=(str(image_path), "Images"),
    ):
        window.import_image_action.trigger()
    assert window.thread_pool.waitForDone(5000)
    application.processEvents()

    assets = window.store.list_media_assets()
    assert len(assets) == 1
    assert assets[0]["path"] == str(image_path.resolve())
    assert assets[0]["width"] == 3
    assert assets[0]["height"] == 2
    assert assets[0]["status"] == "verified"
    assert window.media_bin.topLevelItemCount() == 1
    window.close()


def test_open_media_ui_action(tmp_path) -> None:
    application = QApplication.instance() or QApplication([])
    image_path = tmp_path / "source.png"
    image = QImage(2, 2, QImage.Format.Format_RGB32)
    image.fill(0xFF112233)
    assert image.save(str(image_path))

    window = StudioWindow(AppSettings(data_dir=tmp_path / "studio"), start_services=False)
    window.store.add_media_asset(
        path=image_path,
        media_type="image",
        file_size=image_path.stat().st_size,
        width=2,
        height=2,
        sha256="test-digest",
    )
    window.refresh_media_bin()
    item = window.media_bin.topLevelItem(0)
    assert item is not None
    window.media_bin.setCurrentItem(item)
    with patch(
        "ai_production_pipeline_studio.desktop.QDesktopServices.openUrl",
        return_value=True,
    ) as open_url:
        window.media_bin.itemDoubleClicked.emit(item, 0)

    open_url.assert_called_once()
    assert window.action_registry.last_outcome is not None
    assert window.action_registry.last_outcome["action_id"] == "media.open_selected"
    assert window.action_registry.last_outcome["status"] == "completed"
    application.processEvents()
    window.close()
