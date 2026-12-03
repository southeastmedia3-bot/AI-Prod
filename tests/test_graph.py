import json
from pathlib import Path

import pytest
from PySide6.QtGui import QColor, QImage

from ai_production_pipeline_studio.graph import (
    GraphConnection,
    GraphExecutionError,
    GraphExecutor,
    GraphNode,
    GraphProject,
    GraphProjectStore,
    NodeStatus,
    connect_nodes,
    new_image_copy_graph,
    update_node_parameters,
)


def _write_image(path, color: tuple[int, int, int, int] = (120, 45, 210, 255)) -> None:
    image = QImage(32, 24, QImage.Format.Format_RGBA8888)
    image.fill(QColor(*color))
    assert image.save(str(path), "PNG")


def _configured_graph(image_path, output_path) -> GraphProject:
    project = new_image_copy_graph()
    update_node_parameters(
        project,
        project.nodes[0].node_id,
        {"path": str(image_path)},
    )
    update_node_parameters(
        project,
        project.nodes[1].node_id,
        {"output_directory": str(output_path)},
    )
    return project


def test_graph_round_trip_executes_real_image_read_and_copy(tmp_path) -> None:
    source = tmp_path / "source.png"
    output_directory = tmp_path / "outputs"
    _write_image(source)
    project = _configured_graph(source, output_directory)
    project.nodes[0].position_x = 125
    store = GraphProjectStore()
    graph_path = store.save(project, tmp_path / "sample.aipgraph")
    reopened = store.load(graph_path)

    results = GraphExecutor(output_root=tmp_path / "cache").execute(reopened)

    copied = reopened.nodes[1]
    output_path = Path(results[copied.node_id]["file_path"])
    assert output_path.is_file()
    assert output_path.read_bytes() == source.read_bytes()
    assert results[copied.node_id]["width"] == 32
    assert results[copied.node_id]["height"] == 24
    assert reopened.nodes[0].position_x == 125
    assert all(node.status == NodeStatus.COMPLETED for node in reopened.nodes)


def test_graph_reuses_valid_cache_and_source_change_reexecutes_downstream(tmp_path) -> None:
    source = tmp_path / "source.png"
    _write_image(source)
    project = _configured_graph(source, tmp_path / "outputs")
    executor = GraphExecutor(output_root=tmp_path / "cache")
    calls = 0
    execute_node = executor._execute_node

    def counting_execute(node, inputs):
        nonlocal calls
        calls += 1
        return execute_node(node, inputs)

    executor._execute_node = counting_execute
    executor.execute(project)
    assert calls == 2
    executor.execute(project)
    assert calls == 2

    _write_image(source, (20, 200, 80, 255))
    affected = update_node_parameters(
        project,
        project.nodes[0].node_id,
        {"path": str(source)},
    )
    assert affected == {node.node_id for node in project.nodes}
    assert all(node.status == NodeStatus.STALE for node in project.nodes)
    executor.execute(project)
    assert calls == 4
    assert len(list((tmp_path / "outputs").glob("*.png"))) == 2


def test_graph_executes_real_composite_pipeline(tmp_path) -> None:
    source = tmp_path / "source.png"
    _write_image(source, (80, 120, 200, 255))
    output_dir = tmp_path / "composite-output"

    reader = GraphNode(
        kind="image_read",
        title="Read",
        parameters={"path": str(source)},
        position_x=100,
        position_y=100,
    )
    transform = GraphNode(
        kind="image_transform",
        title="Transform",
        parameters={"scale_x": "1.10", "scale_y": "1.10", "rotation": "12.0", "offset_x": "0.0", "offset_y": "0.0"},
        position_x=260,
        position_y=100,
    )
    grade = GraphNode(
        kind="image_grade",
        title="Grade",
        parameters={"brightness": "8.0", "contrast": "1.2", "saturation": "1.3", "gamma": "1.0"},
        position_x=420,
        position_y=100,
    )
    blur = GraphNode(
        kind="image_blur",
        title="Blur",
        parameters={"radius": "2.0"},
        position_x=580,
        position_y=100,
    )
    merge = GraphNode(
        kind="image_merge",
        title="Merge",
        parameters={"mode": "normal", "opacity": "0.65"},
        position_x=740,
        position_y=100,
    )
    write = GraphNode(
        kind="image_write",
        title="Write",
        parameters={"output_directory": str(output_dir), "filename_prefix": "cinematic"},
        position_x=900,
        position_y=100,
    )
    project = GraphProject(
        name="Composite test",
        nodes=[reader, transform, grade, blur, merge, write],
        connections=[
            GraphConnection(
                source_node_id=reader.node_id,
                source_socket="image",
                destination_node_id=transform.node_id,
                destination_socket="image",
            ),
            GraphConnection(
                source_node_id=transform.node_id,
                source_socket="image",
                destination_node_id=grade.node_id,
                destination_socket="image",
            ),
            GraphConnection(
                source_node_id=grade.node_id,
                source_socket="image",
                destination_node_id=blur.node_id,
                destination_socket="image",
            ),
            GraphConnection(
                source_node_id=reader.node_id,
                source_socket="image",
                destination_node_id=merge.node_id,
                destination_socket="background",
            ),
            GraphConnection(
                source_node_id=blur.node_id,
                source_socket="image",
                destination_node_id=merge.node_id,
                destination_socket="foreground",
            ),
            GraphConnection(
                source_node_id=merge.node_id,
                source_socket="image",
                destination_node_id=write.node_id,
                destination_socket="image",
            ),
        ],
    )

    results = GraphExecutor(output_root=tmp_path / "cache").execute(project)
    assert results[write.node_id]["width"] == 32
    assert results[write.node_id]["height"] == 24
    assert Path(results[write.node_id]["file_path"]).is_file()
    assert all(node.status == NodeStatus.COMPLETED for node in project.nodes)


