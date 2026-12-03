import json
import os

import pytest
from pydantic import ValidationError

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QDialogButtonBox,
    QMessageBox,
    QPushButton,
)

from ai_production_pipeline_studio.actions import ActionRegistry
from ai_production_pipeline_studio.config import AppSettings, load_settings, save_settings
from ai_production_pipeline_studio.desktop import SettingsDialog, StudioWindow


@pytest.fixture(scope="module")
def application():
    return QApplication.instance() or QApplication([])


def test_comfyui_url_must_be_loopback() -> None:
    with pytest.raises(ValidationError):
        AppSettings(comfyui_base_url="http://192.168.1.20:8188")

    with pytest.raises(ValidationError, match="Qwen must bind to localhost"):
        AppSettings(qwen_base_url="http://192.168.1.20:1234/v1")


def test_settings_round_trip(tmp_path) -> None:
    path = tmp_path / "settings.json"
    settings = AppSettings(data_dir=tmp_path / "data")

    save_settings(settings, path)

    assert load_settings(path) == settings
    assert json.loads(path.read_text(encoding="utf-8"))["comfyui_base_url"] == (
        "http://127.0.0.1:8188"
    )
    assert load_settings(path).qwen_base_url == "http://127.0.0.1:1234/v1"


def test_settings_support_explicit_comfyui_startup_command(tmp_path) -> None:
    path = tmp_path / "settings.json"
    settings = AppSettings(
        data_dir=tmp_path / "data",
        comfyui_startup_executable=tmp_path / "ComfyUI.exe",
        comfyui_installation_dir=tmp_path,
        comfyui_startup_args=["--cpu", "--listen", "127.0.0.1"],
    )

    save_settings(settings, path)

    assert load_settings(path) == settings


def test_startup_executable_must_be_absolute() -> None:
    with pytest.raises(ValidationError, match="absolute path"):
        AppSettings(comfyui_startup_executable="ComfyUI.exe")


def test_settings_round_trip_preserves_video_tool_paths(tmp_path) -> None:
    path = tmp_path / "settings.json"
    settings = AppSettings(
        data_dir=tmp_path / "data",
        ffmpeg_executable=tmp_path / "ffmpeg.exe",
        ffprobe_executable=tmp_path / "ffprobe.exe",
        default_video_frame_rate=30.0,
    )

    save_settings(settings, path)

    loaded = load_settings(path)
    assert loaded == settings
    assert loaded.ffmpeg_executable == settings.ffmpeg_executable
    assert loaded.ffprobe_executable == settings.ffprobe_executable
    assert loaded.default_video_frame_rate == 30.0
    assert loaded.blender_campaign_timeout_seconds == 86400.0


def test_settings_round_trip_preserves_separate_comfyui_workflows(tmp_path) -> None:
    path = tmp_path / "settings.json"
    settings = AppSettings(
        data_dir=tmp_path / "data",
        comfyui_image_workflow_file=tmp_path / "image.json",
        comfyui_video_workflow_file=tmp_path / "video.json",
    )

    save_settings(settings, path)

    loaded = load_settings(path)
    assert loaded.comfyui_image_workflow_file == tmp_path / "image.json"
    assert loaded.comfyui_video_workflow_file == tmp_path / "video.json"


def test_settings_dialog_inputs_are_registered(application) -> None:
    registry = ActionRegistry()
    dialog = SettingsDialog(AppSettings(), action_registry=registry)

    dialog.blender_path.setText("C:\\tools\\blender.exe")

    assert registry.last_outcome is not None
    assert registry.last_outcome["action_id"] == "settings.input.blender"
    assert registry.last_outcome["result"] == "C:\\tools\\blender.exe"
    assert dialog.blender_path.property("action_id") == "settings.input.blender"
    dialog.close()


def test_settings_dialog_path_browsers(application, tmp_path) -> None:
    registry = ActionRegistry()
    dialog = SettingsDialog(AppSettings(), action_registry=registry)
    paths = {
        "settings.browse_blender": (dialog.blender_path, tmp_path / "blender.exe"),
        "settings.browse_ffmpeg": (dialog.ffmpeg_path, tmp_path / "ffmpeg.exe"),
        "settings.browse_ffprobe": (dialog.ffprobe_path, tmp_path / "ffprobe.exe"),
        "settings.browse_comfyui": (dialog.comfy_executable, tmp_path / "comfy.exe"),
        "settings.browse_image_workflow": (
            dialog.image_workflow_file,
            tmp_path / "image_workflow.json",
        ),
        "settings.browse_video_workflow": (
            dialog.video_workflow_file,
            tmp_path / "video_workflow.json",
        ),
    }

    for action_id, (field, path) in paths.items():
        button = next(
            candidate
            for candidate in dialog.findChildren(QPushButton)
            if candidate.property("action_id") == action_id
        )
        with pytest.MonkeyPatch.context() as monkeypatch:
            monkeypatch.setattr(
                "ai_production_pipeline_studio.desktop.QFileDialog.getOpenFileName",
                lambda *_args, path=path, **_kwargs: (str(path), ""),
            )
            button.click()
        assert field.text() == str(path)

    dialog.close()


