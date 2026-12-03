from __future__ import annotations

import hmac
import json
import logging
import os
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from pydantic import ValidationError

from ai_production_pipeline_studio.config import AppSettings
from ai_production_pipeline_studio.diagnostics import collect_diagnostics
from ai_production_pipeline_studio.engine import TaskEngine
from ai_production_pipeline_studio.secure_store import CredentialStore
from ai_production_pipeline_studio.storage import TaskStore
from ai_production_pipeline_studio.tasks import ProductionTask

logger = logging.getLogger(__name__)
_MAX_REQUEST_BYTES = 32_768


class _ExclusiveHTTPServer(ThreadingHTTPServer):
    # On Windows, address reuse lets a second process silently bind the same port.
    allow_reuse_address = os.name != "nt"


class LocalStudioApi:
    """Authenticated loopback-only API used by the companion VS Code extension."""

    def __init__(
        self,
        settings: AppSettings,
        store: TaskStore,
        engine: TaskEngine,
        *,
        port: int = 8765,
    ) -> None:
        self.settings = settings
        self.store = store
        self.engine = engine
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._port = port
        self._token: str | None = None

    @property
    def base_url(self) -> str:
        if self._httpd is None:
            return f"http://127.0.0.1:{self._port}"
        return f"http://127.0.0.1:{self._httpd.server_port}"

    @property
    def token(self) -> str:
        if self._token is None:
            path = self.settings.data_dir / "credentials.dpapi"
            self._token = CredentialStore(path).get_or_create_secret("local_api_token")
        return self._token

    def start(self) -> None:
        if self._httpd is not None:
            return
        token = self.token
        api = self

        class RequestHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                api._handle(self, "GET", token)

            def do_POST(self) -> None:
                api._handle(self, "POST", token)

            def log_message(self, _format: str, *_args: object) -> None:
                del _format, _args
                logger.debug("Local API request completed")

        try:
            self._httpd = _ExclusiveHTTPServer(("127.0.0.1", self._port), RequestHandler)
        except OSError:
            self._httpd = None
            raise
        self._httpd.daemon_threads = True
        self._thread = threading.Thread(
            target=self._httpd.serve_forever,
            name="studio-local-api",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        if self._httpd is None:
            return
        httpd, self._httpd = self._httpd, None
        httpd.shutdown()
        httpd.server_close()
        if self._thread is not None:
            self._thread.join(timeout=3)
        self._thread = None

    def _handle(self, request: BaseHTTPRequestHandler, method: str, token: str) -> None:
        if not hmac.compare_digest(
            request.headers.get("Authorization", ""),
            f"Bearer {token}",
        ):
            self._send_json(request, HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized"})
            return
        parsed = urlsplit(request.path)
        try:
            if method == "GET":
                status, result = self._get(parsed.path, parse_qs(parsed.query))
            else:
                body = self._read_body(request)
                status, result = self._post(parsed.path, body)
        except ValidationError as exc:
            status, result = (
                HTTPStatus.BAD_REQUEST,
                {
                    "error": "Invalid task data",
                    # Context holds exception objects, which are not JSON serializable.
                    "details": exc.errors(include_input=False, include_context=False),
                },
            )
        except (TypeError, ValueError, KeyError) as exc:
            status, result = HTTPStatus.BAD_REQUEST, {"error": str(exc)}
        except Exception:
            logger.exception("Local API request failed")
            status, result = (
                HTTPStatus.INTERNAL_SERVER_ERROR,
                {"error": "The local Studio API could not complete the request."},
            )
        self._send_json(request, status, result)

    def _get(
        self,
        path: str,
        query: dict[str, list[str]],
    ) -> tuple[HTTPStatus, dict[str, Any]]:
        if path == "/v1/health":
            return HTTPStatus.OK, {"status": "ok"}
        if path == "/v1/diagnostics":
            return HTTPStatus.OK, collect_diagnostics(self.settings, self.store)
        if path == "/v1/tasks":
            limit_value = query.get("limit", ["100"])[0]
            try:
                limit = int(limit_value)
            except ValueError as exc:
                raise ValueError("Task limit must be an integer.") from exc
            return HTTPStatus.OK, {
                "tasks": [task.model_dump(mode="json") for task in self.store.list_tasks(limit)]
            }
        parts = path.strip("/").split("/")
        if len(parts) == 3 and parts[:2] == ["v1", "tasks"]:
            task_id = unquote(parts[2])
            task = self.store.get_task(task_id)
            if task is None:
                return HTTPStatus.NOT_FOUND, {"error": "Task not found"}
            return HTTPStatus.OK, {
                "task": task.model_dump(mode="json"),
                "events": self.store.list_events(task_id),
            }
        return HTTPStatus.NOT_FOUND, {"error": "Endpoint not found"}

    def _post(
        self,
        path: str,
        body: dict[str, Any],
    ) -> tuple[HTTPStatus, dict[str, Any]]:
        if path == "/v1/tasks":
            allowed = {
                "title",
                "description",
                "kind",
                "positive_prompt",
                "negative_prompt",
                "project_root",
                "dependencies",
            }
            unknown = set(body) - allowed
            if unknown:
                raise ValueError(f"Unknown task fields: {', '.join(sorted(unknown))}")
            task = ProductionTask.model_validate(body)
            self._validate_project_root(task.project_root)
            self.store.add_task(task)
            self.engine.wake()
            return HTTPStatus.CREATED, {"task": task.model_dump(mode="json")}
        parts = path.strip("/").split("/")
        if len(parts) == 4 and parts[:2] == ["v1", "tasks"]:
            task_id = unquote(parts[2])
            action = parts[3]
            if body:
                raise ValueError("This action does not accept a request body.")
            if action == "cancel":
                self.engine.cancel(task_id)
                return HTTPStatus.OK, {"task": self._task_payload(task_id)}
            if action == "retry":
                self.engine.retry(task_id)
                return HTTPStatus.OK, {"task": self._task_payload(task_id)}
        return HTTPStatus.NOT_FOUND, {"error": "Endpoint not found"}

    def _validate_project_root(self, project_root: Path | None) -> None:
        if project_root is None:
            return
        candidate = project_root.expanduser().resolve()
        for configured_root in self.settings.project_roots:
            allowed_root = configured_root.expanduser().resolve()
            if candidate == allowed_root or allowed_root in candidate.parents:
                if candidate.is_dir():
                    return
                raise ValueError("The selected project root is not an existing directory.")
        raise ValueError("Project root is outside the configured allowed project roots.")

    def _task_payload(self, task_id: str) -> dict[str, Any]:
        task = self.store.get_task(task_id)
        if task is None:
            raise KeyError(f"Unknown task: {task_id}")
        return task.model_dump(mode="json")

    @staticmethod
    def _read_body(request: BaseHTTPRequestHandler) -> dict[str, Any]:
        length_header = request.headers.get("Content-Length")
        if length_header is None:
            raise ValueError("Content-Length is required.")
        try:
            length = int(length_header)
        except ValueError as exc:
            raise ValueError("Content-Length must be an integer.") from exc
        if length < 0 or length > _MAX_REQUEST_BYTES:
            raise ValueError(f"Request body must not exceed {_MAX_REQUEST_BYTES} bytes.")
        raw_body = request.rfile.read(length)
        try:
            payload = json.loads(raw_body)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise ValueError("Request body must contain valid JSON.") from exc
        if not isinstance(payload, dict):
            raise TypeError("Request body must be a JSON object.")
        return payload

    @staticmethod
    def _send_json(
        request: BaseHTTPRequestHandler,
        status: HTTPStatus,
        payload: dict[str, Any],
    ) -> None:
        content = json.dumps(payload, ensure_ascii=True).encode("utf-8")
        request.send_response(status)
        request.send_header("Content-Type", "application/json; charset=utf-8")
        request.send_header("Content-Length", str(len(content)))
        request.send_header("Cache-Control", "no-store")
        request.end_headers()
        request.wfile.write(content)
