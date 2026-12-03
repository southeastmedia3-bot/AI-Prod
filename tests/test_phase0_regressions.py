"""Regression tests for defects found in the pre-development test pass."""

import importlib.util
import json
import os
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from ai_production_pipeline_studio import engine as engine_module
from ai_production_pipeline_studio.config import AppSettings
from ai_production_pipeline_studio.desktop import acquire_instance_lock
from ai_production_pipeline_studio.director import DirectorPlanStatus, build_production_plan
from ai_production_pipeline_studio.director_ui import DirectorPanel
from ai_production_pipeline_studio.engine import TaskEngine
from ai_production_pipeline_studio.graph import GraphExecutor, GraphProjectStore, connect_nodes
from ai_production_pipeline_studio.graph_editor import GraphEditorDialog
from ai_production_pipeline_studio.integrations.blender import (
    BlenderInstallation,
    BlenderTaskCancelled,
    find_blender,
)
from ai_production_pipeline_studio.integrations.comfyui import (
    ComfyUIClient,
    ComfyUIConnectionError,
)
from ai_production_pipeline_studio.local_api import LocalStudioApi
from ai_production_pipeline_studio.storage import TaskStore
from ai_production_pipeline_studio.tasks import ProductionTask, TaskKind, TaskStatus

ROOT = Path(__file__).resolve().parents[1]
VIDEO_WORKFLOW = ROOT / "config" / "wan2.2_ti2v_video_api.json"
needs_ffmpeg = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
    reason="FFmpeg is not installed",
)


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _wait_for(condition, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return False


def test_video_task_without_negative_prompt_keeps_the_workflow_default(
    tmp_path, monkeypatch
) -> None:
    workflow = json.loads(VIDEO_WORKFLOW.read_text(encoding="utf-8"))["workflow"]
    submitted: list[dict] = []

    def fake_request(_client, method, path, *, body=None, expect_json=True):
        if path == "/system_stats":
            return {"system": {}, "devices": []}
        if path == "/object_info":
            return {node["class_type"]: {} for node in workflow.values()}
        if path == "/prompt":
            submitted.append(body["prompt"])
            return {"prompt_id": "abc"}
        raise AssertionError(f"Unexpected request: {method} {path}")

    def stop_after_submit(*_args, **_kwargs):
        raise ComfyUIConnectionError("stop here", category="failed")

    monkeypatch.setattr(ComfyUIClient, "_request_json", fake_request)
    monkeypatch.setattr(ComfyUIClient, "monitor_workflow", stop_after_submit)
    store = TaskStore(tmp_path / "tasks.sqlite3")
    task = ProductionTask(
        title="shot",
        kind=TaskKind.COMFYUI_VIDEO_GENERATION,
        positive_prompt="headphones on slate",
        expected_frame_count=150,
        expected_frame_rate_numerator=30,
        expected_frame_rate_denominator=1,
    )
    store.add_task(task)
    engine = TaskEngine(
        store, AppSettings(data_dir=tmp_path, comfyui_video_workflow_file=VIDEO_WORKFLOW)
    )
    engine.start()
    try:
        assert _wait_for(lambda: store.get_task(task.task_id).status is TaskStatus.FAILED)
    finally:
        engine.stop()

    assert "stop here" in store.get_task(task.task_id).error_info
    assert submitted[0]["6"]["inputs"]["text"] == "headphones on slate"
    assert submitted[0]["7"]["inputs"]["text"] == workflow["7"]["inputs"]["text"]


def test_app_shutdown_leaves_a_running_blender_task_retryable(tmp_path, monkeypatch) -> None:
    started = threading.Event()

    def running_scene(*_args, cancel_event=None, **_kwargs):
        started.set()
        cancel_event.wait(10)
        raise BlenderTaskCancelled("stopped")

    monkeypatch.setattr(engine_module, "find_blender", lambda *_: Path("blender.exe"))
    monkeypatch.setattr(
        engine_module, "inspect_blender", lambda path: BlenderInstallation(path, "5.2")
    )
    monkeypatch.setattr(engine_module, "create_starter_scene", running_scene)
    store = TaskStore(tmp_path / "tasks.sqlite3")
    task = ProductionTask(title="long render")
    store.add_task(task)
    engine = TaskEngine(store, AppSettings(data_dir=tmp_path))
    engine.start()
    assert started.wait(5)

    engine.stop()

    stopped = store.get_task(task.task_id)
    assert stopped.status is TaskStatus.FAILED
    assert stopped.cancel_requested is False
    engine.retry(task.task_id)
    assert store.get_task(task.task_id).status is TaskStatus.PENDING


@pytest.mark.parametrize("running", [True, False])
def test_cancel_handles_empty_replies_and_interrupts_only_its_running_job(
    monkeypatch, running
) -> None:
    posts: list[tuple[str, dict]] = []

    class Reply:
        status = 200

        def __init__(self, data: bytes) -> None:
            self.data = data

        def __enter__(self):
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def read(self) -> bytes:
            return self.data

    def fake_urlopen(request, timeout):
        if request.get_method() == "POST":
            path = request.full_url.rsplit("/", 1)[-1]
            posts.append((path, json.loads(request.data)))
            return Reply(b"")
        queue = {"queue_pending": [], "queue_running": [[0, "abc"]] if running else []}
        return Reply(json.dumps(queue).encode())

    monkeypatch.setattr(
        "ai_production_pipeline_studio.integrations.comfyui.urlopen", fake_urlopen
    )

    ComfyUIClient("http://127.0.0.1:8188").cancel_prompt("abc")

    expected = [("queue", {"delete": ["abc"]})]
    if running:
        expected.append(("interrupt", {"prompt_id": "abc"}))
    assert posts == expected


@needs_ffmpeg
def test_video_nodes_added_in_the_editor_can_run_and_save(app, tmp_path) -> None:
    clip = tmp_path / "silent.mp4"
    subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
         "testsrc=size=160x90:rate=24:duration=1", "-pix_fmt", "yuv420p", str(clip)],
        check=True,
        timeout=60,
    )
    editor = GraphEditorDialog(tmp_path)
    editor.project.nodes.clear()
    editor.project.connections.clear()
    editor.scene.rebuild()
    editor._add_video_read()
    reader = editor.project.nodes[-1]
    reader.parameters.update(path=str(clip), frame_index="3")
    editor._add_video_write()
    writer = editor.project.nodes[-1]
    connect_nodes(editor.project, reader.node_id, "image", writer.node_id, "image")

    GraphExecutor(output_root=tmp_path / "out").execute(editor.project)
    saved = GraphProjectStore().save(editor.project, tmp_path / "video.aipgraph")

    reopened = GraphProjectStore().load(saved)
    assert {node.status for node in reopened.nodes} == {"completed"}
    editor.is_dirty = False


