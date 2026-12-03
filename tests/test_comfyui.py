import json
import socket
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

import pytest

from ai_production_pipeline_studio.integrations.comfyui import (
    ComfyJobState,
    ComfyUIClient,
    ComfyUIConnectionError,
    ComfyUIHealth,
    ComfyUIUnavailableError,
    PromptInputBinding,
    load_workflow_spec,
    wait_for_comfyui,
)


class FakeResponse:
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def __init__(self, payload=None, data=None):
        self.payload = payload
        self.data = data

    def read(self, size=None):
        if self.data is not None:
            data = self.data[:size] if size is not None else self.data
            self.data = self.data[len(data) :]
            return data
        return json.dumps(
            self.payload
            if self.payload is not None
            else {"system": {}, "devices": [{"name": "GPU"}]}
        ).encode()


def test_workspace_wan22_video_workflow_has_exact_bindings() -> None:
    workflow_path = (
        Path(__file__).resolve().parents[1] / "config" / "wan2.2_ti2v_video_api.json"
    )
    spec = load_workflow_spec(workflow_path)

    assert spec.output_type == "video"
    assert spec.positive_prompt == PromptInputBinding("6", "text")
    assert spec.negative_prompt == PromptInputBinding("7", "text")
    assert spec.frame_count_input == PromptInputBinding("55", "length")
    assert spec.frame_rate_input == PromptInputBinding("57", "fps")
    assert spec.workflow["55"]["inputs"]["length"] == 121
    assert spec.workflow["57"]["inputs"]["fps"] == 24
    assert spec.generation_frame_rate == 24
    assert spec.workflow["58"]["inputs"]["format"] == "mp4"
    assert spec.workflow["58"]["inputs"]["format.codec"] == "h264"


def test_qwen_image_pilot_workflow_has_exact_model_and_quality_profile() -> None:
    workflow_path = (
        Path(__file__).resolve().parents[1] / "config" / "qwen_image_fp8_api.json"
    )
    spec = load_workflow_spec(workflow_path)

    assert spec.output_type == "image"
    assert spec.positive_prompt == PromptInputBinding("5", "text")
    assert spec.negative_prompt == PromptInputBinding("6", "text")
    assert spec.seed_input == PromptInputBinding("8", "seed")
    assert spec.workflow["1"]["inputs"]["unet_name"] == "qwen_image_fp8_e4m3fn.safetensors"
    assert (
        spec.workflow["2"]["inputs"]["clip_name"]
        == "qwen_2.5_vl_7b_fp8_scaled.safetensors"
    )
    assert spec.workflow["3"]["inputs"]["vae_name"] == "qwen_image_vae.safetensors"
    assert spec.workflow["7"]["inputs"]["width"] == 1664
    assert spec.workflow["7"]["inputs"]["height"] == 928
    assert spec.workflow["8"]["inputs"]["steps"] == 50
    assert spec.workflow["8"]["inputs"]["sampler_name"] == "euler"


def test_health_check_reports_device_count() -> None:
    with patch(
        "ai_production_pipeline_studio.integrations.comfyui.urlopen",
        return_value=FakeResponse(),
    ):
        result = ComfyUIClient("http://127.0.0.1:8188").health_check()

    assert result.connected
    assert result.detail == "Connected; 1 device(s) reported."


def test_startup_waits_for_service(monkeypatch) -> None:
    client = ComfyUIClient("http://127.0.0.1:8188")
    results = iter(
        [
            ComfyUIConnectionError("not ready", category="connection_refused"),
            ComfyUIHealth(connected=True, detail="Connected; 1 device(s) reported."),
        ]
    )

    def health_check():
        result = next(results)
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(client, "health_check", health_check)
    monkeypatch.setattr(
        "ai_production_pipeline_studio.integrations.comfyui.time.sleep", lambda _: None
    )

    health = wait_for_comfyui(client, timeout_seconds=1)

    assert health.connected is True
    assert health.detail == "Connected; 1 device(s) reported."


def test_health_check_classifies_connection_refusal() -> None:
    with (
        patch(
            "ai_production_pipeline_studio.integrations.comfyui.urlopen",
            side_effect=OSError(10061, "connection refused"),
        ),
        pytest.raises(ComfyUIUnavailableError) as error,
    ):
        ComfyUIClient("http://127.0.0.1:8188").health_check()
    assert error.value.category == "connection_refused"


