import json
from pathlib import Path

from ai_production_pipeline_studio.config import AppSettings
from ai_production_pipeline_studio.model_routing import stable_task_seed, workflow_for_output


def _workflow_file(path: Path, output_type: str) -> None:
    workflow: dict[str, object] = {
        "1": {"class_type": "TextEncode", "inputs": {"text": "prompt"}},
    }
    payload: dict[str, object] = {
        "workflow": workflow,
        "prompt_inputs": {
            "positive": {"node_id": "1", "input": "text"},
        },
        "output_type": output_type,
    }
    if output_type == "video":
        workflow["2"] = {
            "class_type": "VideoSampler",
            "inputs": {"length": 1, "fps": 24},
        }
        payload["video_inputs"] = {
            "frame_count": {"node_id": "2", "input": "length"},
            "frame_rate": {"node_id": "2", "input": "fps"},
        }
    path.write_text(json.dumps(payload), encoding="utf-8")


def test_output_routing_prefers_dedicated_workflows(tmp_path: Path) -> None:
    image = tmp_path / "image.json"
    video = tmp_path / "video.json"
    _workflow_file(image, "image")
    _workflow_file(video, "video")
    settings = AppSettings(
        data_dir=tmp_path,
        comfyui_image_workflow_file=image,
        comfyui_video_workflow_file=video,
    )

    assert workflow_for_output(settings, "image") == image
    assert workflow_for_output(settings, "video") == video


def test_legacy_workflow_only_routes_to_declared_output(tmp_path: Path) -> None:
    image = tmp_path / "image.json"
    _workflow_file(image, "image")
    settings = AppSettings(
        data_dir=tmp_path,
        comfyui_workflow_file=image,
        comfyui_positive_prompt_node_id="1",
        comfyui_positive_prompt_input="text",
    )

    assert workflow_for_output(settings, "image") == image
    assert workflow_for_output(settings, "video") is None


def test_task_seed_is_repeatable_and_bounded() -> None:
    first = stable_task_seed("task-one")

    assert stable_task_seed("task-one") == first
    assert stable_task_seed("task-two") != first
    assert 0 <= first < 2**64