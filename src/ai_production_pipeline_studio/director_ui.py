from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable
from fractions import Fraction
from pathlib import Path

from pydantic import ValidationError
from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QImageReader, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ai_production_pipeline_studio.actions import (
    ActionRegistry,
    register_button,
    register_input,
)
from ai_production_pipeline_studio.config import AppSettings
from ai_production_pipeline_studio.director import (
    DirectorPlanStatus,
    ProductionPlan,
    ShotPlan,
    ShotStatus,
    build_production_plan,
    format_seconds,
)
from ai_production_pipeline_studio.integrations.comfyui import (
    ComfyUIConnectionError,
    describe_render_settings,
    load_workflow_spec,
)
from ai_production_pipeline_studio.media import probe_media_file, validate_media_tool
from ai_production_pipeline_studio.model_routing import (
    WorkflowChoice,
    WorkflowOutput,
    start_image_workflow,
    stable_task_seed,
    start_picture_workflow,
    uses_legacy_workflow_route,
    workflow_choices,
    workflow_for_output,
)
from ai_production_pipeline_studio.qwen import create_qwen_shot_plan, release_qwen_model
from ai_production_pipeline_studio.storage import TaskStore
from ai_production_pipeline_studio.tasks import ProductionTask, TaskKind, TaskStatus
from ai_production_pipeline_studio.titles import find_title_font
from ai_production_pipeline_studio.titles_ui import TitlesDialog, finishing_of

logger = logging.getLogger(__name__)


class _QwenPlanSignals(QObject):
    completed = Signal(object, str)


class _QwenPlanWorker(QRunnable):
    def __init__(
        self,
        plan: ProductionPlan,
        base_url: str,
        model: str,
        timeout_seconds: float,
        api_key: str = "",
        output_type: str = "video",
        reasoning: bool = False,
    ) -> None:
        super().__init__()
        self.reasoning = reasoning
        self.output_type = output_type
        self.plan = plan
        self.base_url = base_url
        self.model = model
        self.timeout_seconds = timeout_seconds
        self.api_key = api_key
        self.signals = _QwenPlanSignals()

    def run(self) -> None:
        try:
            plan = create_qwen_shot_plan(
                self.plan,
                base_url=self.base_url,
                model=self.model,
                timeout_seconds=self.timeout_seconds,
                api_key=self.api_key,
                output_type=self.output_type,
                reasoning=self.reasoning,
            )
        except Exception as exc:
            logger.exception("Local Qwen shot planning failed")
            self.signals.completed.emit(None, str(exc))
        else:
            self.signals.completed.emit(plan, "")
        finally:
            release_qwen_model(base_url=self.base_url, model=self.model, api_key=self.api_key)


