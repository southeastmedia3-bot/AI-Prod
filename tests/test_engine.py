import os
import shutil
import threading
import time
from unittest.mock import patch

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication, QMessageBox, QPushButton

from ai_production_pipeline_studio.config import AppSettings
from ai_production_pipeline_studio.desktop import StudioWindow
from ai_production_pipeline_studio.director import (
    DirectorPlanStatus,
    ShotStatus,
    build_production_plan,
)
from ai_production_pipeline_studio.engine import TaskEngine
from ai_production_pipeline_studio.integrations.blender import (
    BlenderInstallation,
    BlenderTaskResult,
)
from ai_production_pipeline_studio.integrations.comfyui import (
    ComfyJobState,
    ComfyJobUpdate,
    ComfyOutput,
    ComfyUIClient,
    ComfyUIHealth,
    ComfyUIUnavailableError,
)
from ai_production_pipeline_studio.storage import TaskStore
from ai_production_pipeline_studio.tasks import ProductionTask, TaskKind, TaskStatus


def _action_button(window: StudioWindow, action_id: str) -> QPushButton:
    return next(
        button
        for button in window.findChildren(QPushButton)
        if button.property("action_id") == action_id
    )


def test_add_task_ui_action(tmp_path) -> None:
    application = QApplication.instance() or QApplication([])
    window = StudioWindow(AppSettings(data_dir=tmp_path), start_services=False)
    with (
        patch(
            "PySide6.QtWidgets.QInputDialog.getItem",
            return_value=("Blender starter scene", True),
        ),
        patch(
            "PySide6.QtWidgets.QInputDialog.getMultiLineText",
            return_value=("Create a starter scene.", True),
        ),
    ):
        _action_button(window, "jobs.add").click()

    tasks = window.store.list_tasks()
    assert len(tasks) == 1
    assert tasks[0].title == "Create a starter scene."
    assert window.action_registry.last_outcome is not None
    assert window.action_registry.last_outcome["action_id"] == "jobs.add"
    application.processEvents()
    window.close()


def test_add_blender_campaign_task_ui_action(tmp_path) -> None:
    application = QApplication.instance() or QApplication([])
    window = StudioWindow(AppSettings(data_dir=tmp_path), start_services=False)
    with (
        patch(
            "PySide6.QtWidgets.QInputDialog.getItem",
            side_effect=[
                ("Blender CGI headphones campaign (30s)", True),
                ("Draft — 960×540, faster review", True),
            ],
        ),
        patch(
            "PySide6.QtWidgets.QMessageBox.question",
            return_value=QMessageBox.StandardButton.Yes,
        ),
    ):
        _action_button(window, "jobs.add").click()

    tasks = window.store.list_tasks()
    assert len(tasks) == 1
    assert tasks[0].kind is TaskKind.BLENDER_CG_CAMPAIGN
    assert tasks[0].campaign_profile == "draft"
    assert tasks[0].title == "Headphones CGI campaign"
    assert "960x540" in tasks[0].description
    assert "Custom briefs" in tasks[0].description
    application.processEvents()
    window.close()


def test_retry_task_ui_action(tmp_path) -> None:
    application = QApplication.instance() or QApplication([])
    window = StudioWindow(AppSettings(data_dir=tmp_path), start_services=False)
    task = ProductionTask(title="Retry this task", status=TaskStatus.FAILED)
    window.store.add_task(task)
    window.refresh_tasks()
    window.task_table.selectRow(0)
    _action_button(window, "jobs.retry_selected").click()

    updated = window.store.get_task(task.task_id)
    assert updated is not None
    assert updated.status is TaskStatus.PENDING
    assert updated.retry_count == 1
    application.processEvents()
    window.close()


