"""Shots that begin with a photo or continue from the previous shot's last frame."""

import json
import os
import shutil
import subprocess
import threading
import time
from email.parser import BytesParser
from email.policy import default as email_policy
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from ai_production_pipeline_studio.actions import ActionRegistry
from ai_production_pipeline_studio.config import AppSettings
from ai_production_pipeline_studio.desktop import StudioWindow
from ai_production_pipeline_studio.director_ui import DirectorPanel
from ai_production_pipeline_studio.engine import TaskEngine
from ai_production_pipeline_studio.integrations.comfyui import (
    ComfyOutput,
    ComfyUIClient,
    ComfyUIHealth,
    load_workflow_spec,
)
from ai_production_pipeline_studio.model_routing import start_image_workflow
from ai_production_pipeline_studio.storage import TaskStore
from ai_production_pipeline_studio.tasks import ProductionTask, TaskKind, TaskStatus

CONFIG = Path(__file__).resolve().parents[1] / "config"
DRAFT = CONFIG / "wan2.2_ti2v_video_fast_preview_api.json"
FULL = CONFIG / "wan2.2_ti2v_video_api.json"
GUIDED_DRAFT = CONFIG / "wan2.2_ti2v_image_guided_fast_preview_api.json"
GUIDED_FULL = CONFIG / "wan2.2_ti2v_image_guided_video_api.json"
needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="FFmpeg is required")


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def shown(app, monkeypatch):
    """Accept confirmations; record their text and any warnings."""
    messages: dict[str, list[str]] = {"questions": [], "warnings": []}

    def question(_parent, _title, text, *_a):
        messages["questions"].append(text)
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "question", question)
    monkeypatch.setattr(
        QMessageBox, "warning", lambda _p, _t, text, *_a: messages["warnings"].append(text)
    )
    return messages


def test_each_text_workflow_pairs_with_a_start_picture_workflow(tmp_path) -> None:
    assert start_image_workflow(DRAFT) == GUIDED_DRAFT
    # Standard and full picture shots use the 14B workflow of the same level.
    assert start_image_workflow(FULL) == CONFIG / "wan2.2_i2v_14b_4step_720p_api.json"
    standard = CONFIG / "wan2.2_ti2v_video_standard_api.json"
    assert start_image_workflow(standard) == CONFIG / "wan2.2_i2v_14b_4step_api.json"
    assert start_image_workflow(GUIDED_FULL) == GUIDED_FULL
    spec = load_workflow_spec(GUIDED_DRAFT)
    assert (spec.image_input.node_id, spec.image_input.input_name) == ("59", "image")
    negative = spec.workflow[spec.negative_prompt.node_id]["inputs"]["text"]
    assert "headphones" not in negative  # The default must suit any product.
    custom = tmp_path / "custom.json"
    custom.write_bytes(DRAFT.read_bytes())
    for sibling in (GUIDED_FULL,):  # A different quality is not a match.
        shutil.copy(sibling, tmp_path / sibling.name)
    with pytest.raises(ValueError, match="starts from a picture"):
        start_image_workflow(custom)


def test_submitting_places_the_picture_name_in_the_workflow(monkeypatch) -> None:
    sent = {}
    client = ComfyUIClient("http://127.0.0.1:8188")
    spec = load_workflow_spec(GUIDED_DRAFT)
    monkeypatch.setattr(client, "validate_workflow", lambda _w: [])
    monkeypatch.setattr(
        client, "_request_json", lambda *_a, **k: sent.update(k["body"]) or {"prompt_id": "p"}
    )

    client.submit_workflow(spec.workflow, image_name="studio_start.png",
                           image_binding=spec.image_input)

    assert sent["prompt"]["59"]["inputs"]["image"] == "studio_start.png"
    assert spec.workflow["59"]["inputs"]["image"] != "studio_start.png"


