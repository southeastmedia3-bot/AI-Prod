from __future__ import annotations

from fractions import Fraction
from pathlib import Path
from typing import Any

from PySide6.QtGui import QImageReader
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ai_production_pipeline_studio.director import (
    EndCard,
    ProductionPlan,
    format_title_lines,
    parse_title_lines,
)
from ai_production_pipeline_studio.media import check_voiceover
from ai_production_pipeline_studio.subtitles import (
    format_subtitle_lines,
    parse_srt,
    parse_subtitle_lines,
)

_DEFAULT_END_CARD_SECONDS = 3.0
_FINISHING_FIELDS = (
    "titles",
    "end_card",
    "transition",
    "transition_frames",
    "fade_in_and_out",
    "subtitles",
    "burn_in_subtitles",
    "voiceover_path",
    "voiceover_start_frame",
)


def finishing_of(plan: ProductionPlan) -> dict[str, Any]:
    """The plan settings that this dialog edits."""
    return {name: getattr(plan, name) for name in _FINISHING_FIELDS}


class TitlesDialog(QDialog):
    """Edit what final assembly adds to one Director plan: text, voice and transitions."""

    def __init__(
        self,
        plan: ProductionPlan,
        parent: QWidget | None = None,
        *,
        ffprobe_executable: Path | None = None,
    ) -> None:
        super().__init__(parent)
        self._ffprobe_executable = ffprobe_executable
        self.setWindowTitle("Finishing")
        self.setMinimumWidth(520)
        self._plan = plan
        self._frame_rate = Fraction(plan.frame_rate_numerator, plan.frame_rate_denominator)
        self.values = finishing_of(plan)

        self.title_lines = QPlainTextEdit(format_title_lines(plan.titles, self._frame_rate))
        self.title_lines.setPlaceholderText(
            "One title per line, for example:\n"
            "Meet Aero (0-3s)\n"
            "top: Forty hours of battery (9-13s)"
        )
        card = plan.end_card
        self.headline = QLineEdit(card.headline if card else "")
        self.headline.setPlaceholderText("Leave empty for no end card")
        self.headline.setMaxLength(120)
        self.subline = QLineEdit(card.subline if card else "")
        self.subline.setPlaceholderText("Optional, such as a web address or call to action")
        self.subline.setMaxLength(200)
        self.card_seconds = QDoubleSpinBox()
        self.card_seconds.setRange(0.5, max(0.5, min(30.0, plan.target_duration_seconds)))
        self.card_seconds.setDecimals(2)
        self.card_seconds.setSuffix(" seconds")
        self.card_seconds.setValue(
            float(card.duration_frames / self._frame_rate) if card else _DEFAULT_END_CARD_SECONDS
        )
        self.logo_path = QLineEdit(card.logo_path or "" if card else "")
        self.logo_path.setPlaceholderText("Optional PNG or JPEG shown above the headline")
        browse = QPushButton("Browse…")
        browse.clicked.connect(self._browse_logo)
        logo_row = QHBoxLayout()
        logo_row.addWidget(self.logo_path, 1)
        logo_row.addWidget(browse)
        self.transition = QComboBox()
        for label, style in (
            ("Hard cut", "cut"),
            ("Crossfade", "crossfade"),
            ("Fade through black", "fade_black"),
        ):
            self.transition.addItem(label, style)
        self.transition.setCurrentIndex(self.transition.findData(plan.transition))
        self.transition_seconds = QDoubleSpinBox()
        self.transition_seconds.setRange(0.1, 5.0)
        self.transition_seconds.setDecimals(2)
        self.transition_seconds.setSingleStep(0.1)
        self.transition_seconds.setSuffix(" seconds")
        self.transition_seconds.setValue(float(plan.transition_frames / self._frame_rate))
        self.fade_edges = QCheckBox("Fade in from black at the start and out at the end")
        self.fade_edges.setChecked(plan.fade_in_and_out)

        self.subtitle_lines = QPlainTextEdit(
            format_subtitle_lines(plan.subtitles, self._frame_rate)
        )
        self.subtitle_lines.setPlaceholderText(
            "One subtitle per line, for example:\n"
            "Forty hours on one charge. (3-5.5s)"
        )
        import_srt = QPushButton("Import .srt file…")
        import_srt.clicked.connect(self._import_srt)
        self.burn_in = QCheckBox("Draw subtitles on the picture")
        self.burn_in.setChecked(plan.burn_in_subtitles)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        self.voice_path = QLineEdit(plan.voiceover_path or "")
        self.voice_path.setPlaceholderText("Optional recording (WAV, MP3, M4A or other audio)")
        browse_voice = QPushButton("Browse…")
        browse_voice.clicked.connect(self._browse_voice)
        voice_row = QHBoxLayout()
        voice_row.addWidget(self.voice_path, 1)
        voice_row.addWidget(browse_voice)
        self.voice_start = QDoubleSpinBox()
        self.voice_start.setRange(0.0, plan.target_duration_seconds)
        self.voice_start.setDecimals(2)
        self.voice_start.setSuffix(" seconds")
        self.voice_start.setValue(float(plan.voiceover_start_frame / self._frame_rate))
        self.tabs = QTabWidget()
        titles_page, titles_form = _page(
            "Titles sit at the bottom unless a line starts with top: or center:."
        )
        titles_form.addRow(self.title_lines)
        subtitles_page, subtitles_form = _page(
            "An .srt file is saved too. It goes next to the final video, or in a captions "
            "folder when the words are drawn on the picture."
        )
        subtitles_form.addRow(self.subtitle_lines)
        subtitles_form.addRow(import_srt)
        subtitles_form.addRow(self.burn_in)
        card_page, card_form = _page(
            "The end card covers the last seconds over dimmed footage."
        )
        card_form.addRow("Headline", self.headline)
        card_form.addRow("Second line", self.subline)
        card_form.addRow("Length", self.card_seconds)
        card_form.addRow("Logo", logo_row)
        transition_page, transition_form = _page(
            "One style for every cut. The video length does not change."
        )
        transition_form.addRow("Between shots", self.transition)
        transition_form.addRow("Transition length", self.transition_seconds)
        transition_form.addRow(self.fade_edges)
        voice_page, voice_form = _page(
            "Your recording is mixed into the final video. A selected soundtrack is turned "
            "down while the voice is heard."
        )
        voice_form.addRow("Recording", voice_row)
        voice_form.addRow("Starts at", self.voice_start)
        for page, name in (
            (titles_page, "Titles"),
            (subtitles_page, "Subtitles"),
            (voice_page, "Voiceover"),
            (card_page, "End card"),
            (transition_page, "Transitions"),
        ):
            self.tabs.addTab(page, name)
        layout = QVBoxLayout(self)
        layout.addWidget(
            QLabel(f"Times are seconds within the {plan.target_duration_seconds:g}-second video.")
        )
        layout.addWidget(self.tabs)
        layout.addWidget(buttons)

    def _import_srt(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Import subtitles", filter="SubRip subtitles (*.srt);;All files (*)"
        )
        if not path:
            return
        try:
            content = Path(path).read_text(encoding="utf-8-sig")
            cues = parse_srt(content, self._frame_rate)
        except UnicodeDecodeError:
            QMessageBox.warning(self, "Could not import subtitles", "Save the file as UTF-8.")
            return
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "Could not import subtitles", _readable(exc))
            return
        # Replace through the cursor so that Undo restores the earlier text.
        self.subtitle_lines.selectAll()
        self.subtitle_lines.insertPlainText(format_subtitle_lines(cues, self._frame_rate))

    def _browse_voice(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Select voiceover",
            filter="Audio files (*.aac *.aiff *.flac *.m4a *.mp3 *.ogg *.opus *.wav *.wma);;All files (*)",
        )
        if path:
            self.voice_path.setText(path)

    def _voice_start_frame(self) -> int:
        seconds = round(self.voice_start.value(), 2)
        current = self._plan.voiceover_start_frame
        if round(float(current / self._frame_rate), 2) == seconds:
            return current
        return round(Fraction(str(seconds)) * self._frame_rate)

    def _browse_logo(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Select logo", filter="Images (*.png *.jpg *.jpeg *.webp *.bmp)"
        )
        if path:
            self.logo_path.setText(path)

    def _frames(self, box: QDoubleSpinBox, current: int | None) -> int:
        """Convert a seconds box to frames, keeping the exact length if it was not edited."""
        seconds = round(box.value(), 2)
        if current and round(float(current / self._frame_rate), 2) == seconds:
            return current
        return max(1, round(Fraction(str(seconds)) * self._frame_rate))

    def read_values(self) -> dict[str, Any]:
        """Return the entered settings, raising ValueError if they do not fit the video."""
        titles = parse_title_lines(self.title_lines.toPlainText(), self._frame_rate)
        headline = self.headline.text().strip()
        subline = self.subline.text().strip()
        logo = self.logo_path.text().strip()
        if (subline or logo) and not headline:
            raise ValueError("Enter an end card headline, or clear the second line and logo.")
        if logo and not (Path(logo).is_file() and QImageReader(logo).canRead()):
            raise ValueError(f"The logo is not a readable image file: {logo}")
        end_card = None
        if headline:
            current = self._plan.end_card
            end_card = EndCard(
                headline=headline,
                subline=subline,
                duration_frames=self._frames(
                    self.card_seconds, current.duration_frames if current else None
                ),
                logo_path=logo or None,
            )
        voice = self.voice_path.text().strip()
        voice_start = self._voice_start_frame() if voice else 0
        if voice:
            if not Path(voice).is_file():
                raise ValueError(f"The voiceover file does not exist: {voice}")
            remaining = self._plan.target_total_frames - voice_start
            if remaining <= 0:
                raise ValueError("The voiceover must start before the video ends.")
            try:
                check_voiceover(
                    voice,
                    available_seconds=float(remaining / self._frame_rate),
                    ffprobe_executable=self._ffprobe_executable,
                )
            except (OSError, RuntimeError) as exc:
                raise ValueError(str(exc)) from exc
        values = {
            "voiceover_path": voice or None,
            "voiceover_start_frame": voice_start,
            "titles": titles,
            "end_card": end_card,
            "transition": self.transition.currentData(),
            "transition_frames": max(
                2, self._frames(self.transition_seconds, self._plan.transition_frames)
            ),
            "fade_in_and_out": self.fade_edges.isChecked(),
            "subtitles": parse_subtitle_lines(
                self.subtitle_lines.toPlainText(), self._frame_rate
            ),
            "burn_in_subtitles": self.burn_in.isChecked(),
        }
        ProductionPlan.model_validate(self._plan.model_copy(update=values).model_dump())
        return values

    def accept(self) -> None:
        try:
            self.values = self.read_values()
        except ValueError as exc:  # Includes pydantic validation errors.
            QMessageBox.warning(self, "Check the settings", _readable(exc))
            return
        super().accept()


def _page(note: str) -> tuple[QWidget, QFormLayout]:
    page = QWidget()
    form = QFormLayout(page)
    label = QLabel(note)
    label.setWordWrap(True)
    form.addRow(label)
    return page, form


def _readable(error: ValueError) -> str:
    """Show validation messages without pydantic's field paths and links."""
    details = getattr(error, "errors", None)
    if callable(details):
        return "\n".join(item["msg"].removeprefix("Value error, ") for item in details())
    return str(error)