def test_health_check_classifies_timeout_and_dns_errors() -> None:
    for reason, category in (
        (TimeoutError("timed out"), "timeout"),
        (socket.gaierror("name resolution failed"), "dns_error"),
    ):
        with (
            patch(
                "ai_production_pipeline_studio.integrations.comfyui.urlopen",
                side_effect=reason,
            ),
            pytest.raises(ComfyUIConnectionError) as error,
        ):
            ComfyUIClient("http://127.0.0.1:8188").health_check()
        assert error.value.category == category


def test_health_check_rejects_malformed_health_schema() -> None:
    class MalformedResponse(FakeResponse):
        def read(self):
            return b'{"system": [], "devices": "not a list"}'

    with (
        patch(
            "ai_production_pipeline_studio.integrations.comfyui.urlopen",
            return_value=MalformedResponse(),
        ),
        pytest.raises(ComfyUIConnectionError) as error,
    ):
        ComfyUIClient("http://127.0.0.1:8188").health_check()
    assert error.value.category == "invalid_response"


def test_workflow_validation_reports_missing_node_types() -> None:
    class RegistryResponse(FakeResponse):
        def read(self):
            return b'{"KSampler": {}, "SaveImage": {}}'

    with patch(
        "ai_production_pipeline_studio.integrations.comfyui.urlopen",
        return_value=RegistryResponse(),
    ):
        missing = ComfyUIClient("http://127.0.0.1:8188").validate_workflow(
            {"1": {"class_type": "UnknownNode", "inputs": {}}}
        )

    assert missing == ["UnknownNode"]


