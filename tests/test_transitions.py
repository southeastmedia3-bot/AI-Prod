"""Shot transitions, opening and closing fades, and the end card logo."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

from ai_production_pipeline_studio.director import EndCard, ProductionPlan, build_production_plan
from ai_production_pipeline_studio.media import assemble_video_clips, probe_media_file
from ai_production_pipeline_studio.titles_ui import TitlesDialog

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="FFmpeg is required")


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _ffmpeg(*arguments: str) -> bytes:
    return subprocess.run(
        ["ffmpeg", "-v", "error", "-y", *arguments], check=True, capture_output=True
    ).stdout


def _clip(path: Path, colour: str, rate: str = "24", frames: int = 48) -> tuple[Path, int]:
    _ffmpeg(
        "-f", "lavfi", "-i", f"color=c={colour}:s=320x180:r={rate}",
        "-frames:v", str(frames), "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path),
    )
    return path, frames


def _levels(video: Path) -> list[int]:
    """Brightness at the centre of every frame."""
    data = _ffmpeg(
        "-i", str(video), "-vf", "crop=2:2:iw/2:ih/2,scale=1:1,format=gray",
        "-f", "rawvideo", "-",
    )
    return list(data)


def _assemble(tmp_path: Path, clips, numerator: int = 24, denominator: int = 1, **options):
    final = tmp_path / "final.mp4"
    assemble_video_clips(
        clips,
        output_path=final,
        width=320,
        height=180,
        frame_rate_numerator=numerator,
        frame_rate_denominator=denominator,
        total_frames=sum(count for _, count in clips),
        **options,
    )
    return final


def _three_clips(tmp_path: Path, rate: str = "24", frames: int = 48):
    return [
        _clip(tmp_path / f"{index}.mp4", colour, rate, frames)
        for index, colour in enumerate(("black", "white", "black"))
    ]


@needs_ffmpeg
@pytest.mark.parametrize(
    ("rate", "numerator", "denominator", "frames"),
    [("24", 24, 1, 48), ("24000/1001", 24000, 1001, 49), ("30000/1001", 30000, 1001, 31)],
)
def test_crossfade_keeps_the_timeline_and_starts_each_dissolve_on_its_shot(
    tmp_path, rate, numerator, denominator, frames
) -> None:
    clips = _three_clips(tmp_path, rate, frames)

    levels = _levels(
        _assemble(tmp_path, clips, numerator, denominator, transition="crossfade",
                  transition_frames=12)
    )

    assert len(levels) == frames * 3
    assert max(levels[:frames]) < 25  # The first shot is untouched.
    assert 60 < levels[frames + 6] < 200  # Halfway through the first dissolve.
    assert min(levels[frames + 13 : frames * 2]) > 225
    assert 60 < levels[frames * 2 + 6] < 200
    assert max(levels[frames * 2 + 13 :]) < 25


@needs_ffmpeg
def test_fade_through_black_darkens_both_sides_of_a_cut(tmp_path) -> None:
    clips = [_clip(tmp_path / "a.mp4", "white"), _clip(tmp_path / "b.mp4", "white")]

    levels = _levels(_assemble(tmp_path, clips, transition="fade_black", transition_frames=12))

    assert len(levels) == 96
    assert levels[0] > 225 and levels[-1] > 225  # Only the cut between shots fades.
    assert levels[48] < 25
    assert levels[47] < 80
    assert levels[41] > 225 and levels[55] > 225


@needs_ffmpeg
@pytest.mark.parametrize("transition", ["cut", "crossfade"])
def test_opening_and_closing_fades_end_on_black(tmp_path, transition) -> None:
    clips = [_clip(tmp_path / "a.mp4", "white"), _clip(tmp_path / "b.mp4", "white")]

    levels = _levels(
        _assemble(tmp_path, clips, transition=transition, transition_frames=12,
                  fade_in_and_out=True)
    )

    assert len(levels) == 96
    assert levels[0] < 25 and levels[-1] < 25
    assert min(levels[13:83]) > 225


@needs_ffmpeg
def test_end_card_logo_is_drawn_with_a_soundtrack_titles_and_fades(tmp_path) -> None:
    folder = tmp_path / "brand's files"
    folder.mkdir()
    logo = folder / "logo, final.png"
    _ffmpeg("-f", "lavfi", "-i", "color=c=red:s=200x100", "-frames:v", "1", str(logo))
    music = folder / "music.wav"
    _ffmpeg("-f", "lavfi", "-i", "sine=duration=1", str(music))
    clips = [_clip(folder / "a.mp4", "black"), _clip(folder / "b.mp4", "black")]

    final = _assemble(
        folder,
        clips,
        soundtrack_path=music,
        transition="crossfade",
        transition_frames=8,
        fade_in_and_out=True,
        end_card=EndCard(headline="Aero", duration_frames=48, logo_path=str(logo)),
    )

    def red_pixels(frame: int) -> int:
        rgb = _ffmpeg(
            "-i", str(final), "-vf", f"select=eq(n\\,{frame}),format=rgb24",
            "-frames:v", "1", "-f", "rawvideo", "-",
        )
        return sum(
            rgb[i] > 150 and rgb[i + 1] < 90 and rgb[i + 2] < 90 for i in range(0, len(rgb), 3)
        )

    assert red_pixels(40) == 0  # Before the card.
    assert red_pixels(70) > 1000
    assert probe_media_file(final)["has_audio"] is True
    assert sorted(path.suffix for path in folder.iterdir()) == [
        ".mp4", ".mp4", ".mp4", ".png", ".wav",
    ]


def test_a_missing_logo_stops_assembly(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(
        "ai_production_pipeline_studio.media.probe_media_file",
        lambda *_a, **_k: {"has_video": True, "frame_count": 48, "frame_rate": 24.0},
    )
    monkeypatch.setattr(
        "ai_production_pipeline_studio.media.find_media_executable", lambda *_a: tmp_path
    )

    with pytest.raises(FileNotFoundError, match="logo"):
        _assemble(
            tmp_path,
            [(tmp_path / "a.mp4", 48)],
            end_card=EndCard(headline="A", duration_frames=24, logo_path=str(tmp_path / "no.png")),
        )


def _plan(**updates) -> ProductionPlan:
    plan = build_production_plan(brief="Hero (0-2s).\nHinge (2-4s).", duration_seconds=4)
    return ProductionPlan.model_validate(plan.model_copy(update=updates).model_dump())


def test_transitions_must_fit_the_shots() -> None:
    assert _plan().transition == "cut"
    assert _plan(transition_frames=500).transition_frames == 500  # Unused with hard cuts.
    with pytest.raises(ValueError, match="shortest shot"):
        _plan(transition="crossfade", transition_frames=49)
    with pytest.raises(ValueError, match="longer than the video"):
        _plan(fade_in_and_out=True, transition_frames=49)


def test_the_dialog_reads_transitions_and_rejects_a_bad_logo(app, tmp_path, monkeypatch) -> None:
    warnings: list[str] = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _p, _t, text, *_a: warnings.append(text))
    dialog = TitlesDialog(_plan())
    dialog.transition.setCurrentIndex(dialog.transition.findData("crossfade"))
    dialog.transition_seconds.setValue(0.5)
    dialog.fade_edges.setChecked(True)

    values = dialog.read_values()

    assert (values["transition"], values["transition_frames"], values["fade_in_and_out"]) == (
        "crossfade", 12, True,
    )
    broken = tmp_path / "logo.png"
    broken.write_text("not an image", encoding="utf-8")
    dialog.headline.setText("Aero")
    dialog.logo_path.setText(str(broken))
    dialog.accept()
    assert dialog.result() != QDialog.DialogCode.Accepted
    assert "not a readable image" in warnings[-1]