def test_cancel_task_ui_action(tmp_path) -> None:
    application = QApplication.instance() or QApplication([])
    window = StudioWindow(AppSettings(data_dir=tmp_path), start_services=False)
    task = ProductionTask(title="Cancel this task")
    window.store.add_task(task)
    window.refresh_tasks()
    window.task_table.selectRow(0)
    _action_button(window, "jobs.cancel_selected").click()

    updated = window.store.get_task(task.task_id)
    assert updated is not None
    assert updated.status is TaskStatus.CANCELLED
    application.processEvents()
    window.close()


def test_task_selection_updates_details(tmp_path) -> None:
    application = QApplication.instance() or QApplication([])
    window = StudioWindow(AppSettings(data_dir=tmp_path), start_services=False)
    task = ProductionTask(title="Inspect this task", description="A persisted brief.")
    window.store.add_task(task)
    window.refresh_tasks()
    window.task_table.selectRow(0)

    assert "A persisted brief." in window.task_details.toPlainText()
    assert window.action_registry.last_outcome is not None
    assert window.action_registry.last_outcome["action_id"] == "jobs.select_task"
    application.processEvents()
    window.close()


def test_engine_executes_and_persists_a_blender_task(tmp_path, monkeypatch) -> None:
    executable = tmp_path / "blender.exe"
    executable.touch()

    monkeypatch.setattr(
        "ai_production_pipeline_studio.engine.find_blender",
        lambda _: executable,
    )
    monkeypatch.setattr(
        "ai_production_pipeline_studio.engine.inspect_blender",
        lambda _: BlenderInstallation(executable, "5.2.1"),
    )

    def run_blender(
        actual_executable,
        output_root,
        task_id,
        title,
        *,
        timeout_seconds=180,
        cancel_event=None,
        on_saved=None,
    ):
        assert actual_executable == executable
        assert timeout_seconds > 0
        assert cancel_event is None or not cancel_event.is_set()
        output_directory = output_root / task_id
        output_directory.mkdir(parents=True, exist_ok=True)
        actual_artifact = output_directory / f"{title}.blend"
        actual_artifact.write_bytes(b"BLENDER test file")
        if on_saved:
            on_saved(actual_artifact)
        return BlenderTaskResult(actual_artifact, "verified by test fake")

    monkeypatch.setattr(
        "ai_production_pipeline_studio.engine.create_starter_scene",
        run_blender,
    )

    store = TaskStore(tmp_path / "studio.sqlite3")
    task = ProductionTask(title="New shot", description="Create a new shot")
    store.add_task(task)
    engine = TaskEngine(store, AppSettings(data_dir=tmp_path / "data"))
    engine.start()
    engine.wake()
    deadline = time.monotonic() + 5
    try:
        while time.monotonic() < deadline:
            persisted = store.get_task(task.task_id)
            if persisted is not None and persisted.status is TaskStatus.COMPLETED:
                break
            time.sleep(0.02)
    finally:
        engine.stop()

    persisted = store.get_task(task.task_id)
    assert persisted is not None
    assert persisted.status is TaskStatus.COMPLETED
    assert persisted.progress == 100
    assert persisted.output_artifacts == [
        tmp_path / "data" / "output" / task.task_id / "New shot.blend"
    ]
    assert {event["message"].split(":")[0] for event in store.list_events(task.task_id)} >= {
        "pending -> planning",
        "planning -> ready",
        "ready -> running",
        "running -> verifying",
        "verifying -> completed",
    }


