from __future__ import annotations

import math
import re
from enum import Enum
from fractions import Fraction
from itertools import pairwise
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator


class DirectorPlanStatus(str, Enum):
    DRAFT = "draft"
    APPROVED = "approved"
    QUEUED = "queued"
    GENERATING = "generating"
    STORYBOARDS_COMPLETED = "storyboards_completed"
    SHOTS_GENERATED = "shots_generated"
    COMPLETED = "completed"
    BLOCKED = "blocked"
    FAILED = "failed"
    CANCELLED = "cancelled"


class ShotStatus(str, Enum):
    PLANNED = "planned"
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    BLOCKED = "blocked"
    FAILED = "failed"
    CANCELLED = "cancelled"


class ScenePlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scene_id: str
    order: int = Field(ge=1)
    title: str = Field(min_length=1, max_length=200)
    visual_purpose: str = Field(min_length=1, max_length=2000)
    shot_ids: list[str] = Field(default_factory=list)


class TimedVisualBeat(BaseModel):
    model_config = ConfigDict(extra="forbid")

    beat_id: str
    order: int = Field(ge=1)
    description: str = Field(min_length=1, max_length=4000)
    start_frame: int = Field(ge=0)
    end_frame: int = Field(gt=0)

    @model_validator(mode="after")
    def frame_range_must_be_positive(self) -> TimedVisualBeat:
        if self.end_frame <= self.start_frame:
            raise ValueError("Visual beat end_frame must be greater than start_frame.")
        return self


class ShotPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shot_id: str
    scene_id: str
    order: int = Field(ge=1)
    title: str = Field(min_length=1, max_length=200)
    start_frame: int = Field(ge=0)
    end_frame: int = Field(gt=0)
    duration_frames: int = Field(gt=0)
    visual_beat_id: str | None = None
    visual_purpose: str = Field(min_length=1, max_length=2000)
    shot_size: str
    camera_movement: str
    prompt: str = Field(min_length=1, max_length=20_000)
    negative_prompt: str = ""
    reference_assets: list[str] = Field(default_factory=list)
    continuity_notes: str = ""
    selected_model: str | None = None
    model_rationale: str
    status: ShotStatus = ShotStatus.PLANNED
    retries: int = Field(default=0, ge=0)
    prompt_version: int = Field(default=1, ge=1)
    seed: int | None = Field(default=None, ge=0)
    generated_assets: list[str] = Field(default_factory=list)
    acceptance_criteria: list[str] = Field(min_length=1)
    task_id: str | None = None
    previous_task_ids: list[str] = Field(default_factory=list)
    render_profile: str | None = None
    quality_warnings: list[str] = Field(default_factory=list)
    # What the video clip begins with: nothing, a photo, or the previous shot's end.
    start_image: Literal["none", "photo", "previous", "generated"] = "none"
    start_image_path: str | None = Field(default=None, max_length=2000)
    # What a newly drawn start picture should show; the shot prompt is used if empty.
    picture_prompt: str = Field(default="", max_length=20_000)
    # A start picture drawn ahead of approval, waiting to be looked at.
    picture_task_id: str | None = None

    @model_validator(mode="after")
    def frame_range_matches_duration(self) -> ShotPlan:
        if self.end_frame - self.start_frame != self.duration_frames:
            raise ValueError("Shot frame range must equal duration_frames.")
        if self.start_image == "photo" and not self.start_image_path:
            raise ValueError("Choose the photo this shot starts from.")
        if self.start_image == "previous" and self.order == 1:
            raise ValueError("The first shot has no previous shot to continue from.")
        return self


class VoiceoverSegment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    start_frame: int = Field(ge=0)
    end_frame: int = Field(gt=0)
    text: str
    language: str | None = None
    voice_style: str | None = None


class MusicAndSfxCue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    start_frame: int = Field(ge=0)
    end_frame: int = Field(gt=0)
    description: str
    cue_type: str = "music"


