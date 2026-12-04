# AI Production Pipeline Studio

A local-first Windows production workspace for coordinating Blender, ComfyUI, and
creative-project tasks. The existing Blender video MVP remains available through
`run_app.bat`; the new platform shell is being built alongside it.

## Current working slice

- Native desktop shell with a persisted SQLite task queue and task event history.
- A single-worker executor with atomic claims, lifecycle transitions, restart
  recovery, dependency gating, bounded retry/backoff, cancellation, progress,
  and captured errors.
- A real Blender starter-scene task that writes into a unique application-owned
  output directory, then reopens the `.blend` file to verify it.
- A fixed Blender headphones CGI campaign task with draft (960x540) and final
  (1920x1080) profiles; both render 30 seconds (900 frames at 30 fps) and validate
  the exported H.264 video.
- A diagnostics panel for Blender, ComfyUI, task queue, database, disk space,
  local Comfy-named processes, and configured startup settings.
- Validated settings and a loopback-only ComfyUI URL by default.
- Optional AI Director shot planning with a Qwen model through a loopback-only,
  OpenAI-compatible local API (Ollama, LM Studio, or vLLM).
- Blender discovery, version probing, process execution, and output verification.
- ComfyUI health diagnostics that distinguish connection refusal, timeout, DNS,
  HTTP, malformed response, and startup-process failures.
- API-format ComfyUI workflows with explicit positive/negative prompt mappings,
  queue/history monitoring, interruption/error reporting, and verified output
  retrieval into the task's project asset directory.
- Unit/integration tests for task execution, persistence, Blender output, and
  both connection adapters.
- A disposable Blender still-render smoke test that validates PNG signature and
  dimensions when Blender is installed.
- A media-tool detection layer for FFmpeg/FFprobe plus metadata inspection
  helpers that validate actual file properties when those tools are installed.
- An AI Director workspace that creates typed, editable shot plans with exact
  rational-frame timing, persists them, and requires a successful local ComfyUI
  workflow preflight and explicit approval before queuing storyboard-image or
  per-shot video-generation jobs.
- Explicit one-per-line timed visual beats in the brief are mapped to one shot
  each and preserved as exact frame ranges by deterministic and Qwen-assisted
  planning.

This is an early development foundation, not the complete production pipeline in
the roadmap. A generic brief currently creates a verified disposable Blender
starter scene with a cube; it does not interpret the brief into a finished shot.
The headphones campaign is also a fixed preset, not prompt-directed content.
ComfyUI image workflows require a compatible API workflow and explicit mappings.
Models are not bundled; review each model's license and usage terms before
installing them. This workspace has a configured Wan2.2 TI2V 5B video profile:
its API workflow is in `config/wan2.2_ti2v_video_api.json`, and model assets are
kept outside Git under `models/wan2.2/`. Project-local ComfyUI input, output,
temporary and user data are under `outputs/`. In this workspace, Studio task
data and renders use `outputs/studio-data`; the machine-local settings file is
under `%LOCALAPPDATA%\AIProductionPipelineStudio`.

The AI Director supports deterministic planning and optional local Qwen-assisted
creative shot planning; both preserve exact frame allocation. Timed beats
written as `Description (0–5s).` are kept at their requested boundaries; briefs
without timed beats use the default five-second editorial segmentation.
To view or edit a saved shot prompt, open AI Director, select the plan and shot,
edit the prompt below the shot table, then use **Save selected shot prompt**.
Open a completed shot with **Open selected shot output**.
ComfyUI can produce storyboard stills or per-shot video clips when a compatible
workflow is configured. Video clip frame counts and frame rates are checked
with FFprobe. Wan2.2's temporal decoder can return up to three fewer frames
than requested; the Studio pads only that bounded shortfall and verifies the
exact target before assembly. Completed clips can be assembled into an H.264 MP4
with optional timed titles, subtitles, shot transitions, an end card with a logo,
a soundtrack and a recorded voiceover, with final frame count, dimensions, frame
rate and decode validation. Speech generation is not implemented.
See [AI Director implementation status](./docs/AI_DIRECTOR.md).

## Model and generation readiness

Status checked on 2026-12-01:

- **Video:** Wan2.2 TI2V 5B, UMT5 text encoder, and Wan VAE are installed under
  `models/wan2.2/`. The project has standard and fast-preview ComfyUI workflows.
  Fast preview uses fewer steps and a lower resolution, so it is for drafts;
  expect less detail and softer upscaling than the standard profile.
- **Images:** The Qwen-Image workflow is configured, and its VAE is installed,
  but its diffusion model and text encoder are missing. Qwen still-image
  generation is therefore not currently available.
- **Runtime:** ComfyUI was not listening on `127.0.0.1:8188` during this check.
  Restart the local ComfyUI server before running any ComfyUI generation task.
