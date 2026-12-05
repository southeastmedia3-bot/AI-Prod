"""Shot review loop: quality choice, shot splitting, takes, picture checks, recovery."""

import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QMessageBox

from ai_production_pipeline_studio.actions import ActionRegistry
from ai_production_pipeline_studio.config import AppSettings
from ai_production_pipeline_studio.director import (
    DirectorPlanStatus,
    ProductionPlan,
    build_production_plan,
)
from ai_production_pipeline_studio.director_ui import DirectorPanel
from ai_production_pipeline_studio.engine import TaskEngine
from ai_production_pipeline_studio.integrations.comfyui import (
    ComfyJobState,
    ComfyOutput,
    ComfyUIClient,
    ComfyUIConnectionError,
    ComfyUIHealth,
    ComfyUIUnavailableError,
)
from ai_production_pipeline_studio.media import inspect_clip_picture
from ai_production_pipeline_studio.model_routing import stable_task_seed, workflow_choices
from ai_production_pipeline_studio.storage import TaskStore
from ai_production_pipeline_studio.tasks import ProductionTask, TaskKind, TaskStatus

CONFIG = Path(__file__).resolve().parents[1] / "config"
DRAFT = CONFIG / "wan2.2_ti2v_video_fast_preview_api.json"
FULL = CONFIG / "wan2.2_ti2v_video_api.json"
STANDARD = CONFIG / "wan2.2_ti2v_video_standard_api.json"
needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="FFmpeg is required")


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def answers(app, monkeypatch):
    """Accept every confirmation and record warnings instead of blocking."""
    warnings: list[str] = []
    monkeypatch.setattr(
        QMessageBox, "question", lambda *_a, **_k: QMessageBox.StandardButton.Yes
    )
    monkeypatch.setattr(QMessageBox, "warning", lambda _p, _t, text, *_a: warnings.append(text))
    return warnings


def _panel(tmp_path, brief="Hero shot (0-2s).\nMacro hinge (2-4s).", seconds=4):
    store = TaskStore(tmp_path / "studio.sqlite3")
    settings = AppSettings(data_dir=tmp_path, comfyui_video_workflow_file=DRAFT)
    panel = DirectorPanel(store, lambda: settings, lambda: None, action_registry=ActionRegistry())
    panel.brief.setPlainText(brief)
    panel.duration.setValue(seconds)
    panel.create_plan()
    _choose_quality(panel, DRAFT)  # Standard is preselected; these tests start on Draft.
    return panel, store


def _choose_quality(panel, path: Path) -> None:
    panel.render_quality.setCurrentIndex(panel.render_quality.findData(str(path)))


def _approve(panel):
    panel.complete_preflight(panel.current_plan_id, ready=True, detail="ok", output_type="video")
    return panel.store.get_director_plan(panel.current_plan_id)


def _finish(store, task_id, artifact: Path, **updates) -> None:
    artifact.write_bytes(b"take")
    store.transition(task_id, TaskStatus.PLANNING, message="p")
    store.transition(task_id, TaskStatus.READY, message="r")
    store.transition(task_id, TaskStatus.RUNNING, message="r")
    store.transition(task_id, TaskStatus.VERIFYING, message="v")
    store.transition(
        task_id,
        TaskStatus.COMPLETED,
        message="done",
        updates={"output_artifacts": [artifact], **updates},
    )


def _show(panel, row=0):
    panel.refresh_plan_picker(select_plan_id=panel.current_plan_id)
    panel.shot_table.setCurrentCell(row, 0)
    panel._select_current_shot()
    return panel.store.get_director_plan(panel.current_plan_id)


# --- Planning -----------------------------------------------------------------


