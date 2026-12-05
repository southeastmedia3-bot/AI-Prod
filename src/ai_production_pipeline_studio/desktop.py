from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
import sys
import threading
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import ClassVar

from pydantic import ValidationError
from PySide6.QtCore import (
    QLockFile,
    QObject,
    QPoint,
    QRunnable,
    Qt,
    QThreadPool,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import (
    QAction,
    QColor,
    QDesktopServices,
    QIcon,
    QImageReader,
    QPainter,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ai_production_pipeline_studio.actions import (
    ActionRegistry,
    ActionSpec,
    register_button,
    register_input,
    register_qaction,
)
from ai_production_pipeline_studio.config import (
    AppSettings,
    load_settings,
    protect_stored_api_key,
    save_settings,
    settings_path,
)
from ai_production_pipeline_studio.diagnostics import collect_diagnostics
from ai_production_pipeline_studio.director_ui import DirectorPanel
from ai_production_pipeline_studio.engine import TaskEngine
from ai_production_pipeline_studio.graph_editor import GraphEditorDialog
from ai_production_pipeline_studio.integrations.comfyui import (
    ComfyUIClient,
    ComfyUIConnectionError,
    launch_configured_comfyui,
    load_workflow_spec,
    wait_for_comfyui,
)
from ai_production_pipeline_studio.local_api import LocalStudioApi
from ai_production_pipeline_studio.logging_config import configure_logging
from ai_production_pipeline_studio.media import validate_media_tool
from ai_production_pipeline_studio.model_routing import (
    WorkflowOutput,
    uses_legacy_workflow_route,
    workflow_for_output,
)
from ai_production_pipeline_studio.recent_projects import (
    RecentProjectEntry,
    RecentProjectsStore,
)
from ai_production_pipeline_studio.storage import TaskStore
from ai_production_pipeline_studio.tasks import ProductionTask, TaskKind

logger = logging.getLogger(__name__)


def application_icon() -> QIcon:
    """Builds a simple node-graph app icon without external assets."""
    pixmap = QPixmap(256, 256)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    background = QColor("#1b2431")
    accent = QColor("#4da3ff")
    node_fill = QColor("#edf2f8")
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(background)
    painter.drawRoundedRect(16, 16, 224, 224, 40, 40)
    painter.setPen(QPen(accent, 18))
    painter.drawLine(72, 96, 152, 96)
    painter.drawLine(72, 160, 152, 160)
    painter.drawLine(152, 96, 184, 128)
    painter.drawLine(152, 160, 184, 128)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(node_fill)
    painter.drawEllipse(QPoint(72, 96), 22, 22)
    painter.drawEllipse(QPoint(72, 160), 22, 22)
    painter.setBrush(accent)
    painter.drawEllipse(QPoint(184, 128), 30, 30)
    painter.end()
    return QIcon(pixmap)


class WorkerSignals(QObject):
    _active_instances: ClassVar[set[WorkerSignals]] = set()
    _active_instances_lock = threading.Lock()

    completed = Signal(str)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        with self._active_instances_lock:
            self._active_instances.add(self)

    @classmethod
    def release(cls, signals: WorkerSignals) -> None:
        with cls._active_instances_lock:
            cls._active_instances.discard(signals)


class Worker(QRunnable):
    def __init__(self, operation: Callable[[], str], failure_label: str) -> None:
        super().__init__()
        self.operation = operation
        self.failure_label = failure_label
        self.signals = WorkerSignals(QApplication.instance())

    def run(self) -> None:
        try:
            result = self.operation()
        except Exception as exc:
            logger.exception("%s failed", self.failure_label)
            result = f"{self.failure_label} failed: {exc}"
        try:
            self.signals.completed.emit(result)
        finally:
            WorkerSignals.release(self.signals)


class SettingsDialog(QDialog):
    def __init__(
        self,
        settings: AppSettings,
        parent: QWidget | None = None,
        action_registry: ActionRegistry | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Local integration settings")
        self.resize(640, 560)

        self.blender_path = QLineEdit(
            str(settings.blender_executable) if settings.blender_executable else ""
        )
        self.ffmpeg_path = QLineEdit(
            str(settings.ffmpeg_executable) if settings.ffmpeg_executable else ""
        )
        self.ffprobe_path = QLineEdit(
            str(settings.ffprobe_executable) if settings.ffprobe_executable else ""
        )
        for tool_path in (self.blender_path, self.ffmpeg_path, self.ffprobe_path):
            tool_path.setPlaceholderText("Leave empty to detect automatically")
        self.default_frame_rate = QDoubleSpinBox()
        self.default_frame_rate.setRange(1.0, 240.0)
        self.default_frame_rate.setSingleStep(1.0)
        self.default_frame_rate.setValue(settings.default_video_frame_rate)
        self.default_frame_rate.setSuffix(" fps")
        self.comfy_url = QLineEdit(settings.comfyui_base_url)
        self.comfy_executable = QLineEdit(
            str(settings.comfyui_startup_executable) if settings.comfyui_startup_executable else ""
        )
        self.comfy_directory = QLineEdit(
            str(settings.comfyui_installation_dir) if settings.comfyui_installation_dir else ""
        )
        legacy_workflow = settings.comfyui_workflow_file
        legacy_output = None
        if legacy_workflow is not None and legacy_workflow.is_file():
            try:
                legacy_output = load_workflow_spec(legacy_workflow).output_type
            except (ComfyUIConnectionError, OSError, ValueError):
                pass
        # The output type whose field below is pre-filled with the legacy workflow.
        self._legacy_shown_as = None
        if legacy_output == "image" and settings.comfyui_image_workflow_file is None:
            self._legacy_shown_as = "image"
        elif legacy_output == "video" and settings.comfyui_video_workflow_file is None:
            self._legacy_shown_as = "video"
        self.image_workflow_file = QLineEdit(
            str(settings.comfyui_image_workflow_file)
            if settings.comfyui_image_workflow_file
            else (
                str(legacy_workflow)
                if legacy_workflow is not None and legacy_output == "image"
                else ""
            )
        )
        self.video_workflow_file = QLineEdit(
            str(settings.comfyui_video_workflow_file)
            if settings.comfyui_video_workflow_file
            else (
                str(legacy_workflow)
                if legacy_workflow is not None and legacy_output == "video"
                else ""
            )
        )
        self.positive_node = QLineEdit(settings.comfyui_positive_prompt_node_id or "")
        self.positive_input = QLineEdit(settings.comfyui_positive_prompt_input or "")
        self.negative_node = QLineEdit(settings.comfyui_negative_prompt_node_id or "")
        self.negative_input = QLineEdit(settings.comfyui_negative_prompt_input or "")
        self.comfy_args = QPlainTextEdit("\n".join(settings.comfyui_startup_args))
        self.startup_timeout = QDoubleSpinBox()
        self.startup_timeout.setRange(1, 900)
        self.startup_timeout.setSuffix(" seconds")
        self.startup_timeout.setValue(settings.comfyui_startup_timeout_seconds)
        self.qwen_url = QLineEdit(settings.qwen_base_url)
        self.qwen_model = QLineEdit(settings.qwen_model)
        self.qwen_timeout = QDoubleSpinBox()
        self.qwen_timeout.setRange(1, 600)
        self.qwen_timeout.setSuffix(" seconds")
        self.qwen_timeout.setValue(settings.qwen_timeout_seconds)
        self.blender_campaign_timeout = QDoubleSpinBox()
        self.blender_campaign_timeout.setRange(1, 86400)
        self.blender_campaign_timeout.setSuffix(" seconds")
        self.blender_campaign_timeout.setValue(settings.blender_campaign_timeout_seconds)
        self.qwen_api_key = QLineEdit(settings.qwen_api_key)
        self.qwen_api_key.setEchoMode(QLineEdit.Password)
        if action_registry is not None:
            for action_id, field, title, signal in (
                (
                    "settings.input.blender",
                    self.blender_path,
                    "Edit Blender path",
                    self.blender_path.textChanged,
                ),
                (
                    "settings.input.ffmpeg",
                    self.ffmpeg_path,
                    "Edit FFmpeg path",
                    self.ffmpeg_path.textChanged,
                ),
                (
                    "settings.input.ffprobe",
                    self.ffprobe_path,
                    "Edit FFprobe path",
                    self.ffprobe_path.textChanged,
                ),
                (
                    "settings.input.default_frame_rate",
                    self.default_frame_rate,
                    "Edit default frame rate",
                    self.default_frame_rate.valueChanged,
                ),
                (
                    "settings.input.comfyui_url",
                    self.comfy_url,
                    "Edit ComfyUI URL",
                    self.comfy_url.textChanged,
                ),
                (
                    "settings.input.comfyui_executable",
                    self.comfy_executable,
                    "Edit ComfyUI executable",
                    self.comfy_executable.textChanged,
                ),
                (
                    "settings.input.comfyui_directory",
                    self.comfy_directory,
                    "Edit ComfyUI directory",
                    self.comfy_directory.textChanged,
                ),
                (
                    "settings.input.workflow",
                    self.image_workflow_file,
                    "Edit image workflow path",
                    self.image_workflow_file.textChanged,
                ),
                (
                    "settings.input.video_workflow",
                    self.video_workflow_file,
                    "Edit video workflow path",
                    self.video_workflow_file.textChanged,
                ),
                (
                    "settings.input.positive_node",
                    self.positive_node,
                    "Edit positive prompt node",
                    self.positive_node.textChanged,
                ),
                (
                    "settings.input.positive_input",
                    self.positive_input,
                    "Edit positive prompt input",
                    self.positive_input.textChanged,
                ),
                (
                    "settings.input.negative_node",
                    self.negative_node,
                    "Edit negative prompt node",
                    self.negative_node.textChanged,
                ),
                (
                    "settings.input.negative_input",
                    self.negative_input,
                    "Edit negative prompt input",
                    self.negative_input.textChanged,
                ),
                (
                    "settings.input.comfyui_args",
                    self.comfy_args,
                    "Edit ComfyUI startup arguments",
                    self.comfy_args.textChanged,
                ),
                (
                    "settings.input.startup_timeout",
                    self.startup_timeout,
                    "Edit ComfyUI startup timeout",
                    self.startup_timeout.valueChanged,
                ),
                (
                    "settings.input.qwen_url",
                    self.qwen_url,
                    "Edit local Qwen-compatible API URL",
                    self.qwen_url.textChanged,
                ),
                (
                    "settings.input.qwen_model",
                    self.qwen_model,
                    "Edit local Qwen model name",
                    self.qwen_model.textChanged,
                ),
                (
                    "settings.input.qwen_api_key",
                    self.qwen_api_key,
                    "Edit optional local Qwen API key",
                    self.qwen_api_key.textChanged,
                ),
                (
                    "settings.input.qwen_timeout",
                    self.qwen_timeout,
                    "Edit local Qwen request timeout",
                    self.qwen_timeout.valueChanged,
                ),
                (
                    "settings.input.blender_campaign_timeout",
                    self.blender_campaign_timeout,
                    "Edit Blender CGI campaign timeout",
                    self.blender_campaign_timeout.valueChanged,
                ),
            ):
                field.setObjectName(action_id.replace(".", "_"))
                register_input(
                    action_registry,
                    field,
                    action_id=action_id,
                    title=title,
                    surface="Settings dialog",
                    handler=partial(self._read_setting_input, field),
                    signal=signal,
                    test_id="tests/test_config.py::test_settings_dialog_inputs_are_registered",
                    expected_result="Updates the visible, unsaved setting field.",
                )

        blender_row = QHBoxLayout()
        blender_row.addWidget(self.blender_path)
        blender_browse = QPushButton("Browse…")
        self._bind_dialog_button(
            blender_browse,
            action_registry,
            "settings.browse_blender",
            "Browse Blender executable",
            partial(self._browse_executable, self.blender_path, "Blender executable"),
            "tests/test_config.py::test_settings_dialog_path_browsers",
        )
        blender_row.addWidget(blender_browse)

        ffmpeg_row = QHBoxLayout()
        ffmpeg_row.addWidget(self.ffmpeg_path)
        ffmpeg_browse = QPushButton("Browse…")
        self._bind_dialog_button(
            ffmpeg_browse,
            action_registry,
            "settings.browse_ffmpeg",
            "Browse FFmpeg executable",
            partial(self._browse_executable, self.ffmpeg_path, "FFmpeg executable"),
            "tests/test_config.py::test_settings_dialog_path_browsers",
        )
        ffmpeg_row.addWidget(ffmpeg_browse)

        ffprobe_row = QHBoxLayout()
        ffprobe_row.addWidget(self.ffprobe_path)
        ffprobe_browse = QPushButton("Browse…")
        self._bind_dialog_button(
            ffprobe_browse,
            action_registry,
            "settings.browse_ffprobe",
            "Browse FFprobe executable",
            partial(self._browse_executable, self.ffprobe_path, "FFprobe executable"),
            "tests/test_config.py::test_settings_dialog_path_browsers",
        )
        ffprobe_row.addWidget(ffprobe_browse)

        comfy_row = QHBoxLayout()
        comfy_row.addWidget(self.comfy_executable)
        comfy_browse = QPushButton("Browse…")
        self._bind_dialog_button(
            comfy_browse,
            action_registry,
            "settings.browse_comfyui",
            "Browse ComfyUI executable",
            partial(
                self._browse_executable,
                self.comfy_executable,
                "ComfyUI startup executable",
            ),
            "tests/test_config.py::test_settings_dialog_path_browsers",
        )
        comfy_row.addWidget(comfy_browse)

        image_workflow_row = QHBoxLayout()
        image_workflow_row.addWidget(self.image_workflow_file)
        image_workflow_browse = QPushButton("Browse…")
        self._bind_dialog_button(
            image_workflow_browse,
            action_registry,
            "settings.browse_image_workflow",
            "Browse ComfyUI image workflow",
            partial(self._browse_workflow, self.image_workflow_file, "image"),
            "tests/test_config.py::test_settings_dialog_path_browsers",
        )
        image_workflow_row.addWidget(image_workflow_browse)

        video_workflow_row = QHBoxLayout()
        video_workflow_row.addWidget(self.video_workflow_file)
        video_workflow_browse = QPushButton("Browse…")
        self._bind_dialog_button(
            video_workflow_browse,
            action_registry,
            "settings.browse_video_workflow",
            "Browse ComfyUI video workflow",
            partial(self._browse_workflow, self.video_workflow_file, "video"),
            "tests/test_config.py::test_settings_dialog_path_browsers",
        )
        video_workflow_row.addWidget(video_workflow_browse)

        form = QFormLayout()
        form.addRow("Blender executable", blender_row)
        form.addRow("FFmpeg executable", ffmpeg_row)
        form.addRow("FFprobe executable", ffprobe_row)
        form.addRow("Default video frame rate", self.default_frame_rate)
        form.addRow("ComfyUI loopback URL", self.comfy_url)
        form.addRow("Optional ComfyUI startup executable", comfy_row)
        form.addRow("Optional ComfyUI working directory", self.comfy_directory)
        form.addRow("Startup arguments (one argument per line)", self.comfy_args)
        form.addRow("Startup readiness timeout", self.startup_timeout)
        form.addRow("Local Qwen-compatible API URL", self.qwen_url)
        form.addRow("Local Qwen model name", self.qwen_model)
        form.addRow("Qwen API key (optional)", self.qwen_api_key)
        form.addRow("Qwen request timeout", self.qwen_timeout)
        form.addRow("Blender CGI campaign timeout", self.blender_campaign_timeout)
        form.addRow("ComfyUI image workflow JSON", image_workflow_row)
        form.addRow("ComfyUI video workflow JSON", video_workflow_row)
        form.addRow(
            "Legacy workflow positive prompt node ID / input",
            self._paired_fields(self.positive_node, self.positive_input),
        )
        form.addRow(
            "Legacy workflow negative prompt node ID / input (optional)",
            self._paired_fields(self.negative_node, self.negative_input),
        )
        form.addRow(
            QLabel(
                "The app never guesses a ComfyUI launch command. Only the executable and "
                "arguments entered here can be started."
            )
        )
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        if action_registry is not None:
            for button, action_id, title in (
                (
                    buttons.button(QDialogButtonBox.StandardButton.Save),
                    "settings.save",
                    "Save integration settings",
                ),
                (
                    buttons.button(QDialogButtonBox.StandardButton.Cancel),
                    "settings.cancel",
                    "Cancel integration settings",
                ),
            ):
                if button is not None:
                    register_button(
                        action_registry,
                        button,
                        action_id=action_id,
                        title=title,
                        surface="Settings dialog",
                        handler=self.accept if action_id.endswith("save") else self.reject,
                        tests=("tests/test_config.py::test_settings_dialog_save_cancel",),
                        preconditions=("Settings validate before they are persisted.",),
                        expected_result="Dialog is accepted and settings saved."
                        if action_id.endswith("save")
                        else "Dialog closes without changing persisted settings.",
                        failure_behavior="Validation errors remain visible in the parent window.",
                    )
        if action_registry is None:
            buttons.accepted.connect(self.accept)
            buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(buttons)

    @staticmethod
    def _bind_dialog_button(
        button: QPushButton,
        registry: ActionRegistry | None,
        action_id: str,
        title: str,
        handler: Callable[[], object],
        test_id: str,
    ) -> None:
        if registry is None:
            button.clicked.connect(lambda *_args: handler())
            return
        register_button(
            registry,
            button,
            action_id=action_id,
            title=title,
            surface="Settings dialog",
            handler=handler,
            tests=(test_id,),
            expected_result="The selected path is copied into its settings field.",
            failure_behavior="A failed file dialog leaves the existing value unchanged.",
        )

    @staticmethod
    def _read_setting_input(widget: QWidget) -> str:
        if isinstance(widget, QLineEdit):
            return widget.text()
        if isinstance(widget, QPlainTextEdit):
            return widget.toPlainText()
        if isinstance(widget, QDoubleSpinBox):
            return str(widget.value())
        return widget.objectName()

    @staticmethod
    def _browse_executable(field: QLineEdit, title: str) -> None:
        path, _ = QFileDialog.getOpenFileName(field, title)
        if path:
            field.setText(path)

    def updated_settings(self, settings: AppSettings) -> AppSettings:
        values = settings.model_dump()
        workflows = {
            "image": self.image_workflow_file.text().strip() or None,
            "video": self.video_workflow_file.text().strip() or None,
        }
        # A legacy workflow stays where it is unless its pre-filled field was changed.
        legacy = settings.comfyui_workflow_file
        if legacy is not None and self._legacy_shown_as is not None:
            if workflows[self._legacy_shown_as] == str(legacy):
                workflows[self._legacy_shown_as] = None
            else:
                legacy = None
        values.update(
            {
                "blender_executable": self.blender_path.text().strip() or None,
                "ffmpeg_executable": self.ffmpeg_path.text().strip() or None,
                "ffprobe_executable": self.ffprobe_path.text().strip() or None,
                "default_video_frame_rate": self.default_frame_rate.value(),
                "comfyui_base_url": self.comfy_url.text().strip(),
                "comfyui_startup_executable": self.comfy_executable.text().strip() or None,
                "comfyui_installation_dir": self.comfy_directory.text().strip() or None,
                "comfyui_workflow_file": legacy,
                "comfyui_image_workflow_file": workflows["image"],
                "comfyui_video_workflow_file": workflows["video"],
                "comfyui_positive_prompt_node_id": self.positive_node.text().strip() or None,
                "comfyui_positive_prompt_input": self.positive_input.text().strip() or None,
                "comfyui_negative_prompt_node_id": self.negative_node.text().strip() or None,
                "comfyui_negative_prompt_input": self.negative_input.text().strip() or None,
                "comfyui_startup_args": [
                    line for line in self.comfy_args.toPlainText().splitlines() if line.strip()
                ],
                "comfyui_startup_timeout_seconds": self.startup_timeout.value(),
                "qwen_base_url": self.qwen_url.text().strip(),
                "qwen_model": self.qwen_model.text().strip(),
                "qwen_api_key": self.qwen_api_key.text().strip(),
                "qwen_timeout_seconds": self.qwen_timeout.value(),
                "blender_campaign_timeout_seconds": self.blender_campaign_timeout.value(),
            }
        )
        return AppSettings.model_validate(values)

    @staticmethod
    def _paired_fields(node: QLineEdit, input_name: QLineEdit) -> QHBoxLayout:
        row = QHBoxLayout()
        row.addWidget(node)
        row.addWidget(input_name)
        return row

    def _browse_workflow(self, field: QLineEdit, output_type: str) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            f"Select ComfyUI {output_type} API-format workflow",
            filter="JSON workflow (*.json);;All files (*)",
        )
        if path:
            field.setText(path)


class StudioWindow(QMainWindow):
    task_updated = Signal()

    def __init__(
        self,
        settings: AppSettings | None = None,
        *,
        start_services: bool = True,
    ) -> None:
        super().__init__()
        self.settings = settings or load_settings()
        self.start_services = start_services
        self.store = TaskStore(self.settings.data_dir / "studio.sqlite3")
        self.thread_pool = QThreadPool.globalInstance()
        self.action_registry = ActionRegistry(error_handler=self._show_action_error)
        self.graph_editor: GraphEditorDialog | None = None
        self.recent_projects = RecentProjectsStore(self.settings.data_dir)
        self._recent_action_ids: set[str] = set()
        self.setWindowTitle("AI Production Pipeline Studio")
        self.setWindowIcon(application_icon())
        self.resize(1440, 920)
        self.setStyleSheet(
            """
            QMainWindow { background: #0d141b; color: #edf2f8; }
            QWidget { background: #101821; color: #edf2f8; }
            QMenuBar { background: #1b2431; color: #edf2f8; border: 1px solid #2e3c50; }
            QMenuBar::item { padding: 6px 12px; }
            QMenuBar::item:selected { background: #2d4052; }
            QTabWidget::pane { border: 1px solid #2c3d52; background: #121b25; }
            QTabBar::tab { background: #1d2837; color: #e9eef7; padding: 8px 14px; border: 1px solid #2c3d52; }
            QTabBar::tab:selected { background: #243548; border-bottom: 1px solid #243548; }
            QTreeWidget, QTableWidget, QPlainTextEdit, QLabel, QSplitter, QPushButton {
                border: 1px solid #2c3d52;
            }
            QTreeWidget, QTableWidget, QPlainTextEdit, QLabel {
                background: #171f2a; color: #edf2f8;
            }
            QPushButton {
                background: #253548; color: #edf2f8; border-radius: 6px; padding: 7px 12px; }
            QPushButton:hover { background: #2d4052; }
            QSplitter::handle { background: #203047; }
            """
        )

        self.blender_status = QLabel("Blender: not checked")
        self.comfy_status = QLabel("ComfyUI: not checked")
        self.diagnostics_text = QPlainTextEdit()
        self.diagnostics_text.setReadOnly(True)
        self.diagnostics_text.setMaximumBlockCount(300)
        self.task_table = QTableWidget(0, 5)
        self.task_table.setHorizontalHeaderLabels(
            ["Task", "Status", "Progress", "Current step", "Updated"]
        )
        task_header = self.task_table.horizontalHeader()
        for column in (1, 2, 4):
            task_header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        task_header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.task_table.setColumnWidth(0, 280)
        self.task_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        register_input(
            self.action_registry,
            self.task_table,
            action_id="jobs.select_task",
            title="Select production task",
            surface="Render queue",
            handler=self.show_selected_task,
            signal=self.task_table.itemSelectionChanged,
            test_id="tests/test_engine.py::test_task_selection_updates_details",
            expected_result="Shows persisted task plan, status, outputs and event history.",
        )
        self.task_details = QPlainTextEdit()
        self.task_details.setReadOnly(True)
        self.task_details.setMaximumHeight(160)

        self.media_bin = QTreeWidget()
        self.media_bin.setHeaderLabels(["Media", "Type"])
        self.media_bin.setRootIsDecorated(False)
        self.media_bin.setToolTip("Imported image assets are persisted in the local media catalog.")
        self.action_registry.register(
            self._action_spec(
                "media.open_selected",
                "Open selected media",
                "Media Bin",
                "A verified image opens in the default image viewer.",
                ("A verified image asset is selected.",),
                "Missing files produce a visible warning.",
                "tests/test_media.py::test_open_media_ui_action",
            ),
            self._open_current_media,
            widget=self.media_bin,
            signal=self.media_bin.itemDoubleClicked,
        )
        self.media_empty = QLabel("No imported images. Use File > Import Image.")
        self.media_status = QLabel("Media catalog is local to this application.")

        self.node_library = QTreeWidget()
        self.node_library.setHeaderLabels(["Node", "Category"])
        self.node_library.setRootIsDecorated(False)
        for name, category in (
            ("Read Image", "Input"),
            ("Read Video", "Input"),
            ("Transform", "Transform"),
            ("Grade", "Color"),
            ("Blur", "Filter"),
            ("Merge", "Composite"),
            ("Write Image", "Output"),
            ("Write Video", "Output"),
        ):
            self.node_library.addTopLevelItem(QTreeWidgetItem([name, category]))
        self.node_library.setEnabled(False)
        self.node_library.setToolTip(
            "The node catalog is informational only. Add nodes from the Node Graph editor."
        )

        self.viewer_label = QLabel(
            "No graph output loaded.\nOpen Node Graph and execute a graph to create a real image output."
        )
        self.viewer_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.viewer_label.setMinimumHeight(320)
        self.viewer_label.setStyleSheet(
            "background: #121b25; border: 1px solid #2c3d52; color: #dfeaf5;"
        )
        self.viewer_status = QLabel("Viewer status: no graph output loaded")
        self.inspector_text = QPlainTextEdit()
        self.inspector_text.setReadOnly(True)
        self.inspector_text.setPlainText(
            "Select a node to inspect its properties.\n\n"
            "Transform\nGrade\nBlur\nMerge\nWrite\n\n"
            "The node inspector connects to the existing graph execution engine."
        )

        self.engine = TaskEngine(
            self.store,
            self.settings,
            on_change=self.task_updated.emit,
        )
        self.director_panel = DirectorPanel(
            self.store,
            lambda: self.settings,
            self.engine.wake,
            self,
            action_registry=self.action_registry,
        )
        self.director_panel.preflight_requested.connect(self._preflight_director_workflow)
        self.local_api = LocalStudioApi(
            self.settings,
            self.store,
            self.engine,
            port=self.settings.local_api_port,
        )
        self.task_updated.connect(self.refresh_tasks)

        self.local_api_status = QLabel("VS Code bridge: starting...")
        copy_token_button = QPushButton("Copy VS Code connection token")
        self._bind_button(
            copy_token_button,
            "integration.copy_token",
            "Copy VS Code connection token",
            "VS Code bridge",
            self.copy_local_api_token,
            "tests/test_local_api.py::test_copy_token_action",
            expected="Copies the local bridge token to the clipboard.",
            preconditions=("The authenticated local API bridge is initialized.",),
        )
        check_blender_button = QPushButton("Check Blender")
        self._bind_button(
            check_blender_button,
            "integration.blender.test",
            "Test Blender",
            "Connections",
            self.check_blender,
            "tests/test_blender.py::test_inspect_blender_extracts_version",
            expected="Updates the Blender status with a real executable/version probe.",
        )
        check_comfy_button = QPushButton("Check ComfyUI")
        self._bind_button(
            check_comfy_button,
            "integration.comfyui.test",
            "Test ComfyUI",
            "Connections",
            self.check_comfyui,
            "tests/test_comfyui.py::test_health_check_reports_device_count",
            expected="Updates ComfyUI health status from the configured loopback server.",
            external=True,
        )
        start_comfy_button = QPushButton("Start configured ComfyUI")
        if self.settings.comfyui_startup_executable is None:
            start_comfy_button.setEnabled(False)
            start_comfy_button.setToolTip(
                "Unavailable: configure an explicit ComfyUI startup executable first."
            )
        self._bind_button(
            start_comfy_button,
            "integration.comfyui.start",
            "Start configured ComfyUI",
            "Connections",
            self.start_comfyui,
            "tests/test_comfyui.py::test_startup_waits_for_service",
            expected="Starts only the explicitly configured executable and waits for API health.",
            preconditions=("An explicit ComfyUI executable is configured.",),
            external=True,
        )
        configure_button = QPushButton("Configure paths")
        self._bind_button(
            configure_button,
            "settings.open",
            "Configure paths",
            "Connections",
            self.configure_settings,
            "tests/test_config.py::test_settings_dialog_save_cancel",
            expected="Opens integration settings; valid changes are persisted.",
        )
        copy_report_button = QPushButton("Copy diagnostic report")
        self._bind_button(
            copy_report_button,
            "diagnostics.copy_report",
            "Copy diagnostic report",
            "Diagnostics",
            self.copy_diagnostic_report,
            "tests/test_config.py::test_diagnostic_report_copy",
            expected="Copies the current local diagnostics report.",
        )
        refresh_button = QPushButton("Refresh diagnostics")
        self._bind_button(
            refresh_button,
            "diagnostics.refresh",
            "Refresh diagnostics",
            "Diagnostics",
            self.refresh_diagnostics,
            "tests/test_config.py::test_diagnostics_refresh_action",
            expected="Refreshes dependency status asynchronously.",
        )
        graph_button = QPushButton("Open Node Graph")
        self._bind_button(
            graph_button,
            "graph.open",
            "Open Node Graph",
            "Workspace",
            self.open_node_graph,
            "tests/test_graph_editor.py::test_main_window_graph_menu_routes_save_and_open",
            expected="Shows the persistent native node graph editor.",
        )

        checks = QHBoxLayout()
        checks.addWidget(copy_token_button)
        checks.addWidget(graph_button)
        for button in (
            check_blender_button,
            check_comfy_button,
            start_comfy_button,
            configure_button,
            refresh_button,
            copy_report_button,
        ):
            checks.addWidget(button)

        add_task_button = QPushButton("Add production task")
        self._bind_button(
            add_task_button,
            "jobs.add",
            "Add production task",
            "Render queue",
            self.add_task,
            "tests/test_engine.py::test_add_task_ui_action",
            expected="Persists a validated Blender or ComfyUI task and wakes the worker.",
        )
        retry_button = QPushButton("Retry selected")
        self._bind_button(
            retry_button,
            "jobs.retry_selected",
            "Retry selected task",
            "Render queue",
            self.retry_selected,
            "tests/test_engine.py::test_retry_task_ui_action",
            expected="Schedules a failed or unavailable task for bounded retry.",
            preconditions=("A retryable task row is selected.",),
        )
        cancel_button = QPushButton("Cancel selected")
        self._bind_button(
            cancel_button,
            "jobs.cancel_selected",
            "Cancel selected task",
            "Render queue",
            self.cancel_selected,
            "tests/test_engine.py::test_cancel_task_ui_action",
            expected="Cancels the selected task and signals its active worker.",
            preconditions=("An active or pending task row is selected.",),
            destructive=True,
        )
        task_actions = QHBoxLayout()
        task_actions.addWidget(add_task_button)
        task_actions.addWidget(retry_button)
        task_actions.addWidget(cancel_button)

        project_panel = QWidget()
        project_layout = QVBoxLayout(project_panel)
        project_layout.addWidget(QLabel("Production workspace"))
        self.recent_projects_tree = QTreeWidget()
        self.recent_projects_tree.setHeaderHidden(True)
        self.recent_projects_tree.setRootIsDecorated(False)
        self.recent_projects_tree.itemDoubleClicked.connect(
            lambda *_args: self.open_recent_project()
        )
        project_layout.addWidget(self.recent_projects_tree, 1)
        register_input(
            self.action_registry,
            self.recent_projects_tree,
            action_id="project.select_recent",
            title="Select a recent graph project",
            surface="Project panel",
            handler=partial(self._record_recent_selection),
            signal=self.recent_projects_tree.currentItemChanged,
            test_id="tests/test_graph_editor.py::test_recent_projects_panel_opens_selected_file",
            expected_result="Tracks the selected recent graph project for opening.",
        )
        open_recent_button = QPushButton("Open selected project")
        register_button(
            self.action_registry,
            open_recent_button,
            action_id="project.open_recent",
            title="Open recent graph project",
            surface="Project panel",
            handler=self.open_recent_project,
            tests=("tests/test_graph_editor.py::test_recent_projects_panel_opens_selected_file",),
            expected_result="Opens the selected recent graph project in the node graph editor.",
            failure_behavior="Shows a message when no valid recent project is available.",
        )
        project_layout.addWidget(open_recent_button)
        project_layout.addWidget(QLabel("Imported media appears in the Media Bin tab."))

        media_panel = QWidget()
        media_layout = QVBoxLayout(media_panel)
        media_layout.addWidget(self.media_empty)
        media_layout.addWidget(self.media_bin, 1)
        media_layout.addWidget(self.media_status)

        left_tabs = QTabWidget()
        left_tabs.addTab(project_panel, "Project")
        left_tabs.addTab(media_panel, "Media Bin")
        left_tabs.addTab(self.node_library, "Node Library")
        self._register_tab_control(
            left_tabs,
            "workspace.select_project_panel",
            "Select project/media panel",
        )

        center_layout = QVBoxLayout()
        center_layout.addWidget(self.viewer_status)
        center_layout.addWidget(self.viewer_label, 1)
        center_widget = QWidget()
        center_widget.setLayout(center_layout)

        right_panel = QWidget()
        right_layout = QVBoxLayout(right_panel)
        right_layout.addWidget(QLabel("Node properties inspector"))
        right_layout.addWidget(self.inspector_text)

        workflow_tabs = QTabWidget()
        workflow_tabs.addTab(center_widget, "Compositing")
        workflow_tabs.addTab(QWidget(), "Editing")
        workflow_tabs.addTab(QWidget(), "Roto/Paint")
        workflow_tabs.addTab(QWidget(), "3D")
        director_scroll = QScrollArea()  # The panel is taller than many laptop screens.
        director_scroll.setWidgetResizable(True)
        director_scroll.setWidget(self.director_panel)
        workflow_tabs.addTab(director_scroll, "AI Director")
        for index, reason in (
            (1, "Editing timeline tools are not implemented."),
            (2, "Roto and paint tools are not implemented."),
            (3, "Blender scene controls are available only in the production task queue."),
        ):
            workflow_tabs.setTabEnabled(index, False)
            workflow_tabs.setTabToolTip(index, f"Unavailable: {reason}")
        self._register_tab_control(
            workflow_tabs,
            "workspace.select_mode",
            "Select supported workspace mode",
        )

        bottom_tabs = QTabWidget()
        bottom_tabs.addTab(self.task_table, "Render queue")
        bottom_tabs.addTab(self.diagnostics_text, "Diagnostics")
        bottom_tabs.addTab(self.task_details, "Task details")
        self._register_tab_control(
            bottom_tabs,
            "workspace.select_bottom_panel",
            "Select queue or diagnostics panel",
        )

        workspace = QSplitter(Qt.Orientation.Horizontal)
        workspace.addWidget(left_tabs)
        workspace.addWidget(workflow_tabs)
        workspace.addWidget(right_panel)
        workspace.setStretchFactor(1, 2)

        layout = QVBoxLayout()
        layout.addWidget(QLabel("Local application connections"))
        layout.addLayout(checks)
        layout.addWidget(self.blender_status)
        layout.addWidget(self.comfy_status)
        layout.addWidget(self.local_api_status)
        queue_panel = QWidget()
        queue_layout = QVBoxLayout(queue_panel)
        queue_layout.setContentsMargins(0, 0, 0, 0)
        queue_layout.addLayout(task_actions)
        queue_layout.addWidget(bottom_tabs)
        # The queue can be dragged taller; by default the workspace gets most of the height.
        rows = QSplitter(Qt.Orientation.Vertical)
        rows.addWidget(workspace)
        rows.addWidget(queue_panel)
        rows.setStretchFactor(0, 1)
        rows.setStretchFactor(1, 0)
        rows.setChildrenCollapsible(False)
        bottom_tabs.setMinimumHeight(110)
        rows.setSizes([700, 160])
        layout.addWidget(rows, 1)

        container = QWidget()
        container.setLayout(layout)
        self.setCentralWidget(container)

        file_menu = self.menuBar().addMenu("File")
        self.new_graph_action = self._add_menu_action(
            file_menu,
            "New Graph",
            "project.new_graph",
            "New node graph",
            partial(self.open_node_graph, True),
            "tests/test_graph_editor.py::test_main_window_graph_menu_routes_save_and_open",
            expected="Opens the node graph editor with a new image-copy graph.",
        )
        self.open_graph_action = self._add_menu_action(
            file_menu,
            "Open Graph…",
            "project.open_graph",
            "Open graph project",
            self.open_graph_project,
            "tests/test_graph_editor.py::test_main_window_graph_menu_routes_save_and_open",
            expected="Opens a validated serialized graph project in the graph editor.",
        )
        self.save_graph_action = self._add_menu_action(
            file_menu,
            "Save Graph",
            "project.save_graph",
            "Save current graph",
            self.save_graph_project,
            "tests/test_graph_editor.py::test_main_window_graph_menu_routes_save_and_open",
            expected="Persists the open graph project.",
            preconditions=("A graph editor window is open.",),
        )
        self.save_graph_action.setEnabled(False)
        self.save_graph_action.setToolTip("Unavailable: open a node graph before saving.")
        self.recent_projects_menu = file_menu.addMenu("Recent Projects")
        self.clear_recent_action = self._add_menu_action(
            self.recent_projects_menu,
            "Clear recent projects",
            "project.clear_recent",
            "Remove all recent graph projects",
            self.clear_recent_projects,
            "tests/test_graph_editor.py::test_clear_recent_projects_menu_action",
            expected="Removes the stored list of recent graph projects.",
        )
        self._refresh_recent_projects()
        self.import_image_action = self._add_menu_action(
            file_menu,
            "Import Image…",
            "media.import_image",
            "Import image to media bin",
            self.import_image,
            "tests/test_media.py::test_import_image_ui_action_persists_verified_asset",
            expected="Validates and catalogs an image file without modifying the source.",
        )
        self.preferences_action = self._add_menu_action(
            file_menu,
            "Preferences",
            "settings.open_preferences",
            "Configure paths",
            self.configure_settings,
            "tests/test_config.py::test_settings_dialog_save_cancel",
            expected="Opens integration settings; valid changes are persisted.",
        )
        graph_menu = self.menuBar().addMenu("Graph")
        self._add_menu_action(
            graph_menu,
            "Open Node Graph",
            "graph.open_menu",
            "Open Node Graph",
            self.open_node_graph,
            "tests/test_graph_editor.py::test_main_window_graph_menu_routes_save_and_open",
            expected="Shows the persistent native node graph editor.",
        )
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setInterval(2000)
        self._refresh_timer.timeout.connect(self.refresh_tasks)
        self._refresh_timer.timeout.connect(self.director_panel.refresh_current_plan)
        self._refresh_timer.timeout.connect(self._refresh_graph_actions)
        self._refresh_timer.start()
        if self.start_services:
            try:
                recovered = self.engine.start()
                logger.info("Recovered %s interrupted task(s)", recovered)
            except (sqlite3.Error, ValueError):
                logger.exception("Could not start the production task engine")
                QMessageBox.critical(
                    self,
                    "Task engine could not start",
                    "The persistent task queue could not be recovered. See the app log for details.",
                )
            try:
                self.local_api.start()
                self.local_api_status.setText(
                    f"VS Code bridge: authenticated loopback API at {self.local_api.base_url}"
                )
            except (OSError, RuntimeError) as exc:
                logger.exception("Could not start the authenticated VS Code bridge")
                self.local_api_status.setText(f"VS Code bridge unavailable: {exc}")
        else:
            self.local_api_status.setText("VS Code bridge: disabled by UI test configuration.")
        self.refresh_tasks()
        self.refresh_diagnostics()
        self.refresh_media_bin()
        QTimer.singleShot(1000, self.write_action_registry)

    def _action_spec(
        self,
        action_id: str,
        title: str,
        surface: str,
        expected: str,
        preconditions: tuple[str, ...],
        failure: str,
        test_id: str,
    ) -> ActionSpec:
        return ActionSpec(
            action_id=action_id,
            title=title,
            surface=surface,
            handler=title,
            preconditions=preconditions,
            expected_result=expected,
            failure_behavior=failure,
            test_ids=(test_id,),
        )

    def _bind_button(
        self,
        button: QPushButton,
        action_id: str,
        title: str,
        surface: str,
        handler: Callable[[], object],
        test_id: str,
        *,
        expected: str,
        preconditions: tuple[str, ...] = (),
        external: bool = False,
        destructive: bool = False,
    ) -> None:
        register_button(
            self.action_registry,
            button,
            action_id=action_id,
            title=title,
            surface=surface,
            handler=handler,
            tests=(test_id,),
            preconditions=preconditions,
            expected_result=expected,
            failure_behavior="Show an actionable message, retain persisted state, and log the trace.",
            external=external,
            destructive=destructive,
        )

    def _add_menu_action(
        self,
        menu: QMenu,
        label: str,
        action_id: str,
        title: str,
        handler: Callable[[], object],
        test_id: str,
        *,
        expected: str,
        preconditions: tuple[str, ...] = (),
    ) -> QAction:
        action = QAction(label, self)
        register_qaction(
            self.action_registry,
            action,
            action_id=action_id,
            title=title,
            surface="Menu",
            handler=handler,
            tests=(test_id,),
            preconditions=preconditions,
            expected_result=expected,
            failure_behavior="Show an actionable message and record the command failure.",
        )
        menu.addAction(action)
        return action

    def _register_tab_control(
        self,
        tabs: QTabWidget,
        action_id: str,
        title: str,
    ) -> None:
        register_input(
            self.action_registry,
            tabs,
            action_id=action_id,
            title=title,
            surface="Workspace navigation",
            handler=partial(self._record_tab_selection, tabs),
            signal=tabs.currentChanged,
            test_id="tests/test_graph_editor.py::test_workspace_tabs_are_wired_or_disabled",
            expected_result="Changes the selected visible workspace tab.",
        )

    @staticmethod
    def _record_tab_selection(tabs: QTabWidget) -> str:
        return tabs.tabText(tabs.currentIndex())

    def _show_action_error(self, spec: ActionSpec, exc: Exception) -> None:
        logger.error(
            "UI command %s failed",
            spec.action_id,
            exc_info=(type(exc), exc, exc.__traceback__),
        )
        QMessageBox.critical(
            self,
            f"{spec.title} failed",
            f"{type(exc).__name__}: {exc}",
        )

    def write_action_registry(self) -> None:
        try:
            audit = self.action_registry.audit(self)
            path = self.action_registry.write_json(
                self.settings.data_dir / "action_registry.json",
                root=self,
            )
            matrix_path = self.settings.data_dir / "control_wiring_matrix.json"
            matrix_path.parent.mkdir(parents=True, exist_ok=True)
            temporary_path = matrix_path.with_suffix(".json.tmp")
            temporary_path.write_text(
                json.dumps(audit, indent=2, ensure_ascii=True),
                encoding="utf-8",
            )
            temporary_path.replace(matrix_path)
        except OSError:
            logger.exception("Could not write live UI action registry and control matrix")
            return
        self.diagnostics_text.setToolTip(
            f"Live action registry: {path}; control wiring matrix: {matrix_path}"
        )

    def _refresh_graph_actions(self) -> None:
        available = self.graph_editor is not None
        self.save_graph_action.setEnabled(available)
        self.save_graph_action.setToolTip(
            "Save the current node graph."
            if available
            else "Unavailable: open a node graph before saving."
        )

    def open_node_graph(self, new_project: bool = False) -> None:
        if self.graph_editor is None:
            self.graph_editor = GraphEditorDialog(
                self.settings.data_dir,
                self,
                action_registry=self.action_registry,
            )
            self.graph_editor.project_path_changed.connect(self.record_recent_project)
        elif self.graph_editor.isVisible():
            if new_project:
                self.graph_editor._new_project()
            self.graph_editor.raise_()
            self.graph_editor.activateWindow()
            return
        elif new_project:
            self.graph_editor._new_project()
        self.graph_editor.show()
        self.graph_editor.raise_()
        self.graph_editor.activateWindow()
        self._refresh_graph_actions()

    def open_graph_project(self) -> None:
        self.open_node_graph()
        if self.graph_editor is not None:
            self.graph_editor._open_project()

    def save_graph_project(self) -> None:
        if self.graph_editor is None:
            QMessageBox.information(
                self,
                "No graph is open",
                "Open or create a node graph before saving.",
            )
            return
        if not self.graph_editor._save_project():
            self.graph_editor.raise_()
            self.graph_editor.activateWindow()

    def record_recent_project(self, path: Path | str) -> None:
        try:
            self.recent_projects.record(path)
        except OSError:
            logger.exception("Could not persist recent projects")
        self._refresh_recent_projects()

    def _record_recent_selection(self) -> str | None:
        item = self.recent_projects_tree.currentItem()
        return item.data(0, Qt.ItemDataRole.UserRole) if item is not None else None

    def _refresh_recent_projects(self) -> None:
        entries: list[RecentProjectEntry] = self.recent_projects.list()
        if hasattr(self, "recent_projects_tree"):
            self.recent_projects_tree.clear()
            for entry in entries:
                item = QTreeWidgetItem([entry.name or Path(entry.path).name])
                item.setToolTip(0, entry.path)
                item.setData(0, Qt.ItemDataRole.UserRole, entry.path)
                self.recent_projects_tree.addTopLevelItem(item)
            if not entries:
                placeholder = QTreeWidgetItem(["No recent graph projects yet."])
                placeholder.setFlags(Qt.ItemFlag.NoItemFlags)
                self.recent_projects_tree.addTopLevelItem(placeholder)
        for action_id in list(self._recent_action_ids):
            self.action_registry.unregister(action_id)
        self._recent_action_ids.clear()
        self.recent_projects_menu.clear()
        for entry in entries:
            action = QAction(entry.name or Path(entry.path).name, self)
            action_id = (
                "project.open_recent."
                + hashlib.sha1(entry.path.encode("utf-8")).hexdigest()[:8]
            )
            register_qaction(
                self.action_registry,
                action,
                action_id=action_id,
                title="Open recent graph project",
                surface="Menu",
                handler=partial(self._open_recent_path, entry.path),
                tests=("tests/test_graph_editor.py::test_recent_projects_menu_opens_selected_file",),
                expected_result=f"Opens {entry.name or Path(entry.path).name} in the node graph editor.",
                failure_behavior="Shows a message when the stored file is no longer available.",
            )
            self._recent_action_ids.add(action_id)
            self.recent_projects_menu.addAction(action)
        if entries:
            self.recent_projects_menu.addSeparator()
        self.recent_projects_menu.addAction(self.clear_recent_action)

    def open_recent_project(self) -> None:
        item = self.recent_projects_tree.currentItem()
        path = item.data(0, Qt.ItemDataRole.UserRole) if item is not None else None
        if not path:
            QMessageBox.information(
                self, "No recent projects", "Select a recent graph project to open."
            )
            return
        self._open_recent_path(path)

    def _open_recent_path(self, path: Path | str) -> None:
        target = Path(path).expanduser()
        if not target.is_file():
            QMessageBox.warning(
                self, "Recent project unavailable", f"The file could not be found:\n{target}"
            )
            return
        self.open_node_graph()
        if self.graph_editor is None:
            return
        self.graph_editor.raise_()
        self.graph_editor.activateWindow()
        self.graph_editor.open_path(target)

    def clear_recent_projects(self) -> None:
        try:
            self.recent_projects.clear()
        except OSError:
            logger.exception("Could not persist recent projects")
        self._refresh_recent_projects()

    def import_image(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Import image to Media Bin",
            "",
            "Images (*.png *.jpg *.jpeg *.bmp *.gif *.tif *.tiff *.webp);;All files (*)",
        )
        if not path:
            return
        self.media_status.setText(f"Validating image asynchronously: {Path(path).name}")
        worker = Worker(
            partial(self._import_image_operation, Path(path)),
            "Image import",
        )
        worker.signals.completed.connect(self._complete_image_import)
        self.thread_pool.start(worker)

    def _import_image_operation(self, path: Path) -> str:
        import hashlib

        if not path.is_file():
            raise FileNotFoundError(f"Image file does not exist: {path}")
        reader = QImageReader(str(path))
        reader.setDecideFormatFromContent(True)
        image = reader.read()
        if image.isNull():
            raise ValueError(f"Could not decode image {path}: {reader.errorString()}")
        hasher = hashlib.sha256()
        with path.open("rb") as source:
            for block in iter(lambda: source.read(1024 * 1024), b""):
                hasher.update(block)
        digest = hasher.hexdigest()
        asset_id = self.store.add_media_asset(
            path=path,
            media_type="image",
            file_size=path.stat().st_size,
            width=image.width(),
            height=image.height(),
            sha256=digest,
        )
        return json.dumps(
            {
                "asset_id": asset_id,
                "path": str(path.resolve()),
                "width": image.width(),
                "height": image.height(),
            }
        )

    def _complete_image_import(self, result: str) -> None:
        try:
            outcome = json.loads(result)
            path = str(outcome["path"])
            width = int(outcome["width"])
            height = int(outcome["height"])
        except (json.JSONDecodeError, KeyError, TypeError, ValueError):
            logger.error("Image import did not produce validated media metadata: %s", result)
            self.media_status.setText(result)
            QMessageBox.warning(self, "Image import failed", result)
            return
        self.refresh_media_bin()
        self.media_status.setText(f"Verified image {width}×{height}: {path}")

    def refresh_media_bin(self) -> None:
        try:
            assets = self.store.list_media_assets()
        except (sqlite3.Error, ValueError) as exc:
            self.media_status.setText(f"Could not load persisted media catalog: {exc}")
            logger.exception("Could not load persisted media catalog")
            return
        self.media_bin.clear()
        for asset in assets:
            path = Path(asset["path"])
            item = QTreeWidgetItem(
                [path.name, f"Image — {asset['width']}×{asset['height']} — {asset['status']}"]
            )
            item.setData(0, Qt.ItemDataRole.UserRole, str(path))
            item.setToolTip(0, f"{path}\nSHA-256: {asset['sha256']}")
            if not path.is_file():
                item.setText(1, "MISSING")
                item.setToolTip(1, "Source file is unavailable; relinking is not implemented.")
            self.media_bin.addTopLevelItem(item)
        self.media_empty.setVisible(not assets)
        if assets:
            self.media_status.setText(f"{len(assets)} persisted image asset(s).")

    def _open_current_media(self) -> None:
        item = self.media_bin.currentItem()
        if item is None:
            return
        path = Path(item.data(0, Qt.ItemDataRole.UserRole))
        if not path.is_file():
            QMessageBox.warning(self, "Media file missing", f"The indexed image is missing: {path}")
            return
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
            QMessageBox.warning(self, "Could not open image", str(path))

    def copy_local_api_token(self) -> None:
        try:
            token = self.local_api.token
        except (OSError, RuntimeError) as exc:
            QMessageBox.critical(
                self,
                "VS Code bridge unavailable",
                f"Could not access the encrypted local credential store: {exc}",
            )
            return
        QApplication.clipboard().setText(token)
        QMessageBox.information(
            self,
            "Connection token copied",
            "The local API token is copied to the clipboard. Paste it into the "
            "VS Code extension's secure token prompt; do not share it.",
        )

    def check_blender(self) -> None:
        self.blender_status.setText("Blender: checking...")
        worker = Worker(self._blender_status, "Blender check")
        worker.signals.completed.connect(self.blender_status.setText)
        self.thread_pool.start(worker)

    def check_comfyui(self) -> None:
        self.comfy_status.setText("ComfyUI: checking...")
        worker = Worker(self._comfyui_status, "ComfyUI health check")
        worker.signals.completed.connect(self.comfy_status.setText)
        self.thread_pool.start(worker)

    def _blender_status(self) -> str:
        from ai_production_pipeline_studio.integrations.blender import (
            BlenderConnectionError,
            find_blender,
            inspect_blender,
        )

        executable = find_blender(self.settings.blender_executable)
        if executable is None:
            return "Blender: not found; configure its executable path."
        try:
            installation = inspect_blender(executable)
        except BlenderConnectionError as exc:
            return f"Blender: {exc}"
        return f"Blender {installation.version}: {installation.executable}"

    def _comfyui_status(self) -> str:
        client = ComfyUIClient(
            self.settings.comfyui_base_url,
            self.settings.connection_timeout_seconds,
        )
        try:
            health = client.health_check()
        except ComfyUIConnectionError as exc:
            return f"ComfyUI ({exc.category}): {exc}"
        return f"ComfyUI: {health.detail}"

    def _preflight_director_workflow(
        self, plan_id: str, output_type: WorkflowOutput
    ) -> None:
        settings = self.settings
        pinned = self.director_panel.pending_workflow()
        start_workflow = self.director_panel.pending_start_workflow()
        picture_workflow = self.director_panel.pending_picture_workflow()
        worker = Worker(
            lambda: self._director_workflow_preflight(
                settings, output_type, pinned, start_workflow, picture_workflow
            ),
            "AI Director ComfyUI preflight",
        )
        worker.signals.completed.connect(
            partial(self._complete_director_preflight, plan_id, output_type)
        )
        self.thread_pool.start(worker)

    @staticmethod
    def _director_workflow_preflight(
        settings: AppSettings,
        output_type: WorkflowOutput,
        pinned_workflow: Path | None = None,
        start_workflow: Path | None = None,
        picture_workflow: Path | None = None,
    ) -> str:
        try:
            workflow_path = pinned_workflow or workflow_for_output(settings, output_type)
        except (ComfyUIConnectionError, OSError, ValueError) as exc:
            return json.dumps({"ready": False, "detail": str(exc)})
        if workflow_path is None:
            return json.dumps(
                {"ready": False, "detail": f"No ComfyUI {output_type} workflow is configured."}
            )
        try:
            spec = load_workflow_spec(workflow_path)
            if spec.output_type != output_type:
                return json.dumps(
                    {
                        "ready": False,
                        "detail": (
                            f"Selected workflow produces {spec.output_type}, "
                            f"not the requested {output_type} output."
                        ),
                    }
                )
            if spec.output_type == "video":
                ffprobe = validate_media_tool("ffprobe", settings.ffprobe_executable)
                if not ffprobe["connected"]:
                    return json.dumps(
                        {
                            "ready": False,
                            "detail": str(ffprobe["error"] or "FFprobe is unavailable."),
                        }
                    )
            legacy_route = pinned_workflow is None and uses_legacy_workflow_route(
                settings, output_type
            )
            if legacy_route and (
                not settings.comfyui_positive_prompt_node_id
                or not settings.comfyui_positive_prompt_input
            ):
                return json.dumps(
                    {
                        "ready": False,
                        "detail": "Explicit positive-prompt node and input mappings are required.",
                    }
                )
            if legacy_route and (
                spec.positive_prompt.node_id != settings.comfyui_positive_prompt_node_id
                or spec.positive_prompt.input_name != settings.comfyui_positive_prompt_input
            ):
                return json.dumps(
                    {
                        "ready": False,
                        "detail": "Workflow prompt mapping does not match Studio settings.",
                    }
                )
            if legacy_route and settings.comfyui_negative_prompt_node_id and (
                spec.negative_prompt is None
                or spec.negative_prompt.node_id != settings.comfyui_negative_prompt_node_id
                or spec.negative_prompt.input_name != settings.comfyui_negative_prompt_input
            ):
                return json.dumps(
                    {
                        "ready": False,
                        "detail": "Workflow negative-prompt mapping does not match Studio settings.",
                    }
                )
            client = ComfyUIClient(
                settings.comfyui_base_url,
                settings.connection_timeout_seconds,
            )
            health = client.health_check()
            missing_nodes = client.validate_workflow(spec.workflow)
            for extra in (start_workflow, picture_workflow):
                if extra is not None:
                    extra_nodes = client.validate_workflow(load_workflow_spec(extra).workflow)
                    missing_nodes = sorted({*missing_nodes, *extra_nodes})
        except (ComfyUIConnectionError, OSError) as exc:
            return json.dumps({"ready": False, "detail": f"{type(exc).__name__}: {exc}"})
        if missing_nodes:
            return json.dumps(
                {
                    "ready": False,
                    "detail": f"ComfyUI is online, but workflow node classes are missing: "
                    f"{', '.join(missing_nodes)}.",
                }
            )
        return json.dumps(
            {
                "ready": True,
                "detail": (
                    f"{health.detail} Workflow JSON and all {len(spec.workflow)} "
                    f"workflow node classes validated; output type is {spec.output_type}."
                ),
            }
        )

    def _complete_director_preflight(
        self, plan_id: str, output_type: WorkflowOutput, result: str
    ) -> None:
        try:
            outcome = json.loads(result)
            ready = outcome.get("ready") is True
            detail = str(outcome["detail"])
        except (json.JSONDecodeError, AttributeError, KeyError, TypeError) as exc:
            logger.error("Invalid AI Director preflight response: %s", exc)
            ready = False
            detail = result
        self.director_panel.complete_preflight(
            plan_id, ready=ready, detail=detail, output_type=output_type
        )

    def start_comfyui(self) -> None:
        executable = self.settings.comfyui_startup_executable
        if executable is None:
            QMessageBox.information(
                self,
                "Configure ComfyUI first",
                "Set an explicit ComfyUI startup executable and optional arguments in Configure paths.",
            )
            return
        self.comfy_status.setText("ComfyUI: launching configured command and waiting for API...")
        worker = Worker(self._start_comfyui_operation, "ComfyUI startup")
        worker.signals.completed.connect(self.comfy_status.setText)
        self.thread_pool.start(worker)

    def _start_comfyui_operation(self) -> str:
        executable = self.settings.comfyui_startup_executable
        if executable is None:
            return "ComfyUI: startup command is not configured."
        process = launch_configured_comfyui(
            executable,
            self.settings.comfyui_startup_args,
            self.settings.comfyui_installation_dir,
        )
        client = ComfyUIClient(
            self.settings.comfyui_base_url,
            self.settings.connection_timeout_seconds,
        )
        try:
            health = wait_for_comfyui(
                client,
                self.settings.comfyui_startup_timeout_seconds,
                process=process,
            )
        except ComfyUIConnectionError as exc:
            if process.poll() is not None:
                return (
                    f"ComfyUI startup process exited with code {process.returncode}; "
                    f"{exc.category}: {exc}"
                )
            return f"ComfyUI startup did not complete ({exc.category}): {exc}"
        return f"ComfyUI started and API is responding: {health.detail}"

    def add_task(self) -> None:
        from PySide6.QtWidgets import QInputDialog

        selected_kind, accepted = QInputDialog.getItem(
            self,
            "Task type",
            "Choose the operation to run:",
            [
                "Blender starter scene",
                "Blender CGI headphones campaign (30s)",
                "ComfyUI image generation",
            ],
            0,
            False,
        )
        if not accepted:
            return
        campaign_selected = selected_kind == "Blender CGI headphones campaign (30s)"
        campaign_profile: str | None = None
        if campaign_selected:
            selected_profile, accepted = QInputDialog.getItem(
                self,
                "Campaign render quality",
                "Choose a render profile:",
                [
                    "Draft — 960×540, faster review",
                    "Final — 1920×1080",
                ],
                0,
                False,
            )
            if not accepted:
                return
            campaign_profile = "draft" if selected_profile.startswith("Draft") else "final"
            width, height = (960, 540) if campaign_profile == "draft" else (1920, 1080)
            confirmation = QMessageBox.question(
                self,
                "Queue Blender CGI campaign",
                f"This queues the fixed unbranded 30-second headphones campaign at "
                f"{width}x{height}/30 fps ({campaign_profile} profile). Rendering may "
                "take a long time. Queue it?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if confirmation != QMessageBox.StandardButton.Yes:
                return
            title = "Headphones CGI campaign"
            brief = (
                f"Fixed unbranded Blender CGI preset: 30 seconds, {width}x{height}, 30 fps "
                f"({campaign_profile} profile). Custom briefs, product models, branding, "
                "and audio are not applied."
            )
        else:
            brief, accepted = QInputDialog.getMultiLineText(
                self,
                "New production task",
                "Task brief or positive prompt:",
            )
            if not accepted:
                return
            brief = brief.strip()
            if not brief:
                QMessageBox.warning(self, "Task brief required", "Enter a non-empty task brief.")
                return
            title = brief.splitlines()[0][:200]
        negative_prompt = None
        kind = {
            "Blender starter scene": TaskKind.BLENDER_STARTER_SCENE,
            "Blender CGI headphones campaign (30s)": TaskKind.BLENDER_CG_CAMPAIGN,
            "ComfyUI image generation": TaskKind.COMFYUI_GENERATION,
        }[selected_kind]
        if kind is TaskKind.COMFYUI_GENERATION and self.settings.comfyui_negative_prompt_node_id:
            negative_prompt, accepted = QInputDialog.getMultiLineText(
                self,
                "Negative prompt",
                "Optional negative prompt (leave blank to skip):",
            )
            if not accepted:
                return
        try:
            task = ProductionTask(
                title=title,
                description=brief,
                kind=kind,
                campaign_profile=campaign_profile,
                positive_prompt=brief if kind is TaskKind.COMFYUI_GENERATION else None,
                negative_prompt=negative_prompt.strip() or None
                if negative_prompt is not None
                else None,
            )
            self.store.add_task(task)
            self.engine.wake()
        except (ValidationError, sqlite3.Error, OSError) as exc:
            logger.exception("Could not save production task")
            QMessageBox.critical(self, "Could not save task", str(exc))
            return
        self.refresh_tasks()

    def retry_selected(self) -> None:
        task = self._selected_task()
        if task is None:
            return
        try:
            self.engine.retry(task.task_id)
        except (ValueError, KeyError, sqlite3.Error) as exc:
            QMessageBox.warning(self, "Could not retry task", str(exc))

    def cancel_selected(self) -> None:
        task = self._selected_task()
        if task is None:
            return
        try:
            self.engine.cancel(task.task_id)
        except (ValueError, KeyError, sqlite3.Error) as exc:
            QMessageBox.warning(self, "Could not cancel task", str(exc))

    def _selected_task(self) -> ProductionTask | None:
        row = self.task_table.currentRow()
        if row < 0:
            QMessageBox.information(self, "Select a task", "Select a task row first.")
            return None
        item = self.task_table.item(row, 0)
        return self.store.get_task(item.data(Qt.ItemDataRole.UserRole)) if item else None

    def refresh_tasks(self) -> None:
        try:
            tasks = self.store.list_tasks()
        except sqlite3.Error:
            logger.exception("Could not refresh task queue")
            return
        self.task_table.setRowCount(len(tasks))
        for row, task in enumerate(tasks):
            title_item = QTableWidgetItem(task.title)
            title_item.setData(Qt.ItemDataRole.UserRole, task.task_id)
            self.task_table.setItem(row, 0, title_item)
            self.task_table.setItem(row, 1, QTableWidgetItem(task.status.value))
            self.task_table.setItem(row, 2, QTableWidgetItem(f"{task.progress}%"))
            self.task_table.setItem(row, 3, QTableWidgetItem(task.current_step))
            self.task_table.setItem(
                row,
                4,
                QTableWidgetItem(task.last_progress_at.astimezone().strftime("%H:%M:%S")),
            )
        self.director_panel.refresh_current_plan()
        self.show_selected_task()

    def show_selected_task(self) -> None:
        task = self._selected_task_silent()
        if task is None:
            self.task_details.clear()
            return
        details = [
            f"Task ID: {task.task_id}",
            f"Operation: {task.kind.value}",
            f"Brief: {task.description or '(no additional brief)'}",
            "Plan:",
            *(f"  {index}. {step}" for index, step in enumerate(task.plan, 1)),
            f"Retry count: {task.retry_count}",
        ]
        if task.next_retry_at is not None:
            details.append(f"Next retry: {task.next_retry_at.astimezone().isoformat()}")
        if task.remote_job_id:
            details.append(
                f"ComfyUI job: {task.remote_job_id} ({task.remote_job_status or 'unknown'})"
            )
        if task.output_artifacts:
            details.append("Artifacts:")
            details.extend(f"  {path}" for path in task.output_artifacts)
        if task.error_info:
            details.extend(["Error:", task.error_info])
        if task.logs:
            details.append("Execution log:")
            details.extend(task.logs)
        details.append("Task events:")
        details.extend(
            f"  {event['created_at']} [{event['event_type']}] {event['message']}"
            for event in self.store.list_events(task.task_id, limit=20)
        )
        self.task_details.setPlainText("\n".join(details))

    def _selected_task_silent(self) -> ProductionTask | None:
        row = self.task_table.currentRow()
        item = self.task_table.item(row, 0) if row >= 0 else None
        return self.store.get_task(item.data(Qt.ItemDataRole.UserRole)) if item else None

    def configure_settings(self) -> None:
        dialog = SettingsDialog(self.settings, self, self.action_registry)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            updated = dialog.updated_settings(self.settings)
            save_settings(updated)
        except (ValidationError, OSError) as exc:
            logger.exception("Could not save integration settings")
            QMessageBox.critical(self, "Settings were not saved", str(exc))
            return
        self.settings = updated
        self.engine.settings = updated
        self.local_api.settings = updated
        self.director_panel.refresh_dependency_status()
        self.refresh_diagnostics()

    def refresh_diagnostics(self) -> None:
        self.diagnostics_text.setPlainText("Collecting local diagnostics…")
        worker = Worker(self._diagnostics_report, "Diagnostics")
        worker.signals.completed.connect(self._display_diagnostics)
        self.thread_pool.start(worker)

    def _diagnostics_report(self) -> str:
        report = collect_diagnostics(self.settings, self.store)
        return json.dumps(report, indent=2, ensure_ascii=True)

    def _display_diagnostics(self, report: str) -> None:
        self.diagnostics_text.setPlainText(report)
        try:
            parsed = json.loads(report)
        except json.JSONDecodeError:
            return
        self.blender_status.setText(f"Blender: {parsed.get('blender', 'unknown')}")
        self.comfy_status.setText(
            f"ComfyUI [{parsed.get('comfyui_category', 'unknown')}]: "
            f"{parsed.get('comfyui_status', 'unknown')}"
        )
        self._write_integration_capabilities(parsed)

    def _write_integration_capabilities(self, diagnostics: dict[str, object]) -> None:
        ffmpeg = diagnostics.get("ffmpeg")
        ffprobe = diagnostics.get("ffprobe")
        ffmpeg_connected = isinstance(ffmpeg, dict) and ffmpeg.get("connected") is True
        ffprobe_connected = isinstance(ffprobe, dict) and ffprobe.get("connected") is True
        blender_status = str(diagnostics.get("blender", "unknown"))
        comfy_connected = diagnostics.get("comfyui_category") == "connected"
        workflow_configured = any(
            (
                self.settings.comfyui_workflow_file,
                self.settings.comfyui_image_workflow_file,
                self.settings.comfyui_video_workflow_file,
            )
        )
        capabilities = {
            "blender": {
                "status": "AVAILABLE" if blender_status.startswith("Blender ") else "BLOCKED",
                "evidence": blender_status,
            },
            "comfyui_api": {
                "status": "AVAILABLE" if comfy_connected else "BLOCKED",
                "evidence": str(diagnostics.get("comfyui_status", "unknown")),
            },
            "comfyui_storyboard_generation": {
                "status": ("AVAILABLE" if comfy_connected and workflow_configured else "BLOCKED"),
                "evidence": (
                    "The local API is reachable and an API-format workflow is configured."
                    if comfy_connected and workflow_configured
                    else "Requires a reachable local ComfyUI API and an explicitly mapped workflow."
                ),
            },
            "ffmpeg": {
                "status": "AVAILABLE" if ffmpeg_connected else "BLOCKED",
                "evidence": ffmpeg,
            },
            "ffprobe": {
                "status": "AVAILABLE" if ffprobe_connected else "BLOCKED",
                "evidence": ffprobe,
            },
            "video_graph_import": {
                "status": ("AVAILABLE" if ffmpeg_connected and ffprobe_connected else "BLOCKED"),
                "evidence": "Requires both FFmpeg and FFprobe.",
            },
            "video_graph_export": {
                "status": "AVAILABLE" if ffmpeg_connected else "BLOCKED",
                "evidence": "Requires FFmpeg.",
            },
            "limitations": [
                "The AI Director planner is deterministic and does not interpret briefs with an LLM.",
                "Storyboard output is image generation only; finished video assembly is not implemented.",
                "Editing, Roto/Paint, and 3D workspace tabs are disabled because their UI workflows are not implemented.",
                "A reachable ComfyUI API does not verify installed models or custom nodes.",
            ],
        }
        path = self.settings.data_dir / "integration_capabilities.json"
        temporary_path = path.with_suffix(".json.tmp")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary_path.write_text(
                json.dumps(capabilities, indent=2, ensure_ascii=True),
                encoding="utf-8",
            )
            temporary_path.replace(path)
        except OSError:
            logger.exception("Could not write integration capability report")

    def copy_diagnostic_report(self) -> None:
        QApplication.clipboard().setText(self.diagnostics_text.toPlainText())
        QMessageBox.information(
            self,
            "Diagnostic report copied",
            "The local diagnostic report was copied to the clipboard.",
        )

    def closeEvent(self, event: object) -> None:
        self._refresh_timer.stop()
        self.engine.stop()
        self.local_api.stop()
        super().closeEvent(event)  # type: ignore[arg-type]


def acquire_instance_lock(data_dir: Path) -> QLockFile | None:
    """Allow one Studio per data directory; a second one would fail the first one's tasks."""
    data_dir.mkdir(parents=True, exist_ok=True)
    lock = QLockFile(str(data_dir / "studio.lock"))
    lock.setStaleLockTime(0)  # Only a lock left by a process that no longer runs is stale.
    return lock if lock.tryLock(0) else None


def main() -> int:
    app = QApplication(sys.argv)
    try:
        settings = load_settings()
    except (OSError, ValueError) as exc:
        QMessageBox.critical(
            None,
            "Settings could not be loaded",
            f"Fix or move this file, then start the Studio again:\n{settings_path()}\n\n{exc}",
        )
        return 1
    configure_logging(settings.data_dir)
    instance_lock = acquire_instance_lock(settings.data_dir)
    if instance_lock is None:
        QMessageBox.information(
            None,
            "Studio is already running",
            "AI Production Pipeline Studio is already open for this data directory.",
        )
        return 1
    try:
        protect_stored_api_key()
    except (OSError, ValueError):
        logger.exception("Could not encrypt the saved Qwen API key")
    window = StudioWindow(settings)
    window.show()
    window.showMaximized()
    window.activateWindow()
    window.raise_()
    try:
        return app.exec()
    finally:
        instance_lock.unlock()