- **Quality evidence:** The routing, timing, validation, and review-gate
  improvements do not upgrade model weights or guarantee prompt/script
  adherence. The Qwen image route has not completed an end-to-end generation,
  and these profiles have not been independently demonstrated to produce
  consistently high-end results. Review generated shots before assembly.

The optional Qwen-assisted shot planner is separate from the Qwen-Image still
generation model: planning requires a separately configured local
OpenAI-compatible model server, while still generation requires the missing
Qwen-Image weights in ComfyUI.

## Requirements

- Windows 10 or later, x64.
- Python 3.10+ for the platform package (Python 3.13 is used for development).
- Blender installed for Blender checks and production operations.
- Comfy Desktop or another local ComfyUI server for ComfyUI integration.
- FFmpeg/FFprobe for actual video import/export and metadata inspection; the
  Studio detects and configures them when they are installed.
- NVIDIA GPU recommended for local image/video generation. This machine has an
  RTX 3090.
- Node.js/npm and VS Code are needed only to develop or run the VS Code
  companion extension.

## Development setup

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.lock
.\.venv\Scripts\python.exe -m pip install --no-build-isolation --no-deps -e .
```

Run the new desktop shell:

```powershell
.\.venv\Scripts\ai-production-studio.exe
```

Run tests and lint:

```powershell
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\ruff.exe check src tests
Push-Location vscode-extension
npm ci
npm test
Pop-Location
```

The original Blender video MVP can still be started by double-clicking
[`run_app.bat`](./run_app.bat).

## Local application setup

1. Install Blender and Comfy Desktop using their official distribution channels.
2. In Comfy Desktop, finish first-run setup with **local** execution and the
   NVIDIA option. Do not expose its server to the LAN; the Studio defaults to
   `http://127.0.0.1:8188`.
3. Open AI Production Pipeline Studio and use **Configure paths** to select the
   Blender executable. If you want the Studio to launch ComfyUI, explicitly set
   its executable, optional working directory, arguments (one per line), and
   bounded readiness timeout. Configure separate image and video workflow files
   there as needed; the app does not guess a ComfyUI Desktop command.
4. To run image-generation tasks, export an API-format workflow from ComfyUI and
   wrap it in a JSON file with explicit prompt bindings. Set this file as the
   **ComfyUI image workflow JSON** in **Configure paths**:

   ```json
   {
     "workflow": {
       "1": {
         "class_type": "CheckpointLoaderSimple",
         "inputs": {"ckpt_name": "REPLACE_WITH_AN_INSTALLED_CHECKPOINT"}
       },
       "2": {
         "class_type": "CLIPTextEncode",
         "inputs": {"text": "workflow default", "clip": ["1", 1]}
       },
       "3": {
         "class_type": "CLIPTextEncode",
         "inputs": {"text": "workflow negative", "clip": ["1", 1]}
       },
       "4": {
         "class_type": "EmptyLatentImage",
         "inputs": {"width": 512, "height": 512, "batch_size": 1}
       },
       "5": {
         "class_type": "KSampler",
         "inputs": {
           "seed": 1, "steps": 20, "cfg": 8, "sampler_name": "euler",
           "scheduler": "normal", "denoise": 1, "model": ["1", 0],
           "positive": ["2", 0], "negative": ["3", 0], "latent_image": ["4", 0]
         }
       },
       "6": {
         "class_type": "VAEDecode",
         "inputs": {"samples": ["5", 0], "vae": ["1", 2]}
       },
       "7": {
         "class_type": "SaveImage",
         "inputs": {"images": ["6", 0], "filename_prefix": "studio"}
       }
     },
     "prompt_inputs": {
       "positive": {"node_id": "2", "input": "text"},
       "negative": {"node_id": "3", "input": "text"}
     }
   }
   ```

   For per-shot video generation, a compatible video workflow wrapper must also
   declare `"output_type": "video"` and map `video_inputs.frame_count` and
   `video_inputs.frame_rate` to numeric inputs in that workflow. The Director
   supplies each shot's exact planned frame count and frame rate; set that
   wrapper as the **ComfyUI video workflow JSON** in **Configure paths**.
   FFprobe must be installed/configured; model checkpoints and custom nodes must
   already be available in ComfyUI. Generation can still fail if a workflow or
   model cannot meet the requested duration or hardware limits.
   Replace the checkpoint with a filename available in ComfyUI. The
   `prompt_inputs` mappings in the workflow JSON identify the prompt fields the
   Studio replaces; dedicated image/video workflows use their own mappings.
   Legacy workflows use the positive/negative node and input fields in
   **Configure paths**. Ambiguous or mismatched mappings fail validation. For
   production use, export your own complete API prompt graph rather than
   relying on this minimal example.
