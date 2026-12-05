import json
import urllib.error

import pytest

from ai_production_pipeline_studio.director import build_production_plan
from ai_production_pipeline_studio.qwen import create_qwen_shot_plan


def _response_for(plan) -> dict[str, object]:
    return {
        "style_bible": "Warm natural light, restrained color palette.",
        "character_bible": "No characters are specified.",
        "product_location_bible": "Use only details from the brief.",
        "scenes": [
            {
                "scene_id": scene.scene_id,
                "title": f"Scene {scene.order}",
                "visual_purpose": f"Tell story beat {scene.order}.",
            }
            for scene in plan.scenes
        ],
        "shots": [
            {
                "shot_id": shot.shot_id,
                "scene_id": shot.scene_id,
                "title": f"Shot {shot.order}",
                "visual_purpose": f"Show beat {shot.order}.",
                "shot_size": "Wide",
                "camera_movement": "Slow push-in",
                "prompt": f"Storyboard prompt {shot.order}.",
                "negative_prompt": "text, watermark",
                "picture_prompt": f"Still {shot.order}.",
                "continuity_notes": "Keep lighting consistent.",
                "acceptance_criteria": ["Clear readable subject."],
            }
            for shot in plan.shots
        ],
    }


class _FakeResponse:
    def __init__(self, content: bytes) -> None:
        self.content = content

    def __enter__(self):
        return self

    def __exit__(self, *_args) -> None:
        return None

    def read(self, _limit: int) -> bytes:
        return self.content


def test_qwen_creative_plan_preserves_exact_timing_and_updates_jobs(monkeypatch) -> None:
    plan = build_production_plan(
        brief="A film about a reusable water bottle.",
        duration_seconds=10,
        max_shot_duration_frames=100,
    )
    content = json.dumps(
        {"choices": [{"message": {"content": json.dumps(_response_for(plan))}}]}
    ).encode()
    requests = []

    def fake_urlopen(request, timeout):
        requests.append((request, timeout))
        return _FakeResponse(content)

    monkeypatch.setattr("ai_production_pipeline_studio.qwen.urllib.request.urlopen", fake_urlopen)

    updated = create_qwen_shot_plan(
        plan,
        base_url="http://127.0.0.1:1234/v1",
        model="qwen2.5",
        timeout_seconds=30,
    )

    request, timeout = requests[0]
    sent = json.loads(request.data)
    assert request.full_url == "http://127.0.0.1:1234/v1/chat/completions"
    assert timeout == 30
    assert sent["model"] == "qwen2.5"
    assert sent["response_format"]["type"] == "json_schema"
    assert sent["response_format"]["json_schema"]["name"] == "production_shot_plan"
    assert "shots" in sent["response_format"]["json_schema"]["schema"]["properties"]
    assert updated.target_total_frames == plan.target_total_frames
    assert [shot.duration_frames for shot in updated.shots] == [
        shot.duration_frames for shot in plan.shots
    ]
    assert [job.prompt for job in updated.generation_jobs] == [
        shot.prompt for shot in updated.shots
    ]
    assert updated.shots[0].prompt == "Storyboard prompt 1."
    assert updated.selected_models[0].model == "qwen2.5"
    assert "exact frame allocation remains deterministic" in updated.assumptions_and_unknowns[-1]


def _run_plan_capture(api_key, monkeypatch):
    plan = build_production_plan(
        brief="A film about a reusable water bottle.",
        duration_seconds=10,
        max_shot_duration_frames=100,
    )
    content = json.dumps(
        {"choices": [{"message": {"content": json.dumps(_response_for(plan))}}]}
    ).encode()
    requests: list[tuple[object, object]] = []

    def fake_urlopen(request, timeout):
        requests.append((request, timeout))
        return _FakeResponse(content)

    monkeypatch.setattr("ai_production_pipeline_studio.qwen.urllib.request.urlopen", fake_urlopen)
    kwargs = {
        "base_url": "http://127.0.0.1:1234/v1",
        "model": "qwen2.5",
        "timeout_seconds": 30,
    }
    if api_key is not None:
        kwargs["api_key"] = api_key
    create_qwen_shot_plan(plan, **kwargs)
    return requests[0][0]


def test_qwen_sends_bearer_token_when_api_key_configured(monkeypatch) -> None:
    request = _run_plan_capture("secret-key", monkeypatch)
    assert request.get_header("Authorization") == "Bearer secret-key"


def test_qwen_omits_authorization_when_api_key_blank(monkeypatch) -> None:
    request = _run_plan_capture("", monkeypatch)
    assert request.get_header("Authorization") is None


def test_qwen_rejects_changed_shot_ids(monkeypatch) -> None:
    plan = build_production_plan(
        brief="A film about a reusable water bottle.",
        duration_seconds=10,
        max_shot_duration_frames=100,
    )
    generated = _response_for(plan)
    generated["shots"][0]["shot_id"] = "invented-shot"
    content = json.dumps(
        {"choices": [{"message": {"content": json.dumps(generated)}}]}
    ).encode()
    monkeypatch.setattr(
        "ai_production_pipeline_studio.qwen.urllib.request.urlopen",
        lambda *_args, **_kwargs: _FakeResponse(content),
    )

    with pytest.raises(ValueError, match="preserve shot IDs"):
        create_qwen_shot_plan(
            plan,
            base_url="http://127.0.0.1:1234/v1",
            model="qwen2.5",
            timeout_seconds=30,
        )


