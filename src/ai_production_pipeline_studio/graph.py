from __future__ import annotations

import hashlib
import json
import os
import shutil
import uuid
from collections import defaultdict, deque
from collections.abc import Callable, Mapping
from enum import Enum
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QImage, QImageReader, QPainter, QTransform

from ai_production_pipeline_studio.media import (
    export_video_from_frames,
    extract_video_frame,
    find_media_executable,
    read_media_metadata,
    validate_exported_video,
)


class GraphError(RuntimeError):
    pass


class GraphValidationError(GraphError, ValueError):
    pass


class GraphExecutionError(GraphError):
    def __init__(self, node_id: str, message: str) -> None:
        super().__init__(f"Node {node_id} failed: {message}")
        self.node_id = node_id


class NodeStatus(str, Enum):
    READY = "ready"
    WAITING = "waiting_for_dependencies"
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    DISABLED = "disabled"
    STALE = "stale"


class GraphNode(BaseModel):
    model_config = ConfigDict(extra="forbid")

    node_id: str = Field(default_factory=lambda: str(uuid.uuid4()), min_length=1)
    kind: str
    version: int = Field(default=1, ge=1)
    title: str = Field(min_length=1, max_length=120)
    parameters: dict[str, str] = Field(default_factory=dict)
    position_x: float = 0
    position_y: float = 0
    disabled: bool = False
    status: NodeStatus = NodeStatus.READY
    cache_key: str | None = None
    output_metadata: dict[str, str | int | float | bool] = Field(default_factory=dict)
    error: str | None = None

    @model_validator(mode="after")
    def populate_required_parameters(self) -> GraphNode:
        definition = NODE_DEFINITIONS.get(self.kind)
        if definition is not None:
            for parameter in definition.required_parameters:
                self.parameters.setdefault(parameter, "")
        return self

    @field_validator("title")
    @classmethod
    def title_must_not_be_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Graph node title must not be blank.")
        return value.strip()


class GraphConnection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_node_id: str
    source_socket: str
    destination_node_id: str
    destination_socket: str


