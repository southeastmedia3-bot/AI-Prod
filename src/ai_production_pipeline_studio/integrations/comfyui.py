from __future__ import annotations

import copy
import errno
import json
import logging
import math
import os
import re
import socket
import subprocess
import tempfile
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

logger = logging.getLogger(__name__)


class ComfyUIConnectionError(RuntimeError):
    def __init__(self, message: str, *, category: str = "invalid_response") -> None:
        super().__init__(message)
        self.category = category


class ComfyUIUnavailableError(ComfyUIConnectionError):
    pass


@dataclass(frozen=True)
class ComfyUIHealth:
    connected: bool
    detail: str
    device_count: int = 0


class ComfyJobState(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    INTERRUPTED = "interrupted"
    FAILED = "failed"


@dataclass(frozen=True)
class PromptInputBinding:
    node_id: str
    input_name: str


@dataclass(frozen=True)
class ComfyWorkflowSpec:
    workflow: dict[str, object]
    positive_prompt: PromptInputBinding
    negative_prompt: PromptInputBinding | None = None
    output_type: str = "image"
    seed_input: PromptInputBinding | None = None
    frame_count_input: PromptInputBinding | None = None
    frame_rate_input: PromptInputBinding | None = None
    generation_frame_rate: float | None = None
    profile_family: str | None = None
    profile_quality: str | None = None
    # Where the file name of a start picture goes, for image-guided workflows.
    image_input: PromptInputBinding | None = None
    # Set when the model only renders frame counts of the form n * step + 1.
    frame_count_step: int | None = None
    # A task's negative prompt is added to the workflow's own instead of replacing it.
    append_negative: bool = False
    # Synthesize in-between frames, rather than repeat them, when raising the frame rate.
    interpolate_frames: bool = False
    # A profile family stem whose picture-started shots should use this workflow.
    start_picture_for: str | None = None
    # An image workflow whose pictures video shots may start from.
    makes_start_pictures: bool = False
    # The workflow itself puts in-between frames in: n rendered frames leave it as
    # (n - 1) * multiplier + 1 frames at multiplier times the generation frame rate.
    output_frame_multiplier: int = 1


@dataclass(frozen=True)
class ComfyJobUpdate:
    prompt_id: str
    state: ComfyJobState
    detail: str
    progress: int


@dataclass(frozen=True)
class ComfyOutput:
    metadata: dict[str, str]
    source_name: str
    local_path: Path


@dataclass(frozen=True)
class ComfyWorkflowResult:
    prompt_id: str
    outputs: list[ComfyOutput]


def load_workflow_spec(path: Path) -> ComfyWorkflowSpec:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ComfyUIConnectionError(
            f"Could not load ComfyUI workflow file {path}: {exc}",
            category="invalid_workflow",
        ) from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("workflow"), dict):
        raise ComfyUIConnectionError(
            "Workflow file must contain an API-format 'workflow' object.",
            category="invalid_workflow",
        )
    mappings = payload.get("prompt_inputs")
    if not isinstance(mappings, dict):
        raise ComfyUIConnectionError(
            "Workflow file must define explicit prompt_inputs mappings.",
            category="invalid_workflow",
        )
    positive = _parse_prompt_binding(mappings.get("positive"), "positive")
    negative_raw = mappings.get("negative")
    negative = _parse_prompt_binding(negative_raw, "negative") if negative_raw is not None else None
    seed_raw = payload.get("seed_input")
    seed_input = _parse_prompt_binding(seed_raw, "seed") if seed_raw is not None else None
    generation_frame_rate = payload.get("generation_frame_rate")
    if generation_frame_rate is not None and (
        isinstance(generation_frame_rate, bool)
        or not isinstance(generation_frame_rate, (int, float))
        or not math.isfinite(generation_frame_rate)
        or generation_frame_rate <= 0
    ):
        raise ComfyUIConnectionError(
            "Workflow generation_frame_rate must be a positive finite number.",
            category="invalid_workflow",
        )
    output_type = payload.get("output_type", "image")
    if not isinstance(output_type, str) or output_type not in {"image", "video"}:
        raise ComfyUIConnectionError(
            "Workflow output_type must be either 'image' or 'video'.",
            category="invalid_workflow",
        )
    video_inputs = payload.get("video_inputs")
    frame_count_input = None
    frame_rate_input = None
    if output_type == "video":
        if not isinstance(video_inputs, dict):
            raise ComfyUIConnectionError(
                "Video workflows must define frame-count and frame-rate input mappings.",
                category="invalid_workflow",
            )
        frame_count_input = _parse_prompt_binding(
            video_inputs.get("frame_count"),
            "video frame-count",
        )
        frame_rate_input = _parse_prompt_binding(
            video_inputs.get("frame_rate"),
            "video frame-rate",
        )
        if frame_count_input == frame_rate_input:
            raise ComfyUIConnectionError(
                "Video frame-count and frame-rate mappings must target different inputs.",
                category="invalid_workflow",
            )
    profile_family, profile_quality = _parse_profile(payload.get("profile"))
    image_raw = payload.get("image_input")
    image_input = _parse_prompt_binding(image_raw, "start image") if image_raw is not None else None
    frame_count_step = payload.get("frame_count_step")
    if frame_count_step is not None and (
        type(frame_count_step) is not int or frame_count_step <= 0
    ):
        raise ComfyUIConnectionError(
            "Workflow frame_count_step must be a positive integer.",
            category="invalid_workflow",
        )
    negative_mode = payload.get("negative_mode", "replace")
    if negative_mode not in ("replace", "append"):
        raise ComfyUIConnectionError(
            "Workflow negative_mode must be either 'replace' or 'append'.",
            category="invalid_workflow",
        )
    interpolate_frames = payload.get("interpolate_frames", False)
    if type(interpolate_frames) is not bool:
        raise ComfyUIConnectionError(
            "Workflow interpolate_frames must be true or false.",
            category="invalid_workflow",
        )
    start_picture_for = payload.get("start_picture_for")
    if start_picture_for is not None and (
        not isinstance(start_picture_for, str) or not start_picture_for or image_input is None
    ):
        raise ComfyUIConnectionError(
            "Workflow start_picture_for must be a profile name on a workflow with an image_input.",
            category="invalid_workflow",
        )
    makes_start_pictures = payload.get("makes_start_pictures", False)
    if type(makes_start_pictures) is not bool or (makes_start_pictures and output_type != "image"):
        raise ComfyUIConnectionError(
            "Workflow makes_start_pictures must be true or false, on an image workflow.",
            category="invalid_workflow",
        )
    output_frame_multiplier = payload.get("output_frame_multiplier", 1)
    if type(output_frame_multiplier) is not int or not (
        output_frame_multiplier == 1
        or (2 <= output_frame_multiplier <= 4 and generation_frame_rate is not None)
    ):
        raise ComfyUIConnectionError(
            "Workflow output_frame_multiplier must be 1 to 4, with a generation_frame_rate.",
            category="invalid_workflow",
        )
    spec = ComfyWorkflowSpec(
        payload["workflow"],
        positive,
        negative,
        output_type,
        seed_input,
        frame_count_input,
        frame_rate_input,
        float(generation_frame_rate) if generation_frame_rate is not None else None,
        profile_family,
        profile_quality,
        image_input,
        frame_count_step,
        negative_mode == "append",
        interpolate_frames,
        start_picture_for,
        makes_start_pictures,
        output_frame_multiplier,
    )
    nodes = _validate_api_workflow(spec.workflow)
    _validate_binding_in_workflow(nodes, positive, "positive")
    if negative is not None:
        _validate_binding_in_workflow(nodes, negative, "negative")
    if seed_input is not None:
        _validate_integer_binding_in_workflow(nodes, seed_input, "seed")
    if image_input is not None:
        _validate_binding_in_workflow(nodes, image_input, "start image")
    if frame_count_input is not None:
        _validate_integer_binding_in_workflow(nodes, frame_count_input, "video frame-count")
    if frame_rate_input is not None:
        _validate_numeric_binding_in_workflow(nodes, frame_rate_input, "video frame-rate")
    return spec