def test_graph_rejects_cycles_and_invalid_connections() -> None:
    first_copy = GraphNode(kind="image_copy", title="Copy A")
    second_copy = GraphNode(kind="image_copy", title="Copy B")
    project = GraphProject(
        nodes=[first_copy, second_copy],
        connections=[
            {
                "source_node_id": first_copy.node_id,
                "source_socket": "image",
                "destination_node_id": second_copy.node_id,
                "destination_socket": "image",
            },
        ],
    )

    with pytest.raises(ValueError, match="cycle"):
        connect_nodes(
            project,
            second_copy.node_id,
            "image",
            first_copy.node_id,
            "image",
        )
    reader = GraphNode(kind="image_read", title="Read")
    invalid_project = GraphProject(nodes=[reader, first_copy])
    with pytest.raises(ValueError, match="unknown"):
        connect_nodes(invalid_project, reader.node_id, "missing", first_copy.node_id, "image")


def test_parameter_edit_invalidates_only_downstream_nodes(tmp_path) -> None:
    source = tmp_path / "source.png"
    _write_image(source)
    project = _configured_graph(source, tmp_path / "outputs")
    GraphExecutor(output_root=tmp_path / "cache").execute(project)
    reader, copier = project.nodes

    affected = update_node_parameters(
        project,
        copier.node_id,
        {"output_directory": str(tmp_path / "outputs-v2")},
    )

    assert affected == {copier.node_id}
    assert reader.status == NodeStatus.COMPLETED
    assert copier.status == NodeStatus.STALE
    assert reader.cache_key is not None
    assert copier.cache_key is None


def test_graph_fails_with_actionable_error_for_missing_image(tmp_path) -> None:
    project = _configured_graph(tmp_path / "missing.png", tmp_path / "outputs")

    with pytest.raises(GraphExecutionError, match="does not exist"):
        GraphExecutor(output_root=tmp_path / "cache").execute(project)

    assert project.nodes[0].status == NodeStatus.FAILED
    assert "does not exist" in project.nodes[0].error
    assert project.nodes[1].status == NodeStatus.WAITING


def test_selected_execution_runs_dependencies_and_disabled_copy_bypasses(tmp_path) -> None:
    source = tmp_path / "source.png"
    _write_image(source)
    project = _configured_graph(source, tmp_path / "outputs")
    reader, copier = project.nodes
    copier.disabled = True

    results = GraphExecutor(output_root=tmp_path / "cache").execute(
        project,
        selected_node_ids={copier.node_id},
    )

    assert set(results) == {reader.node_id, copier.node_id}
    assert reader.status == NodeStatus.COMPLETED
    assert copier.status == NodeStatus.DISABLED
    assert results[copier.node_id]["file_path"] == str(source.resolve())
    assert not (tmp_path / "outputs").exists()


def test_graph_store_migrates_version_zero_node_execution_fields(tmp_path) -> None:
    path = tmp_path / "old.aipgraph"
    reader = GraphNode(kind="image_read", title="Read")
    copier = GraphNode(kind="image_copy", title="Copy")
    payload = GraphProject(nodes=[reader, copier]).model_dump(mode="json")
    payload["schema_version"] = 0
    for node in payload["nodes"]:
        for field in ("status", "cache_key", "output_metadata", "error"):
            del node[field]
    path.write_text(json.dumps(payload), encoding="utf-8")

    migrated = GraphProjectStore().load(path)

    assert migrated.schema_version == 1
    assert all(node.status == NodeStatus.READY for node in migrated.nodes)


def test_graph_rejects_unsupported_node_parameters_and_versions() -> None:
    with pytest.raises(ValueError, match="unsupported parameters"):
        GraphProject(
            nodes=[
                GraphNode(
                    kind="image_read",
                    title="Read",
                    parameters={"path": "image.png", "unsupported": "value"},
                )
            ]
        )
    with pytest.raises(ValueError, match="unsupported node implementation version"):
        GraphProject(nodes=[GraphNode(kind="image_read", title="Read", version=2)])
