"""Director titles and end card: parsing, timing rules, rendering and the UI flow."""

import os
import shutil
import subprocess
import time
from fractions import Fraction
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

from ai_production_pipeline_studio.actions import ActionRegistry
from ai_production_pipeline_studio.config import AppSettings
from ai_production_pipeline_studio.director import (
    DirectorPlanStatus,
    EndCard,
    ProductionPlan,
    TitleCue,
    build_production_plan,
    format_title_lines,
    parse_title_lines,
)
from ai_production_pipeline_studio.director_ui import DirectorPanel
from ai_production_pipeline_studio.engine import TaskEngine
from ai_production_pipeline_studio.media import assemble_video_clips
from ai_production_pipeline_studio.storage import TaskStore
from ai_production_pipeline_studio.tasks import TaskStatus
from ai_production_pipeline_studio.titles_ui import TitlesDialog

DRAFT = (
    Path(__file__).resolve().parents[1] / "config" / "wan2.2_ti2v_video_fast_preview_api.json"
)
needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="FFmpeg is required")


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def warnings(app, monkeypatch):
    """Accept every confirmation and record warnings instead of blocking."""
    shown: list[str] = []
    monkeypatch.setattr(
        QMessageBox, "question", lambda *_a, **_k: QMessageBox.StandardButton.Yes
    )
    monkeypatch.setattr(QMessageBox, "warning", lambda _p, _t, text, *_a: shown.append(text))
    return shown


def _plan(**updates) -> ProductionPlan:
    plan = build_production_plan(brief="Hero (0-2s).\nHinge (2-4s).", duration_seconds=4)
    return ProductionPlan.model_validate(plan.model_copy(update=updates).model_dump())


def _title(start: int, end: int, text: str = "Hi", position: str = "bottom") -> TitleCue:
    return TitleCue(start_frame=start, end_frame=end, text=text, position=position)


def test_title_lines_parse_and_write_back() -> None:
    rate = Fraction(24)
    titles = parse_title_lines(
        "Meet Aero: 100% quiet (0-1.5s)\n\n  centre: Offer: today (1.5 to 3 seconds)\n", rate
    )

    assert titles == [
        _title(0, 36, "Meet Aero: 100% quiet"),
        _title(36, 72, "Offer: today", "center"),
    ]
    written = format_title_lines(titles, rate)
    assert written == "Meet Aero: 100% quiet (0-1.5s)\ncenter: Offer: today (1.5-3s)"
    assert parse_title_lines(written, rate) == titles


def test_ntsc_title_times_survive_a_round_trip() -> None:
    rate = Fraction(24000, 1001)
    titles = [_title(1, 25), _title(25, 97, "Next")]

    assert parse_title_lines(format_title_lines(titles, rate), rate) == titles


@pytest.mark.parametrize("line", ["No time here", "Backwards (3-1s)"])
def test_bad_title_lines_are_rejected(line) -> None:
    with pytest.raises(ValueError):
        parse_title_lines(line, Fraction(24))


@pytest.mark.parametrize(
    ("updates", "message"),
    [
        ({"titles": [_title(0, 97)]}, "ends after the video"),
        ({"titles": [_title(0, 48), _title(47, 60, "Other")]}, "share a position"),
        (
            {"titles": [_title(40, 80)], "end_card": EndCard(headline="A", duration_frames=24)},
            "overlaps the end card",
        ),
        ({"end_card": EndCard(headline="A", duration_frames=97)}, "longer than the video"),
    ],
)
def test_titles_must_fit_the_timeline(updates, message) -> None:
    with pytest.raises(ValueError, match=message):
        _plan(**updates)


def test_titles_may_share_a_time_in_different_positions_and_old_plans_load() -> None:
    plan = _plan(titles=[_title(0, 48), _title(0, 48, "Above", "top")])
    assert ProductionPlan.model_validate_json(plan.model_dump_json()) == plan

    payload = _plan().model_dump()
    del payload["titles"], payload["end_card"]
    assert ProductionPlan.model_validate(payload).titles == []


def _colour_clip(path: Path, frames: int = 48, colour: str = "gray") -> Path:
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c={colour}:s=640x360:r=24",
         "-frames:v", str(frames), "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path)],
        check=True,
    )
    return path


def _luma(video: Path, frame: int) -> bytes:
    return subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(video), "-vf",
         f"select=eq(n\\,{frame}),scale=320:180,format=gray", "-frames:v", "1",
         "-f", "rawvideo", "-"],
        check=True,
        capture_output=True,
    ).stdout