def test_upload_sends_a_multipart_form_comfyui_understands(tmp_path) -> None:
    received = {}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            header = f"Content-Type: {self.headers['Content-Type']}\r\n\r\n".encode()
            message = BytesParser(policy=email_policy).parsebytes(header + body)
            for part in message.iter_parts():
                name = part.get_param("name", header="content-disposition")
                received[name] = (part.get_filename(), part.get_payload(decode=True))
            received["path"] = self.path
            reply = json.dumps({"name": "a.png", "subfolder": "studio", "type": "input"}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(reply)))
            self.end_headers()
            self.wfile.write(reply)

        def log_message(self, *_args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    picture = tmp_path / "photo.png"
    content = bytes(range(256)) * 50 + b"\r\n--tail"
    picture.write_bytes(content)
    try:
        client = ComfyUIClient(f"http://127.0.0.1:{server.server_port}")
        assert client.upload_image(picture, "a.png") == "studio/a.png"
    finally:
        server.shutdown()
        server.server_close()

    assert received["path"] == "/upload/image"
    assert received["image"] == ("a.png", content)
    assert received["type"][1] == b"input"
    assert received["overwrite"][1] == b"true"


def _panel(tmp_path):
    store = TaskStore(tmp_path / "studio.sqlite3")
    settings = AppSettings(data_dir=tmp_path / "data", comfyui_video_workflow_file=DRAFT)
    panel = DirectorPanel(store, lambda: settings, lambda: None, action_registry=ActionRegistry())
    panel.brief.setPlainText("Hero shot (0-2s).\nMacro hinge (2-4s).\nLogo moment (4-6s).")
    panel.duration.setValue(6)
    panel.create_plan()
    panel.render_quality.setCurrentIndex(panel.render_quality.findData(str(DRAFT)))
    return panel, store


def _photo(tmp_path: Path) -> Path:
    path = tmp_path / "product.png"
    image = QImage(64, 36, QImage.Format.Format_RGB32)
    image.fill(QColor("red"))
    assert image.save(str(path))
    return path


def _select(panel, row: int):
    panel.shot_table.setCurrentCell(row, 0)
    panel._select_current_shot()


def _starts_from(panel, row: int, mode: str):
    _select(panel, row)
    panel.start_picker.setCurrentIndex(panel.start_picker.findData(mode))


def _approve(panel):
    panel.complete_preflight(panel.current_plan_id, ready=True, detail="ok", output_type="video")
    return panel.store.get_director_plan(panel.current_plan_id)


def _complete(store, task_id: str, clip: Path) -> None:
    for status in (TaskStatus.PLANNING, TaskStatus.READY, TaskStatus.RUNNING,
                   TaskStatus.VERIFYING):
        store.transition(task_id, status, message="x")
    store.transition(task_id, TaskStatus.COMPLETED, message="done",
                     updates={"output_artifacts": [clip]})


def test_a_photo_is_chosen_per_shot_and_queued_with_a_guided_workflow(
    shown, tmp_path, monkeypatch
) -> None:
    panel, store = _panel(tmp_path)
    photo = _photo(tmp_path)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_a, **_k: (str(photo), ""))

    _starts_from(panel, 0, "photo")
    _starts_from(panel, 2, "previous")

    assert panel.photo_button.text() == "Choose photo…"  # Shot 3 uses no photo.
    _select(panel, 0)
    assert panel.photo_button.text() == "Photo: product.png"
    panel._request_approval()
    assert panel.pending_start_workflow() == GUIDED_DRAFT
    plan = _approve(panel)
    first, second, third = (store.get_task(shot.task_id) for shot in plan.shots)
    assert (first.workflow_file, first.start_image_path) == (GUIDED_DRAFT, photo.resolve())
    assert (second.workflow_file, second.start_image_path) == (DRAFT, None)
    assert (third.workflow_file, third.start_from_task_id) == (GUIDED_DRAFT, second.task_id)
    assert third.dependencies == [second.task_id]
    assert plan.shots[2].render_profile.startswith("Draft")
    assert "Starting from a photo: shot 1." in shown["questions"][-1]
    assert "shot 3" in shown["questions"][-1]
    assert shown["warnings"] == []


def test_cancelling_the_photo_dialog_or_continuing_the_first_shot_changes_nothing(
    shown, tmp_path, monkeypatch
) -> None:
    panel, store = _panel(tmp_path)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_a, **_k: ("", ""))

    _starts_from(panel, 0, "photo")
    _starts_from(panel, 0, "previous")

    plan = store.get_director_plan(panel.current_plan_id)
    assert plan.shots[0].start_image == "none"
    assert panel.start_picker.currentData() == "none"
    assert "no previous shot" in shown["warnings"][0]