class DirectorPanel(QWidget):
    preflight_requested = Signal(str, str)

    def __init__(
        self,
        store: TaskStore,
        settings_provider: Callable[[], AppSettings],
        wake_engine: Callable[[], None],
        parent: QWidget | None = None,
        *,
        action_registry: ActionRegistry | None = None,
    ) -> None:
        super().__init__(parent)
        self.store = store
        self.settings_provider = settings_provider
        self.wake_engine = wake_engine
        self.current_plan_id: str | None = None
        self._selected_shot_id: str | None = None
        self._loaded_prompt: tuple[str, str, str, str] | None = None
        self._preflight_block: tuple[str, str, str] | None = None
        self._workflow_configured = False
        self._pending_preflight: tuple[str, str, Path | None] | None = None
        self._opened_takes: set[str] = set()
        self._pending_start_workflow: Path | None = None
        self._pending_picture_workflow: Path | None = None
        self._take_shot_key: tuple[str, str, str] | None = None
        self.action_registry = action_registry
        self._thread_pool = QThreadPool.globalInstance()
        self._qwen_worker: _QwenPlanWorker | None = None

        self.brief = QPlainTextEdit()
        self.brief.setPlaceholderText(
            "Describe the film, product, audience, tone and any required visual beats."
        )
        self.brief.setMaximumHeight(56)
        self.deliverable = QComboBox()
        self.deliverable.addItems(
            [
                "Multi-shot video",
                "Corporate film",
                "Product advertisement",
                "Cinematic scene",
                "Scientific or medical explainer",
                "Social cutdown",
            ]
        )
        self.duration = QSpinBox()
        self.duration.setRange(1, 3600)
        self.duration.setValue(30)
        self.duration.setSuffix(" seconds")
        self.frame_rate = QComboBox()
        for label, numerator, denominator in (
            ("24 fps", 24, 1),
            ("25 fps", 25, 1),
            ("30 fps", 30, 1),
            ("60 fps", 60, 1),
            ("23.976 fps (24000/1001)", 24000, 1001),
        ):
            self.frame_rate.addItem(label, (numerator, denominator))
        self.frame_rate.setCurrentIndex(0)
        self.resolution = QComboBox()
        for label, width, height in (
            ("1920 × 1080 (16:9)", 1920, 1080),
            ("3840 × 2160 (16:9)", 3840, 2160),
            ("1080 × 1920 (9:16)", 1080, 1920),
            ("1080 × 1080 (1:1)", 1080, 1080),
        ):
            self.resolution.addItem(label, (width, height))
        self.generation_output = QComboBox()
        self.generation_output.addItem("Video clips (Wan2.2)", "video")
        self.generation_output.addItem("Storyboard images (Qwen-Image)", "image")
        initial_settings = self.settings_provider()
        initial_output = "video"
        try:
            if workflow_for_output(initial_settings, "video") is None:
                initial_output = "image"
        except (ComfyUIConnectionError, OSError, ValueError) as exc:
            logger.warning("Could not classify the configured legacy workflow: %s", exc)
        self.generation_output.setCurrentIndex(
            max(0, self.generation_output.findData(initial_output))
        )

        self.render_quality = QComboBox()
        self.render_quality.setToolTip(
            "Draft checks the process quickly. Standard is for finished work. Full is the "
            "largest size and keeps the GPU busy much longer."
        )
        brief_form = QGridLayout()
        brief_form.addWidget(QLabel("Production brief"), 0, 0)
        brief_form.addWidget(self.brief, 0, 1, 1, 5)
        for index, (label, widget) in enumerate(
            (
                ("Deliverable", self.deliverable),
                ("Target duration", self.duration),
                ("Frame rate", self.frame_rate),
                ("Resolution", self.resolution),
                ("Shot output", self.generation_output),
                ("Render quality", self.render_quality),
            )
        ):
            row, column = divmod(index, 3)
            brief_form.addWidget(QLabel(label), row + 1, column * 2)
            brief_form.addWidget(widget, row + 1, column * 2 + 1)
        for column in (1, 3, 5):
            brief_form.setColumnStretch(column, 1)

        self.create_button = QPushButton("Create editable plan")
        self._wire_button(
            self.create_button,
            "director.create_plan",
            "Create editable production plan",
            self.create_plan,
            "tests/test_director_ui.py::test_director_panel_creates_and_edits_a_persisted_draft",
            "Persists a typed shot plan with exact rational frame allocation.",
        )
        self.qwen_button = QPushButton("Create shot plan with Qwen")
        self._wire_button(
            self.qwen_button,
            "director.create_qwen_plan",
            "Create Qwen shot plan",
            self.create_qwen_plan,
            "tests/test_director_ui.py::test_qwen_plan_is_generated_asynchronously",
            "Uses the configured local OpenAI-compatible Qwen endpoint and preserves exact timing.",
        )
        self.plan_picker = QComboBox()
        if action_registry is None:
            self.plan_picker.currentIndexChanged.connect(self._select_plan)
        else:
            register_input(
                action_registry,
                self.plan_picker,
                action_id="director.select_saved_plan",
                title="Select saved AI Director plan",
                surface="AI Director",
                handler=self._record_selected_plan,
                signal=self.plan_picker.currentIndexChanged,
                test_id="tests/test_director_ui.py::test_saved_plan_picker_updates_shot_table",
                expected_result="Loads the selected persisted plan into the shot table and details view.",
            )
        self.approve_button = QPushButton("Validate ComfyUI shot workflow")
        self._wire_button(
            self.approve_button,
            "director.approve_storyboard",
            "Approve and queue ComfyUI shot outputs",
            self._request_approval,
            "tests/test_director_ui.py::test_storyboard_approval_requires_live_preflight",
            "After live ComfyUI workflow validation and explicit consent, queues image or video shot jobs.",
        )
        self.assemble_button = QPushButton("Assemble final video")
        self._wire_button(
            self.assemble_button,
            "director.assemble_video",
            "Assemble final Director video",
            self._queue_assembly,
            "tests/test_director_ui.py::test_video_workflow_queues_one_exact_frame_count_task_per_shot",
            "Queues timeline assembly after all generated video shots pass validation.",
            preconditions=("Every planned video shot has completed successfully.",),
        )
        actions = QHBoxLayout()
        actions.addWidget(self.create_button)
        actions.addWidget(self.qwen_button)
        actions.addWidget(self.plan_picker, 1)
        actions.addWidget(self.approve_button)
        actions.addWidget(self.assemble_button)

        self.dependency_status = QLabel()
        self.dependency_status.setWordWrap(True)
        self.dependency_status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.generation_output.currentIndexChanged.connect(self.refresh_dependency_status)
        self.plan_summary = QLabel("Create a plan to see its editable shot breakdown.")
        self.plan_summary.setWordWrap(True)

        self.shot_table = QTableWidget(0, 5)
        self.shot_table.setHorizontalHeaderLabels(
            ["Shot", "Frames", "Duration", "Shot prompt", "Job state"]
        )
        header = self.shot_table.horizontalHeader()
        for column in (0, 1, 2, 4):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.shot_table.setMinimumHeight(150)  # Keep several shots visible when scrolled.
        self.shot_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        if action_registry is None:
            self.shot_table.currentCellChanged.connect(self._select_shot)
        else:
            register_input(
                action_registry,
                self.shot_table,
                action_id="director.select_shot",
                title="Select planned shot",
                surface="AI Director shot table",
                handler=self._select_current_shot,
                signal=self.shot_table.currentCellChanged,
                test_id="tests/test_director_ui.py::test_saved_plan_picker_updates_shot_table",
                expected_result="Loads the shot prompt and status into the inspector.",
            )
        self.prompt_editor = QPlainTextEdit()
        self.prompt_editor.setPlaceholderText(
            "Select a shot to review or edit its generation prompt."
        )
        self.prompt_editor.setMaximumHeight(90)
        self.negative_prompt_editor = QLineEdit()
        self.negative_prompt_editor.setPlaceholderText(
            "Extra things to avoid (optional; the video workflows keep their standard list)"
        )
        self.draw_pictures_button = QPushButton("Draw start pictures")
        self._wire_button(
            self.draw_pictures_button,
            "director.draw_start_pictures",
            "Draw start pictures to look at first",
            self._draw_start_pictures,
            "tests/test_start_pictures.py::test_pictures_can_be_drawn_and_chosen_before_rendering",
            "Draws the start pictures of this plan without rendering any video.",
            preconditions=("A shot is set to start from a new picture.",),
        )
        self.review_picture_button = QPushButton("Review picture…")
        self._wire_button(
            self.review_picture_button,
            "director.review_start_picture",
            "Look at a drawn start picture",
            self._review_start_picture,
            "tests/test_start_pictures.py::test_pictures_can_be_drawn_and_chosen_before_rendering",
            "Uses the drawn picture for the shot, or draws another one.",
            preconditions=("The selected shot has a drawn picture.",),
        )
        self.regenerate_button = QPushButton("Regenerate selected shot")
        self._wire_button(
            self.regenerate_button,
            "director.regenerate_shot",
            "Regenerate selected shot",
            self._regenerate_selected_shot,
            "tests/test_shot_regeneration.py::test_regenerating_one_shot_keeps_earlier_work",
            "Queues a new take of only this shot with a new seed; earlier files are kept.",
            preconditions=("The selected shot's current render has finished.",),
        )
        self.save_prompt_button = QPushButton("Save selected shot prompt")
        self._wire_button(
            self.save_prompt_button,
            "director.save_shot_prompt",
            "Save selected shot prompt",
            self._save_selected_prompt,
            "tests/test_director_ui.py::test_director_panel_creates_and_edits_a_persisted_draft",
            "Persists the selected shot prompt and increments its prompt version.",
            preconditions=("A draft shot is selected.",),
        )
        self.open_output_button = QPushButton("Open selected shot output")
        self._wire_button(
            self.open_output_button,
            "director.open_shot_output",
            "Open selected shot output",
            self._open_selected_shot_output,
            "tests/test_director_ui.py::test_open_storyboard_output",
            "Opens an existing verified shot output without modifying it.",
            preconditions=("The selected shot has an existing verified output.",),
        )
        self.open_final_button = QPushButton("Open final video")
        self._wire_button(
            self.open_final_button,
            "director.open_final_video",
            "Open final Director video",
            self._open_final_video,
            "tests/test_director_ui.py::test_video_workflow_queues_one_exact_frame_count_task_per_shot",
            "Opens the validated final video without modifying it.",
            preconditions=("The Director plan has a validated final video.",),
        )
        self.take_picker = QComboBox()
        self.take_picker.setToolTip("Every take of the selected shot, oldest first.")
        self.use_take_button = QPushButton("Use this take")
        self._wire_button(
            self.use_take_button,
            "director.use_take",
            "Use the selected earlier take",
            self._use_selected_take,
            "tests/test_review_loop.py::test_an_earlier_take_can_be_made_current",
            "Makes an earlier completed take current; the final video must be reassembled.",
            preconditions=("An earlier completed take of the selected shot is chosen.",),
        )
        self.use_take_button.setEnabled(False)
        self.start_picker = QComboBox()
        for label, mode in (
            ("Text only", "none"),
            ("A photo", "photo"),
            ("Previous shot's last frame", "previous"),
            ("A new picture drawn first", "generated"),
        ):
            self.start_picker.addItem(label, mode)
        self.start_picker.setToolTip(
            "What the video clip of this shot begins with. A picture becomes its first frame; "
            "it is not just a style reference."
        )
        self.start_picker.setEnabled(False)
        self.photo_button = QPushButton("Choose photo…")
        self._wire_button(
            self.photo_button,
            "director.choose_start_photo",
            "Choose the photo a shot starts from",
            self._choose_start_photo,
            "tests/test_start_pictures.py::test_a_photo_is_chosen_per_shot_and_queued_with_a_guided_workflow",
            "Saves a picture as the first frame of the selected shot's next take.",
            preconditions=("A video shot is selected.",),
        )
        self.photo_button.setEnabled(False)
        take_row = QHBoxLayout()
        take_row.addWidget(QLabel("Takes"))
        take_row.addWidget(self.take_picker, 1)
        take_row.addWidget(self.use_take_button)
        take_row.addWidget(QLabel("Starts from"))
        take_row.addWidget(self.start_picker)
        take_row.addWidget(self.photo_button)
        if action_registry is None:
            self.take_picker.currentIndexChanged.connect(self._update_take_buttons)
            self.render_quality.currentIndexChanged.connect(self._change_quality)
            self.start_picker.currentIndexChanged.connect(self._change_start)
        else:
            for action_id, widget, title, handler, result in (
                (
                    "director.input.take",
                    self.take_picker,
                    "Choose a take",
                    self._record_take,
                    "Selects which take the open and use buttons apply to.",
                ),
                (
                    "director.input.render_quality",
                    self.render_quality,
                    "Select render quality",
                    self._record_quality,
                    "Selects the workflow used for the next approval or regeneration.",
                ),
                (
                    "director.input.shot_start",
                    self.start_picker,
                    "Choose what a shot starts from",
                    self._record_start,
                    "Saves the first-frame choice for the selected shot's next take.",
                ),
            ):
                register_input(
                    action_registry,
                    widget,
                    action_id=action_id,
                    title=title,
                    surface="AI Director",
                    handler=handler,
                    signal=widget.currentIndexChanged,
                    test_id="tests/test_review_loop.py::test_quality_choice_is_pinned_to_the_queued_tasks",
                    expected_result=result,
                )
        self.picture_prompt = QLineEdit()
        self.picture_prompt.setPlaceholderText(
            "What the new start picture shows (the shot prompt is used if empty)"
        )
        self.picture_prompt.setMaxLength(20_000)
        self.picture_prompt.setVisible(False)
        if action_registry is None:
            self.picture_prompt.editingFinished.connect(self._save_picture_prompt)
        else:
            register_input(
                action_registry,
                self.picture_prompt,
                action_id="director.input.picture_prompt",
                title="Describe the new start picture",
                surface="AI Director",
                handler=self._record_picture_prompt,
                signal=self.picture_prompt.editingFinished,
                test_id="tests/test_start_pictures.py::test_a_new_picture_is_drawn_before_the_clip_starts_from_it",
                expected_result="Saves what the selected shot's new start picture shows.",
            )
        self.soundtrack_path = QLineEdit()
        self.soundtrack_path.setReadOnly(True)
        self.soundtrack_path.setPlaceholderText("Optional music file (AAC, MP3, WAV, or other FFmpeg audio)")
        self.select_soundtrack_button = QPushButton("Select soundtrack…")
        self._wire_button(
            self.select_soundtrack_button,
            "director.select_soundtrack",
            "Select optional soundtrack",
            self._select_soundtrack,
            "tests/test_director_ui.py::test_soundtrack_selection_is_persisted",
            "Validates and persists an optional audio source for final assembly.",
            preconditions=("A Director plan is selected and assembly has not been queued.",),
        )
        self.clear_soundtrack_button = QPushButton("Clear")
        self._wire_button(
            self.clear_soundtrack_button,
            "director.clear_soundtrack",
            "Clear optional soundtrack",
            self._clear_soundtrack,
            "tests/test_director_ui.py::test_soundtrack_selection_is_persisted",
            "Removes the selected optional audio source from the plan.",
        )
        self.titles_button = QPushButton("Finishing…")
        self.titles_button.setToolTip(
            "Titles, subtitles, voiceover, end card and transitions added at assembly."
        )
        self._wire_button(
            self.titles_button,
            "director.edit_titles",
            "Edit finishing: text, voiceover, end card and transitions",
            self._edit_titles,
            "tests/test_titles.py::test_saving_titles_after_assembly_allows_a_new_final_video",
            "Saves finishing settings for assembly; an existing final video must be rebuilt.",
            preconditions=("A Director video plan is selected and assembly is not running.",),
        )
        self.titles_button.setEnabled(False)
        soundtrack_row = QHBoxLayout()
        soundtrack_row.addWidget(self.soundtrack_path, 1)
        soundtrack_row.addWidget(self.select_soundtrack_button)
        soundtrack_row.addWidget(self.clear_soundtrack_button)
        soundtrack_row.addWidget(self.titles_button)
        self.plan_details = QPlainTextEdit()
        self.plan_details.setReadOnly(True)
        self.plan_details.setPlaceholderText("Validated plan JSON and provenance appear here.")
        self.plan_details.setVisible(False)  # Hidden by default to keep shot controls on screen.
        self.show_details = QCheckBox("Show plan JSON")
        if action_registry is None:
            self.show_details.toggled.connect(self.plan_details.setVisible)
        else:
            register_input(
                action_registry,
                self.show_details,
                action_id="director.input.show_plan_json",
                title="Show plan JSON",
                surface="AI Director",
                handler=self._toggle_details,
                signal=self.show_details.toggled,
                test_id="tests/test_review_loop.py::test_plan_json_is_shown_on_request",
                expected_result="Shows or hides the validated plan JSON.",
            )
        detail_splitter = QSplitter(Qt.Orientation.Vertical)
        shot_panel = QWidget()
        shot_layout = QVBoxLayout(shot_panel)
        shot_layout.addWidget(self.shot_table, 1)
        shot_layout.addWidget(self.prompt_editor)
        shot_layout.addWidget(self.negative_prompt_editor)
        shot_layout.addLayout(take_row)
        shot_layout.addWidget(self.picture_prompt)
        picture_row = QHBoxLayout()
        picture_row.addWidget(self.draw_pictures_button)
        picture_row.addWidget(self.review_picture_button)
        picture_row.addStretch(1)
        shot_layout.addLayout(picture_row)
        shot_layout.addLayout(soundtrack_row)
        shot_actions = QHBoxLayout()
        shot_actions.addWidget(self.save_prompt_button)
        shot_actions.addWidget(self.regenerate_button)
        shot_actions.addWidget(self.open_output_button)
        shot_actions.addWidget(self.open_final_button)
        shot_actions.addWidget(self.show_details)
        shot_layout.addLayout(shot_actions)
        detail_splitter.addWidget(shot_panel)
        detail_splitter.addWidget(self.plan_details)
        detail_splitter.setStretchFactor(0, 3)
        detail_splitter.setStretchFactor(1, 2)

        # Long lists must not force the whole panel wider than the window.
        for combo in (self.plan_picker, self.take_picker, self.render_quality):
            combo.setSizeAdjustPolicy(
                QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
            )
            combo.setMinimumContentsLength(14)
        layout = QVBoxLayout(self)
        layout.setSpacing(4)
        shot_layout.setSpacing(4)
        shot_layout.setContentsMargins(0, 0, 0, 0)
        layout.addLayout(brief_form)
        layout.addLayout(actions)
        layout.addWidget(self.dependency_status)
        layout.addWidget(self.plan_summary)
        layout.addWidget(detail_splitter, 1)
        if action_registry is not None:
            for action_id, widget, signal, title, result in (
                (
                    "director.input.brief",
                    self.brief,
                    self.brief.textChanged,
                    "Edit production brief",
                    "Updates the visible production brief input.",
                ),
                (
                    "director.input.deliverable",
                    self.deliverable,
                    self.deliverable.currentIndexChanged,
                    "Select deliverable",
                    "Updates the selected deliverable input.",
                ),
                (
                    "director.input.duration",
                    self.duration,
                    self.duration.valueChanged,
                    "Set target duration",
                    "Updates the target video duration input.",
                ),
                (
                    "director.input.frame_rate",
                    self.frame_rate,
                    self.frame_rate.currentIndexChanged,
                    "Select frame rate",
                    "Updates the rational frame-rate input.",
                ),
                (
                    "director.input.resolution",
                    self.resolution,
                    self.resolution.currentIndexChanged,
                    "Select resolution",
                    "Updates the selected export dimensions.",
                ),
                (
                    "director.input.shot_prompt",
                    self.prompt_editor,
                    self.prompt_editor.textChanged,
                    "Edit selected shot prompt",
                    "Updates the visible selected-shot prompt draft.",
                ),
                (
                    "director.input.shot_negative_prompt",
                    self.negative_prompt_editor,
                    self.negative_prompt_editor.textChanged,
                    "Edit selected shot negative prompt",
                    "Updates the visible selected-shot negative prompt draft.",
                ),
            ):
                register_input(
                    action_registry,
                    widget,
                    action_id=action_id,
                    title=title,
                    surface="AI Director brief form",
                    handler=lambda widget=widget: self._record_input(widget),
                    signal=signal,
                    test_id="tests/test_director_ui.py::test_director_panel_creates_and_edits_a_persisted_draft",
                    expected_result=result,
                )
        self.refresh_plan_picker()
        self.refresh_dependency_status()

    def _wire_button(
        self,
        button: QPushButton,
        action_id: str,
        title: str,
        handler: Callable[[], object],
        test_id: str,
        expected_result: str,
        *,
        preconditions: tuple[str, ...] = (),
    ) -> None:
        if self.action_registry is None:
            button.clicked.connect(handler)
            return
        register_button(
            self.action_registry,
            button,
            action_id=action_id,
            title=title,
            surface="AI Director",
            handler=handler,
            tests=(test_id,),
            preconditions=preconditions,
            expected_result=expected_result,
            failure_behavior="A validation or storage error is shown and the plan remains unchanged.",
        )

    @staticmethod
    def _record_input(widget: QWidget) -> str:
        if isinstance(widget, QPlainTextEdit):
            return widget.toPlainText()
        if isinstance(widget, QComboBox):
            return widget.currentText()
        if isinstance(widget, QSpinBox):
            return str(widget.value())
        if isinstance(widget, QLineEdit):
            return widget.text()
        return widget.objectName()

    def _record_selected_plan(self) -> str:
        self._select_plan(self.plan_picker.currentIndex())
        return str(self.plan_picker.currentData() or "")

    def _selected_output_type(self) -> WorkflowOutput:
        return "image" if self.generation_output.currentData() == "image" else "video"

    def _select_current_shot(self) -> str:
        self._select_shot(self.shot_table.currentRow(), self.shot_table.currentColumn(), -1, -1)
        return self._selected_shot_id or ""

    def _toggle_details(self) -> str:
        self.plan_details.setVisible(self.show_details.isChecked())
        return str(self.show_details.isChecked())

    def _record_take(self) -> str:
        self._update_take_buttons()
        return self.take_picker.currentText()

    def _record_quality(self) -> str:
        self._change_quality()
        return self.render_quality.currentText()

    def _change_quality(self, _index: int = -1) -> None:
        self._preflight_block = None
        self.refresh_current_plan()  # Also restores button states for a queued plan.

    def _record_start(self) -> str:
        self._change_start()
        return self.start_picker.currentText()

    def _drawn_picture(self, shot: ShotPlan) -> Path | None:
        """The finished picture waiting to be looked at for a shot, if there is one."""
        task = self.store.get_task(shot.picture_task_id) if shot.picture_task_id else None
        if task is None or task.status is not TaskStatus.COMPLETED:
            return None
        return next(
            (
                path
                for path in task.output_artifacts
                if path.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"} and path.is_file()
            ),
            None,
        )

    def _is_drawing(self, shot: ShotPlan) -> bool:
        task = self.store.get_task(shot.picture_task_id) if shot.picture_task_id else None
        finished = {TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED}
        return task is not None and task.status not in finished

    def _queue_picture(self, plan: ProductionPlan, shot: ShotPlan, *, again: bool) -> None:
        base = self._resolve_workflow("video")[0]
        if base is None:
            raise ValueError("Configure a ComfyUI video workflow first.")
        workflow = self._checked_picture_workflow(start_image_workflow(base))
        prompt = shot.picture_prompt.strip() or shot.prompt
        task = _picture_task(plan, shot, workflow, prompt)
        if again:
            task = task.model_copy(update={"seed": None})
        self.store.set_director_shot_picture(plan.plan_id, shot.shot_id, task)

    def _draw_start_pictures(self) -> None:
        plan = (
            self.store.get_director_plan(self.current_plan_id) if self.current_plan_id else None
        )
        if plan is None:
            return
        wanted = [
            shot
            for shot in sorted(plan.shots, key=lambda item: item.order)
            if shot.start_image == "generated"
            and not self._is_drawing(shot)
            and self._drawn_picture(shot) is None
        ]
        if not wanted:
            QMessageBox.information(
                self,
                "Nothing to draw",
                "Every shot that needs a new picture already has one drawn or being drawn. "
                "Use 'Review picture' to choose it or draw another.",
            )
            return
        try:
            for shot in wanted:
                self._queue_picture(plan, shot, again=False)
        except (ComfyUIConnectionError, OSError, sqlite3.Error, KeyError, ValueError) as exc:
            QMessageBox.warning(self, "Cannot draw start pictures", str(exc))
        self.wake_engine()
        self._display_plan(plan.plan_id)
        self._show_start()

    def _ask_picture_verdict(self, picture: Path) -> str | None:
        """Show a drawn picture; return "use", "again", or None to decide later."""
        dialog = QDialog(self)
        dialog.setWindowTitle("Start picture")
        view = QLabel()
        view.setPixmap(
            QPixmap(str(picture)).scaled(
                960, 540, Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        )
        buttons = QDialogButtonBox()
        use = buttons.addButton("Use this picture", QDialogButtonBox.ButtonRole.AcceptRole)
        again = buttons.addButton("Draw another", QDialogButtonBox.ButtonRole.ActionRole)
        buttons.addButton("Decide later", QDialogButtonBox.ButtonRole.RejectRole)
        verdict: list[str] = []
        use.clicked.connect(lambda: (verdict.append("use"), dialog.accept()))
        again.clicked.connect(lambda: (verdict.append("again"), dialog.accept()))
        buttons.rejected.connect(dialog.reject)
        layout = QVBoxLayout(dialog)
        layout.addWidget(view)
        layout.addWidget(buttons)
        dialog.exec()
        return verdict[0] if verdict else None

    def _review_start_picture(self) -> None:
        selected = self._selected_shot()
        if selected is None:
            return
        plan, shot = selected
        picture = self._drawn_picture(shot)
        if picture is None:
            return
        verdict = self._ask_picture_verdict(picture)
        if verdict == "use":
            self._save_start(plan, shot, "photo", str(picture.resolve()))
        elif verdict == "again":
            try:
                self._queue_picture(plan, shot, again=True)
            except (ComfyUIConnectionError, OSError, sqlite3.Error, KeyError, ValueError) as exc:
                QMessageBox.warning(self, "Cannot draw another picture", str(exc))
                return
            self.wake_engine()
            self._display_plan(plan.plan_id)
            self._show_start()

    def _record_picture_prompt(self) -> str:
        self._save_picture_prompt()
        return self.picture_prompt.text()

    def _save_picture_prompt(self) -> None:
        selected = self._selected_shot()
        if selected is None:
            return
        plan, shot = selected
        text = self.picture_prompt.text().strip()
        if shot.start_image != "generated" or text == shot.picture_prompt:
            return
        self._save_start(plan, shot, shot.start_image, shot.start_image_path, text)

    def _selected_shot(self) -> tuple[ProductionPlan, ShotPlan] | None:
        if self.current_plan_id is None or self._selected_shot_id is None:
            return None
        plan = self.store.get_director_plan(self.current_plan_id)
        if plan is None:
            return None
        shot = next((s for s in plan.shots if s.shot_id == self._selected_shot_id), None)
        return None if shot is None else (plan, shot)

    def _makes_video(self, plan: ProductionPlan) -> bool:
        if any(shot.task_id for shot in plan.shots):
            return all(job.task == "video_clip" for job in plan.generation_jobs)
        return self._selected_output_type() == "video"

    def _show_start(self) -> None:
        selected = self._selected_shot()
        self.start_picker.blockSignals(True)
        if selected is None:
            self.start_picker.setCurrentIndex(0)
            enabled, photo = False, None
        else:
            plan, shot = selected
            self.start_picker.setCurrentIndex(self.start_picker.findData(shot.start_image))
            enabled = self._makes_video(plan)
            photo = shot.start_image_path if shot.start_image == "photo" else None
        self.start_picker.blockSignals(False)
        drawn = selected is not None and selected[1].start_image == "generated"
        self.picture_prompt.setVisible(drawn)
        self.picture_prompt.setEnabled(drawn and enabled)
        if drawn and not self.picture_prompt.hasFocus():
            self.picture_prompt.setText(selected[1].picture_prompt)
            self.picture_prompt.setCursorPosition(0)
        for button in (self.draw_pictures_button, self.review_picture_button):
            button.setVisible(drawn)
        self.draw_pictures_button.setEnabled(drawn and enabled)
        ready = drawn and self._drawn_picture(selected[1]) is not None
        self.review_picture_button.setEnabled(ready and enabled)
        self.start_picker.setEnabled(enabled)
        self.photo_button.setEnabled(enabled)
        name = Path(photo).name if photo else ""
        self.photo_button.setText(
            f"Photo: {name[:24]}{'…' if len(name) > 24 else ''}" if name else "Choose photo…"
        )
        self.photo_button.setToolTip(photo or "")

    def _ask_photo(self) -> str | None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Choose the starting photo", filter="Images (*.png *.jpg *.jpeg *.webp *.bmp)"
        )
        if not path:
            return None
        if not QImageReader(path).canRead():
            QMessageBox.warning(self, "Not a readable image", path)
            return None
        return str(Path(path).resolve())

    def _save_start(
        self,
        plan: ProductionPlan,
        shot: ShotPlan,
        mode: str,
        path: str | None,
        picture_prompt: str | None = None,
    ) -> None:
        try:
            self.store.set_director_shot_start(
                plan.plan_id, shot.shot_id, mode, path, picture_prompt
            )
        except (sqlite3.Error, KeyError, ValueError) as exc:
            QMessageBox.warning(self, "Could not save the starting picture", str(exc))
        self._display_plan(plan.plan_id)
        self._show_start()

    def _choose_start_photo(self) -> None:
        selected = self._selected_shot()
        path = self._ask_photo() if selected else None
        if selected and path:
            self._save_start(*selected, "photo", path)

    def _change_start(self, _index: int = -1) -> None:
        selected = self._selected_shot()
        if selected is None:
            return
        plan, shot = selected
        mode = self.start_picker.currentData()
        if mode == shot.start_image:
            return
        path = shot.start_image_path
        if mode == "photo" and not (path and Path(path).is_file()):
            path = self._ask_photo()
            if path is None:
                self._show_start()
                return
        if mode == "previous" and shot.order == 1:
            QMessageBox.warning(
                self,
                "No previous shot",
                "The first shot has no previous shot to continue from.",
            )
            self._show_start()
            return
        self._save_start(plan, shot, mode, path)

    @staticmethod
    def _check_start_photos(plan: ProductionPlan) -> None:
        for shot in plan.shots:
            if shot.start_image == "photo" and not Path(shot.start_image_path or "").is_file():
                raise ValueError(
                    f"The starting photo of shot {shot.order} no longer exists: "
                    f"{shot.start_image_path}"
                )

    def _start_workflow_for(
        self, plan: ProductionPlan, output_type: WorkflowOutput, base: Path
    ) -> Path | None:
        """The picture-starting workflow this plan needs, or None if every shot is text only."""
        if output_type != "video" or all(shot.start_image == "none" for shot in plan.shots):
            return None
        self._check_start_photos(plan)
        return start_image_workflow(base)

    def _picture_workflow_for(
        self, plan: ProductionPlan, start_workflow: Path | None
    ) -> Path | None:
        """The workflow that draws new start pictures, if any shot asks for one."""
        if start_workflow is None or all(s.start_image != "generated" for s in plan.shots):
            return None
        return self._checked_picture_workflow(start_workflow)

    def _checked_picture_workflow(self, start_workflow: Path) -> Path:
        path = start_picture_workflow(self.settings_provider(), start_workflow)
        if load_workflow_spec(path).output_type != "image":
            raise ValueError(f"The picture workflow does not produce a picture: {path}")
        return path

    def pending_picture_workflow(self) -> Path | None:
        """The picture workflow the requested preflight must also check, if any."""
        return self._pending_picture_workflow

    def pending_start_workflow(self) -> Path | None:
        """The second workflow the requested preflight must also check, if any."""
        return self._pending_start_workflow

    def _previous_take(self, plan: ProductionPlan, shot: ShotPlan) -> ProductionTask:
        previous = next(item for item in plan.shots if item.order == shot.order - 1)
        task = self.store.get_task(previous.task_id) if previous.task_id else None
        if task is None or task.status in {TaskStatus.FAILED, TaskStatus.CANCELLED}:
            raise ValueError(
                f"Render shot {previous.order} successfully before continuing from it."
            )
        return task

    def _shot_checks(self, plan: ProductionPlan, shot: ShotPlan) -> list[str]:
        """Reasons a person should look again at this shot's current take."""
        checks = list(shot.quality_warnings)
        task = self.store.get_task(shot.task_id) if shot.task_id else None
        if task is not None and shot.start_image == "previous" and task.start_from_task_id:
            previous = next((s for s in plan.shots if s.order == shot.order - 1), None)
            if previous is not None and previous.task_id != task.start_from_task_id:
                checks.append("previous shot changed since this take")
        return checks

    def _choices(self, output_type: WorkflowOutput) -> list[WorkflowChoice]:
        try:
            return workflow_choices(self.settings_provider(), output_type)
        except (ComfyUIConnectionError, OSError, ValueError):
            return []  # The caller reports why the configured workflow is unusable.

    def _populate_quality(self, output_type: WorkflowOutput) -> None:
        choices = self._choices(output_type)
        wanted = [(choice.label, str(choice.path)) for choice in choices]
        shown = [
            (self.render_quality.itemText(index), self.render_quality.itemData(index))
            for index in range(self.render_quality.count())
        ]
        if wanted == shown:
            return
        previous = self.render_quality.currentData()
        self.render_quality.blockSignals(True)
        self.render_quality.clear()
        for label, path in wanted:
            self.render_quality.addItem(label, path)
        index = self.render_quality.findData(previous)
        if index < 0:
            # The level below the highest is the everyday choice; the highest loads the
            # GPU much longer and is used only when picked.
            standard = next((str(c.path) for c in choices if c.quality == "standard"), None)
            index = max(0, self.render_quality.findData(standard))
        self.render_quality.setCurrentIndex(index)
        self.render_quality.blockSignals(False)
        self.render_quality.setEnabled(len(wanted) > 1)

    def _resolve_workflow(
        self, output_type: WorkflowOutput
    ) -> tuple[Path | None, Path | None, str | None]:
        """Return the workflow to use, the path to pin on tasks, and its description."""
        choices = self._choices(output_type)
        if not choices:
            return workflow_for_output(self.settings_provider(), output_type), None, None
        choice = choices[0]
        if output_type == self._selected_output_type():
            selected = self.render_quality.currentData()
            choice = next((item for item in choices if str(item.path) == selected), choice)
        return choice.path, choice.path if choice.quality else None, choice.label

    def pending_workflow(self) -> Path | None:
        """The pinned workflow of the preflight that is currently being requested."""
        return self._pending_preflight[2] if self._pending_preflight else None

    def refresh_dependency_status(self) -> None:
        settings = self.settings_provider()
        output_type = self._selected_output_type()
        self._populate_quality(output_type)
        try:
            workflow = self._resolve_workflow(output_type)[0]
        except (ComfyUIConnectionError, OSError, ValueError) as exc:
            workflow = None
            detail = f"Shot generation is blocked: {exc}"
            enabled = False
            self.dependency_status.setText(detail)
            self._workflow_configured = enabled
            self.approve_button.setEnabled(enabled)
            self.approve_button.setText(f"Validate ComfyUI {output_type} workflow")
            self.approve_button.setToolTip(detail)
            return
        output_name = "shot outputs"
        if workflow is None:
            detail = (
                f"Shot generation is blocked: no ComfyUI {output_type} workflow is configured. "
                "Choose the matching image or video API workflow in Configure paths."
            )
            enabled = False
        elif not workflow.is_file():
            detail = (
                f"Shot generation is blocked: configured workflow file does not exist: {workflow}."
            )
            enabled = False
        elif uses_legacy_workflow_route(settings, output_type) and not (
            settings.comfyui_positive_prompt_node_id and settings.comfyui_positive_prompt_input
        ):
            detail = (
                "Shot generation is blocked: configure an explicit positive-prompt mapping."
            )
            enabled = False
        else:
            try:
                spec = load_workflow_spec(workflow)
            except (ComfyUIConnectionError, OSError, ValueError) as exc:
                detail = f"Shot generation is blocked: {exc}"
                enabled = False
            else:
                output_name = "video clips" if spec.output_type == "video" else "storyboard images"
                if spec.output_type != output_type:
                    detail = (
                        f"Shot generation is blocked: selected workflow produces "
                        f"{spec.output_type}, but the selected output is {output_type}."
                    )
                    enabled = False
                else:
                    detail = (
                        f"Workflow for {output_name}: {workflow.name}. "
                        "ComfyUI is checked before approval."
                    )
                    enabled = True
        self.dependency_status.setText(detail)
        self.dependency_status.setToolTip(str(workflow) if workflow else "")
        self._workflow_configured = enabled
        self.approve_button.setEnabled(enabled)
        if enabled:
            self.approve_button.setText(f"Validate ComfyUI and queue {output_name}")
        else:
            self.approve_button.setText("Validate ComfyUI shot workflow")
        self.approve_button.setToolTip(
            detail if not enabled else "Check the local ComfyUI service and API workflow."
        )
        if enabled and self._preflight_block is not None:
            plan_id, blocked_output, reason = self._preflight_block
            if (plan_id, blocked_output) == (self.current_plan_id, output_type):
                # The periodic refresh must not hide why the last preflight failed.
                self.dependency_status.setText(f"BLOCKED — {reason}")

    def create_plan(self) -> None:
        try:
            plan = self._build_plan()
            self.store.add_director_plan(plan)
        except (ValidationError, ValueError, sqlite3.Error, OSError) as exc:
            QMessageBox.warning(self, "Could not create production plan", str(exc))
            return
        self._show_created_plan(plan)

    def _build_plan(self) -> ProductionPlan:
        settings = self.settings_provider()
        brief = self.brief.toPlainText().strip()
        numerator, denominator = self.frame_rate.currentData()
        width, height = self.resolution.currentData()
        plan = build_production_plan(
            brief=brief,
            duration_seconds=self.duration.value(),
            frame_rate_numerator=numerator,
            frame_rate_denominator=denominator,
            width=width,
            height=height,
            deliverable=self.deliverable.currentText(),
            output_type=self._selected_output_type(),
        )
        output_type = self._selected_output_type()
        requirement_name = (
            "ComfyUI image storyboard workflow"
            if output_type == "image"
            else "ComfyUI video-generation workflow"
        )
        requirement = plan.workflow_requirements[0].model_copy(
            update={"name": requirement_name}
        )
        workflow_error: str | None = None
        try:
            workflow = workflow_for_output(settings, output_type)
        except (ComfyUIConnectionError, OSError, ValueError) as exc:
            logger.warning("Could not resolve the selected ComfyUI workflow: %s", exc)
            workflow_error = str(exc)
            workflow = None
        if workflow is None:
            requirement = requirement.model_copy(
                update={
                    "status": "missing_configuration",
                    "detail": workflow_error
                    or f"No ComfyUI {output_type} workflow is configured.",
                }
            )
        elif not workflow.is_file():
            requirement = requirement.model_copy(
                update={
                    "status": "missing_workflow",
                    "detail": f"Configured workflow file does not exist: {workflow}",
                }
            )
        else:
            requirement = requirement.model_copy(
                update={
                    "status": "not_checked",
                    "detail": (
                        f"Configured {output_type} workflow {workflow}; live ComfyUI "
                        "preflight is required before generation."
                    ),
                }
            )
        return plan.model_copy(
            update={
                "workflow_requirements": [
                    requirement,
                    *plan.workflow_requirements[1:],
                ]
            }
        )

    def _show_created_plan(self, plan: ProductionPlan) -> None:
        self.brief.setPlainText(plan.project_brief)
        self.refresh_plan_picker(select_plan_id=plan.plan_id)
        self.refresh_dependency_status()

    def create_qwen_plan(self) -> None:
        if self._qwen_worker is not None:
            return
        try:
            plan = self._build_plan()
            settings = self.settings_provider()
            if not settings.qwen_model.strip():
                raise ValueError("Configure a Qwen model name in Local integration settings.")
        except (ValidationError, ValueError, OSError) as exc:
            QMessageBox.warning(self, "Could not start Qwen shot planning", str(exc))
            return
        self.qwen_button.setEnabled(False)
        self.qwen_button.setText("Planning with Qwen…")
        worker = _QwenPlanWorker(
            plan,
            settings.qwen_base_url,
            settings.qwen_model,
            settings.qwen_timeout_seconds,
            settings.qwen_api_key,
            self._selected_output_type(),
            settings.qwen_reasoning,
        )
        self._qwen_worker = worker
        worker.signals.completed.connect(self._complete_qwen_plan)
        self._thread_pool.start(worker)

    def _complete_qwen_plan(self, result: object, error: str) -> None:
        self._qwen_worker = None
        self.qwen_button.setEnabled(True)
        self.qwen_button.setText("Create shot plan with Qwen")
        if error:
            self.dependency_status.setText(f"Qwen planning failed: {error}")
            QMessageBox.warning(self, "Qwen shot planning failed", error)
            return
        if not isinstance(result, ProductionPlan):
            QMessageBox.warning(
                self,
                "Qwen shot planning failed",
                "The local Qwen worker returned no validated production plan.",
            )
            return
        result = self._with_drawn_starts(result)
        try:
            self.store.add_director_plan(result)
        except (ValidationError, sqlite3.Error, OSError) as exc:
            QMessageBox.warning(self, "Could not save Qwen production plan", str(exc))
            return
        self._show_created_plan(result)

    def _with_drawn_starts(self, plan: ProductionPlan) -> ProductionPlan:
        """Start each planned video shot from a drawn picture where the setup allows it.

        Parts of one action continue from the part before. The choice can be changed per
        shot before approval.
        """
        if self._selected_output_type() != "video":
            return plan
        try:
            workflow = self._resolve_workflow("video")[0]
            if workflow is None:
                return plan
            self._checked_picture_workflow(start_image_workflow(workflow))
        except (ComfyUIConnectionError, OSError, ValueError) as exc:
            logger.info("Planned shots stay text only: %s", exc)
            return plan
        shots, previous = [], None
        for shot in sorted(plan.shots, key=lambda item: item.order):
            if shot.start_image == "none" and shot.picture_prompt:
                continues = (
                    previous is not None
                    and shot.visual_beat_id is not None
                    and shot.visual_beat_id == previous.visual_beat_id
                )
                shot = shot.model_copy(
                    update={"start_image": "previous" if continues else "generated"}
                )
            shots.append(shot)
            previous = shot
        return plan.model_copy(update={"shots": shots})

    def refresh_plan_picker(self, *, select_plan_id: str | None = None) -> None:
        try:
            plans = self.store.list_director_plans()
        except (sqlite3.Error, ValidationError) as exc:
            self.dependency_status.setText(f"Could not load saved AI Director plans: {exc}")
            return
        self.plan_picker.blockSignals(True)
        self.plan_picker.clear()
        for plan in plans:
            label = f"{plan.project_brief.splitlines()[0][:55]} — {plan.status.value}"
            self.plan_picker.addItem(label, plan.plan_id)
        if select_plan_id is not None:
            selected = self.plan_picker.findData(select_plan_id)
            if selected >= 0:
                self.plan_picker.setCurrentIndex(selected)
        elif plans:
            self.plan_picker.setCurrentIndex(0)
        self.plan_picker.blockSignals(False)
        selected_id = self.plan_picker.currentData()
        self._display_plan(str(selected_id) if selected_id else None)

    def _select_plan(self, _index: int) -> None:
        plan_id = self.plan_picker.currentData()
        self._display_plan(str(plan_id) if plan_id else None)

    def _display_plan(self, plan_id: str | None) -> None:
        selected_shot_id = self._selected_shot_id
        self.current_plan_id = plan_id
        self._selected_shot_id: str | None = None
        if plan_id is None:
            self.shot_table.setRowCount(0)
            self.prompt_editor.clear()
            self.negative_prompt_editor.clear()
            self._loaded_prompt = None
            self.save_prompt_button.setEnabled(False)
            self.regenerate_button.setEnabled(False)
            self._clear_takes()
            self._show_start()
            self.soundtrack_path.clear()
            self.select_soundtrack_button.setEnabled(False)
            self.clear_soundtrack_button.setEnabled(False)
            self.titles_button.setEnabled(False)
            self.plan_details.clear()
            self.plan_summary.setText("Create a plan to see its editable shot breakdown.")
            return
        try:
            plan = self.store.get_director_plan(plan_id)
        except (sqlite3.Error, ValidationError) as exc:
            self.plan_summary.setText(f"Could not load the selected plan: {exc}")
            return
        if plan is None:
            self.plan_summary.setText("The selected saved plan no longer exists.")
            return
        plan = self._sync_task_states(plan)
        self.shot_table.blockSignals(True)
        self.shot_table.setRowCount(len(plan.shots))
        for row, shot in enumerate(plan.shots):
            start = _format_time(
                shot.start_frame, plan.frame_rate_numerator, plan.frame_rate_denominator
            )
            end = _format_time(
                shot.end_frame, plan.frame_rate_numerator, plan.frame_rate_denominator
            )
            values = (
                shot.title,
                f"{shot.start_frame}–{shot.end_frame - 1}",
                f"{shot.duration_frames} frames ({start}–{end})",
                shot.prompt.splitlines()[0],
                self._shot_state_text(plan, shot),
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setToolTip(shot.prompt if column == 3 else value)
                self.shot_table.setItem(row, column, item)
        self.shot_table.blockSignals(False)
        if plan.shots:
            selected_row = next(
                (row for row, shot in enumerate(plan.shots) if shot.shot_id == selected_shot_id),
                0,
            )
            self.shot_table.setCurrentCell(selected_row, 0)
            self._select_shot(selected_row, 0, -1, -1)
        else:
            self.prompt_editor.clear()
            self.negative_prompt_editor.clear()
            self.save_prompt_button.setEnabled(False)
            self.regenerate_button.setEnabled(False)
            self.open_output_button.setEnabled(False)
        if not plan.shots:
            self._clear_takes()
        if plan.final_video_path is not None:
            final_video = Path(plan.final_video_path)
            self.open_final_button.setEnabled(final_video.is_file())
        else:
            self.open_final_button.setEnabled(False)
        self.plan_summary.setText(
            f"{plan.status.value.upper()} — {plan.target_duration_seconds:g}s, "
            f"{plan.target_total_frames} frames at {plan.target_frame_rate} fps, "
            f"{plan.resolution} ({plan.aspect_ratio}), {len(plan.scenes)} scenes / "
            f"{len(plan.shots)} shots. "
            + (
                f"Final video: {Path(plan.final_video_path).name}"
                if plan.final_video_path
                else "Shot outputs are not yet assembled into a finished video."
            )
            + (f" Finishing: {_describe_finishing(plan)}." if _has_finishing(plan) else "")
        )
        self.plan_summary.setToolTip(plan.final_video_path or "")
        details = plan.model_dump_json(indent=2)
        if self.plan_details.toPlainText() != details:  # Rewriting would reset the scroll.
            self.plan_details.setPlainText(details)
        self.soundtrack_path.setText(plan.soundtrack_path or "")
        soundtrack_editable = (
            plan.assembly_task_id is None and plan.final_video_path is None
        )
        self.select_soundtrack_button.setEnabled(soundtrack_editable)
        self.clear_soundtrack_button.setEnabled(
            soundtrack_editable and plan.soundtrack_path is not None
        )
        self.save_prompt_button.setEnabled(_is_editable(plan) and bool(plan.shots))
        # Storyboard images are never assembled, so they take no finishing settings.
        storyboard = any(shot.task_id for shot in plan.shots) and any(
            job.task != "video_clip" for job in plan.generation_jobs
        )
        self.titles_button.setEnabled(not storyboard and not self._assembly_is_active(plan))
        settings = self.settings_provider()
        output_type = self._selected_output_type()
        try:
            workflow = workflow_for_output(settings, output_type)
        except (ComfyUIConnectionError, OSError, ValueError):
            workflow = None
        self.approve_button.setEnabled(
            _is_editable(plan)
            and self._workflow_configured
            and workflow is not None
            and workflow.is_file()
        )
        self.assemble_button.setEnabled(
            plan.status is DirectorPlanStatus.SHOTS_GENERATED
            and plan.assembly_task_id is None
            and all(job.task == "video_clip" for job in plan.generation_jobs)
        )
        selected_index = self.plan_picker.currentIndex()
        if selected_index >= 0:
            self.plan_picker.setItemText(
                selected_index,
                f"{plan.project_brief.splitlines()[0][:55]} — {plan.status.value}",
            )

    def _select_shot(
        self,
        row: int,
        _column: int,
        _previous_row: int,
        _previous_column: int,
    ) -> None:
        if self.current_plan_id is None or row < 0:
            return
        plan = self.store.get_director_plan(self.current_plan_id)
        if plan is None or row >= len(plan.shots):
            return
        shot = plan.shots[row]
        self._selected_shot_id = shot.shot_id
        loaded = (plan.plan_id, shot.shot_id, shot.prompt, shot.negative_prompt)
        # Reload only for another shot or a changed saved prompt, so refreshes keep edits.
        if self._loaded_prompt != loaded:
            self.prompt_editor.setPlainText(shot.prompt)
            self.negative_prompt_editor.setText(shot.negative_prompt)
            self.negative_prompt_editor.setCursorPosition(0)
            self._loaded_prompt = loaded
        self._populate_takes(plan, shot)
        self._show_start()
        blocker = self._regeneration_blocker(plan, shot)
        self.regenerate_button.setEnabled(blocker is None)
        self.regenerate_button.setToolTip(
            blocker or "Render only this shot again with a new seed; earlier files are kept."
        )

    def _takes(self, shot: ShotPlan) -> list[ProductionTask]:
        """Every take of a shot in the order it was created."""
        ids = [*shot.previous_task_ids, *([shot.task_id] if shot.task_id else [])]
        tasks = [task for task in map(self.store.get_task, ids) if task is not None]
        return sorted(tasks, key=lambda task: task.created_at)

    def _shot_state_text(self, plan: ProductionPlan, shot: ShotPlan) -> str:
        text = shot.status.value
        if shot.previous_task_ids:
            ids = [task.task_id for task in self._takes(shot)]
            if shot.task_id in ids:
                text += f" (take {ids.index(shot.task_id) + 1} of {len(ids)})"
        if shot.start_image != "none":
            text += {
                "photo": " · from photo",
                "previous": " · continues",
                "generated": " · new picture",
            }[shot.start_image]
        if shot.start_image == "generated":
            if self._is_drawing(shot):
                text += " (drawing)"
            elif self._drawn_picture(shot) is not None:
                text += " (ready to review)"
        checks = self._shot_checks(plan, shot)
        if checks:
            text += f" — check: {', '.join(checks)}"
        return text

    def _clear_takes(self) -> None:
        self._take_shot_key = None
        self.take_picker.blockSignals(True)
        self.take_picker.clear()
        self.take_picker.blockSignals(False)
        self._update_take_buttons()

    def _populate_takes(self, plan: ProductionPlan, shot: ShotPlan) -> None:
        key = (plan.plan_id, shot.shot_id, shot.task_id or "")
        # Keep the chosen take across refreshes of the same shot.
        wanted = self.take_picker.currentData() if self._take_shot_key == key else shot.task_id
        self._take_shot_key = key
        self.take_picker.blockSignals(True)
        self.take_picker.clear()
        for number, task in enumerate(self._takes(shot), start=1):
            details = [task.render_profile, task.status.value, ", ".join(task.quality_warnings)]
            label = " — ".join([f"Take {number}", *filter(None, details)])
            if task.task_id == shot.task_id:
                label += " (current)"
            self.take_picker.addItem(label, task.task_id)
        self.take_picker.setCurrentIndex(max(0, self.take_picker.findData(wanted)))
        self.take_picker.blockSignals(False)
        self._update_take_buttons()

    def _selected_take(self) -> tuple[ProductionPlan, ShotPlan, ProductionTask] | None:
        if self.current_plan_id is None or self._selected_shot_id is None:
            return None
        plan = self.store.get_director_plan(self.current_plan_id)
        if plan is None:
            return None
        shot = next((s for s in plan.shots if s.shot_id == self._selected_shot_id), None)
        task_id = self.take_picker.currentData()
        task = self.store.get_task(task_id) if task_id else None
        if shot is None or task is None:
            return None
        return plan, shot, task

    def _update_take_buttons(self, _index: int = -1) -> None:
        selected = self._selected_take()
        if selected is None:
            self.open_output_button.setEnabled(self._shot_has_recorded_output())
            self.use_take_button.setEnabled(False)
            return
        plan, shot, task = selected
        available = bool(task.output_artifacts) and all(
            path.is_file() for path in task.output_artifacts
        )
        self.open_output_button.setEnabled(available)
        self.use_take_button.setEnabled(
            available
            and task.task_id != shot.task_id
            and task.status is TaskStatus.COMPLETED
            and self._regeneration_blocker(plan, shot) is None
        )

    def _shot_has_recorded_output(self) -> bool:
        """Cover shots whose outputs are recorded without a task in this database."""
        if self.current_plan_id is None or self._selected_shot_id is None:
            return False
        plan = self.store.get_director_plan(self.current_plan_id)
        shots = plan.shots if plan else []
        return any(
            shot.shot_id == self._selected_shot_id
            and bool(shot.generated_assets)
            and all(Path(asset).is_file() for asset in shot.generated_assets)
            for shot in shots
        )

    def _use_selected_take(self) -> None:
        selected = self._selected_take()
        if selected is None:
            return
        plan, shot, task = selected
        answer = QMessageBox.question(
            self,
            "Use this take",
            f"Make the selected take current for '{shot.title}'?\n\n"
            "The shot prompt changes to the one used for that take. No files are deleted; "
            "the final video must be assembled again.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self.store.select_director_take(plan.plan_id, shot.shot_id, task.task_id)
        except (sqlite3.Error, KeyError, ValueError, ValidationError) as exc:
            QMessageBox.warning(self, "Cannot use this take", str(exc))
            return
        self.wake_engine()
        self.refresh_plan_picker(select_plan_id=plan.plan_id)

    def _regeneration_blocker(self, plan: ProductionPlan, shot: ShotPlan) -> str | None:
        finished = {TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED}
        if shot.task_id is None:
            return "Approve the plan before regenerating individual shots."
        task = self.store.get_task(shot.task_id)
        if task is None or task.status not in finished:
            return "Wait for this shot's current render to finish, or cancel it."
        if plan.assembly_task_id is not None:
            assembly = self.store.get_task(plan.assembly_task_id)
            if assembly is not None and assembly.status not in finished:
                return "Wait for final-video assembly to finish, or cancel it."
        return None

    def _regenerate_selected_shot(self) -> None:
        if self.current_plan_id is None or self._selected_shot_id is None:
            return
        shot_id = self._selected_shot_id
        prompt = self.prompt_editor.toPlainText().strip()
        negative = self.negative_prompt_editor.text().strip()
        try:
            plan = self.store.get_director_plan(self.current_plan_id)
            if plan is None:
                raise KeyError(f"Unknown director plan: {self.current_plan_id}")
            shot = next(item for item in plan.shots if item.shot_id == shot_id)
            blocker = self._regeneration_blocker(plan, shot)
            if blocker is not None:
                raise ValueError(blocker)
            if not prompt:
                raise ValueError("A shot prompt cannot be empty.")
            job = next(item for item in plan.generation_jobs if item.shot_id == shot_id)
            output_type: WorkflowOutput = "video" if job.task == "video_clip" else "image"
            workflow, pinned, label = self._resolve_workflow(output_type)
            if workflow is None or not workflow.is_file():
                raise ValueError(f"Configure a ComfyUI {output_type} workflow first.")
            spec = load_workflow_spec(workflow)
            if spec.output_type != output_type:
                raise ValueError(
                    f"Selected workflow produces {spec.output_type}, not {output_type} output."
                )
            start_photo, continues_from, start_note = None, None, ""
            picture = None
            if output_type == "video" and shot.start_image != "none":
                workflow = pinned = start_image_workflow(workflow)
                spec = load_workflow_spec(workflow)
                label = describe_render_settings(spec)
                if shot.start_image == "photo":
                    start_photo = Path(shot.start_image_path or "")
                    if not start_photo.is_file():
                        raise ValueError(f"The starting photo no longer exists: {start_photo}")
                    start_note = f"Starts from the photo {start_photo.name}.\n"
                elif shot.start_image == "generated":
                    drawer = self._checked_picture_workflow(workflow)
                    picture = _picture_task(
                        plan, shot, drawer, shot.picture_prompt.strip() or prompt
                    ).model_copy(update={"seed": None})  # A new take gets a new picture.
                    continues_from = picture.task_id
                    start_note = f"Draws a new start picture first, using {drawer.name}.\n"
                else:
                    continues_from = self._previous_take(plan, shot).task_id
                    start_note = "Starts from the previous shot's last frame.\n"
            if negative and spec.negative_prompt is None:
                raise ValueError("The selected workflow has no negative-prompt input.")
        except (ComfyUIConnectionError, OSError, sqlite3.Error, KeyError, ValueError) as exc:
            QMessageBox.warning(self, "Cannot regenerate this shot", str(exc))
            return
        answer = QMessageBox.question(
            self,
            "Regenerate shot",
            f"Render a new take of '{shot.title}' using:\n{workflow}\n"
            f"Render settings: {label or describe_render_settings(spec)}\n"
            f"{start_note}\n"
            "Earlier takes and final videos stay on disk. The final video must be "
            "assembled again afterwards. Continue?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        task = _shot_task(
            plan,
            shot,
            output_type,
            prompt,
            negative or None,
            pinned,
            label or describe_render_settings(spec),
            start_photo=start_photo,
            continues_from=continues_from,
        )
        try:
            self.store.regenerate_director_shot(plan.plan_id, shot_id, task, picture)
        except (sqlite3.Error, KeyError, ValueError, ValidationError) as exc:
            QMessageBox.warning(self, "Cannot regenerate this shot", str(exc))
            return
        self.wake_engine()
        self.refresh_plan_picker(select_plan_id=plan.plan_id)

    def _save_selected_prompt(self) -> None:
        if self.current_plan_id is None or self._selected_shot_id is None:
            return
        prompt = self.prompt_editor.toPlainText().strip()
        if not prompt:
            QMessageBox.warning(
                self,
                "Prompt required",
                "A shot prompt cannot be empty.",
            )
            return
        try:
            plan = self.store.get_director_plan(self.current_plan_id)
            if plan is None:
                raise KeyError(f"Unknown director plan: {self.current_plan_id}")
            if not _is_editable(plan):
                raise ValueError("Prompts can only be edited before shot jobs are queued.")
            if len(prompt) > 20_000:
                raise ValueError("Shot prompts must be 20,000 characters or fewer.")
            negative = self.negative_prompt_editor.text().strip()
            updated_shots = [
                shot.model_copy(
                    update={
                        "prompt": prompt,
                        "negative_prompt": negative,
                        "prompt_version": shot.prompt_version + 1,
                    }
                )
                if shot.shot_id == self._selected_shot_id
                else shot
                for shot in plan.shots
            ]
            updated_jobs = [
                job.model_copy(update={"prompt": prompt, "status": "pending_approval"})
                if job.shot_id == self._selected_shot_id
                else job
                for job in plan.generation_jobs
            ]
            self.store.update_director_plan(
                plan.model_copy(update={"shots": updated_shots, "generation_jobs": updated_jobs})
            )
        except (sqlite3.Error, KeyError, ValueError, ValidationError) as exc:
            QMessageBox.warning(self, "Could not save shot prompt", str(exc))
            return
        selected_shot_id = self._selected_shot_id
        self._display_plan(self.current_plan_id)
        self._selected_shot_id = selected_shot_id

    def _select_soundtrack(self) -> None:
        if self.current_plan_id is None:
            QMessageBox.information(self, "Select a plan", "Create or select a Director plan first.")
            return
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Select soundtrack",
            filter="Audio files (*.aac *.aiff *.flac *.m4a *.mp3 *.ogg *.opus *.wav *.wma);;All files (*)",
        )
        if not path:
            return
        try:
            plan = self.store.get_director_plan(self.current_plan_id)
            if plan is None:
                raise KeyError(f"Unknown director plan: {self.current_plan_id}")
            if plan.assembly_task_id is not None or plan.final_video_path is not None:
                raise ValueError("The soundtrack cannot be changed after assembly has been queued.")
            source = Path(path).expanduser().resolve()
            metadata = probe_media_file(
                source,
                ffprobe_executable=self.settings_provider().ffprobe_executable,
            )
            if metadata.get("has_audio") is not True:
                raise ValueError(f"Selected media contains no audio stream: {source}")
            updated = plan.model_copy(
                update={
                    "soundtrack_path": str(source),
                    "export_spec": plan.export_spec.model_copy(update={"audio_requested": True}),
                }
            )
            self.store.update_director_plan(updated)
        except (OSError, sqlite3.Error, KeyError, ValueError, RuntimeError) as exc:
            QMessageBox.warning(self, "Could not select soundtrack", str(exc))
            return
        self._display_plan(self.current_plan_id)

    def _clear_soundtrack(self) -> None:
        if self.current_plan_id is None:
            return
        try:
            plan = self.store.get_director_plan(self.current_plan_id)
            if plan is None:
                raise KeyError(f"Unknown director plan: {self.current_plan_id}")
            if plan.assembly_task_id is not None or plan.final_video_path is not None:
                raise ValueError("The soundtrack cannot be changed after assembly has been queued.")
            self.store.update_director_plan(
                plan.model_copy(
                    update={
                        "soundtrack_path": None,
                        "export_spec": plan.export_spec.model_copy(
                            update={"audio_requested": plan.voiceover_path is not None}
                        ),
                    }
                )
            )
        except (sqlite3.Error, KeyError, ValueError) as exc:
            QMessageBox.warning(self, "Could not clear soundtrack", str(exc))
            return
        self._display_plan(self.current_plan_id)

    def _assembly_is_active(self, plan: ProductionPlan) -> bool:
        if plan.assembly_task_id is None:
            return False
        task = self.store.get_task(plan.assembly_task_id)
        return task is not None and task.status not in {
            TaskStatus.COMPLETED,
            TaskStatus.FAILED,
            TaskStatus.CANCELLED,
        }

    def _edit_titles(self) -> None:
        if self.current_plan_id is None:
            return
        plan = self.store.get_director_plan(self.current_plan_id)
        if plan is None:
            QMessageBox.warning(self, "Plan unavailable", "The selected plan no longer exists.")
            return
        dialog = TitlesDialog(
            plan, self, ffprobe_executable=self.settings_provider().ffprobe_executable
        )
        if dialog.exec() != TitlesDialog.DialogCode.Accepted:
            return
        changed = dialog.values != finishing_of(plan)
        if changed and plan.final_video_path is not None:
            answer = QMessageBox.question(
                self,
                "Replace the final video?",
                "The current final video stays on disk, but it does not have these changes. "
                "Assemble again to make a new one. Save?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        try:
            self.store.set_director_finishing(plan.plan_id, **dialog.values)
        except (sqlite3.Error, KeyError, ValueError) as exc:
            QMessageBox.warning(self, "Could not save the settings", str(exc))
            return
        self.refresh_plan_picker(select_plan_id=plan.plan_id)

    def refresh_current_plan(self) -> None:
        self.refresh_dependency_status()
        if self.current_plan_id is None:
            return
        plan = self.store.get_director_plan(self.current_plan_id)
        if plan is not None and any(shot.task_id for shot in plan.shots):
            self._display_plan(self.current_plan_id)

    def _request_approval(self) -> None:
        if self.current_plan_id is None:
            QMessageBox.information(self, "Select a plan", "Create or select a plan first.")
            return
        try:
            output_type = self._selected_output_type()
            workflow, pinned, _label = self._resolve_workflow(output_type)
            if workflow is None or not workflow.is_file():
                raise ValueError("A valid local ComfyUI shot workflow file is required.")
            spec = load_workflow_spec(workflow)
            if spec.output_type != output_type:
                raise ValueError(
                    f"Selected workflow produces {spec.output_type}, not {output_type} output."
                )
            current = self.store.get_director_plan(self.current_plan_id)
            start_workflow = (
                self._start_workflow_for(current, output_type, workflow) if current else None
            )
            picture_workflow = (
                self._picture_workflow_for(current, start_workflow) if current else None
            )
        except (ComfyUIConnectionError, OSError, ValueError) as exc:
            QMessageBox.warning(self, "ComfyUI shot workflow is blocked", str(exc))
            return
        self._pending_start_workflow = start_workflow
        self._pending_picture_workflow = picture_workflow
        self._preflight_block = None
        self.approve_button.setEnabled(False)
        output_name = "video clips" if spec.output_type == "video" else "storyboard images"
        self.approve_button.setText(f"Checking ComfyUI {output_name} workflow…")
        self._pending_preflight = (self.current_plan_id, output_type, pinned)
        self.preflight_requested.emit(self.current_plan_id, output_type)

    def complete_preflight(
        self,
        plan_id: str,
        *,
        ready: bool,
        detail: str,
        output_type: WorkflowOutput | None = None,
    ) -> None:
        self.refresh_dependency_status()
        if self.current_plan_id != plan_id:
            return
        plan = self.store.get_director_plan(plan_id)
        if plan is None:
            QMessageBox.warning(self, "Plan unavailable", "The selected plan no longer exists.")
            return
        if output_type is None:
            output_type = self._selected_output_type()
        pending, self._pending_preflight = self._pending_preflight, None
        try:
            workflow, pinned, label = self._resolve_workflow(output_type)
            checked = pending if pending and pending[:2] == (plan_id, output_type) else None
            if checked is not None and checked[2] != pinned:
                # Queue exactly what was checked, even if the selection changed since.
                pinned = checked[2]
                workflow = pinned or workflow_for_output(self.settings_provider(), output_type)
                label = None
            if workflow is None or not workflow.is_file():
                raise ValueError("A valid local ComfyUI shot workflow file is required.")
            spec = load_workflow_spec(workflow)
            if spec.output_type != output_type:
                raise ValueError(
                    f"Selected workflow produces {spec.output_type}, not {output_type} output."
                )
            start_workflow = self._start_workflow_for(plan, output_type, workflow)
            picture_workflow = self._picture_workflow_for(plan, start_workflow)
            start_label = (
                describe_render_settings(load_workflow_spec(start_workflow))
                if start_workflow
                else ""
            )
        except (ComfyUIConnectionError, OSError, ValueError) as exc:
            self.refresh_dependency_status()
            QMessageBox.warning(self, "ComfyUI shot workflow is blocked", str(exc))
            return
        requirement_name = (
            "ComfyUI video-generation workflow"
            if output_type == "video"
            else "ComfyUI image storyboard workflow"
        )
        if not ready:
            self._preflight_block = (plan_id, output_type, detail)
            self.dependency_status.setText(f"BLOCKED — {detail}")
            requirements = [
                requirement.model_copy(update={"status": "blocked", "detail": detail})
                if requirement.name.startswith("ComfyUI ")
                else requirement
                for requirement in plan.workflow_requirements
            ]
            blocked_plan = plan.model_copy(
                update={
                    "status": DirectorPlanStatus.BLOCKED,
                    "workflow_requirements": requirements,
                    "generation_jobs": [
                        job.model_copy(update={"status": "blocked"})
                        for job in plan.generation_jobs
                    ],
                }
            )
            try:
                self.store.update_director_plan(blocked_plan)
            except (sqlite3.Error, KeyError) as exc:
                self.dependency_status.setText(
                    f"BLOCKED — {detail}\nCould not persist this state: {exc}"
                )
            self.refresh_plan_picker(select_plan_id=plan_id)
            return
        answer = QMessageBox.question(
            self,
            "Approve local ComfyUI shot generation",
            f"Queue {len(plan.shots)} local ComfyUI {output_type}-generation jobs using:\n"
            f"{workflow}\n\n"
            f"Render settings: {label or describe_render_settings(spec)}\n\n"
            + (
                _describe_starts(plan, start_workflow, start_label, picture_workflow)
                if start_workflow
                else ""
            )
            + f"ComfyUI preflight: {detail}\n\n"
            + (
                "This queues one video clip per planned shot and verifies its frame count "
                "and frame rate. Continue?"
                if output_type == "video"
                else "This creates storyboard stills, not video clips. Continue?"
            ),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return

        tasks: list[ProductionTask] = []
        shot_task_ids: dict[str, str] = {}
        profiles: dict[str, str] = {}
        # Pictures are queued ahead of the clips so each model is loaded only once.
        pictures = {
            shot.shot_id: _picture_task(
                plan, shot, picture_workflow, shot.picture_prompt.strip() or shot.prompt
            )
            for shot in sorted(plan.shots, key=lambda item: item.order)
            if picture_workflow is not None and shot.start_image == "generated"
        }
        for shot in sorted(plan.shots, key=lambda item: item.order):
            negative = shot.negative_prompt or None
            guided = start_workflow is not None and shot.start_image != "none"
            profiles[shot.shot_id] = start_label if guided else label or describe_render_settings(spec)
            task = _shot_task(
                plan,
                shot,
                output_type,
                shot.prompt,
                negative if guided or spec.negative_prompt is not None else None,
                start_workflow if guided else pinned,
                profiles[shot.shot_id],
                start_photo=(
                    Path(shot.start_image_path)
                    if guided and shot.start_image == "photo" and shot.start_image_path
                    else None
                ),
                # Tasks are built in shot order, so the last one is the previous shot.
                continues_from=(
                    pictures[shot.shot_id].task_id
                    if shot.shot_id in pictures
                    else tasks[-1].task_id
                    if guided and shot.start_image == "previous"
                    else None
                ),
            )
            tasks.append(task)
            shot_task_ids[shot.shot_id] = task.task_id

        queued_shots = [
            shot.model_copy(
                update={
                    "status": ShotStatus.QUEUED,
                    "task_id": shot_task_ids[shot.shot_id],
                    "render_profile": profiles[shot.shot_id],
                }
            )
            for shot in plan.shots
        ]
        queued_jobs = [
            job.model_copy(
                update={
                    "status": "queued",
                    "task_id": shot_task_ids[job.shot_id],
                    "task": "video_clip" if output_type == "video" else "storyboard_image",
                }
            )
            for job in plan.generation_jobs
        ]
        requirements = [
            requirement.model_copy(
                update={"name": requirement_name, "status": "ready", "detail": detail}
            )
            if requirement.name.startswith("ComfyUI ")
            else requirement
            for requirement in plan.workflow_requirements
        ]
        if output_type == "video":
            requirements = [
                requirement.model_copy(update={"status": "ready", "detail": detail})
                if requirement.name == "Video-generation backend"
                else requirement
                for requirement in requirements
            ]
        approved_plan = plan.model_copy(
            update={
                "status": DirectorPlanStatus.QUEUED,
                "shots": queued_shots,
                "generation_jobs": queued_jobs,
                "workflow_requirements": requirements,
            }
        )
        try:
            self.store.queue_director_jobs(approved_plan, tasks, list(pictures.values()))
        except (sqlite3.Error, ValueError, KeyError) as exc:
            QMessageBox.critical(self, "Could not queue ComfyUI shot jobs", str(exc))
            self.refresh_plan_picker(select_plan_id=plan_id)
            return
        self.wake_engine()
        self.refresh_plan_picker(select_plan_id=plan_id)

    def _sync_task_states(self, plan: ProductionPlan) -> ProductionPlan:
        if not any(shot.task_id for shot in plan.shots):
            return plan
        state_map = {
            TaskStatus.PENDING: ShotStatus.QUEUED,
            TaskStatus.PLANNING: ShotStatus.QUEUED,
            TaskStatus.AWAITING_APPROVAL: ShotStatus.QUEUED,
            TaskStatus.NEEDS_APPROVAL: ShotStatus.QUEUED,
            TaskStatus.READY: ShotStatus.QUEUED,
            TaskStatus.RUNNING: ShotStatus.RUNNING,
            TaskStatus.VERIFYING: ShotStatus.RUNNING,
            TaskStatus.WAITING_FOR_SERVICE: ShotStatus.BLOCKED,
            TaskStatus.RETRYING: ShotStatus.QUEUED,
            TaskStatus.WAITING_FOR_DEPENDENCIES: ShotStatus.QUEUED,
            TaskStatus.FAILED: ShotStatus.FAILED,
            TaskStatus.COMPLETED: ShotStatus.COMPLETED,
            TaskStatus.CANCELLED: ShotStatus.CANCELLED,
        }
        tasks = {
            shot.task_id: self.store.get_task(shot.task_id) for shot in plan.shots if shot.task_id
        }
        updated_shots = []
        job_statuses: dict[str, tuple[str, str | None]] = {}
        for shot in plan.shots:
            task = tasks.get(shot.task_id)
            if task is None:
                updated_shots.append(shot)
                continue
            shot_status = state_map[task.status]
            job_statuses[shot.shot_id] = (shot_status.value, task.task_id)
            updated_shots.append(
                shot.model_copy(
                    update={
                        "status": shot_status,
                        "generated_assets": [str(path) for path in task.output_artifacts],
                        "seed": task.seed,
                        "render_profile": task.render_profile or shot.render_profile,
                        "quality_warnings": list(task.quality_warnings),
                    }
                )
            )
        updated_jobs = [
            job.model_copy(
                update={
                    "status": job_statuses[job.shot_id][0],
                    "task_id": job_statuses[job.shot_id][1],
                }
            )
            if job.shot_id in job_statuses
            else job
            for job in plan.generation_jobs
        ]
        statuses = {shot.status for shot in updated_shots}
        if statuses == {ShotStatus.COMPLETED}:
            plan_status = (
                DirectorPlanStatus.SHOTS_GENERATED
                if all(job.task == "video_clip" for job in updated_jobs)
                else DirectorPlanStatus.STORYBOARDS_COMPLETED
            )
        elif ShotStatus.FAILED in statuses and not (
            {ShotStatus.QUEUED, ShotStatus.RUNNING} & statuses
        ):
            plan_status = DirectorPlanStatus.FAILED
        elif ShotStatus.CANCELLED in statuses and not (
            {ShotStatus.QUEUED, ShotStatus.RUNNING} & statuses
        ):
            plan_status = DirectorPlanStatus.CANCELLED
        elif ShotStatus.BLOCKED in statuses:
            plan_status = DirectorPlanStatus.BLOCKED
        elif ShotStatus.RUNNING in statuses:
            plan_status = DirectorPlanStatus.GENERATING
        else:
            plan_status = DirectorPlanStatus.QUEUED
        final_video_path = plan.final_video_path
        if plan.assembly_task_id is not None:
            assembly_task = self.store.get_task(plan.assembly_task_id)
            if assembly_task is not None:
                if assembly_task.status is TaskStatus.COMPLETED:
                    plan_status = DirectorPlanStatus.COMPLETED
                    if assembly_task.output_artifacts:
                        final_video_path = str(assembly_task.output_artifacts[0])
                elif assembly_task.status is TaskStatus.FAILED:
                    plan_status = DirectorPlanStatus.FAILED
                elif assembly_task.status is TaskStatus.CANCELLED:
                    plan_status = DirectorPlanStatus.CANCELLED
                else:
                    plan_status = DirectorPlanStatus.GENERATING
        updated_plan = plan.model_copy(
            update={
                "shots": updated_shots,
                "generation_jobs": updated_jobs,
                "status": plan_status,
                "final_video_path": final_video_path,
            }
        )
        if updated_plan != plan:
            try:
                self.store.update_director_plan(updated_plan)
            except (sqlite3.Error, KeyError) as exc:
                self.plan_summary.setText(f"Could not persist shot-generation status: {exc}")
        return updated_plan

    def _open_shot_output(
        self, row: int, _column: int, take: ProductionTask | None = None
    ) -> None:
        if self.current_plan_id is None:
            return
        plan = self.store.get_director_plan(self.current_plan_id)
        if plan is None or not 0 <= row < len(plan.shots):
            return
        shot = plan.shots[row]
        assets = (
            [str(path) for path in take.output_artifacts] if take else shot.generated_assets
        )
        task_id = take.task_id if take else shot.task_id
        if not assets:
            QMessageBox.information(
                self,
                "No shot output yet",
                "This shot has no verified generated output to open.",
            )
            return
        output = Path(assets[0])
        if not output.is_file():
            QMessageBox.warning(self, "Shot output is missing", f"The recorded output no longer exists: {output}")
            return
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(output))):
            QMessageBox.warning(self, "Could not open shot output", str(output))
        elif task_id:
            self._opened_takes.add(task_id)

    def _open_selected_shot_output(self) -> None:
        selected = self._selected_take()
        self._open_shot_output(
            self.shot_table.currentRow(),
            self.shot_table.currentColumn(),
            selected[2] if selected else None,
        )

    def _queue_assembly(self) -> None:
        if self.current_plan_id is None:
            QMessageBox.information(self, "Select a plan", "Select a Director plan first.")
            return
        plan = self.store.get_director_plan(self.current_plan_id)
        if plan is None:
            QMessageBox.warning(self, "Plan unavailable", "The selected plan no longer exists.")
            return
        plan = self._sync_task_states(plan)
        if plan.status is not DirectorPlanStatus.SHOTS_GENERATED:
            QMessageBox.warning(
                self,
                "Video clips are not ready",
                "Every planned shot must have a successfully generated and validated video clip.",
            )
            return
        ffmpeg = validate_media_tool("ffmpeg", self.settings_provider().ffmpeg_executable)
        ffprobe = validate_media_tool("ffprobe", self.settings_provider().ffprobe_executable)
        unavailable = [
            str(item["error"])
            for item in (ffmpeg, ffprobe)
            if item["connected"] is not True
        ]
        if unavailable:
            QMessageBox.warning(
                self,
                "Video assembly is blocked",
                "\n".join(unavailable),
            )
            return
        soundtrack: Path | None = None
        if plan.soundtrack_path is not None:
            soundtrack = Path(plan.soundtrack_path).expanduser()
            if not soundtrack.is_file():
                QMessageBox.warning(
                    self,
                    "Soundtrack unavailable",
                    f"The selected soundtrack file no longer exists: {soundtrack}",
                )
                return
            try:
                metadata = probe_media_file(
                    soundtrack,
                    ffprobe_executable=self.settings_provider().ffprobe_executable,
                )
            except (OSError, RuntimeError, ValueError) as exc:
                QMessageBox.warning(self, "Soundtrack validation failed", str(exc))
                return
            if metadata.get("has_audio") is not True:
                QMessageBox.warning(
                    self,
                    "Soundtrack has no audio",
                    f"The selected media contains no audio stream: {soundtrack}",
                )
                return
        if plan.titles or plan.end_card is not None or (
            plan.subtitles and plan.burn_in_subtitles
        ):
            try:
                find_title_font()
            except FileNotFoundError as exc:
                QMessageBox.warning(self, "Titles cannot be drawn", str(exc))
                return
        logo = plan.end_card.logo_path if plan.end_card else None
        if logo and not Path(logo).is_file():
            QMessageBox.warning(
                self, "Logo unavailable", f"The end card logo no longer exists: {logo}"
            )
            return
        if plan.voiceover_path and not Path(plan.voiceover_path).is_file():
            QMessageBox.warning(
                self,
                "Voiceover unavailable",
                f"The voiceover file no longer exists: {plan.voiceover_path}",
            )
            return
        has_audio = soundtrack is not None or plan.voiceover_path is not None
        confirmation = QMessageBox(self)
        confirmation.setIcon(QMessageBox.Icon.Question)
        confirmation.setWindowTitle("Review shots before assembly")
        confirmation.setText(
            f"Visually inspect all {len(plan.shots)} generated shot outputs before assembly. "
            "Open each shot from the shot table and confirm the images/clips are acceptable."
        )
        notes = [
            f"Check {shot.title}: {', '.join(checks)}."
            for shot in plan.shots
            if (checks := self._shot_checks(plan, shot))
        ]
        unopened = [
            str(shot.order) for shot in plan.shots if shot.task_id not in self._opened_takes
        ]
        if unopened:
            notes.append(f"Not opened since the app started: shot {', '.join(unopened)}.")
        if _has_finishing(plan):
            notes.append(f"Finishing: {_describe_finishing(plan)}.")
        confirmation.setInformativeText(
            "".join(f"{note}\n" for note in notes)
            + ("\n" if notes else "")
            + f"Then assemble a {plan.target_duration_seconds:g}-second H.264 MP4 "
            f"{'with sound' if has_audio else 'without sound'} at {plan.resolution} and "
            f"{plan.target_frame_rate} fps. "
            + (
                "The soundtrack will be looped or trimmed to fit and faded out over "
                "the final two seconds. "
                if soundtrack is not None
                else ""
            )
            + "The output will be frame-count and media-probed before it is marked complete."
        )
        review_confirmation = QCheckBox(
            "I have visually reviewed every generated shot and approve assembly."
        )
        confirmation.setCheckBox(review_confirmation)
        confirmation.setStandardButtons(
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        confirmation.setDefaultButton(QMessageBox.StandardButton.No)
        if confirmation.exec() != QMessageBox.StandardButton.Yes:
            return
        if not review_confirmation.isChecked():
            QMessageBox.warning(
                self,
                "Visual review required",
                "Check the visual-review confirmation before assembling the final video.",
            )
            return
        dependencies = [
            shot.task_id for shot in plan.shots if shot.task_id is not None
        ]
        task = ProductionTask(
            title=f"[Director] Assemble final video {plan.plan_id[:8]}",
            description=(
                f"Assemble the completed video clips for Director plan {plan.plan_id} "
                f"into a {plan.target_total_frames}-frame H.264 MP4. "
                "The user confirmed visual review of every generated shot before assembly."
                + (f" Add soundtrack: {soundtrack}." if soundtrack is not None else "")
                + (f" Add voiceover: {plan.voiceover_path}." if plan.voiceover_path else "")
                + ("" if has_audio else " Export without audio.")
            ),
            kind=TaskKind.VIDEO_ASSEMBLY,
            dependencies=dependencies,
            director_plan_id=plan.plan_id,
        )
        try:
            self.store.queue_director_assembly(plan, task)
        except (sqlite3.Error, KeyError, ValueError) as exc:
            QMessageBox.critical(self, "Could not queue final-video assembly", str(exc))
            self.refresh_plan_picker(select_plan_id=plan.plan_id)
            return
        self.wake_engine()
        self.refresh_plan_picker(select_plan_id=plan.plan_id)

    def _open_final_video(self) -> None:
        if self.current_plan_id is None:
            return
        plan = self.store.get_director_plan(self.current_plan_id)
        if plan is None or plan.final_video_path is None:
            QMessageBox.information(
                self,
                "Final video unavailable",
                "This Director plan has no validated final video yet.",
            )
            return
        output = Path(plan.final_video_path)
        if not output.is_file():
            QMessageBox.warning(
                self,
                "Final video is missing",
                f"The recorded final video no longer exists: {output}",
            )
            return
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(output))):
            QMessageBox.warning(self, "Could not open final video", str(output))


