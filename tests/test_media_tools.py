"""Real-world FFmpeg/FFprobe integration tests for media tooling.

These tests exercise the actual FFmpeg binaries installed on this machine --
no mocks or fake executables. Tests that require a working FFmpeg suite are
skipped when it is not available; configuration-error tests run everywhere
because explicit paths are authoritative by design: a configured path that
does not exist always reports "not found".
"""

from __future__ import annotationsimport shutilimport subprocessfrom pathlib import Pathimport pytestfrom ai_production_pipeline_studio.media import (    assemble_video_clips,    probe_media_file,    validate_media_tool,)def _ffmpeg() -> str | None:
    return shutil.which("ffmpeg")


def _ffprobe() -> str | None:
    return shutil.which("ffprobe")


requires_suite = pytest.mark.skipif(
    _ffmpeg() is None or _ffprobe() is None,
    reason="FFmpeg/FFprobe suite not found on PATH",
)


def test_validate_media_tool_reports_missing_paths(tmp_path) -> None:
    missing = tmp_path / "ffmpeg.exe"

    status = validate_media_tool("ffmpeg", missing)

    assert status["connected"] is False
    assert status["status"] == "not_found"
    assert str(missing) in (status["error"] or "")


@requires_suite
def test_validate_media_tool_reports_connected_when_probe_succeeds() -> None:
    status = validate_media_tool("ffmpeg", _ffmpeg())

    assert status["connected"] is True
    assert status["status"] == "connected"
    assert (status["version"] or "").startswith("ffmpeg version")


def test_probe_media_file_raises_when_ffprobe_missing(tmp_path) -> None:
    media = tmp_path / "sample.mp4"
    media.write_bytes(b"fake mp4")

    with pytest.raises(FileNotFoundError, match="FFprobe"):
        probe_media_file(media, ffprobe_executable=tmp_path / "ffprobe.exe")


@requires_suite
def test_probe_media_file_parses_streams_and_format(tmp_path: Path) -> None:
    ffmpeg = _ffmpeg()
    assert ffmpeg is not None
    media = tmp_path / "sample.mp4"
    subprocess.run(
        [
            ffmpeg,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc=duration=2:size=320x240:rate=25",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=2",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(media),
        ],
        check=True,
        capture_output=True,
        text=True,
    )

    metadata = probe_media_file(media)  # resolves the real ffprobe from PATH

    assert metadata["has_video"] is True
    assert metadata["has_audio"] is True
    assert metadata["width"] == 320
    assert metadata["height"] == 240
    assert metadata["frame_rate"] == pytest.approx(25.0)
    assert metadata["video_codec"] == "h264"
    assert metadata["audio_codec"] == "aac"
    assert float(metadata["format"]["duration"]) == pytest.approx(2.0, abs=0.25)
    assert (metadata["frame_count"] or 0) >= 40


@requires_suite
def test_probe_media_file_raises_on_nonzero_exit(tmp_path: Path) -> None:
    media = tmp_path / "sample.mp4"
    media.write_bytes(b"this is not a real video container")

    with pytest.raises(RuntimeError, match="FFprobe could not inspect"):
        probe_media_file(media)


@requires_suite
def test_assemble_video_clips_loops_and_fades_real_soundtrack(tmp_path: Path) -> None:
    ffmpeg = _ffmpeg()
    ffprobe = _ffprobe()
    assert ffmpeg is not None
    assert ffprobe is not None
    clips: list[tuple[Path, int]] = []
    for index, color in enumerate(("blue", "red")):
        clip = tmp_path / f"clip-{index}.mp4"
        subprocess.run(
            [
                ffmpeg,
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                f"color=c={color}:s=160x90:r=30:d=1",
                "-frames:v",
                "30",
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                str(clip),
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        clips.append((clip, 30))

    soundtrack = tmp_path / "short-soundtrack.wav"
    subprocess.run(
        [
            ffmpeg,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=0.5",
            "-c:a",
            "pcm_s16le",
            str(soundtrack),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    output = tmp_path / "soundtracked.mp4"

    metadata = assemble_video_clips(
        clips,
        output_path=output,
        width=160,
        height=90,
        frame_rate_numerator=30,
        frame_rate_denominator=1,
        total_frames=60,
        ffmpeg_executable=ffmpeg,
        ffprobe_executable=ffprobe,
        soundtrack_path=soundtrack,
        timeout_seconds=60,
    )

    assert metadata["frame_count"] == 60
    assert metadata["width"] == 160
    assert metadata["height"] == 90
    assert metadata["frame_rate"] == pytest.approx(30.0)
    assert metadata["has_audio"] is True
    assert metadata["audio_codec"] == "aac"
    assert float(metadata["format"]["duration"]) == pytest.approx(2.0, abs=0.1)