def test_a_missing_photo_blocks_approval(shown, tmp_path, monkeypatch) -> None:
    panel, store = _panel(tmp_path)
    photo = _photo(tmp_path)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_a, **_k: (str(photo), ""))
    _starts_from(panel, 1, "photo")
    photo.unlink()

    panel._request_approval()

    assert "no longer exists" in shown["warnings"][-1]
    assert panel.pending_workflow() is None
    assert not store.list_tasks()


def test_storyboard_output_cannot_use_start_pictures(shown, tmp_path) -> None:
    panel, _store = _panel(tmp_path)
    _select(panel, 0)
    assert panel.start_picker.isEnabled()

    panel.generation_output.setCurrentIndex(panel.generation_output.findData("image"))
    _select(panel, 1)

    assert not panel.start_picker.isEnabled()


def test_the_preflight_checks_both_workflows(monkeypatch, tmp_path) -> None:
    checked = []
    monkeypatch.setattr(ComfyUIClient, "health_check", lambda _s: ComfyUIHealth(True, "ok", 1))
    monkeypatch.setattr(
        ComfyUIClient,
        "validate_workflow",
        lambda _s, workflow: checked.append(workflow) or (["LoadImage"] if "59" in workflow else []),
    )
    monkeypatch.setattr(
        "ai_production_pipeline_studio.desktop.validate_media_tool",
        lambda *_a, **_k: {"connected": True, "error": None},
    )
    settings = AppSettings(data_dir=tmp_path, comfyui_video_workflow_file=DRAFT)

    outcome = json.loads(
        StudioWindow._director_workflow_preflight(settings, "video", DRAFT, GUIDED_DRAFT)
    )

    assert len(checked) == 2
    assert outcome["ready"] is False and "LoadImage" in outcome["detail"]


def test_regenerating_a_shot_marks_the_continuation_stale_and_takes_restore_the_choice(
    shown, tmp_path
) -> None:
    panel, store = _panel(tmp_path)
    _starts_from(panel, 1, "previous")
    plan = _approve(panel)
    for number, shot in enumerate(plan.shots):
        clip = tmp_path / f"{number}.mp4"
        clip.write_bytes(b"take")
        _complete(store, shot.task_id, clip)
    panel.refresh_plan_picker(select_plan_id=plan.plan_id)
    original = plan.shots[1].task_id

    _select(panel, 0)
    panel.regenerate_button.click()
    panel.refresh_plan_picker(select_plan_id=plan.plan_id)

    assert "previous shot changed" in panel.shot_table.item(1, 4).text()
    first_new = store.get_director_plan(plan.plan_id).shots[0].task_id
    # Regenerating shot 2 waits for the new take of shot 1.
    _select(panel, 1)
    panel.regenerate_button.click()
    newest = store.get_task(store.get_director_plan(plan.plan_id).shots[1].task_id)
    assert (newest.start_from_task_id, newest.dependencies) == (first_new, [first_new])
    assert newest.workflow_file == GUIDED_DRAFT
    assert "previous shot's last frame" in shown["questions"][-1]
    assert store.claim_next_pending().task_id == first_new
    assert store.claim_next_pending() is None
    assert store.get_task(newest.task_id).status is TaskStatus.WAITING_FOR_DEPENDENCIES

    # Choosing the original take restores what it started from.
    clip = tmp_path / "newest.mp4"
    clip.write_bytes(b"take")
    for status in (TaskStatus.READY, TaskStatus.RUNNING, TaskStatus.VERIFYING):
        store.transition(first_new, status, message="x")
    store.transition(first_new, TaskStatus.COMPLETED, message="done",
                     updates={"output_artifacts": [clip]})
    assert store.claim_next_pending().task_id == newest.task_id
    for status in (TaskStatus.READY, TaskStatus.RUNNING, TaskStatus.VERIFYING):
        store.transition(newest.task_id, status, message="x")
    store.transition(newest.task_id, TaskStatus.COMPLETED, message="done",
                     updates={"output_artifacts": [clip]})
    store.set_director_shot_start(plan.plan_id, plan.shots[1].shot_id, "none", None)
    restored = store.select_director_take(plan.plan_id, plan.shots[1].shot_id, original)
    assert restored.shots[1].start_image == "previous"
    assert shown["warnings"] == []