def test_load_workflow_requires_explicit_prompt_mappings(tmp_path) -> None:
    workflow_file = tmp_path / "workflow.json"
    workflow_file.write_text(
        json.dumps(
            {
                "workflow": {
                    "1": {
                        "class_type": "CLIPTextEncode",
                        "inputs": {"text": "default positive"},
                    }
                },
                "prompt_inputs": {
                    "positive": {"node_id": "1", "input": "text"},
                    "negative": {"node_id": "2", "input": "text"},
                },
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ComfyUIConnectionError, match="negative.*mapping"):
        load_workflow_spec(workflow_file)


def test_load_video_workflow_requires_numeric_frame_count_mapping(tmp_path) -> None:
    workflow_file = tmp_path / "video_workflow.json"
    workflow_file.write_text(
        json.dumps(
            {
                "workflow": {
                    "1": {"class_type": "TextEncode", "inputs": {"text": "positive"}},
                    "2": {
                        "class_type": "VideoSampler",
                        "inputs": {"length": 81, "fps": 24},
                    },
                },
                "prompt_inputs": {
                    "positive": {"node_id": "1", "input": "text"},
                },
                "output_type": "video",
                "video_inputs": {
                    "frame_count": {"node_id": "2", "input": "length"},
                    "frame_rate": {"node_id": "2", "input": "fps"},
                },
            }
        ),
        encoding="utf-8",
    )

    spec = load_workflow_spec(workflow_file)

    assert spec.output_type == "video"
    assert spec.frame_count_input == PromptInputBinding("2", "length")
    assert spec.frame_rate_input == PromptInputBinding("2", "fps")

    workflow_file.write_text(
        json.dumps(
            {
                "workflow": {
                    "1": {"class_type": "TextEncode", "inputs": {"text": "positive"}},
                    "2": {
                        "class_type": "VideoSampler",
                        "inputs": {"length": ["3", 0], "fps": 24},
                    },
                },
                "prompt_inputs": {"positive": {"node_id": "1", "input": "text"}},
                "output_type": "video",
                "video_inputs": {
                    "frame_count": {"node_id": "2", "input": "length"},
                    "frame_rate": {"node_id": "2", "input": "fps"},
                },
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ComfyUIConnectionError, match="not an integer input"):
        load_workflow_spec(workflow_file)


def test_submit_maps_prompts_monitor_and_retrieve_output(tmp_path) -> None:
    workflow: dict[str, object] = {
        "1": {"class_type": "CLIPTextEncode", "inputs": {"text": "placeholder positive"}},
        "2": {"class_type": "CLIPTextEncode", "inputs": {"text": "placeholder negative"}},
    }
    history = {
        "status": {
            "status_str": "success",
            "completed": True,
            "messages": [],
        },
        "outputs": {
            "3": {"images": [{"filename": "frame.png", "subfolder": "", "type": "output"}]}
        },
    }
    statuses = []
    routes = []

    def fake_urlopen(request, timeout):
        del timeout
        parsed = urlsplit(request.full_url)
        routes.append((request.method, parsed.path))
        if parsed.path == "/object_info":
            return FakeResponse(payload={"CLIPTextEncode": {}})
        if parsed.path == "/prompt":
            body = json.loads(request.data)
            assert body["prompt"]["1"]["inputs"]["text"] == "A blue ceramic mug"
            assert body["prompt"]["2"]["inputs"]["text"] == "blurry"
            return FakeResponse(payload={"prompt_id": "job_123"})
        if parsed.path == "/history/job_123":
            return FakeResponse(payload={"job_123": history})
        if parsed.path == "/view":
            query = parse_qs(parsed.query)
            assert query == {"filename": ["frame.png"], "type": ["output"]}
            return FakeResponse(data=b"\x89PNG\r\n\x1a\nactual-image-data")
        raise AssertionError(f"Unexpected ComfyUI route: {request.method} {request.full_url}")

    client = ComfyUIClient("http://127.0.0.1:8188")
    with patch(
        "ai_production_pipeline_studio.integrations.comfyui.urlopen",
        side_effect=fake_urlopen,
    ):
        prompt_id = client.submit_workflow(
            workflow,
            positive_prompt="A blue ceramic mug",
            negative_prompt="blurry",
            positive_binding=PromptInputBinding("1", "text"),
            negative_binding=PromptInputBinding("2", "text"),
            frame_count=None,
            frame_count_binding=None,
            frame_rate=None,
            frame_rate_binding=None,
        )
        completed_history = client.monitor_workflow(
            prompt_id,
            timeout_seconds=1,
            poll_interval_seconds=0.001,
            on_update=statuses.append,
        )
        metadata = client.output_metadata(completed_history)
        outputs = client.retrieve_outputs(metadata, tmp_path / "assets")

    assert prompt_id == "job_123"
    assert [update.state for update in statuses] == [ComfyJobState.COMPLETED]
    assert outputs[0].local_path.read_bytes().startswith(b"\x89PNG")
    assert outputs[0].local_path.stat().st_size > 0
    assert ("POST", "/prompt") in routes
    assert ("GET", "/view") in routes


def test_submit_maps_per_shot_video_frame_count() -> None:
    routes = []
    workflow: dict[str, object] = {
        "1": {"class_type": "TextEncode", "inputs": {"text": "placeholder"}},
        "2": {"class_type": "VideoSampler", "inputs": {"length": 81, "fps": 24}},
    }

    def fake_urlopen(request, timeout):
        del timeout
        parsed = urlsplit(request.full_url)
        routes.append(parsed.path)
        if parsed.path == "/object_info":
            return FakeResponse(payload={"TextEncode": {}, "VideoSampler": {}})
        if parsed.path == "/prompt":
            body = json.loads(request.data)
            assert body["prompt"]["1"]["inputs"]["text"] == "A rainy street"
            assert body["prompt"]["2"]["inputs"]["length"] == 270
            assert body["prompt"]["2"]["inputs"]["fps"] == 30.0
            return FakeResponse(payload={"prompt_id": "video_123"})
        raise AssertionError(f"Unexpected ComfyUI route: {request.method} {request.full_url}")

    with patch(
        "ai_production_pipeline_studio.integrations.comfyui.urlopen",
        side_effect=fake_urlopen,
    ):
        prompt_id = ComfyUIClient("http://127.0.0.1:8188").submit_workflow(
            workflow,
            positive_prompt="A rainy street",
            negative_prompt=None,
            positive_binding=PromptInputBinding("1", "text"),
            negative_binding=None,
            frame_count=270,
            frame_count_binding=PromptInputBinding("2", "length"),
            frame_rate=30.0,
            frame_rate_binding=PromptInputBinding("2", "fps"),
        )

    assert prompt_id == "video_123"
    assert routes == ["/object_info", "/prompt"]


def test_submit_rejects_invalid_video_frame_count() -> None:
    workflow: dict[str, object] = {
        "1": {"class_type": "TextEncode", "inputs": {"text": "placeholder"}},
        "2": {"class_type": "VideoSampler", "inputs": {"length": 81, "fps": 24}},
    }
    with pytest.raises(ComfyUIConnectionError, match="positive integer"):
        ComfyUIClient("http://127.0.0.1:8188").submit_workflow(
            workflow,
            positive_prompt=None,
            negative_prompt=None,
            positive_binding=None,
            negative_binding=None,
            frame_count=0,
            frame_count_binding=PromptInputBinding("2", "length"),
            frame_rate=None,
            frame_rate_binding=None,
        )


def test_video_outputs_are_discovered_and_retrieved(tmp_path) -> None:
    client = ComfyUIClient("http://127.0.0.1:8188")

    def fake_urlopen(request, timeout):
        del timeout
        parsed = urlsplit(request.full_url)
        if parsed.path == "/view":
            query = parse_qs(parsed.query)
            assert query["filename"] == ["shot.mp4"]
            return FakeResponse(data=b"video-bytes")
        raise AssertionError(f"Unexpected ComfyUI route: {request.method} {request.full_url}")

    with patch(
        "ai_production_pipeline_studio.integrations.comfyui.urlopen",
        side_effect=fake_urlopen,
    ):
        metadata = client.output_metadata(
            {"outputs": {"4": {"videos": [{"filename": "shot.mp4", "type": "output"}]}}}
        )
        outputs = client.retrieve_outputs(metadata, tmp_path / "assets")

    assert metadata == [{"filename": "shot.mp4", "subfolder": "", "type": "output"}]
    assert outputs[0].local_path.name == "shot.mp4"
    assert outputs[0].local_path.read_bytes() == b"video-bytes"


def test_submit_surfaces_comfyui_queue_error() -> None:
    class RegistryResponse(FakeResponse):
        def __init__(self):
            super().__init__(payload={"CLIPTextEncode": {}})

    def fake_urlopen(request, timeout):
        del timeout
        if request.full_url.endswith("/object_info"):
            return RegistryResponse()
        raise HTTPError(
            request.full_url,
            400,
            "Invalid prompt",
            {},
            fp=BytesIO(b'{"error":"bad graph"}'),
        )

    with (
        patch(
            "ai_production_pipeline_studio.integrations.comfyui.urlopen",
            side_effect=fake_urlopen,
        ),
        pytest.raises(ComfyUIConnectionError) as error,
    ):
        ComfyUIClient("http://127.0.0.1:8188").submit_workflow(
            {"1": {"class_type": "CLIPTextEncode", "inputs": {"text": "x"}}}
        )
    assert error.value.category == "http_error"
    assert "bad graph" in str(error.value)


def test_monitor_classifies_interrupted_job(monkeypatch) -> None:
    client = ComfyUIClient("http://127.0.0.1:8188")
    monkeypatch.setattr(client, "workflow_history", lambda _: None)
    monkeypatch.setattr(client, "_queue_contains_prompt", lambda _: (False, False))
    updates = []

    with pytest.raises(ComfyUIConnectionError) as error:
        client.monitor_workflow(
            "job_123",
            timeout_seconds=1,
            poll_interval_seconds=0.001,
            on_update=updates.append,
        )

    assert error.value.category == "interrupted"
    assert updates[-1].state is ComfyJobState.INTERRUPTED


def test_monitor_reports_queued_running_and_completed(monkeypatch) -> None:
    client = ComfyUIClient("http://127.0.0.1:8188")
    history = {
        "status": {"status_str": "success", "completed": True, "messages": []},
        "outputs": {"1": {"images": [{"filename": "image.png"}]}},
    }
    history_responses = iter([None, None, history])
    queue_responses = iter([(True, False), (False, True)])
    monkeypatch.setattr(client, "workflow_history", lambda _: next(history_responses))
    monkeypatch.setattr(
        client,
        "_queue_contains_prompt",
        lambda _: next(queue_responses),
    )
    updates = []

    result = client.monitor_workflow(
        "job_456",
        timeout_seconds=1,
        poll_interval_seconds=0.001,
        on_update=updates.append,
    )

    assert result is history
    assert [update.state for update in updates] == [
        ComfyJobState.QUEUED,
        ComfyJobState.RUNNING,
        ComfyJobState.COMPLETED,
    ]


def test_monitor_preserves_comfyui_execution_failure(monkeypatch) -> None:
    client = ComfyUIClient("http://127.0.0.1:8188")
    monkeypatch.setattr(
        client,
        "workflow_history",
        lambda _: {
            "status": {
                "status_str": "error",
                "completed": False,
                "messages": [["execution_error", {"exception_message": "out of memory"}]],
            }
        },
    )
    updates = []
    try:
        with pytest.raises(ComfyUIConnectionError, match="out of memory") as error:
            client.monitor_workflow(
                "job_123",
                timeout_seconds=1,
                poll_interval_seconds=0.001,
                on_update=updates.append,
            )
    finally:
        monkeypatch.undo()

    assert error.value.category == "failed"
    assert updates[-1].state is ComfyJobState.FAILED


def test_retrieval_rejects_path_traversal(tmp_path) -> None:
    client = ComfyUIClient("http://127.0.0.1:8188")

    with pytest.raises(ComfyUIConnectionError) as error:
        client.retrieve_outputs(
            [{"filename": "image.png", "subfolder": "..\\outside", "type": "output"}],
            tmp_path / "assets",
        )

    assert error.value.category == "invalid_output_metadata"
