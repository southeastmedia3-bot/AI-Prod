import json
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QMessageBox

from ai_production_pipeline_studio.actions import ActionRegistry
from ai_production_pipeline_studio.config import AppSettings
from ai_production_pipeline_studio.desktop import StudioWindow
from ai_production_pipeline_studio.director_ui import DirectorPanel
from ai_production_pipeline_studio.integrations.comfyui import ComfyUIClient, ComfyUIHealth
from ai_production_pipeline_studio.storage import TaskStore
from ai_production_pipeline_studio.tasks import TaskKind, TaskStatus


@pytest.fixture(scope="module")
def application():
    return QApplication.instance() or QApplication([])


def test_director_panel_creates_and_edits_a_persisted_draft(application, tmp_path) -> None:
    assert application is not None
    settings = AppSettings(data_dir=tmp_path)
    store = TaskStore(tmp_path / "studio.sqlite3")
    panel = DirectorPanel(store, lambda: settings, lambda: None)
    panel.brief.setPlainText("A 30-second film about a sustainable energy startup.")

    panel.create_plan()

    plan = store.get_director_plan(panel.current_plan_id)
    assert plan is not None
    assert len(plan.shots) == 6
    assert panel.shot_table.rowCount() == 6
    assert not panel.approve_button.isEnabled()
    assert "no ComfyUI image workflow" in panel.dependency_status.text()

    panel.prompt_editor.setPlainText("A user-edited establishing shot prompt.")
    panel._save_selected_prompt()

    updated = store.get_director_plan(plan.plan_id)
    assert updated is not None
    assert updated.shots[0].prompt == "A user-edited establishing shot prompt."
    assert updated.shots[0].prompt_version == 2
    assert updated.generation_jobs[0].prompt == updated.shots[0].prompt


def test_director_panel_keeps_explicit_timed_beats(application, tmp_path) -> None:
    settings = AppSettings(data_dir=tmp_path)
    store = TaskStore(tmp_path / "studio.sqlite3")
    panel = DirectorPanel(store, lambda: settings, lambda: None)
    panel.brief.setPlainText(
        "Product: matte-black headphones.\n"
        "Macro hinge unfolds (0–5s).\n"
        "Commuter enters the subway (5–14s).\n"
        "Neon crosswalk in rain (14–23s).\n"
        "Studio hero shot (23–30s)."
    )
    panel.duration.setValue(30)
    panel.frame_rate.setCurrentIndex(panel.frame_rate.findText("30 fps"))

    panel.create_plan()

    saved = store.get_director_plan(panel.current_plan_id)
    assert saved is not None
    assert panel.shot_table.rowCount() == 4
    assert [(shot.start_frame, shot.end_frame) for shot in saved.shots] == [
        (0, 150),
        (150, 420),
        (420, 690),
        (690, 900),
    ]
    assert saved.visual_beats[0].description == "Macro hinge unfolds"
    panel.close()


def test_soundtrack_selection_is_persisted(application, tmp_path, monkeypatch) -> None:
    settings = AppSettings(data_dir=tmp_path)
    store = TaskStore(tmp_path / "studio.sqlite3")
    panel = DirectorPanel(store, lambda: settings, lambda: None)
    panel.brief.setPlainText("A short product video.")
    panel.create_plan()
    soundtrack = tmp_path / "music.wav"
    soundtrack.write_bytes(b"audio test")
    monkeypatch.setattr(
        "ai_production_pipeline_studio.director_ui.QFileDialog.getOpenFileName",
        lambda *_args, **_kwargs: (str(soundtrack), "Audio files"),
    )
    monkeypatch.setattr(
        "ai_production_pipeline_studio.director_ui.probe_media_file",
        lambda *_args, **_kwargs: {"has_audio": True},
    )

    panel._select_soundtrack()
    selected = store.get_director_plan(panel.current_plan_id)
    assert selected is not None
    assert selected.soundtrack_path == str(soundtrack.resolve())
    assert selected.export_spec.audio_requested is True
    assert panel.soundtrack_path.text() == str(soundtrack.resolve())

    panel._clear_soundtrack()
    cleared = store.get_director_plan(panel.current_plan_id)
    assert cleared is not None
    assert cleared.soundtrack_path is None
    assert cleared.export_spec.audio_requested is False
    panel.close()


