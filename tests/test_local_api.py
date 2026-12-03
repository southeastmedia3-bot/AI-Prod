import json
import os
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QMessageBox, QPushButton

from ai_production_pipeline_studio.config import AppSettings
from ai_production_pipeline_studio.desktop import StudioWindow
from ai_production_pipeline_studio.engine import TaskEngine
from ai_production_pipeline_studio.local_api import LocalStudioApi
from ai_production_pipeline_studio.secure_store import CredentialStore
from ai_production_pipeline_studio.storage import TaskStore
from ai_production_pipeline_studio.tasks import TaskStatus


def _request(api: LocalStudioApi, token: str, path: str, *, payload=None, auth=True):
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    headers = {"Authorization": f"Bearer {token}"} if auth else {}
    if data is not None:
        headers["Content-Type"] = "application/json"
    request = Request(f"{api.base_url}{path}", data=data, headers=headers)
    with urlopen(request, timeout=2) as response:
        return response.status, json.loads(response.read())


def test_local_api_requires_token_and_submits_persisted_tasks(tmp_path) -> None:
    settings = AppSettings(data_dir=tmp_path / "data")
    store = TaskStore(tmp_path / "studio.sqlite3")
    engine = TaskEngine(store, settings)
    api = LocalStudioApi(settings, store, engine, port=0)
    api._token = "test-token"
    api.start()
    try:
        with pytest.raises(HTTPError) as error:
            _request(api, "", "/v1/health", auth=False)
        assert error.value.code == 401

        status, response = _request(
            api,
            "test-token",
            "/v1/tasks",
            payload={
                "title": "Extension-created task",
                "description": "Review this shot",
            },
        )
        assert status == 201
        task_id = response["task"]["task_id"]
        persisted = store.get_task(task_id)
        assert persisted is not None
        assert persisted.title == "Extension-created task"

        status, response = _request(api, "test-token", f"/v1/tasks/{task_id}")
        assert status == 200
        assert response["task"]["status"] == "pending"
        assert response["events"] == []

        status, response = _request(
            api,
            "test-token",
            f"/v1/tasks/{task_id}/cancel",
            payload={},
        )
        assert status == 200
        assert response["task"]["status"] == TaskStatus.CANCELLED.value
    finally:
        api.stop()


def test_local_api_rejects_unknown_task_fields(tmp_path) -> None:
    settings = AppSettings(data_dir=tmp_path / "data")
    store = TaskStore(tmp_path / "studio.sqlite3")
    engine = TaskEngine(store, settings)
    api = LocalStudioApi(settings, store, engine, port=0)
    api._token = "test-token"
    api.start()
    try:
        with pytest.raises(HTTPError) as error:
            _request(
                api,
                "test-token",
                "/v1/tasks",
                payload={"title": "Invalid", "task_id": "caller-controlled"},
            )
        assert error.value.code == 400
        assert store.list_tasks() == []
    finally:
        api.stop()


@pytest.mark.skipif(os.name != "nt", reason="Windows DPAPI is required")
def test_credential_store_encrypts_and_persists_secrets(tmp_path) -> None:
    path = tmp_path / "credentials.dpapi"
    store = CredentialStore(path)
    token = store.get_or_create_secret("local_api_token")

    assert token
    assert token.encode("ascii") not in path.read_bytes()
    assert CredentialStore(path).get_secret("local_api_token") == token


def test_copy_token_action(tmp_path) -> None:
    application = QApplication.instance() or QApplication([])
    window = StudioWindow(AppSettings(data_dir=tmp_path), start_services=False)
    with patch(
        "ai_production_pipeline_studio.desktop.QMessageBox.information",
        return_value=QMessageBox.StandardButton.Ok,
    ):
        next(
            button
            for button in window.findChildren(QPushButton)
            if button.property("action_id") == "integration.copy_token"
        ).click()

    token = QApplication.clipboard().text()
    assert token
    assert window.local_api.token == token
    assert window.action_registry.last_outcome is not None
    assert window.action_registry.last_outcome["action_id"] == "integration.copy_token"
    application.processEvents()
    window.close()
