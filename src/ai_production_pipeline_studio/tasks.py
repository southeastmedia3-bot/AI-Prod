from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class TaskStatus(str, Enum):
    PENDING = "pending"
    PLANNING = "planning"
    AWAITING_APPROVAL = "awaiting_approval"
    NEEDS_APPROVAL = "needs_approval"
    READY = "ready"
    RUNNING = "running"
    VERIFYING = "verifying"
    WAITING_FOR_SERVICE = "waiting_for_service"
    RETRYING = "retrying"
    WAITING_FOR_DEPENDENCIES = "waiting_for_dependencies"
    FAILED = "failed"
    COMPLETED = "completed"
    CANCELLED = "cancelled"


class TaskKind(str, Enum):
    BLENDER_STARTER_SCENE = "blender_starter_scene"
    BLENDER_CG_CAMPAIGN = "blender_cg_campaign"
    COMFYUI_GENERATION = "comfyui_generation"
    COMFYUI_VIDEO_GENERATION = "comfyui_video_generation"
    VIDEO_ASSEMBLY = "video_assembly"


VALID_TRANSITIONS: dict[TaskStatus, set[TaskStatus]] = {
    TaskStatus.PENDING: {
        TaskStatus.PLANNING,
        TaskStatus.WAITING_FOR_DEPENDENCIES,
        TaskStatus.CANCELLED,
        TaskStatus.FAILED,
    },
    TaskStatus.PLANNING: {
        TaskStatus.AWAITING_APPROVAL,
        TaskStatus.READY,
        TaskStatus.WAITING_FOR_SERVICE,
        TaskStatus.FAILED,
        TaskStatus.CANCELLED,
    },
    TaskStatus.AWAITING_APPROVAL: {
        TaskStatus.READY,
        TaskStatus.FAILED,
        TaskStatus.CANCELLED,
    },
    TaskStatus.NEEDS_APPROVAL: {
        TaskStatus.READY,
        TaskStatus.FAILED,
        TaskStatus.CANCELLED,
    },
    TaskStatus.READY: {
        TaskStatus.RUNNING,
        TaskStatus.WAITING_FOR_SERVICE,
        TaskStatus.FAILED,
        TaskStatus.CANCELLED,
    },
    TaskStatus.RUNNING: {
        TaskStatus.VERIFYING,
        TaskStatus.WAITING_FOR_SERVICE,
        TaskStatus.RETRYING,
        TaskStatus.FAILED,
        TaskStatus.CANCELLED,
    },
    TaskStatus.VERIFYING: {
        TaskStatus.COMPLETED,
        TaskStatus.RETRYING,
        TaskStatus.FAILED,
        TaskStatus.CANCELLED,
    },
    TaskStatus.WAITING_FOR_SERVICE: {
        TaskStatus.RETRYING,
        TaskStatus.FAILED,
        TaskStatus.CANCELLED,
    },
    TaskStatus.RETRYING: {
        TaskStatus.PENDING,
        TaskStatus.RUNNING,
        TaskStatus.FAILED,
        TaskStatus.CANCELLED,
    },
    TaskStatus.WAITING_FOR_DEPENDENCIES: {
        TaskStatus.PENDING,
        TaskStatus.FAILED,
        TaskStatus.CANCELLED,
    },
    TaskStatus.FAILED: {TaskStatus.RETRYING},
    TaskStatus.COMPLETED: set(),
    TaskStatus.CANCELLED: set(),
}


class ProductionTask(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: str = Field(default_factory=lambda: str(uuid4()))
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=20_000)
    kind: TaskKind = TaskKind.BLENDER_STARTER_SCENE
    positive_prompt: str | None = Field(default=None, max_length=20_000)
    negative_prompt: str | None = Field(default=None, max_length=20_000)
    expected_frame_count: int | None = Field(default=None, gt=0)
    expected_frame_rate_numerator: int | None = Field(default=None, gt=0)
    expected_frame_rate_denominator: int | None = Field(default=None, gt=0)
    campaign_profile: Literal["draft", "final"] | None = None
    # A workflow pinned at approval time; otherwise the configured workflow is used.
    workflow_file: Path | None = None
    render_profile: str | None = Field(default=None, max_length=200)
    seed: int | None = Field(default=None, ge=0)
    # The first frame of an image-guided clip: a photo, or the end of another take.
    start_image_path: Path | None = None
    start_from_task_id: str | None = None
    quality_warnings: list[str] = Field(default_factory=list)
    director_plan_id: str | None = None
    status: TaskStatus = TaskStatus.PENDING
    project_root: Path | None = None
    plan: list[str] = Field(default_factory=list)
    dependencies: list[str] = Field(default_factory=list)
    progress: int = Field(default=0, ge=0, le=100)
    current_step: str = "Queued"
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    started_at: datetime | None = None
    finished_at: datetime | None = None
    last_progress_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    output_artifacts: list[Path] = Field(default_factory=list)
    logs: list[str] = Field(default_factory=list)
    error_info: str | None = None
    retry_count: int = Field(default=0, ge=0)
    next_retry_at: datetime | None = None
    cancel_requested: bool = False
    remote_job_id: str | None = None
    remote_job_status: str | None = None
    remote_output_metadata: list[dict[str, str]] = Field(default_factory=list)

    @field_validator("title")
    @classmethod
    def title_must_not_be_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Task title must not be blank")
        return value.strip()

    @field_validator("dependencies")
    @classmethod
    def dependencies_must_be_unique(cls, value: list[str]) -> list[str]:
        if len(set(value)) != len(value):
            raise ValueError("Task dependencies must be unique")
        return value

    @model_validator(mode="after")
    def video_tasks_require_a_frame_target(self) -> ProductionTask:
        if self.kind is TaskKind.BLENDER_CG_CAMPAIGN:
            if self.campaign_profile is None:
                self.campaign_profile = "final"
        elif self.campaign_profile is not None:
            raise ValueError("A campaign profile can only be set for Blender CGI campaign tasks.")

        frame_rate = (
            self.expected_frame_rate_numerator,
            self.expected_frame_rate_denominator,
        )
        if self.kind is TaskKind.COMFYUI_VIDEO_GENERATION:
            if self.expected_frame_count is None or any(value is None for value in frame_rate):
                raise ValueError(
                    "ComfyUI video tasks require an expected frame count and rational frame rate."
                )
        elif self.expected_frame_count is not None or any(value is not None for value in frame_rate):
            raise ValueError("Frame targets can only be set for ComfyUI video tasks.")
        if self.kind is TaskKind.VIDEO_ASSEMBLY:
            if not self.director_plan_id:
                raise ValueError("Video assembly tasks require a Director plan ID.")
        elif self.director_plan_id is not None:
            raise ValueError("A Director plan ID can only be set for video assembly tasks.")
        return self