def test_saved_plan_picker_updates_shot_table(application, tmp_path) -> None:
    settings = AppSettings(data_dir=tmp_path)
    store = TaskStore(tmp_path / "studio.sqlite3")
    registry = ActionRegistry()
    panel = DirectorPanel(store, lambda: settings, lambda: None, action_registry=registry)
    panel.brief.setPlainText("A film about ocean conservation.")
    panel.create_button.click()
    first_plan_id = panel.current_plan_id
    panel.brief.setPlainText("A film about renewable energy.")
    panel.create_button.click()
    second_plan_id = panel.current_plan_id

    assert panel.plan_picker.count() == 2
    panel.plan_picker.setCurrentIndex(1)
    panel.plan_picker.setCurrentIndex(0)

    assert panel.current_plan_id == panel.plan_picker.currentData()
    assert panel.current_plan_id in {first_plan_id, second_plan_id}
    assert panel.shot_table.rowCount() == 6
    assert registry.last_outcome is not None
    assert registry.last_outcome["action_id"] == "director.select_saved_plan"
    panel.close()


def test_storyboard_approval_requires_live_preflight(application, tmp_path) -> None:
    settings = AppSettings(data_dir=tmp_path)
    panel = DirectorPanel(
        TaskStore(tmp_path / "studio.sqlite3"),
        lambda: settings,
        lambda: None,
        action_registry=ActionRegistry(),
    )

    assert not panel.approve_button.isEnabled()
    assert "no ComfyUI image workflow is configured" in panel.dependency_status.text()
    panel.close()


def test_image_preflight_uses_workflow_prompt_bindings(
    tmp_path,
    monkeypatch,
) -> None:
    image_workflow = tmp_path / "image_workflow.json"
    image_workflow.write_text(
        """{
          "workflow": {
            "1": {"class_type": "CLIPTextEncode", "inputs": {"text": "positive"}}
          },
          "prompt_inputs": {
            "positive": {"node_id": "1", "input": "text"}
          },
          "output_type": "image"
        }""",
        encoding="utf-8",
    )
    settings = AppSettings(
        data_dir=tmp_path,
        comfyui_image_workflow_file=image_workflow,
    )
    monkeypatch.setattr(
        ComfyUIClient,
        "health_check",
        lambda _client: ComfyUIHealth(True, "Connected"),
    )
    monkeypatch.setattr(ComfyUIClient, "validate_workflow", lambda _client, _workflow: [])

    outcome = json.loads(StudioWindow._director_workflow_preflight(settings, "image"))

    assert outcome["ready"] is True
    assert "output type is image" in outcome["detail"]


def test_director_routes_storyboard_images_to_image_workflow(
    application,
    tmp_path,
    monkeypatch,
) -> None:
    image_workflow = tmp_path / "image_workflow.json"
    image_workflow.write_text(
        """{
          "workflow": {
            "1": {"class_type": "CLIPTextEncode", "inputs": {"text": "positive"}}
          },
          "prompt_inputs": {
            "positive": {"node_id": "1", "input": "text"}
          },
          "output_type": "image"
        }""",
        encoding="utf-8",
    )
    video_workflow = tmp_path / "video_workflow.json"
    video_workflow.write_text(
        """{
          "workflow": {
            "1": {"class_type": "TextEncode", "inputs": {"text": "positive"}},
            "2": {"class_type": "VideoSampler", "inputs": {"length": 81, "fps": 24}}
          },
          "prompt_inputs": {
            "positive": {"node_id": "1", "input": "text"}
          },
          "output_type": "video",
          "video_inputs": {
            "frame_count": {"node_id": "2", "input": "length"},
            "frame_rate": {"node_id": "2", "input": "fps"}
          }
        }""",
        encoding="utf-8",
    )
    settings = AppSettings(
        data_dir=tmp_path,
        comfyui_image_workflow_file=image_workflow,
        comfyui_video_workflow_file=video_workflow,
        comfyui_positive_prompt_node_id="6",
        comfyui_positive_prompt_input="text",
        comfyui_negative_prompt_node_id="7",
        comfyui_negative_prompt_input="text",
    )
    store = TaskStore(tmp_path / "studio.sqlite3")
    panel = DirectorPanel(store, lambda: settings, lambda: None)
    panel.generation_output.setCurrentIndex(panel.generation_output.findData("image"))
    panel.refresh_dependency_status()
    assert panel.approve_button.isEnabled()
    assert "storyboard images" in panel.approve_button.text()

    panel.brief.setPlainText("A concise storyboard for a local image generation test.")
    panel.create_plan()
    plan_id = panel.current_plan_id
    assert plan_id is not None
    monkeypatch.setattr(
        "ai_production_pipeline_studio.director_ui.QMessageBox.question",
        lambda *_args, **_kwargs: QMessageBox.StandardButton.Yes,
    )
    panel.complete_preflight(
        plan_id,
        ready=True,
        detail="Image workflow validated.",
        output_type="image",
    )

    queued_plan = store.get_director_plan(plan_id)
    tasks = store.list_tasks()
    assert queued_plan is not None
    assert len(tasks) == len(queued_plan.shots)
    assert all(task.kind is TaskKind.COMFYUI_GENERATION for task in tasks)
    assert all(task.expected_frame_count is None for task in tasks)
    assert queued_plan.workflow_requirements[0].name == "ComfyUI image storyboard workflow"
    assert [job.task for job in queued_plan.generation_jobs] == [
        "storyboard_image"
    ] * len(queued_plan.shots)
    panel.close()


