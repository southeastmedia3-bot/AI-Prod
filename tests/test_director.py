from fractions import Fraction

import pytest
from pydantic import ValidationError

from ai_production_pipeline_studio.director import (
    DirectorPlanStatus,
    ProductionPlan,
    build_production_plan,
)


@pytest.mark.parametrize("duration_seconds", [15, 30, 60, 90])
def test_duration_planner_allocates_exact_frames(duration_seconds: int) -> None:
    plan = build_production_plan(
        brief="A calm product film about a reusable water bottle.",
        duration_seconds=duration_seconds,
        frame_rate_numerator=24,
        frame_rate_denominator=1,
        max_shot_duration_frames=48,
    )

    assert plan.target_total_frames == duration_seconds * 24
    assert sum(shot.duration_frames for shot in plan.shots) == duration_seconds * 24
    assert plan.shots[0].start_frame == 0
    assert plan.shots[-1].end_frame == duration_seconds * 24
    assert max(shot.duration_frames for shot in plan.shots) <= 48
    assert plan.timeline_plan.total_frames == duration_seconds * 24
    assert plan.status is DirectorPlanStatus.DRAFT


def test_duration_planner_supports_rational_frame_rate_when_exact() -> None:
    plan = build_production_plan(
        brief="A short scenic sequence.",
        duration_seconds=1001,
        frame_rate_numerator=24000,
        frame_rate_denominator=1001,
    )

    assert plan.target_total_frames == 24000
    assert Fraction(plan.target_frame_rate) == Fraction(24000, 1001)


def test_duration_that_does_not_land_on_frame_boundary_is_rejected() -> None:
    with pytest.raises(ValueError, match="exact frame boundary"):
        build_production_plan(
            brief="An exact-duration film.",
            duration_seconds=15,
            frame_rate_numerator=24000,
            frame_rate_denominator=1001,
        )


def test_explicit_visual_beats_keep_their_exact_frame_ranges() -> None:
    brief = """Product: matte-black headphones.
Required Visual Beats:
Macro hinge unfolding in slow motion (0–5s).
Commuter enters the subway platform (5–14s).
Neon crosswalk in light rain (14–23s).
Studio hero shot with end-card space (23–30s)."""

    plan = build_production_plan(
        brief=brief,
        duration_seconds=30,
        frame_rate_numerator=30,
    )

    assert len(plan.visual_beats) == 4
    assert [(beat.start_frame, beat.end_frame) for beat in plan.visual_beats] == [
        (0, 150),
        (150, 420),
        (420, 690),
        (690, 900),
    ]
    assert [(shot.start_frame, shot.end_frame, shot.visual_beat_id) for shot in plan.shots] == [
        (0, 150, "beat-001"),
        (150, 285, "beat-002"),
        (285, 420, "beat-002"),
        (420, 555, "beat-003"),
        (555, 690, "beat-003"),
        (690, 795, "beat-004"),
        (795, 900, "beat-004"),
    ]


@pytest.mark.parametrize(
    ("brief", "message"),
    [
        (
            "Opening shot (1–5s).\nClosing shot (5–10s).",
            "begin at 0 seconds",
        ),
        (
            "Opening shot (0–4s).\nClosing shot (5–10s).",
            "contiguous, non-overlapping",
        ),
        (
            "Opening shot (0–5s).\nClosing shot (5–9s).",
            "end at the selected target duration",
        ),
    ],
)
def test_incomplete_or_gapped_explicit_beats_are_rejected(
    brief: str,
    message: str,
) -> None:
    with pytest.raises(ValueError, match=message):
        build_production_plan(brief=brief, duration_seconds=10)


def test_explicit_beat_boundaries_must_land_on_whole_frames() -> None:
    with pytest.raises(ValueError, match="does not land on whole frames"):
        build_production_plan(
            brief="First shot (0–0.1s).\nSecond shot (0.1–1s).",
            duration_seconds=1,
            frame_rate_numerator=24,
        )


def test_plan_schema_rejects_shot_ranges_that_drift_from_explicit_beats() -> None:
    plan = build_production_plan(
        brief="Opening image (0–5s).\nClosing image (5–10s).",
        duration_seconds=10,
    )
    payload = plan.model_dump()
    payload["shots"][0]["end_frame"] = 119
    payload["shots"][0]["duration_frames"] = 119
    payload["shots"][1]["start_frame"] = 119
    payload["shots"][1]["duration_frames"] = 121
    payload["timeline_plan"]["clips"][0]["end_frame"] = 119
    payload["timeline_plan"]["clips"][1]["start_frame"] = 119

    with pytest.raises(ValidationError, match="preserve its timed visual beat"):
        ProductionPlan.model_validate(payload)


def test_plan_schema_loads_legacy_plans_without_timed_beat_fields() -> None:
    plan = build_production_plan(
        brief="A standard editorial plan.",
        duration_seconds=10,
    )
    payload = plan.model_dump()
    payload.pop("visual_beats")
    for shot in payload["shots"]:
        shot.pop("visual_beat_id")

    migrated = ProductionPlan.model_validate(payload)

    assert migrated.visual_beats == []
    assert all(shot.visual_beat_id is None for shot in migrated.shots)


def test_plan_schema_rejects_non_contiguous_shot_frames() -> None:
    plan = build_production_plan(
        brief="A short product film.",
        duration_seconds=10,
        max_shot_duration_frames=100,
    )
    payload = plan.model_dump()
    payload["shots"][0]["end_frame"] -= 1
    payload["shots"][0]["duration_frames"] -= 1

    with pytest.raises(ValidationError, match="Shot frame ranges"):
        ProductionPlan.model_validate(payload)


def test_plan_schema_rejects_timeline_ranges_that_differ_from_shots() -> None:
    plan = build_production_plan(
        brief="A short product film.",
        duration_seconds=10,
        max_shot_duration_frames=100,
    )
    payload = plan.model_dump()
    payload["timeline_plan"]["clips"][0]["end_frame"] -= 1

    with pytest.raises(ValidationError, match="Timeline clip ranges"):
        ProductionPlan.model_validate(payload)
