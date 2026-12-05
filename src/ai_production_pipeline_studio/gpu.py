"""Keep long local renders from running the graphics card too hot."""

from __future__ import annotations

import logging
import shutil
import subprocess
import threading
from collections.abc import Callable

logger = logging.getLogger(__name__)


class GpuNotRespondingError(RuntimeError):
    """The graphics driver tool is installed but no longer gets an answer."""


def read_gpu_temperature() -> int | None:
    """Return the hottest NVIDIA GPU temperature in Celsius, or None without one."""
    lines = _query("temperature.gpu")
    if lines is None:
        return None
    numbers = [int(line) for line in lines if line.isdigit()]
    return max(numbers) if numbers else None


def read_gpu_heat_slowdown() -> bool | None:
    """Tell whether a card is lowering its clocks because of heat, if it says.

    This can happen while the reported GPU temperature looks acceptable, for instance
    when the video memory is the hot part.
    """
    try:
        lines = _query(
            "clocks_event_reasons.sw_thermal_slowdown,"
            "clocks_event_reasons.hw_thermal_slowdown"
        )
    except GpuNotRespondingError:
        return None
    if lines is None:
        return None
    states = [state.strip() for line in lines for state in line.split(",")]
    if not any(state in {"Active", "Not Active"} for state in states):
        return None
    return "Active" in states


def _query(fields: str) -> list[str] | None:
    """Return the lines nvidia-smi answers with, or None if it is not installed."""
    executable = shutil.which("nvidia-smi")
    if executable is None:
        return None
    try:
        result = subprocess.run(
            [executable, f"--query-gpu={fields}", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=20,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise GpuNotRespondingError(f"nvidia-smi did not answer: {exc}") from exc
    if result.returncode != 0:
        detail = (result.stdout or result.stderr).strip()[:300]
        raise GpuNotRespondingError(f"The graphics card is not responding: {detail}")
    return [line.strip() for line in result.stdout.splitlines() if line.strip()]


def wait_until_cool(
    target_c: int,
    *,
    timeout_seconds: float,
    cancel_event: threading.Event,
    on_wait: Callable[[int], None],
    interval_seconds: float = 5.0,
    read: Callable[[], int | None] | None = None,
) -> int | None:
    """Wait until the GPU is no hotter than the target, the timeout, or a cancel."""
    read = read or read_gpu_temperature
    waited = 0.0
    while True:
        temperature = read()
        if temperature is None or temperature <= target_c or waited >= timeout_seconds:
            return temperature
        on_wait(temperature)
        if cancel_event.wait(interval_seconds):
            return temperature
        waited += interval_seconds


class GpuWatch:
    """Watch the temperature during one render and cancel it when it gets too hot."""

    def __init__(
        self,
        limit_c: int,
        cancel_event: threading.Event,
        *,
        interval_seconds: float = 5.0,
        read: Callable[[], int | None] | None = None,
        read_slowdown: Callable[[], bool | None] | None = None,
    ) -> None:
        self.limit_c = limit_c
        self.reason: str | None = None
        self._read_slowdown = read_slowdown or read_gpu_heat_slowdown
        self._checked = 0
        self._slowed = 0
        self._cancel = cancel_event
        self._interval = interval_seconds
        self._read = read or read_gpu_temperature
        self._done = threading.Event()
        self._thread = threading.Thread(target=self._run, name="gpu-watch", daemon=True)

    @property
    def slowed_share(self) -> float:
        """The part of the render during which heat was slowing the card, 0 to 1."""
        return self._slowed / self._checked if self._checked else 0.0

    def __enter__(self) -> GpuWatch:
        self._thread.start()
        return self

    def __exit__(self, *_args: object) -> None:
        self._done.set()
        self._thread.join(timeout=30)

    def _run(self) -> None:
        while not self._done.is_set():
            try:
                temperature = self._read()
            except GpuNotRespondingError as exc:
                self._stop(str(exc))
                return
            if temperature is not None and temperature >= self.limit_c:
                self._stop(
                    f"Stopped to protect the graphics card: it reached {temperature} C "
                    f"(limit {self.limit_c} C). Let it cool, check airflow or lower the "
                    "card's power limit, then retry."
                )
                return
            slowed = self._read_slowdown()
            if slowed is not None:
                self._checked += 1
                self._slowed += slowed
            self._done.wait(self._interval)

    def _stop(self, reason: str) -> None:
        self.reason = reason
        logger.error(reason)
        self._cancel.set()