def test_video_workflow_queues_one_exact_frame_count_task_per_shot(
    application,
    tmp_path,
    monkeypatch,
) -> None:
    workflow_file = tmp_path / "video_workflow.json"
    workflow_file.write_text(
        """{
          "workflow": {
            "1": {"class_type": "TextEncode", "inputs": {"text": "positive"}},
            "2": {"class_type": "VideoSampler", "inputs": {"length": 81, "fps": 24}}
          },
          "prompt_inputs": {
            "positive": {"node_id": "1", "input": "text"}
          },
          "output_type": "video",
          "video_inputs": {
            "frame_count": {"node_id": "2", "input": "length"},
            "frame_rate": {"node_id": "2", "input": "fps"}
          }
        }""",
        encoding="utf-8",
    )
    settings = AppSettings(
        data_dir=tmp_path,
        comfyui_workflow_file=workflow_file,
        comfyui_positive_prompt_node_id="1",
        comfyui_positive_prompt_input="text",
    )
    store = TaskStore(tmp_path / "studio.sqlite3")
    panel = DirectorPanel(store, lambda: settings, lambda: None)
    panel.brief.setPlainText(
        "A product video.\n"
        "Macro hinge (0-5s).\n"
        "Subway commute (5-14s).\n"
        "Rainy crosswalk (14-23s).\n"
        "Studio hero (23-30s)."
    )
    panel.duration.setValue(30)
    panel.frame_rate.setCurrentIndex(panel.frame_rate.findText("30 fps"))
    panel.create_plan()
    plan_id = panel.current_plan_id
    assert plan_id is not None
    monkeypatch.setattr(
        "ai_production_pipeline_studio.director_ui.QMessageBox.question",
        lambda *_args, **_kwargs: QMessageBox.StandardButton.Yes,
    )

    panel.complete_preflight(plan_id, ready=True, detail="Video workflow validated.")

    queued_plan = store.get_director_plan(plan_id)
    tasks = store.list_tasks()
    assert queued_plan is not None
    assert len(tasks) == 7  # Beats over five seconds are split.
    assert [task.kind for task in tasks] == [TaskKind.COMFYUI_VIDEO_GENERATION] * 7
    tasks_by_id = {task.task_id: task for task in tasks}
    assert [
        tasks_by_id[shot.task_id].expected_frame_count
        for shot in queued_plan.shots
        if shot.task_id is not None
    ] == [150, 135, 135, 135, 135, 105, 105]
    assert [job.task for job in queued_plan.generation_jobs] == ["video_clip"] * 7
    assert queued_plan.workflow_requirements[0].name == "ComfyUI video-generation workflow"
    assert next(
        item for item in queued_plan.workflow_requirements
        if item.name == "Video-generation backend"
    ).status == "ready"
    artifacts_by_task_id = {}
    for shot in queued_plan.shots:
        assert shot.task_id is not None
        task = store.get_task(shot.task_id)
        assert task is not None
        output = tmp_path / f"{shot.shot_id}.mp4"
        output.write_bytes(b"verified test video")
        artifacts_by_task_id[task.task_id] = output
        store.transition(task.task_id, TaskStatus.PLANNING, message="test claim")
        store.transition(task.task_id, TaskStatus.READY, message="test ready")
        store.transition(task.task_id, TaskStatus.RUNNING, message="test running")
        store.transition(
            task.task_id,
            TaskStatus.VERIFYING,
            message="test verification",
            updates={"output_artifacts": [output]},
        )
        store.transition(task.task_id, TaskStatus.COMPLETED, message="test completed")
    monkeypatch.setattr(
        "ai_production_pipeline_studio.director_ui.validate_media_tool",
        lambda *_args, **_kwargs: {"connected": True, "error": None},
    )
    panel.refresh_current_plan()
    assert panel.assemble_button.isEnabled()
    monkeypatch.setattr(
        "ai_production_pipeline_studio.director_ui.QMessageBox.exec",
        lambda dialog: QMessageBox.StandardButton.Yes,
    )
    monkeypatch.setattr(
        "ai_production_pipeline_studio.director_ui.QMessageBox.warning",
        lambda *_args, **_kwargs: None,
    )
    panel._queue_assembly()
    assert store.get_director_plan(plan_id).assembly_task_id is None

    def accept_review(dialog: QMessageBox) -> QMessageBox.StandardButton:
        checkbox = dialog.checkBox()
        assert checkbox is not None
        checkbox.setChecked(True)
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(
        "ai_production_pipeline_studio.director_ui.QMessageBox.exec",
        accept_review,
    )
    panel._queue_assembly()
    assembled_plan = store.get_director_plan(plan_id)
    assert assembled_plan is not None
    assert assembled_plan.assembly_task_id is not None
    assembly_task = store.get_task(assembled_plan.assembly_task_id)
    assert assembly_task is not None
    assert assembly_task.kind is TaskKind.VIDEO_ASSEMBLY
    assert set(assembly_task.dependencies) == set(artifacts_by_task_id)
    panel.close()