def test_long_beats_are_split_into_near_equal_shots_with_distinct_prompts() -> None:
    plan = build_production_plan(
        brief="Product: black headphones.\nBeats:\nCommuter walks (0-9s).\nHero (9-12s).",
        duration_seconds=12,
    )

    assert [(shot.start_frame, shot.end_frame) for shot in plan.shots] == [
        (0, 108),
        (108, 216),
        (216, 288),
    ]
    assert [shot.visual_beat_id for shot in plan.shots] == ["beat-001", "beat-001", "beat-002"]
    first_lines = [shot.prompt.splitlines()[0] for shot in plan.shots]
    assert len(set(first_lines)) == 3
    assert first_lines[2] == "Hero"
    for shot in plan.shots:
        assert "Product: black headphones." in shot.prompt
        assert "Storyboard" not in shot.prompt
        assert "(0-9s)" not in shot.prompt  # Other beats must not leak into a shot.


def test_split_shots_never_exceed_the_limit_and_keep_every_frame() -> None:
    for seconds in range(1, 31):
        plan = build_production_plan(
            brief=f"One long take (0-{seconds}s).",
            duration_seconds=seconds,
            frame_rate_numerator=30,
        )
        lengths = [shot.duration_frames for shot in plan.shots]
        assert sum(lengths) == seconds * 30
        assert max(lengths) <= 150
        assert max(lengths) - min(lengths) <= 1


def test_still_plans_are_not_split_and_older_unsplit_plans_still_load() -> None:
    plan = build_production_plan(
        brief="One long take (0-9s).", duration_seconds=9, output_type="image"
    )

    assert len(plan.shots) == 1
    assert "Storyboard still" in plan.shots[0].prompt
    assert ProductionPlan.model_validate_json(plan.model_dump_json()) == plan


def test_a_split_beat_cannot_be_left_partly_covered() -> None:
    plan = build_production_plan(brief="One long take (0-9s).", duration_seconds=9)
    payload = plan.model_dump()
    payload["shots"][1]["visual_beat_id"] = "beat-999"

    with pytest.raises(ValueError, match="visual beat"):
        ProductionPlan.model_validate(payload)


# --- Draft and full quality ---------------------------------------------------


def test_workflow_choices_pair_draft_and_full_versions(tmp_path) -> None:
    settings = AppSettings(data_dir=tmp_path, comfyui_video_workflow_file=DRAFT)

    choices = workflow_choices(settings, "video")

    assert [(choice.quality, choice.path) for choice in choices] == [
        ("draft", DRAFT),
        ("full", FULL),
        ("standard", STANDARD),
    ]
    assert choices[1].label == "Full (1280x704, 20 steps)"
    custom = tmp_path / "custom.json"
    payload = json.loads(DRAFT.read_text(encoding="utf-8"))
    del payload["profile"]
    custom.write_text(json.dumps(payload), encoding="utf-8")
    settings = AppSettings(data_dir=tmp_path, comfyui_video_workflow_file=custom)
    assert [(c.quality, c.path) for c in workflow_choices(settings, "video")] == [(None, custom)]


def test_quality_choice_is_pinned_to_the_queued_tasks(answers, tmp_path) -> None:
    panel, store = _panel(tmp_path)
    fresh = DirectorPanel(
        store, panel.settings_provider, lambda: None, action_registry=ActionRegistry()
    )
    fresh.refresh_plan_picker(select_plan_id=panel.current_plan_id)
    # The level below the highest is preselected, never the highest itself.
    assert fresh.render_quality.currentData() == str(STANDARD)
    _choose_quality(panel, FULL)
    panel.refresh_current_plan()  # The periodic refresh keeps the choice.
    assert panel.render_quality.currentData() == str(FULL)

    plan = _approve(panel)

    for shot in plan.shots:
        task = store.get_task(shot.task_id)
        assert task.workflow_file == FULL
        assert task.render_profile == shot.render_profile == "Full (1280x704, 20 steps)"


def test_the_checked_workflow_is_queued_even_if_the_choice_changes(answers, tmp_path) -> None:
    panel, store = _panel(tmp_path)
    requested = []
    panel.preflight_requested.connect(lambda *_a: requested.append(panel.pending_workflow()))
    panel._request_approval()
    _choose_quality(panel, FULL)

    plan = _approve(panel)

    assert requested == [DRAFT]
    assert {store.get_task(shot.task_id).workflow_file for shot in plan.shots} == {DRAFT}


