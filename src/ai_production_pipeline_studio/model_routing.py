from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Literal

from ai_production_pipeline_studio.config import AppSettings
from ai_production_pipeline_studio.integrations.comfyui import load_workflow_spec

WorkflowOutput = Literal["image", "video"]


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