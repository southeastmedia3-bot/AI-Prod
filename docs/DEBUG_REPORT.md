# Production Pipeline Debug Report

## Findings

### The `new shot` task was stuck because nothing executed tasks

The SQLite row existed with status `pending`, but the previous desktop workflow
only inserted and listed rows. It had no worker, atomic claim, state transitions,
or execution function, so `pending` was the only possible outcome.

The task lifecycle now persists planning, ready, running, verifying, waiting,
retry, completion, failure, and cancellation states plus progress, timestamps,
plan, logs, output paths, and an event history. A single background worker
atomically claims pending tasks. Pending work resumes on launch; interrupted
active work is marked failed for explicit review and retry.

The existing `new shot` task was run with the discovered Blender 5.2.1
installation. Blender created a new starter scene, saved it under the
application-owned output directory, then reopened the saved project and verified
that it contains a mesh object. The task is now `completed` at 100%; the output
is under:

`%LOCALAPPDATA%\AIProductionPipelineStudio\output\<task-id>\<attempt-id>\starter_scene.blend`

No existing Blender project was opened or overwritten.

### Comfy Desktop was running, but its API was not

At the time of the check, Windows showed multiple `Comfy Desktop` processes, but
there was no listener on `127.0.0.1:8188`. The Studio's `/system_stats` check
therefore correctly failed; an installed/running desktop shell is not proof that
the ComfyUI backend is ready.

Comfy Desktop's own log reported a background download for the
`video_minimax_h3_r2v` template, estimated at 41 GB. It listed five models,
including a 2,681 MB VAE and a Qwen 32B model, recorded `ERR_CONNECTION_RESET`
retries, and last showed the VAE at 1,609/2,681 MB. That log activity explains
the incomplete first-run setup; it does not prove that the backend can start.
The model download was not stopped or deleted. The Studio now reports distinct
refusal, timeout, DNS, HTTP, malformed-response, and startup-process errors and
can launch ComfyUI only when the user explicitly configures a command.

The Studio can validate the node types in an API-format workflow, submit a
configured workflow, and query its history. It does not yet include a
production-ready workflow/model selection or returned-asset pipeline. Until that
mapping is configured, a ComfyUI-related task will wait for an unavailable
service or fail explicitly rather than claim that generation succeeded.

## Implemented diagnostics and task behavior

- Diagnostics report the Blender executable/version, ComfyUI API result and
  category, Comfy-named Windows processes, SQLite quick-check, free disk space,
  output location, and task counts.
- Integration settings include a loopback-only API URL, explicit optional
  startup executable/working directory/arguments, and a bounded readiness
  timeout. No shell command is inferred or run automatically.
- The desktop queue refreshes task progress/details and exposes retry/cancel.
- Blender task output is unique per attempt and verified by reopening it with
  Blender. Cancellation terminates the child process.

## Verification

- `19 passed, 1 skipped` in the project suite. The skipped live ComfyUI test
  requires the local API, which was not listening during the check.
- Ruff checks passed.
- Real Blender 5.2.1 tests passed for a disposable 64×64 still render and for
  creating, saving, reopening, and verifying a starter scene.
- The original `new shot` database task completed through the real executor.
- An offscreen Qt smoke test instantiated the updated desktop window, displayed
  its task row and diagnostics, and shut down without worker-signal errors.

## Remaining work

This is not a complete AI production pipeline. The Blender operation is a
starter-scene demonstration rather than a brief-to-shot renderer. ComfyUI model
and workflow selection, generation result import, broader Blender operations,
and release packaging remain future work.
