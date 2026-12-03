from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QAbstractButton,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QLineEdit,
    QPlainTextEdit,
    QSpinBox,
    QTableWidget,
    QTabWidget,
    QTreeWidget,
    QWidget,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ActionSpec:
    action_id: str
    title: str
    surface: str
    handler: str
    preconditions: tuple[str, ...]
    expected_result: str
    failure_behavior: str
    test_ids: tuple[str, ...]
    capability: str = "WORKING"
    destructive: bool = False
    external: bool = False
    expensive: bool = False
    paid: bool = False


class ActionRegistry:
    """Command registry for UI actions with traceable, evidence-oriented metadata."""

    def __init__(
        self,
        *,
        error_handler: Callable[[ActionSpec, Exception], None] | None = None,
    ) -> None:
        self._specs: dict[str, ActionSpec] = {}
        self._handlers: dict[str, Callable[[], Any]] = {}
        self._widgets: dict[str, list[QWidget | QAction]] = {}
        self.error_handler = error_handler
        self.last_outcome: dict[str, Any] | None = None

    def register(
        self,
        spec: ActionSpec,
        handler: Callable[[], Any],
        *,
        widget: QWidget | QAction | None = None,
        signal: Any | None = None,
    ) -> None:
        existing_spec = self._specs.get(spec.action_id)
        if existing_spec is not None and existing_spec != spec:
            raise ValueError(f"Conflicting action ID registration: {spec.action_id}")
        if not callable(handler):
            raise TypeError(f"Action handler is not callable: {spec.action_id}")
        self._specs[spec.action_id] = spec
        self._handlers[spec.action_id] = handler
        if widget is not None:
            self.attach_widget(spec.action_id, widget)
            if signal is not None:
                signal.connect(
                    lambda *_signal_args, action_id=spec.action_id: self.invoke(action_id)
                )

    def attach_widget(self, action_id: str, widget: QWidget | QAction) -> None:
        if action_id not in self._specs:
            raise KeyError(f"Cannot attach an unregistered action: {action_id}")
        existing = widget.property("action_id")
        if existing and existing != action_id:
            raise ValueError(f"Widget {widget.objectName()!r} already has action ID {existing!r}.")
        widget.setProperty("action_id", action_id)
        if isinstance(widget, QWidget):
            widget.setObjectName(widget.objectName() or action_id.replace(".", "_"))
        self._widgets.setdefault(action_id, []).append(widget)

    def unregister(self, action_id: str) -> None:
        """Remove a dynamic action (e.g. rebuilt recent-project menu entries)."""
        self._specs.pop(action_id, None)
        self._handlers.pop(action_id, None)
        for widget in self._widgets.pop(action_id, []):
            if isinstance(widget, QWidget) and widget.property("action_id") == action_id:
                widget.setProperty("action_id", None)

    def invoke(self, action_id: str) -> Any:
        try:
            spec = self._specs[action_id]
            handler = self._handlers[action_id]
        except KeyError:
            raise KeyError(f"Unknown action ID: {action_id}") from None
        correlation_id = str(uuid.uuid4())
        logger.info(
            "ui_action_start",
            extra={"action_id": action_id, "correlation_id": correlation_id},
        )
        try:
            result = handler()
        except Exception as exc:
            self.last_outcome = {
                "action_id": action_id,
                "correlation_id": correlation_id,
                "status": "failed",
                "error_type": type(exc).__name__,
                "error": str(exc),
                "result": None,
            }
            logger.exception(
                "ui_action_failed",
                extra={"action_id": action_id, "correlation_id": correlation_id},
            )
            if self.error_handler is not None:
                self.error_handler(spec, exc)
            else:
                raise
            return None
        result_summary = _result_summary(result)
        self.last_outcome = {
            "action_id": action_id,
            "correlation_id": correlation_id,
            "status": "completed",
            "error_type": None,
            "error": None,
            "result": result_summary,
        }
        logger.info(
            "ui_action_completed",
            extra={
                "action_id": action_id,
                "correlation_id": correlation_id,
                "result": result_summary,
            },
        )
        return result

    def specs(self) -> tuple[ActionSpec, ...]:
        return tuple(self._specs.values())

    def widget_action_ids(self) -> dict[str, list[str | None]]:
        return {
            action_id: [widget.property("action_id") for widget in widgets]
            for action_id, widgets in self._widgets.items()
        }

    def audit(self, root: QWidget) -> dict[str, Any]:
        visible_controls: list[dict[str, Any]] = []
        unattached: list[str] = []
        interactive_types = (
            QAbstractButton,
            QCheckBox,
            QComboBox,
            QDoubleSpinBox,
            QLineEdit,
            QPlainTextEdit,
            QSpinBox,
            QTableWidget,
            QTabWidget,
            QTreeWidget,
        )
        for widget in root.findChildren(QWidget):
            if not widget.isVisibleTo(root):
                continue
            if widget.objectName().startswith("qt_"):
                continue
            if not isinstance(widget, interactive_types):
                continue
            if isinstance(widget, QPlainTextEdit) and widget.isReadOnly():
                continue
            if not widget.isEnabled():
                continue
            action_id = widget.property("action_id")
            if isinstance(widget, QTabWidget):
                label = widget.tabText(widget.currentIndex())
            else:
                label = widget.text() if hasattr(widget, "text") else widget.objectName()
            if not action_id or action_id not in self._handlers:
                unattached.append(f"{widget.objectName() or label}: no registered handler")
                continue
            visible_controls.append(
                {
                    "action_id": action_id,
                    "title": label,
                    "widget": type(widget).__name__,
                    "handler": self._specs[action_id].handler,
                    "test_ids": list(self._specs[action_id].test_ids),
                    "capability": self._specs[action_id].capability,
                }
            )
        for action in root.findChildren(QAction):
            if not action.isEnabled() or not action.isVisible():
                continue
            if action.menu() is not None:
                continue
            action_id = action.property("action_id")
            if not action_id or action_id not in self._handlers:
                unattached.append(f"{action.text()}: no registered handler")
                continue
            spec = self._specs[str(action_id)]
            visible_controls.append(
                {
                    "action_id": action_id,
                    "title": action.text(),
                    "widget": "QAction",
                    "handler": spec.handler,
                    "test_ids": list(spec.test_ids),
                    "capability": spec.capability,
                }
            )
        return {
            "enabled_interactive_controls": len(visible_controls),
            "controls": visible_controls,
            "unattached_enabled_controls": unattached,
            "duplicate_widget_action_ids": [],
            "actions_without_tests": [spec.action_id for spec in self.specs() if not spec.test_ids],
            "actions_without_registered_handler": [
                spec.action_id for spec in self.specs() if spec.action_id not in self._handlers
            ],
        }

    def write_json(self, path: Path, *, root: QWidget | None = None) -> Path:
        payload: dict[str, Any] = {
            "actions": [asdict(spec) for spec in self.specs()],
        }
        if root is not None:
            payload["live_audit"] = self.audit(root)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        temporary.replace(path)
        return path