@pytest.mark.parametrize(
    ("frame_count", "profile", "width", "height"),
    [(900, "final", 1920, 1080), (900, "draft", 960, 540), (899, "final", 1920, 1080)],
)
def test_engine_validates_and_persists_blender_campaign(
    tmp_path,
    monkeypatch,
    frame_count,
    profile,
    width,
    height,
) -> None:
    blender = tmp_path / "blender.exe"
    ffmpeg = tmp_path / "ffmpeg.exe"
    ffprobe = tmp_path / "ffprobe.exe"
    for executable in (blender, ffmpeg, ffprobe):
        executable.touch()
    monkeypatch.setattr(
        "ai_production_pipeline_studio.engine.find_blender",
        lambda _: blender,
    )
    monkeypatch.setattr(
        "ai_production_pipeline_studio.engine.inspect_blender",
        lambda _: BlenderInstallation(blender, "5.2.1"),
    )
    monkeypatch.setattr(
        "ai_production_pipeline_studio.engine.find_media_executable",
        lambda name, _: ffmpeg if name == "ffmpeg" else ffprobe,
    )

    def render_campaign(_blender, output, _ffmpeg, **kwargs):
        assert kwargs["timeout_seconds"] == 3600
        assert kwargs["width"] == width
        assert kwargs["height"] == height
        kwargs["on_progress"](450)
        kwargs["on_progress"](900)
        kwargs["on_status"]("encoding")
        kwargs["on_status"]("encoded")
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(b"mp4 test")
        output.with_suffix(".blend").write_bytes(b"blend test")
        return BlenderTaskResult(output, "campaign render log")

    monkeypatch.setattr(
        "ai_production_pipeline_studio.engine.render_headphones_cg_campaign",
        render_campaign,
    )
    monkeypatch.setattr(
        "ai_production_pipeline_studio.engine.probe_media_file",
        lambda *_args, **_kwargs: {
            "has_video": True,
            "has_audio": False,
            "frame_count": frame_count,
            "width": width,
            "height": height,
            "frame_rate": 30.0,
            "video_codec": "h264",
            "file_size": 1024,
            "video_streams": [{}],
            "duration_seconds": 30.0,
        },
    )
    monkeypatch.setattr(
        "ai_production_pipeline_studio.engine.subprocess.run",
        lambda *_args, **_kwargs: type(
            "Completed",
            (),
            {"returncode": 0, "stdout": "", "stderr": ""},
        )(),
    )

    store = TaskStore(tmp_path / "studio.sqlite3")
    task = ProductionTask(
        title="Headphones CGI campaign",
        kind=TaskKind.BLENDER_CG_CAMPAIGN,
        campaign_profile=profile,
    )
    store.add_task(task)
    engine = TaskEngine(
        store,
        AppSettings(
            data_dir=tmp_path / "data",
            blender_campaign_timeout_seconds=3600,
        ),
    )
    engine.start()
    engine.wake()
    deadline = time.monotonic() + 5
    expected_status = TaskStatus.COMPLETED if frame_count == 900 else TaskStatus.FAILED
    try:
        while time.monotonic() < deadline:
            persisted = store.get_task(task.task_id)
            if persisted is not None and persisted.status is expected_status:
                break
            time.sleep(0.02)
    finally:
        engine.stop()

    persisted = store.get_task(task.task_id)
    assert persisted is not None
    assert persisted.status is expected_status
    assert any(
        "Rendered Blender frame 900/900" in event["message"]
        for event in store.list_events(task.task_id)
    )
    assert any(
        "Encoding H.264 MP4 with FFmpeg" in event["message"]
        for event in store.list_events(task.task_id)
    )
    if frame_count == 900:
        assert persisted.progress == 100
        assert persisted.output_artifacts == [
            tmp_path
            / "data"
            / "output"
            / "blender-campaigns"
            / task.task_id
            / f"headphones-cg-campaign-{profile}.mp4",
            tmp_path
            / "data"
            / "output"
            / "blender-campaigns"
            / task.task_id
            / f"headphones-cg-campaign-{profile}.blend",
        ]
    else:
        assert f"{profile} video metadata validation failed" in (persisted.error_info or "")


