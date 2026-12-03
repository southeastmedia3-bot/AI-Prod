# Repository research and architecture decisions

Research snapshot: 2026-10-28. This is an implementation-stage record, not a
claim that every possible dependency, model, node, or commercial term has been
legally audited. No upstream source has been copied into this workspace.

## Existing workspace and machine

- The original workspace contained `blender_studio_app.py`, `run_app.bat`, and
  `README.txt`; it was not a Git repository.
- The legacy application is a Tkinter UI that launches Blender in background
  mode for a one-video/optional-title MP4 render.
- Windows 11 Pro for Workstations, x64; Python 3.13 is installed.
- Blender 5.2.1 was detected at
  `C:\Program Files\Blender Foundation\Blender 5.2\blender.exe`.
- NVIDIA GeForce RTX 3090 with 24 GB VRAM; NVIDIA driver reports CUDA UMD
  13.3.
- Comfy Desktop 1.1.8 was installed from the `Comfy.ComfyUI-Desktop` WinGet
  package. The package installer hash was verified by WinGet. The local
  ComfyUI server did not answer on `127.0.0.1:8188` during the initial probe;
  first-run local setup/model readiness remains to be confirmed.
- Git was not available on PATH during the initial workspace inspection.
  Installing Git for Windows reached its administrator prompt and was
  cancelled, so this workspace still has no `.git` repository or history.

## Candidate evaluation

| Candidate | Canonical source / snapshot | License observed | Decision |
|---|---|---|---|
| Blender | [Official project](https://projects.blender.org/blender/blender); [developer docs](https://developer.blender.org/docs/); installed runtime 5.2.1. The source host returned HTTP 403 to this research client, so no source commit is recorded. | GPL-3.0-or-later for Blender as a whole; individual files may differ. | Use the installed executable and supported `bpy` interface. Do not clone Blender source for automation. A runtime version check is implemented; scene inspection and validated render operations are still future work. |
| ComfyUI | [Comfy-Org/ComfyUI](https://github.com/Comfy-Org/ComfyUI), inspected head `79cf64c21a1dba50749945ba9fe2e3a692f45438`; [HTTP/WebSocket routes](https://docs.comfy.org/development/comfyui-server/comms_routes). | GPL-3.0 (repository LICENSE). | Use Comfy Desktop as the installed server and documented loopback HTTP/WebSocket API. Do not vendor or patch its source. The first client probe checks `/system_stats`; prompt submission, workflow validation, WebSocket progress, and results are not implemented yet. |
| Comfy Desktop | [Comfy-Org/desktop](https://github.com/Comfy-Org/desktop); installed release 1.1.8, published by Comfy Org. | WinGet catalog reports GPL-3.0 for the app. | Use as an independently installed companion application; it is not redistributed by this project. Finish its local first-run setup before expecting the server health check to pass. |
| LangGraph | [langchain-ai/langgraph](https://github.com/langchain-ai/langgraph), inspected head `eb8ec111b3e9d3108af5d7bdcac51e3e913637a0`; [Python docs](https://docs.langchain.com/oss/python/langgraph/overview). | MIT (repository LICENSE). | Not added yet. Start with explicit SQLite-backed task records and deterministic adapters; add LangGraph only if resumable branching/approval workflows justify the additional runtime and checkpoint model. |
| Ollama | [ollama/ollama](https://github.com/ollama/ollama), inspected head `3fbc609be4b3ac5af8061bef6b0013a32e50d17f`; [REST API](https://docs.ollama.com/api). | MIT (repository LICENSE). | Optional local inference provider, not installed or integrated yet. Prefer its documented local REST API; do not copy the Ollama runtime into this app. |
| Cline | [cline/cline](https://github.com/cline/cline), inspected head `f817e59f698f01487920c00ede2dbecad5c0fa50`; README describes a VS Code extension and Node SDK. | Apache-2.0 (repository LICENSE). | Candidate for a later coding-agent adapter. Initial editor integration should use the official VS Code Extension API and keep agent execution/approval behind the orchestrator boundary; no Cline package or source is included. |
| OpenHands | [OpenHands/OpenHands](https://github.com/OpenHands/OpenHands), inspected head `17af119c331a87e881417e4afe95f83dd3c5cb2c`; the repository currently presents Agent Canvas and documents agent backends. | MIT (repository LICENSE). | Not selected for the first implementation: it adds a separate agent runtime/control plane when the requested extension can use VS Code APIs and an explicit orchestrator interface. Re-evaluate only for a concrete backend requirement. |
| Prefect | [PrefectHQ/prefect](https://github.com/PrefectHQ/prefect), inspected head `bdc282844dd7ad54b0734dcc48d0a597881591c0`. | Apache-2.0 (repository LICENSE). | Not selected for the local modular monolith. Its orchestration service is not justified for the current single-machine task store and adapters. |

For all GitHub candidates, the recorded SHA is the repository head returned by
the GitHub API on the research date, not a dependency pin. These repositories
are inspected candidates only; they are not submodules, build dependencies, or
redistributed components. Their exact tags, contribution/security policies,
optional commercial terms, and transitive dependencies must be rechecked before
any future integration.

## Initial architecture

- Keep the working legacy Tkinter video MVP untouched while adding the new
  `src/ai_production_pipeline_studio` package.
- Use a local native PySide6 shell, Pydantic-validated settings/task schemas,
  SQLite for local records, and standard-library subprocess/HTTP adapters.
- Default all local control traffic to loopback. ComfyUI settings reject
  non-loopback HTTP endpoints.
- Use official application APIs rather than vendored source. Keep model weights,
  custom nodes, workflows, and user assets outside the application source tree.
- Keep orchestration in-process until durable branching/checkpoint requirements
  demonstrate the need for LangGraph or a separate worker process.
- Prefer direct VS Code Extension API integration before embedding another
  coding-agent product.

## Compatibility matrix (verified versus planned)

| Component | Machine / planned interface | Current verification |
|---|---|---|
| Python | Python >=3.10 in the package manifest; development uses 3.13.17 | Package imports, tests, and UI construction passed on the local 3.13 venv. |
| Blender | Installed Windows Blender via executable path and `--version` | Real probe returned 5.2.1. A disposable 64x64 PNG render passed with PNG signature and dimensions verified. |
| ComfyUI | Local HTTP API, default `127.0.0.1:8188` | Real endpoint timed out; local setup/engine is not yet verified. Mocked `/system_stats` tests pass. |
| NVIDIA | RTX 3090 / 24 GB VRAM | Hardware detected; no model generation has been run. |
| VS Code extension | TypeScript, official extension API | Not implemented. Node.js/npm availability has not been audited yet. |

## Sources and review limits

- Blender license: https://www.blender.org/about/license/
- Blender Python API: https://docs.blender.org/api/current/
- ComfyUI README, LICENSE, CONTRIBUTING.md, SECURITY.md, and route docs were
  inspected at the recorded GitHub head.
- LangGraph, Ollama, Cline, OpenHands, and Prefect README/license sources and
  current head commits were checked. Full dependency-level license and
  contribution/security review is pending before adding any of them.
- Model weights, fonts, textures, workflows, and custom nodes have separate
  licenses; no default model is selected or bundled.
