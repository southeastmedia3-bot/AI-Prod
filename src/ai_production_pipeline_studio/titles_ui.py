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
    QWidget,
)

from ai_production_pipeline_studio.director import (
    EndCard,
    ProductionPlan,
    format_title_lines,
    parse_title_lines,
)

_DEFAULT_END_CARD_SECONDS = 3.0
_FINISHING_FIELDS = (
    "titles",
    "end_card",
    "transition",
    "transition_frames",
    "fade_in_and_out",
)


def finishing_of(plan: ProductionPlan) -> dict[str, Any]:
    """The plan settings that this dialog edits."""
    return {name: getattr(plan, name) for name in _FINISHING_FIELDS}


class TitlesDialog(QDialog):
    """Edit the titles, transitions and end card of one Director plan."""

    def __init__(self, plan: ProductionPlan, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Titles, transitions and end card")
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

        note = QLabel(
            f"Times are seconds within the {plan.target_duration_seconds:g}-second video. "
            "Titles sit at the bottom unless a line starts with top: or center:. "
            "The end card covers the last seconds over dimmed footage. Transitions and "
            "fades do not change the length either."
        )
        note.setWordWrap(True)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form = QFormLayout(self)
        form.addRow(note)
        form.addRow("Titles", self.title_lines)
        form.addRow("End card headline", self.headline)
        form.addRow("End card second line", self.subline)
        form.addRow("End card length", self.card_seconds)
        form.addRow("End card logo", logo_row)
        form.addRow("Between shots", self.transition)
        form.addRow("Transition length", self.transition_seconds)
        form.addRow("", self.fade_edges)
        form.addRow(buttons)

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
        values = {
            "titles": titles,
            "end_card": end_card,
            "transition": self.transition.currentData(),
            "transition_frames": max(
                2, self._frames(self.transition_seconds, self._plan.transition_frames)
            ),
            "fade_in_and_out": self.fade_edges.isChecked(),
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


def _readable(error: ValueError) -> str:
    """Show validation messages without pydantic's field paths and links."""
    details = getattr(error, "errors", None)
    if callable(details):
        return "\n".join(item["msg"].removeprefix("Value error, ") for item in details())
    return str(error)
