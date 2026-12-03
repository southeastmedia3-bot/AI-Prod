"""Regenerating one AI Director shot without losing the rest of the plan."""

import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QMessageBox

from ai_production_pipeline_studio.actions import ActionRegistry
from ai_production_pipeline_studio.config import AppSettings
from ai_production_pipeline_studio.director import DirectorPlanStatus
from ai_production_pipeline_studio.director_ui import DirectorPanel
from ai_production_pipeline_studio.engine import _next_final_video_path
from ai_production_pipeline_studio.storage import TaskStore
from ai_production_pipeline_studio.tasks import ProductionTask, TaskStatus

VIDEO_WORKFLOW = Path(__file__).resolve().parents[1] / "config" / "wan2.2_ti2v_video_api.json"


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _finish(store: TaskStore, task_id: str, artifact: Path) -> None:
    artifact.write_bytes(b"take")
    store.transition(task_id, TaskStatus.PLANNING, message="p")
    store.transition(task_id, TaskStatus.READY, message="r")
    store.transition(task_id, TaskStatus.RUNNING, message="r")
    store.transition(task_id, TaskStatus.VERIFYING, message="v")
    store.transition(
        task_id, TaskStatus.COMPLETED, message="done", updates={"output_artifacts": [artifact]}
    )


@pytest.fixture
def queued(app, tmp_path, monkeypatch):
    """A two-shot video plan that has been approved through the panel."""
    monkeypatch.setattr(
        QMessageBox, "question", lambda *_a, **_k: QMessageBox.StandardButton.Yes
    )
    warnings: list[str] = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _p, _t, text, *_a: warnings.append(text))
    store = TaskStore(tmp_path / "studio.sqlite3")
    settings = AppSettings(data_dir=tmp_path, comfyui_video_workflow_file=VIDEO_WORKFLOW)
    wakes: list[int] = []
    panel = DirectorPanel(
        store, lambda: settings, lambda: wakes.append(1), action_registry=ActionRegistry()
    )
    panel.brief.setPlainText("Hero shot (0-2s).\nMacro hinge (2-4s).")
    panel.duration.setValue(4)
    panel.create_plan()
    panel.complete_preflight(panel.current_plan_id, ready=True, detail="ok", output_type="video")
    return panel, store, warnings, wakes


def _refresh(panel: DirectorPanel, row: int = 0):
    panel.refresh_plan_picker(select_plan_id=panel.current_plan_id)
    panel.shot_table.setCurrentCell(row, 0)
    panel._select_current_shot()
    return panel.store.get_director_plan(panel.current_plan_id)


def test_regenerating_one_shot_keeps_earlier_work(queued, tmp_path) -> None:
    panel, store, warnings, wakes = queued
    plan = store.get_director_plan(panel.current_plan_id)
    first, second = (shot.task_id for shot in plan.shots)
    _finish(store, first, tmp_path / "first.mp4")
    _finish(store, second, tmp_path / "second.mp4")
    plan = _refresh(panel)
    final = tmp_path / "final.mp4"
    final.write_bytes(b"final")
    store.update_director_plan(
        plan.model_copy(
            update={"status": DirectorPlanStatus.COMPLETED, "final_video_path": str(final)}
        )
    )
    _refresh(panel)
    assert panel.regenerate_button.isEnabled()
    panel.prompt_editor.setPlainText("A brighter hero shot")
    panel.negative_prompt_editor.setText("dark, empty frame")
    wakes.clear()

    panel.regenerate_button.click()

    updated = store.get_director_plan(panel.current_plan_id)
    regenerated, untouched = updated.shots
    assert warnings == []
    assert wakes
    assert regenerated.task_id not in {first, second}
    assert regenerated.previous_task_ids == [first]
    assert regenerated.generated_assets == []
    assert untouched.task_id == second
    assert untouched.generated_assets == [str(tmp_path / "second.mp4")]
    task = store.get_task(regenerated.task_id)
    assert task.positive_prompt == "A brighter hero shot"
    assert task.negative_prompt == "dark, empty frame"
    assert task.expected_frame_count == regenerated.duration_frames
    assert updated.final_video_path is None
    assert updated.assembly_task_id is None
    assert updated.previous_final_videos == [str(final)]
    assert final.is_file() and (tmp_path / "first.mp4").is_file()
    assert not panel.assemble_button.isEnabled()
    assert not panel.regenerate_button.isEnabled()
    assert "take 2" in panel.shot_table.item(0, 4).text()

    _finish(store, regenerated.task_id, tmp_path / "take2.mp4")
    finished = _refresh(panel)
    assert finished.status is DirectorPlanStatus.SHOTS_GENERATED
    assert panel.assemble_button.isEnabled()


def test_a_rendering_shot_cannot_be_regenerated(queued) -> None:
    panel, store, _warnings, _wakes = queued
    plan = _refresh(panel)

    assert not panel.regenerate_button.isEnabled()
    with pytest.raises(ValueError, match="current render to finish"):
        store.regenerate_director_shot(
            plan.plan_id,
            plan.shots[0].shot_id,
            ProductionTask(title="x", positive_prompt="x"),
        )


def test_final_video_names_never_reuse_an_existing_file(tmp_path) -> None:
    assert _next_final_video_path(tmp_path, "plan").name == "plan.mp4"
    (tmp_path / "plan.mp4").write_bytes(b"1")
    (tmp_path / "plan-v2.mp4").write_bytes(b"2")
    assert _next_final_video_path(tmp_path, "plan").name == "plan-v3.mp4"