def _parse_profile(value: object) -> tuple[str | None, str | None]:
    """Read the optional marker that groups the quality versions of one workflow."""
    if value is None:
        return None, None
    family = value.get("family") if isinstance(value, dict) else None
    quality = value.get("quality") if isinstance(value, dict) else None
    if not isinstance(family, str) or not family or quality not in {"draft", "standard", "full"}:
        raise ComfyUIConnectionError(
            "Workflow profile needs a family name and a quality of 'draft', 'standard' "
            "or 'full'.",
            category="invalid_workflow",
        )
    return family, quality


def renderable_frame_count(spec: ComfyWorkflowSpec, frames: int) -> int:
    """Round a frame count up to one the model renders without dropping frames."""
    step = spec.frame_count_step
    if step is None:
        return frames
    return -(-(frames - 1) // step) * step + 1


def combined_negative_prompt(spec: ComfyWorkflowSpec, extra: str) -> str:
    """Return the negative prompt to submit for a task that supplies its own."""
    binding = spec.negative_prompt
    if not spec.append_negative or binding is None:
        return extra
    node = spec.workflow.get(binding.node_id)
    inputs = node.get("inputs") if isinstance(node, dict) else None
    default = inputs.get(binding.input_name) if isinstance(inputs, dict) else None
    if not isinstance(default, str) or not default.strip():
        return extra
    return f"{default}, {extra}"


def describe_render_settings(spec: ComfyWorkflowSpec) -> str:
    """Summarize the resolution and sampling steps declared in a workflow."""
    size = steps = None
    for node in spec.workflow.values():
        inputs = node.get("inputs") if isinstance(node, dict) else None
        if not isinstance(inputs, dict):
            continue
        width, height = inputs.get("width"), inputs.get("height")
        if size is None and type(width) is int and type(height) is int:
            size = f"{width}x{height}"
        if steps is None and type(inputs.get("steps")) is int:
            steps = f"{inputs['steps']} steps"
    parts = [part for part in (size, steps) if part]
    label = ", ".join(parts) or "settings not declared"
    if spec.profile_quality:
        return f"{spec.profile_quality.capitalize()} ({label})"
    return label


def _parse_prompt_binding(value: object, label: str) -> PromptInputBinding:
    if not isinstance(value, dict):
        raise ComfyUIConnectionError(
            f"Workflow file needs an explicit {label} prompt node_id and input mapping.",
            category="invalid_workflow",
        )
    node_id = value.get("node_id")
    input_name = value.get("input")
    if (
        not isinstance(node_id, str)
        or not node_id
        or not isinstance(input_name, str)
        or not input_name
    ):
        raise ComfyUIConnectionError(
            f"Workflow {label} mapping needs non-empty node_id and input strings.",
            category="invalid_workflow",
        )
    return PromptInputBinding(node_id, input_name)


def _validate_api_workflow(workflow: object) -> dict[str, dict[str, object]]:
    if not isinstance(workflow, dict) or not workflow:
        raise ComfyUIConnectionError(
            "Workflow must be a non-empty ComfyUI API prompt object.",
            category="invalid_workflow",
        )
    validated: dict[str, dict[str, object]] = {}
    for node_id, node in workflow.items():
        if (
            not isinstance(node_id, str)
            or not isinstance(node, dict)
            or not isinstance(node.get("class_type"), str)
            or not isinstance(node.get("inputs"), dict)
        ):
            raise ComfyUIConnectionError(
                f"Workflow node {node_id!r} is missing class_type or inputs.",
                category="invalid_workflow",
            )
        validated[node_id] = node
    return validated


class ComfyUIClient:
    def __init__(self, base_url: str, timeout_seconds: float = 3.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds

    def health_check(self) -> ComfyUIHealth:
        try:
            payload = self._request_json("GET", "/system_stats")
        except HTTPError as exc:
            raise ComfyUIConnectionError(
                f"ComfyUI health endpoint returned HTTP {exc.code}: "
                f"{exc.reason or 'request rejected'}",
                category="http_error",
            ) from exc
        except (URLError, TimeoutError, OSError) as exc:
            reason = exc.reason if isinstance(exc, URLError) else exc
            category, advice = _connection_category(reason)
            raise ComfyUIUnavailableError(
                f"ComfyUI connection {category.replace('_', ' ')} at {self.base_url}: "
                f"{reason}. {advice}",
                category=category,
            ) from exc
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ComfyUIConnectionError(
                f"ComfyUI at {self.base_url} returned invalid JSON",
                category="invalid_response",
            ) from exc
        if not isinstance(payload, dict) or not isinstance(payload.get("system"), dict):
            raise ComfyUIConnectionError(
                "ComfyUI health response is missing its system information",
                category="invalid_response",
            )
        devices = payload.get("devices")
        if devices is not None and not isinstance(devices, list):
            raise ComfyUIConnectionError(
                "ComfyUI health response has an invalid devices field",
                category="invalid_response",
            )
        device_count = len(devices) if isinstance(devices, list) else 0
        return ComfyUIHealth(
            True,
            f"Connected; {device_count} device(s) reported.",
            device_count,
        )

    def validate_workflow(self, workflow: object) -> list[str]:
        nodes = _validate_api_workflow(workflow)
        registered = self._object_info()
        available = set(registered)
        return sorted(
            {node["class_type"] for node in nodes.values() if node["class_type"] not in available}
        )

    def submit_workflow(
        self,
        workflow: dict[str, object],
        *,
        positive_prompt: str | None = None,
        negative_prompt: str | None = None,
        positive_binding: PromptInputBinding | None = None,
        negative_binding: PromptInputBinding | None = None,
        seed: int | None = None,
        seed_binding: PromptInputBinding | None = None,
        frame_count: int | None = None,
        frame_count_binding: PromptInputBinding | None = None,
        frame_rate: float | None = None,
        frame_rate_binding: PromptInputBinding | None = None,
        image_name: str | None = None,
        image_binding: PromptInputBinding | None = None,
    ) -> str:
        submitted_workflow = copy.deepcopy(_validate_api_workflow(workflow))
        if (positive_prompt is None) != (positive_binding is None):
            raise ComfyUIConnectionError(
                "Positive prompt text and its explicit workflow mapping must be provided together.",
                category="invalid_workflow",
            )
        if (negative_prompt is None) != (negative_binding is None):
            raise ComfyUIConnectionError(
                "Negative prompt text and its explicit workflow mapping must be provided together.",
                category="invalid_workflow",
            )
        if (seed is None) != (seed_binding is None):
            raise ComfyUIConnectionError(
                "A generation seed and its explicit workflow mapping must be provided together.",
                category="invalid_workflow",
            )
        if seed is not None and (
            type(seed) is not int or not 0 <= seed <= 2**64 - 1
        ):
            raise ComfyUIConnectionError(
                "Generation seed must be an integer between 0 and 2^64-1.",
                category="invalid_workflow",
            )
        if (frame_count is None) != (frame_count_binding is None):
            raise ComfyUIConnectionError(
                "Video frame count and its explicit workflow mapping must be provided together.",
                category="invalid_workflow",
            )
        if frame_count is not None and (
            type(frame_count) is not int or frame_count <= 0
        ):
            raise ComfyUIConnectionError(
                "Video frame count must be a positive integer.",
                category="invalid_workflow",
            )
        if (frame_rate is None) != (frame_rate_binding is None):
            raise ComfyUIConnectionError(
                "Video frame rate and its explicit workflow mapping must be provided together.",
                category="invalid_workflow",
            )
        if frame_rate is not None and (
            isinstance(frame_rate, bool)
            or not isinstance(frame_rate, (int, float))
            or not math.isfinite(frame_rate)
            or frame_rate <= 0
        ):
            raise ComfyUIConnectionError(
                "Video frame rate must be a positive finite number.",
                category="invalid_workflow",
            )
        if (image_name is None) != (image_binding is None):
            raise ComfyUIConnectionError(
                "A start picture and its explicit workflow mapping must be provided together.",
                category="invalid_workflow",
            )
        if image_binding is not None and image_name is not None:
            _set_prompt_input(submitted_workflow, image_binding, image_name, "start image")
        if positive_binding is not None and positive_prompt is not None:
            _set_prompt_input(submitted_workflow, positive_binding, positive_prompt, "positive")
        if negative_binding is not None and negative_prompt is not None:
            _set_prompt_input(submitted_workflow, negative_binding, negative_prompt, "negative")
        if seed_binding is not None and seed is not None:
            _set_integer_input(submitted_workflow, seed_binding, seed, "seed")
        if frame_count_binding is not None and frame_count is not None:
            _set_numeric_input(
                submitted_workflow,
                frame_count_binding,
                frame_count,
                "video frame-count",
            )
        if frame_rate_binding is not None and frame_rate is not None:
            _set_numeric_input(
                submitted_workflow,
                frame_rate_binding,
                frame_rate,
                "video frame-rate",
            )
        self._validate_prompt_bindings(submitted_workflow, positive_binding, negative_binding)
        if frame_count_binding is not None:
            _validate_integer_binding_in_workflow(
                submitted_workflow,
                frame_count_binding,
                "video frame-count",
            )
        if seed_binding is not None:
            _validate_integer_binding_in_workflow(submitted_workflow, seed_binding, "seed")
        if frame_rate_binding is not None:
            _validate_numeric_binding_in_workflow(
                submitted_workflow,
                frame_rate_binding,
                "video frame-rate",
            )
        missing = self.validate_workflow(submitted_workflow)
        if missing:
            raise ComfyUIConnectionError(
                f"Workflow needs missing ComfyUI node types: {', '.join(missing)}",
                category="missing_nodes",
            )
        try:
            response = self._request_json(
                "POST",
                "/prompt",
                body={"prompt": submitted_workflow},
            )
        except HTTPError as exc:
            raise ComfyUIConnectionError(
                f"ComfyUI rejected the workflow with HTTP {exc.code}: "
                f"{exc.read().decode(errors='replace')[-1000:]}",
                category="http_error",
            ) from exc
        prompt_id = response.get("prompt_id") if isinstance(response, dict) else None
        if not isinstance(prompt_id, str) or not prompt_id:
            detail = (
                response.get("error", response.get("node_errors", response))
                if isinstance(response, dict)
                else response
            )
            raise ComfyUIConnectionError(
                f"ComfyUI did not accept the workflow: {str(detail)[:1000]}",
                category="workflow_rejected",
            )
        return prompt_id

    def unload_models(self) -> bool:
        """Ask ComfyUI to move its models out of GPU memory before the next job."""
        try:
            self._request_json(
                "POST", "/free", body={"unload_models": True}, expect_json=False
            )
        except (ComfyUIConnectionError, HTTPError, URLError, OSError, ValueError) as exc:
            logger.info("ComfyUI did not free its models: %s", exc)
            return False
        return True

    def upload_image(self, path: Path, name: str) -> str:
        """Copy a picture into ComfyUI's input folder and return the name a workflow uses."""
        if not re.fullmatch(r"[A-Za-z0-9._-]+", name):
            raise ValueError(f"Unsafe upload file name: {name!r}")
        boundary = f"----studio{uuid.uuid4().hex}"
        head = "".join(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{field}"\r\n\r\n{value}\r\n'
            for field, value in (("type", "input"), ("overwrite", "true"))
        )
        head += (
            f'--{boundary}\r\nContent-Disposition: form-data; name="image"; filename="{name}"\r\n'
            "Content-Type: application/octet-stream\r\n\r\n"
        )
        body = head.encode("utf-8") + path.read_bytes() + f"\r\n--{boundary}--\r\n".encode()
        request = Request(
            f"{self.base_url}/upload/image",
            data=body,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
            method="POST",
        )
        try:
            # Large photos need longer than a status request.
            with urlopen(request, timeout=max(self.timeout_seconds, 60.0)) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            raise ComfyUIConnectionError(
                f"ComfyUI rejected the start picture with HTTP {exc.code}.",
                category="http_error",
            ) from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise ComfyUIUnavailableError(
                f"Could not send the start picture to ComfyUI: {exc}",
                category="connection_error",
            ) from exc
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ComfyUIConnectionError(
                "ComfyUI returned invalid JSON for the start picture.",
                category="invalid_response",
            ) from exc
        saved = payload.get("name") if isinstance(payload, dict) else None
        if not isinstance(saved, str) or not saved:
            raise ComfyUIConnectionError(
                "ComfyUI did not confirm the uploaded start picture.",
                category="invalid_response",
            )
        subfolder = payload.get("subfolder")
        return f"{subfolder}/{saved}" if isinstance(subfolder, str) and subfolder else saved

    def _object_info(self) -> dict[str, object]:
        try:
            registered = self._request_json("GET", "/object_info")
        except HTTPError as exc:
            raise ComfyUIConnectionError(
                f"ComfyUI node registry returned HTTP {exc.code}.",
                category="http_error",
            ) from exc
        if not isinstance(registered, dict):
            raise ComfyUIConnectionError(
                "ComfyUI node registry response is not an object.",
                category="invalid_response",
            )
        return registered

    @staticmethod
    def _validate_prompt_bindings(
        workflow: dict[str, dict[str, object]],
        positive: PromptInputBinding | None,
        negative: PromptInputBinding | None,
    ) -> None:
        for label, binding in (("positive", positive), ("negative", negative)):
            if binding is not None:
                _validate_binding_in_workflow(workflow, binding, label)

    def monitor_workflow(
        self,
        prompt_id: str,
        *,
        timeout_seconds: float,
        poll_interval_seconds: float = 1.0,
        cancel_event: threading.Event | None = None,
        on_update: Callable[[ComfyJobUpdate], None] | None = None,
        unavailable_grace_seconds: float = 180.0,
    ) -> dict[str, object]:
        _validate_prompt_id(prompt_id)
        deadline = time.monotonic() + timeout_seconds
        last_state: ComfyJobState | None = None
        absent_polls = 0
        unavailable_since: float | None = None
        while time.monotonic() < deadline:
            if cancel_event is not None and cancel_event.is_set():
                raise ComfyUIConnectionError(
                    f"ComfyUI task was cancelled. {self._stop_remote_job(prompt_id)}",
                    category="cancelled",
                )
            try:
                history = self.workflow_history(prompt_id)
                queued, running = (
                    (False, False)
                    if history is not None
                    else self._queue_contains_prompt(prompt_id)
                )
            except ComfyUIUnavailableError:
                # A busy GPU can stall the API; only a lasting outage fails the job.
                now = time.monotonic()
                if unavailable_since is None:
                    unavailable_since = now
                    self._emit_update(
                        on_update,
                        prompt_id,
                        last_state or ComfyJobState.QUEUED,
                        "ComfyUI is not responding; still waiting",
                    )
                if now - unavailable_since >= unavailable_grace_seconds:
                    raise
                time.sleep(min(poll_interval_seconds, max(0, deadline - now)))
                continue
            if unavailable_since is not None:
                unavailable_since = None
                last_state = None  # Report the current state again after recovery.
            if history is not None:
                state, detail = _history_state(history)
                if state in {ComfyJobState.FAILED, ComfyJobState.INTERRUPTED}:
                    self._emit_update(on_update, prompt_id, state, detail)
                    raise ComfyUIConnectionError(detail, category=state.value)
                if state is ComfyJobState.COMPLETED:
                    self._emit_update(on_update, prompt_id, state, detail)
                    return history
                absent_polls = 0
            else:
                if queued:
                    state, detail = ComfyJobState.QUEUED, "Queued in ComfyUI"
                elif running:
                    state, detail = ComfyJobState.RUNNING, "Running in ComfyUI"
                else:
                    absent_polls += 1
                    if absent_polls >= 3:
                        detail = (
                            "ComfyUI no longer reports this job in its queue or history; "
                            "the execution was interrupted or its history was removed."
                        )
                        self._emit_update(on_update, prompt_id, ComfyJobState.INTERRUPTED, detail)
                        raise ComfyUIConnectionError(detail, category="interrupted")
                    state, detail = last_state or ComfyJobState.QUEUED, "Waiting for ComfyUI status"
            if state is not last_state:
                self._emit_update(on_update, prompt_id, state, detail)
                last_state = state
            time.sleep(min(poll_interval_seconds, max(0, deadline - time.monotonic())))
        detail = (
            f"ComfyUI job {prompt_id} exceeded {timeout_seconds:g} seconds. "
            f"{self._stop_remote_job(prompt_id)}"
        )
        self._emit_update(on_update, prompt_id, ComfyJobState.FAILED, detail)
        raise ComfyUIConnectionError(detail, category="execution_timeout")

    def _queue_contains_prompt(self, prompt_id: str) -> tuple[bool, bool]:
        try:
            queue = self._request_json("GET", "/queue")
        except HTTPError as exc:
            raise ComfyUIConnectionError(
                f"ComfyUI queue endpoint returned HTTP {exc.code}.",
                category="queue_error",
            ) from exc
        if not isinstance(queue, dict):
            raise ComfyUIConnectionError(
                "ComfyUI queue response is not an object.",
                category="invalid_response",
            )
        return (
            _queue_contains_prompt(queue.get("queue_pending"), prompt_id),
            _queue_contains_prompt(queue.get("queue_running"), prompt_id),
        )

    def delete_queued_prompt(self, prompt_id: str) -> None:
        """Remove a pending prompt. ComfyUI replies with an empty 200 response."""
        _validate_prompt_id(prompt_id)
        try:
            self._request_json(
                "POST",
                "/queue",
                body={"delete": [prompt_id]},
                expect_json=False,
            )
        except HTTPError as exc:
            raise ComfyUIConnectionError(
                f"ComfyUI queue cancellation returned HTTP {exc.code}.",
                category="queue_error",
            ) from exc

    def cancel_prompt(self, prompt_id: str) -> None:
        """Remove a prompt from the queue and interrupt it only if it is the one running."""
        self.delete_queued_prompt(prompt_id)
        _, running = self._queue_contains_prompt(prompt_id)
        if not running:
            return
        try:
            self._request_json(
                "POST",
                "/interrupt",
                body={"prompt_id": prompt_id},
                expect_json=False,
            )
        except HTTPError as exc:
            raise ComfyUIConnectionError(
                f"ComfyUI interrupt returned HTTP {exc.code}.",
                category="queue_error",
            ) from exc

    def _stop_remote_job(self, prompt_id: str) -> str:
        try:
            self.cancel_prompt(prompt_id)
        except ComfyUIConnectionError as exc:
            return f"The job may still be running in ComfyUI: {exc}"
        return "The job was removed from ComfyUI."

    def workflow_history(self, prompt_id: str) -> dict[str, object] | None:
        _validate_prompt_id(prompt_id)
        try:
            response = self._request_json("GET", f"/history/{prompt_id}")
        except HTTPError as exc:
            raise ComfyUIConnectionError(
                f"ComfyUI history endpoint returned HTTP {exc.code}.",
                category="http_error",
            ) from exc
        if not isinstance(response, dict):
            raise ComfyUIConnectionError(
                "ComfyUI history response is not an object.",
                category="invalid_response",
            )
        result = response.get(prompt_id)
        return result if isinstance(result, dict) else None

    def output_metadata(self, history: dict[str, object]) -> list[dict[str, str]]:
        outputs = history.get("outputs")
        if not isinstance(outputs, dict):
            raise ComfyUIConnectionError(
                "Completed ComfyUI history has no output metadata.",
                category="missing_outputs",
            )
        metadata: list[dict[str, str]] = []
        for node_output in outputs.values():
            if not isinstance(node_output, dict):
                continue
            for value in node_output.values():
                values = value if isinstance(value, list) else [value]
                for item in values:
                    if not isinstance(item, dict):
                        continue
                    filename = item.get("filename")
                    subfolder = item.get("subfolder", "")
                    file_type = item.get("type", "output")
                    if (
                        isinstance(filename, str)
                        and filename
                        and isinstance(subfolder, str)
                        and isinstance(file_type, str)
                        and file_type == "output"
                    ):
                        metadata.append(
                            {
                                "filename": filename,
                                "subfolder": subfolder,
                                "type": file_type,
                            }
                        )
        if not metadata:
            raise ComfyUIConnectionError(
                "Completed ComfyUI workflow produced no downloadable output files.",
                category="missing_outputs",
            )
        return metadata

    def retrieve_outputs(
        self,
        metadata: list[dict[str, str]],
        destination: Path,
    ) -> list[ComfyOutput]:
        destination.mkdir(parents=True, exist_ok=True)
        retrieved: list[ComfyOutput] = []
        for item in metadata:
            filename = item.get("filename", "")
            subfolder = item.get("subfolder", "")
            file_type = item.get("type", "output")
            if (
                not filename
                or Path(filename).name != filename
                or filename in {".", ".."}
                or Path(subfolder).is_absolute()
                or ".." in Path(subfolder).parts
                or file_type != "output"
            ):
                raise ComfyUIConnectionError(
                    "ComfyUI returned unsafe or unsupported output metadata.",
                    category="invalid_output_metadata",
                )
            relative_subfolder = Path(*Path(subfolder).parts) if subfolder else Path()
            safe_name = re.sub(r"[^a-zA-Z0-9._-]", "_", filename)
            output_path = destination / relative_subfolder / safe_name
            output_path.parent.mkdir(parents=True, exist_ok=True)
            if output_path.exists():
                output_path = _unique_output_path(output_path)
            query = urlencode({"filename": filename, "subfolder": subfolder, "type": file_type})
            self._download_file(f"/view?{query}", output_path)
            if not output_path.is_file() or output_path.stat().st_size == 0:
                raise ComfyUIConnectionError(
                    f"Retrieved ComfyUI output is missing or empty: {output_path}",
                    category="output_verification",
                )
            try:
                with output_path.open("rb") as output_file:
                    output_file.read(1)
            except OSError as exc:
                raise ComfyUIConnectionError(
                    f"Retrieved ComfyUI output is not readable: {output_path}: {exc}",
                    category="output_verification",
                ) from exc
            retrieved.append(ComfyOutput(item, filename, output_path))
        return retrieved

    def _download_file(self, path: str, destination: Path) -> None:
        request = Request(f"{self.base_url}{path}", method="GET")
        temporary_path: Path | None = None
        try:
            with urlopen(request, timeout=self.timeout_seconds) as response:
                if response.status != 200:
                    raise ComfyUIConnectionError(
                        f"ComfyUI output endpoint returned HTTP {response.status}.",
                        category="http_error",
                    )
                with tempfile.NamedTemporaryFile(
                    mode="wb",
                    dir=destination.parent,
                    prefix=f".{destination.name}.",
                    suffix=".part",
                    delete=False,
                ) as temporary_file:
                    temporary_path = Path(temporary_file.name)
                    while chunk := response.read(64 * 1024):
                        temporary_file.write(chunk)
            if temporary_path.stat().st_size == 0:
                raise ComfyUIConnectionError(
                    "ComfyUI returned an empty output file.",
                    category="output_verification",
                )
            os.replace(temporary_path, destination)
        except HTTPError as exc:
            raise ComfyUIConnectionError(
                f"ComfyUI output endpoint returned HTTP {exc.code}.",
                category="http_error",
            ) from exc
        except OSError as exc:
            raise ComfyUIConnectionError(
                f"Could not retrieve ComfyUI output: {exc}",
                category="output_download",
            ) from exc
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)

    @staticmethod
    def _emit_update(
        callback: Callable[[ComfyJobUpdate], None] | None,
        prompt_id: str,
        state: ComfyJobState,
        detail: str,
    ) -> None:
        if callback is not None:
            progress = {
                ComfyJobState.QUEUED: 15,
                ComfyJobState.RUNNING: 45,
                ComfyJobState.COMPLETED: 70,
                ComfyJobState.INTERRUPTED: 45,
                ComfyJobState.FAILED: 45,
            }[state]
            callback(ComfyJobUpdate(prompt_id, state, detail, progress))

    def _request_json(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, object] | None = None,
        expect_json: bool = True,
    ) -> object:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        request = Request(
            f"{self.base_url}{path}",
            data=data,
            headers={"Content-Type": "application/json"} if data is not None else {},
            method=method,
        )
        try:
            with urlopen(request, timeout=self.timeout_seconds) as response:
                if response.status != 200:
                    raise ComfyUIConnectionError(
                        f"ComfyUI returned HTTP {response.status}",
                        category="http_error",
                    )
                if not expect_json:
                    return None
                return json.loads(response.read().decode("utf-8"))
        except HTTPError:
            raise
        except (URLError, TimeoutError, OSError) as exc:
            reason = exc.reason if isinstance(exc, URLError) else exc
            category, advice = _connection_category(reason)
            raise ComfyUIUnavailableError(
                f"ComfyUI connection {category.replace('_', ' ')} at {self.base_url}: "
                f"{reason}. {advice}",
                category=category,
            ) from exc
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ComfyUIConnectionError(
                f"ComfyUI at {self.base_url} returned invalid JSON",
                category="invalid_response",
            ) from exc


