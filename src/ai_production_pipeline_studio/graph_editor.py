from __future__ import annotations

import logging
from functools import partial
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (
    QAction,
    QBrush,
    QColor,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QGraphicsPathItem,
    QGraphicsRectItem,
    QGraphicsScene,
    QGraphicsTextItem,
    QGraphicsView,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from ai_production_pipeline_studio.actions import (
    ActionRegistry,
    ActionSpec,
    register_button,
)
from ai_production_pipeline_studio.graph import (
    NODE_DEFINITIONS,
    GraphExecutionError,
    GraphExecutor,
    GraphNode,
    GraphProject,
    GraphProjectStore,
    NodeStatus,
    connect_nodes,
    downstream_nodes,
    new_image_copy_graph,
    update_node_parameters,
)
from ai_production_pipeline_studio.media import find_media_executable

logger = logging.getLogger(__name__)
_NODE_WIDTH = 260.0
_NODE_HEIGHT = 116.0
_SOCKET_Y = 83.0


class GraphNodeItem(QGraphicsRectItem):
    def __init__(self, node: GraphNode, scene: GraphScene) -> None:
        super().__init__(QRectF(0, 0, _NODE_WIDTH, _NODE_HEIGHT))
        self.node = node
        self.graph_scene = scene
        self.setFlags(
            QGraphicsRectItem.GraphicsItemFlag.ItemIsMovable
            | QGraphicsRectItem.GraphicsItemFlag.ItemIsSelectable
            | QGraphicsRectItem.GraphicsItemFlag.ItemSendsGeometryChanges
        )
        self.setBrush(QBrush(QColor("#252a35")))
        self.setPen(QPen(QColor("#73819a"), 1.5))
        self.setPos(QPointF(node.position_x, node.position_y))
        title = QGraphicsTextItem(node.title, self)
        title.setDefaultTextColor(QColor("#f1f3f8"))
        title.setPos(12, 8)
        self.status_text = QGraphicsTextItem(node.status.replace("_", " "), self)
        self.status_text.setDefaultTextColor(QColor("#aab5c7"))
        self.status_text.setPos(12, 34)
        definition = NODE_DEFINITIONS[node.kind]
        self.input_labels: list[QGraphicsTextItem] = []
        self.output_labels: list[QGraphicsTextItem] = []
        for index, name in enumerate(definition.inputs):
            label = QGraphicsTextItem(name, self)
            label.setDefaultTextColor(QColor("#c1cbd9"))
            label.setPos(16, 68 + index * 18)
            self.input_labels.append(label)
            socket = self._socket(QColor("#59c4c0"))
            socket.setPos(-5, _SOCKET_Y + index * 18)
        for index, name in enumerate(definition.outputs):
            label = QGraphicsTextItem(name, self)
            label.setDefaultTextColor(QColor("#c1cbd9"))
            label.setPos(_NODE_WIDTH - 68, 68 + index * 18)
            self.output_labels.append(label)
            socket = self._socket(QColor("#f1b85c"))
            socket.setPos(_NODE_WIDTH - 5, _SOCKET_Y + index * 18)
        self._refresh_status_color()

    def _socket(self, color: QColor) -> QGraphicsRectItem:
        socket = QGraphicsRectItem(QRectF(0, 0, 10, 10), self)
        socket.setBrush(QBrush(color))
        socket.setPen(QPen(color, 1))
        return socket

    def set_status(self, status: str, error: str | None) -> None:
        self.status_text.setPlainText(status.replace("_", " "))
        self.setToolTip(error or f"{self.node.title}: {status.replace('_', ' ')}")
        self._refresh_status_color()
        self.update()

    def _refresh_status_color(self) -> None:
        colors = {
            NodeStatus.READY: "#73819a",
            NodeStatus.WAITING: "#d8aa55",
            NodeStatus.QUEUED: "#75a4dc",
            NodeStatus.RUNNING: "#40b7ab",
            NodeStatus.COMPLETED: "#66bf80",
            NodeStatus.FAILED: "#ef6969",
            NodeStatus.DISABLED: "#878c96",
            NodeStatus.STALE: "#d8aa55",
        }
        color = QColor(colors.get(self.node.status, "#73819a"))
        self.status_text.setDefaultTextColor(color)
        self.setPen(QPen(color, 2 if self.isSelected() else 1.5))

    def itemChange(self, change: QGraphicsRectItem.GraphicsItemChange, value: object) -> object:
        result = super().itemChange(change, value)
        if change == QGraphicsRectItem.GraphicsItemChange.ItemPositionHasChanged:
            position = self.pos()
            self.node.position_x = position.x()
            self.node.position_y = position.y()
            self.graph_scene.mark_dirty()
            self.graph_scene.update_connections()
        elif change == QGraphicsRectItem.GraphicsItemChange.ItemSelectedHasChanged:
            self._refresh_status_color()
        return result


class GraphScene(QGraphicsScene):
    project_modified = Signal()

    def __init__(self, project: GraphProject, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.project = project
        self.node_items: dict[str, GraphNodeItem] = {}
        self._is_loading = False
        self.setSceneRect(0, 0, 2400, 1600)
        self.setBackgroundBrush(QBrush(QColor("#171a21")))
        self.rebuild()

    def rebuild(self) -> None:
        self._is_loading = True
        self.clear()
        self.node_items.clear()
        for connection in self.project.connections:
            edge = QGraphicsPathItem()
            edge.setPen(QPen(QColor("#7297c9"), 3))
            edge.setZValue(-1)
            edge.setData(0, connection.model_dump(mode="json"))
            self.addItem(edge)
        for node in self.project.nodes:
            item = GraphNodeItem(node, self)
            self.node_items[node.node_id] = item
            self.addItem(item)
        self.update_connections()
        self._is_loading = False

    def update_connections(self) -> None:
        edges = [
            item
            for item in self.items()
            if isinstance(item, QGraphicsPathItem) and item.data(0) is not None
        ]
        for edge in edges:
            raw = edge.data(0)
            source = self.node_items.get(raw["source_node_id"])
            destination = self.node_items.get(raw["destination_node_id"])
            if source is None or destination is None:
                continue
            source_point = source.mapToScene(QPointF(_NODE_WIDTH, _SOCKET_Y + 5))
            destination_point = destination.mapToScene(QPointF(0, _SOCKET_Y + 5))
            path = QPainterPath(source_point)
            bend = max(60.0, abs(destination_point.x() - source_point.x()) * 0.45)
            path.cubicTo(
                QPointF(source_point.x() + bend, source_point.y()),
                QPointF(destination_point.x() - bend, destination_point.y()),
                destination_point,
            )
            edge.setPath(path)

    def add_node(self, node: GraphNode) -> None:
        self.project.nodes.append(node)
        self.rebuild()
        self.mark_dirty()
        self.node_items[node.node_id].setSelected(True)

    def selected_nodes(self) -> list[GraphNode]:
        return [item.node for item in self.selectedItems() if isinstance(item, GraphNodeItem)]

    def set_node_status(self, node: GraphNode) -> None:
        item = self.node_items.get(node.node_id)
        if item is not None:
            item.set_status(node.status, node.error)

    def mark_dirty(self) -> None:
        if not self._is_loading:
            self.project_modified.emit()


class GraphCanvas(QGraphicsView):
    def __init__(self, scene: GraphScene, parent: QWidget | None = None) -> None:
        super().__init__(scene, parent)
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setDragMode(QGraphicsView.DragMode.RubberBandDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setBackgroundBrush(QBrush(QColor("#171a21")))
        self._pan_position: QPointF | None = None

    def wheelEvent(self, event: QWheelEvent) -> None:
        delta = event.angleDelta().y()
        if delta == 0:
            super().wheelEvent(event)
            return
        factor = 1.15 if delta > 0 else 1 / 1.15
        self.scale(factor, factor)
        event.accept()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.MiddleButton:
            self._pan_position = event.position()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._pan_position is not None:
            delta = event.position() - self._pan_position
            horizontal = self.horizontalScrollBar()
            vertical = self.verticalScrollBar()
            horizontal.setValue(horizontal.value() - round(delta.x()))
            vertical.setValue(vertical.value() - round(delta.y()))
            self._pan_position = event.position()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.MiddleButton and self._pan_position is not None:
            self._pan_position = None
            self.unsetCursor()
            event.accept()
            return
        super().mouseReleaseEvent(event)


class GraphEditorDialog(QDialog):
    project_path_changed = Signal(object)

    def __init__(
        self,
        data_directory: Path,
        parent: QWidget | None = None,
        *,
        action_registry: ActionRegistry | None = None,
    ) -> None:
        super().__init__(parent)
        self.data_directory = data_directory
        self.action_registry = action_registry
        self.output_root = data_directory / "output" / "graph"
        self.project_store = GraphProjectStore()
        self.project = new_image_copy_graph()
        self.project.nodes[1].parameters["output_directory"] = str(self.output_root)
        self.project_path: Path | None = None
        self.is_dirty = False
        self.setWindowTitle("AI Production Studio — Node Graph")
        self.resize(1240, 780)

        self.scene = GraphScene(self.project, self)
        self.scene.project_modified.connect(self._mark_dirty)
        self.canvas = GraphCanvas(self.scene)
        self.canvas.setMinimumWidth(720)

        self.inspector = QWidget()
        self.inspector.setMinimumWidth(310)
        self.inspector_layout = QVBoxLayout(self.inspector)
        self.inspector_title = QLabel("Select a node")
        self.inspector_title.setStyleSheet("font-size: 16px; font-weight: bold;")
        self.inspector_layout.addWidget(self.inspector_title)
        self.parameter_form = QFormLayout()
        self.inspector_layout.addLayout(self.parameter_form)
        self.output_preview = QLabel("Node output preview")
        self.output_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.output_preview.setMinimumHeight(190)
        self.output_preview.setStyleSheet("background: #171a21; color: #aab5c7;")
        self.inspector_layout.addWidget(self.output_preview)
        self.node_details = QPlainTextEdit()
        self.node_details.setReadOnly(True)
        self.node_details.setMaximumHeight(180)
        self.inspector_layout.addWidget(self.node_details)
        self.inspector_layout.addStretch(1)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(self.canvas)
        splitter.addWidget(self.inspector)
        splitter.setStretchFactor(0, 1)

        buttons = [
            ("New", "graph.project.new", self._new_project),
            ("Add Image Read", "graph.node.add.image_read", self._add_image_read),
            ("Add Read Video", "graph.node.add.video_read", self._add_video_read),
            ("Add Transform", "graph.node.add.transform", self._add_image_transform),
            ("Add Grade", "graph.node.add.grade", self._add_image_grade),
            ("Add Blur", "graph.node.add.blur", self._add_image_blur),
            ("Add Merge", "graph.node.add.merge", self._add_image_merge),
            ("Add Write Image", "graph.node.add.image_write", self._add_image_write),
            ("Add Write Video", "graph.node.add.video_write", self._add_video_write),
            ("Add Image Copy", "graph.node.add.image_copy", self._add_image_copy),
            ("Connect Selected", "graph.connect_selected", self._connect_selected),
            ("Delete Selected", "graph.delete_selected", self._delete_selected),
            ("Run Graph", "graph.execute", self._run_graph),
            ("Run Selected", "graph.execute_selected", self._run_selected),
            ("Open", "graph.project.open", self._open_project),
            ("Save", "graph.project.save", self._save_project),
            ("Save As", "graph.project.save_as", self._save_project_as),
        ]
        toolbar = QHBoxLayout()
        self.toolbar_buttons: dict[str, QPushButton] = {}
        for label, action_id, callback in buttons:
            button = QPushButton(label)
            button.setObjectName(action_id.replace(".", "_"))
            self.toolbar_buttons[action_id] = button
            test_id = "tests/test_graph_editor.py::test_graph_editor_toolbar_actions"
            if self.action_registry is None:
                button.clicked.connect(callback)
            else:
                register_button(
                    self.action_registry,
                    button,
                    action_id=action_id,
                    title=label,
                    surface="Node Graph toolbar",
                    handler=callback,
                    tests=(test_id,),
                    preconditions=(
                        ("A node is selected.",)
                        if action_id
                        in {
                            "graph.connect_selected",
                            "graph.delete_selected",
                            "graph.execute_selected",
                        }
                        else ()
                    ),
                    expected_result=f"Performs the {label.lower()} graph operation and updates graph state.",
                    failure_behavior="Shows a validation or execution error and retains the graph.",
                    external=action_id in {"graph.execute", "graph.execute_selected"},
                    destructive=action_id == "graph.delete_selected",
                )
            toolbar.addWidget(button)
        self._update_capability_controls()
        toolbar.addStretch(1)
        self.status_label = QLabel("Ready — add a real image path in the Image Read inspector.")
        layout = QVBoxLayout(self)
        layout.addLayout(toolbar)
        layout.addWidget(splitter, 1)
        layout.addWidget(self.status_label)
        self.scene.selectionChanged.connect(self._refresh_inspector)
        self._refresh_inspector()

    def _update_capability_controls(self) -> None:
        has_ffmpeg = find_media_executable("ffmpeg") is not None
        has_ffprobe = find_media_executable("ffprobe") is not None
        for action_id, reason in (
            (
                "graph.node.add.video_read",
                "Video frame extraction requires FFmpeg and FFprobe.",
            ),
            (
                "graph.node.add.video_write",
                "Video export requires FFmpeg.",
            ),
        ):
            button = self.toolbar_buttons[action_id]
            available = has_ffmpeg and (action_id != "graph.node.add.video_read" or has_ffprobe)
            button.setEnabled(available)
            button.setToolTip(
                f"Unavailable: {reason}" if not available else f"Add a {button.text()} node."
            )

    def _mark_dirty(self) -> None:
        self.is_dirty = True
        self._update_title()

    def _new_project(self) -> None:
        if self.is_dirty:
            choice = QMessageBox.question(
                self,
                "Unsaved graph changes",
                "Save changes before creating a new graph?",
                QMessageBox.StandardButton.Save
                | QMessageBox.StandardButton.Discard
                | QMessageBox.StandardButton.Cancel,
            )
            if choice == QMessageBox.StandardButton.Cancel:
                return
            if choice == QMessageBox.StandardButton.Save and not self._save_project():
                return
        self.project = new_image_copy_graph()
        self.project.nodes[1].parameters["output_directory"] = str(self.output_root)
        self.project_path = None
        self.is_dirty = False
        self.scene.project = self.project
        self.scene.rebuild()
        self._center_on_nodes()
        self._refresh_inspector()
        self._update_title()
        self.status_label.setText("Created a new image read → image copy graph.")

    def _center_on_nodes(self) -> None:
        if self.project.nodes:
            self.canvas.centerOn(self.scene.itemsBoundingRect().center())

    def showEvent(self, event: object) -> None:
        super().showEvent(event)  # type: ignore[arg-type]
        self._center_on_nodes()

    def _update_title(self) -> None:
        name = self.project_path.name if self.project_path else self.project.name
        self.setWindowTitle(
            f"AI Production Studio — Node Graph — {name}{' *' if self.is_dirty else ''}"
        )

    def _add_image_read(self) -> None:
        position = self.canvas.mapToScene(self.canvas.viewport().rect().center())
        node = GraphNode(
            kind="image_read",
            title=NODE_DEFINITIONS["image_read"].title,
            position_x=position.x(),
            position_y=position.y(),
        )
        self.scene.add_node(node)

    def _add_video_read(self) -> None:
        position = self.canvas.mapToScene(self.canvas.viewport().rect().center())
        node = GraphNode(
            kind="video_read",
            title=NODE_DEFINITIONS["video_read"].title,
            parameters={"path": "", "frame_index": "0"},
            position_x=position.x(),
            position_y=position.y(),
        )
        self.scene.add_node(node)

    def _add_image_copy(self) -> None:
        position = self.canvas.mapToScene(self.canvas.viewport().rect().center())
        node = GraphNode(
            kind="image_copy",
            title=NODE_DEFINITIONS["image_copy"].title,
            parameters={"output_directory": str(self.output_root)},
            position_x=position.x(),
            position_y=position.y(),
        )
        self.scene.add_node(node)

    def _add_image_transform(self) -> None:
        position = self.canvas.mapToScene(self.canvas.viewport().rect().center())
        node = GraphNode(
            kind="image_transform",
            title=NODE_DEFINITIONS["image_transform"].title,
            parameters={
                "scale_x": "1.0",
                "scale_y": "1.0",
                "rotation": "0.0",
                "offset_x": "0.0",
                "offset_y": "0.0",
            },
            position_x=position.x(),
            position_y=position.y(),
        )
        self.scene.add_node(node)

    def _add_image_grade(self) -> None:
        position = self.canvas.mapToScene(self.canvas.viewport().rect().center())
        node = GraphNode(
            kind="image_grade",
            title=NODE_DEFINITIONS["image_grade"].title,
            parameters={
                "brightness": "0.0",
                "contrast": "1.0",
                "saturation": "1.0",
                "gamma": "1.0",
            },
            position_x=position.x(),
            position_y=position.y(),
        )
        self.scene.add_node(node)

    def _add_image_blur(self) -> None:
        position = self.canvas.mapToScene(self.canvas.viewport().rect().center())
        node = GraphNode(
            kind="image_blur",
            title=NODE_DEFINITIONS["image_blur"].title,
            parameters={"radius": "2.0"},
            position_x=position.x(),
            position_y=position.y(),
        )
        self.scene.add_node(node)

    def _add_image_merge(self) -> None:
        position = self.canvas.mapToScene(self.canvas.viewport().rect().center())
        node = GraphNode(
            kind="image_merge",
            title=NODE_DEFINITIONS["image_merge"].title,
            parameters={"mode": "normal", "opacity": "0.75"},
            position_x=position.x(),
            position_y=position.y(),
        )
        self.scene.add_node(node)

    def _add_image_write(self) -> None:
        position = self.canvas.mapToScene(self.canvas.viewport().rect().center())
        node = GraphNode(
            kind="image_write",
            title=NODE_DEFINITIONS["image_write"].title,
            parameters={
                "output_directory": str(self.output_root),
                "filename_prefix": "composite",
            },
            position_x=position.x(),
            position_y=position.y(),
        )
        self.scene.add_node(node)

    def _add_video_write(self) -> None:
        position = self.canvas.mapToScene(self.canvas.viewport().rect().center())
        node = GraphNode(
            kind="video_write",
            title=NODE_DEFINITIONS["video_write"].title,
            parameters={
                "output_directory": str(self.output_root),
                "filename_prefix": "rendered_video",
                "frame_rate": "24.0",
                "codec": "libx264",
            },
            position_x=position.x(),
            position_y=position.y(),
        )
        self.scene.add_node(node)

    def _connect_selected(self) -> None:
        selected = self.scene.selected_nodes()
        if len(selected) != 2:
            QMessageBox.information(
                self,
                "Select two nodes",
                "Select exactly two nodes, then connect a compatible output to an input.",
            )
            return
        choices: list[tuple[GraphNode, GraphNode, str, str]] = []
        for source in selected:
            for destination in selected:
                if source.node_id == destination.node_id:
                    continue
                source_definition = NODE_DEFINITIONS[source.kind]
                destination_definition = NODE_DEFINITIONS[destination.kind]
                for source_socket, output_type in source_definition.outputs.items():
                    for destination_socket, input_type in destination_definition.inputs.items():
                        if output_type == input_type:
                            choices.append((source, destination, source_socket, destination_socket))
        if not choices:
            QMessageBox.warning(
                self,
                "No compatible sockets",
                "The selected nodes do not have compatible output and input sockets.",
            )
            return
        labels = [
            f"{source.title}.{source_socket} → {destination.title}.{destination_socket}"
            for source, destination, source_socket, destination_socket in choices
        ]
        selected_label, accepted = QInputDialog.getItem(
            self,
            "Choose connection",
            "Output to input:",
            labels,
            0,
            False,
        )
        if not accepted:
            return
        source, destination, source_socket, destination_socket = choices[
            labels.index(selected_label)
        ]
        try:
            connect_nodes(
                self.project,
                source.node_id,
                source_socket,
                destination.node_id,
                destination_socket,
            )
        except ValueError as exc:
            QMessageBox.warning(self, "Connection rejected", str(exc))
            return
        self.scene.rebuild()
        self._mark_dirty()
        self.status_label.setText(
            f"Connected {source.title}.{source_socket} to {destination.title}.{destination_socket}."
        )

    def _delete_selected(self) -> None:
        selected_ids = {node.node_id for node in self.scene.selected_nodes()}
        if not selected_ids:
            return
        affected = set().union(
            *(downstream_nodes(self.project, node_id) for node_id in selected_ids)
        )
        self.project.nodes = [
            node for node in self.project.nodes if node.node_id not in selected_ids
        ]
        for node in self.project.nodes:
            if node.node_id in affected:
                node.status = NodeStatus.STALE
                node.cache_key = None
                node.output_metadata = {}
                node.error = None
        self.project.connections = [
            connection
            for connection in self.project.connections
            if connection.source_node_id not in selected_ids
            and connection.destination_node_id not in selected_ids
        ]
        self.scene.rebuild()
        self._mark_dirty()
        self._refresh_inspector()

    def _refresh_inspector(self) -> None:
        while self.parameter_form.rowCount():
            self.parameter_form.removeRow(0)
        selected = self.scene.selected_nodes()
        if len(selected) != 1:
            self.inspector_title.setText(
                "Select a node" if not selected else f"{len(selected)} nodes selected"
            )
            self.node_details.clear()
            self.output_preview.setPixmap(QPixmap())
            self.output_preview.setText("Node output preview")
            return
        node = selected[0]
        self.inspector_title.setText(node.title)
        for name, value in node.parameters.items():
            field = QLineEdit(value)
            field.setObjectName(f"graph_parameter_{node.node_id}_{name}")
            if self.action_registry is None:
                field.editingFinished.connect(
                    lambda node_id=node.node_id, parameter=name, edit=field: self._update_parameter(
                        node_id,
                        parameter,
                        edit.text(),
                    )
                )
            else:
                self.action_registry.register(
                    ActionSpec(
                        action_id=f"graph.parameter.edit.{node.node_id}.{name}",
                        title=f"Edit {name.replace('_', ' ')}",
                        surface="Node Graph inspector",
                        handler="GraphEditorDialog._commit_parameter",
                        preconditions=("Exactly one node is selected.",),
                        expected_result="Validates the parameter, updates the canonical node model and invalidates downstream output.",
                        failure_behavior="Shows an error and does not report stale values as current.",
                        test_ids=(
                            "tests/test_graph_editor.py::test_graph_editor_parameter_edit_updates_model",
                        ),
                    ),
                    partial(self._commit_parameter, node.node_id, name, field),
                    widget=field,
                    signal=field.editingFinished,
                )
            browse = QPushButton("Browse…")
            if self.action_registry is None:
                browse.clicked.connect(partial(self._browse_parameter_clicked, node.node_id, name))
            else:
                register_button(
                    self.action_registry,
                    browse,
                    action_id=f"graph.parameter.browse.{node.node_id}.{name}",
                    title=f"Browse for {name.replace('_', ' ')}",
                    surface="Node Graph inspector",
                    handler=partial(self._browse_parameter, node.node_id, name),
                    tests=(
                        "tests/test_graph_editor.py::test_graph_editor_parameter_edit_updates_model",
                    ),
                    preconditions=("Exactly one node is selected.",),
                    expected_result="Updates the selected node parameter from a chosen path.",
                    failure_behavior="Cancel leaves the current parameter unchanged.",
                )
            row = QWidget()
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(0, 0, 0, 0)
            row_layout.addWidget(field)
            row_layout.addWidget(browse)
            self.parameter_form.addRow(name.replace("_", " ").title(), row)
        disabled = QCheckBox("Disable and bypass this node")
        disabled.setChecked(node.disabled)
        disabled.setObjectName(f"graph_node_disabled_{node.node_id}")
        if self.action_registry is None:
            disabled.toggled.connect(
                lambda checked, node_id=node.node_id: self._set_disabled(node_id, checked)
            )
        else:
            self.action_registry.register(
                ActionSpec(
                    action_id=f"graph.node.disable.{node.node_id}",
                    title="Disable and bypass this node",
                    surface="Node Graph inspector",
                    handler="GraphEditorDialog._set_disabled",
                    preconditions=("Exactly one node is selected.",),
                    expected_result="Updates the node bypass state and invalidates affected downstream outputs.",
                    failure_behavior="Shows a validation error and preserves the existing graph state.",
                    test_ids=(
                        "tests/test_graph_editor.py::test_graph_editor_node_bypass_updates_model",
                    ),
                ),
                partial(self._set_disabled_from_widget, node.node_id, disabled),
                widget=disabled,
                signal=disabled.toggled,
            )
        self.parameter_form.addRow(disabled)
        definition = NODE_DEFINITIONS[node.kind]
        details = [
            f"ID: {node.node_id}",
            f"Type: {node.kind} (version {node.version})",
            f"Status: {node.status.replace('_', ' ')}",
            f"Inputs: {', '.join(definition.inputs) or 'none'}",
            f"Outputs: {', '.join(definition.outputs) or 'none'}",
        ]
        if node.error:
            details.extend(["Error:", node.error])
        if node.output_metadata:
            details.extend(
                [
                    "Output metadata:",
                    *(f"  {key}: {value}" for key, value in node.output_metadata.items()),
                ]
            )
        self.node_details.setPlainText("\n".join(details))
        preview_path = node.output_metadata.get("file_path")
        if node.status in {NodeStatus.COMPLETED, NodeStatus.DISABLED} and isinstance(
            preview_path,
            str,
        ):
            pixmap = QPixmap(preview_path)
            if not pixmap.isNull():
                self.output_preview.setText("")
                self.output_preview.setPixmap(
                    pixmap.scaled(
                        280,
                        180,
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                )
                return
        self.output_preview.setPixmap(QPixmap())
        self.output_preview.setText("No valid image output to preview")

    def _update_parameter(self, node_id: str, parameter: str, value: str) -> None:
        node = next(item for item in self.project.nodes if item.node_id == node_id)
        parameters = dict(node.parameters)
        parameters[parameter] = value.strip()
        affected = update_node_parameters(self.project, node_id, parameters)
        self.scene.rebuild()
        self._mark_dirty()
        self.status_label.setText(
            f"Updated {parameter}; invalidated {len(affected)} affected node(s)."
        )
        self._select_node(node_id)

    def _commit_parameter(self, node_id: str, parameter: str, field: QLineEdit) -> None:
        self._update_parameter(node_id, parameter, field.text())

    def _browse_parameter(self, node_id: str, parameter: str) -> None:
        node = next(item for item in self.project.nodes if item.node_id == node_id)
        current = node.parameters.get(parameter, "")
        if parameter == "path":
            selected = QFileDialog.getOpenFileName(
                self,
                "Select source image or video",
                current or str(Path.home()),
                "Images (*.png *.jpg *.jpeg *.bmp *.tif *.tiff *.webp);;Videos (*.mp4 *.mov *.avi *.mkv *.webm *.mjpeg *.mpg *.mpeg);;All files (*)",
            )[0]
        else:
            selected = QFileDialog.getExistingDirectory(
                self,
                "Select output directory",
                current or str(self.output_root),
            )
        if selected:
            self._update_parameter(node_id, parameter, selected)

    def _browse_parameter_clicked(
        self,
        node_id: str,
        parameter: str,
        checked: bool = False,
    ) -> None:
        del checked
        self._browse_parameter(node_id, parameter)

    def _set_disabled(self, node_id: str, disabled: bool) -> None:
        node = next(item for item in self.project.nodes if item.node_id == node_id)
        node.disabled = disabled
        for affected_id in downstream_nodes(self.project, node_id, include_self=True):
            affected = next(item for item in self.project.nodes if item.node_id == affected_id)
            affected.status = NodeStatus.STALE
            affected.cache_key = None
            affected.output_metadata = {}
            affected.error = None
        self.scene.rebuild()
        self._mark_dirty()
        self._select_node(node_id)

    def _set_disabled_from_widget(self, node_id: str, checkbox: QCheckBox) -> None:
        self._set_disabled(node_id, checkbox.isChecked())

    def _select_node(self, node_id: str) -> None:
        item = self.scene.node_items.get(node_id)
        if item is not None:
            item.setSelected(True)

    def _run_graph(self) -> None:
        self._execute(selected_node_ids=None)

    def _run_selected(self) -> None:
        selected_ids = {node.node_id for node in self.scene.selected_nodes()}
        if not selected_ids:
            QMessageBox.information(self, "Select a node", "Select one or more nodes to run.")
            return
        self._execute(selected_node_ids=selected_ids)

    def _execute(self, *, selected_node_ids: set[str] | None) -> None:
        if not self.project.nodes:
            QMessageBox.information(self, "Empty graph", "Add nodes before executing the graph.")
            return
        if self.project_path is None and not self._save_project_as():
            return
        self.status_label.setText("Executing graph nodes…")
        try:
            result = GraphExecutor(output_root=self.output_root).execute(
                self.project,
                selected_node_ids=selected_node_ids,
                on_update=self._node_updated,
            )
        except GraphExecutionError as exc:
            logger.exception("Graph node execution failed")
            self._persist_graph()
            self.scene.rebuild()
            self._refresh_inspector()
            self.status_label.setText(str(exc))
            QMessageBox.critical(self, "Graph execution failed", str(exc))
            return
        except (OSError, ValueError, KeyError) as exc:
            logger.exception("Could not execute graph")
            self.status_label.setText(f"Could not execute graph: {exc}")
            QMessageBox.critical(self, "Could not execute graph", str(exc))
            return
        self._persist_graph()
        self.scene.rebuild()
        self._refresh_inspector()
        self.status_label.setText(f"Graph run completed. {len(result)} node output(s) available.")

    def _node_updated(self, project: GraphProject, node: GraphNode) -> None:
        if project is not self.project:
            raise RuntimeError("Graph executor reported an update for a different project.")
        self.scene.set_node_status(node)
        self.status_label.setText(f"{node.title}: {node.status.replace('_', ' ')}")
        self._persist_graph()

    def _persist_graph(self) -> None:
        if self.project_path is not None:
            self.project_store.save(self.project, self.project_path)
            self.is_dirty = False
            self._update_title()

    def _save_project(self) -> bool:
        if self.project_path is None:
            return self._save_project_as()
        try:
            self.project_store.save(self.project, self.project_path)
        except (OSError, ValueError) as exc:
            logger.exception("Could not save graph project")
            QMessageBox.critical(self, "Could not save graph project", str(exc))
            return False
        self.is_dirty = False
        self._update_title()
        self.status_label.setText(f"Saved {self.project_path}")
        self.project_path_changed.emit(self.project_path)
        return True

    def _save_project_as(self) -> bool:
        selected = QFileDialog.getSaveFileName(
            self,
            "Save graph project",
            str(self.data_directory / "projects" / "Untitled.aipgraph"),
            "AI Production Studio Graph (*.aipgraph);;JSON (*.json)",
        )[0]
        if not selected:
            return False
        path = Path(selected)
        self.project.name = path.stem
        try:
            self.project_path = self.project_store.save(self.project, path)
        except (OSError, ValueError) as exc:
            logger.exception("Could not save graph project")
            QMessageBox.critical(self, "Could not save graph project", str(exc))
            return False
        self.is_dirty = False
        self._update_title()
        self.status_label.setText(f"Saved {self.project_path}")
        self.project_path_changed.emit(self.project_path)
        return True

    def _confirm_discard_changes(self) -> bool:
        """Ask the user to save or discard unsaved changes; True means proceed."""
        if not self.is_dirty:
            return True
        choice = QMessageBox.question(
            self,
            "Unsaved graph changes",
            "Save changes before opening another graph?",
            QMessageBox.StandardButton.Save
            | QMessageBox.StandardButton.Discard
            | QMessageBox.StandardButton.Cancel,
        )
        if choice == QMessageBox.StandardButton.Cancel:
            return False
        if choice == QMessageBox.StandardButton.Save and not self._save_project():
            return False
        return True

    def open_path(self, path: Path | str) -> bool:
        """Open a specific graph project file (used by the recent projects list)."""
        target = Path(path).expanduser()
        if not target.is_file():
            QMessageBox.warning(
                self, "Recent project unavailable", f"File not found:\n{target}"
            )
            return False
        if not self._confirm_discard_changes():
            return False
        try:
            self.project = self.project_store.load(target)
        except (OSError, ValueError) as exc:
            logger.exception("Could not open graph project")
            QMessageBox.critical(self, "Could not open graph project", str(exc))
            return False
        self.project_path = target.resolve()
        self.is_dirty = False
        self.scene.project = self.project
        self.scene.rebuild()
        self._center_on_nodes()
        self._refresh_inspector()
        self._update_title()
        self.status_label.setText(f"Opened {self.project_path}")
        self.project_path_changed.emit(self.project_path)
        return True

    def _open_project(self) -> None:
        selected = QFileDialog.getOpenFileName(
            self,
            "Open graph project",
            str(self.data_directory / "projects"),
            "AI Production Studio Graph (*.aipgraph *.json);;All files (*)",
        )[0]
        if not selected:
            return
        self.open_path(selected)

    def closeEvent(self, event: object) -> None:
        if self.is_dirty:
            choice = QMessageBox.question(
                self,
                "Unsaved graph changes",
                "Save changes before closing the graph editor?",
                QMessageBox.StandardButton.Save
                | QMessageBox.StandardButton.Discard
                | QMessageBox.StandardButton.Cancel,
            )
            if choice == QMessageBox.StandardButton.Cancel:
                event.ignore()
                return
            if choice == QMessageBox.StandardButton.Save and not self._save_project():
                event.ignore()
                return
        event.accept()


def graph_menu_action(parent: QWidget, data_directory: Path) -> QAction:
    action = QAction("Open Node Graph", parent)
    action.triggered.connect(lambda: GraphEditorDialog(data_directory, parent).exec())
    return action