@needs_ffmpeg
def test_text_is_drawn_only_in_its_time_range_and_the_end_card_dims(tmp_path) -> None:
    # Spaces and an apostrophe in the folder must not break the filter graph.
    folder = tmp_path / "it's a folder"
    folder.mkdir()
    clip = _colour_clip(folder / "clip.mp4", 96)

    result = assemble_video_clips(
        [(clip, 96)],
        output_path=folder / "final.mp4",
        width=640,
        height=360,
        frame_rate_numerator=24,
        frame_rate_denominator=1,
        total_frames=96,
        titles=[_title(0, 36, "C:\\drive 'quoted' 100% {x}, [y]; z=1")],
        end_card=EndCard(headline="Aero", subline="aero.example", duration_frames=24),
    )

    final = Path(result["path"])
    titled, plain, card = (_luma(final, frame) for frame in (18, 54, 95))
    assert max(titled) > 220  # White text over grey footage.
    assert max(plain) - min(plain) < 8
    assert sorted(card)[len(card) // 2] < 50  # Dimmed footage.
    assert max(card) > 220
    assert sorted(path.name for path in folder.iterdir()) == ["clip.mp4", "final.mp4"]


def _panel(tmp_path):
    store = TaskStore(tmp_path / "studio.sqlite3")
    settings = AppSettings(data_dir=tmp_path / "data", comfyui_video_workflow_file=DRAFT)
    panel = DirectorPanel(store, lambda: settings, lambda: None, action_registry=ActionRegistry())
    panel.brief.setPlainText("Hero (0-2s).\nHinge (2-4s).")
    panel.duration.setValue(4)
    panel.create_plan()
    return panel, store, settings


def _complete_shots(panel, tmp_path) -> None:
    panel.complete_preflight(panel.current_plan_id, ready=True, detail="ok", output_type="video")
    plan = panel.store.get_director_plan(panel.current_plan_id)
    for number, shot in enumerate(plan.shots):
        clip = _colour_clip(tmp_path / f"shot{number}.mp4")
        for status in (TaskStatus.PLANNING, TaskStatus.READY, TaskStatus.RUNNING,
                       TaskStatus.VERIFYING):
            panel.store.transition(shot.task_id, status, message="x")
        panel.store.transition(
            shot.task_id, TaskStatus.COMPLETED, message="done",
            updates={"output_artifacts": [clip]},
        )
    panel.refresh_plan_picker(select_plan_id=plan.plan_id)


def _enter_titles(monkeypatch, lines: str, headline: str = "") -> None:
    def fill(dialog):
        dialog.title_lines.setPlainText(lines)
        dialog.headline.setText(headline)
        dialog.card_seconds.setValue(1)
        dialog.accept()
        return dialog.result()

    monkeypatch.setattr(TitlesDialog, "exec", fill)


def _assemble(panel, store, settings, monkeypatch) -> tuple[Path, str]:
    shown: list[str] = []

    def confirm(dialog):
        shown.append(dialog.informativeText())
        dialog.checkBox().setChecked(True)
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "exec", confirm)
    panel.assemble_button.click()
    task_id = store.get_director_plan(panel.current_plan_id).assembly_task_id
    engine = TaskEngine(store, settings)
    engine.start()
    try:
        deadline = time.monotonic() + 60
        while store.get_task(task_id).status not in {TaskStatus.COMPLETED, TaskStatus.FAILED}:
            assert time.monotonic() < deadline, store.get_task(task_id).status
            time.sleep(0.05)
    finally:
        engine.stop()
    task = store.get_task(task_id)
    assert task.status is TaskStatus.COMPLETED, task.error_info
    panel.refresh_plan_picker(select_plan_id=panel.current_plan_id)
    return Path(task.output_artifacts[0]), shown[0]


@needs_ffmpeg
def test_saving_titles_after_assembly_allows_a_new_final_video(
    warnings, tmp_path, monkeypatch
) -> None:
    panel, store, settings = _panel(tmp_path)
    _complete_shots(panel, tmp_path)
    first, _ = _assemble(panel, store, settings, monkeypatch)
    assert panel.titles_button.isEnabled()

    _enter_titles(monkeypatch, "Meet Aero (0-2s)", "Aero")
    panel.titles_button.click()

    plan = store.get_director_plan(panel.current_plan_id)
    assert plan.status is DirectorPlanStatus.SHOTS_GENERATED
    assert (plan.assembly_task_id, plan.final_video_path) == (None, None)
    assert plan.previous_final_videos == [str(first)]
    assert plan.end_card == EndCard(headline="Aero", duration_frames=24)
    assert "Meet Aero" in panel.plan_summary.text()
    assert panel.assemble_button.isEnabled()

    second, notes = _assemble(panel, store, settings, monkeypatch)

    assert "end card “Aero” for the last 1 s" in notes
    assert first.is_file() and second != first
    assert max(_luma(first, 24)) < 200 < max(_luma(second, 24))
    assert warnings == []


