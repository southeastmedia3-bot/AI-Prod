from __future__ import annotations

import logging
import subprocess
import threading
import time
import traceback
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from fractions import Fraction
from pathlib import Path

from PySide6.QtGui import QImageReader

from ai_production_pipeline_studio.config import AppSettings
from ai_production_pipeline_studio.director import DirectorPlanStatus, ValidationCheck
from ai_production_pipeline_studio.gpu import GpuWatch, wait_until_cool
from ai_production_pipeline_studio.integrations.blender import (
    BlenderTaskCancelled,
    BlenderTaskResult,
    create_starter_scene,
    find_blender,
    inspect_blender,
    render_headphones_cg_campaign,
)
from ai_production_pipeline_studio.integrations.comfyui import (
    ComfyJobState,
    ComfyJobUpdate,
    ComfyUIClient,
    ComfyUIConnectionError,
    ComfyWorkflowSpec,
    PromptInputBinding,
    combined_negative_prompt,
    load_workflow_spec,
    renderable_frame_count,
)
from ai_production_pipeline_studio.media import (
    assemble_video_clips,
    extract_last_frame,
    find_media_executable,
    inspect_clip_picture,
    normalize_video_clip,
    probe_media_file,
)
from ai_production_pipeline_studio.model_routing import (
    stable_task_seed,
    uses_legacy_workflow_route,
    workflow_for_output,
)
from ai_production_pipeline_studio.qwen import release_qwen_model
from ai_production_pipeline_studio.storage import TaskStore
from ai_production_pipeline_studio.subtitles import format_srt
from ai_production_pipeline_studio.tasks import (
    VALID_TRANSITIONS,
    ProductionTask,
    TaskKind,
    TaskStatus,
)

logger = logging.getLogger(__name__)


_PICTURE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}