def test_engine_waits_for_comfyui_instead_of_claiming_generation(
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        "ai_production_pipeline_studio.engine.ComfyUIClient.health_check",
        lambda _: (_ for _ in ()).throw(
            ComfyUIUnavailableError("connection refused", category="connection_refused")
        ),
    )
    store = TaskStore(tmp_path / "studio.sqlite3")
    task = ProductionTask(
        title="Generate image",
        description="Generate image in ComfyUI",
        kind=TaskKind.COMFYUI_GENERATION,
    )
    store.add_task(task)
    engine = TaskEngine(store, AppSettings(data_dir=tmp_path / "data"))
    engine.start()
    engine.wake()
    deadline = time.monotonic() + 5
    try:
        while time.monotonic() < deadline:
            persisted = store.get_task(task.task_id)
            if persisted is not None and persisted.status is TaskStatus.WAITING_FOR_SERVICE:
                break
            time.sleep(0.02)
    finally:
        engine.stop()

    persisted = store.get_task(task.task_id)
    assert persisted is not None
    assert persisted.status is TaskStatus.WAITING_FOR_SERVICE
    assert "connection refused" in (persisted.error_info or "")


def test_engine_persists_comfyui_job_and_registered_output(tmp_path, monkeypatch) -> None:
    workflow_file = tmp_path / "workflow.json"
    workflow_file.write_text(
        """{
          "workflow": {
            "1": {"class_type": "CLIPTextEncode", "inputs": {"text": "positive"}},
            "2": {"class_type": "CLIPTextEncode", "inputs": {"text": "negative"}}
          },
          "prompt_inputs": {
            "positive": {"node_id": "1", "input": "text"},
            "negative": {"node_id": "2", "input": "text"}
          }
        }""",
        encoding="utf-8",
    )
    settings = AppSettings(
        data_dir=tmp_path / "data",
        comfyui_image_workflow_file=workflow_file,
        comfyui_positive_prompt_node_id="6",
        comfyui_positive_prompt_input="text",
        comfyui_negative_prompt_node_id="7",
        comfyui_negative_prompt_input="text",
    )
    artifact = tmp_path / "assets" / "frame.png"
    artifact.parent.mkdir(parents=True)
    image = QImage(2, 2, QImage.Format.Format_RGB32)
    image.fill(QColor("blue"))
    assert image.save(str(artifact), "PNG")
    metadata = [{"filename": "frame.png", "subfolder": "", "type": "output"}]

    def health_check(client):
        assert isinstance(client, ComfyUIClient)
        return ComfyUIHealth(True, "Connected")

    def submit_workflow(client, workflow, **kwargs):
        assert isinstance(client, ComfyUIClient)
        assert kwargs["positive_prompt"] == "A blue mug"
        assert kwargs["negative_prompt"] == "blurry"
        assert kwargs["positive_binding"].node_id == "1"
        assert kwargs["negative_binding"].node_id == "2"
        assert workflow["1"]["inputs"]["text"] == "positive"
        return "prompt-123"

    monkeypatch.setattr(
        "ai_production_pipeline_studio.engine.ComfyUIClient.health_check",
        health_check,
    )
    monkeypatch.setattr(
        "ai_production_pipeline_studio.engine.ComfyUIClient.submit_workflow",
        submit_workflow,
    )

    def monitor(self, prompt_id, *, on_update, **kwargs):
        assert isinstance(self, ComfyUIClient)
        assert kwargs["timeout_seconds"] > 0
        assert prompt_id == "prompt-123"
        on_update(ComfyJobUpdate(prompt_id, ComfyJobState.RUNNING, "Running", 45))
        on_update(ComfyJobUpdate(prompt_id, ComfyJobState.COMPLETED, "Completed", 70))
        return {
            "outputs": {
                "3": {"images": [{"filename": "frame.png", "subfolder": "", "type": "output"}]}
            }
        }

    monkeypatch.setattr(
        "ai_production_pipeline_studio.engine.ComfyUIClient.monitor_workflow",
        monitor,
    )

    def output_metadata(client, history):
        assert isinstance(client, ComfyUIClient)
        assert "outputs" in history
        return metadata

    def retrieve_outputs(client, items, destination):
        assert isinstance(client, ComfyUIClient)
        assert items == metadata
        destination.mkdir(parents=True, exist_ok=True)
        registered = destination / "frame.png"
        shutil.copyfile(artifact, registered)
        return [ComfyOutput(metadata[0], "frame.png", registered)]

    monkeypatch.setattr(
        "ai_production_pipeline_studio.engine.ComfyUIClient.output_metadata",
        output_metadata,
    )
    monkeypatch.setattr(
        "ai_production_pipeline_studio.engine.ComfyUIClient.retrieve_outputs",
        retrieve_outputs,
    )

    store = TaskStore(tmp_path / "studio.sqlite3")
    task = ProductionTask(
        title="Generate image",
        description="A blue mug",
        kind=TaskKind.COMFYUI_GENERATION,
        positive_prompt="A blue mug",
        negative_prompt="blurry",
    )
    store.add_task(task)
    engine = TaskEngine(store, settings)
    engine.start()
    engine.wake()
    deadline = time.monotonic() + 5
    try:
        while time.monotonic() < deadline:
            persisted = store.get_task(task.task_id)
            if persisted is not None and persisted.status is TaskStatus.COMPLETED:
                break
            time.sleep(0.02)
    finally:
        engine.stop()

    persisted = store.get_task(task.task_id)
    assert persisted is not None
    assert persisted.status is TaskStatus.COMPLETED
    assert persisted.remote_job_id == "prompt-123"
    assert persisted.remote_job_status == "completed"
    assert persisted.output_artifacts == [
        tmp_path
        / "data"
        / "assets"
        / "ai-production-studio"
        / task.task_id
        / "prompt-123"
        / "frame.png"
    ]
    assert persisted.output_artifacts[0].read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
    assert persisted.remote_output_metadata == metadata