def test_qwen_rejects_non_loopback_endpoint_before_sending_brief(monkeypatch) -> None:
    plan = build_production_plan(
        brief="Private production brief.",
        duration_seconds=10,
        max_shot_duration_frames=100,
    )
    monkeypatch.setattr(
        "ai_production_pipeline_studio.qwen.urllib.request.urlopen",
        lambda *_args, **_kwargs: pytest.fail("A remote endpoint must not receive the brief."),
    )

    with pytest.raises(ValueError, match="loopback"):
        create_qwen_shot_plan(
            plan,
            base_url="http://192.168.1.25:1234/v1",
            model="qwen2.5",
            timeout_seconds=30,
        )


def test_qwen_receives_timed_beat_boundaries_and_preserves_them(monkeypatch) -> None:
    brief = """Product: matte-black headphones.
Macro hinge unfolding in slow motion (0–5s).
Commuter enters the subway platform (5–14s).
Neon crosswalk in light rain (14–23s).
Studio hero shot with end-card space (23–30s)."""
    plan = build_production_plan(
        brief=brief,
        duration_seconds=30,
        frame_rate_numerator=30,
    )
    content = json.dumps(
        {"choices": [{"message": {"content": json.dumps(_response_for(plan))}}]}
    ).encode()
    requests = []

    def fake_urlopen(request, timeout):
        requests.append(request)
        return _FakeResponse(content)

    monkeypatch.setattr("ai_production_pipeline_studio.qwen.urllib.request.urlopen", fake_urlopen)

    updated = create_qwen_shot_plan(
        plan,
        base_url="http://127.0.0.1:1234/v1",
        model="qwen2.5",
        timeout_seconds=30,
    )

    payload = json.loads(requests[0].data)
    user_message = json.loads(payload["messages"][1]["content"])
    assert [
        (
            shot["visual_beat_id"],
            shot["start_frame"],
            shot["end_frame"],
        )
        for shot in user_message["shots_in_order"]
    ] == [
        ("beat-001", 0, 150),
        ("beat-002", 150, 285),
        ("beat-002", 285, 420),
        ("beat-003", 420, 555),
        ("beat-003", 555, 690),
        ("beat-004", 690, 795),
        ("beat-004", 795, 900),
    ]
    assert [
        (shot.start_frame, shot.end_frame) for shot in updated.shots
    ] == [(shot.start_frame, shot.end_frame) for shot in plan.shots]


@pytest.mark.parametrize("empty_replies", [1, 2])
def test_an_empty_qwen_reply_is_asked_for_once_more(monkeypatch, empty_replies) -> None:
    plan = build_production_plan(brief="A film about a clay vase.", duration_seconds=4)
    replies = [""] * empty_replies + [json.dumps(_response_for(plan))]
    asked = []

    def fake_urlopen(request, timeout):
        content = replies[len(asked)]
        asked.append(request)
        return _FakeResponse(
            json.dumps({"choices": [{"message": {"content": content}}]}).encode()
        )

    monkeypatch.setattr("ai_production_pipeline_studio.qwen.urllib.request.urlopen", fake_urlopen)
    arguments = {"base_url": "http://127.0.0.1:1234/v1", "model": "q", "timeout_seconds": 5}

    if empty_replies == 1:
        updated = create_qwen_shot_plan(plan, **arguments)
        assert updated.shots[0].picture_prompt == "Still 1."
    else:
        with pytest.raises(ValueError, match="empty reply twice"):
            create_qwen_shot_plan(plan, **arguments)
    assert len(asked) == 2


def test_every_picture_prompt_carries_the_shared_setting(monkeypatch) -> None:
    plan = build_production_plan(brief="A film about a clay vase.", duration_seconds=4)
    reply = {**_response_for(plan), "shared_setting": "An oak bench, window on the left."}
    content = json.dumps({"choices": [{"message": {"content": json.dumps(reply)}}]}).encode()
    monkeypatch.setattr(
        "ai_production_pipeline_studio.qwen.urllib.request.urlopen",
        lambda _r, timeout: _FakeResponse(content),
    )

    updated = create_qwen_shot_plan(
        plan, base_url="http://127.0.0.1:1234/v1", model="q", timeout_seconds=5
    )

    assert updated.shots[0].picture_prompt == "Still 1. An oak bench, window on the left."


def test_planning_skips_long_reasoning_unless_asked_and_copes_with_refusal(monkeypatch) -> None:
    plan = build_production_plan(brief="A film about a clay vase.", duration_seconds=4)
    content = json.dumps(
        {"choices": [{"message": {"content": json.dumps(_response_for(plan))}}]}
    ).encode()
    sent = []

    def fake_urlopen(request, timeout):
        sent.append(json.loads(request.data))
        if "reasoning_effort" in sent[-1] and len(sent) == 1:
            raise urllib.error.HTTPError(request.full_url, 400, "unknown field", {}, None)
        return _FakeResponse(content)

    monkeypatch.setattr("ai_production_pipeline_studio.qwen.urllib.request.urlopen", fake_urlopen)
    arguments = {"base_url": "http://127.0.0.1:1234/v1", "model": "q", "timeout_seconds": 5}

    create_qwen_shot_plan(plan, **arguments)
    create_qwen_shot_plan(plan, reasoning=True, **arguments)

    assert [item.get("reasoning_effort") for item in sent] == ["none", None, None]
    shot = sent[0]["response_format"]["json_schema"]["schema"]["$defs"]["_CreativeShot"]
    assert "picture_prompt" in shot["required"]
