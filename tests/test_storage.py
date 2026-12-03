from concurrent.futures import ThreadPoolExecutor

import pytest
from pydantic import ValidationError

from ai_production_pipeline_studio.director import (
    DirectorPlanStatus,
    ShotStatus,
    build_production_plan,
)
from ai_production_pipeline_studio.storage import TaskStore
from ai_production_pipeline_studio.tasks import ProductionTask, TaskKind, TaskStatus


def test_task_store_persists_tasks(tmp_path) -> None:
    store = TaskStore(tmp_path / "studio.sqlite3")
    task = ProductionTask(title="Render a product preview")

    store.add_task(task)

    assert store.list_tasks() == [task]


def test_task_requires_nonblank_title() -> None:
    with pytest.raises(ValidationError):
        ProductionTask(title="  ")


def test_task_store_claims_pending_task_only_once(tmp_path) -> None:
    store = TaskStore(tmp_path / "studio.sqlite3")
    task = ProductionTask(title="New shot")
    store.add_task(task)

    with ThreadPoolExecutor(max_workers=4) as executor:
        claimed = list(executor.map(lambda _: store.claim_next_pending(), range(4)))

    assert sum(result is not None for result in claimed) == 1
    persisted = store.get_task(task.task_id)
    assert persisted is not None
    assert persisted.status is TaskStatus.PLANNING
    assert [event["event_type"] for event in store.list_events(task.task_id)] == ["status"]


def test_interrupted_task_is_failed_for_explicit_retry(tmp_path) -> None:
    store = TaskStore(tmp_path / "studio.sqlite3")
    task = ProductionTask(title="Interrupted shot")
    store.add_task(task)
    assert store.claim_next_pending() is not None

    assert store.recover_interrupted_tasks() == 1

    recovered = store.get_task(task.task_id)
    assert recovered is not None
    assert recovered.status is TaskStatus.FAILED
    assert "interrupted" in (recovered.error_info or "").lower()


def test_dependency_waits_then_becomes_claimable(tmp_path) -> None:
    store = TaskStore(tmp_path / "studio.sqlite3")
    prerequisite = ProductionTask(title="Generate texture")
    dependent = ProductionTask(
        title="Create Blender scene",
        dependencies=[prerequisite.task_id],
    )
    store.add_task(prerequisite)
    store.add_task(dependent)

    assert store.claim_next_pending().task_id == prerequisite.task_id
    assert store.claim_next_pending() is None
    waiting = store.get_task(dependent.task_id)
    assert waiting is not None
    assert waiting.status is TaskStatus.WAITING_FOR_DEPENDENCIES
    assert "prerequisite" in waiting.current_step.lower()

    store.transition(
        prerequisite.task_id,
        TaskStatus.READY,
        message="Ready",
    )
    store.transition(
        prerequisite.task_id,
        TaskStatus.RUNNING,
        message="Running",
    )
    store.transition(
        prerequisite.task_id,
        TaskStatus.VERIFYING,
        message="Verifying",
    )
    store.transition(
        prerequisite.task_id,
        TaskStatus.COMPLETED,
        message="Completed",
    )

    claimed_dependent = store.claim_next_pending()
    assert claimed_dependent is not None
    assert claimed_dependent.task_id == dependent.task_id
    assert claimed_dependent.status is TaskStatus.PLANNING


def test_dependency_failure_does_not_leave_task_pending(tmp_path) -> None:
    store = TaskStore(tmp_path / "studio.sqlite3")
    prerequisite = ProductionTask(title="Failed prerequisite")
    dependent = ProductionTask(
        title="Dependent task",
        dependencies=[prerequisite.task_id],
    )
    store.add_task(prerequisite)
    store.add_task(dependent)
    store.transition(prerequisite.task_id, TaskStatus.FAILED, message="Failure")

    assert store.claim_next_pending() is None

    persisted = store.get_task(dependent.task_id)
    assert persisted is not None
    assert persisted.status is TaskStatus.FAILED
    assert "dependency" in (persisted.error_info or "").lower()


def test_task_rejects_duplicate_dependencies() -> None:
    with pytest.raises(ValidationError, match="unique"):
        ProductionTask(title="Duplicate dependencies", dependencies=["one", "one"])


def test_director_plan_and_approved_storyboard_jobs_persist_atomically(tmp_path) -> None:
    store = TaskStore(tmp_path / "studio.sqlite3")
    plan = build_production_plan(
        brief="A short product storyboard.",
        duration_seconds=5,
    )
    store.add_director_plan(plan)
    task = ProductionTask(
        title="[Director] Shot 1",
        description="Storyboard still",
        kind=TaskKind.COMFYUI_GENERATION,
        positive_prompt=plan.shots[0].prompt,
    )
    shot = plan.shots[0].model_copy(
        update={"status": ShotStatus.QUEUED, "task_id": task.task_id}
    )
    job = plan.generation_jobs[0].model_copy(
        update={"status": "queued", "task_id": task.task_id}
    )
    queued_plan = plan.model_copy(
        update={
            "status": DirectorPlanStatus.QUEUED,
            "shots": [shot],
            "generation_jobs": [job],
        }
    )

    store.queue_director_jobs(queued_plan, [task])

    persisted_plan = store.get_director_plan(plan.plan_id)
    assert persisted_plan == queued_plan
    persisted_task = store.get_task(task.task_id)
    assert persisted_task is not None
    assert persisted_task.status is TaskStatus.PENDING
    assert store.list_director_plans() == [queued_plan]


def test_director_plan_cannot_queue_twice(tmp_path) -> None:
    store = TaskStore(tmp_path / "studio.sqlite3")
    plan = build_production_plan(brief="A short storyboard.", duration_seconds=5)
    store.add_director_plan(plan)
    task = ProductionTask(
        title="[Director] Shot 1",
        kind=TaskKind.COMFYUI_GENERATION,
        positive_prompt=plan.shots[0].prompt,
    )
    queued_plan = plan.model_copy(
        update={
            "status": DirectorPlanStatus.QUEUED,
            "shots": [
                plan.shots[0].model_copy(
                    update={"status": ShotStatus.QUEUED, "task_id": task.task_id}
                )
            ],
        }
    )
    store.queue_director_jobs(queued_plan, [task])

    another_task = ProductionTask(
        title="[Director] Duplicate",
        kind=TaskKind.COMFYUI_GENERATION,
        positive_prompt=plan.shots[0].prompt,
    )
    duplicate_plan = queued_plan.model_copy(
        update={
            "shots": [
                queued_plan.shots[0].model_copy(
                    update={"task_id": another_task.task_id}
                )
            ]
        }
    )
    with pytest.raises(ValueError, match="already been"):
        store.queue_director_jobs(duplicate_plan, [another_task])
    assert store.get_task(another_task.task_id) is None