@needs_ffmpeg
def test_the_engine_sends_the_previous_shots_last_frame(tmp_path, monkeypatch) -> None:
    source_clip = tmp_path / "previous.mp4"
    # Black for most of the clip and white at the end, so the chosen frame is unmistakable.
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=black:s=64x36:r=24",
         "-vf", "drawbox=c=white:t=fill:enable='gte(n,47)'", "-frames:v", "48",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", str(source_clip)],
        check=True,
    )
    result_clip = tmp_path / "result.mp4"
    shutil.copy(source_clip, result_clip)
    uploads, submitted = [], []
    monkeypatch.setattr(ComfyUIClient, "health_check", lambda _s: ComfyUIHealth(True, "ok", 1))
    monkeypatch.setattr(
        ComfyUIClient,
        "upload_image",
        lambda _s, path, name: uploads.append((QImage(str(path)), name)) or name,
    )
    monkeypatch.setattr(
        ComfyUIClient, "submit_workflow", lambda _s, _w, **k: submitted.append(k) or "prompt-1"
    )
    monkeypatch.setattr(ComfyUIClient, "monitor_workflow", lambda _s, *_a, **_k: {})
    monkeypatch.setattr(ComfyUIClient, "output_metadata", lambda _s, _h: [])
    monkeypatch.setattr(
        ComfyUIClient, "retrieve_outputs",
        lambda _s, _m, _d: [ComfyOutput({}, result_clip.name, result_clip)],
    )
    store = TaskStore(tmp_path / "studio.sqlite3")

    def task(**updates):
        return ProductionTask(
            title="Shot", kind=TaskKind.COMFYUI_VIDEO_GENERATION, positive_prompt="A shot",
            expected_frame_count=48, expected_frame_rate_numerator=24,
            expected_frame_rate_denominator=1, **updates,
        )

    source = task()
    store.add_task(source)
    _complete(store, source.task_id, source_clip)
    follower = task(workflow_file=GUIDED_DRAFT, start_from_task_id=source.task_id,
                    dependencies=[source.task_id])
    store.add_task(follower)
    engine = TaskEngine(store, AppSettings(data_dir=tmp_path / "data"))
    engine.start()
    try:
        deadline = time.monotonic() + 40
        while store.get_task(follower.task_id).status not in {
            TaskStatus.COMPLETED, TaskStatus.FAILED,
        }:
            assert time.monotonic() < deadline
            time.sleep(0.02)
    finally:
        engine.stop()

    done = store.get_task(follower.task_id)
    assert done.status is TaskStatus.COMPLETED, done.error_info
    picture, name = uploads[0]
    assert QColor(picture.pixel(32, 18)).lightness() > 230
    assert name == f"studio_start_{follower.task_id}.png"
    assert submitted[0]["image_name"] == name
    assert submitted[0]["image_binding"].node_id == "59"


def test_a_new_picture_is_drawn_before_the_clip_starts_from_it(shown, tmp_path) -> None:
    panel, store = _panel(tmp_path)
    _starts_from(panel, 1, "generated")
    _select(panel, 1)
    panel.picture_prompt.setText("A porcelain cup on an oak table")
    panel.picture_prompt.editingFinished.emit()

    panel._request_approval()
    keyframe = panel.pending_picture_workflow()
    assert keyframe.name == "z_image_turbo_keyframe_api.json"
    plan = _approve(panel)
    clip = store.get_task(plan.shots[1].task_id)
    drawing = store.get_task(clip.start_from_task_id)
    assert drawing.kind is TaskKind.COMFYUI_GENERATION
    assert drawing.positive_prompt == "A porcelain cup on an oak table"
    assert drawing.workflow_file == keyframe
    assert clip.dependencies == [drawing.task_id]
    assert clip.workflow_file == GUIDED_DRAFT
    assert "Drawing a new start picture first: shot 2" in shown["questions"][-1]
    assert shown["warnings"] == []

    for shot in plan.shots:
        task = store.get_task(shot.task_id)
        if task.start_from_task_id:
            _complete(store, task.start_from_task_id, _photo(tmp_path))
        _complete(store, task.task_id, tmp_path / "clip.mp4")
    panel.refresh_current_plan()
    _select(panel, 1)
    panel._regenerate_selected_shot()
    retake = store.get_director_plan(plan.plan_id).shots[1]
    redrawn = store.get_task(store.get_task(retake.task_id).start_from_task_id)
    assert redrawn.task_id != drawing.task_id
    assert redrawn.positive_prompt == drawing.positive_prompt