@pytest.mark.parametrize(
    ("actual_frame_count", "actual_frame_rate", "expected_status", "error_text"),
    [
        (150, 30.0, TaskStatus.COMPLETED, None),
        (149, 30.0, TaskStatus.COMPLETED, None),
        (146, 30.0, TaskStatus.FAILED, "frame count does not match"),
        (150, 24.0, TaskStatus.FAILED, "frame rate does not match"),
    ],
)
def test_engine_verifies_generated_video_frames(
    tmp_path,
    monkeypatch,
    actual_frame_count,
    actual_frame_rate,
    expected_status,
    error_text,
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
        data_dir=tmp_path / "data",
        comfyui_workflow_file=workflow_file,
        comfyui_positive_prompt_node_id="1",
        comfyui_positive_prompt_input="text",
        ffprobe_executable=tmp_path / "ffprobe.exe",
    )
    metadata = [{"filename": "shot.mp4", "subfolder": "", "type": "output"}]
    artifact = tmp_path / "shot.mp4"
    artifact.write_bytes(b"video bytes")

    monkeypatch.setattr(
        "ai_production_pipeline_studio.engine.ComfyUIClient.health_check",
        lambda _client: ComfyUIHealth(True, "Connected"),
    )

    def submit_workflow(_client, workflow, **kwargs):
        assert workflow["2"]["inputs"]["length"] == 81
        assert kwargs["frame_count"] == 150
        assert kwargs["frame_count_binding"].node_id == "2"
        assert kwargs["frame_rate"] == 30.0
        assert kwargs["frame_rate_binding"].input_name == "fps"
        return "video-prompt-123"

    monkeypatch.setattr(
        "ai_production_pipeline_studio.engine.ComfyUIClient.submit_workflow",
        submit_workflow,
    )
    monkeypatch.setattr(
        "ai_production_pipeline_studio.engine.ComfyUIClient.monitor_workflow",
        lambda _client, _prompt_id, **_kwargs: {"outputs": {}},
    )
    monkeypatch.setattr(
        "ai_production_pipeline_studio.engine.ComfyUIClient.output_metadata",
        lambda _client, _history: metadata,
    )

    def retrieve_outputs(_client, _items, destination):
        destination.mkdir(parents=True, exist_ok=True)
        local_video = destination / "shot.mp4"
        shutil.copyfile(artifact, local_video)
        return [ComfyOutput(metadata[0], "shot.mp4", local_video)]

    monkeypatch.setattr(
        "ai_production_pipeline_studio.engine.ComfyUIClient.retrieve_outputs",
        retrieve_outputs,
    )
    monkeypatch.setattr(
        "ai_production_pipeline_studio.engine.probe_media_file",
        lambda _path, **_kwargs: {
            "has_video": True,
            "frame_count": actual_frame_count,
            "frame_rate": actual_frame_rate,
        },
    )

    def normalize_clip(source, *, expected_frame_count, **_kwargs):
        frame_count = actual_frame_count
        if actual_frame_count == 149:
            source = source.with_name("shot.validated.mp4")
            source.write_bytes(b"normalized video bytes")
            frame_count = expected_frame_count
        return {
            "path": str(source),
            "has_video": True,
            "frame_count": frame_count,
            "frame_rate": actual_frame_rate,
        }

    monkeypatch.setattr(
        "ai_production_pipeline_studio.engine.normalize_video_clip",
        normalize_clip,
    )

    store = TaskStore(tmp_path / "studio.sqlite3")
    task = ProductionTask(
        title="Generate video shot",
        kind=TaskKind.COMFYUI_VIDEO_GENERATION,
        positive_prompt="A rainy street at night",
        expected_frame_count=150,
        expected_frame_rate_numerator=30,
        expected_frame_rate_denominator=1,
    )
    store.add_task(task)
    engine = TaskEngine(store, settings)
    engine.start()
    engine.wake()
    deadline = time.monotonic() + 5
    try:
        while time.monotonic() < deadline:
            persisted = store.get_task(task.task_id)
            if persisted is not None and persisted.status in {
                TaskStatus.COMPLETED,
                TaskStatus.FAILED,
            }:
                break
            time.sleep(0.02)
    finally:
        engine.stop()

    persisted = store.get_task(task.task_id)
    assert persisted is not None
    assert persisted.status is expected_status
    if expected_status is TaskStatus.FAILED:
        assert error_text in (persisted.error_info or "")
    else:
        assert persisted.output_artifacts[0].suffix == ".mp4"
        assert any("150 frames at 30 fps" in line for line in persisted.logs)