def test_qwen_plan_is_generated_asynchronously(application, tmp_path) -> None:
    settings = AppSettings(data_dir=tmp_path)
    store = TaskStore(tmp_path / "studio.sqlite3")
    panel = DirectorPanel(store, lambda: settings, lambda: None)
    panel.brief.setPlainText("A film about local renewable energy.")

    def fake_qwen(plan, **_kwargs):
        return plan.model_copy(update={"style_bible": "Qwen-generated style guide"})

    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr(
            "ai_production_pipeline_studio.director_ui.create_qwen_shot_plan",
            fake_qwen,
        )
        panel.qwen_button.click()
        assert panel._thread_pool.waitForDone(5000)
        application.processEvents()

    saved = store.get_director_plan(panel.current_plan_id)
    assert saved is not None
    assert saved.style_bible == "Qwen-generated style guide"
    assert panel.qwen_button.isEnabled()
    panel.close()


def test_open_storyboard_output(application, tmp_path) -> None:
    settings = AppSettings(data_dir=tmp_path)
    registry = ActionRegistry()
    panel = DirectorPanel(
        TaskStore(tmp_path / "studio.sqlite3"),
        lambda: settings,
        lambda: None,
        action_registry=registry,
    )
    panel.brief.setPlainText("A film about forests.")
    panel.create_button.click()
    plan = panel.store.get_director_plan(panel.current_plan_id)
    assert plan is not None
    output = tmp_path / "storyboard.png"
    output.write_bytes(b"test image")
    updated_shot = plan.shots[0].model_copy(update={"generated_assets": [str(output)]})
    updated_plan = plan.model_copy(update={"shots": [updated_shot, *plan.shots[1:]]})
    panel.store.update_director_plan(updated_plan)
    panel.refresh_plan_picker(select_plan_id=plan.plan_id)
    panel.shot_table.setCurrentCell(0, 0)

    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr(
            "ai_production_pipeline_studio.director_ui.QDesktopServices.openUrl",
            lambda *_args, **_kwargs: True,
        )
        panel.open_output_button.click()

    assert registry.last_outcome is not None
    assert registry.last_outcome["action_id"] == "director.open_shot_output"
    panel.close()