class SubtitleCue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    start_frame: int = Field(ge=0)
    end_frame: int = Field(gt=0)
    text: str = Field(min_length=1, max_length=300)

    @model_validator(mode="after")
    def frame_range_must_be_positive(self) -> SubtitleCue:
        if self.end_frame <= self.start_frame:
            raise ValueError("A subtitle must end after it starts.")
        return self


TitlePosition = Literal["bottom", "center", "top"]
TransitionStyle = Literal["cut", "crossfade", "fade_black"]


class TitleCue(BaseModel):
    """On-screen text drawn over the footage during final assembly."""

    model_config = ConfigDict(extra="forbid")

    start_frame: int = Field(ge=0)
    end_frame: int = Field(gt=0)
    text: str = Field(min_length=1, max_length=200)
    position: TitlePosition = "bottom"

    @model_validator(mode="after")
    def frame_range_must_be_positive(self) -> TitleCue:
        if self.end_frame <= self.start_frame:
            raise ValueError("A title must end after it starts.")
        return self


class EndCard(BaseModel):
    """Closing text over dimmed footage for the last frames of the timeline."""

    model_config = ConfigDict(extra="forbid")

    headline: str = Field(min_length=1, max_length=120)
    subline: str = Field(default="", max_length=200)
    duration_frames: int = Field(gt=0)
    logo_path: str | None = Field(default=None, max_length=2000)


class SelectedModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: str
    model: str
    task: str
    availability: str
    rationale: str