def launch_configured_comfyui(
    executable: Path,
    args: list[str],
    installation_dir: Path | None = None,
) -> subprocess.Popen[bytes]:
    if not executable.is_file():
        raise FileNotFoundError(
            f"Configured ComfyUI startup executable does not exist: {executable}"
        )
    if installation_dir is not None and not installation_dir.is_dir():
        raise NotADirectoryError(f"Configured ComfyUI directory does not exist: {installation_dir}")
    try:
        return subprocess.Popen(
            [str(executable), *args],
            cwd=installation_dir,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            shell=False,
        )
    except OSError as exc:
        raise ComfyUIConnectionError(
            f"Could not launch the configured ComfyUI command: {exc}",
            category="launch_error",
        ) from exc


def wait_for_comfyui(
    client: ComfyUIClient,
    timeout_seconds: float,
    *,
    cancel_event: threading.Event | None = None,
    process: subprocess.Popen[bytes] | None = None,
) -> ComfyUIHealth:
    deadline = time.monotonic() + timeout_seconds
    last_error: ComfyUIConnectionError | None = None
    delay = 0.25
    while time.monotonic() < deadline:
        if cancel_event is not None and cancel_event.is_set():
            raise ComfyUIConnectionError(
                "ComfyUI startup wait was cancelled.",
                category="cancelled",
            )
        try:
            return client.health_check()
        except ComfyUIConnectionError as exc:
            last_error = exc
            if process is not None and process.poll() is not None:
                raise ComfyUIUnavailableError(
                    f"Configured ComfyUI startup process exited with code "
                    f"{process.returncode} before its API became ready. Last check: {exc}",
                    category="process_exited",
                ) from exc
        time.sleep(min(delay, max(0, deadline - time.monotonic())))
        delay = min(delay * 1.5, 2.0)
    if last_error is None:
        raise ComfyUIUnavailableError(
            f"ComfyUI did not become ready within {timeout_seconds:g} seconds.",
            category="startup_timeout",
        )
    raise ComfyUIUnavailableError(
        f"ComfyUI did not become ready within {timeout_seconds:g} seconds. "
        f"Last check: {last_error}",
        category="startup_timeout",
    ) from last_error