def _shot_task(
    plan: ProductionPlan,
    shot: ShotPlan,
    output_type: WorkflowOutput,
    prompt: str,
    negative_prompt: str | None,
    workflow_file: Path | None = None,
    render_profile: str | None = None,
    *,
    start_photo: Path | None = None,
    continues_from: str | None = None,
) -> ProductionTask:
    """Build the generation task for one take of one shot."""
    is_video = output_type == "video"
    return ProductionTask(
        title=f"[Director] {shot.title}"[:200],
        description=(
            f"AI Director {output_type} output for {shot.shot_id}; timeline frames "
            f"{shot.start_frame}–{shot.end_frame - 1} of {plan.target_total_frames}.\n\n"
            f"{prompt}"
        )[:20_000],
        kind=TaskKind.COMFYUI_VIDEO_GENERATION if is_video else TaskKind.COMFYUI_GENERATION,
        positive_prompt=prompt,
        negative_prompt=negative_prompt,
        expected_frame_count=shot.duration_frames if is_video else None,
        expected_frame_rate_numerator=plan.frame_rate_numerator if is_video else None,
        expected_frame_rate_denominator=plan.frame_rate_denominator if is_video else None,
        workflow_file=workflow_file,
        render_profile=render_profile,
        start_image_path=start_photo,
        start_from_task_id=continues_from,
        dependencies=[continues_from] if continues_from else [],
    )


