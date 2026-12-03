from __future__ import annotations

import csv
import shutil
import subprocess
import sys

from ai_production_pipeline_studio.config import AppSettings
from ai_production_pipeline_studio.integrations.blender import (
    BlenderConnectionError,
    find_blender,
    inspect_blender,
)
from ai_production_pipeline_studio.integrations.comfyui import (
    ComfyUIClient,
    ComfyUIConnectionError,
)
from ai_production_pipeline_studio.media import validate_media_tool
from ai_production_pipeline_studio.storage import TaskStore
from ai_production_pipeline_studio.tasks import TaskStatus


def collect_diagnostics(settings: AppSettings, store: TaskStore) -> dict[str, object]:
    blender_path = find_blender(settings.blender_executable)
    if blender_path is None:
        blender_status = "Not found. Configure the Blender executable path."
    else:
        try:
            installation = inspect_blender(blender_path)
            blender_status = f"Blender {installation.version} at {installation.executable}"
        except BlenderConnectionError as exc:
            blender_status = f"Check failed: {exc}"

    try:
        comfy = ComfyUIClient(
            settings.comfyui_base_url,
            settings.connection_timeout_seconds,
        ).health_check()
        comfy_status = comfy.detail
        comfy_category = "connected"
    except ComfyUIConnectionError as exc:
        comfy_status = str(exc)
        comfy_category = exc.category

    tasks = store.list_tasks()
    pending = sum(task.status is TaskStatus.PENDING for task in tasks)
    dependency_waiting = sum(task.status is TaskStatus.WAITING_FOR_DEPENDENCIES for task in tasks)
    active = sum(
        task.status
        in {
            TaskStatus.PLANNING,
            TaskStatus.READY,
            TaskStatus.RUNNING,
            TaskStatus.VERIFYING,
            TaskStatus.RETRYING,
        }
        for task in tasks
    )
    disk = shutil.disk_usage(settings.data_dir)
    database_status = store.integrity_check()
    ffmpeg = validate_media_tool("ffmpeg", settings.ffmpeg_executable)
    ffprobe = validate_media_tool("ffprobe", settings.ffprobe_executable)
    return {
        "application": "AI Production Pipeline Studio",
        "python": sys.version.split()[0],
        "database": str(store.database_path),
        "database_status": database_status,
        "output_directory": str(settings.data_dir / "output"),
        "available_disk_gib": round(disk.free / (1024**3), 2),
        "blender": blender_status,
        "ffmpeg": ffmpeg,
        "ffprobe": ffprobe,
        "comfyui_url": settings.comfyui_base_url,
        "comfyui_status": comfy_status,
        "comfyui_category": comfy_category,
        "comfyui_startup_configured": bool(settings.comfyui_startup_executable),
        "task_count": len(tasks),
        "pending_tasks": pending,
        "dependency_waiting_tasks": dependency_waiting,
        "active_tasks": active,
        "comfy_processes": _find_comfy_processes(settings),
    }


def _find_comfy_processes(settings: AppSettings) -> list[str]:
    if sys.platform != "win32":
        return ["Process-name check is only available on Windows."]
    try:
        result = subprocess.run(
            ["tasklist", "/FO", "CSV", "/NH"],
            capture_output=True,
            check=False,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return [f"Could not inspect Windows process list: {exc}"]
    if result.returncode:
        return [f"Windows process query failed: {result.stderr.strip()[:300]}"]
    matches = {
        row[0]
        for row in csv.reader(result.stdout.splitlines())
        if row and "comfy" in row[0].casefold()
    }
    executable = settings.comfyui_startup_executable
    if executable is not None:
        script = (
            "Get-CimInstance Win32_Process | Where-Object { $_.ExecutablePath -eq '"
            + str(executable).replace("'", "''")
            + "' } | ForEach-Object { '{0} {1}' -f [int]$_.ProcessId, $_.Name }"
        )
        try:
            ps = subprocess.run(
                ["powershell", "-NoProfile", "-Command", script],
                capture_output=True,
                check=False,
                text=True,
                timeout=10,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            message = f"Could not inspect Windows process list: {exc}"
            return sorted(matches) if matches else [message]
        if ps.returncode == 0:
            for line in ps.stdout.splitlines():
                if line.strip():
                    matches.add(f"{line.strip()} (configured ComfyUI startup executable)")
    return sorted(matches) if matches else ["No Comfy-named process found."]
