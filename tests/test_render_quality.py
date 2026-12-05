from __future__ import annotations

import json
from pathlib import Path

import pytest

from ai_production_pipeline_studio import qwen
from ai_production_pipeline_studio.integrations.comfyui import (
    ComfyUIConnectionError,
    combined_negative_prompt,
    load_workflow_spec,
    renderable_frame_count,
)
from ai_production_pipeline_studio.media import (
    find_media_executable,
    normalize_video_clip,
)

CONFIG = Path(__file__).resolve().parents[1] / "config"
WAN_WORKFLOWS = sorted(CONFIG.glob("wan2.2_ti2v_*_api.json"))


@pytest.mark.parametrize("path", WAN_WORKFLOWS, ids=lambda path: path.stem)
def test_wan_workflows_reject_overexposure_even_with_a_shot_negative(path: Path) -> None:
    combined = combined_negative_prompt(load_workflow_spec(path), "extra cable")

    assert "过曝" in combined
    assert "overexposed" in combined
    assert combined.endswith(", extra cable")


@pytest.mark.parametrize(
    ("frames", "expected"), [(48, 49), (49, 49), (50, 53), (120, 121), (1, 1)]
)
def test_wan_frame_counts_are_rounded_up(frames: int, expected: int) -> None:
    spec = load_workflow_spec(CONFIG / "wan2.2_ti2v_video_api.json")

    assert renderable_frame_count(spec, frames) == expected


@pytest.mark.skipif(find_media_executable("ffmpeg") is None, reason="FFmpeg is not installed")
def test_surplus_generated_frames_are_trimmed(tmp_path: Path) -> None:
    import subprocess

    source = tmp_path / "clip.mp4"
    subprocess.run(
        [
            str(find_media_executable("ffmpeg")), "-v", "error", "-f", "lavfi",
            "-i", "testsrc=size=64x64:rate=24", "-frames:v", "49",
            "-pix_fmt", "yuv420p", str(source),
        ],
        check=True,
    )

    result = normalize_video_clip(
        source,
        expected_frame_count=48,
        frame_rate_numerator=24,
        frame_rate_denominator=1,
        source_frame_rate=24,
        expected_source_frame_count=48,
        max_surplus_frames=1,
    )

    assert result["frame_count"] == 48


def test_technical_terms_are_removed_from_planner_prompts() -> None:
    cleaned = qwen._clean_prompt(
        "Close-up of a hinge. 1920x1080, 24fps, product advertisement style."
    )

    assert cleaned == "Close-up of a hinge. product advertisement style."


def test_release_asks_ollama_to_unload(monkeypatch: pytest.MonkeyPatch) -> None:
    sent = []

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, limit):
            return b"{}"

    def fake_urlopen(request, timeout):
        sent.append((request.full_url, json.loads(request.data)))
        return Response()

    monkeypatch.setattr(qwen.urllib.request, "urlopen", fake_urlopen)

    assert qwen.release_qwen_model(base_url="http://127.0.0.1:11434/v1", model="m")
    assert sent == [("http://127.0.0.1:11434/api/generate", {"model": "m", "keep_alive": 0})]


def test_release_never_contacts_a_remote_server() -> None:
    assert not qwen.release_qwen_model(base_url="http://example.com/v1", model="m")


@pytest.mark.skipif(find_media_executable("ffmpeg") is None, reason="FFmpeg is not installed")
def test_slower_clips_gain_new_frames_when_interpolated(tmp_path: Path) -> None:
    import subprocess

    ffmpeg = str(find_media_executable("ffmpeg"))
    source = tmp_path / "clip.mp4"
    subprocess.run(
        [
            ffmpeg, "-v", "error", "-f", "lavfi", "-i", "testsrc=size=128x128:rate=16",
            "-frames:v", "33", "-pix_fmt", "yuv420p", str(source),
        ],
        check=True,
    )
    result = normalize_video_clip(
        source,
        expected_frame_count=48,
        frame_rate_numerator=24,
        frame_rate_denominator=1,
        source_frame_rate=16,
        expected_source_frame_count=32,
        max_surplus_frames=1,
        interpolate=True,
    )

    assert result["frame_count"] == 48
    # The 14B workflow makes its in-between frames itself instead.
    spec = load_workflow_spec(CONFIG / "wan2.2_i2v_14b_4step_api.json")
    assert (spec.output_frame_multiplier, spec.interpolate_frames) == (3, False)


def test_a_workflow_that_adds_frames_itself_declares_its_multiplier(tmp_path) -> None:
    source = json.loads(
        (Path(__file__).resolve().parents[1] / "config" / "wan2.2_i2v_14b_4step_api.json")
        .read_text(encoding="utf-8")
    )
    path = tmp_path / "finishing.json"
    path.write_text(json.dumps({**source, "output_frame_multiplier": 3}), encoding="utf-8")
    assert load_workflow_spec(path).output_frame_multiplier == 3

    for wrong in (0, 5, True, "3"):
        path.write_text(
            json.dumps({**source, "output_frame_multiplier": wrong}), encoding="utf-8"
        )
        with pytest.raises(ComfyUIConnectionError, match="output_frame_multiplier"):
            load_workflow_spec(path)