def _picture_task(
    plan: ProductionPlan, shot: ShotPlan, workflow: Path, prompt: str
) -> ProductionTask:
    """Build the task that draws the picture one shot starts from."""
    return ProductionTask(
        title=f"[Director picture] {shot.title}"[:200],
        description=f"Start picture for {shot.shot_id}.\n\n{prompt}"[:20_000],
        kind=TaskKind.COMFYUI_GENERATION,
        positive_prompt=prompt,
        seed=stable_task_seed(plan.plan_id),
        workflow_file=workflow,
        render_profile=describe_render_settings(load_workflow_spec(workflow))[:200],
    )


def _is_editable(plan: ProductionPlan) -> bool:
    """A plan can be edited and approved only before it has any shot tasks."""
    return plan.status in {DirectorPlanStatus.DRAFT, DirectorPlanStatus.BLOCKED} and not any(
        shot.task_id for shot in plan.shots
    )


def _describe_starts(
    plan: ProductionPlan, workflow: Path, label: str, picture_workflow: Path | None = None
) -> str:
    photos = [str(shot.order) for shot in plan.shots if shot.start_image == "photo"]
    continued = [str(shot.order) for shot in plan.shots if shot.start_image == "previous"]
    drawn = [str(shot.order) for shot in plan.shots if shot.start_image == "generated"]
    lines = []
    if drawn and picture_workflow is not None:
        lines.append(
            f"Drawing a new start picture first: shot {', '.join(drawn)}, "
            f"using {picture_workflow.name}."
        )
    if photos:
        lines.append(f"Starting from a photo: shot {', '.join(photos)}.")
    if continued:
        lines.append(
            f"Continuing from the previous shot: shot {', '.join(continued)}. "
            "Each waits for the shot before it."
        )
    return "\n".join([*lines, f"Those use:\n{workflow}\n{label}"]) + "\n\n"