class WorkflowRequirement(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    status: str
    detail: str


class GenerationJob(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_id: str
    shot_id: str
    task: str
    status: str
    prompt: str
    task_id: str | None = None


class TimelineClip(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shot_id: str
    start_frame: int = Field(ge=0)
    end_frame: int = Field(gt=0)


class TimelinePlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    frame_rate_numerator: int = Field(gt=0)
    frame_rate_denominator: int = Field(gt=0)
    total_frames: int = Field(gt=0)
    clips: list[TimelineClip] = Field(min_length=1)


class ExportSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    width: int = Field(gt=0)
    height: int = Field(gt=0)
    aspect_ratio: str
    frame_rate_numerator: int = Field(gt=0)
    frame_rate_denominator: int = Field(gt=0)
    container: str
    video_codec: str
    audio_requested: bool = False


class ValidationCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    status: str
    detail: str


class ProductionPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: int = 1
    plan_id: str = Field(default_factory=lambda: str(uuid4()))
    status: DirectorPlanStatus = DirectorPlanStatus.DRAFT
    project_brief: str = Field(min_length=1, max_length=20_000)
    deliverable: str
    target_duration_seconds: float = Field(gt=0)
    target_frame_rate: str
    frame_rate_numerator: int = Field(gt=0)
    frame_rate_denominator: int = Field(gt=0)
    target_total_frames: int = Field(gt=0)
    resolution: str
    aspect_ratio: str
    style_bible: str
    character_bible: str
    product_location_bible: str
    scenes: list[ScenePlan] = Field(min_length=1)
    shots: list[ShotPlan] = Field(min_length=1)
    visual_beats: list[TimedVisualBeat] = Field(default_factory=list)
    assembly_task_id: str | None = None
    final_video_path: str | None = None
    previous_final_videos: list[str] = Field(default_factory=list)
    soundtrack_path: str | None = None
    # A recording supplied by the user, mixed over any soundtrack.
    voiceover_path: str | None = Field(default=None, max_length=2000)
    voiceover_start_frame: int = Field(default=0, ge=0)
    voiceover_segments: list[VoiceoverSegment] = Field(default_factory=list)
    music_and_sfx: list[MusicAndSfxCue] = Field(default_factory=list)
    subtitles: list[SubtitleCue] = Field(default_factory=list, max_length=500)
    # Subtitles are always saved as an .srt file; this also draws them on the picture.
    burn_in_subtitles: bool = True
    titles: list[TitleCue] = Field(default_factory=list, max_length=50)
    end_card: EndCard | None = None
    transition: TransitionStyle = "cut"
    # Length of each shot transition and of the opening and closing fades.
    transition_frames: int = Field(default=12, ge=2, le=600)
    fade_in_and_out: bool = False
    selected_models: list[SelectedModel] = Field(default_factory=list)
    workflow_requirements: list[WorkflowRequirement] = Field(default_factory=list)
    generation_jobs: list[GenerationJob] = Field(default_factory=list)
    timeline_plan: TimelinePlan
    export_spec: ExportSpec
    validation_checks: list[ValidationCheck] = Field(default_factory=list)
    estimated_cost: float | None = Field(default=None, ge=0)
    cost_confidence: str = "unknown"
    assumptions_and_unknowns: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_titles_and_end_card(self) -> ProductionPlan:
        footage_end = self.target_total_frames
        if self.end_card is not None:
            if self.end_card.duration_frames > self.target_total_frames:
                raise ValueError("The end card cannot be longer than the video.")
            footage_end -= self.end_card.duration_frames
        for title in self.titles:
            if title.end_frame > self.target_total_frames:
                raise ValueError(f"Title {title.text!r} ends after the video does.")
            if title.end_frame > footage_end:
                raise ValueError(f"Title {title.text!r} overlaps the end card.")
        ordered = sorted(self.titles, key=lambda title: (title.position, title.start_frame))
        for first, second in pairwise(ordered):
            if first.position == second.position and second.start_frame < first.end_frame:
                raise ValueError(
                    f"Titles {first.text!r} and {second.text!r} share a position and a time."
                )
        return self

    @model_validator(mode="after")
    def validate_subtitles(self) -> ProductionPlan:
        ordered = sorted(self.subtitles, key=lambda cue: cue.start_frame)
        for cue in ordered:
            if cue.end_frame > self.target_total_frames:
                raise ValueError(f"Subtitle {cue.text!r} ends after the video does.")
        for first, second in pairwise(ordered):
            if second.start_frame < first.end_frame:
                raise ValueError(f"Subtitles {first.text!r} and {second.text!r} overlap.")
        if self.burn_in_subtitles:
            for title in self.titles:
                if title.position != "bottom":
                    continue
                for cue in ordered:
                    if cue.start_frame < title.end_frame and title.start_frame < cue.end_frame:
                        raise ValueError(
                            f"Subtitle {cue.text!r} and bottom title {title.text!r} are on "
                            "screen together. Start the title line with top: or center:."
                        )
        return self

    @model_validator(mode="after")
    def validate_voiceover_start(self) -> ProductionPlan:
        if self.voiceover_path and self.voiceover_start_frame >= self.target_total_frames:
            raise ValueError("The voiceover must start before the video ends.")
        return self

    @model_validator(mode="after")
    def validate_transitions(self) -> ProductionPlan:
        if self.transition != "cut" and self.shots:
            shortest = min(shot.duration_frames for shot in self.shots)
            if self.transition_frames > shortest:
                raise ValueError(
                    f"The transition is longer than the shortest shot ({shortest} frames)."
                )
        if self.fade_in_and_out and self.transition_frames * 2 > self.target_total_frames:
            raise ValueError("The opening and closing fades are longer than the video.")
        return self

    @model_validator(mode="after")
    def validate_timeline_and_shots(self) -> ProductionPlan:
        frame_rate = Fraction(self.frame_rate_numerator, self.frame_rate_denominator)
        if Fraction(self.target_frame_rate) != frame_rate:
            raise ValueError("target_frame_rate must match the rational frame rate fields.")
        expected_frames = Fraction(str(self.target_duration_seconds)) * frame_rate
        if expected_frames.denominator != 1 or expected_frames.numerator != self.target_total_frames:
            raise ValueError("Target duration must resolve to the exact target frame count.")
        if (
            self.timeline_plan.total_frames != self.target_total_frames
            or self.timeline_plan.frame_rate_numerator != self.frame_rate_numerator
            or self.timeline_plan.frame_rate_denominator != self.frame_rate_denominator
        ):
            raise ValueError("Timeline timebase and total frames must match the production plan.")
        if (
            self.export_spec.frame_rate_numerator != self.frame_rate_numerator
            or self.export_spec.frame_rate_denominator != self.frame_rate_denominator
        ):
            raise ValueError("Export frame rate must match the production plan.")
        expected_resolution = f"{self.export_spec.width}x{self.export_spec.height}"
        if self.resolution != expected_resolution:
            raise ValueError("Export dimensions must match the production plan resolution.")
        expected_aspect = Fraction(self.export_spec.width, self.export_spec.height)
        if self.aspect_ratio != (
            f"{expected_aspect.numerator}:{expected_aspect.denominator}"
        ):
            raise ValueError("Export dimensions must match the production plan aspect ratio.")
        ordered_shots = sorted(self.shots, key=lambda shot: shot.order)
        if [shot.order for shot in ordered_shots] != list(range(1, len(ordered_shots) + 1)):
            raise ValueError("Shot order values must be unique and sequential.")
        cursor = 0
        for shot in ordered_shots:
            if shot.start_frame != cursor:
                raise ValueError("Shot frame ranges must be contiguous and start at frame zero.")
            cursor = shot.end_frame
        if cursor != self.target_total_frames:
            raise ValueError("Shot frame ranges must add up to target_total_frames.")
        shot_ids = {shot.shot_id for shot in self.shots}
        scene_ids = {scene.scene_id for scene in self.scenes}
        if len(shot_ids) != len(self.shots):
            raise ValueError("Shot IDs must be unique.")
        if len(scene_ids) != len(self.scenes):
            raise ValueError("Scene IDs must be unique.")
        if sorted(scene.order for scene in self.scenes) != list(
            range(1, len(self.scenes) + 1)
        ):
            raise ValueError("Scene order values must be unique and sequential.")
        if any(shot.scene_id not in scene_ids for shot in self.shots):
            raise ValueError("Every shot must belong to a plan scene.")
        scene_shot_ids = [
            shot_id for scene in self.scenes for shot_id in scene.shot_ids
        ]
        if len(scene_shot_ids) != len(shot_ids) or set(scene_shot_ids) != shot_ids:
            raise ValueError("Scenes must reference every planned shot exactly once.")
        if {clip.shot_id for clip in self.timeline_plan.clips} != shot_ids:
            raise ValueError("Timeline clips must include every planned shot exactly once.")
        if len(self.timeline_plan.clips) != len(shot_ids):
            raise ValueError("Timeline clips must not contain duplicate shot references.")
        shot_ranges = {
            shot.shot_id: (shot.start_frame, shot.end_frame) for shot in self.shots
        }
        for clip in self.timeline_plan.clips:
            if shot_ranges[clip.shot_id] != (clip.start_frame, clip.end_frame):
                raise ValueError("Timeline clip ranges must match their planned shot ranges.")
        if self.visual_beats:
            ordered_beats = sorted(self.visual_beats, key=lambda beat: beat.order)
            if [beat.order for beat in ordered_beats] != list(
                range(1, len(ordered_beats) + 1)
            ):
                raise ValueError("Visual beat order values must be unique and sequential.")
            if len({beat.beat_id for beat in ordered_beats}) != len(ordered_beats):
                raise ValueError("Visual beat IDs must be unique.")
            cursor = 0
            shot_index = 0
            for beat in ordered_beats:
                if beat.start_frame != cursor:
                    raise ValueError(
                        "Timed visual beats must be contiguous and start at frame zero."
                    )
                shot_cursor = beat.start_frame
                while (
                    shot_index < len(ordered_shots)
                    and ordered_shots[shot_index].visual_beat_id == beat.beat_id
                    and ordered_shots[shot_index].start_frame == shot_cursor
                ):
                    shot_cursor = ordered_shots[shot_index].end_frame
                    shot_index += 1
                if shot_cursor != beat.end_frame:
                    raise ValueError(
                        "Each shot must preserve its timed visual beat ID and frame range."
                    )
                cursor = beat.end_frame
            if shot_index != len(ordered_shots):
                raise ValueError("Every shot must preserve its timed visual beat ID.")
            if cursor != self.target_total_frames:
                raise ValueError(
                    "Timed visual beats must cover target_total_frames exactly."
                )
        for scene in self.scenes:
            if not scene.shot_ids:
                raise ValueError("Every scene must contain at least one shot.")
            if any(shot_id not in shot_ids for shot_id in scene.shot_ids):
                raise ValueError("Scenes may only refer to existing shots.")
            if any(
                shot.scene_id != scene.scene_id
                for shot in self.shots
                if shot.shot_id in scene.shot_ids
            ):
                raise ValueError("Scene shot references must match each shot's scene_id.")
        return self


_SHOT_TYPES = (
    ("Establishing view", "Wide", "Slow, deliberate push-in"),
    ("Context detail", "Medium", "Gentle lateral move"),
    ("Hero moment", "Close", "Subtle controlled orbit"),
)
_TIMED_BEAT_PATTERN = re.compile(
    r"^\s*(?:[-*]\s*)?(?P<description>.+?)\s*"
    r"\(\s*(?P<start>\d+(?:\.\d+)?)\s*(?:-|–|—|to)\s*"
    r"(?P<end>\d+(?:\.\d+)?)\s*(?:s|sec(?:onds?)?)\s*\)\s*\.?\s*$",
    re.IGNORECASE,
)


_TITLE_POSITION_PATTERN = re.compile(
    r"^(?P<position>top|center|centre|bottom)\s*:\s*(?P<text>.+)$", re.IGNORECASE
)


def parse_title_lines(lines: str, frame_rate: Fraction) -> list[TitleCue]:
    """Parse one title per line, such as "top: Meet Aero (0-3s)"."""
    titles: list[TitleCue] = []
    for raw_line in lines.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        match = _TIMED_BEAT_PATTERN.match(line)
        if match is None:
            raise ValueError(f"Title line {line!r} needs a time range at the end, such as (0-3s).")
        text = match["description"].strip()
        position = "bottom"
        placed = _TITLE_POSITION_PATTERN.match(text)
        if placed is not None:
            position = placed["position"].lower().replace("centre", "center")
            text = placed["text"].strip()
        titles.append(
            TitleCue(
                text=text,
                position=position,
                start_frame=round(Fraction(match["start"]) * frame_rate),
                end_frame=round(Fraction(match["end"]) * frame_rate),
            )
        )
    return titles


def format_seconds(frames: int, frame_rate: Fraction) -> str:
    return f"{float(frames / frame_rate):.3f}".rstrip("0").rstrip(".")


def format_title_lines(titles: list[TitleCue], frame_rate: Fraction) -> str:
    """Write titles back in the form parse_title_lines accepts."""
    return "\n".join(
        ("" if title.position == "bottom" else f"{title.position}: ")
        + f"{title.text} ({format_seconds(title.start_frame, frame_rate)}-"
        + f"{format_seconds(title.end_frame, frame_rate)}s)"
        for title in titles
    )


def _extract_timed_visual_beats(
    brief: str,
    frame_rate: Fraction,
    total_frames: int,
) -> list[TimedVisualBeat]:
    beats: list[TimedVisualBeat] = []
    for line in brief.splitlines():
        match = _TIMED_BEAT_PATTERN.match(line)
        if match is None:
            continue
        start_seconds = Fraction(match["start"])
        end_seconds = Fraction(match["end"])
        start_frames = start_seconds * frame_rate
        end_frames = end_seconds * frame_rate
        if start_frames.denominator != 1 or end_frames.denominator != 1:
            raise ValueError(
                f"Timed visual beat {line.strip()!r} does not land on whole frames "
                f"at {frame_rate.numerator}/{frame_rate.denominator} fps."
            )
        beats.append(
            TimedVisualBeat(
                beat_id=f"beat-{len(beats) + 1:03d}",
                order=len(beats) + 1,
                description=match["description"].strip(),
                start_frame=start_frames.numerator,
                end_frame=end_frames.numerator,
            )
        )
    if not beats:
        return []

    cursor = 0
    for beat in beats:
        if beat.start_frame != cursor:
            raise ValueError(
                "Explicit timed visual beats must be contiguous, non-overlapping, "
                "and begin at 0 seconds."
            )
        cursor = beat.end_frame
    if cursor != total_frames:
        raise ValueError(
            "Explicit timed visual beats must end at the selected target duration "
            f"({total_frames} frames); they currently end at {cursor} frames."
        )
    return beats


def _split_range(start_frame: int, end_frame: int, max_frames: int) -> list[tuple[int, int]]:
    """Split a frame range into the fewest near-equal parts no longer than max_frames."""
    length = end_frame - start_frame
    parts = -(-length // max_frames)
    base, remainder = divmod(length, parts)
    ranges = []
    cursor = start_frame
    for index in range(parts):
        size = base + (1 if index < remainder else 0)
        ranges.append((cursor, cursor + size))
        cursor += size
    return ranges


def _brief_context(brief: str) -> str:
    """Return the brief without its timed-beat lines and bare headings."""
    lines = (line.strip() for line in brief.splitlines())
    return "\n".join(
        line
        for line in lines
        if line and not line.endswith(":") and _TIMED_BEAT_PATTERN.match(line) is None
    )


def _part_note(part: int, parts: int) -> str:
    if parts == 1:
        return ""
    if part == 1:
        return "This is the opening moment of the action."
    if part == parts:
        return "The same action continues and concludes."
    return "The same action continues."


def build_production_plan(
    *,
    brief: str,
    duration_seconds: float,
    frame_rate_numerator: int = 24,
    frame_rate_denominator: int = 1,
    width: int = 1920,
    height: int = 1080,
    deliverable: str = "Multi-shot video",
    max_shot_duration_frames: int | None = None,
    output_type: str = "video",
) -> ProductionPlan:
    """Create an editable, deterministic first-pass plan without claiming AI inference."""
    brief = brief.strip()
    if not brief:
        raise ValueError("Enter a production brief before creating a plan.")
    if frame_rate_numerator <= 0 or frame_rate_denominator <= 0:
        raise ValueError("Frame rate numerator and denominator must be positive.")
    if width <= 0 or height <= 0:
        raise ValueError("Output dimensions must be positive.")

    frame_rate = Fraction(frame_rate_numerator, frame_rate_denominator)
    requested_frames = Fraction(str(duration_seconds)) * frame_rate
    if requested_frames.denominator != 1:
        raise ValueError(
            "The requested duration does not land on an exact frame boundary at "
            f"{frame_rate.numerator}/{frame_rate.denominator} fps."
        )
    total_frames = requested_frames.numerator
    if total_frames <= 0:
        raise ValueError("Duration must be long enough to contain at least one frame.")

    visual_beats = _extract_timed_visual_beats(brief, frame_rate, total_frames)
    if max_shot_duration_frames is not None and max_shot_duration_frames <= 0:
        raise ValueError("A known maximum shot duration must be a positive frame count.")
    shot_span = max_shot_duration_frames or max(1, math.ceil(float(frame_rate) * 5))
    is_video = output_type == "video"
    # Each entry: (start, end, beat or None, part number, part count).
    shot_ranges: list[tuple[int, int, TimedVisualBeat | None, int, int]] = []
    if visual_beats:
        for beat in visual_beats:
            # Stills have no clip length, so only video plans split long beats.
            limit = shot_span if is_video else beat.end_frame - beat.start_frame
            parts = _split_range(beat.start_frame, beat.end_frame, limit)
            shot_ranges.extend(
                (start, end, beat, number, len(parts))
                for number, (start, end) in enumerate(parts, start=1)
            )
    else:
        shot_ranges = [
            (start, min(start + shot_span, total_frames), None, 1, 1)
            for start in range(0, total_frames, shot_span)
        ]
    split_beats = any(parts > 1 for *_, parts in shot_ranges)
    context = _brief_context(brief)
    shot_count = len(shot_ranges)
    base_title = brief.splitlines()[0][:160]
    shots: list[ShotPlan] = []
    scenes: list[ScenePlan] = []
    clips: list[TimelineClip] = []
    jobs: list[GenerationJob] = []

    for index, (start_frame, end_frame, visual_beat, part, parts) in enumerate(shot_ranges):
        scene_index = index // 3
        scene_id = f"scene-{scene_index + 1:02d}"
        shot_id = f"shot-{index + 1:03d}"
        duration = end_frame - start_frame
        shot_kind, shot_size, camera = _SHOT_TYPES[index % len(_SHOT_TYPES)]
        purpose = visual_beat.description if visual_beat else (
            f"{shot_kind} for {base_title}; use this beat to advance the supplied brief "
            "without inventing unprovided product or character facts."
        )
        if not is_video:
            prompt = (
                f"{brief}\n\nStoryboard still for shot {index + 1} of {shot_count}. "
                f"Visual beat: {purpose} "
                "Maintain the same visual identity and style across shots."
            )
        else:
            # The line shown in the shot table comes first and differs between shots.
            if visual_beat:
                note = _part_note(part, parts)
                lead = (
                    f"{visual_beat.description.rstrip('.')}. {note}"
                    if note
                    else visual_beat.description
                )
            else:
                lead = f"{shot_kind}: {shot_size.lower()} shot, {camera.lower()}."
            prompt = "\n\n".join(
                filter(
                    None,
                    (
                        lead,
                        context if visual_beat else brief,
                        (
                            "One continuous video shot. Keep the same subject, style and "
                            "lighting across shots."
                        ),
                    ),
                )
            )[:20_000]
        if parts > 1:
            purpose = f"{purpose} (part {part} of {parts})"[:2000]
        shot = ShotPlan(
            shot_id=shot_id,
            scene_id=scene_id,
            order=index + 1,
            title=f"{index + 1:02d} — {shot_kind}"
            + (f" (part {part}/{parts})" if parts > 1 else ""),
            start_frame=start_frame,
            end_frame=end_frame,
            duration_frames=duration,
            visual_beat_id=visual_beat.beat_id if visual_beat else None,
            visual_purpose=purpose,
            shot_size=shot_size,
            camera_movement=camera,
            prompt=prompt,
            model_rationale=(
                "No video model or duration capability has been verified. This is an "
                "editorial shot breakdown, not a promise that a generator supports this length."
            ),
            acceptance_criteria=(
                [
                    "The clip must show the planned action with a readable picture.",
                    "A person must accept the picture before final assembly.",
                ]
                if is_video
                else [
                    (
                        "If generated, the storyboard image must be readable and saved "
                        "as a real output."
                    ),
                    "A still storyboard does not satisfy the planned video duration.",
                ]
            ),
        )
        shots.append(shot)
        clips.append(
            TimelineClip(
                shot_id=shot_id,
                start_frame=start_frame,
                end_frame=end_frame,
            )
        )
        jobs.append(
            GenerationJob(
                job_id=f"storyboard-{shot_id}",
                shot_id=shot_id,
                task="storyboard_image",
                status="pending_approval",
                prompt=prompt,
            )
        )
        if index % 3 == 0:
            scenes.append(
                ScenePlan(
                    scene_id=scene_id,
                    order=scene_index + 1,
                    title=f"Scene {scene_index + 1}: {shot_kind}",
                    visual_purpose=(
                        f"Organize up to three consecutive storyboard beats for: {base_title}"
                    ),
                    shot_ids=[],
                )
            )
        scenes[scene_index].shot_ids.append(shot_id)

    aspect_ratio_fraction = Fraction(width, height)
    aspect_ratio = f"{aspect_ratio_fraction.numerator}:{aspect_ratio_fraction.denominator}"
    fps_label = f"{frame_rate.numerator}/{frame_rate.denominator}"
    return ProductionPlan(
        project_brief=brief,
        deliverable=deliverable,
        target_duration_seconds=float(duration_seconds),
        target_frame_rate=fps_label,
        frame_rate_numerator=frame_rate.numerator,
        frame_rate_denominator=frame_rate.denominator,
        target_total_frames=total_frames,
        resolution=f"{width}x{height}",
        aspect_ratio=aspect_ratio,
        style_bible=(
            "Style instructions are taken only from the user's brief; no external style or "
            "reference assets were supplied to the planner."
        ),
        character_bible="No character identities or continuity facts were specified.",
        product_location_bible=(
            "No product or location details are inferred beyond the supplied brief."
        ),
        scenes=scenes,
        shots=shots,
        visual_beats=visual_beats,
        workflow_requirements=[
            WorkflowRequirement(
                name="ComfyUI image storyboard workflow",
                status="not_checked",
                detail=(
                    "A configured API workflow and live server check are required before "
                    "storyboard jobs can be queued."
                ),
            ),
            WorkflowRequirement(
                name="Video-generation backend",
                status="not_configured",
                detail=(
                    "No video provider/model capability was selected or verified; the plan "
                    "does not claim that a video can currently be generated."
                ),
            ),
        ],
        generation_jobs=jobs,
        timeline_plan=TimelinePlan(
            frame_rate_numerator=frame_rate.numerator,
            frame_rate_denominator=frame_rate.denominator,
            total_frames=total_frames,
            clips=clips,
        ),
        export_spec=ExportSpec(
            width=width,
            height=height,
            aspect_ratio=aspect_ratio,
            frame_rate_numerator=frame_rate.numerator,
            frame_rate_denominator=frame_rate.denominator,
            container="mp4",
            video_codec="h264",
        ),
        validation_checks=[
            ValidationCheck(
                name="Exact frame allocation",
                status="passed",
                detail=(
                    f"{len(shots)} contiguous shot ranges sum to {total_frames} frames."
                    if not visual_beats
                    else f"{len(visual_beats)} explicit timed beats map to "
                    f"{len(shots)} shots and cover {total_frames} frames."
                ),
            ),
            ValidationCheck(
                name="Video model capability",
                status="blocked",
                detail="No video-generation model has been verified.",
            ),
            ValidationCheck(
                name="Final media export",
                status="not_run",
                detail="No clips have been generated or assembled.",
            ),
        ],
        assumptions_and_unknowns=[
            "This first-pass storyboard plan is deterministic and was not produced by an LLM.",
            (
                "The five-second editorial shot span is for planning only; it is not "
                "model capability metadata."
                if not visual_beats
                else (
                    f"Timed beats longer than {shot_span} frames are split into consecutive "
                    "shots. Each shot is generated separately, so check continuity between them."
                    if split_beats
                    else "Explicit timed visual beats are preserved exactly as shot frame ranges."
                )
            ),
            "Voice-over, music and subtitles were not requested or generated by the planner.",
            "Real video generation, timeline assembly and export validation remain unverified.",
        ],
    )