def test_a_new_graph_opens_with_its_nodes_visible(app, tmp_path) -> None:
    editor = GraphEditorDialog(tmp_path)
    editor.show()
    app.processEvents()
    visible = editor.canvas.mapToScene(editor.canvas.viewport().rect()).boundingRect()

    assert all(visible.intersects(item.sceneBoundingRect())
               for item in editor.scene.node_items.values())
    editor.close()


def test_only_one_studio_instance_per_data_directory(tmp_path) -> None:
    first = acquire_instance_lock(tmp_path)
    assert first is not None
    assert acquire_instance_lock(tmp_path) is None
    first.unlock()
    second = acquire_instance_lock(tmp_path)
    assert second is not None
    second.unlock()


def test_local_api_reports_invalid_tasks_and_refuses_a_shared_port(tmp_path) -> None:
    settings = AppSettings(data_dir=tmp_path)
    store = TaskStore(tmp_path / "tasks.sqlite3")
    engine = TaskEngine(store, settings)
    api = LocalStudioApi(settings, store, engine, port=0)
    api.start()
    try:
        port = int(api.base_url.rsplit(":", 1)[-1])
        for payload in ({"title": "   "}, {"title": "v", "kind": "comfyui_video_generation"}):
            request = urllib.request.Request(
                f"{api.base_url}/v1/tasks",
                data=json.dumps(payload).encode(),
                headers={"Authorization": f"Bearer {api.token}"},
                method="POST",
            )
            with pytest.raises(urllib.error.HTTPError) as error:
                urllib.request.urlopen(request, timeout=10)
            assert error.value.code == 400
            assert json.loads(error.value.read())["error"] == "Invalid task data"
        if os.name == "nt":
            with pytest.raises(OSError):
                LocalStudioApi(settings, store, engine, port=port).start()
    finally:
        api.stop()