def _has_finishing(plan: ProductionPlan) -> bool:
    return (
        bool(plan.titles)
        or bool(plan.subtitles)
        or plan.voiceover_path is not None
        or plan.end_card is not None
        or plan.transition != "cut"
        or plan.fade_in_and_out
    )


def _describe_finishing(plan: ProductionPlan) -> str:
    frame_rate = Fraction(plan.frame_rate_numerator, plan.frame_rate_denominator)
    parts = [
        f"“{title.text}” at {format_seconds(title.start_frame, frame_rate)}–"
        f"{format_seconds(title.end_frame, frame_rate)} s"
        for title in plan.titles
    ]
    if plan.end_card is not None:
        parts.append(
            f"end card “{plan.end_card.headline}” for the last "
            f"{format_seconds(plan.end_card.duration_frames, frame_rate)} s"
            + (" with a logo" if plan.end_card.logo_path else "")
        )
    length = format_seconds(plan.transition_frames, frame_rate)
    if plan.transition != "cut":
        name = "crossfades" if plan.transition == "crossfade" else "fades through black"
        parts.append(f"{name} of {length} s between shots")
    if plan.fade_in_and_out:
        parts.append(f"{length} s fade in and out")
    if plan.voiceover_path:
        parts.append(
            f"voiceover “{Path(plan.voiceover_path).name}” from "
            f"{format_seconds(plan.voiceover_start_frame, frame_rate)} s"
        )
    if plan.subtitles:
        where = "drawn on the picture" if plan.burn_in_subtitles else "as an .srt file only"
        parts.append(f"{len(plan.subtitles)} subtitle(s) {where}")
    return "; ".join(parts)


def _format_time(frame: int, numerator: int, denominator: int) -> str:
    seconds = Fraction(frame * denominator, numerator)
    return f"{float(seconds):.3f}s"
