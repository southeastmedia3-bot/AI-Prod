from __future__ import annotations

import ipaddress
import json
import logging
import re
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field

from ai_production_pipeline_studio.director import ProductionPlan, SelectedModel

logger = logging.getLogger(__name__)

_MAX_RESPONSE_BYTES = 1_000_000
_MAX_QWEN_SHOTS = 100

# Video models do not follow these, and a resolution or frame rate in a prompt can
# even be drawn as text.
_TECHNICAL_TERMS = re.compile(
    r"\b\d{3,4}\s*[x\u00d7]\s*\d{3,4}(?:\s*(?:px|pixels|resolution))?\b"
    r"|\b\d+(?:\.\d+)?\s*(?:fps|frames per second)\b",
    re.IGNORECASE,
)

_VIDEO_PROMPT_GUIDE = (
    "Each video prompt is one flowing description of 60 to 110 words, in this order: "
    "the main subject with its shape, materials and colours; what visibly moves; the "
    "setting and background; the lighting; the framing and one slow camera movement. "
    "Repeat the same subject description word for word in every shot that shows it. "
    "Every shot needs gentle visible motion from the subject, the camera or the light; "
    "never ask for a frozen, static or locked-off picture. Prefer camera or subject "
    "motion and keep the lighting steady, without lights sweeping or gliding along the "
    "subject. When the subject is a rigid object, move the camera and leave the object "
    "unchanged in shape and position; never ask its parts to rotate, bend or fold. "
    "Keep the whole subject "
    "inside the frame unless the shot is a close-up. Ask for balanced exposure with "
    "visible detail in the highlights and clear contrast between subject and "
    "background; even for a bright scene, never stack words such as bright, white, "
    "glowing or high-key. Describe only what should be seen, without 'no ...' phrases. "
    "The negative_prompt lists at most eight short unwanted things specific to the shot. "
    "Give each shot one simple, physically easy action that fits a few seconds. Avoid "
    "pouring that must fill a container, many small objects falling, and busy hand "
    "work, because video models render them badly. Keep steam, smoke and splashes "
    "faint and away from faces. "
)

_PICTURE_PROMPT_GUIDE = (
    "shared_setting is written once for the whole film, in 30 to 60 words: the place, "
    "the surface, each background object and where it stands, the colours, and the "
    "lighting with the side it comes from. It is added to every picture_prompt "
    "automatically. Leave it empty only if the shots happen in different places. "
    "Each picture_prompt describes the still first frame of its shot as a photograph, in "
    "40 to 70 words: the subject with its exact shape, proportions, materials, colours "
    "and every visible detail such as a handle; its pose and place in the frame; the "
    "framing, lens and depth of field. Do not repeat the shared_setting in it. Repeat a "
    "recurring subject description word for word. Describe one frozen moment, with no "
    "motion or camera movement. Never put steam, smoke or splashes across a face, and "
    "never ask for text or logos. "
)


def _clean_prompt(text: str) -> str:
    cleaned = _TECHNICAL_TERMS.sub("", text)
    if cleaned == text:
        return text
    cleaned = re.sub(r"([,;])(?:\s*[,;])+", r"\1", cleaned)
    cleaned = re.sub(r"[,;]\s*\.", ".", cleaned)
    cleaned = re.sub(r"\.(?:\s*[,;.])+", ".", cleaned)
    cleaned = re.sub(r"\s+([,;.])", r"\1", cleaned)
    return re.sub(r"\s{2,}", " ", cleaned).strip(" ,;") or text


def _picture_with_setting(picture: str, setting: str) -> str:
    """Give every picture of a film the same words for its place and light."""
    picture, setting = _clean_prompt(picture).strip(), _clean_prompt(setting).strip()
    if not picture or not setting or setting in picture:
        return picture
    return f"{picture.rstrip('. ')}. {setting}"


def _reply_schema(is_video: bool) -> dict[str, object]:
    """The structure the planner must answer in.

    A video plan has to include the picture words: a model that does not reason leaves
    optional fields out.
    """
    schema = _CreativePlan.model_json_schema()
    if is_video:
        shot = schema["$defs"]["_CreativeShot"]
        shot["required"] = [*shot["required"], "picture_prompt"]
        shot["properties"]["picture_prompt"]["minLength"] = 80
        schema["required"] = [*schema["required"], "shared_setting"]
    return schema