def register_button(
    registry: ActionRegistry,
    button: QAbstractButton,
    *,
    action_id: str,
    title: str,
    surface: str,
    handler: Callable[[], Any],
    tests: tuple[str, ...],
    preconditions: tuple[str, ...] = (),
    expected_result: str,
    failure_behavior: str,
    capability: str = "WORKING",
    destructive: bool = False,
    external: bool = False,
) -> None:
    registry.register(
        ActionSpec(
            action_id=action_id,
            title=title,
            surface=surface,
            handler=getattr(handler, "__qualname__", type(handler).__name__),
            preconditions=preconditions,
            expected_result=expected_result,
            failure_behavior=failure_behavior,
            test_ids=tests,
            capability=capability,
            destructive=destructive,
            external=external,
        ),
        handler,
        widget=button,
        signal=button.clicked,
    )


def register_qaction(
    registry: ActionRegistry,
    action: QAction,
    *,
    action_id: str,
    title: str,
    surface: str,
    handler: Callable[[], Any],
    tests: tuple[str, ...],
    preconditions: tuple[str, ...] = (),
    expected_result: str,
    failure_behavior: str,
    capability: str = "WORKING",
    destructive: bool = False,
) -> None:
    registry.register(
        ActionSpec(
            action_id=action_id,
            title=title,
            surface=surface,
            handler=getattr(handler, "__qualname__", type(handler).__name__),
            preconditions=preconditions,
            expected_result=expected_result,
            failure_behavior=failure_behavior,
            test_ids=tests,
            capability=capability,
            destructive=destructive,
        ),
        handler,
        widget=action,
        signal=action.triggered,
    )


def register_input(
    registry: ActionRegistry,
    widget: QWidget,
    *,
    action_id: str,
    title: str,
    surface: str,
    handler: Callable[[], Any],
    signal: Any,
    test_id: str,
    expected_result: str,
) -> None:
    registry.register(
        ActionSpec(
            action_id=action_id,
            title=title,
            surface=surface,
            handler=getattr(handler, "__qualname__", type(handler).__name__),
            preconditions=(),
            expected_result=expected_result,
            failure_behavior="Invalid values are rejected by the owning command before persistence.",
            test_ids=(test_id,),
        ),
        handler,
        widget=widget,
        signal=signal,
    )


def _result_summary(result: Any) -> Any:
    if result is None or isinstance(result, (str, int, float, bool)):
        return result
    if isinstance(result, Path):
        return str(result)
    if hasattr(result, "task_id"):
        return {"object_id": str(result.task_id)}
    if hasattr(result, "plan_id"):
        return {"object_id": str(result.plan_id)}
    return type(result).__name__