def test_settings_dialog_save_cancel(application, tmp_path) -> None:
    save_dialog = SettingsDialog(AppSettings(), action_registry=ActionRegistry())
    save_button = save_dialog.findChild(QDialogButtonBox).button(
        QDialogButtonBox.StandardButton.Save
    )
    assert save_button is not None
    save_button.click()
    assert save_dialog.result() == QDialog.DialogCode.Accepted

    cancel_dialog = SettingsDialog(AppSettings(), action_registry=ActionRegistry())
    cancel_button = cancel_dialog.findChild(QDialogButtonBox).button(
        QDialogButtonBox.StandardButton.Cancel
    )
    assert cancel_button is not None
    cancel_button.click()
    assert cancel_dialog.result() == QDialog.DialogCode.Rejected

    window = StudioWindow(AppSettings(data_dir=tmp_path), start_services=False)
    ffmpeg_path = tmp_path / "ffmpeg.exe"

    def save_settings_from_dialog() -> None:
        dialog = application.activeModalWidget()
        assert isinstance(dialog, SettingsDialog)
        dialog.ffmpeg_path.setText(str(ffmpeg_path))
        buttons = dialog.findChild(QDialogButtonBox)
        assert buttons is not None
        save = buttons.button(QDialogButtonBox.StandardButton.Save)
        assert save is not None
        save.click()

    QTimer.singleShot(0, save_settings_from_dialog)
    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr(
            "ai_production_pipeline_studio.desktop.save_settings",
            lambda settings: settings,
        )
        window.preferences_action.trigger()

    assert window.settings.ffmpeg_executable == ffmpeg_path
    assert window.action_registry.last_outcome is not None
    assert window.action_registry.last_outcome["action_id"] == "settings.open_preferences"
    application.processEvents()
    window.close()


def test_diagnostic_report_copy(application, tmp_path) -> None:
    window = StudioWindow(AppSettings(data_dir=tmp_path), start_services=False)
    window.diagnostics_text.setPlainText('{"database_status": "ok"}')
    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr(
            "ai_production_pipeline_studio.desktop.QMessageBox.information",
            lambda *_args, **_kwargs: QMessageBox.StandardButton.Ok,
        )
        next(
            button
            for button in window.findChildren(QPushButton)
            if button.property("action_id") == "diagnostics.copy_report"
        ).click()

    assert QApplication.clipboard().text() == '{"database_status": "ok"}'
    assert window.action_registry.last_outcome is not None
    assert window.action_registry.last_outcome["action_id"] == "diagnostics.copy_report"
    window.close()


def test_diagnostics_refresh_action(application, tmp_path) -> None:
    window = StudioWindow(AppSettings(data_dir=tmp_path), start_services=False)
    # Let the constructor's automatic diagnostics refresh settle first; otherwise its
    # unmocked worker can finish after the mocked click and overwrite the result.
    assert window.thread_pool.waitForDone(10_000)
    application.processEvents()
    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr(
            "ai_production_pipeline_studio.desktop.collect_diagnostics",
            lambda *_args: {
                "blender": "Not found",
                "comfyui_category": "connection_refused",
                "comfyui_status": "Connection refused",
                "ffmpeg": {"connected": False},
                "ffprobe": {"connected": False},
            },
        )
        next(
            button
            for button in window.findChildren(QPushButton)
            if button.property("action_id") == "diagnostics.refresh"
        ).click()
        assert window.thread_pool.waitForDone(5000)
        application.processEvents()

    assert "connection_refused" in window.diagnostics_text.toPlainText()
    capability_report = tmp_path / "integration_capabilities.json"
    assert capability_report.is_file()
    assert (
        json.loads(capability_report.read_text(encoding="utf-8"))["comfyui_api"]["status"]
        == "BLOCKED"
    )
    window.close()