def _connection_category(reason: object) -> tuple[str, str]:
    if isinstance(reason, socket.gaierror):
        return "dns_error", "Check the configured loopback host and URL."
    if isinstance(reason, (TimeoutError, socket.timeout)):
        return "timeout", "The service did not respond before the health-check timeout."
    if isinstance(reason, ConnectionRefusedError) or (
        isinstance(reason, OSError)
        and (
            getattr(reason, "winerror", None) == 10061
            or getattr(reason, "errno", None) in {errno.ECONNREFUSED, 10061}
        )
    ):
        return (
            "connection_refused",
            "The ComfyUI API is not listening; finish setup or start its backend.",
        )
    return "connection_error", "Check that the configured local service is running."


def _set_prompt_input(
    workflow: dict[str, dict[str, object]],
    binding: PromptInputBinding,
    prompt: str,
    label: str,
) -> None:
    node = workflow.get(binding.node_id)
    inputs = node.get("inputs") if node else None
    _validate_binding_in_workflow(workflow, binding, label)
    if not isinstance(inputs, dict):
        raise ComfyUIConnectionError("Workflow prompt node has invalid inputs.")
    inputs[binding.input_name] = prompt


def _validate_binding_in_workflow(
    workflow: dict[str, dict[str, object]],
    binding: PromptInputBinding,
    label: str,
) -> None:
    node = workflow.get(binding.node_id)
    inputs = node.get("inputs") if node else None
    if not isinstance(inputs, dict) or not isinstance(inputs.get(binding.input_name), str):
        raise ComfyUIConnectionError(
            f"The {label} prompt mapping "
            f"{binding.node_id}.{binding.input_name} is not a string input in the workflow.",
            category="invalid_workflow",
        )


