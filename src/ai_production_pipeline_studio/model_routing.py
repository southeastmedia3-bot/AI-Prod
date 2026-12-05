from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from ai_production_pipeline_studio.config import AppSettings
from ai_production_pipeline_studio.integrations.comfyui import (
    ComfyUIConnectionError,
    describe_render_settings,
    load_workflow_spec,
)

WorkflowOutput = Literal["image", "video"]


@dataclass(frozen=True)
class WorkflowChoice:
    path: Path
    label: str
    quality: str | None  # "draft", "full", or None for a workflow without a profile.


def workflow_choices(
    settings: AppSettings,
    output_type: WorkflowOutput,
) -> list[WorkflowChoice]:
    """Return the configured workflow plus its other quality versions, configured first.

    Versions are files in the same folder that declare the same profile family.
    """
    configured = workflow_for_output(settings, output_type)
    if configured is None or not configured.is_file():
        return []
    spec = load_workflow_spec(configured)
    if spec.output_type != output_type:
        return []
    choices = [WorkflowChoice(configured, describe_render_settings(spec), spec.profile_quality)]
    if spec.profile_family is None:
        return choices
    qualities = {spec.profile_quality}
    for sibling in sorted(configured.parent.glob("*.json")):
        if sibling == configured:
            continue
        try:
            other = load_workflow_spec(sibling)
        except (ComfyUIConnectionError, OSError, ValueError):
            continue
        if (
            other.profile_family == spec.profile_family
            and other.output_type == output_type
            and other.profile_quality not in qualities
        ):
            qualities.add(other.profile_quality)
            choices.append(
                WorkflowChoice(sibling, describe_render_settings(other), other.profile_quality)
            )
    return choices


def start_image_workflow(base: Path) -> Path:
    """Return the version of a workflow that can begin a clip from a picture.

    That is the workflow itself if it takes a picture. Otherwise it is a file in the
    same folder with the same quality: preferably one that declares
    ``start_picture_for`` this profile, else one whose profile family differs only in
    its suffix.
    """
    spec = load_workflow_spec(base)
    if spec.image_input is not None:
        return base
    if spec.profile_family is not None:
        stem = spec.profile_family.rsplit("-", 1)[0]
        same_family: Path | None = None
        for sibling in sorted(base.parent.glob("*.json")):
            try:
                other = load_workflow_spec(sibling)
            except (ComfyUIConnectionError, OSError, ValueError):
                continue
            if (
                other.image_input is None
                or other.output_type != spec.output_type
                or other.profile_quality != spec.profile_quality
            ):
                continue
            if other.start_picture_for == stem:
                return sibling
            if same_family is None and (other.profile_family or "").rsplit("-", 1)[0] == stem:
                same_family = sibling
        if same_family is not None:
            return same_family
    raise ValueError(
        f"No matching workflow that starts from a picture was found beside {base.name}. "
        "Set the shot to 'Text only' or add an image-guided workflow with the same profile."
    )


def start_picture_workflow(settings: AppSettings, video_workflow: Path) -> Path:
    """Return the image workflow that draws start pictures for a video workflow.

    The configured image workflow wins. Otherwise it is a file beside the video
    workflow that declares ``makes_start_pictures``.
    """
    configured = settings.comfyui_image_workflow_file
    if configured is not None:
        return configured
    for sibling in sorted(video_workflow.parent.glob("*.json")):
        try:
            spec = load_workflow_spec(sibling)
        except (ComfyUIConnectionError, OSError, ValueError):
            continue
        if spec.makes_start_pictures:
            return sibling
    raise ValueError(
        "No picture workflow was found. Configure a ComfyUI image workflow, or choose "
        "another starting picture for the shot."
    )


def workflow_for_output(
    settings: AppSettings,
    output_type: WorkflowOutput,
) -> Path | None:
    """Resolve the dedicated workflow, or a matching legacy workflow."""
    configured = (
        settings.comfyui_image_workflow_file
        if output_type == "image"
        else settings.comfyui_video_workflow_file
    )
    if configured is not None:
        return configured
    legacy = settings.comfyui_workflow_file
    if legacy is None:
        return None
    return legacy if load_workflow_spec(legacy).output_type == output_type else None


def uses_legacy_workflow_route(
    settings: AppSettings,
    output_type: WorkflowOutput,
) -> bool:
    dedicated = (
        settings.comfyui_image_workflow_file
        if output_type == "image"
        else settings.comfyui_video_workflow_file
    )
    return dedicated is None and settings.comfyui_workflow_file is not None


def stable_task_seed(task_id: str) -> int:
    """Derive a repeatable, distinct ComfyUI seed for each persisted task."""
    digest = hashlib.sha256(task_id.encode("utf-8")).digest()
    return int.from_bytes(digest[:8], byteorder="big", signed=False)