class GraphProject(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: int = 1
    project_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    name: str = Field(default="Untitled Graph", min_length=1, max_length=200)
    nodes: list[GraphNode] = Field(default_factory=list)
    connections: list[GraphConnection] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_graph(self) -> GraphProject:
        if self.schema_version != 1:
            raise ValueError(f"Unsupported graph schema version: {self.schema_version}")
        node_map = {node.node_id: node for node in self.nodes}
        if len(node_map) != len(self.nodes):
            raise ValueError("Graph node IDs must be unique.")
        for node in self.nodes:
            definition = NODE_DEFINITIONS.get(node.kind)
            if definition is None:
                raise ValueError("Graph contains a node type not supported by this application.")
            if node.version != definition.version:
                raise ValueError("Graph contains an unsupported node implementation version.")
            unknown_parameters = set(node.parameters) - definition.allowed_parameters
            if unknown_parameters:
                raise ValueError(
                    f"Node {node.node_id} contains unsupported parameters: "
                    f"{', '.join(sorted(unknown_parameters))}."
                )
        seen_inputs: set[tuple[str, str]] = set()
        for connection in self.connections:
            source = node_map.get(connection.source_node_id)
            destination = node_map.get(connection.destination_node_id)
            if source is None or destination is None:
                raise ValueError("Every graph connection must reference existing nodes.")
            if source.node_id == destination.node_id:
                raise ValueError("A node cannot connect to itself.")
            source_socket = NODE_DEFINITIONS.get(source.kind)
            destination_socket = NODE_DEFINITIONS.get(destination.kind)
            if source_socket is None or destination_socket is None:
                raise ValueError("Graph contains a node type not supported by this application.")
            if (
                source.version != source_socket.version
                or destination.version != destination_socket.version
            ):
                raise ValueError("Graph contains an unsupported node implementation version.")
            output_type = source_socket.outputs.get(connection.source_socket)
            input_type = destination_socket.inputs.get(connection.destination_socket)
            if output_type is None or input_type is None:
                raise ValueError("Graph connection references an unknown input or output socket.")
            if output_type != input_type:
                raise ValueError(
                    f"Incompatible graph sockets: {output_type} cannot connect to {input_type}."
                )
            input_key = (connection.destination_node_id, connection.destination_socket)
            if input_key in seen_inputs:
                raise ValueError("A graph input socket can have only one incoming connection.")
            seen_inputs.add(input_key)
        topological_order(self)
        return self


class NodeDefinition:
    def __init__(
        self,
        *,
        kind: str,
        title: str,
        inputs: Mapping[str, str],
        outputs: Mapping[str, str],
        required_parameters: tuple[str, ...],
        optional_parameters: tuple[str, ...] = (),
    ) -> None:
        self.kind = kind
        self.version = 1
        self.title = title
        self.inputs = dict(inputs)
        self.outputs = dict(outputs)
        self.required_parameters = required_parameters
        self.optional_parameters = optional_parameters

    @property
    def allowed_parameters(self) -> set[str]:
        return {*self.required_parameters, *self.optional_parameters}


NODE_DEFINITIONS: dict[str, NodeDefinition] = {
    "image_read": NodeDefinition(
        kind="image_read",
        title="Image Read",
        inputs={},
        outputs={"image": "image"},
        required_parameters=("path",),
    ),
    "video_read": NodeDefinition(
        kind="video_read",
        title="Read Video",
        inputs={},
        outputs={"image": "image"},
        required_parameters=("path",),
        optional_parameters=("frame_index",),
    ),
    "image_copy": NodeDefinition(
        kind="image_copy",
        title="Image Copy",
        inputs={"image": "image"},
        outputs={"image": "image"},
        required_parameters=("output_directory",),
    ),
    "image_transform": NodeDefinition(
        kind="image_transform",
        title="Transform",
        inputs={"image": "image"},
        outputs={"image": "image"},
        required_parameters=("scale_x", "scale_y", "rotation", "offset_x", "offset_y"),
    ),
    "image_grade": NodeDefinition(
        kind="image_grade",
        title="Grade",
        inputs={"image": "image"},
        outputs={"image": "image"},
        required_parameters=("brightness", "contrast", "saturation", "gamma"),
    ),
    "image_blur": NodeDefinition(
        kind="image_blur",
        title="Blur",
        inputs={"image": "image"},
        outputs={"image": "image"},
        required_parameters=("radius",),
    ),
    "image_merge": NodeDefinition(
        kind="image_merge",
        title="Merge",
        inputs={"background": "image", "foreground": "image"},
        outputs={"image": "image"},
        required_parameters=("mode", "opacity"),
    ),
    "image_write": NodeDefinition(
        kind="image_write",
        title="Write Image",
        inputs={"image": "image"},
        outputs={"image": "image"},
        required_parameters=("output_directory", "filename_prefix"),
    ),
    "video_write": NodeDefinition(
        kind="video_write",
        title="Write Video",
        inputs={"image": "image"},
        outputs={"video": "video"},
        required_parameters=("output_directory", "filename_prefix"),
        optional_parameters=("frame_rate", "codec"),
    ),
}


class GraphProjectStore:
    def save(self, project: GraphProject, path: Path) -> Path:
        validated = GraphProject.model_validate(project.model_dump(mode="json"))
        path = path.expanduser().resolve()
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
        try:
            temporary.write_text(validated.model_dump_json(indent=2), encoding="utf-8")
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
        return path

    def load(self, path: Path) -> GraphProject:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                raise TypeError("Graph project root must be a JSON object.")
            version = payload.get("schema_version", 1)
            if version == 0:
                payload["schema_version"] = 1
                for node in payload.get("nodes", []):
                    node.setdefault("version", 1)
                    node.setdefault("status", NodeStatus.READY)
                    node.setdefault("cache_key", None)
                    node.setdefault("output_metadata", {})
                    node.setdefault("error", None)
            return GraphProject.model_validate(payload)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, TypeError, ValueError) as exc:
            raise GraphValidationError(f"Could not load graph project {path}: {exc}") from exc


def new_image_copy_graph(name: str = "Image Copy Graph") -> GraphProject:
    reader = GraphNode(
        kind="image_read",
        title=NODE_DEFINITIONS["image_read"].title,
        position_x=80,
        position_y=130,
    )
    copier = GraphNode(
        kind="image_copy",
        title=NODE_DEFINITIONS["image_copy"].title,
        position_x=430,
        position_y=130,
    )
    return GraphProject(
        name=name,
        nodes=[reader, copier],
        connections=[
            GraphConnection(
                source_node_id=reader.node_id,
                source_socket="image",
                destination_node_id=copier.node_id,
                destination_socket="image",
            )
        ],
    )