def release_qwen_model(*, base_url: str, model: str, api_key: str = "") -> bool:
    """Ask an Ollama server to unload the model so that it frees GPU memory.

    Other OpenAI-compatible servers have no such request, so failure is not an error.
    """
    try:
        root = _validate_local_base_url(base_url).removesuffix("/v1")
        headers = {"Content-Type": "application/json"}
        if api_key.strip():
            headers["Authorization"] = f"Bearer {api_key.strip()}"
        request = urllib.request.Request(
            f"{root}/api/generate",
            data=json.dumps({"model": model, "keep_alive": 0}).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=10) as response:
            response.read(_MAX_RESPONSE_BYTES)
    except (OSError, ValueError) as exc:
        logger.info("The planning model was not unloaded: %s", exc)
        return False
    return True


class _CreativeScene(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scene_id: str
    title: str = Field(min_length=1, max_length=200)
    visual_purpose: str = Field(min_length=1, max_length=2000)


class _CreativeShot(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shot_id: str
    scene_id: str
    title: str = Field(min_length=1, max_length=200)
    visual_purpose: str = Field(min_length=1, max_length=2000)
    shot_size: str = Field(min_length=1, max_length=100)
    camera_movement: str = Field(min_length=1, max_length=200)
    prompt: str = Field(min_length=1, max_length=20_000)
    negative_prompt: str = Field(default="", max_length=20_000)
    picture_prompt: str = Field(default="", max_length=20_000)
    continuity_notes: str = Field(default="", max_length=2000)
    acceptance_criteria: list[str] = Field(min_length=1, max_length=10)


class _CreativePlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    style_bible: str = Field(min_length=1, max_length=4000)
    character_bible: str = Field(min_length=1, max_length=4000)
    product_location_bible: str = Field(min_length=1, max_length=4000)
    shared_setting: str = Field(default="", max_length=2000)
    scenes: list[_CreativeScene] = Field(min_length=1, max_length=_MAX_QWEN_SHOTS)
    shots: list[_CreativeShot] = Field(min_length=1, max_length=_MAX_QWEN_SHOTS)


def create_qwen_shot_plan(
    plan: ProductionPlan,
    *,
    base_url: str,
    model: str,
    timeout_seconds: float,
    api_key: str = "",
    output_type: str = "video",
    reasoning: bool = False,
) -> ProductionPlan:
    """Enrich a validated plan using an OpenAI-compatible local Qwen endpoint."""
    base_url = _validate_local_base_url(base_url)
    if len(plan.shots) > _MAX_QWEN_SHOTS:
        raise ValueError(
            f"Qwen planning supports at most {_MAX_QWEN_SHOTS} shots per request; "
            "shorten the target duration."
        )

    expected_scene_ids = [scene.scene_id for scene in plan.scenes]
    expected_shots = [
        {
            "shot_id": shot.shot_id,
            "scene_id": shot.scene_id,
            "visual_beat_id": shot.visual_beat_id,
            "visual_purpose": shot.visual_purpose,
            "start_frame": shot.start_frame,
            "end_frame": shot.end_frame,
            "duration_frames": shot.duration_frames,
        }
        for shot in plan.shots
    ]
    is_video = output_type == "video"
    prompt_kind = (
        "video-generation prompts"
        if is_video
        else "still-image generation prompts"
    )
    request_payload = {
        "model": model,
        "temperature": 0.4,
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": "production_shot_plan",
                "schema": _reply_schema(is_video),
            },
        },
        "messages": [
            {
                "role": "system",
                "content": (
                    "You are a film pre-production assistant. Return only a JSON object "
                    "matching the requested structure. Do not invent product, character, "
                    "brand, location, or technical facts absent from the brief. Create "
                    f"coherent visual beats and {prompt_kind}. Keep every "
                    "provided scene_id and shot_id unchanged and use each exactly once. "
                    "Honor each shot's provided visual_beat_id and visual_purpose. "
                    "Do not merge, reorder, reinterpret, or omit explicit timed beats. "
                    "Consecutive shots with the same visual_beat_id are parts of one "
                    "action: keep subject, setting and lighting identical and continue "
                    "the motion. "
                    "Do not change timing, duration, or frame ranges. Do not mention "
                    "pixel resolution, frame rate or frame counts in prompts or "
                    "acceptance criteria. "
                    + (_VIDEO_PROMPT_GUIDE + _PICTURE_PROMPT_GUIDE if is_video else "")
                ),
            },
            {
                "role": "user",
                "content": json.dumps(
                    {
                        "brief": plan.project_brief,
                        "deliverable": plan.deliverable,
                        "duration_seconds": plan.target_duration_seconds,
                        "frame_rate": plan.target_frame_rate,
                        "aspect_ratio": plan.aspect_ratio,
                        "scene_ids_in_order": expected_scene_ids,
                        "shots_in_order": expected_shots,
                        "required_output": {
                            "style_bible": "string",
                            "character_bible": "string",
                            "product_location_bible": "string",
                            **({"shared_setting": "string"} if is_video else {}),
                            "scenes": [
                                {
                                    "scene_id": "existing scene id",
                                    "title": "string",
                                    "visual_purpose": "string",
                                }
                            ],
                            "shots": [
                                {
                                    "shot_id": "existing shot id",
                                    "scene_id": "existing scene id",
                                    "title": "string",
                                    "visual_purpose": "string",
                                    "shot_size": "string",
                                    "camera_movement": "string",
                                    "prompt": "string",
                                    "negative_prompt": "string",
                                    **({"picture_prompt": "string"} if is_video else {}),
                                    "continuity_notes": "string",
                                    "acceptance_criteria": ["string"],
                                }
                            ],
                        },
                    },
                    ensure_ascii=True,
                ),
            },
        ],
    }
    endpoint = f"{base_url.rstrip('/')}/chat/completions"
    headers = {"Content-Type": "application/json"}
    if api_key.strip():
        headers["Authorization"] = f"Bearer {api_key.strip()}"
    if not reasoning:
        # Long hidden reasoning took several times as long on the GPU and sometimes
        # ended in an empty reply.
        request_payload["reasoning_effort"] = "none"

    def ask() -> str:
        request = urllib.request.Request(
            endpoint,
            data=json.dumps(request_payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            return _request_content(request, timeout_seconds)
        except _RejectedRequestError:
            if request_payload.pop("reasoning_effort", None) is None:
                raise
            logger.info("The planning server does not accept reasoning_effort; asking without.")
            return ask()

    content = ask()
    if not content.strip():
        logger.warning("The planning model returned an empty reply; asking once more.")
        content = ask()
    if not content.strip():
        raise ValueError(
            "The planning model returned an empty reply twice. Try again, or shorten the brief."
        )
    try:
        creative = _CreativePlan.model_validate_json(content)
    except ValueError as exc:
        raise ValueError(f"Qwen response did not match the shot-plan schema: {exc}") from exc

    if [scene.scene_id for scene in creative.scenes] != expected_scene_ids:
        raise ValueError("Qwen response must preserve scene IDs and their order.")
    if [shot.shot_id for shot in creative.shots] != [shot.shot_id for shot in plan.shots]:
        raise ValueError("Qwen response must preserve shot IDs and their order.")
    current_shots = {shot.shot_id: shot for shot in plan.shots}
    for generated in creative.shots:
        if generated.scene_id != current_shots[generated.shot_id].scene_id:
            raise ValueError("Qwen response changed a shot's scene assignment.")

    generated_shots = {shot.shot_id: shot for shot in creative.shots}
    updated_shots = [
        shot.model_copy(
            update={
                "title": generated_shots[shot.shot_id].title,
                "visual_purpose": generated_shots[shot.shot_id].visual_purpose,
                "shot_size": generated_shots[shot.shot_id].shot_size,
                "camera_movement": generated_shots[shot.shot_id].camera_movement,
                "prompt": _clean_prompt(generated_shots[shot.shot_id].prompt),
                "negative_prompt": generated_shots[shot.shot_id].negative_prompt,
                "picture_prompt": _picture_with_setting(
                    generated_shots[shot.shot_id].picture_prompt, creative.shared_setting
                ),
                "continuity_notes": generated_shots[shot.shot_id].continuity_notes,
                "acceptance_criteria": generated_shots[shot.shot_id].acceptance_criteria,
                "model_rationale": (
                    f"Creative shot plan generated by local Qwen-compatible model {model}. "
                    "Video-generation capability has not been verified."
                ),
            }
        )
        for shot in plan.shots
    ]
    updated_scenes = [
        scene.model_copy(
            update={
                "title": creative.scenes[index].title,
                "visual_purpose": creative.scenes[index].visual_purpose,
            }
        )
        for index, scene in enumerate(plan.scenes)
    ]
    updated_jobs = [
        job.model_copy(update={"prompt": _clean_prompt(generated_shots[job.shot_id].prompt)})
        for job in plan.generation_jobs
    ]
    updated_models = [
        selected
        for selected in plan.selected_models
        if selected.task != "creative_shot_planning"
    ]
    updated_models.append(
        SelectedModel(
            provider="OpenAI-compatible local API",
            model=model,
            task="creative_shot_planning",
            availability="configured",
            rationale="Shot descriptions were generated by the configured local endpoint.",
        )
    )
    updated_assumptions = [
        assumption
        for assumption in plan.assumptions_and_unknowns
        if "first-pass storyboard plan is deterministic" not in assumption
    ]
    updated_assumptions.append(
        "Creative shot descriptions were generated by the configured local Qwen-compatible "
        "model; exact frame allocation remains deterministic."
    )
    return plan.model_copy(
        update={
            "style_bible": creative.style_bible,
            "character_bible": creative.character_bible,
            "product_location_bible": creative.product_location_bible,
            "scenes": updated_scenes,
            "shots": updated_shots,
            "generation_jobs": updated_jobs,
            "selected_models": updated_models,
            "assumptions_and_unknowns": updated_assumptions,
        }
    )


class _RejectedRequestError(RuntimeError):
    """The planning server refused the request itself."""


def _request_content(request: urllib.request.Request, timeout_seconds: float) -> str:
    """Send one chat-completions request and return the text of the reply."""
    try:
        with urllib.request.urlopen(request, timeout=timeout_seconds) as response:
            response_body = response.read(_MAX_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as exc:
        kind = _RejectedRequestError if exc.code in {400, 422} else RuntimeError
        raise kind(f"Qwen endpoint returned HTTP {exc.code}: {exc.reason}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Could not reach the configured Qwen endpoint: {exc.reason}") from exc
    except TimeoutError as exc:
        raise RuntimeError("The configured Qwen endpoint timed out.") from exc

    if len(response_body) > _MAX_RESPONSE_BYTES:
        raise ValueError("Qwen response exceeded the 1 MB safety limit.")
    try:
        api_response = json.loads(response_body)
        content = api_response["choices"][0]["message"]["content"]
    except (json.JSONDecodeError, KeyError, IndexError, TypeError) as exc:
        raise ValueError("Qwen endpoint returned an invalid chat-completions response.") from exc
    if not isinstance(content, str):
        raise TypeError("Qwen response content must be a JSON string.")
    return content


def _validate_local_base_url(value: str) -> str:
    parsed = urlsplit(value)
    if parsed.scheme != "http" or not parsed.hostname:
        raise ValueError("Qwen must use an http URL on a loopback host.")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("Qwen URL contains an invalid port.") from exc
    if port is not None and not 1 <= port <= 65535:
        raise ValueError("Qwen port must be between 1 and 65535.")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("Qwen URL must not contain credentials, query, or fragment.")
    hostname = parsed.hostname.lower()
    if hostname != "localhost":
        try:
            address = ipaddress.ip_address(hostname)
        except ValueError as exc:
            raise ValueError("Qwen must bind to localhost or a loopback IP.") from exc
        if not address.is_loopback:
            raise ValueError("Qwen must bind to localhost or a loopback IP.")
    return value.rstrip("/")