def test_the_engine_sends_a_drawn_picture_as_it_is(tmp_path) -> None:
    store = TaskStore(tmp_path / "studio.sqlite3")
    drawing = ProductionTask(title="picture", kind=TaskKind.COMFYUI_GENERATION)
    clip = ProductionTask(
        title="clip",
        kind=TaskKind.COMFYUI_VIDEO_GENERATION,
        start_from_task_id=drawing.task_id,
        dependencies=[drawing.task_id],
        expected_frame_count=48,
        expected_frame_rate_numerator=24,
        expected_frame_rate_denominator=1,
    )
    store.add_task(drawing)
    store.add_task(clip)
    picture = _photo(tmp_path)
    store.transition(drawing.task_id, TaskStatus.PLANNING, message="x")
    for status in (TaskStatus.READY, TaskStatus.RUNNING, TaskStatus.VERIFYING):
        store.transition(drawing.task_id, status, message="x")
    store.transition(drawing.task_id, TaskStatus.COMPLETED, message="done",
                     updates={"output_artifacts": [picture]})
    sent = []
    engine = TaskEngine(store, AppSettings(data_dir=tmp_path))
    client = type("Client", (), {"upload_image": lambda _s, path, name: sent.append(path) or name})()

    name = engine._upload_start_image(client, clip, load_workflow_spec(GUIDED_FULL))

    assert sent == [picture]
    assert name == f"studio_start_{clip.task_id}.png"


def test_planned_shots_start_from_drawn_pictures_and_parts_of_one_action_continue(
    shown, tmp_path
) -> None:
    panel, store = _panel(tmp_path)
    plan = store.get_director_plan(panel.current_plan_id)
    beats = ["a", "a", "b"]
    shots = [
        shot.model_copy(update={"visual_beat_id": beat, "picture_prompt": "A cup."})
        for shot, beat in zip(plan.shots, beats)
    ]
    planned = plan.model_copy(update={"shots": shots})

    starts = [shot.start_image for shot in panel._with_drawn_starts(planned).shots]

    assert starts == ["generated", "previous", "generated"]
    assert [s.start_image for s in panel._with_drawn_starts(plan).shots] == ["none"] * 3


def test_pictures_can_be_drawn_and_chosen_before_rendering(shown, tmp_path, monkeypatch) -> None:
    panel, store = _panel(tmp_path)
    _starts_from(panel, 0, "generated")
    _starts_from(panel, 2, "generated")
    _select(panel, 0)
    assert not panel.review_picture_button.isEnabled()

    panel.draw_pictures_button.click()

    plan = store.get_director_plan(panel.current_plan_id)
    first, third = (store.get_task(plan.shots[n].picture_task_id) for n in (0, 2))
    assert first.kind is TaskKind.COMFYUI_GENERATION
    assert first.seed == third.seed  # One look for the whole plan.
    assert plan.shots[1].picture_task_id is None
    assert not any(shot.task_id for shot in plan.shots)  # No video was queued.
    assert "(drawing)" in panel.shot_table.item(0, 4).text()

    picture = _photo(tmp_path)
    _complete(store, first.task_id, picture)
    panel.refresh_plan_picker(select_plan_id=plan.plan_id)
    _select(panel, 0)
    assert "ready to review" in panel.shot_table.item(0, 4).text()

    monkeypatch.setattr(panel, "_ask_picture_verdict", lambda _p: "again")
    panel.review_picture_button.click()
    redrawn = store.get_task(
        store.get_director_plan(plan.plan_id).shots[0].picture_task_id
    )
    assert redrawn.task_id != first.task_id and redrawn.seed is None

    _complete(store, redrawn.task_id, picture)
    panel.refresh_plan_picker(select_plan_id=plan.plan_id)
    _select(panel, 0)
    monkeypatch.setattr(panel, "_ask_picture_verdict", lambda _p: "use")
    panel.review_picture_button.click()

    chosen = store.get_director_plan(plan.plan_id).shots[0]
    assert (chosen.start_image, chosen.start_image_path) == ("photo", str(picture.resolve()))
    assert shown["warnings"] == []