def test_queued_director_plan_cannot_be_approved_again(app, tmp_path) -> None:
    store = TaskStore(tmp_path / "tasks.sqlite3")
    plan = build_production_plan(brief="Hero shot (0-2s).", duration_seconds=2)
    store.add_director_plan(plan)
    task = ProductionTask(title="shot", kind=TaskKind.COMFYUI_GENERATION)
    queued = plan.model_copy(
        update={
            "status": DirectorPlanStatus.QUEUED,
            "shots": [plan.shots[0].model_copy(update={"task_id": task.task_id})],
        }
    )
    store.queue_director_jobs(queued, [task])
    # A task waiting for ComfyUI turns the plan "blocked" while its tasks still exist.
    store.update_director_plan(queued.model_copy(update={"status": DirectorPlanStatus.BLOCKED}))
    again = ProductionTask(title="shot again", kind=TaskKind.COMFYUI_GENERATION)

    with pytest.raises(ValueError, match="already has shot tasks"):
        store.queue_director_jobs(
            queued.model_copy(
                update={"shots": [plan.shots[0].model_copy(update={"task_id": again.task_id})]}
            ),
            [again],
        )

    store.transition(task.task_id, TaskStatus.PLANNING, message="p")
    store.transition(task.task_id, TaskStatus.WAITING_FOR_SERVICE, message="w")
    panel = DirectorPanel(store, lambda: AppSettings(data_dir=tmp_path), lambda: None)
    panel.refresh_plan_picker(select_plan_id=plan.plan_id)
    assert not panel.approve_button.isEnabled()
    assert not panel.save_prompt_button.isEnabled()


def test_refresh_keeps_unsaved_prompt_edits_and_the_preflight_reason(app, tmp_path) -> None:
    store = TaskStore(tmp_path / "tasks.sqlite3")
    settings = AppSettings(data_dir=tmp_path, comfyui_video_workflow_file=VIDEO_WORKFLOW)
    panel = DirectorPanel(store, lambda: settings, lambda: None)
    panel.brief.setPlainText("Hero shot (0-2s).")
    panel.duration.setValue(2)
    panel.create_plan()
    panel.complete_preflight(
        panel.current_plan_id, ready=False, detail="ComfyUI is down", output_type="video"
    )
    panel.prompt_editor.setPlainText("my unsaved edit")

    panel.refresh_dependency_status()
    panel._display_plan(panel.current_plan_id)

    assert panel.prompt_editor.toPlainText() == "my unsaved edit"
    assert panel.dependency_status.text() == "BLOCKED — ComfyUI is down"


@needs_ffmpeg
@pytest.mark.skipif(find_blender() is None, reason="Blender is not installed")
def test_legacy_app_script_renders_a_titled_video(tmp_path) -> None:
    spec = importlib.util.spec_from_file_location("legacy_app", ROOT / "blender_studio_app.py")
    legacy = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(legacy)
    source, output, script = tmp_path / "in.mp4", tmp_path / "out.mp4", tmp_path / "render.py"
    subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
         "testsrc=size=160x90:rate=30:duration=0.5", "-pix_fmt", "yuv420p", str(source)],
        check=True,
        timeout=60,
    )
    script.write_text(
        legacy.make_blender_script(str(source), str(output), "Title", 160, 90, 30, "MEDIUM"),
        encoding="utf-8",
    )

    result = subprocess.run(
        [str(find_blender()), "-b", "--factory-startup", "--python", str(script)],
        capture_output=True,
        text=True,
        errors="replace",
        check=False,
        timeout=180,
        stdin=subprocess.DEVNULL,
    )

    assert "BLENDER_STUDIO_RENDER_COMPLETE" in result.stdout, result.stdout[-3000:]
    assert output.stat().st_size > 0