def test_regeneration_uses_the_selected_quality(answers, tmp_path) -> None:
    panel, store = _panel(tmp_path)
    plan = _approve(panel)
    for number, shot in enumerate(plan.shots):
        _finish(store, shot.task_id, tmp_path / f"{number}.mp4")
    _show(panel)
    _choose_quality(panel, FULL)

    panel.regenerate_button.click()

    first, second = store.get_director_plan(panel.current_plan_id).shots
    assert store.get_task(first.task_id).workflow_file == FULL
    assert store.get_task(second.task_id).workflow_file == DRAFT
    assert first.render_profile.startswith("Full")
    assert answers == []


# --- Takes and review ---------------------------------------------------------


def test_an_earlier_take_can_be_made_current(answers, tmp_path) -> None:
    panel, store = _panel(tmp_path)
    plan = _approve(panel)
    original = plan.shots[0].task_id
    original_prompt = plan.shots[0].prompt
    _finish(store, original, tmp_path / "take1.mp4", seed=11, quality_warnings=["nearly black"])
    _finish(store, plan.shots[1].task_id, tmp_path / "other.mp4")
    _show(panel)
    panel.prompt_editor.setPlainText("A different idea")
    panel.regenerate_button.click()
    newer = store.get_director_plan(panel.current_plan_id).shots[0].task_id
    _finish(store, newer, tmp_path / "take2.mp4", seed=22)
    plan = _show(panel)
    assert panel.take_picker.count() == 2
    assert panel.take_picker.currentData() == newer
    assert not panel.use_take_button.isEnabled()
    assert plan.shots[0].seed == 22

    panel.take_picker.setCurrentIndex(panel.take_picker.findData(original))
    panel.refresh_current_plan()  # The periodic refresh keeps the chosen take.
    assert panel.take_picker.currentData() == original
    panel.use_take_button.click()

    plan = _show(panel)
    shot = plan.shots[0]
    assert (shot.task_id, shot.previous_task_ids) == (original, [newer])
    assert shot.prompt == original_prompt
    assert shot.seed == 11
    assert shot.generated_assets == [str(tmp_path / "take1.mp4")]
    assert "take 1 of 2" in panel.shot_table.item(0, 4).text()
    assert "nearly black" in panel.shot_table.item(0, 4).text()
    assert plan.status is DirectorPlanStatus.SHOTS_GENERATED
    assert panel.assemble_button.isEnabled()
    assert answers == []


def test_an_unfinished_take_cannot_be_made_current(answers, tmp_path) -> None:
    panel, store = _panel(tmp_path)
    plan = _approve(panel)
    shot = plan.shots[0]

    with pytest.raises(ValueError, match="earlier take"):
        store.select_director_take(plan.plan_id, shot.shot_id, shot.task_id)


def test_assembly_review_lists_picture_warnings_and_unopened_shots(
    answers, tmp_path, monkeypatch
) -> None:
    panel, store = _panel(tmp_path)
    plan = _approve(panel)
    _finish(store, plan.shots[0].task_id, tmp_path / "a.mp4", quality_warnings=["nearly black"])
    _finish(store, plan.shots[1].task_id, tmp_path / "b.mp4")
    _show(panel)
    monkeypatch.setattr(
        "ai_production_pipeline_studio.director_ui.QDesktopServices.openUrl", lambda *_a: True
    )
    panel.open_output_button.click()
    shown: list[str] = []
    monkeypatch.setattr(
        "ai_production_pipeline_studio.director_ui.validate_media_tool",
        lambda *_a, **_k: {"connected": True, "error": None},
    )
    monkeypatch.setattr(
        QMessageBox,
        "exec",
        lambda dialog: shown.append(dialog.informativeText()) or QMessageBox.StandardButton.No,
    )

    panel.assemble_button.click()

    assert "nearly black" in shown[0]
    assert "Not opened since the app started: shot 2." in shown[0]