def test_engine_assembles_and_persists_final_director_video(tmp_path, monkeypatch) -> None:
    store = TaskStore(tmp_path / "studio.sqlite3")
    plan = build_production_plan(
        brief="A five second product film.",
        duration_seconds=5,
        frame_rate_numerator=30,
        frame_rate_denominator=1,
    )
    store.add_director_plan(plan)
    shot = plan.shots[0]
    source_clip = tmp_path / "shot.mp4"
    source_clip.write_bytes(b"generated video clip")
    video_task = ProductionTask(
        title="Generated shot",
        kind=TaskKind.COMFYUI_VIDEO_GENERATION,
        expected_frame_count=shot.duration_frames,
        expected_frame_rate_numerator=30,
        expected_frame_rate_denominator=1,
    )
    store.add_task(video_task)
    store.transition(video_task.task_id, TaskStatus.PLANNING, message="test claim")
    store.transition(video_task.task_id, TaskStatus.READY, message="test ready")
    store.transition(video_task.task_id, TaskStatus.RUNNING, message="test running")
    store.transition(
        video_task.task_id,
        TaskStatus.VERIFYING,
        message="test output verified",
        updates={"output_artifacts": [source_clip]},
    )
    store.transition(video_task.task_id, TaskStatus.COMPLETED, message="test complete")
    completed_shot = shot.model_copy(
        update={
            "status": ShotStatus.COMPLETED,
            "task_id": video_task.task_id,
            "generated_assets": [str(source_clip)],
        }
    )
    completed_job = plan.generation_jobs[0].model_copy(
        update={"task": "video_clip", "status": TaskStatus.COMPLETED.value, "task_id": video_task.task_id}
    )
    generated_plan = plan.model_copy(
        update={
            "status": DirectorPlanStatus.SHOTS_GENERATED,
            "shots": [completed_shot],
            "generation_jobs": [completed_job],
        }
    )
    store.update_director_plan(generated_plan)
    assembly_task = ProductionTask(
        title="Assemble final video",
        kind=TaskKind.VIDEO_ASSEMBLY,
        director_plan_id=plan.plan_id,
        dependencies=[video_task.task_id],
    )
    store.queue_director_assembly(generated_plan, assembly_task)
    claimed = store.claim_next_pending()
    assert claimed is not None
    assert claimed.task_id == assembly_task.task_id

    final_video = tmp_path / "final.mp4"

    def fake_assemble(clips, **kwargs):
        assert clips == [(source_clip, shot.duration_frames)]
        assert kwargs["width"] == plan.export_spec.width
        assert kwargs["height"] == plan.export_spec.height
        assert kwargs["frame_rate_numerator"] == 30
        assert kwargs["total_frames"] == shot.duration_frames
        final_video.write_bytes(b"validated h264 video")
        return {
            "path": str(final_video),
            "frame_count": shot.duration_frames,
            "frame_rate": 30.0,
            "width": plan.export_spec.width,
            "height": plan.export_spec.height,
            "video_codec": "h264",
        }

    monkeypatch.setattr(
        "ai_production_pipeline_studio.engine.assemble_video_clips",
        fake_assemble,
    )
    monkeypatch.setattr(
        "ai_production_pipeline_studio.engine.probe_media_file",
        lambda *_args, **_kwargs: {"has_video": True},
    )
    engine = TaskEngine(store, AppSettings(data_dir=tmp_path / "data"))
    engine._execute(claimed, threading.Event())

    persisted_task = store.get_task(assembly_task.task_id)
    persisted_plan = store.get_director_plan(plan.plan_id)
    assert persisted_task is not None
    assert persisted_task.status is TaskStatus.COMPLETED
    assert persisted_task.output_artifacts == [final_video]
    assert persisted_plan is not None
    assert persisted_plan.status is DirectorPlanStatus.COMPLETED
    assert persisted_plan.final_video_path == str(final_video)
    assert persisted_plan.validation_checks[-1].status == "passed"


