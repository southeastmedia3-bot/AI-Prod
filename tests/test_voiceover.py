"""Director voiceover: timing, mixing over a soundtrack and the dialog checks."""

import array
import math
import os
import shutil
import subprocess
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

from ai_production_pipeline_studio.director import ProductionPlan, build_production_plan
from ai_production_pipeline_studio.media import assemble_video_clips, probe_media_file
from ai_production_pipeline_studio.storage import TaskStore
from ai_production_pipeline_studio.titles_ui import TitlesDialog, finishing_of

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="FFmpeg is required")
_RATE = 8000


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _ffmpeg(*arguments: str) -> bytes:
    return subprocess.run(
        ["ffmpeg", "-v", "error", "-y", *arguments], check=True, capture_output=True
    ).stdout


def _tone(path: Path, frequency: int, seconds: float) -> Path:
    # Stereo, so that levels compare directly with the stereo mix.
    _ffmpeg(
        "-f", "lavfi", "-i", f"sine=frequency={frequency}:duration={seconds}", "-ac", "2",
        str(path),
    )
    return path


def _clip(folder: Path) -> Path:
    clip = folder / "clip.mp4"
    _ffmpeg(
        "-f", "lavfi", "-i", "color=c=gray:s=320x180:r=24", "-frames:v", "144",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", str(clip),
    )
    return clip


def _assemble(folder: Path, **options) -> Path:
    final = folder / "final.mp4"
    assemble_video_clips(
        [(_clip(folder), 144)], output_path=final, width=320, height=180,
        frame_rate_numerator=24, frame_rate_denominator=1, total_frames=144, **options,
    )
    return final


def _loudness(video: Path, start: float, end: float, band: str) -> float:
    """RMS level of one frequency band between two times."""
    data = _ffmpeg(
        "-i", str(video), "-vn", "-af", f"{band},atrim=start={start}:end={end}",
        "-ac", "1", "-ar", str(_RATE), "-f", "s16le", "-",
    )
    samples = array.array("h", data)
    return math.sqrt(sum(value * value for value in samples) / len(samples))


_MUSIC = "lowpass=f=350,lowpass=f=350,lowpass=f=350"
_VOICE = "highpass=f=1500,highpass=f=1500,highpass=f=1500"


def test_a_voiceover_alone_starts_on_time_and_the_rest_is_silent(tmp_path) -> None:
    voice = _tone(tmp_path / "it's, my voice.wav", 3000, 2)

    final = _assemble(tmp_path, voiceover_path=voice, voiceover_start_frame=48)

    info = probe_media_file(final)
    assert (info["has_audio"], info["audio_codec"]) == (True, "aac")
    assert abs(info["duration_seconds"] - 6) < 0.1
    assert _loudness(final, 0.2, 1.8, _VOICE) < 20
    assert _loudness(final, 2.2, 3.8, _VOICE) > 500
    assert _loudness(final, 4.3, 5.8, _VOICE) < 20


def test_the_soundtrack_is_lowered_while_the_voice_is_heard(tmp_path) -> None:
    voice = _tone(tmp_path / "voice.wav", 3000, 1.5)
    music = _tone(tmp_path / "music.wav", 200, 1)  # Looped to the video length.

    final = _assemble(
        tmp_path, soundtrack_path=music, voiceover_path=voice, voiceover_start_frame=36
    )

    before = _loudness(final, 0.4, 1.3, _MUSIC)
    during = _loudness(final, 1.9, 2.9, _MUSIC)
    after = _loudness(final, 3.7, 3.95, _MUSIC)
    assert during < before * 0.5
    assert after > before * 0.8  # The music comes back before the closing fade.
    assert _loudness(final, 1.9, 2.9, _VOICE) > 500
    # The voice itself is neither boosted nor squashed by the mix.
    source = _loudness(voice, 0.2, 1.3, _VOICE)
    assert 0.8 < _loudness(final, 1.9, 2.9, _VOICE) / source < 1.2


def test_a_voiceover_that_does_not_fit_stops_assembly(tmp_path) -> None:
    voice = _tone(tmp_path / "voice.wav", 3000, 3)

    with pytest.raises(ValueError, match="only 2.0 s of video remain"):
        _assemble(tmp_path, voiceover_path=voice, voiceover_start_frame=96)
    assert not (tmp_path / "final.mp4").exists()


def _plan() -> ProductionPlan:
    return build_production_plan(brief="Hero (0-2s).\nHinge (2-4s).", duration_seconds=4)


def test_the_dialog_checks_the_recording_and_the_plan_records_audio(
    app, tmp_path, monkeypatch
) -> None:
    warnings: list[str] = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _p, _t, text, *_a: warnings.append(text))
    plan = _plan()
    dialog = TitlesDialog(plan)
    dialog.voice_path.setText(str(_tone(tmp_path / "long.wav", 440, 5)))
    dialog.accept()
    assert dialog.result() != QDialog.DialogCode.Accepted
    assert "only 4.0 s of video remain" in warnings[-1]
    silent = _clip(tmp_path)
    dialog.voice_path.setText(str(silent))
    dialog.accept()
    assert "no audio stream" in warnings[-1]

    dialog.voice_path.setText(str(_tone(tmp_path / "short.wav", 440, 2)))
    dialog.voice_start.setValue(1.5)
    dialog.accept()

    assert dialog.result() == QDialog.DialogCode.Accepted
    assert dialog.values["voiceover_start_frame"] == 36
    store = TaskStore(tmp_path / "studio.sqlite3")
    store.add_director_plan(plan)
    saved = store.set_director_finishing(plan.plan_id, **dialog.values)
    assert saved.export_spec.audio_requested is True
    removed = store.set_director_finishing(
        plan.plan_id, **{**finishing_of(saved), "voiceover_path": None}
    )
    assert removed.export_spec.audio_requested is False