def test_plan_json_is_shown_on_request(answers, tmp_path) -> None:
    panel, _store = _panel(tmp_path)
    assert panel.plan_details.isHidden()
    assert panel.plan_details.toPlainText()

    panel.show_details.setChecked(True)

    assert not panel.plan_details.isHidden()


# --- Picture checks -----------------------------------------------------------


def _clip(path: Path, source: str, frames: int = 48) -> Path:
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", source,
         "-frames:v", str(frames), "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path)],
        check=True,
    )
    return path


@needs_ffmpeg
@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("color=black:s=320x180:r=24", ["nearly black", "no visible motion"]),
        ("color=white:s=320x180:r=24", ["nearly blank white", "no visible motion"]),
        ("testsrc2=s=320x180:r=24", []),
    ],
)
def test_clip_picture_warnings(tmp_path, source, expected) -> None:
    assert inspect_clip_picture(_clip(tmp_path / "clip.mp4", source)) == expected


@needs_ffmpeg
def test_a_dark_picture_with_highlights_is_not_flagged(tmp_path) -> None:
    source = (
        "color=black:s=320x180:r=24,"
        "drawbox=x=100:y=40:w=60:h=60:color=gray:t=fill,noise=alls=6:allf=t"
    )

    assert inspect_clip_picture(_clip(tmp_path / "lowkey.mp4", source)) == []


# --- Engine -------------------------------------------------------------------


