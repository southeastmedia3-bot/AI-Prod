"""Fixes made before the next real run: settings saving, recovery and the API key."""

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from ai_production_pipeline_studio.config import (
    AppSettings,
    load_settings,
    protect_stored_api_key,
    save_settings,
)
from ai_production_pipeline_studio.desktop import SettingsDialog
from ai_production_pipeline_studio.model_routing import workflow_for_output
from ai_production_pipeline_studio.storage import TaskStore
from ai_production_pipeline_studio.tasks import ProductionTask, TaskStatus

CONFIG = Path(__file__).resolve().parents[1] / "config"
DRAFT = CONFIG / "wan2.2_ti2v_video_fast_preview_api.json"
FULL = CONFIG / "wan2.2_ti2v_video_api.json"
windows_only = pytest.mark.skipif(os.name != "nt", reason="DPAPI is a Windows facility")


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _legacy_settings(tmp_path, workflow=DRAFT) -> AppSettings:
    return AppSettings(
        data_dir=tmp_path,
        comfyui_workflow_file=workflow,
        comfyui_positive_prompt_node_id="6",
        comfyui_positive_prompt_input="text",
    )


def test_saving_untouched_paths_leaves_a_legacy_workflow_in_place(app, tmp_path) -> None:
    settings = _legacy_settings(tmp_path)
    dialog = SettingsDialog(settings)
    assert dialog.video_workflow_file.text() == str(DRAFT)

    saved = dialog.updated_settings(settings)

    assert saved == settings


def test_adding_the_other_workflow_keeps_the_legacy_one(app, tmp_path) -> None:
    settings = _legacy_settings(tmp_path)
    dialog = SettingsDialog(settings)
    dialog.image_workflow_file.setText(str(CONFIG / "qwen_image_fp8_api.json"))

    saved = dialog.updated_settings(settings)

    assert saved.comfyui_workflow_file == DRAFT
    assert workflow_for_output(saved, "video") == DRAFT
    assert saved.comfyui_video_workflow_file is None


@pytest.mark.parametrize("replacement", [str(FULL), ""])
def test_changing_the_legacy_workflow_field_replaces_it(app, tmp_path, replacement) -> None:
    settings = _legacy_settings(tmp_path)
    dialog = SettingsDialog(settings)
    dialog.video_workflow_file.setText(replacement)

    saved = dialog.updated_settings(settings)

    assert saved.comfyui_workflow_file is None
    assert saved.comfyui_video_workflow_file == (Path(replacement) if replacement else None)


def test_an_unreadable_legacy_workflow_is_not_dropped_by_saving(app, tmp_path) -> None:
    settings = _legacy_settings(tmp_path, tmp_path / "missing.json")

    saved = SettingsDialog(settings).updated_settings(settings)

    assert saved.comfyui_workflow_file == tmp_path / "missing.json"


def test_recovery_reaches_tasks_older_than_the_newest_thousand(tmp_path) -> None:
    store = TaskStore(tmp_path / "studio.sqlite3")
    old = ProductionTask(title="old", created_at=datetime.now(timezone.utc) - timedelta(days=9))
    store.add_task(old)
    store.transition(old.task_id, TaskStatus.PLANNING, message="p")
    for number in range(1001):
        store.add_task(ProductionTask(title=f"newer {number}"))

    assert store.recover_interrupted_tasks() == 1
    assert store.get_task(old.task_id).status is TaskStatus.FAILED


@windows_only
def test_the_api_key_is_encrypted_on_disk_and_read_back(tmp_path) -> None:
    path = tmp_path / "settings.json"
    settings = AppSettings(data_dir=tmp_path, qwen_api_key="sk-örtlich-secret")

    save_settings(settings, path)

    text = path.read_text(encoding="utf-8")
    assert "secret" not in text
    assert json.loads(text)["qwen_api_key"].startswith("dpapi:")
    assert load_settings(path) == settings


@windows_only
def test_a_plain_key_is_encrypted_without_touching_other_settings(tmp_path) -> None:
    path = tmp_path / "settings.json"
    original = {"data_dir": str(tmp_path), "qwen_api_key": "plain-secret", "local_api_port": 9001}
    path.write_text(json.dumps(original), encoding="utf-8")

    assert protect_stored_api_key(path) is True

    stored = json.loads(path.read_text(encoding="utf-8"))
    assert set(stored) == set(original)
    assert "plain-secret" not in stored["qwen_api_key"]
    assert load_settings(path).qwen_api_key == "plain-secret"
    assert protect_stored_api_key(path) is False


def test_an_undecryptable_key_does_not_stop_the_app(tmp_path) -> None:
    path = tmp_path / "settings.json"
    path.write_text(
        json.dumps({"data_dir": str(tmp_path), "qwen_api_key": "dpapi:bm90LXZhbGlk"}),
        encoding="utf-8",
    )

    assert load_settings(path).qwen_api_key == ""


def test_an_empty_key_stays_empty(tmp_path) -> None:
    path = tmp_path / "settings.json"
    save_settings(AppSettings(data_dir=tmp_path), path)

    assert json.loads(path.read_text(encoding="utf-8"))["qwen_api_key"] == ""
    assert protect_stored_api_key(path) is False
