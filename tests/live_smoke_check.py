"""Live end-to-end smoke check against the real local services.

Unlike the unit/integration suite (which fakes Blender and ComfyUI), this script
drives the actual LocalStudioApi + TaskEngine stack against:

* a real Blender executable (starter-scene task runs two background Blender passes)
* a real running ComfyUI server (health check, then an expected configuration
  failure that exercises retry/backoff and the retry limit)
* live cancellation of a running Blender subprocess

It is intentionally NOT named ``test_*.py`` so pytest does not collect it.
Run manually from the repository root:

    python tests/live_smoke_check.py

Environment expectations (override via environment variables if needed):
    LIVE_BLENDER_EXE   path to blender.exe (default: installed Blender 5.2)
    LIVE_COMFYUI_URL   ComfyUI base URL (default: http://127.0.0.1:8188)
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from ai_production_pipeline_studio.config import AppSettings  # noqa: E402
from ai_production_pipeline_studio.engine import TaskEngine  # noqa: E402
from ai_production_pipeline_studio.local_api import LocalStudioApi  # noqa: E402
from ai_production_pipeline_studio.storage import TaskStore  # noqa: E402

BLENDER_EXE = Path(
    os.environ.get(
        "LIVE_BLENDER_EXE",
        r"C:\Program Files\Blender Foundation\Blender 5.2\blender.exe",
    )
)
COMFYUI_URL = os.environ.get("LIVE_COMFYUI_URL", "http://127.0.0.1:8188")

RESULTS: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok))
    line = f"  {'PASS' if ok else 'FAIL'} - {name}"
    if not ok and detail:
        line += f"\n         detail: {detail[:400]}"
    print(line)


def request(
    base: str, token: str, method: str, path: str, body: dict | None = None
) -> tuple[int, dict]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        base + path,
        data=data,
        method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8") or "{}"
            return resp.status, json.loads(raw)
    except urllib.error.HTTPError as exc:
        try:
            payload = json.loads(exc.read().decode("utf-8"))
        except Exception:  # noqa: BLE001 - report whatever the server sent
            payload = {"raw": str(exc)}
        return exc.code, payload


def wait_terminal(
    base: str, token: str, task_id: str, timeout_seconds: float = 300.0
) -> dict:
    deadline = time.time() + timeout_seconds
    last_status: str | None = None
    while time.time() < deadline:
        status, payload = request(base, token, "GET", f"/v1/tasks/{task_id}")
        if status != 200:
            raise RuntimeError(f"Unexpected {status} polling task: {payload}")
        task = payload["task"]
        if task["status"] != last_status:
            print(
                f"    [{time.strftime('%H:%M:%S')}] "
                f"{task['status'].upper():<8} step={task.get('current_step', '')}"
            )
            last_status = task["status"]
        if task["status"] in {"completed", "failed", "cancelled"}:
            return payload
        time.sleep(1.5)
    raise TimeoutError(f"Task {task_id} did not reach a terminal state")


def main() -> int:
    print("Live end-to-end smoke check")
    print(f"  Blender : {BLENDER_EXE}")
    print(f"  ComfyUI : {COMFYUI_URL}\n")

    if not BLENDER_EXE.is_file():
        print(f"FATAL: Blender executable not found at {BLENDER_EXE}")
        return 2

    tmp = Path(tempfile.mkdtemp(prefix="studio_live_"))
    settings = AppSettings(
        data_dir=tmp,
        blender_executable=BLENDER_EXE,
        comfyui_base_url=COMFYUI_URL,
        task_retry_limit=1,
        task_retry_base_delay_seconds=1.0,
    )
    store = TaskStore(tmp / "live.sqlite3")
    engine = TaskEngine(store, settings)
    api = LocalStudioApi(settings, store, engine, port=0)
    recovered = engine.start()
    api.start()
    base = api.base_url
    token = api.token
    print(f"  data dir: {tmp}")
    print(f"  local API: {base} (recovered interrupted tasks: {recovered})\n")

    try:
        # --- 1. Health + bearer-token auth -----------------------------------
        status, payload = request(base, token, "GET", "/v1/health")
        check(
            "GET /v1/health with valid token -> 200 ok",
            status == 200 and payload.get("status") == "ok",
            f"{status} {payload}",
        )
        status, payload = request(base, "wrong-token", "GET", "/v1/health")
        check(
            "GET /v1/health with invalid token -> 401",
            status == 401,
            f"{status} {payload}",
        )

        # --- 2. Blender starter scene: full success path ----------------------
        print("\n[Blender] submitting real starter-scene task ...")
        status, payload = request(
            base, token, "POST", "/v1/tasks",
            {
                "title": "Live E2E - Blender starter scene",
                "description": "Created by tests/live_smoke_check.py",
                "kind": "blender_starter_scene",
            },
        )
        check("POST /v1/tasks (blender) -> 201 created", status == 201, f"{status} {payload}")
        blender_task_id = payload["task"]["task_id"]
        payload = wait_terminal(base, token, blender_task_id, timeout_seconds=300)
        task = payload["task"]
        check(
            "Blender task reached COMPLETED",
            task["status"] == "completed",
            f"status={task['status']} error={task.get('error_info')}",
        )
        artifacts = [Path(path) for path in task.get("output_artifacts", [])]
        artifact_ok = bool(artifacts) and all(
            path.is_file() and path.stat().st_size > 0 for path in artifacts
        )
        check(
            "Blender .blend artifact exists and is non-empty",
            artifact_ok,
            f"artifacts={artifacts}",
        )
        if artifact_ok:
            print(f"    artifact: {artifacts[0]} ({artifacts[0].stat().st_size:,} bytes)")
        events = [e.get("event") or e.get("message", "") for e in payload.get("events", [])]
        trail = " -> ".join(dict.fromkeys(events))
        print(f"    event trail: {trail[:400]}")

        # --- 3. ComfyUI: live failure path + retry/backoff + limit ------------
        print("\n[ComfyUI] submitting generation task with no workflow configured ...")
        status, payload = request(
            base, token, "POST", "/v1/tasks",
            {
                "title": "Live E2E - ComfyUI (expected configuration failure)",
                "kind": "comfyui_generation",
                "positive_prompt": "a small test render",
            },
        )
        check("POST /v1/tasks (comfyui) -> 201 created", status == 201, f"{status} {payload}")
        comfy_task_id = payload["task"]["task_id"]
        payload = wait_terminal(base, token, comfy_task_id, timeout_seconds=90)
        task = payload["task"]
        check(
            "ComfyUI task FAILED with explicit config error (server was reachable)",
            task["status"] == "failed"
            and "workflow is configured" in (task.get("error_info") or ""),
            f"status={task['status']} err={(task.get('error_info') or '')[:200]}",
        )

        status, payload = request(base, token, "POST", f"/v1/tasks/{comfy_task_id}/retry", {})
        check(
            "POST /retry under limit -> 200 + next_retry_at scheduled (backoff)",
            status == 200
            and payload["task"]["status"] in {"pending", "retrying"}
            and bool(payload["task"].get("next_retry_at")),
            f"{status} {json.dumps(payload)[:300]}",
        )
        payload = wait_terminal(base, token, comfy_task_id, timeout_seconds=90)
        task = payload["task"]
        check(
            "Second attempt failed; retry_count now at the configured limit",
            task["status"] == "failed" and task.get("retry_count") == 1,
            f"status={task['status']} retry_count={task.get('retry_count')}",
        )

        status, payload = request(base, token, "POST", f"/v1/tasks/{comfy_task_id}/retry", {})
        check(
            "POST /retry at limit -> 400 'Retry limit reached'",
            status == 400 and "limit" in json.dumps(payload).lower(),
            f"{status} {json.dumps(payload)[:300]}",
        )

        # --- 4. Cancellation of a running Blender task -------------------------
        print("\n[Cancel] submitting Blender task, cancelling while it runs ...")
        status, payload = request(
            base, token, "POST", "/v1/tasks",
            {"title": "Live E2E - cancel me", "kind": "blender_starter_scene"},
        )
        check("POST /v1/tasks (cancel target) -> 201 created", status == 201, f"{status} {payload}")
        cancel_task_id = payload["task"]["task_id"]
        time.sleep(4.0)  # let the engine claim it and start Blender
        status, payload = request(base, token, "POST", f"/v1/tasks/{cancel_task_id}/cancel", {})
        check(
            "POST /cancel -> 200 CANCELLED (running subprocess terminated)",
            status == 200 and payload["task"]["status"] == "cancelled",
            f"{status} {json.dumps(payload)[:300]}",
        )

        # --- 5. Task list + diagnostics reflect the live environment -----------
        status, payload = request(base, token, "GET", "/v1/tasks?limit=50")
        check(
            "GET /v1/tasks lists all three tasks",
            status == 200 and len(payload.get("tasks", [])) >= 3,
            f"{status} count={len(payload.get('tasks', []))}",
        )
        status, payload = request(base, token, "GET", "/v1/diagnostics")
        blob = json.dumps(payload).lower()
        check(
            "GET /v1/diagnostics -> 200 with blender + comfyui sections",
            status == 200 and "blender" in blob and "comfyui" in blob,
            f"{status} {blob[:300]}",
        )

    finally:
        engine.stop()
        api.stop()

    print("\n" + "=" * 64)
    passed = sum(1 for _, ok in RESULTS if ok)
    for name, ok in RESULTS:
        print(f"  {'PASS' if ok else 'FAIL'}  {name}")
    print("=" * 64)
    print(f"{passed}/{len(RESULTS)} live checks passed")
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())