def topological_order(project: GraphProject) -> list[str]:
    node_ids = {node.node_id for node in project.nodes}
    incoming: dict[str, int] = dict.fromkeys(node_ids, 0)
    outgoing: dict[str, list[str]] = defaultdict(list)
    for connection in project.connections:
        incoming[connection.destination_node_id] += 1
        outgoing[connection.source_node_id].append(connection.destination_node_id)
    ready = deque(sorted(node_id for node_id, count in incoming.items() if count == 0))
    ordered: list[str] = []
    while ready:
        node_id = ready.popleft()
        ordered.append(node_id)
        for destination in outgoing[node_id]:
            incoming[destination] -= 1
            if incoming[destination] == 0:
                ready.append(destination)
    if len(ordered) != len(node_ids):
        raise GraphValidationError("Graph contains a dependency cycle.")
    return ordered


def connect_nodes(
    project: GraphProject,
    source_node_id: str,
    source_socket: str,
    destination_node_id: str,
    destination_socket: str,
) -> None:
    candidate = GraphProject.model_validate(project.model_dump(mode="json"))
    candidate.connections.append(
        GraphConnection(
            source_node_id=source_node_id,
            source_socket=source_socket,
            destination_node_id=destination_node_id,
            destination_socket=destination_socket,
        )
    )
    validated = GraphProject.model_validate(candidate.model_dump(mode="json"))
    project.connections = validated.connections
    for affected_id in downstream_nodes(
        project,
        destination_node_id,
        include_self=True,
    ):
        node = next(node for node in project.nodes if node.node_id == affected_id)
        node.status = NodeStatus.STALE
        node.cache_key = None
        node.output_metadata = {}
        node.error = None


def update_node_parameters(
    project: GraphProject,
    node_id: str,
    parameters: dict[str, str],
) -> set[str]:
    nodes = {node.node_id: node for node in project.nodes}
    if node_id not in nodes:
        raise KeyError(f"Unknown graph node: {node_id}")
    unknown = set(parameters) - NODE_DEFINITIONS[nodes[node_id].kind].allowed_parameters
    if unknown:
        raise ValueError(f"Unsupported node parameters: {', '.join(sorted(unknown))}")
    nodes[node_id].parameters = dict(parameters)
    affected = downstream_nodes(project, node_id, include_self=True)
    for affected_id in affected:
        node = nodes[affected_id]
        node.status = NodeStatus.STALE
        node.cache_key = None
        node.output_metadata = {}
        node.error = None
    return affected


def downstream_nodes(
    project: GraphProject, node_id: str, *, include_self: bool = False
) -> set[str]:
    known_ids = {node.node_id for node in project.nodes}
    if node_id not in known_ids:
        raise KeyError(f"Unknown graph node: {node_id}")
    downstream: dict[str, list[str]] = defaultdict(list)
    for connection in project.connections:
        downstream[connection.source_node_id].append(connection.destination_node_id)
    found = {node_id} if include_self else set()
    queue = deque([node_id])
    while queue:
        current = queue.popleft()
        for destination in downstream[current]:
            if destination not in found:
                found.add(destination)
                queue.append(destination)
    return found


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _inspect_image(path: Path) -> dict[str, str | int | bool]:
    if not path.is_file():
        raise FileNotFoundError(f"Image file does not exist: {path}")
    reader = QImageReader(str(path))
    reader.setDecideFormatFromContent(True)
    image = reader.read()
    if image.isNull():
        raise ValueError(f"Could not decode image {path}: {reader.errorString()}")
    return {
        "file_path": str(path.resolve()),
        "sha256": _file_sha256(path),
        "bytes": path.stat().st_size,
        "width": image.width(),
        "height": image.height(),
        "format": bytes(reader.format()).decode("ascii", errors="replace"),
        "has_alpha": image.hasAlphaChannel(),
    }


def _resolve_output_directory(output_root: Path, raw_path: str) -> Path:
    directory = Path(raw_path).expanduser()
    if not directory.is_absolute():
        directory = output_root / directory
    return directory.resolve()