@needs_ffmpeg
@pytest.mark.parametrize("burn_in", [False, True])
def test_assembly_saves_an_srt_file_and_draws_only_when_asked(
    warnings, tmp_path, monkeypatch, burn_in
) -> None:
    panel, store, settings = _panel(tmp_path)
    _complete_shots(panel, tmp_path)

    def fill(dialog):
        dialog.subtitle_lines.setPlainText("Quiet, all day. (0-2s)")
        dialog.burn_in.setChecked(burn_in)
        dialog.accept()
        return dialog.result()

    monkeypatch.setattr(TitlesDialog, "exec", fill)
    panel.titles_button.click()

    final, notes = _assemble(panel, store, settings, monkeypatch)

    beside = final.with_suffix(".srt")
    in_folder = final.parent / "captions" / beside.name
    saved, absent = (in_folder, beside) if burn_in else (beside, in_folder)
    assert ("drawn on the picture" if burn_in else "as an .srt file only") in notes
    assert saved.read_text(encoding="utf-8") == (
        "1\n00:00:00,000 --> 00:00:02,000\nQuiet, all day.\n\n"
    )
    assert not absent.exists()
    assert (max(_luma(final, 24)) > 220) is burn_in
    plan = store.get_director_plan(panel.current_plan_id)
    assert plan.final_video_path == str(final)
    assert warnings == []


def _save(store, plan_id, titles):
    return store.set_director_finishing(
        plan_id,
        titles=titles,
        end_card=None,
        transition="cut",
        transition_frames=12,
        fade_in_and_out=False,
        subtitles=[],
        burn_in_subtitles=True,
        voiceover_path=None,
        voiceover_start_frame=0,
    )


def test_unchanged_titles_keep_the_plan_and_active_assembly_blocks_edits(
    warnings, tmp_path
) -> None:
    panel, store, _settings = _panel(tmp_path)
    plan_id = panel.current_plan_id
    saved = _save(store, plan_id, [_title(0, 24)])
    assert _save(store, plan_id, [_title(0, 24)]) == saved
    assert saved.status is DirectorPlanStatus.DRAFT
    with pytest.raises(ValueError, match="ends after the video"):
        _save(store, plan_id, [_title(0, 500)])

    panel.complete_preflight(plan_id, ready=True, detail="ok", output_type="video")
    plan = store.get_director_plan(plan_id)
    assert plan.titles == [_title(0, 24)]  # Approval keeps saved text.
    # Point the plan at a task that is still pending, standing in for a running assembly.
    store.update_director_plan(plan.model_copy(update={"assembly_task_id": plan.shots[0].task_id}))
    with pytest.raises(ValueError, match="assembly to finish"):
        _save(store, plan_id, [])


def test_storyboard_image_plans_cannot_take_titles(warnings, tmp_path) -> None:
    panel, store, settings = _panel(tmp_path)
    assert panel.titles_button.isEnabled()
    plan = store.get_director_plan(panel.current_plan_id)
    settings.comfyui_image_workflow_file = DRAFT.parent / "qwen_image_fp8_api.json"
    panel.generation_output.setCurrentIndex(panel.generation_output.findData("image"))
    panel.complete_preflight(plan.plan_id, ready=True, detail="ok", output_type="image")
    assert store.get_director_plan(plan.plan_id).shots[0].task_id

    panel.refresh_plan_picker(select_plan_id=plan.plan_id)

    assert not panel.titles_button.isEnabled()


def test_the_dialog_stays_open_until_the_text_fits(warnings) -> None:
    dialog = TitlesDialog(_plan())
    dialog.title_lines.setPlainText("Too long (0-9s)")
    dialog.accept()
    assert dialog.result() != QDialog.DialogCode.Accepted
    assert warnings == ["Title 'Too long' ends after the video does."]

    dialog.title_lines.setPlainText("")
    dialog.subline.setText("orphan")
    dialog.accept()
    assert "headline" in warnings[-1]


def test_the_dialog_keeps_an_unedited_end_card_length(app) -> None:
    card = EndCard(headline="Aero", duration_frames=25)  # 1.041666… seconds.

    values = TitlesDialog(_plan(end_card=card, transition_frames=13)).read_values()

    assert (values["end_card"], values["transition_frames"]) == (card, 13)
