import json
import os
from unittest.mock import patch

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QFormLayout, QLineEdit, QPushButton, QTabWidget

from ai_production_pipeline_studio.config import AppSettings

from ai_production_pipeline_studio.desktop import StudioWindow
from ai_production_pipeline_studio.graph import NodeStatus
from ai_production_pipeline_studio.graph_editor import GraphEditorDialog, GraphNodeItem


@pytest.fixture(scope="module")
def application():
    return QApplication.instance() or QApplication([])


def test_graph_editor_builds_canvas_and_updates_inspector(application, tmp_path) -> None:
    dialog = GraphEditorDialog(tmp_path)
    reader, copier = dialog.project.nodes
    assert reader.parameters == {"path": ""}
    assert copier.parameters["output_directory"] == str(dialog.output_root)
    reader_item = dialog.scene.node_items[reader.node_id]
    assert isinstance(reader_item, GraphNodeItem)

    reader_item.setSelected(True)
    assert dialog.inspector_title.text() == "Image Read"
    path_row = dialog.parameter_form.itemAt(0, QFormLayout.FieldRole).widget()
    path_field = path_row.findChild(QLineEdit)
    browse_button = path_row.findChild(QPushButton)
    assert path_field is not None
    assert browse_button is not None
    assert path_field.text() == ""

    image_path = tmp_path / "source.png"
    with patch(
        "PySide6.QtWidgets.QFileDialog.getOpenFileName",
        return_value=(str(image_path), ""),
    ):
        browse_button.click()

    assert reader.parameters["path"] == str(image_path)
    dialog._select_node(reader.node_id)
    path_row = dialog.parameter_form.itemAt(0, QFormLayout.FieldRole).widget()
    path_field = path_row.findChild(QLineEdit)
    assert path_field is not None
    typed_path = tmp_path / "typed-source.png"
    path_field.setText(str(typed_path))
    path_field.editingFinished.emit()
    assert reader.parameters["path"] == str(typed_path)
    assert reader.status == NodeStatus.STALE
    assert copier.status == NodeStatus.STALE
    dialog.scene.clearSelection()
    dialog._select_node(copier.node_id)
    output_row = dialog.parameter_form.itemAt(0, QFormLayout.FieldRole).widget()
    output_field = output_row.findChild(QLineEdit)
    output_browse_button = output_row.findChild(QPushButton)
    assert output_field is not None
    assert output_browse_button is not None
    output_directory = tmp_path / "selected-output"
    with patch(
        "PySide6.QtWidgets.QFileDialog.getExistingDirectory",
        return_value=str(output_directory),
    ):
        output_browse_button.click()
    assert copier.parameters["output_directory"] == str(output_directory)
    dialog.scene.clearSelection()
    dialog._select_node(copier.node_id)
    output_row = dialog.parameter_form.itemAt(0, QFormLayout.FieldRole).widget()
    output_field = output_row.findChild(QLineEdit)
    assert output_field is not None
    typed_output_directory = tmp_path / "typed-output"
    output_field.setText(str(typed_output_directory))
    output_field.editingFinished.emit()
    assert copier.parameters["output_directory"] == str(typed_output_directory)
    assert len(dialog.scene.node_items) == 2
    assert len(dialog.project.connections) == 1
    dialog.is_dirty = False
    dialog.close()


def test_graph_editor_toolbar_actions(application, tmp_path) -> None:
    from ai_production_pipeline_studio.actions import ActionRegistry

    registry = ActionRegistry()
    dialog = GraphEditorDialog(tmp_path, action_registry=registry)
    dialog.toolbar_buttons["graph.node.add.image_read"].click()

    assert len(dialog.project.nodes) == 3
    assert registry.last_outcome is not None
    assert registry.last_outcome["action_id"] == "graph.node.add.image_read"
    assert registry.last_outcome["status"] == "completed"
    dialog.is_dirty = False
    dialog.close()


def test_workspace_tabs_are_wired_or_disabled(application, tmp_path) -> None:
    window = StudioWindow(AppSettings(data_dir=tmp_path), start_services=False)
    window.show()
    application.processEvents()

    audit = window.action_registry.audit(window)
    assert audit["unattached_enabled_controls"] == []
    assert audit["actions_without_registered_handler"] == []
    assert audit["actions_without_tests"] == []
    specs_by_id = {spec.action_id: spec for spec in window.action_registry.specs()}
    assert specs_by_id["workspace.select_mode"].test_ids == (
        "tests/test_graph_editor.py::test_workspace_tabs_are_wired_or_disabled",
    )
    window.write_action_registry()
    assert (tmp_path / "action_registry.json").is_file()
    matrix = json.loads((tmp_path / "control_wiring_matrix.json").read_text(encoding="utf-8"))
    assert matrix["unattached_enabled_controls"] == []

    window._write_integration_capabilities(
        {
            "blender": "Not found. Configure the Blender executable path.",
            "comfyui_category": "connection_refused",
            "comfyui_status": "Connection refused",
            "ffmpeg": {"connected": False, "status": "not_found"},
            "ffprobe": {"connected": False, "status": "not_found"},
        }
    )
    capabilities = json.loads(
        (tmp_path / "integration_capabilities.json").read_text(encoding="utf-8")
    )
    assert capabilities["comfyui_api"]["status"] == "BLOCKED"
    assert capabilities["video_graph_import"]["status"] == "BLOCKED"
    assert capabilities["comfyui_storyboard_generation"]["status"] == "BLOCKED"
    workflow_tabs = next(tabs for tabs in window.findChildren(QTabWidget) if tabs.count() == 5)
    assert [workflow_tabs.isTabEnabled(index) for index in range(5)] == [
        True,
        False,
        False,
        False,
        True,
    ]
    window.close()