def _validate_numeric_binding_in_workflow(
    workflow: dict[str, dict[str, object]],
    binding: PromptInputBinding,
    label: str,
) -> None:
    node = workflow.get(binding.node_id)
    inputs = node.get("inputs") if node else None
    value = inputs.get(binding.input_name) if isinstance(inputs, dict) else None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ComfyUIConnectionError(
            f"The {label} mapping "
            f"{binding.node_id}.{binding.input_name} is not a numeric input in the workflow.",
            category="invalid_workflow",
        )


def _validate_integer_binding_in_workflow(
    workflow: dict[str, dict[str, object]],
    binding: PromptInputBinding,
    label: str,
) -> None:
    node = workflow.get(binding.node_id)
    inputs = node.get("inputs") if node else None
    value = inputs.get(binding.input_name) if isinstance(inputs, dict) else None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ComfyUIConnectionError(
            f"The {label} mapping "
            f"{binding.node_id}.{binding.input_name} is not an integer input in the workflow.",
            category="invalid_workflow",
        )


def _set_numeric_input(
    workflow: dict[str, dict[str, object]],
    binding: PromptInputBinding,
    value: float,
    label: str,
) -> None:
    _validate_numeric_binding_in_workflow(workflow, binding, label)
    node = workflow[binding.node_id]
    inputs = node["inputs"]
    if not isinstance(inputs, dict):
        raise ComfyUIConnectionError("Workflow video node has invalid inputs.")
    inputs[binding.input_name] = value