def test_engine_passes_selected_soundtrack_to_final_assembly(tmp_path, monkeypatch) -> None:
    store = TaskStore(tmp_path / "studio.sqlite3")
    plan = build_production_plan(
        brief="A five second product film.",
        duration_seconds=5,
        frame_rate_numerator=30,
        frame_rate_denominator=1,
    )
    soundtrack = tmp_path / "music.wav"
    soundtrack.write_bytes(b"audio")
    plan = plan.model_copy(update={"soundtrack_path": str(soundtrack)})
    store.add_director_plan(plan)
    shot = plan.shots[0]
    source_clip = tmp_path / "shot.mp4"
    source_clip.write_bytes(b"generated video clip")
    video_task = ProductionTask(
        title="Generated shot",
        kind=TaskKind.COMFYUI_VIDEO_GENERATION,
        expected_frame_count=shot.duration_frames,
        expected_frame_rate_numerator=30,
        expected_frame_rate_denominator=1,
    )
    store.add_task(video_task)
    for status in (
        TaskStatus.PLANNING,
        TaskStatus.READY,
        TaskStatus.RUNNING,
        TaskStatus.VERIFYING,
        TaskStatus.COMPLETED,
    ):
        store.transition(
            video_task.task_id,
            status,
            message="test shot transition",
            updates={"output_artifacts": [source_clip]} if status is TaskStatus.VERIFYING else None,
        )
    generated_plan = plan.model_copy(
        update={
            "status": DirectorPlanStatus.SHOTS_GENERATED,
            "shots": [
                shot.model_copy(
                    update={
                        "status": ShotStatus.COMPLETED,
                        "task_id": video_task.task_id,
                        "generated_assets": [str(source_clip)],
                    }
                )
            ],
            "generation_jobs": [
                plan.generation_jobs[0].model_copy(
                    update={
                        "task": "video_clip",
                        "status": TaskStatus.COMPLETED.value,
                        "task_id": video_task.task_id,
                    }
                )
            ],
        }
    )
    store.update_director_plan(generated_plan)
    assembly_task = ProductionTask(
        title="Assemble final video",
        kind=TaskKind.VIDEO_ASSEMBLY,
        director_plan_id=plan.plan_id,
        dependencies=[video_task.task_id],
    )
    store.queue_director_assembly(generated_plan, assembly_task)
    claimed = store.claim_next_pending()
    assert claimed is not None
    final_video = tmp_path / "final-with-audio.mp4"

    def fake_assemble(_clips, **kwargs):
        assert kwargs["soundtrack_path"] == soundtrack
        final_video.write_bytes(b"validated soundtracked video")
        return {
            "path": str(final_video),
            "frame_count": shot.duration_frames,
            "frame_rate": 30.0,
            "width": plan.export_spec.width,
            "height": plan.export_spec.height,
            "video_codec": "h264",
            "has_audio": True,
        }

    monkeypatch.setattr(
        "ai_production_pipeline_studio.engine.assemble_video_clips",
        fake_assemble,
    )
    monkeypatch.setattr(
        "ai_production_pipeline_studio.engine.probe_media_file",
        lambda *_args, **_kwargs: {"has_video": True},
    )
    engine = TaskEngine(store, AppSettings(data_dir=tmp_path / "data"))
    engine._execute(claimed, threading.Event())

    completed = store.get_task(assembly_task.task_id)
    persisted_plan = store.get_director_plan(plan.plan_id)
    assert completed is not None and completed.status is TaskStatus.COMPLETED
    assert persisted_plan is not None
    assert persisted_plan.soundtrack_path == str(soundtrack)
    assert persisted_plan.final_video_path == str(final_video)