def test_main_window_graph_menu_routes_save_and_open(application, tmp_path) -> None:
    window = StudioWindow(AppSettings(data_dir=tmp_path), start_services=False)
    window.new_graph_action.trigger()
    graph = window.graph_editor
    assert graph is not None
    assert graph.isVisible()
    assert window.save_graph_action.isEnabled()

    graph.toolbar_buttons["graph.node.add.image_read"].click()
    assert len(graph.project.nodes) == 3

    project_path = tmp_path / "projects" / "ui-acceptance.aipgraph"
    with patch(
        "ai_production_pipeline_studio.graph_editor.QFileDialog.getSaveFileName",
        return_value=(str(project_path), ""),
    ):
        graph.toolbar_buttons["graph.project.save_as"].click()

    assert project_path.is_file()
    saved_node_count = len(graph.project.nodes)
    with patch(
        "ai_production_pipeline_studio.graph_editor.QFileDialog.getOpenFileName",
        return_value=(str(project_path), ""),
    ):
        window.open_graph_action.trigger()

    assert len(graph.project.nodes) == saved_node_count
    assert graph.project_path == project_path.resolve()
    assert window.action_registry.last_outcome is not None
    assert window.action_registry.last_outcome["action_id"] == "project.open_graph"
    graph.is_dirty = False
    graph.close()
    window.close()


def test_recent_projects_menu_opens_selected_file(application, tmp_path) -> None:
    window = StudioWindow(AppSettings(data_dir=tmp_path), start_services=False)
    window.show()
    application.processEvents()

    window.new_graph_action.trigger()
    assert window.graph_editor is not None
    project_path = tmp_path / "projects" / "recent-menu.aipgraph"
    with patch(
        "ai_production_pipeline_studio.graph_editor.QFileDialog.getSaveFileName",
        return_value=(str(project_path), ""),
    ):
        window.save_graph_action.trigger()
    assert project_path.is_file()

    entry_action = next(
        action
        for action in window.recent_projects_menu.actions()
        if not action.isSeparator() and (action.text() or "").startswith("recent-menu")
    )

    # Reset to a fresh graph so opening the recent file is observable.
    window.new_graph_action.trigger()
    assert window.graph_editor.project_path is None

    with patch("PySide6.QtWidgets.QMessageBox.information"), patch(
        "PySide6.QtWidgets.QMessageBox.warning"
    ):
        entry_action.trigger()
    assert window.graph_editor.project_path == project_path.resolve()
    window.close()


def test_recent_projects_panel_opens_selected_file(application, tmp_path) -> None:
    window = StudioWindow(AppSettings(data_dir=tmp_path), start_services=False)
    window.show()
    application.processEvents()

    window.new_graph_action.trigger()
    assert window.graph_editor is not None
    project_path = tmp_path / "projects" / "recent-panel.aipgraph"
    with patch(
        "ai_production_pipeline_studio.graph_editor.QFileDialog.getSaveFileName",
        return_value=(str(project_path), ""),
    ):
        window.save_graph_action.trigger()
    assert project_path.is_file()

    tree = window.recent_projects_tree
    entry_item = next(
        tree.topLevelItem(index)
        for index in range(tree.topLevelItemCount())
        if "recent-panel" in tree.topLevelItem(index).text(0)
    )
    tree.setCurrentItem(entry_item)

    # Reset to a fresh graph so opening the recent file is observable.
    window.new_graph_action.trigger()
    assert window.graph_editor.project_path is None

    open_button = next(
        button
        for button in window.findChildren(QPushButton)
        if button.text() == "Open selected project"
    )
    with patch("PySide6.QtWidgets.QMessageBox.information") as info, patch(
        "PySide6.QtWidgets.QMessageBox.warning"
    ):
        open_button.click()
    assert info.call_count == 0
    assert window.graph_editor.project_path == project_path.resolve()
    window.close()


def test_clear_recent_projects_menu_action(application, tmp_path) -> None:
    window = StudioWindow(AppSettings(data_dir=tmp_path), start_services=False)
    window.show()
    application.processEvents()

    project_path = tmp_path / "projects" / "recent-clear.aipgraph"
    window.record_recent_project(project_path)

    assert any(
        not action.isSeparator() and (action.text() or "").startswith("recent-clear")
        for action in window.recent_projects_menu.actions()
    )
    assert window.recent_projects_tree.topLevelItemCount() == 1

    with patch("PySide6.QtWidgets.QMessageBox.information"):
        window.clear_recent_action.trigger()

    assert window.recent_projects.list() == []
    remaining = [
        action.text()
        for action in window.recent_projects_menu.actions()
        if not action.isSeparator()
    ]
    assert remaining == ["Clear recent projects"]
    tree = window.recent_projects_tree
    assert tree.topLevelItemCount() == 1
    assert tree.topLevelItem(0).text(0) == "No recent graph projects yet."
    window.close()