def _set_integer_input(
    workflow: dict[str, dict[str, object]],
    binding: PromptInputBinding,
    value: int,
    label: str,
) -> None:
    _validate_integer_binding_in_workflow(workflow, binding, label)
    node = workflow[binding.node_id]
    inputs = node["inputs"]
    if not isinstance(inputs, dict):
        raise ComfyUIConnectionError("Workflow generation node has invalid inputs.")
    inputs[binding.input_name] = value


def _validate_prompt_id(prompt_id: str) -> None:
    if not prompt_id or any(
        character not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_"
        for character in prompt_id
    ):
        raise ValueError("Invalid ComfyUI prompt ID")


def _queue_contains_prompt(value: object, prompt_id: str) -> bool:
    if not isinstance(value, list):
        raise ComfyUIConnectionError(
            "ComfyUI queue response is missing its queue list.",
            category="invalid_response",
        )
    for entry in value:
        if isinstance(entry, dict) and entry.get("prompt_id") == prompt_id:
            return True
        if isinstance(entry, list) and len(entry) > 1 and entry[1] == prompt_id:
            return True
    return False


def _history_state(history: dict[str, object]) -> tuple[ComfyJobState, str]:
    status = history.get("status")
    status_str = status.get("status_str", "") if isinstance(status, dict) else ""
    completed = status.get("completed") is True if isinstance(status, dict) else False
    messages = status.get("messages", []) if isinstance(status, dict) else []
    details: list[str] = []
    interrupted = False
    failed = status_str == "error"
    if isinstance(messages, list):
        for message in messages:
            if not isinstance(message, list) or len(message) < 2:
                continue
            event, payload = message[0], message[1]
            if event == "execution_error":
                failed = True
                if isinstance(payload, dict):
                    details.append(
                        str(
                            payload.get("exception_message")
                            or payload.get("exception_type")
                            or "ComfyUI reported an execution error"
                        )
                    )
            elif event == "execution_interrupted":
                interrupted = True
                details.append("ComfyUI reported that execution was interrupted.")
    if interrupted:
        return ComfyJobState.INTERRUPTED, " ".join(details)
    if failed:
        if not details:
            details.append("ComfyUI reported that workflow execution failed.")
        return ComfyJobState.FAILED, " ".join(details)
    if completed or status_str in {"success", "completed"}:
        return ComfyJobState.COMPLETED, "ComfyUI workflow completed."
    return ComfyJobState.RUNNING, "Running in ComfyUI"


def _unique_output_path(path: Path) -> Path:
    candidate = path
    index = 1
    while candidate.exists():
        candidate = path.with_name(f"{path.stem}_{index}{path.suffix}")
        index += 1
    return candidate