def _normalize_float(value: str, default: float, *, minimum: float | None = None) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        number = default
    if minimum is not None:
        number = max(number, minimum)
    return number


def _apply_grade(image: QImage, *, brightness: float, contrast: float, saturation: float, gamma: float) -> QImage:
    if image.isNull():
        return image
    if brightness == 0 and contrast == 1 and saturation == 1 and gamma == 1:
        return image.copy()
    output = QImage(image.size(), QImage.Format.Format_ARGB32_Premultiplied)
    output.fill(Qt.GlobalColor.transparent)
    for y in range(image.height()):
        for x in range(image.width()):
            color = QColor(image.pixelColor(x, y))
            red = color.red()
            green = color.green()
            blue = color.blue()
            alpha = color.alpha()
            adjusted_red = (red + brightness) * contrast
            adjusted_green = (green + brightness) * contrast
            adjusted_blue = (blue + brightness) * contrast
            luma = 0.299 * adjusted_red + 0.587 * adjusted_green + 0.114 * adjusted_blue
            if saturation != 1.0:
                adjusted_red = luma + (adjusted_red - luma) * saturation
                adjusted_green = luma + (adjusted_green - luma) * saturation
                adjusted_blue = luma + (adjusted_blue - luma) * saturation
            if gamma != 1.0:
                gamma_factor = 1.0 / max(gamma, 1e-6)
                adjusted_red = 255.0 * (adjusted_red / 255.0) ** gamma_factor
                adjusted_green = 255.0 * (adjusted_green / 255.0) ** gamma_factor
                adjusted_blue = 255.0 * (adjusted_blue / 255.0) ** gamma_factor
            color.setRed(max(0, min(255, round(adjusted_red))))
            color.setGreen(max(0, min(255, round(adjusted_green))))
            color.setBlue(max(0, min(255, round(adjusted_blue))))
            color.setAlpha(alpha)
            output.setPixelColor(x, y, color)
    return output


def _apply_transform(image: QImage, *, scale_x: float, scale_y: float, rotation: float, offset_x: float, offset_y: float) -> QImage:
    if image.isNull():
        return image
    transform = QTransform()
    center_x = image.width() / 2.0
    center_y = image.height() / 2.0
    transform.translate(center_x + offset_x, center_y + offset_y)
    transform.rotate(rotation)
    transform.scale(scale_x, scale_y)
    transform.translate(-center_x, -center_y)
    return image.transformed(transform, Qt.TransformationMode.SmoothTransformation)


def _apply_blur(image: QImage, radius: float) -> QImage:
    blur_radius = max(0, round(radius))
    if blur_radius <= 0:
        return image.copy()
    width = image.width()
    height = image.height()
    result = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
    for y in range(height):
        for x in range(width):
            red_total = 0
            green_total = 0
            blue_total = 0
            alpha_total = 0
            count = 0
            for offset_y in range(-blur_radius, blur_radius + 1):
                sample_y = min(max(y + offset_y, 0), height - 1)
                for offset_x in range(-blur_radius, blur_radius + 1):
                    sample_x = min(max(x + offset_x, 0), width - 1)
                    color = QColor(image.pixelColor(sample_x, sample_y))
                    red_total += color.red()
                    green_total += color.green()
                    blue_total += color.blue()
                    alpha_total += color.alpha()
                    count += 1
            if count:
                color = QColor(
                    round(red_total / count),
                    round(green_total / count),
                    round(blue_total / count),
                    round(alpha_total / count),
                )
                result.setPixelColor(x, y, color)
    return result


