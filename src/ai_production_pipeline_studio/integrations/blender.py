from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

_VERSION_PATTERN = re.compile(r"^Blender\s+(\d+\.\d+(?:\.\d+)?)", re.MULTILINE)


class BlenderConnectionError(RuntimeError):
    pass


class BlenderTaskCancelled(BlenderConnectionError):
    pass


@dataclass(frozen=True)
class BlenderInstallation:
    executable: Path
    version: str


@dataclass(frozen=True)
class BlenderTaskResult:
    artifact: Path
    log: str


def find_blender(configured_executable: Path | None = None) -> Path | None:
    candidates: list[Path] = []
    if configured_executable:
        candidates.append(configured_executable)
    path_executable = shutil.which("blender")
    if path_executable:
        candidates.append(Path(path_executable))
    for root in (Path("C:/Program Files/Blender Foundation"), Path("C:/Program Files")):
        if root.exists():
            candidates.extend(root.glob("Blender*/blender.exe"))
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    return None


def inspect_blender(executable: Path, timeout_seconds: float = 20) -> BlenderInstallation:
    if not executable.is_file():
        raise BlenderConnectionError(f"Blender executable does not exist: {executable}")
    try:
        result = subprocess.run(
            [str(executable), "--version"],
            capture_output=True,
            check=False,
            text=True,
            timeout=timeout_seconds,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise BlenderConnectionError(f"Could not inspect Blender at {executable}: {exc}") from exc
    if result.returncode:
        raise BlenderConnectionError(
            f"Blender version check failed (exit {result.returncode}): "
            f"{(result.stderr or result.stdout).strip()[-500:]}"
        )
    match = _VERSION_PATTERN.search(result.stdout)
    if not match:
        raise BlenderConnectionError("Blender did not report a recognizable version")
    return BlenderInstallation(executable.resolve(), match.group(1))


def create_starter_scene(
    executable: Path,
    output_root: Path,
    task_id: str,
    title: str,
    *,
    timeout_seconds: float = 180,
    cancel_event: threading.Event | None = None,
    on_saved: Callable[[Path], None] | None = None,
) -> BlenderTaskResult:
    """Create a disposable cube scene and reopen the saved file to verify it."""
    task_directory = output_root / re.sub(r"[^a-zA-Z0-9_-]", "_", task_id)[:80]
    attempt_directory = task_directory / uuid4().hex
    attempt_directory.mkdir(parents=True, exist_ok=False)
    scene_path = attempt_directory / "starter_scene.blend"
    script_path = attempt_directory / "create_scene.py"
    script_path.write_text(
        "\n".join(
            [
                "import bpy",
                "import os",
                "bpy.ops.wm.read_factory_settings(use_empty=True)",
                "bpy.ops.mesh.primitive_cube_add()",
                f"bpy.context.object.name = {title[:200]!r}",
                f"bpy.ops.wm.save_as_mainfile(filepath={str(scene_path)!r})",
                "assert os.path.isfile(bpy.data.filepath)",
                "assert any(obj.type == 'MESH' for obj in bpy.data.objects)",
                "print('BLENDER_STUDIO_SCENE_SAVED')",
            ]
        ),
        encoding="utf-8",
    )
    run_log: list[str] = []
    started_at = time.monotonic()
    run_log.append(
        _run_blender_process(
            [str(executable), "--background", "--factory-startup", "--python", str(script_path)],
            timeout_seconds,
            cancel_event,
        )
    )
    if not scene_path.is_file() or scene_path.stat().st_size < 12:
        raise BlenderConnectionError(
            f"Blender reported success but did not create a valid scene file: {scene_path}\n"
            + "\n".join(run_log)[-4000:]
        )
    if on_saved is not None:
        on_saved(scene_path)

    expression = (
        f"import bpy; bpy.ops.wm.open_mainfile(filepath={str(scene_path)!r}); "
        "assert any(obj.type == 'MESH' for obj in bpy.data.objects); "
        "print('BLENDER_STUDIO_SCENE_VERIFIED')"
    )
    remaining = max(1.0, timeout_seconds - (time.monotonic() - started_at))
    run_log.append(
        _run_blender_process(
            [str(executable), "--background", "--python-expr", expression],
            remaining,
            cancel_event,
        )
    )
    combined_log = "\n".join(run_log)
    if "BLENDER_STUDIO_SCENE_SAVED" not in run_log[0]:
        raise BlenderConnectionError(
            f"Blender did not confirm the scene save.\n{run_log[0][-4000:]}"
        )
    if "BLENDER_STUDIO_SCENE_VERIFIED" not in run_log[1]:
        raise BlenderConnectionError(
            f"Blender did not confirm the saved scene contents.\n{run_log[1][-4000:]}"
        )
    return BlenderTaskResult(scene_path, combined_log[-8000:])


def render_headphones_cg_campaign(
    executable: Path,
    output_path: Path,
    ffmpeg_executable: Path,
    *,
    frames: int = 900,
    width: int = 1920,
    height: int = 1080,
    timeout_seconds: float = 86400,
    cancel_event: threading.Event | None = None,
    on_progress: Callable[[int], None] | None = None,
    on_status: Callable[[str], None] | None = None,
) -> BlenderTaskResult:
    if min(frames, width, height) <= 0:
        raise ValueError("Campaign frame count and resolution must be positive.")
    script_path = (
        Path(__file__).resolve().parents[3]
        / "scripts"
        / "render_headphones_cg_campaign.py"
    )
    if not script_path.is_file():
        raise BlenderConnectionError(f"Blender CGI campaign script was not found: {script_path}")
    if not ffmpeg_executable.is_file():
        raise BlenderConnectionError(f"FFmpeg executable does not exist: {ffmpeg_executable}")
    output_path = output_path.expanduser().resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if output_path.exists():
        raise FileExistsError(f"Refusing to overwrite existing campaign video: {output_path}")

    frame_directory = output_path.parent / f"{output_path.stem}_frames"
    try:
        log = _run_blender_process(
            [
                str(executable),
                "--background",
                "--python",
                str(script_path),
                "--",
                str(output_path),
                "--frames",
                str(frames),
                "--width",
                str(width),
                "--height",
                str(height),
                "--ffmpeg",
                str(ffmpeg_executable.resolve()),
            ],
            timeout_seconds,
            cancel_event,
            on_output=lambda line: _report_campaign_output(line, on_progress, on_status),
        )
    except Exception:
        if frame_directory.is_dir():
            shutil.rmtree(frame_directory)
        if output_path.is_file():
            output_path.unlink()
        raise
    if not output_path.is_file() or output_path.stat().st_size == 0:
        if frame_directory.is_dir():
            shutil.rmtree(frame_directory)
        raise BlenderConnectionError(
            f"Blender reported success but did not create a campaign video: {output_path}\n"
            f"{log[-4000:]}"
        )
    return BlenderTaskResult(output_path, log[-8000:])


def _report_campaign_output(
    line: str,
    on_progress: Callable[[int], None] | None,
    on_status: Callable[[str], None] | None,
) -> None:
    match = re.search(r"frame_(\d+)\.png", line)
    if match is not None and on_progress is not None:
        on_progress(int(match.group(1)))
    if on_status is not None:
        if "BLENDER_CG_ENCODING_STARTED" in line:
            on_status("encoding")
        elif "BLENDER_CG_ENCODING_COMPLETED" in line:
            on_status("encoded")


def _run_blender_process(
    command: list[str],
    timeout_seconds: float,
    cancel_event: threading.Event | None,
    *,
    on_output: Callable[[str], None] | None = None,
) -> str:
    output_tail: list[str] = []
    with tempfile.TemporaryFile(mode="w+b") as output_file:
        try:
            process = subprocess.Popen(command, stdout=output_file, stderr=subprocess.STDOUT)
        except OSError as exc:
            raise BlenderConnectionError(f"Could not start Blender: {exc}") from exc
        deadline = time.monotonic() + timeout_seconds
        read_position = 0
        try:
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    _stop_process(process)
                    output_file.seek(read_position)
                    output_tail.extend(output_file.read().decode(errors="replace").splitlines())
                    recent_output = "\n".join(output_tail)[-4000:]
                    raise BlenderTaskCancelled(
                        f"Blender task was cancelled.\n{recent_output}"
                    )
                if time.monotonic() >= deadline:
                    _stop_process(process)
                    output_file.seek(read_position)
                    output_tail.extend(output_file.read().decode(errors="replace").splitlines())
                    recent_output = "\n".join(output_tail)[-4000:]
                    raise BlenderConnectionError(
                        f"Blender timed out after {timeout_seconds:g} seconds.\n"
                        f"{recent_output}"
                    )

                output_file.seek(read_position)
                new_output = output_file.readline()
                if new_output:
                    read_position = output_file.tell()
                    line = new_output.decode(errors="replace")
                    output_tail.append(line.rstrip("\r\n"))
                    output_tail = output_tail[-500:]
                    if on_output is not None:
                        on_output(line)
                    continue
                if process.poll() is not None:
                    output_file.seek(read_position)
                    remainder = output_file.read()
                    if remainder:
                        line = remainder.decode(errors="replace")
                        output_tail.extend(line.splitlines())
                        if on_output is not None:
                            on_output(line)
                    break
                time.sleep(0.1)
        except BaseException:
            _stop_process(process)
            raise

    text = "\n".join(output_tail)
    if process.returncode:
        raise BlenderConnectionError(
            f"Blender exited with code {process.returncode}.\n{text[-4000:]}"
        )
    return text[-8000:]


def _stop_process(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()
