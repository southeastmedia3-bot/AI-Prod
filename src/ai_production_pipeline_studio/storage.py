from __future__ import annotations

import json
import sqlite3
from collections.abc import Generator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ai_production_pipeline_studio.director import (
    DirectorPlanStatus,
    EndCard,
    ProductionPlan,
    ShotStatus,
    SubtitleCue,
    TitleCue,
    TransitionStyle,
)
from ai_production_pipeline_studio.tasks import (
    VALID_TRANSITIONS,
    ProductionTask,
    TaskKind,
    TaskStatus,
)


class TaskStore:
    def __init__(self, database_path: Path) -> None:
        self.database_path = database_path
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS tasks (
                    task_id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    task_json TEXT NOT NULL
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS task_dependencies (
                    task_id TEXT NOT NULL REFERENCES tasks(task_id) ON DELETE CASCADE,
                    dependency_id TEXT NOT NULL REFERENCES tasks(task_id) ON DELETE CASCADE,
                    PRIMARY KEY (task_id, dependency_id),
                    CHECK (task_id != dependency_id)
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS task_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id TEXT NOT NULL REFERENCES tasks(task_id) ON DELETE CASCADE,
                    created_at TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    message TEXT NOT NULL
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS director_plans (
                    plan_id TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    plan_json TEXT NOT NULL
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS media_assets (
                    asset_id TEXT PRIMARY KEY,
                    path TEXT NOT NULL UNIQUE,
                    media_type TEXT NOT NULL,
                    file_size INTEGER NOT NULL,
                    width INTEGER,
                    height INTEGER,
                    sha256 TEXT NOT NULL,
                    status TEXT NOT NULL,
                    detail TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )

    def add_media_asset(
        self,
        *,
        path: Path,
        media_type: str,
        file_size: int,
        width: int,
        height: int,
        sha256: str,
        status: str = "verified",
        detail: str = "Image decoded successfully.",
    ) -> str:
        from uuid import uuid4

        resolved_path = path.expanduser().resolve()
        asset_id = str(uuid4())
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO media_assets (
                    asset_id, path, media_type, file_size, width, height,
                    sha256, status, detail, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(path) DO UPDATE SET
                    media_type = excluded.media_type,
                    file_size = excluded.file_size,
                    width = excluded.width,
                    height = excluded.height,
                    sha256 = excluded.sha256,
                    status = excluded.status,
                    detail = excluded.detail
                """,
                (
                    asset_id,
                    str(resolved_path),
                    media_type,
                    file_size,
                    width,
                    height,
                    sha256,
                    status,
                    detail,
                    now,
                ),
            )
            row = connection.execute(
                "SELECT asset_id FROM media_assets WHERE path = ?",
                (str(resolved_path),),
            ).fetchone()
        return str(row["asset_id"])

    def list_media_assets(self, limit: int = 1000) -> list[dict[str, Any]]:
        if not 1 <= limit <= 5000:
            raise ValueError("Media asset limit must be between 1 and 5000")
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT asset_id, path, media_type, file_size, width, height,
                       sha256, status, detail, created_at
                FROM media_assets ORDER BY created_at DESC LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def add_director_plan(self, plan: ProductionPlan) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO director_plans (plan_id, status, created_at, updated_at, plan_json)
                VALUES (?, ?, ?, ?, ?)
                """,
                (plan.plan_id, plan.status.value, now, now, plan.model_dump_json()),
            )

    def get_director_plan(self, plan_id: str) -> ProductionPlan | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT plan_json FROM director_plans WHERE plan_id = ?", (plan_id,)
            ).fetchone()
        return ProductionPlan.model_validate_json(row["plan_json"]) if row else None

    def list_director_plans(self, limit: int = 100) -> list[ProductionPlan]:
        if not 1 <= limit <= 1000:
            raise ValueError("Director plan limit must be between 1 and 1000")
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT plan_json FROM director_plans ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [ProductionPlan.model_validate_json(row["plan_json"]) for row in rows]

    def update_director_plan(self, plan: ProductionPlan) -> None:
        with self._connect() as connection:
            cursor = connection.execute(
                """
                UPDATE director_plans
                SET status = ?, updated_at = ?, plan_json = ?
                WHERE plan_id = ?
                """,
                (
                    plan.status.value,
                    datetime.now(timezone.utc).isoformat(),
                    plan.model_dump_json(),
                    plan.plan_id,
                ),
            )
            if cursor.rowcount != 1:
                raise KeyError(f"Unknown director plan: {plan.plan_id}")

    def queue_director_jobs(
        self,
        plan: ProductionPlan,
        tasks: list[ProductionTask],
        pictures: list[ProductionTask] | None = None,
    ) -> None:
        pictures = pictures or []
        if any(
            picture.kind is not TaskKind.COMFYUI_GENERATION
            or picture.status is not TaskStatus.PENDING
            or all(task.start_from_task_id != picture.task_id for task in tasks)
            for picture in pictures
        ):
            raise ValueError("Each start picture must be a new task that a shot starts from.")
        if plan.status is not DirectorPlanStatus.QUEUED:
            raise ValueError("A queued director plan must have queued status.")
        if len(tasks) != len(plan.shots) or not tasks:
            raise ValueError("A storyboard task is required for every planned shot.")
        task_ids = {task.task_id for task in tasks}
        shot_task_ids = {shot.task_id for shot in plan.shots}
        if len(task_ids) != len(tasks) or task_ids != shot_task_ids:
            raise ValueError("Director shot task IDs must match the queued task set.")
        if any(
            task.kind
            not in {
                TaskKind.COMFYUI_GENERATION,
                TaskKind.COMFYUI_VIDEO_GENERATION,
            }
            for task in tasks
        ):
            raise ValueError("Director shot jobs must use a supported ComfyUI task kind.")
        if len({task.kind for task in tasks}) != 1:
            raise ValueError("A director plan cannot mix image and video generation tasks.")
        is_video_generation = tasks[0].kind is TaskKind.COMFYUI_VIDEO_GENERATION
        expected_job_task = "video_clip" if is_video_generation else "storyboard_image"
        if any(job.task != expected_job_task for job in plan.generation_jobs):
            raise ValueError("Director generation-job types must match their queued task kind.")
        if is_video_generation:
            tasks_by_id = {task.task_id: task for task in tasks}
            for shot in plan.shots:
                if shot.task_id is None:
                    raise ValueError("Every queued video shot must reference a task.")
                task = tasks_by_id[shot.task_id]
                if (
                    task.expected_frame_count != shot.duration_frames
                    or task.expected_frame_rate_numerator != plan.frame_rate_numerator
                    or task.expected_frame_rate_denominator != plan.frame_rate_denominator
                ):
                    raise ValueError(
                        "Each video task must match its shot's frame count and plan frame rate."
                    )
        if any(task.status is not TaskStatus.PENDING for task in tasks):
            raise ValueError("Director shot-generation tasks must start in pending state.")

        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT status, plan_json FROM director_plans WHERE plan_id = ?", (plan.plan_id,)
            ).fetchone()
            if row is None:
                raise KeyError(f"Unknown director plan: {plan.plan_id}")
            if row["status"] not in {
                DirectorPlanStatus.DRAFT.value,
                DirectorPlanStatus.BLOCKED.value,
            }:
                raise ValueError("This director plan has already been approved or queued.")
            if any(shot.get("task_id") for shot in json.loads(row["plan_json"])["shots"]):
                raise ValueError(
                    "This director plan already has shot tasks. Retry those tasks instead."
                )
            for task in [*pictures, *tasks]:
                connection.execute(
                    """
                    INSERT INTO tasks (task_id, title, status, created_at, task_json)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        task.task_id,
                        task.title,
                        task.status.value,
                        task.created_at.isoformat(),
                        task.model_dump_json(),
                    ),
                )
                connection.executemany(
                    """
                    INSERT INTO task_dependencies (task_id, dependency_id)
                    VALUES (?, ?)
                    """,
                    [(task.task_id, dependency_id) for dependency_id in task.dependencies],
                )
                connection.execute(
                    """
                    INSERT INTO task_events (task_id, created_at, event_type, message)
                    VALUES (?, ?, 'created', ?)
                    """,
                    (task.task_id, now, f"Approved AI Director shot job for {plan.plan_id}."),
                )
            connection.execute(
                """
                UPDATE director_plans SET status = ?, updated_at = ?, plan_json = ?
                WHERE plan_id = ?
                """,
                (plan.status.value, now, plan.model_dump_json(), plan.plan_id),
            )

    def regenerate_director_shot(
        self,
        plan_id: str,
        shot_id: str,
        task: ProductionTask,
        picture: ProductionTask | None = None,
    ) -> ProductionPlan:
        """Replace one finished shot's task, keeping earlier takes and final videos."""
        if picture is not None and (
            picture.kind is not TaskKind.COMFYUI_GENERATION
            or picture.status is not TaskStatus.PENDING
            or task.start_from_task_id != picture.task_id
        ):
            raise ValueError("The start picture must be a new task that the take starts from.")
        finished = {TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED}
        if task.status is not TaskStatus.PENDING:
            raise ValueError("A regenerated shot task must start in pending state.")
        prompt = (task.positive_prompt or "").strip()
        if not prompt:
            raise ValueError("A shot prompt cannot be empty.")

        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT plan_json FROM director_plans WHERE plan_id = ?", (plan_id,)
            ).fetchone()
            if row is None:
                raise KeyError(f"Unknown director plan: {plan_id}")
            plan = ProductionPlan.model_validate_json(row["plan_json"])
            shot = next((item for item in plan.shots if item.shot_id == shot_id), None)
            if shot is None:
                raise KeyError(f"Unknown director shot: {shot_id}")
            if shot.task_id is None:
                raise ValueError("Approve the plan before regenerating individual shots.")

            def stored_task(task_id: str) -> ProductionTask | None:
                found = connection.execute(
                    "SELECT task_json FROM tasks WHERE task_id = ?", (task_id,)
                ).fetchone()
                return ProductionTask.model_validate_json(found["task_json"]) if found else None

            previous = stored_task(shot.task_id)
            if previous is None or previous.status not in finished:
                raise ValueError("Wait for this shot's current render to finish, or cancel it.")
            if plan.assembly_task_id is not None:
                assembly = stored_task(plan.assembly_task_id)
                if assembly is not None and assembly.status not in finished:
                    raise ValueError("Wait for final-video assembly to finish, or cancel it.")
            if task.kind is not previous.kind:
                raise ValueError("A regenerated shot must keep its image or video output type.")
            if task.kind is TaskKind.COMFYUI_VIDEO_GENERATION and (
                task.expected_frame_count != shot.duration_frames
                or task.expected_frame_rate_numerator != plan.frame_rate_numerator
                or task.expected_frame_rate_denominator != plan.frame_rate_denominator
            ):
                raise ValueError("The video task must match the shot's frame count and rate.")

            new_shot = shot.model_copy(
                update={
                    "task_id": task.task_id,
                    "previous_task_ids": [*shot.previous_task_ids, shot.task_id],
                    "status": ShotStatus.QUEUED,
                    "generated_assets": [],
                    "seed": None,
                    "render_profile": task.render_profile,
                    "quality_warnings": [],
                    "prompt": prompt,
                    "negative_prompt": task.negative_prompt or "",
                    "prompt_version": shot.prompt_version + (prompt != shot.prompt),
                }
            )
            updated = plan.model_copy(
                update={
                    "status": DirectorPlanStatus.QUEUED,
                    "shots": [new_shot if item.shot_id == shot_id else item for item in plan.shots],
                    "generation_jobs": [
                        job.model_copy(
                            update={"task_id": task.task_id, "status": "queued", "prompt": prompt}
                        )
                        if job.shot_id == shot_id
                        else job
                        for job in plan.generation_jobs
                    ],
                    **_final_video_reset(plan),
                }
            )
            if picture is not None:
                connection.execute(
                    """
                    INSERT INTO tasks (task_id, title, status, created_at, task_json)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        picture.task_id,
                        picture.title,
                        picture.status.value,
                        picture.created_at.isoformat(),
                        picture.model_dump_json(),
                    ),
                )
                connection.execute(
                    """
                    INSERT INTO task_events (task_id, created_at, event_type, message)
                    VALUES (?, ?, 'created', ?)
                    """,
                    (picture.task_id, now, f"Drawing the start picture of {shot_id}."),
                )
            connection.execute(
                """
                INSERT INTO tasks (task_id, title, status, created_at, task_json)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    task.task_id,
                    task.title,
                    task.status.value,
                    task.created_at.isoformat(),
                    task.model_dump_json(),
                ),
            )
            connection.execute(
                """
                INSERT INTO task_events (task_id, created_at, event_type, message)
                VALUES (?, ?, 'created', ?)
                """,
                (task.task_id, now, f"Regenerating {shot_id} of Director plan {plan_id}."),
            )
            connection.executemany(
                "INSERT INTO task_dependencies (task_id, dependency_id) VALUES (?, ?)",
                [(task.task_id, dependency_id) for dependency_id in task.dependencies],
            )
            connection.execute(
                """
                UPDATE director_plans SET status = ?, updated_at = ?, plan_json = ?
                WHERE plan_id = ?
                """,
                (updated.status.value, now, updated.model_dump_json(), plan_id),
            )
        return updated

    def select_director_take(
        self,
        plan_id: str,
        shot_id: str,
        task_id: str,
    ) -> ProductionPlan:
        """Make an earlier completed take the current one for a shot."""
        finished = {TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED}
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT plan_json FROM director_plans WHERE plan_id = ?", (plan_id,)
            ).fetchone()
            if row is None:
                raise KeyError(f"Unknown director plan: {plan_id}")
            plan = ProductionPlan.model_validate_json(row["plan_json"])
            shot = next((item for item in plan.shots if item.shot_id == shot_id), None)
            if shot is None:
                raise KeyError(f"Unknown director shot: {shot_id}")
            if task_id not in shot.previous_task_ids:
                raise ValueError("Choose an earlier take of this shot.")

            def stored_task(wanted: str) -> ProductionTask | None:
                found = connection.execute(
                    "SELECT task_json FROM tasks WHERE task_id = ?", (wanted,)
                ).fetchone()
                return ProductionTask.model_validate_json(found["task_json"]) if found else None

            take = stored_task(task_id)
            if take is None or take.status is not TaskStatus.COMPLETED:
                raise ValueError("Only a completed take can be used.")
            if not take.output_artifacts or not all(p.is_file() for p in take.output_artifacts):
                raise ValueError("The files for that take are missing.")
            current = stored_task(shot.task_id) if shot.task_id else None
            if current is None or current.status not in finished:
                raise ValueError("Wait for this shot's current render to finish, or cancel it.")
            if plan.assembly_task_id is not None:
                assembly = stored_task(plan.assembly_task_id)
                if assembly is not None and assembly.status not in finished:
                    raise ValueError("Wait for final-video assembly to finish, or cancel it.")

            prompt = take.positive_prompt or shot.prompt
            source = stored_task(take.start_from_task_id) if take.start_from_task_id else None
            drawn = source is not None and source.kind is TaskKind.COMFYUI_GENERATION
            others = [item for item in shot.previous_task_ids if item != task_id]
            new_shot = shot.model_copy(
                update={
                    "task_id": task_id,
                    "previous_task_ids": [*others, current.task_id],
                    "status": ShotStatus.COMPLETED,
                    "generated_assets": [str(path) for path in take.output_artifacts],
                    "seed": take.seed,
                    "render_profile": take.render_profile,
                    "quality_warnings": list(take.quality_warnings),
                    "start_image": (
                        "generated"
                        if drawn
                        else "previous"
                        if take.start_from_task_id
                        else "photo"
                        if take.start_image_path
                        else "none"
                    ),
                    "start_image_path": (
                        str(take.start_image_path)
                        if take.start_image_path
                        else shot.start_image_path
                    ),
                    "picture_prompt": (
                        source.positive_prompt or "" if drawn else shot.picture_prompt
                    ),
                    "prompt": prompt,
                    "negative_prompt": take.negative_prompt or "",
                    "prompt_version": shot.prompt_version + (prompt != shot.prompt),
                }
            )
            updated = plan.model_copy(
                update={
                    "status": DirectorPlanStatus.QUEUED,
                    "shots": [new_shot if item.shot_id == shot_id else item for item in plan.shots],
                    "generation_jobs": [
                        job.model_copy(
                            update={"task_id": task_id, "status": "completed", "prompt": prompt}
                        )
                        if job.shot_id == shot_id
                        else job
                        for job in plan.generation_jobs
                    ],
                    **_final_video_reset(plan),
                }
            )
            connection.execute(
                """
                INSERT INTO task_events (task_id, created_at, event_type, message)
                VALUES (?, ?, 'progress', ?)
                """,
                (task_id, now, f"Selected as the current take of {shot_id}."),
            )
            connection.execute(
                """
                UPDATE director_plans SET status = ?, updated_at = ?, plan_json = ?
                WHERE plan_id = ?
                """,
                (updated.status.value, now, updated.model_dump_json(), plan_id),
            )
        return updated

    def set_director_finishing(
        self,
        plan_id: str,
        *,
        titles: list[TitleCue],
        end_card: EndCard | None,
        transition: TransitionStyle,
        transition_frames: int,
        fade_in_and_out: bool,
        subtitles: list[SubtitleCue],
        burn_in_subtitles: bool,
        voiceover_path: str | None,
        voiceover_start_frame: int,
    ) -> ProductionPlan:
        """Save text, voiceover, end card and transitions; assembly must be redone."""
        finished = {TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED}
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT plan_json FROM director_plans WHERE plan_id = ?", (plan_id,)
            ).fetchone()
            if row is None:
                raise KeyError(f"Unknown director plan: {plan_id}")
            plan = ProductionPlan.model_validate_json(row["plan_json"])
            changes: dict[str, object] = {
                "titles": titles,
                "end_card": end_card,
                "transition": transition,
                "transition_frames": transition_frames,
                "fade_in_and_out": fade_in_and_out,
                "subtitles": subtitles,
                "burn_in_subtitles": burn_in_subtitles,
                "voiceover_path": voiceover_path,
                "voiceover_start_frame": voiceover_start_frame,
            }
            if all(getattr(plan, name) == value for name, value in changes.items()):
                return plan
            changes["export_spec"] = plan.export_spec.model_copy(
                update={"audio_requested": bool(plan.soundtrack_path or voiceover_path)}
            )
            if plan.assembly_task_id is not None:
                found = connection.execute(
                    "SELECT task_json FROM tasks WHERE task_id = ?", (plan.assembly_task_id,)
                ).fetchone()
                if found and ProductionTask.model_validate_json(found["task_json"]).status not in (
                    finished
                ):
                    raise ValueError("Wait for final-video assembly to finish, or cancel it.")
                changes.update(_final_video_reset(plan))
                changes["status"] = DirectorPlanStatus.SHOTS_GENERATED
            # model_copy skips validation, so check the timing rules explicitly.
            updated = ProductionPlan.model_validate(plan.model_copy(update=changes).model_dump())
            connection.execute(
                """
                UPDATE director_plans SET status = ?, updated_at = ?, plan_json = ?
                WHERE plan_id = ?
                """,
                (updated.status.value, now, updated.model_dump_json(), plan_id),
            )
        return updated

    def set_director_shot_picture(
        self,
        plan_id: str,
        shot_id: str,
        task: ProductionTask,
    ) -> ProductionPlan:
        """Queue a start picture to be looked at before the shot's clip is rendered."""
        if task.kind is not TaskKind.COMFYUI_GENERATION or task.status is not TaskStatus.PENDING:
            raise ValueError("A start picture needs a new image task.")
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT plan_json FROM director_plans WHERE plan_id = ?", (plan_id,)
            ).fetchone()
            if row is None:
                raise KeyError(f"Unknown director plan: {plan_id}")
            plan = ProductionPlan.model_validate_json(row["plan_json"])
            if all(shot.shot_id != shot_id for shot in plan.shots):
                raise KeyError(f"Unknown director shot: {shot_id}")
            updated = plan.model_copy(
                update={
                    "shots": [
                        shot.model_copy(update={"picture_task_id": task.task_id})
                        if shot.shot_id == shot_id
                        else shot
                        for shot in plan.shots
                    ]
                }
            )
            connection.execute(
                """
                INSERT INTO tasks (task_id, title, status, created_at, task_json)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    task.task_id,
                    task.title,
                    task.status.value,
                    task.created_at.isoformat(),
                    task.model_dump_json(),
                ),
            )
            connection.execute(
                """
                INSERT INTO task_events (task_id, created_at, event_type, message)
                VALUES (?, ?, 'created', ?)
                """,
                (task.task_id, now, f"Drawing a start picture of {shot_id} for review."),
            )
            connection.execute(
                "UPDATE director_plans SET updated_at = ?, plan_json = ? WHERE plan_id = ?",
                (now, updated.model_dump_json(), plan_id),
            )
        return updated

    def set_director_shot_start(
        self,
        plan_id: str,
        shot_id: str,
        start_image: str,
        start_image_path: str | None,
        picture_prompt: str | None = None,
    ) -> ProductionPlan:
        """Choose what a shot's next take begins with. Existing takes are not changed."""
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT plan_json FROM director_plans WHERE plan_id = ?", (plan_id,)
            ).fetchone()
            if row is None:
                raise KeyError(f"Unknown director plan: {plan_id}")
            plan = ProductionPlan.model_validate_json(row["plan_json"])
            if all(shot.shot_id != shot_id for shot in plan.shots):
                raise KeyError(f"Unknown director shot: {shot_id}")
            shots = [
                shot.model_copy(
                    update={
                        "start_image": start_image,
                        "start_image_path": start_image_path,
                        **({} if picture_prompt is None else {"picture_prompt": picture_prompt}),
                    }
                )
                if shot.shot_id == shot_id
                else shot
                for shot in plan.shots
            ]
            # model_copy skips validation, so check the choice explicitly.
            updated = ProductionPlan.model_validate(
                plan.model_copy(update={"shots": shots}).model_dump()
            )
            connection.execute(
                "UPDATE director_plans SET updated_at = ?, plan_json = ? WHERE plan_id = ?",
                (now, updated.model_dump_json(), plan_id),
            )
        return updated

    def queue_director_assembly(self, plan: ProductionPlan, task: ProductionTask) -> None:
        if task.kind is not TaskKind.VIDEO_ASSEMBLY or task.director_plan_id != plan.plan_id:
            raise ValueError("A Director assembly task must reference its queued plan.")
        if task.status is not TaskStatus.PENDING:
            raise ValueError("A Director assembly task must start in pending state.")
        if plan.status is not DirectorPlanStatus.SHOTS_GENERATED:
            raise ValueError("All video shots must complete before assembly can be queued.")
        if not plan.generation_jobs or any(
            job.task != "video_clip" or job.status != TaskStatus.COMPLETED.value
            for job in plan.generation_jobs
        ):
            raise ValueError("Every Director video clip must be completed before assembly.")
        shot_task_ids = {shot.task_id for shot in plan.shots}
        if None in shot_task_ids or set(task.dependencies) != shot_task_ids:
            raise ValueError("Assembly must depend on every generated video shot task.")
        if plan.assembly_task_id is not None:
            raise ValueError("A Director assembly task has already been queued.")

        updated_plan = plan.model_copy(update={"assembly_task_id": task.task_id})
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT status FROM director_plans WHERE plan_id = ?", (plan.plan_id,)
            ).fetchone()
            if row is None:
                raise KeyError(f"Unknown director plan: {plan.plan_id}")
            if row["status"] != DirectorPlanStatus.SHOTS_GENERATED.value:
                raise ValueError("Director shot generation is not complete.")
            for dependency_id in task.dependencies:
                dependency = connection.execute(
                    "SELECT status FROM tasks WHERE task_id = ?", (dependency_id,)
                ).fetchone()
                if dependency is None or dependency["status"] != TaskStatus.COMPLETED.value:
                    raise ValueError("Every video shot task must be completed before assembly.")
            connection.execute(
                """
                INSERT INTO tasks (task_id, title, status, created_at, task_json)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    task.task_id,
                    task.title,
                    task.status.value,
                    task.created_at.isoformat(),
                    task.model_dump_json(),
                ),
            )
            connection.executemany(
                """
                INSERT INTO task_dependencies (task_id, dependency_id)
                VALUES (?, ?)
                """,
                [(task.task_id, dependency_id) for dependency_id in task.dependencies],
            )
            connection.execute(
                """
                INSERT INTO task_events (task_id, created_at, event_type, message)
                VALUES (?, ?, 'created', ?)
                """,
                (task.task_id, now, f"Queued final-video assembly for {plan.plan_id}."),
            )
            connection.execute(
                """
                UPDATE director_plans SET updated_at = ?, plan_json = ?
                WHERE plan_id = ?
                """,
                (now, updated_plan.model_dump_json(), plan.plan_id),
            )

    def add_task(self, task: ProductionTask) -> None:
        with self._connect() as connection:
            if task.task_id in task.dependencies:
                raise ValueError("A task cannot depend on itself")
            for dependency_id in task.dependencies:
                dependency = connection.execute(
                    "SELECT 1 FROM tasks WHERE task_id = ?", (dependency_id,)
                ).fetchone()
                if dependency is None:
                    raise ValueError(f"Unknown task dependency: {dependency_id}")
            connection.execute(
                """
                INSERT INTO tasks (task_id, title, status, created_at, task_json)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    task.task_id,
                    task.title,
                    task.status.value,
                    task.created_at.isoformat(),
                    task.model_dump_json(),
                ),
            )
            connection.executemany(
                """
                INSERT INTO task_dependencies (task_id, dependency_id)
                VALUES (?, ?)
                """,
                [(task.task_id, dependency_id) for dependency_id in task.dependencies],
            )

    def list_tasks(self, limit: int = 100) -> list[ProductionTask]:
        if not 1 <= limit <= 1000:
            raise ValueError("Task limit must be between 1 and 1000")
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT task_json FROM tasks ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [ProductionTask.model_validate(json.loads(row["task_json"])) for row in rows]

    def get_task(self, task_id: str) -> ProductionTask | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT task_json FROM tasks WHERE task_id = ?", (task_id,)
            ).fetchone()
        return ProductionTask.model_validate(json.loads(row["task_json"])) if row else None

    def transition(
        self,
        task_id: str,
        new_status: TaskStatus,
        *,
        message: str,
        updates: dict[str, Any] | None = None,
    ) -> ProductionTask:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT task_json FROM tasks WHERE task_id = ?", (task_id,)
            ).fetchone()
            if row is None:
                raise KeyError(f"Unknown task: {task_id}")
            task = ProductionTask.model_validate(json.loads(row["task_json"]))
            if new_status not in VALID_TRANSITIONS[task.status]:
                raise ValueError(
                    f"Invalid task transition: {task.status.value} -> {new_status.value}"
                )
            now = datetime.now(timezone.utc)
            changes: dict[str, Any] = {
                "status": new_status,
                "current_step": message,
                "last_progress_at": now,
            }
            if new_status == TaskStatus.RUNNING and task.started_at is None:
                changes["started_at"] = now
            if new_status in {
                TaskStatus.FAILED,
                TaskStatus.COMPLETED,
                TaskStatus.CANCELLED,
            }:
                changes["finished_at"] = now
            changes.update(updates or {})
            updated_task = task.model_copy(update=changes)
            self._save(connection, updated_task)
            connection.execute(
                """
                INSERT INTO task_events (task_id, created_at, event_type, message)
                VALUES (?, ?, 'status', ?)
                """,
                (task_id, now.isoformat(), f"{task.status.value} -> {new_status.value}: {message}"),
            )
        return updated_task

    def update_task(self, task: ProductionTask, *, event: str | None = None) -> None:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT status, task_json FROM tasks WHERE task_id = ?", (task.task_id,)
            ).fetchone()
            if row is None:
                raise KeyError(f"Unknown task: {task.task_id}")
            if row["status"] != task.status.value:
                raise ValueError("Task status changes must use transition()")
            stored = ProductionTask.model_validate(json.loads(row["task_json"]))
            if stored.dependencies != task.dependencies:
                raise ValueError("Task dependencies cannot be changed after task creation")
            self._save(connection, task)
            if event:
                connection.execute(
                    """
                    INSERT INTO task_events (task_id, created_at, event_type, message)
                    VALUES (?, ?, 'progress', ?)
                    """,
                    (task.task_id, datetime.now(timezone.utc).isoformat(), event),
                )

    def list_events(self, task_id: str, limit: int = 100) -> list[dict[str, str]]:
        if not 1 <= limit <= 1000:
            raise ValueError("Event limit must be between 1 and 1000")
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT created_at, event_type, message FROM task_events
                WHERE task_id = ? ORDER BY event_id DESC LIMIT ?
                """,
                (task_id, limit),
            ).fetchall()
        return [dict(row) for row in reversed(rows)]

    def integrity_check(self) -> str:
        with self._connect() as connection:
            row = connection.execute("PRAGMA quick_check").fetchone()
        return str(row[0])

    def claim_next_pending(self) -> ProductionTask | None:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            rows = connection.execute(
                """
                SELECT task_json FROM tasks
                WHERE status IN (?, ?) ORDER BY created_at LIMIT 1000
                """,
                (
                    TaskStatus.PENDING.value,
                    TaskStatus.WAITING_FOR_DEPENDENCIES.value,
                ),
            ).fetchall()
            for row in rows:
                task = ProductionTask.model_validate(json.loads(row["task_json"]))
                now = datetime.now(timezone.utc)
                if (
                    task.status is TaskStatus.PENDING
                    and task.next_retry_at
                    and task.next_retry_at > now
                ):
                    continue
                dependency_statuses: list[TaskStatus] = []
                missing_dependency: str | None = None
                for dependency_id in task.dependencies:
                    dependency = connection.execute(
                        "SELECT status FROM tasks WHERE task_id = ?", (dependency_id,)
                    ).fetchone()
                    if dependency is None:
                        missing_dependency = dependency_id
                        break
                    dependency_statuses.append(TaskStatus(dependency["status"]))
                if missing_dependency is not None:
                    self._set_claim_status(
                        connection,
                        task,
                        TaskStatus.FAILED,
                        f"Dependency {missing_dependency} no longer exists.",
                        now,
                        error_info=f"Missing task dependency: {missing_dependency}",
                    )
                    continue
                failed_dependency = next(
                    (
                        dependency_id
                        for dependency_id, status in zip(task.dependencies, dependency_statuses)
                        if status in {TaskStatus.FAILED, TaskStatus.CANCELLED}
                    ),
                    None,
                )
                if failed_dependency is not None:
                    self._set_claim_status(
                        connection,
                        task,
                        TaskStatus.FAILED,
                        f"Dependency {failed_dependency} did not complete.",
                        now,
                        error_info=f"Dependency {failed_dependency} ended unsuccessfully.",
                    )
                    continue
                if any(status is not TaskStatus.COMPLETED for status in dependency_statuses):
                    if task.status is TaskStatus.PENDING:
                        self._set_claim_status(
                            connection,
                            task,
                            TaskStatus.WAITING_FOR_DEPENDENCIES,
                            "Waiting for prerequisite tasks to complete.",
                            now,
                        )
                    continue
                if task.status is TaskStatus.WAITING_FOR_DEPENDENCIES:
                    self._set_claim_status(
                        connection,
                        task,
                        TaskStatus.PENDING,
                        "All prerequisites completed; task is ready to run.",
                        now,
                    )
                    task = task.model_copy(update={"status": TaskStatus.PENDING})
                claimed = task.model_copy(
                    update={
                        "status": TaskStatus.PLANNING,
                        "current_step": "Planning task",
                        "last_progress_at": now,
                        "next_retry_at": None,
                    }
                )
                cursor = connection.execute(
                    """
                    UPDATE tasks SET status = ?, task_json = ?
                    WHERE task_id = ? AND status = ?
                    """,
                    (
                        TaskStatus.PLANNING.value,
                        claimed.model_dump_json(),
                        task.task_id,
                        task.status.value,
                    ),
                )
                if cursor.rowcount != 1:
                    continue
                connection.execute(
                    """
                    INSERT INTO task_events (task_id, created_at, event_type, message)
                    VALUES (?, ?, 'status', ?)
                    """,
                    (
                        task.task_id,
                        now.isoformat(),
                        f"{task.status.value} -> planning: Planning task",
                    ),
                )
                return claimed
        return None

    def recover_interrupted_tasks(self) -> int:
        interrupted = {
            TaskStatus.PLANNING,
            TaskStatus.AWAITING_APPROVAL,
            TaskStatus.NEEDS_APPROVAL,
            TaskStatus.READY,
            TaskStatus.RUNNING,
            TaskStatus.VERIFYING,
            TaskStatus.RETRYING,
        }
        statuses = sorted(status.value for status in interrupted)
        placeholders = ",".join("?" * len(statuses))
        with self._connect() as connection:
            task_ids = [
                row["task_id"]
                for row in connection.execute(
                    f"SELECT task_id FROM tasks WHERE status IN ({placeholders})",
                    statuses,
                )
            ]
        recovered = 0
        for task_id in task_ids:
            self.transition(
                task_id,
                TaskStatus.FAILED,
                message="Interrupted by application restart; review logs before retrying.",
                updates={
                    "error_info": "Task was interrupted when the application last exited.",
                    "finished_at": datetime.now(timezone.utc),
                },
            )
            recovered += 1
        return recovered

    @staticmethod
    def _set_claim_status(
        connection: sqlite3.Connection,
        task: ProductionTask,
        status: TaskStatus,
        message: str,
        timestamp: datetime,
        *,
        error_info: str | None = None,
    ) -> None:
        updated = task.model_copy(
            update={
                "status": status,
                "current_step": message,
                "last_progress_at": timestamp,
                "finished_at": timestamp if status is TaskStatus.FAILED else task.finished_at,
                "error_info": error_info if error_info is not None else task.error_info,
            }
        )
        connection.execute(
            "UPDATE tasks SET status = ?, task_json = ? WHERE task_id = ?",
            (status.value, updated.model_dump_json(), task.task_id),
        )
        connection.execute(
            """
            INSERT INTO task_events (task_id, created_at, event_type, message)
            VALUES (?, ?, 'status', ?)
            """,
            (
                task.task_id,
                timestamp.isoformat(),
                f"{task.status.value} -> {status.value}: {message}",
            ),
        )

    @staticmethod
    def _save(connection: sqlite3.Connection, task: ProductionTask) -> None:
        connection.execute(
            """
            UPDATE tasks SET title = ?, status = ?, created_at = ?, task_json = ?
            WHERE task_id = ?
            """,
            (
                task.title,
                task.status.value,
                task.created_at.isoformat(),
                task.model_dump_json(),
                task.task_id,
            ),
        )

    @contextmanager
    def _connect(self) -> Generator[sqlite3.Connection, None, None]:
        connection = sqlite3.connect(self.database_path, timeout=5)
        try:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            with connection:
                yield connection
        finally:
            connection.close()


def _final_video_reset(plan: ProductionPlan) -> dict[str, object]:
    """Plan changes that retire the current final video while keeping its file listed."""
    final_videos = list(plan.previous_final_videos)
    if plan.final_video_path is not None:
        final_videos.append(plan.final_video_path)
    return {
        "assembly_task_id": None,
        "final_video_path": None,
        "previous_final_videos": final_videos,
        "validation_checks": [
            check for check in plan.validation_checks if check.name != "final_video"
        ],
    }