def _apply_merge(background: QImage, foreground: QImage, *, opacity: float, mode: str) -> QImage:
    opacity = max(0.0, min(1.0, opacity))
    merged = background.copy()
    if mode.lower() not in {"normal", "screen", "multiply", "overlay"}:
        mode = "normal"
    if mode == "normal":
        painter = QPainter(merged)
        painter.setOpacity(opacity)
        painter.drawImage(0, 0, foreground)
        painter.end()
        return merged
    result = QImage(background.size(), QImage.Format.Format_ARGB32_Premultiplied)
    result.fill(Qt.GlobalColor.transparent)
    for y in range(background.height()):
        for x in range(background.width()):
            bg = QColor(background.pixelColor(x, y))
            fg = QColor(foreground.pixelColor(x, y))
            if mode == "screen":
                r = 255 - (255 - bg.red()) * (255 - fg.red()) / 255
                g = 255 - (255 - bg.green()) * (255 - fg.green()) / 255
                b = 255 - (255 - bg.blue()) * (255 - fg.blue()) / 255
            elif mode == "multiply":
                r = bg.red() * fg.red() / 255
                g = bg.green() * fg.green() / 255
                b = bg.blue() * fg.blue() / 255
            else:
                if fg.red() < 128:
                    r = 2 * bg.red() * fg.red() / 255
                else:
                    r = 255 - 2 * (255 - bg.red()) * (255 - fg.red()) / 255
                if fg.green() < 128:
                    g = 2 * bg.green() * fg.green() / 255
                else:
                    g = 255 - 2 * (255 - bg.green()) * (255 - fg.green()) / 255
                if fg.blue() < 128:
                    b = 2 * bg.blue() * fg.blue() / 255
                else:
                    b = 255 - 2 * (255 - bg.blue()) * (255 - fg.blue()) / 255
            color = QColor(
                max(0, min(255, round(r * opacity + bg.red() * (1.0 - opacity)))),
                max(0, min(255, round(g * opacity + bg.green() * (1.0 - opacity)))),
                max(0, min(255, round(b * opacity + bg.blue() * (1.0 - opacity)))),
                max(0, min(255, round(bg.alpha() * (1.0 - opacity) + fg.alpha() * opacity))),
            )
            result.setPixelColor(x, y, color)
    return result


def _write_image_output(image: QImage, *, output_directory: str, filename_prefix: str, output_root: Path) -> dict[str, str | int | bool]:
    directory = _resolve_output_directory(output_root, output_directory)
    directory.mkdir(parents=True, exist_ok=True)
    prefix = (filename_prefix or "graph").strip() or "graph"
    prefix = "".join(character if character.isalnum() or character in {"_", "-", "."} else "_" for character in prefix)
    destination = directory / f"{prefix}_{uuid.uuid4().hex[:12]}.png"
    if not image.save(str(destination), "PNG"):
        raise ValueError(f"Could not write image output to {destination}.")
    return _inspect_image(destination)