class TaskEngine:
    """Single-worker, restart-aware executor for local production tasks."""

    def __init__(
        self,
        store: TaskStore,
        settings: AppSettings,
        *,
        on_change: Callable[[], None] | None = None,
        service_check_interval_seconds: float = 10.0,
    ) -> None:
        self.store = store
        self.settings = settings
        self.on_change = on_change
        self._wake_event = threading.Event()
        self._shutdown_event = threading.Event()
        self._active_lock = threading.Lock()
        self._active: dict[str, threading.Event] = {}
        # Tasks that began waiting for ComfyUI in this session. Older waiting tasks
        # are left for a manual retry so that opening the app never starts a render.
        self._waiting: set[str] = set()
        self._service_check_interval = service_check_interval_seconds
        self._next_service_check = 0.0
        # The workflow ComfyUI last ran, so that its models can be freed before another.
        self._last_workflow: Path | None = None
        self._thread = threading.Thread(
            target=self._run,
            name="production-task-worker",
            daemon=True,
        )

    def start(self) -> int:
        recovered = self.store.recover_interrupted_tasks()
        self._thread.start()
        self._wake_event.set()
        return recovered

    def wake(self) -> None:
        self._wake_event.set()

    def stop(self) -> None:
        self._shutdown_event.set()
        with self._active_lock:
            for cancellation in self._active.values():
                cancellation.set()
        self._wake_event.set()
        if self._thread.is_alive():
            self._thread.join(timeout=5)

    def retry(self, task_id: str) -> None:
        task = self.store.get_task(task_id)
        if task is None:
            raise KeyError(f"Unknown task: {task_id}")
        if task.status not in {TaskStatus.FAILED, TaskStatus.WAITING_FOR_SERVICE}:
            raise ValueError(f"Cannot retry a task in {task.status.value} state")
        if task.retry_count >= self.settings.task_retry_limit:
            raise ValueError(
                f"Retry limit reached ({self.settings.task_retry_limit}). "
                "Increase the configured retry limit only after reviewing the failure."
            )
        retry_count = task.retry_count + 1
        delay = min(
            self.settings.task_retry_base_delay_seconds * (2 ** (retry_count - 1)),
            3600.0,
        )
        retry_at = datetime.now(timezone.utc) + timedelta(seconds=delay)
        self.store.transition(
            task_id,
            TaskStatus.RETRYING,
            message="Retry requested",
            updates={
                "retry_count": retry_count,
                "error_info": None,
                "started_at": None,
                "finished_at": None,
                "cancel_requested": False,
                "next_retry_at": retry_at,
            },
        )
        self.store.transition(
            task_id,
            TaskStatus.PENDING,
            message=f"Retry scheduled after {delay:g}s backoff",
            updates={
                "progress": 0,
                "current_step": f"Retry scheduled for {retry_at.astimezone().isoformat()}",
            },
        )
        self._notify()

    def cancel(self, task_id: str) -> None:
        task = self.store.get_task(task_id)
        if task is None:
            raise KeyError(f"Unknown task: {task_id}")
        with self._active_lock:
            cancellation = self._active.get(task_id)
            if cancellation is not None:
                cancellation.set()
        self.store.transition(
            task_id,
            TaskStatus.CANCELLED,
            message="Cancelled by user",
            updates={"cancel_requested": True},
        )
        self._notify()

    def _run(self) -> None:
        while not self._shutdown_event.is_set():
            try:
                self._resume_waiting_tasks()
            except Exception:
                logger.exception("Could not resume tasks waiting for ComfyUI")
            task = self.store.claim_next_pending()
            if task is None:
                self._wake_event.wait(timeout=0.5)
                self._wake_event.clear()
                continue
            cancellation = threading.Event()
            with self._active_lock:
                self._active[task.task_id] = cancellation
            try:
                self._execute(task, cancellation)
            except BlenderTaskCancelled:
                if self._shutdown_event.is_set():
                    self._record_shutdown_interruption(task.task_id)
                    continue
                current = self.store.get_task(task.task_id)
                if current is not None and current.status is not TaskStatus.CANCELLED:
                    self.store.transition(
                        task.task_id,
                        TaskStatus.CANCELLED,
                        message="Task process cancelled",
                        updates={"cancel_requested": True},
                    )
            except Exception as exc:
                if self._shutdown_event.is_set():
                    logger.info("Production task %s interrupted by shutdown", task.task_id)
                    self._record_shutdown_interruption(task.task_id)
                    continue
                logger.exception("Production task %s failed", task.task_id)
                current = self.store.get_task(task.task_id)
                if current is not None and TaskStatus.FAILED in self._allowed_transitions(
                    current.status
                ):
                    detail = f"{type(exc).__name__}: {exc}\n{traceback.format_exc()}"
                    failed = self.store.transition(
                        task.task_id,
                        TaskStatus.FAILED,
                        message="Task failed; inspect error details",
                        updates={"error_info": detail[-8000:]},
                    )
                    self._append_log(failed, detail)
            finally:
                with self._active_lock:
                    self._active.pop(task.task_id, None)
                self._notify()

    def _resume_waiting_tasks(self) -> None:
        """Requeue tasks that never reached ComfyUI once its API answers again."""
        if not self._waiting or time.monotonic() < self._next_service_check:
            return
        self._next_service_check = time.monotonic() + self._service_check_interval
        for task_id in list(self._waiting):
            task = self.store.get_task(task_id)
            if task is None or task.status is not TaskStatus.WAITING_FOR_SERVICE:
                self._waiting.discard(task_id)
        if not self._waiting:
            return
        try:
            ComfyUIClient(
                self.settings.comfyui_base_url,
                self.settings.connection_timeout_seconds,
            ).health_check()
        except ComfyUIConnectionError:
            return
        for task_id in list(self._waiting):
            self._waiting.discard(task_id)
            try:
                self.store.transition(
                    task_id,
                    TaskStatus.RETRYING,
                    message="ComfyUI is available again; resuming",
                    updates={"error_info": None, "started_at": None},
                )
                self.store.transition(
                    task_id,
                    TaskStatus.PENDING,
                    message="Resumed after waiting for ComfyUI",
                    updates={"progress": 0},
                )
            except (KeyError, ValueError):
                logger.info("Task %s changed while it was being resumed", task_id)
        self._notify()

    def _record_shutdown_interruption(self, task_id: str) -> None:
        """Leave a task stopped by app shutdown retryable; only users cancel tasks."""
        current = self.store.get_task(task_id)
        if current is None or TaskStatus.FAILED not in self._allowed_transitions(current.status):
            return
        self.store.transition(
            task_id,
            TaskStatus.FAILED,
            message="Interrupted by application shutdown; retry to run it again.",
            updates={"error_info": "Task was interrupted because the application closed."},
        )

    def _execute(self, task: ProductionTask, cancellation: threading.Event) -> None:
        if _requires_comfyui(task):
            self._execute_comfyui(task, cancellation)
            return
        if task.kind is TaskKind.VIDEO_ASSEMBLY:
            self._execute_video_assembly(task, cancellation)
            return
        if task.kind is TaskKind.BLENDER_CG_CAMPAIGN:
            self._execute_blender_cg_campaign(task, cancellation)
            return

        executable = find_blender(self.settings.blender_executable)
        if executable is None:
            raise RuntimeError(
                "Blender executable was not found. Configure its path in Diagnostics."
            )
        installation = inspect_blender(executable)
        plan = [
            f"Use local Blender {installation.version}.",
            "Create a new disposable scene containing a cube.",
            "Save the .blend file in the application output directory.",
            "Reopen the saved project in Blender and verify the mesh object.",
        ]
        self.store.transition(
            task.task_id,
            TaskStatus.READY,
            message="Plan ready; local Blender scene operation selected",
            updates={"plan": plan, "progress": 5, "current_step": "Plan ready"},
        )
        self.store.transition(
            task.task_id,
            TaskStatus.RUNNING,
            message="Creating disposable Blender starter scene",
            updates={"progress": 10, "current_step": "Starting Blender"},
        )
        self._notify()

        def verify_saved_file(artifact: Path) -> None:
            current = self.store.get_task(task.task_id)
            if current is None or current.status is TaskStatus.CANCELLED:
                cancellation.set()
                return
            self.store.transition(
                task.task_id,
                TaskStatus.VERIFYING,
                message="Reopening saved Blender project and checking scene contents",
                updates={
                    "progress": 80,
                    "current_step": "Verifying saved .blend file",
                    "output_artifacts": [artifact],
                },
            )
            self._notify()

        result: BlenderTaskResult = create_starter_scene(
            executable,
            self.settings.data_dir / "output",
            task.task_id,
            task.title,
            timeout_seconds=self.settings.blender_task_timeout_seconds,
            cancel_event=cancellation,
            on_saved=verify_saved_file,
        )
        current = self.store.get_task(task.task_id)
        if current is None or current.status is TaskStatus.CANCELLED:
            return
        self._append_log(current, result.log)
        self.store.transition(
            task.task_id,
            TaskStatus.COMPLETED,
            message="Blender project saved and reopened successfully",
            updates={
                "progress": 100,
                "current_step": "Completed and verified",
                "output_artifacts": [result.artifact],
                "error_info": None,
                "finished_at": datetime.now(timezone.utc),
            },
        )

    def _execute_blender_cg_campaign(
        self,
        task: ProductionTask,
        cancellation: threading.Event,
    ) -> None:
        blender = find_blender(self.settings.blender_executable)
        if blender is None:
            raise RuntimeError(
                "Blender executable was not found. Configure its path in Diagnostics."
            )
        installation = inspect_blender(blender)
        ffmpeg = find_media_executable("ffmpeg", self.settings.ffmpeg_executable)
        if ffmpeg is None:
            raise RuntimeError(
                "FFmpeg was not found. Configure its path in Settings or install FFmpeg."
            )
        ffprobe = find_media_executable("ffprobe", self.settings.ffprobe_executable)
        if ffprobe is None:
            raise RuntimeError(
                "FFprobe was not found. Configure its path in Settings or install FFmpeg."
            )

        profile = task.campaign_profile or "final"
        width, height = (960, 540) if profile == "draft" else (1920, 1080)
        output_path = (
            self.settings.data_dir
            / "output"
            / "blender-campaigns"
            / task.task_id
            / f"headphones-cg-campaign-{profile}.mp4"
        )
        blend_path = output_path.with_suffix(".blend")
        self.store.transition(
            task.task_id,
            TaskStatus.READY,
            message="Blender CGI campaign plan ready",
            updates={
                "plan": [
                    f"Use local Blender {installation.version}.",
                    "Render the fixed unbranded four-shot headphones CGI campaign.",
                    f"Export 900 frames at {width}x{height} and 30 fps using FFmpeg.",
                    "Verify the H.264 video stream, exact frame target, and full decode.",
                ],
                "progress": 5,
                "current_step": "Campaign render plan ready",
            },
        )
        self.store.transition(
            task.task_id,
            TaskStatus.RUNNING,
            message="Rendering Blender CGI headphones campaign",
            updates={"progress": 10, "current_step": "Rendering 900 frames in Blender"},
        )
        self._notify()

        last_render_progress = 10

        def update_render_status(progress: int, step: str) -> None:
            nonlocal last_render_progress
            current = self.store.get_task(task.task_id)
            if current is None or current.status is TaskStatus.CANCELLED:
                cancellation.set()
                return
            if progress <= last_render_progress:
                return
            last_render_progress = progress
            self.store.update_task(
                current.model_copy(
                    update={
                        "progress": progress,
                        "current_step": step,
                        "last_progress_at": datetime.now(timezone.utc),
                    }
                ),
                event=step,
            )
            self._notify()

        def update_render_progress(frame: int) -> None:
            progress = min(75, 10 + round(frame * 65 / 900))
            update_render_status(progress, f"Rendered Blender frame {frame}/900")

        def update_encoding_status(stage: str) -> None:
            if stage == "encoding":
                update_render_status(78, "Encoding H.264 MP4 with FFmpeg")
            elif stage == "encoded":
                update_render_status(82, "MP4 encoded; preparing video validation")

        result: BlenderTaskResult = render_headphones_cg_campaign(
            blender,
            output_path,
            ffmpeg,
            width=width,
            height=height,
            timeout_seconds=self.settings.blender_campaign_timeout_seconds,
            cancel_event=cancellation,
            on_progress=update_render_progress,
            on_status=update_encoding_status,
        )
        if cancellation.is_set():
            return
        self._append_log(task, result.log)
        self.store.transition(
            task.task_id,
            TaskStatus.VERIFYING,
            message="Validating Blender CGI campaign export",
            updates={
                "progress": 85,
                "current_step": "Checking video metadata and decoding all frames",
                "output_artifacts": [result.artifact],
            },
        )
        self._notify()

        metadata = probe_media_file(
            result.artifact,
            ffprobe_executable=ffprobe,
        )
        expected: dict[str, object] = {
            "has_video": True,
            "has_audio": False,
            "frame_count": 900,
            "width": width,
            "height": height,
            "video_codec": "h264",
        }
        mismatches: dict[str, tuple[object, object | None]] = {
            key: (value, metadata.get(key))
            for key, value in expected.items()
            if metadata.get(key) != value
        }
        frame_rate = metadata.get("frame_rate")
        if not isinstance(frame_rate, (int, float)) or abs(frame_rate - 30.0) > 0.001:
            mismatches["frame_rate"] = (30.0, frame_rate)
        file_size = metadata.get("file_size")
        if not isinstance(file_size, int) or file_size <= 0:
            mismatches["file_size"] = ("positive integer", file_size)
        video_streams = metadata.get("video_streams")
        if not isinstance(video_streams, list):
            mismatches["video_streams"] = (1, "missing or invalid stream list")
        elif not video_streams:
            mismatches["video_streams"] = (1, 0)
        elif video_streams[1:]:
            mismatches["video_streams"] = (1, "multiple streams")
        duration = metadata.get("duration_seconds")
        if not isinstance(duration, (int, float)) or abs(duration - 30.0) > 0.001:
            mismatches["duration_seconds"] = (30.0, duration)
        if mismatches:
            raise RuntimeError(
                f"Campaign {profile} video metadata validation failed: {mismatches}"
            )

        try:
            decoded = subprocess.run(
                [str(ffmpeg), "-v", "error", "-i", str(result.artifact), "-f", "null", "-"],
                capture_output=True,
                text=True,
                check=False,
                timeout=self.settings.blender_campaign_timeout_seconds,
            )
        except subprocess.TimeoutExpired as exc:
            raise TimeoutError("FFmpeg full-decode validation exceeded its timeout.") from exc
        if decoded.returncode != 0:
            detail = (decoded.stderr or decoded.stdout).strip()
            raise RuntimeError(f"FFmpeg could not fully decode the campaign video: {detail[-4000:]}")
        if cancellation.is_set():
            return

        current = self.store.get_task(task.task_id)
        if current is None or current.status is TaskStatus.CANCELLED:
            return
        artifacts = [result.artifact]
        if blend_path.is_file():
            artifacts.append(blend_path)
        self.store.transition(
            task.task_id,
            TaskStatus.COMPLETED,
            message="Blender CGI campaign rendered and fully validated",
            updates={
                "progress": 100,
                "current_step": (
                    f"30-second {profile} H.264 campaign passed validation"
                ),
                "output_artifacts": artifacts,
                "error_info": None,
                "finished_at": datetime.now(timezone.utc),
            },
        )

    def _execute_video_assembly(
        self,
        task: ProductionTask,
        cancellation: threading.Event,
    ) -> None:
        if task.director_plan_id is None:
            raise RuntimeError("Video assembly task has no Director plan ID.")
        plan = self.store.get_director_plan(task.director_plan_id)
        if plan is None:
            raise RuntimeError(f"Director plan not found: {task.director_plan_id}")
        if plan.assembly_task_id != task.task_id:
            raise RuntimeError("Director plan does not reference this assembly task.")
        if plan.final_video_path is not None:
            raise RuntimeError("This Director plan already has a final video.")

        soundtrack = Path(plan.soundtrack_path).expanduser() if plan.soundtrack_path else None
        if soundtrack is not None and not soundtrack.is_file():
            raise FileNotFoundError(f"Director soundtrack not found: {soundtrack}")

        voiceover = Path(plan.voiceover_path).expanduser() if plan.voiceover_path else None
        if voiceover is not None and not voiceover.is_file():
            raise FileNotFoundError(f"Director voiceover not found: {voiceover}")

        clips: list[tuple[str | Path, int]] = []
        for shot in sorted(plan.shots, key=lambda item: item.start_frame):
            if shot.task_id is None:
                raise RuntimeError(f"Shot {shot.shot_id} has no completed video task.")
            shot_task = self.store.get_task(shot.task_id)
            if shot_task is None or shot_task.status is not TaskStatus.COMPLETED:
                raise RuntimeError(f"Video task for shot {shot.shot_id} is not completed.")
            video_paths: list[Path] = []
            for artifact in shot_task.output_artifacts:
                metadata = probe_media_file(
                    artifact,
                    ffprobe_executable=self.settings.ffprobe_executable,
                )
                if metadata["has_video"] is True:
                    video_paths.append(artifact)
            if len(video_paths) != 1:
                raise RuntimeError(
                    f"Shot {shot.shot_id} must have exactly one verified video artifact; "
                    f"found {len(video_paths)}."
                )
            clips.append((video_paths[0], shot.duration_frames))

        output_directory = self.settings.data_dir / "output" / "director" / plan.plan_id
        output_path = _next_final_video_path(output_directory, plan.plan_id)
        self.store.transition(
            task.task_id,
            TaskStatus.READY,
            message="All generated video clips are ready for timeline assembly",
            updates={
                "progress": 5,
                "current_step": "Video clips validated",
                "plan": [
                    "Verify every shot clip and its exact frame target.",
                    "Normalize clips to the planned output dimensions and frame rate.",
                    "Concatenate clips in timeline order and encode H.264 MP4.",
                    f"Draw {len(plan.titles)} title(s)"
                    + (" and the end card." if plan.end_card else "; no end card."),
                    f"Add {len(plan.subtitles)} subtitle(s)"
                    + (", drawn on the picture." if plan.burn_in_subtitles else " as a file."),
                    f"Shot transition: {plan.transition.replace('_', ' ')}"
                    + ("; fade in and out." if plan.fade_in_and_out else "."),
                    _audio_step(soundtrack, voiceover),
                    "Validate final frame count, frame rate, dimensions and audio policy.",
                ],
            },
        )
        self.store.transition(
            task.task_id,
            TaskStatus.RUNNING,
            message="Assembling final video timeline",
            updates={"progress": 10, "current_step": "Encoding timeline with FFmpeg"},
        )
        result = assemble_video_clips(
            clips,
            output_path=output_path,
            width=plan.export_spec.width,
            height=plan.export_spec.height,
            frame_rate_numerator=plan.frame_rate_numerator,
            frame_rate_denominator=plan.frame_rate_denominator,
            total_frames=plan.target_total_frames,
            ffmpeg_executable=self.settings.ffmpeg_executable,
            ffprobe_executable=self.settings.ffprobe_executable,
            soundtrack_path=soundtrack,
            voiceover_path=voiceover,
            voiceover_start_frame=plan.voiceover_start_frame,
            titles=plan.titles,
            end_card=plan.end_card,
            transition=plan.transition,
            transition_frames=plan.transition_frames,
            fade_in_and_out=plan.fade_in_and_out,
            subtitles=plan.subtitles if plan.burn_in_subtitles else (),
            cancel_event=cancellation,
            timeout_seconds=self.settings.comfyui_execution_timeout_seconds,
        )
        if cancellation.is_set():
            return
        artifact = Path(result["path"])
        current = self.store.get_task(task.task_id)
        if current is None or current.status is TaskStatus.CANCELLED:
            return
        artifacts = [artifact]
        if plan.subtitles:
            # Beside the video, players load it automatically. When the words are already
            # in the picture that would show them twice, so it goes in a subfolder.
            subtitle_file = artifact.with_suffix(".srt")
            if plan.burn_in_subtitles:
                subtitle_file = artifact.parent / "captions" / subtitle_file.name
                subtitle_file.parent.mkdir(exist_ok=True)
            frame_rate = Fraction(plan.frame_rate_numerator, plan.frame_rate_denominator)
            subtitle_file.write_text(format_srt(plan.subtitles, frame_rate), encoding="utf-8")
            artifacts.append(subtitle_file)
        self.store.transition(
            task.task_id,
            TaskStatus.VERIFYING,
            message="Verifying the assembled final video",
            updates={
                "progress": 90,
                "current_step": "Final video passed FFprobe checks",
                "output_artifacts": artifacts,
            },
        )
        completed_plan = plan.model_copy(
            update={
                "status": DirectorPlanStatus.COMPLETED,
                "final_video_path": str(artifact),
                "validation_checks": [
                    *plan.validation_checks,
                    ValidationCheck(
                        name="final_video",
                        status="passed",
                        detail=(
                            f"{result['frame_count']} frames, {result['width']}x"
                            f"{result['height']}, {result['frame_rate']} fps, "
                            f"{result['video_codec']}, "
                            f"{'with AAC audio' if result.get('has_audio') else 'without audio'}; "
                            f"{len(plan.titles)} title(s), "
                            f"{'with' if plan.end_card else 'no'} end card."
                        ),
                    ),
                ],
            }
        )
        self.store.update_director_plan(completed_plan)
        self.store.transition(
            task.task_id,
            TaskStatus.COMPLETED,
            message="Final video assembled and validated",
            updates={
                "progress": 100,
                "current_step": "Final video ready",
                "error_info": None,
                "finished_at": datetime.now(timezone.utc),
            },
        )

    def _upload_start_image(
        self,
        client: ComfyUIClient,
        task: ProductionTask,
        spec: ComfyWorkflowSpec,
    ) -> str | None:
        """Send the picture a clip begins with to ComfyUI, if the task has one."""
        if task.start_image_path is None and task.start_from_task_id is None:
            return None
        if spec.image_input is None:
            raise RuntimeError(
                "This task starts from a picture, but its workflow has no start-image input."
            )
        if task.start_from_task_id is not None:
            source = self.store.get_task(task.start_from_task_id)
            if source is None or source.status is not TaskStatus.COMPLETED:
                raise RuntimeError("The take this shot continues from is not completed.")
            if source.kind is TaskKind.COMFYUI_GENERATION:
                # A picture drawn for this shot is used as it is.
                drawn = [
                    path
                    for path in source.output_artifacts
                    if path.suffix.lower() in _PICTURE_SUFFIXES
                ]
                if len(drawn) != 1:
                    raise RuntimeError("The start picture task has no single picture.")
                picture = drawn[0]
            else:
                clips = [
                    path
                    for path in source.output_artifacts
                    if probe_media_file(path, ffprobe_executable=self.settings.ffprobe_executable)[
                        "has_video"
                    ]
                ]
                if len(clips) != 1:
                    raise RuntimeError("The take this shot continues from has no single video clip.")
                picture = extract_last_frame(
                    clips[0],
                    output_path=self.settings.data_dir / "start_frames" / f"{task.task_id}.png",
                    ffmpeg_executable=self.settings.ffmpeg_executable,
                    ffprobe_executable=self.settings.ffprobe_executable,
                )
        else:
            picture = task.start_image_path
            if not picture.is_file():
                raise FileNotFoundError(f"Start photo not found: {picture}")
        suffix = picture.suffix.lower()
        if suffix not in _PICTURE_SUFFIXES:
            suffix = ".png"
        return client.upload_image(picture, f"studio_start_{task.task_id}{suffix}")

    def _cool_gpu(self, task: ProductionTask, cancellation: threading.Event) -> None:
        """Hold the next render back while the graphics card is still hot."""

        def report(temperature: int) -> None:
            self._update(task.task_id, f"Letting the GPU cool ({temperature} C)", 10)

        wait_until_cool(
            self.settings.gpu_resume_temperature_c,
            timeout_seconds=self.settings.gpu_cooldown_timeout_seconds,
            cancel_event=cancellation,
            on_wait=report,
        )

    def _execute_comfyui(self, task: ProductionTask, cancellation: threading.Event) -> None:
        self._update(task.task_id, "Checking ComfyUI API and loading workflow", 2)
        client = ComfyUIClient(
            self.settings.comfyui_base_url,
            self.settings.connection_timeout_seconds,
        )
        try:
            client.health_check()
        except ComfyUIConnectionError as exc:
            waiting = self.store.transition(
                task.task_id,
                TaskStatus.WAITING_FOR_SERVICE,
                message=f"Waiting for ComfyUI ({exc.category})",
                updates={"error_info": str(exc)},
            )
            self._append_log(waiting, str(exc))
            self._waiting.add(task.task_id)
            self._next_service_check = time.monotonic() + self._service_check_interval
            return
        expected_output_type = (
            "video" if task.kind is TaskKind.COMFYUI_VIDEO_GENERATION else "image"
        )
        workflow_path = task.workflow_file or workflow_for_output(
            self.settings, expected_output_type
        )
        if workflow_path is None:
            raise RuntimeError(
                f"No ComfyUI {expected_output_type} workflow is configured. Select an "
                "API-format workflow with explicit prompt mappings in Configure paths."
            )
        workflow_spec = load_workflow_spec(workflow_path)
        expected_frame_count = task.expected_frame_count
        expected_fps_numerator = task.expected_frame_rate_numerator
        expected_fps_denominator = task.expected_frame_rate_denominator
        if workflow_spec.output_type != expected_output_type:
            raise RuntimeError(
                f"This task requires a ComfyUI {expected_output_type} workflow, but the "
                f"configured workflow declares {workflow_spec.output_type!r} output."
            )
        legacy_route = task.workflow_file is None and uses_legacy_workflow_route(
            self.settings, expected_output_type
        )
        if legacy_route:
            positive_node = self.settings.comfyui_positive_prompt_node_id
            positive_input = self.settings.comfyui_positive_prompt_input
            if not positive_node or not positive_input:
                raise RuntimeError(
                    "The legacy workflow has no configured positive-prompt mapping."
                )
            if workflow_spec.positive_prompt != PromptInputBinding(positive_node, positive_input):
                raise RuntimeError(
                    "The legacy workflow's positive prompt mapping does not match Studio settings."
                )
        generation_frame_count: int | None = None
        generation_frame_rate: float | None = None
        source_frame_count: int | None = None
        if task.kind is TaskKind.COMFYUI_VIDEO_GENERATION:
            if (
                workflow_spec.frame_count_input is None
                or workflow_spec.frame_rate_input is None
            ):
                raise RuntimeError(
                    "The ComfyUI video workflow needs explicit frame-count and frame-rate "
                    "input mappings."
                )
            if expected_frame_count is None:
                raise RuntimeError("The video task is missing its exact frame target.")
            if expected_fps_numerator is None or expected_fps_denominator is None:
                raise RuntimeError("The video task is missing its exact frame target.")
            target_frame_rate = expected_fps_numerator / expected_fps_denominator
            generation_frame_rate = (
                workflow_spec.generation_frame_rate
                if workflow_spec.generation_frame_rate is not None
                else target_frame_rate
            )
            source_frame_count = round(
                expected_frame_count * generation_frame_rate / target_frame_rate
            )
            generation_frame_count = renderable_frame_count(workflow_spec, source_frame_count)
        positive = task.positive_prompt or task.description or task.title
        negative = task.negative_prompt or None
        negative_binding = workflow_spec.negative_prompt
        if negative and negative_binding is None:
            raise RuntimeError(
                "This task has a negative prompt, but no explicit negative-prompt input mapping "
                "is configured for the selected workflow."
            )
        if legacy_route:
            settings_negative = None
            if (
                self.settings.comfyui_negative_prompt_node_id
                and self.settings.comfyui_negative_prompt_input
            ):
                settings_negative = PromptInputBinding(
                    self.settings.comfyui_negative_prompt_node_id,
                    self.settings.comfyui_negative_prompt_input,
                )
            if settings_negative is not None and workflow_spec.negative_prompt != settings_negative:
                raise RuntimeError(
                    "The legacy workflow's negative prompt mapping does not match Studio settings."
                )
        self.store.transition(
            task.task_id,
            TaskStatus.READY,
            message="ComfyUI API is healthy and prompt mappings are explicit",
            updates={
                "plan": [
                    "Validate configured API-format workflow and prompt input mappings.",
                    "Submit the workflow to the configured ComfyUI server.",
                    "Monitor the returned job ID until completion or a recorded failure.",
                    "Retrieve and verify outputs into the task's project asset directory.",
                ],
                "progress": 5,
                "current_step": "ComfyUI workflow ready",
            },
        )
        self.store.transition(
            task.task_id,
            TaskStatus.RUNNING,
            message="Submitting workflow to ComfyUI",
            updates={"progress": 10, "current_step": "Submitting ComfyUI workflow"},
        )
        image_name = self._upload_start_image(client, task, workflow_spec)
        if self.settings.qwen_base_url and self.settings.qwen_model:
            # A planning model left in memory takes most of the GPU away from rendering.
            release_qwen_model(
                base_url=self.settings.qwen_base_url,
                model=self.settings.qwen_model,
                api_key=self.settings.qwen_api_key,
            )
        if self._last_workflow not in {None, workflow_path}:
            client.unload_models()
        self._last_workflow = workflow_path
        self._cool_gpu(task, cancellation)
        if cancellation.is_set():
            return
        task_seed = task.seed if task.seed is not None else stable_task_seed(task.task_id)
        prompt_id = client.submit_workflow(
            workflow_spec.workflow,
            image_name=image_name,
            image_binding=workflow_spec.image_input if image_name is not None else None,
            positive_prompt=positive,
            negative_prompt=(
                combined_negative_prompt(workflow_spec, negative)
                if negative is not None
                else None
            ),
            positive_binding=workflow_spec.positive_prompt,
            # Without a task negative prompt, the workflow keeps its own default.
            negative_binding=negative_binding if negative is not None else None,
            seed=task_seed if workflow_spec.seed_input is not None else None,
            seed_binding=workflow_spec.seed_input,
            frame_count=(
                generation_frame_count
            ),
            frame_count_binding=(
                workflow_spec.frame_count_input
                if task.kind is TaskKind.COMFYUI_VIDEO_GENERATION
                else None
            ),
            frame_rate=(
                generation_frame_rate * workflow_spec.output_frame_multiplier
                if generation_frame_rate is not None
                else None
            ),
            frame_rate_binding=(
                workflow_spec.frame_rate_input
                if task.kind is TaskKind.COMFYUI_VIDEO_GENERATION
                else None
            ),
        )
        current = self.store.get_task(task.task_id)
        if current is None or current.status is TaskStatus.CANCELLED:
            client.cancel_prompt(prompt_id)
            return
        self.store.update_task(
            current.model_copy(
                update={
                    "remote_job_id": prompt_id,
                    "remote_job_status": ComfyJobState.QUEUED.value,
                    "current_step": f"ComfyUI job queued: {prompt_id}",
                    "progress": 15,
                    "seed": task_seed if workflow_spec.seed_input is not None else None,
                }
            ),
            event=(
                f"ComfyUI prompt accepted: {prompt_id}"
                + (
                    f" with seed {task_seed}"
                    if workflow_spec.seed_input is not None
                    else ""
                )
            ),
        )
        self._notify()

        def update_remote(update: ComfyJobUpdate) -> None:
            current_task = self.store.get_task(task.task_id)
            if current_task is None or current_task.status is TaskStatus.CANCELLED:
                cancellation.set()
                return
            self.store.update_task(
                current_task.model_copy(
                    update={
                        "remote_job_id": update.prompt_id,
                        "remote_job_status": update.state.value,
                        "current_step": update.detail,
                        "progress": update.progress,
                    }
                ),
                event=f"ComfyUI job {update.state.value}: {update.detail}",
            )
            self._notify()

        with GpuWatch(self.settings.gpu_stop_temperature_c, cancellation) as watch:
            try:
                history = client.monitor_workflow(
                    prompt_id,
                    timeout_seconds=self.settings.comfyui_execution_timeout_seconds,
                    poll_interval_seconds=self.settings.comfyui_poll_interval_seconds,
                    cancel_event=cancellation,
                    on_update=update_remote,
                )
            except ComfyUIConnectionError as exc:
                if watch.reason is None:
                    raise
                raise RuntimeError(f"{watch.reason} {exc}") from exc
        if watch.slowed_share >= 0.25:
            self._append_log(
                self.store.get_task(task.task_id) or task,
                f"The graphics card slowed itself because of heat during "
                f"{watch.slowed_share:.0%} of this job, so it took longer. Better cooling, "
                "especially of the video memory, would shorten it.",
            )
        metadata = client.output_metadata(history)
        asset_directory = self._asset_directory(task, prompt_id)
        outputs = client.retrieve_outputs(metadata, asset_directory)
        current = self.store.get_task(task.task_id)
        if current is None or current.status is TaskStatus.CANCELLED:
            return
        verified_outputs = [output.local_path for output in outputs]
        if any(not path.is_file() or path.stat().st_size == 0 for path in verified_outputs):
            raise RuntimeError("A retrieved ComfyUI output failed file verification.")
        if task.kind is TaskKind.COMFYUI_GENERATION:
            for path in verified_outputs:
                reader = QImageReader(str(path))
                reader.setAutoTransform(True)
                image = reader.read()
                if image.isNull():
                    raise RuntimeError(
                        f"ComfyUI image output could not be decoded: {path} "
                        f"({reader.errorString()})"
                    )
        video = None
        if task.kind is TaskKind.COMFYUI_VIDEO_GENERATION:
            if (
                expected_frame_count is None
                or expected_fps_numerator is None
                or expected_fps_denominator is None
            ):
                raise RuntimeError("The video task is missing its exact frame target.")
            video_outputs = [
                (path, probe_media_file(path, ffprobe_executable=self.settings.ffprobe_executable))
                for path in verified_outputs
            ]
            video_outputs = [
                (path, metadata)
                for path, metadata in video_outputs
                if metadata.get("has_video") is True
            ]
            if len(video_outputs) != 1:
                raise RuntimeError(
                    "The video workflow must produce exactly one FFprobe-readable video file; "
                    f"found {len(video_outputs)}."
                )
            source_video, _ = video_outputs[0]
            multiplier = workflow_spec.output_frame_multiplier
            raw_frame_count = (
                (generation_frame_count - 1) * multiplier + 1
                if generation_frame_count is not None
                else None
            )
            video = normalize_video_clip(
                source_video,
                expected_frame_count=expected_frame_count,
                frame_rate_numerator=expected_fps_numerator,
                frame_rate_denominator=expected_fps_denominator,
                source_frame_rate=(
                    workflow_spec.generation_frame_rate * multiplier
                    if workflow_spec.generation_frame_rate is not None
                    else None
                ),
                expected_source_frame_count=(
                    source_frame_count * multiplier
                    if workflow_spec.generation_frame_rate is not None
                    else None
                ),
                max_surplus_frames=(
                    max(raw_frame_count - source_frame_count * multiplier, 0)
                    if raw_frame_count is not None and source_frame_count is not None
                    else 0
                ),
                interpolate=workflow_spec.interpolate_frames,
                ffmpeg_executable=self.settings.ffmpeg_executable,
                ffprobe_executable=self.settings.ffprobe_executable,
                cancel_event=cancellation,
                timeout_seconds=self.settings.comfyui_execution_timeout_seconds,
            )
            normalized_path = Path(str(video["path"]))
            if normalized_path.resolve() != source_video.resolve():
                verified_outputs = [
                    path for path in verified_outputs if path != source_video
                ]
                verified_outputs.append(normalized_path)
        quality_warnings: list[str] = []
        if video is not None:
            try:
                quality_warnings = inspect_clip_picture(
                    Path(str(video["path"])),
                    ffmpeg_executable=self.settings.ffmpeg_executable,
                )
            except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
                logger.warning("Could not check the picture of task %s: %s", task.task_id, exc)
                quality_warnings = ["picture not checked"]
        self._append_log(
            current,
            f"ComfyUI prompt {prompt_id} completed. Retrieved {len(outputs)} file(s): "
            + ", ".join(str(path) for path in verified_outputs),
        )
        self.store.transition(
            task.task_id,
            TaskStatus.VERIFYING,
            message="Verifying retrieved ComfyUI output files",
            updates={
                "progress": 90,
                "output_artifacts": verified_outputs,
                "remote_job_status": ComfyJobState.COMPLETED.value,
                "remote_output_metadata": metadata,
                "quality_warnings": quality_warnings,
            },
        )
        if task.kind is TaskKind.COMFYUI_VIDEO_GENERATION:
            if video is None:
                raise RuntimeError("Video clip normalization did not produce validated metadata.")
            if expected_fps_numerator is None or expected_fps_denominator is None:
                raise RuntimeError("The video task is missing its exact frame-rate target.")
            expected_fps = expected_fps_numerator / expected_fps_denominator
            actual_frame_count = video.get("frame_count")
            if (
                isinstance(actual_frame_count, bool)
                or not isinstance(actual_frame_count, int)
                or actual_frame_count != expected_frame_count
            ):
                raise RuntimeError(
                    "Generated video frame count does not match the planned shot: expected "
                    f"{expected_frame_count}, got {actual_frame_count}."
                )
            measured_fps_value = video.get("frame_rate")
            if (
                isinstance(measured_fps_value, bool)
                or not isinstance(measured_fps_value, (int, float))
                or abs(float(measured_fps_value) - expected_fps) > 0.02
            ):
                raise RuntimeError(
                    "Generated video frame rate does not match the planned shot: expected "
                    f"{expected_fps:g} fps, got {measured_fps_value}."
                )
            measured_fps = float(measured_fps_value)
            self._append_log(
                current,
                f"Verified video: {video['frame_count']} frames at {measured_fps:g} fps.",
            )
        self.store.transition(
            task.task_id,
            TaskStatus.COMPLETED,
            message=f"ComfyUI job completed; {len(outputs)} output file(s) verified",
            updates={
                "progress": 100,
                "current_step": "ComfyUI outputs retrieved and verified"
                + (f"; check picture: {', '.join(quality_warnings)}" if quality_warnings else ""),
                "error_info": None,
            },
        )

    def _asset_directory(self, task: ProductionTask, prompt_id: str) -> Path:
        if task.project_root is None:
            base = self.settings.data_dir / "assets"
        else:
            project_root = task.project_root.expanduser().resolve()
            allowed_roots = [root.expanduser().resolve() for root in self.settings.project_roots]
            if not any(
                project_root == root or root in project_root.parents for root in allowed_roots
            ):
                raise RuntimeError(
                    "Task project root is not inside a configured allowed project root."
                )
            if not project_root.is_dir():
                raise RuntimeError(f"Task project root does not exist: {project_root}")
            base = project_root / "assets"
        return base / "ai-production-studio" / task.task_id / prompt_id

    def _update(self, task_id: str, step: str, progress: int) -> None:
        task = self.store.get_task(task_id)
        if task is None or task.status in {TaskStatus.CANCELLED, TaskStatus.COMPLETED}:
            return
        updated = task.model_copy(
            update={
                "current_step": step,
                "progress": progress,
                "last_progress_at": datetime.now(timezone.utc),
            }
        )
        self.store.update_task(updated, event=step)
        self._notify()

    def _append_log(self, task: ProductionTask, message: str) -> None:
        current = self.store.get_task(task.task_id)
        if current is None or current.status is TaskStatus.CANCELLED:
            return
        lines = [*current.logs, message[-4000:]]
        updated = current.model_copy(
            update={
                "logs": lines[-100:],
                "last_progress_at": datetime.now(timezone.utc),
            }
        )
        self.store.update_task(updated, event="Blender/ComfyUI output recorded")

    @staticmethod
    def _allowed_transitions(status: TaskStatus) -> set[TaskStatus]:
        return VALID_TRANSITIONS[status]

    def _notify(self) -> None:
        if self.on_change is not None:
            self.on_change()


def _audio_step(soundtrack: Path | None, voiceover: Path | None) -> str:
    if soundtrack is not None and voiceover is not None:
        return f"Mix voiceover {voiceover.name} over soundtrack {soundtrack.name}."
    if soundtrack is not None:
        return f"Mix soundtrack {soundtrack.name} to the exact timeline duration."
    if voiceover is not None:
        return f"Add voiceover {voiceover.name}."
    return "Keep the final video silent."


def _next_final_video_path(directory: Path, plan_id: str) -> Path:
    """Return an unused final-video name so earlier versions are never overwritten."""
    candidate = directory / f"{plan_id}.mp4"
    version = 2
    while candidate.exists():
        candidate = directory / f"{plan_id}-v{version}.mp4"
        version += 1
    return candidate


def _requires_comfyui(task: ProductionTask) -> bool:
    return task.kind in {
        TaskKind.COMFYUI_GENERATION,
        TaskKind.COMFYUI_VIDEO_GENERATION,
    }
