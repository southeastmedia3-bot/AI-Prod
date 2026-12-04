"""Director subtitles: editor lines, SubRip files, timing rules and drawing."""

import os
import shutil
import subprocess
from fractions import Fraction
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from ai_production_pipeline_studio.director import (
    EndCard,
    ProductionPlan,
    SubtitleCue,
    TitleCue,
    build_production_plan,
)
from ai_production_pipeline_studio.media import assemble_video_clips
from ai_production_pipeline_studio.subtitles import (
    format_srt,
    format_subtitle_lines,
    parse_srt,
    parse_subtitle_lines,
)
from ai_production_pipeline_studio.titles_ui import TitlesDialog

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="FFmpeg is required")
RATE = Fraction(24)
SRT = (
    "\ufeff1\r\n00:00:00,000 --> 00:00:01,500 X1:10 X2:20\r\n<i>Quiet,</i>\r\n"
    "all day.\r\n\r\n2\r\n00:00:01.500 --> 00:00:03.000\r\n{\\an8}- Really? (yes)\r\n"
)


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _cue(start: int, end: int, text: str = "Hello") -> SubtitleCue:
    return SubtitleCue(start_frame=start, end_frame=end, text=text)


def test_srt_text_is_read_without_styling_and_written_back() -> None:
    cues = parse_srt(SRT, RATE)

    assert cues == [_cue(0, 36, "Quiet, all day."), _cue(36, 72, "- Really? (yes)")]
    assert parse_srt(format_srt(cues, RATE), RATE) == cues
    assert parse_subtitle_lines(format_subtitle_lines(cues, RATE), RATE) == cues


def test_ntsc_subtitles_survive_a_round_trip() -> None:
    rate = Fraction(30000, 1001)
    cues = [_cue(frame, frame + 1) for frame in (0, 1, 29, 1799, 107892)]

    assert parse_srt(format_srt(cues, rate), rate) == cues
    assert parse_subtitle_lines(format_subtitle_lines(cues, rate), rate) == cues


def test_a_cue_shorter_than_a_frame_stays_visible() -> None:
    assert parse_srt("00:00:01,000 --> 00:00:01,010\nHi\n", RATE) == [_cue(24, 25, "Hi")]


@pytest.mark.parametrize(
    "content",
    ["", "just some notes", "1\n00:00:02,000 --> 00:00:01,000\nBackwards\n"],
)
def test_unusable_srt_content_is_rejected(content) -> None:
    with pytest.raises(ValueError):
        parse_srt(content, RATE)


def _plan(**updates) -> ProductionPlan:
    plan = build_production_plan(brief="Hero (0-2s).\nHinge (2-4s).", duration_seconds=4)
    return ProductionPlan.model_validate(plan.model_copy(update=updates).model_dump())


def test_subtitles_must_fit_and_not_collide() -> None:
    title = TitleCue(start_frame=0, end_frame=48, text="Aero")
    with pytest.raises(ValueError, match="ends after the video"):
        _plan(subtitles=[_cue(0, 97)])
    with pytest.raises(ValueError, match="overlap"):
        _plan(subtitles=[_cue(10, 30, "B"), _cue(0, 11, "A")])
    with pytest.raises(ValueError, match="on screen together"):
        _plan(subtitles=[_cue(40, 60)], titles=[title])
    # No collision when the title moves, or when subtitles are not drawn.
    _plan(subtitles=[_cue(40, 60)], titles=[title.model_copy(update={"position": "top"})])
    _plan(subtitles=[_cue(40, 60)], titles=[title], burn_in_subtitles=False)


def _ffmpeg(*arguments: str) -> bytes:
    return subprocess.run(
        ["ffmpeg", "-v", "error", "-y", *arguments], check=True, capture_output=True
    ).stdout


def _bright_pixels(video: Path, frame: int) -> int:
    """Count white pixels in the bottom quarter of one frame."""
    data = _ffmpeg(
        "-i", str(video), "-vf", f"select=eq(n\\,{frame}),crop=iw:ih/4:0:ih*3/4,format=gray",
        "-frames:v", "1", "-f", "rawvideo", "-",
    )
    return sum(value > 220 for value in data)


def _assemble(folder: Path, frames: int, **options) -> Path:
    clip = folder / "clip.mp4"
    _ffmpeg(
        "-f", "lavfi", "-i", "color=c=gray:s=640x360:r=24", "-frames:v", str(frames),
        "-c:v", "libx264", "-pix_fmt", "yuv420p", str(clip),
    )
    final = folder / "final.mp4"
    assemble_video_clips(
        [(clip, frames)], output_path=final, width=640, height=360,
        frame_rate_numerator=24, frame_rate_denominator=1, total_frames=frames, **options,
    )
    return final


@needs_ffmpeg
def test_subtitles_are_drawn_on_exact_frames_and_over_the_end_card(tmp_path) -> None:
    final = _assemble(
        tmp_path,
        96,
        subtitles=[_cue(12, 24, "First line"), _cue(72, 96, "Over the card")],
        end_card=EndCard(headline="Aero", duration_frames=36),
    )

    assert [_bright_pixels(final, frame) > 50 for frame in (11, 12, 23, 24, 71, 72, 95)] == [
        False, True, True, False, False, True, True,
    ]


@needs_ffmpeg
def test_hundreds_of_subtitles_do_not_overflow_the_command_line(tmp_path) -> None:
    cues = [_cue(index, index + 1, f"Subtitle number {index} of many") for index in range(200)]

    final = _assemble(tmp_path, 200, subtitles=cues)

    assert _bright_pixels(final, 199) > 50
    assert sorted(path.name for path in tmp_path.iterdir()) == ["clip.mp4", "final.mp4"]


def test_importing_an_srt_file_fills_the_box(app, tmp_path, monkeypatch) -> None:
    source = tmp_path / "words.srt"
    source.write_bytes(SRT.encode("utf-8"))
    warnings: list[str] = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _p, _t, text, *_a: warnings.append(text))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_a, **_k: (str(source), ""))
    dialog = TitlesDialog(_plan())

    dialog._import_srt()

    assert dialog.read_values()["subtitles"] == parse_srt(SRT, RATE)
    source.write_bytes("1\n00:00:00,000 --> 00:00:01,000\nCaf\u00e9\n".encode("cp1252"))
    dialog._import_srt()
    assert warnings == ["Save the file as UTF-8."]
    assert dialog.read_values()["subtitles"] == parse_srt(SRT, RATE)  # Unchanged.
