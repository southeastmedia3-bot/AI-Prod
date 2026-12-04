from __future__ import annotations

from fractions import Fraction

from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QWidget,
)

from ai_production_pipeline_studio.director import (
    EndCard,
    ProductionPlan,
    TitleCue,
    format_title_lines,
    parse_title_lines,
)

_DEFAULT_END_CARD_SECONDS = 3.0


class TitlesDialog(QDialog):
    """Edit the on-screen titles and end card of one Director plan."""

    def __init__(self, plan: ProductionPlan, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Titles and end card")
        self.setMinimumWidth(520)
        self._plan = plan
        self._frame_rate = Fraction(plan.frame_rate_numerator, plan.frame_rate_denominator)
        self.titles: list[TitleCue] = list(plan.titles)
        self.end_card: EndCard | None = plan.end_card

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

        note = QLabel(
            f"Times are seconds within the {plan.target_duration_seconds:g}-second video. "
            "Titles sit at the bottom unless a line starts with top: or center:. "
            "The end card covers the last seconds over dimmed footage, so the length "
            "does not change."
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
        form.addRow(buttons)

    def read_values(self) -> tuple[list[TitleCue], EndCard | None]:
        """Return the entered titles and end card, raising ValueError if they do not fit."""
        titles = parse_title_lines(self.title_lines.toPlainText(), self._frame_rate)
        headline = self.headline.text().strip()
        subline = self.subline.text().strip()
        if subline and not headline:
            raise ValueError("Enter an end card headline, or clear the second line.")
        end_card = None
        if headline:
            current = self._plan.end_card
            seconds = self.card_seconds.value()
            frames = max(1, round(Fraction(str(round(seconds, 2))) * self._frame_rate))
            # The box shows two decimals, so keep the exact length if it was not edited.
            if current and round(float(current.duration_frames / self._frame_rate), 2) == round(
                seconds, 2
            ):
                frames = current.duration_frames
            end_card = EndCard(headline=headline, subline=subline, duration_frames=frames)
        ProductionPlan.model_validate(
            self._plan.model_copy(update={"titles": titles, "end_card": end_card}).model_dump()
        )
        return titles, end_card

    def accept(self) -> None:
        try:
            self.titles, self.end_card = self.read_values()
        except ValueError as exc:  # Includes pydantic validation errors.
            QMessageBox.warning(self, "Check the titles", _readable(exc))
            return
        super().accept()


def _readable(error: ValueError) -> str:
    """Show validation messages without pydantic's field paths and links."""
    details = getattr(error, "errors", None)
    if callable(details):
        return "\n".join(item["msg"].removeprefix("Value error, ") for item in details())
    return str(error)
