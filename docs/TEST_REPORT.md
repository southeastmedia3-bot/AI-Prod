# Test Report

## Latest verified checks (2026-12-01)

| Check | Result | Notes |
|---|---|---|
| Full Python test suite | **136 passed, 1 skipped** | The ComfyUI live health smoke test skipped because the local server was not responding. |
| VS Code extension compile and tests | **Passed; 2 tests** | `npm test` compiled the TypeScript extension and ran both client tests. Extension Host acceptance was not run. |

## Earlier full-suite run (2026-11-08)

| Check | Result | Notes |
|---|---|---|
| Full Python test suite | **89 passed, 1 skipped** | Latest complete run (2026-11-08) used the workspace `.venv` Python 3.13 environment; real FFmpeg/FFprobe integration tests ran and passed. The skip is the ComfyUI live smoke test (server not running). |
| Ruff lint and format checks | **Passed** | `ruff check src tests` passed; `ruff format --check src tests` reported 26 files already formatted. |
| Installed dependency consistency | **Passed** | `python -m pip check` reported no broken requirements. |
| Local API and configuration focused tests | **6 passed** | Included authenticated loopback task create/read/cancel, rejected missing credentials and unknown fields, plus configuration tests. |
| ComfyUI live health | **Skipped in latest run** | The 2026-10-28 smoke test connected to the configured endpoint and reported a device; during the 2026-11-08 full-suite run the server was not listening, so the integration test skipped. |
| ComfyUI live generation/retrieval | **Not run** | The service reported zero installed checkpoints, so no workflow was submitted; workflow lifecycle tests use mocked responses. |
| TypeScript compile and extension test command | **Not run** | `node` and `npm` were unavailable; no extension dependencies were installed. |
| VS Code Extension Host acceptance | **Not run** | Cannot validate without a TypeScript toolchain and a working desktop app/API instance. |
| Extension manifest JSON | **Passed** | The package, TypeScript, launch, and task JSON manifests parsed successfully. |

## Coverage represented by the Python suite

- ComfyUI workflow graph and explicit prompt binding validation.
- Queue submission, lifecycle/history classification, output metadata and
  retrieval, unsafe path rejection, and API error cases using test doubles.
- Task persistence, transitions, dependencies, retry scheduling, engine
  execution paths, and recovery behavior.
- Authenticated local API request handling, task validation, task persistence,
  cancellation, and Windows DPAPI secret encryption/round-trip.
- Configuration and Blender adapter tests, including earlier real-Blender
  smoke verification recorded in [IMPLEMENTATION_STATUS.md](./IMPLEMENTATION_STATUS.md).
- Media tooling against the real FFmpeg/FFprobe binaries: connected-status
  validation from a live version probe, stream/format parsing of an actually
  generated H.264+AAC clip (320x240 @ 25 fps, ~2 s), and missing-binary /
  corrupt-file error paths. These tests skip cleanly when the FFmpeg suite is
  not on PATH; configuration-error tests run everywhere because explicit
  configured paths are authoritative by design.

## Interpretation

The Python test suite establishes behavior under its tested local and mocked
conditions only. It does not establish that a configured checkpoint, custom
ComfyUI node, hosted model credential, model API, or VS Code installation works.
No live ComfyUI image, hosted model response, or full production deliverable was
generated during this run.

## Node-graph increment (2026-10-28)

| Check | Result | Notes |
|---|---|---|
| Graph model/executor tests | **8 passed** | Real Qt-generated PNG decode/copy, cache reuse, content-change invalidation, connection/cycle validation, dependency execution, disabled bypass, failure propagation, schema migration, and node-version/parameter validation. |
| Graph editor test | **1 passed** | Offscreen Qt editor initialization, selection inspector, and parameter-driven downstream invalidation. |
| Real graph save/reopen smoke | **Passed** | Executed Image Read → Image Copy using an actual 1280×720 Blender render frame; saved/reopened the graph, verified the copied image, and reran to check its persisted cache. |
| Full Python suite after graph addition | **46 passed** | Full regression suite completed after adding the graph slice. |
| Graph UI smoke launch | **Passed** | Dialog instantiated offscreen with two nodes and one edge. |
| ComfyUI health | **Connected** | The live integration smoke test reached the configured API and reported one device. |
| ComfyUI generation | **Not run** | Live checkpoint query returned an empty list; no model-dependent graph was submitted. |

Real sample graph: `%LOCALAPPDATA%\AIProductionPipelineStudio\output\graph-samples\sample_image_copy.aipgraph`
with its validated copied image in the adjacent `asset-output` directory.

See [GRAPH_ARCHITECTURE.md](./GRAPH_ARCHITECTURE.md) for the graph format,
supported nodes, compatibility choices, and known limitations.

## Media tools increment (2026-11-08)

| Check | Result | Notes |
|---|---|---|
| Missing configured executable reports not found | **Passed** | `validate_media_tool` with a nonexistent configured path returns `connected: false`, status `not_found`, and an error naming the missing file. Runs everywhere; no FFmpeg required. |
| Connected status from real binary | **Passed** | `validate_media_tool` ran the actual FFmpeg version probe; reported connected with a version banner starting `ffmpeg version`. |
| Real clip generation + probing | **Passed** | A 2-second 320x240 @ 25 fps H.264+AAC video was generated from FFmpeg lavfi sources (`testsrc`/`sine`); probed width, height, frame rate (~25), codecs (`h264`/`aac`), duration (~2 s), and frame count (>= 40) all verified. |
| Missing-ffprobe error path | **Passed** | Probing with a configured ffprobe path that does not exist raises `FileNotFoundError`; an explicitly configured missing executable no longer falls back to PATH. |
| Corrupt-file error path | **Passed** | Probing a non-media file surfaces the FFmpeg failure as `RuntimeError` ("FFprobe could not inspect"). |
| Full Python suite after media tools increment | **89 passed, 1 skipped** | The skip is the ComfyUI live smoke test (server not running). Media tests that need binaries skip cleanly when the FFmpeg suite is absent from PATH. |

Behavior change: an explicitly configured executable path in Settings is now
authoritative — if it does not exist, lookup fails with a clear error instead
of silently resolving to another binary on PATH.