def test_engine_retry_requeues_with_bounded_backoff(tmp_path) -> None:
    store = TaskStore(tmp_path / "studio.sqlite3")
    task = ProductionTask(title="Retryable shot")
    store.add_task(task)
    store.transition(
        task.task_id,
        TaskStatus.FAILED,
        message="Test failure",
        updates={"error_info": "The first attempt failed."},
    )
    engine = TaskEngine(
        store,
        AppSettings(
            data_dir=tmp_path / "data",
            task_retry_limit=1,
            task_retry_base_delay_seconds=30,
        ),
    )

    engine.retry(task.task_id)

    retried = store.get_task(task.task_id)
    assert retried is not None
    assert retried.status is TaskStatus.PENDING
    assert retried.retry_count == 1
    assert retried.error_info is None
    assert retried.next_retry_at is not None
    assert store.claim_next_pending() is None


def test_engine_enforces_retry_limit(tmp_path) -> None:
    store = TaskStore(tmp_path / "studio.sqlite3")
    task = ProductionTask(title="Retry limit task", retry_count=1)
    store.add_task(task)
    store.transition(task.task_id, TaskStatus.FAILED, message="Failure")
    engine = TaskEngine(
        store,
        AppSettings(data_dir=tmp_path / "data", task_retry_limit=1),
    )

    try:
        engine.retry(task.task_id)
    except ValueError as exc:
        assert "Retry limit reached" in str(exc)
    else:
        raise AssertionError("Retry limit was not enforced")

    persisted = store.get_task(task.task_id)
    assert persisted is not None
    assert persisted.status is TaskStatus.FAILED


def test_engine_cancels_a_pending_task(tmp_path) -> None:
    store = TaskStore(tmp_path / "studio.sqlite3")
    task = ProductionTask(title="Cancelled shot")
    store.add_task(task)
    engine = TaskEngine(store, AppSettings(data_dir=tmp_path / "data"))

    engine.cancel(task.task_id)

    cancelled = store.get_task(task.task_id)
    assert cancelled is not None
    assert cancelled.status is TaskStatus.CANCELLED
    assert cancelled.cancel_requested