class GraphExecutor:
    def __init__(self, *, output_root: Path) -> None:
        self.output_root = output_root.expanduser().resolve()

    def execute(
        self,
        project: GraphProject,
        *,
        selected_node_ids: set[str] | None = None,
        on_update: Callable[[GraphProject, GraphNode], None] | None = None,
    ) -> dict[str, dict[str, str | int | bool]]:
        validated = GraphProject.model_validate(project.model_dump(mode="json"))
        nodes = {node.node_id: node for node in project.nodes}
        order = topological_order(validated)
        if selected_node_ids is None:
            required = set(order)
        else:
            unknown = selected_node_ids - set(nodes)
            if unknown:
                raise KeyError(f"Unknown selected graph node(s): {', '.join(sorted(unknown))}")
            required = set(selected_node_ids)
            changed = True
            while changed:
                changed = False
                for connection in project.connections:
                    if (
                        connection.destination_node_id in required
                        and connection.source_node_id not in required
                    ):
                        required.add(connection.source_node_id)
                        changed = True
        outputs: dict[str, dict[str, str | int | bool]] = {}
        incoming: dict[str, dict[str, str]] = {node.node_id: {} for node in project.nodes}
        for connection in project.connections:
            incoming[connection.destination_node_id][connection.destination_socket] = (
                connection.source_node_id
            )
        for node_id in order:
            if node_id not in required:
                continue
            node = nodes[node_id]
            definition = NODE_DEFINITIONS[node.kind]
            node.status = NodeStatus.WAITING if incoming[node_id] else NodeStatus.QUEUED
            node.error = None
            if on_update:
                on_update(project, node)
            try:
                if node.disabled:
                    result = self._bypass_node(definition, incoming[node_id], outputs)
                    node.status = NodeStatus.DISABLED
                    node.output_metadata = result
                    outputs[node_id] = result
                    if on_update:
                        on_update(project, node)
                    continue
                input_outputs = {
                    socket: outputs[source_id] for socket, source_id in incoming[node_id].items()
                }
                key = self._cache_key(node, definition, input_outputs)
                if node.cache_key == key and self._cached_output_is_valid(node):
                    node.status = NodeStatus.COMPLETED
                    outputs[node_id] = dict(node.output_metadata)
                    if on_update:
                        on_update(project, node)
                    continue
                node.status = NodeStatus.RUNNING
                if on_update:
                    on_update(project, node)
                result = self._execute_node(node, input_outputs)
                node.cache_key = key
                node.output_metadata = result
                node.status = NodeStatus.COMPLETED
                outputs[node_id] = result
                if on_update:
                    on_update(project, node)
            except Exception as exc:
                node.status = NodeStatus.FAILED
                node.error = f"{type(exc).__name__}: {exc}"
                node.cache_key = None
                node.output_metadata = {}
                if on_update:
                    on_update(project, node)
                for dependent_id in downstream_nodes(project, node_id):
                    dependent = nodes[dependent_id]
                    dependent.status = NodeStatus.WAITING
                    dependent.error = f"Waiting for failed dependency {node_id}."
                    if on_update:
                        on_update(project, dependent)
                raise GraphExecutionError(node_id, node.error) from exc
        return outputs

    def _cache_key(
        self,
        node: GraphNode,
        definition: NodeDefinition,
        inputs: dict[str, dict[str, str | int | bool]],
    ) -> str:
        source_identity = {}
        if node.kind == "image_read":
            raw_path = node.parameters.get("path", "").strip()
            if not raw_path:
                raise ValueError("Select an image file in the node inspector.")
            source = Path(raw_path).expanduser().resolve()
            if not source.is_file():
                raise FileNotFoundError(f"Image file does not exist: {source}")
            source_identity["source_sha256"] = _file_sha256(source)
            source_identity["source_path"] = str(source)
        if node.kind == "video_read":
            raw_path = node.parameters.get("path", "").strip()
            if not raw_path:
                raise ValueError("Select a video file in the node inspector.")
            source = Path(raw_path).expanduser().resolve()
            if not source.is_file():
                raise FileNotFoundError(f"Video file does not exist: {source}")
            source_identity["source_sha256"] = _file_sha256(source)
            source_identity["source_path"] = str(source)
        payload = {
            "implementation": definition.kind,
            "version": definition.version,
            "parameters": node.parameters,
            "inputs": inputs,
            "source": source_identity,
            "execution": {"image_decoder": "Qt QImageReader", "video_decoder": "FFmpeg"},
        }
        serialized = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(serialized).hexdigest()

    def _cached_output_is_valid(self, node: GraphNode) -> bool:
        raw_path = node.output_metadata.get("file_path")
        expected_hash = node.output_metadata.get("sha256")
        if not isinstance(raw_path, str) or not isinstance(expected_hash, str):
            return False
        path = Path(raw_path)
        if not path.is_file():
            return False
        try:
            return _file_sha256(path) == expected_hash
        except OSError:
            return False

    def _execute_node(
        self,
        node: GraphNode,
        inputs: dict[str, dict[str, str | int | bool]],
    ) -> dict[str, str | int | bool]:
        definition = NODE_DEFINITIONS[node.kind]
        missing_parameters = [
            key
            for key in definition.required_parameters
            if not node.parameters.get(key, "").strip()
        ]
        if missing_parameters:
            raise ValueError(f"Required parameter(s) are missing: {', '.join(missing_parameters)}.")
        if node.kind == "video_read":
            source = Path(node.parameters["path"]).expanduser().resolve()
            metadata = read_media_metadata(source)
            if not metadata.get("has_video"):
                raise ValueError(f"Selected media is not a video stream: {source}")
            frame_index = 0
            frame_index_text = str(node.parameters.get("frame_index", "0")).strip()
            if frame_index_text:
                try:
                    frame_index = max(0, int(float(frame_index_text)))
                except (TypeError, ValueError):
                    raise ValueError(f"Video frame index must be an integer value: {frame_index_text!r}") from None
            ffmpeg_executable = find_media_executable("ffmpeg")
            frame_path = self.output_root / "video_frames" / f"{source.stem}_{node.node_id[:8]}_frame_{frame_index}.png"
            frame_path.parent.mkdir(parents=True, exist_ok=True)
            extract_video_frame(
                source,
                output_path=frame_path,
                frame_index=frame_index,
                ffmpeg_executable=ffmpeg_executable,
            )
            frame = _inspect_image(frame_path)
            result = {
                "file_path": str(frame_path.resolve()),
                "sha256": frame["sha256"],
                "bytes": frame["bytes"],
                "width": frame["width"],
                "height": frame["height"],
                "has_alpha": frame["has_alpha"],
                "duration_seconds": metadata.get("duration_seconds", 0),
                "frame_rate": metadata.get("frame_rate") or 0,
                "frame_count": metadata.get("frame_count") or 0,
                "has_video": bool(metadata.get("has_video")),
                "has_audio": bool(metadata.get("has_audio")),
                "video_codec": metadata.get("video_codec") or "",
                "audio_codec": metadata.get("audio_codec") or "",
                "pixel_format": metadata.get("pixel_format") or "",
            }
            return result
        if node.kind == "image_read":
            source = Path(node.parameters["path"]).expanduser().resolve()
            return _inspect_image(source)
        if node.kind == "image_copy":
            image = inputs.get("image")
            if image is None:
                raise ValueError("Connect an Image Read node to the image input.")
            source_text = image.get("file_path")
            if not isinstance(source_text, str):
                raise ValueError("Connected image output does not contain a file path.")
            source = Path(source_text)
            validated_input = _inspect_image(source)
            output_directory = _resolve_output_directory(self.output_root, node.parameters["output_directory"])
            output_directory.mkdir(parents=True, exist_ok=True)
            digest = str(validated_input["sha256"])
            destination = (
                output_directory
                / f"{source.stem}_{node.node_id[:8]}_{digest[:12]}{source.suffix.lower()}"
            )
            if destination.exists():
                if _file_sha256(destination) != digest:
                    raise FileExistsError(
                        f"Refusing to overwrite an existing image with different content: "
                        f"{destination}"
                    )
            else:
                shutil.copy2(source, destination)
            return _inspect_image(destination)
        if node.kind == "image_transform":
            image_output = inputs.get("image")
            if image_output is None or not isinstance(image_output.get("file_path"), str):
                raise ValueError("Connect an image source to the transform node.")
            source = Path(image_output["file_path"])
            image = QImageReader(str(source)).read()
            if image.isNull():
                raise ValueError(f"Could not decode image {source}.")
            transformed = _apply_transform(
                image,
                scale_x=_normalize_float(node.parameters.get("scale_x", "1.0"), 1.0),
                scale_y=_normalize_float(node.parameters.get("scale_y", "1.0"), 1.0),
                rotation=_normalize_float(node.parameters.get("rotation", "0.0"), 0.0),
                offset_x=_normalize_float(node.parameters.get("offset_x", "0.0"), 0.0),
                offset_y=_normalize_float(node.parameters.get("offset_y", "0.0"), 0.0),
            )
            return _write_image_output(
                transformed,
                output_directory=str(self.output_root / "transforms"),
                filename_prefix=f"transform_{node.node_id[:8]}",
                output_root=self.output_root,
            )
        if node.kind == "image_grade":
            image_output = inputs.get("image")
            if image_output is None or not isinstance(image_output.get("file_path"), str):
                raise ValueError("Connect an image source to the grade node.")
            grade_image = QImageReader(str(image_output["file_path"])).read()
            if grade_image.isNull():
                raise ValueError(f"Could not decode image {image_output['file_path']}.")
            corrected = _apply_grade(
                grade_image,
                brightness=_normalize_float(node.parameters.get("brightness", "0.0"), 0.0),
                contrast=_normalize_float(node.parameters.get("contrast", "1.0"), 1.0),
                saturation=_normalize_float(node.parameters.get("saturation", "1.0"), 1.0),
                gamma=_normalize_float(node.parameters.get("gamma", "1.0"), 1.0),
            )
            return _write_image_output(
                corrected,
                output_directory=str(self.output_root / "grades"),
                filename_prefix=f"grade_{node.node_id[:8]}",
                output_root=self.output_root,
            )
        if node.kind == "image_blur":
            image_output = inputs.get("image")
            if image_output is None or not isinstance(image_output.get("file_path"), str):
                raise ValueError("Connect an image source to the blur node.")
            blur_image = QImageReader(str(image_output["file_path"])).read()
            if blur_image.isNull():
                raise ValueError(f"Could not decode image {image_output['file_path']}.")
            blurred = _apply_blur(blur_image, _normalize_float(node.parameters.get("radius", "2.0"), 2.0))
            return _write_image_output(
                blurred,
                output_directory=str(self.output_root / "blur"),
                filename_prefix=f"blur_{node.node_id[:8]}",
                output_root=self.output_root,
            )
        if node.kind == "image_merge":
            background = inputs.get("background")
            foreground = inputs.get("foreground")
            if background is None or foreground is None:
                raise ValueError("Connect both background and foreground sources to the merge node.")
            background_path = background.get("file_path")
            foreground_path = foreground.get("file_path")
            if not isinstance(background_path, str) or not isinstance(foreground_path, str):
                raise ValueError("Both merge inputs must resolve to valid images.")
            bg_image = QImageReader(str(background_path)).read()
            fg_image = QImageReader(str(foreground_path)).read()
            if bg_image.isNull() or fg_image.isNull():
                raise ValueError("A merge input could not be decoded.")
            mode = str(node.parameters.get("mode", "normal")).strip().lower() or "normal"
            opacity = _normalize_float(node.parameters.get("opacity", "1.0"), 1.0)
            merged = _apply_merge(
                bg_image,
                fg_image,
                opacity=opacity,
                mode=mode,
            )
            return _write_image_output(
                merged,
                output_directory=str(self.output_root / "merge"),
                filename_prefix=f"merge_{node.node_id[:8]}",
                output_root=self.output_root,
            )
        if node.kind == "image_write":
            image_output = inputs.get("image")
            if image_output is None or not isinstance(image_output.get("file_path"), str):
                raise ValueError("Connect an image source to the write node.")
            source = Path(image_output["file_path"])
            image = QImageReader(str(source)).read()
            if image.isNull():
                raise ValueError(f"Could not decode image {source}.")
            return _write_image_output(
                image,
                output_directory=node.parameters["output_directory"],
                filename_prefix=node.parameters["filename_prefix"],
                output_root=self.output_root,
            )
        if node.kind == "video_write":
            image_output = inputs.get("image")
            if image_output is None or not isinstance(image_output.get("file_path"), str):
                raise ValueError("Connect an image source to the video write node.")
            source = Path(image_output["file_path"])
            if not source.is_file():
                raise FileNotFoundError(f"Image source does not exist for video export: {source}")
            output_directory = _resolve_output_directory(self.output_root, node.parameters["output_directory"])
            output_directory.mkdir(parents=True, exist_ok=True)
            filename_prefix = (node.parameters.get("filename_prefix", "clip") or "clip").strip()
            if not filename_prefix:
                filename_prefix = "clip"
            output_path = output_directory / f"{filename_prefix}.mp4"
            ffmpeg_executable = find_media_executable("ffmpeg")
            export_video_from_frames(
                [source],
                output_path=output_path,
                frame_rate=float(node.parameters.get("frame_rate", "24.0") or "24.0"),
                codec=str(node.parameters.get("codec", "libx264") or "libx264"),
                ffmpeg_executable=ffmpeg_executable,
            )
            metadata = validate_exported_video(output_path)
            return {
                "file_path": str(output_path.resolve()),
                "width": metadata.get("width", 0),
                "height": metadata.get("height", 0),
                "frame_rate": metadata.get("frame_rate", 0),
                "duration_seconds": metadata.get("duration_seconds", 0),
                "frame_count": metadata.get("frame_count", 0),
                "has_video": bool(metadata.get("has_video")),
                "has_audio": bool(metadata.get("has_audio")),
                "video_codec": metadata.get("video_codec", ""),
                "file_size": metadata.get("file_size", 0),
            }
        raise ValueError(f"No executor is registered for node type {node.kind!r}.")

    @staticmethod
    def _bypass_node(
        definition: NodeDefinition,
        connected_inputs: dict[str, str],
        outputs: dict[str, dict[str, str | int | bool]],
    ) -> dict[str, str | int | bool]:
        if len(definition.outputs) != 1 or len(connected_inputs) != 1:
            raise ValueError("A disabled node can bypass only one connected input to one output.")
        input_name, source_id = next(iter(connected_inputs.items()))
        if not definition.outputs or input_name not in definition.inputs:
            raise ValueError("Disabled node has no matching bypass socket.")
        if source_id not in outputs:
            raise ValueError("Disabled node input dependency has not completed.")
        return dict(outputs[source_id])