def _run_until(engine, store, task_id, *statuses, timeout=30.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        task = store.get_task(task_id)
        if task.status in statuses:
            return task
        time.sleep(0.02)
    raise AssertionError(f"Task stayed {store.get_task(task_id).status}")


def _video_task(**updates) -> ProductionTask:
    return ProductionTask(
        title="Shot",
        kind=TaskKind.COMFYUI_VIDEO_GENERATION,
        positive_prompt="A shot",
        expected_frame_count=48,
        expected_frame_rate_numerator=24,
        expected_frame_rate_denominator=1,
        **updates,
    )


def _fake_comfyui(monkeypatch, clip: Path, submitted: list) -> None:
    healthy = ComfyUIHealth(True, "ok", 1)
    monkeypatch.setattr(ComfyUIClient, "health_check", lambda _self: healthy)
    monkeypatch.setattr(
        ComfyUIClient,
        "submit_workflow",
        lambda _self, workflow, **kwargs: submitted.append((workflow, kwargs)) or "prompt-1",
    )
    monkeypatch.setattr(ComfyUIClient, "monitor_workflow", lambda _self, *_a, **_k: {})
    monkeypatch.setattr(ComfyUIClient, "output_metadata", lambda _self, _h: [])
    monkeypatch.setattr(
        ComfyUIClient,
        "retrieve_outputs",
        lambda _self, _m, _d: [ComfyOutput({}, clip.name, clip)],
    )


@needs_ffmpeg
def test_engine_runs_the_pinned_workflow_and_records_seed_and_warnings(
    tmp_path, monkeypatch
) -> None:
    submitted: list = []
    _fake_comfyui(
        monkeypatch, _clip(tmp_path / "white.mp4", "color=white:s=320x180:r=24"), submitted
    )
    store = TaskStore(tmp_path / "studio.sqlite3")
    task = _video_task(workflow_file=FULL)
    store.add_task(task)
    # The configured draft workflow must lose to the one pinned on the task.
    engine = TaskEngine(
        store, AppSettings(data_dir=tmp_path / "data", comfyui_video_workflow_file=DRAFT)
    )
    engine.start()
    try:
        done = _run_until(engine, store, task.task_id, TaskStatus.COMPLETED, TaskStatus.FAILED)
    finally:
        engine.stop()

    assert done.status is TaskStatus.COMPLETED, done.error_info
    assert submitted[0][0]["3"]["inputs"]["steps"] == 20
    assert done.seed == submitted[0][1]["seed"] == stable_task_seed(task.task_id)
    assert done.quality_warnings == ["nearly blank white", "no visible motion"]
    assert "check picture" in done.current_step


@needs_ffmpeg
def test_waiting_tasks_resume_when_comfyui_returns(tmp_path, monkeypatch) -> None:
    submitted: list = []
    _fake_comfyui(
        monkeypatch, _clip(tmp_path / "ok.mp4", "testsrc2=s=320x180:r=24"), submitted
    )
    online = {"value": False}

    def health(_self):
        if not online["value"]:
            raise ComfyUIUnavailableError("refused", category="connection_refused")
        return ComfyUIHealth(True, "ok", 1)

    monkeypatch.setattr(ComfyUIClient, "health_check", health)
    store = TaskStore(tmp_path / "studio.sqlite3")
    task = _video_task(workflow_file=DRAFT)
    store.add_task(task)
    engine = TaskEngine(
        store, AppSettings(data_dir=tmp_path / "data"), service_check_interval_seconds=0.05
    )
    engine.start()
    try:
        _run_until(engine, store, task.task_id, TaskStatus.WAITING_FOR_SERVICE)
        time.sleep(0.2)
        assert store.get_task(task.task_id).status is TaskStatus.WAITING_FOR_SERVICE
        online["value"] = True
        done = _run_until(engine, store, task.task_id, TaskStatus.COMPLETED, TaskStatus.FAILED)
    finally:
        engine.stop()

    assert done.status is TaskStatus.COMPLETED, done.error_info
    assert done.retry_count == 0
    assert len(submitted) == 1


def test_opening_the_app_does_not_start_old_waiting_tasks(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(
        ComfyUIClient, "health_check", lambda _self: ComfyUIHealth(True, "ok", 1)
    )
    store = TaskStore(tmp_path / "studio.sqlite3")
    task = _video_task()
    store.add_task(task)
    store.transition(task.task_id, TaskStatus.PLANNING, message="p")
    store.transition(task.task_id, TaskStatus.WAITING_FOR_SERVICE, message="w")
    engine = TaskEngine(
        store, AppSettings(data_dir=tmp_path / "data"), service_check_interval_seconds=0.01
    )
    engine.start()
    time.sleep(0.8)
    engine.stop()

    assert store.get_task(task.task_id).status is TaskStatus.WAITING_FOR_SERVICE


# --- Polling ------------------------------------------------------------------

_DONE = {"status": {"status_str": "success", "completed": True, "messages": []}, "outputs": {}}


def _stalling_client(monkeypatch, failures: int) -> ComfyUIClient:
    client = ComfyUIClient("http://127.0.0.1:8188")
    calls = {"count": 0}

    def history(_prompt_id):
        calls["count"] += 1
        if calls["count"] <= failures:
            raise ComfyUIUnavailableError("timed out", category="timeout")
        return _DONE

    monkeypatch.setattr(client, "workflow_history", history)
    return client


def test_a_slow_status_poll_does_not_fail_the_job(monkeypatch) -> None:
    client = _stalling_client(monkeypatch, failures=3)
    updates: list = []

    result = client.monitor_workflow(
        "job_1", timeout_seconds=5, poll_interval_seconds=0.001, on_update=updates.append
    )

    assert result is _DONE
    assert "not responding" in updates[0].detail
    assert updates[-1].state is ComfyJobState.COMPLETED


def test_a_lasting_outage_still_fails_the_job(monkeypatch) -> None:
    client = _stalling_client(monkeypatch, failures=10_000)

    with pytest.raises(ComfyUIConnectionError, match="timed out"):
        client.monitor_workflow(
            "job_1",
            timeout_seconds=5,
            poll_interval_seconds=0.001,
            unavailable_grace_seconds=0.05,
        )
