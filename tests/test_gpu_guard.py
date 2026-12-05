"""The graphics card is left to cool, and a render stops when it gets too hot."""

import subprocess
import threading

import pytest

from ai_production_pipeline_studio import gpu

# Captured before the shared fixture replaces it for each test.
REAL_READ = gpu.read_gpu_temperature
REAL_SLOWDOWN = gpu.read_gpu_heat_slowdown


def _smi(monkeypatch, returncode: int, stdout: str) -> None:
    monkeypatch.setattr(gpu.shutil, "which", lambda _name: "nvidia-smi")
    monkeypatch.setattr(
        gpu.subprocess,
        "run",
        lambda command, **_k: subprocess.CompletedProcess(command, returncode, stdout, ""),
    )


def test_the_hottest_card_is_reported(monkeypatch) -> None:
    _smi(monkeypatch, 0, "55\n71\n")
    assert REAL_READ() == 71


def test_a_lost_card_is_an_error_but_no_card_is_not(monkeypatch) -> None:
    _smi(monkeypatch, 15, "GPU is lost.")
    with pytest.raises(gpu.GpuNotRespondingError, match="GPU is lost"):
        REAL_READ()
    monkeypatch.setattr(gpu.shutil, "which", lambda _name: None)
    assert REAL_READ() is None


def test_rendering_waits_for_the_card_to_cool() -> None:
    readings = iter([78, 70, 64])
    waits = []

    result = gpu.wait_until_cool(
        65,
        timeout_seconds=60,
        cancel_event=threading.Event(),
        on_wait=waits.append,
        interval_seconds=0.001,
        read=lambda: next(readings),
    )

    assert (result, waits) == (64, [78, 70])


def test_a_card_that_stays_warm_does_not_block_forever() -> None:
    result = gpu.wait_until_cool(
        40,
        timeout_seconds=0.01,
        cancel_event=threading.Event(),
        on_wait=lambda _t: None,
        interval_seconds=0.005,
        read=lambda: 55,
    )
    assert result == 55


@pytest.mark.parametrize("reading", [90, gpu.GpuNotRespondingError("lost")])
def test_a_hot_or_lost_card_cancels_the_render(reading) -> None:
    def read():
        if isinstance(reading, Exception):
            raise reading
        return reading

    cancel = threading.Event()
    with gpu.GpuWatch(84, cancel, interval_seconds=0.001, read=read) as watch:
        assert cancel.wait(5)

    assert watch.reason


@pytest.mark.parametrize(
    ("answer", "expected"),
    [("Active, Not Active\n", True), ("Not Active, Not Active\n", False), ("[N/A], [N/A]\n", None)],
)
def test_a_card_slowed_by_heat_is_noticed(monkeypatch, answer, expected) -> None:
    _smi(monkeypatch, 0, answer)
    assert REAL_SLOWDOWN() is expected


def test_the_share_of_a_render_slowed_by_heat_is_counted() -> None:
    states = iter([True, False, True, True])
    finished = threading.Event()

    def slowdown():
        state = next(states, None)
        if state is None:
            finished.set()
        return state

    with gpu.GpuWatch(
        84, threading.Event(), interval_seconds=0.001, read=lambda: 70, read_slowdown=slowdown
    ) as watch:
        assert finished.wait(5)

    assert watch.slowed_share == 0.75