5. In AI Director, approve the video workflow to queue one clip-generation task
   per planned shot. After every shot is completed, use **Assemble final video**
   to queue an FFmpeg assembly task. The result is stored under
   `<data_dir>\output\director\<plan-id>\` and
   can be opened from the plan.
6. Run the Blender and ComfyUI checks. **Start configured ComfyUI** launches
   only the explicit command and polls the loopback API until ready or timeout.
7. A successful health check confirms only that the API is reachable; it does
   not mean a model is installed, required custom nodes are present, or a
   generation workflow is mapped.
8. For Qwen-assisted AI Director planning, start a local OpenAI-compatible
   server bound to localhost, load a Qwen model, and set its base URL and model
   name in **Configure paths** (for example `http://127.0.0.1:1234/v1` for
   LM Studio). Use **Create shot plan with Qwen**; planning runs in the
   background and a validated plan is saved only after a successful response.
   This is separate from Qwen-Image still generation. The app sends the
   production brief only to the configured loopback endpoint.

The settings file is stored under
`%LOCALAPPDATA%\AIProductionPipelineStudio\settings.json`. Logs, the task
database, and task outputs are stored under the configured `data_dir` (this
workspace uses `outputs/studio-data`; the default is
`%LOCALAPPDATA%\AIProductionPipelineStudio`). The app does not download model
weights automatically. Task-created `.blend` outputs are written under
`<data_dir>\output` in unique per-attempt directories; existing projects are
not overwritten.

The Studio also writes `action_registry.json` and `control_wiring_matrix.json`
from the live enabled UI controls, plus `integration_capabilities.json` from
dependency diagnostics. These reports distinguish blocked or unavailable
integrations from working controls; they do not claim that unconfigured external
services have been tested successfully.

## Task queue behavior

- New tasks are persisted and picked up by the background worker; queued tasks
  resume after restart.
- Task dependencies are stored explicitly. A task whose prerequisite is pending
  stays in a visible `waiting_for_dependencies` state; failed prerequisites fail
  dependents with a diagnostic.
- Tasks interrupted while active are marked failed with an explanation and can
  be retried after reviewing their logs.
- Manual retries are bounded by the configured retry limit and use persisted
  exponential backoff; the next retry time is visible in task details.
- Generic briefs currently run the built-in deterministic Blender starter-scene
  operation. Cancellation terminates its Blender subprocess.
- Explicit ComfyUI image-generation tasks wait for the local service when it is
  unavailable. Configured workflows are monitored via the ComfyUI queue/history
  API; outputs are downloaded into the allowed project asset folder (or
  app-owned assets directory), checked for readability, and recorded with the
  returned prompt ID.
- The task engine runs only its built-in local operation; it does not execute
  arbitrary user-provided Python or generated scripts.
- Queued tasks are eligible to resume after restart; tasks interrupted while
  active are marked failed with an explanation rather than blindly replayed.

## VS Code companion

The desktop app exposes an authenticated API on `127.0.0.1:8765` for the
companion in [`vscode-extension/`](./vscode-extension/). On Windows, its token
is encrypted with DPAPI and can be copied into VS Code SecretStorage using
**AI Production Studio: Configure Connection**. Extension setup, API behavior,
and recovery limitations are documented in
[`docs/SETUP_AND_RECOVERY.md`](./docs/SETUP_AND_RECOVERY.md).

## Node graph (initial tested core)

Use **Graph → Open Node Graph** or **Open Node Graph** in the desktop checks
toolbar. The initial canvas has an **Image Read → Image Copy** graph: choose an
actual supported image in the reader inspector, select an output directory in
the copy inspector, save the `.aipgraph` project, then run all nodes or selected
nodes (including their upstream dependencies). Nodes, typed sockets, links,
execution state, editable paths, output preview, cache metadata, and canvas
positions are serialized. Cycles and incompatible sockets are rejected;
parameter changes invalidate affected downstream results.

This is the first tested graph slice, not the full compositor specification.
Video/audio/3D/AI nodes, proxy/timeline playback, asynchronous graph
execution/cancellation, and portable media relinking are not implemented yet.
See [graph architecture and compatibility](./docs/GRAPH_ARCHITECTURE.md) for
the supported formats, test scope, and limitations.

## Implementation and test status

- [Implementation status](./docs/IMPLEMENTATION_STATUS.md)
- Latest check (2026-12-01): Python **136 passed, 1 skipped** (ComfyUI was not
  running, so its live health smoke test skipped); VS Code extension compile
  and tests **passed (2 tests)**. The [test report](./docs/TEST_REPORT.md)
  records earlier detailed test runs.

## Project and compliance documents

- [Upstream research and architecture decisions](./docs/REPOSITORY_RESEARCH.md)
- [License audit](./LICENSE_AUDIT.md)
- [Third-party notices](./THIRD_PARTY_NOTICES.md)
- [CycloneDX SBOM](./sbom.json)

## Limitations

Generated Blender scripts and ComfyUI custom nodes execute with the permissions
of the local user and are not sandboxed. Treat workflows, custom nodes, and AI
generated code as untrusted. The current shell does not execute generated code.
