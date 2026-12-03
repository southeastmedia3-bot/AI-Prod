# Implementation Status

This status distinguishes implemented/tested behavior from live-service
verification. A passing mock-based test does not establish that an external
ComfyUI installation or model provider is operational.

## Component status

| Component | Status | Verified behavior | Remaining work |
|---|---|---|---|
| Existing Blender Studio MVP | Preserved | The original app source and `run_app.bat` remain in the workspace. | Interactive acceptance testing of the legacy editing UX was not repeated. |
| Desktop Studio | Implemented foundation | PySide6 task queue, task details, diagnostics, task-type selection, ComfyUI settings, and the authenticated bridge UI are present. Python tests pass. | No interactive Windows user-acceptance run was performed for the latest UI changes. |
| Blender adapter | Verified for starter scenes and fixed campaign rendering | Blender tasks support the starter scene and a queueable fixed 30-second headphones CGI campaign with draft (960x540) and final (1920x1080) profiles. Both export the exact 900 frames at 30 fps and validate selected dimensions, H.264 video-only output, and a complete FFmpeg decode; the `.blend` and MP4 are persisted as task artifacts. | The headphones campaign remains a fixed preset; prompt-directed scene creation, configurable campaign content, and ComfyUI-asset-driven composition are not implemented. |
| ComfyUI health/startup | Previously health/schema checked; currently stopped | Earlier live `/object_info` checks included the Wan2.2 nodes and Qwen image node types used by the project workflows. | The API was not responding on 2026-12-01. The Qwen model files are not installed; no Qwen generation was run. The configured startup command remains unverified. |
| ComfyUI workflow execution | Implemented and unit-tested; live schema validation | API-format workflow validation, explicit prompt/seed/frame mappings, output routing, queue/history monitoring, failure/interruption handling, output retrieval, safe registration, and image readability checks are covered. Wan and Qwen workflow node classes were checked against live ComfyUI schemas. | A complete generation/output retrieval run for the current routed profiles remains unverified. Monitoring uses queue/history polling. |
| Durable task orchestration | Implemented foundation | SQLite task/event/dependency persistence, validated transitions, dependency gating, bounded manual retry/backoff, task recovery diagnostics, cancellation, and worker execution have tests. | Retry is manually requested rather than automatically retried. Exactly-once execution and resumable remote checkpoints are not guaranteed. |
| Local desktop/VS Code API | Implemented and locally tested | The API binds only to `127.0.0.1`, requires a bearer token, limits request size, validates task fields and project roots, and supports task submission, listing, details/events, cancellation, and diagnostics. Windows DPAPI encrypts the persisted token. | No independent penetration/security review or multi-process/port-conflict acceptance test was performed. |
| VS Code extension | Implemented; compile/unit tests pass | A VS Code extension manifest, activation commands, secure token storage, task submission/progress/cancellation, artifact opening, script diffs, and diagnostics are present. On 2026-12-01, TypeScript compilation and both automated tests passed. | A VS Code Extension Host acceptance run has not been executed. |
| Editable node graph | Initial executable image graph implemented | Qt Graphics View canvas provides movable/selectable nodes, typed visible sockets/edges, parameter inspector, connection controls, full/selected execution, disable/bypass, output preview, cache invalidation, and graph save/open. Real temporary PNG tests validate image decode/copy, content hash cache reuse, source-change invalidation, cycle/type rejection, selected upstream execution, failure propagation, and schema migration. | Only Image Read and Image Copy are implemented. Execution is synchronous; media references use absolute paths; timeline, video/audio/3D/AI nodes, proxy playback, undo/redo, and persistent run recovery are outstanding. |
| Media tools (FFmpeg/FFprobe) | Implemented; verified against real binaries | Detection resolves PATH plus common install locations, and an explicitly configured path is authoritative: a missing configured executable fails instead of silently falling back to another binary. `validate_media_tool` reports connected status from a live version probe, and `probe_media_file` parses streams/format metadata. Tests generate a real H.264+AAC clip with FFmpeg and verify probed width/height, frame rate, codecs, duration, and frame count; missing-ffprobe and corrupt-file error paths are covered. | Live export of user content is not exercised end to end in the suite; media tests skip cleanly when the FFmpeg suite is absent from PATH. |
| Model routing | Implemented local workflow routing foundation | Image and video tasks resolve to separate ComfyUI workflow settings, legacy workflows are accepted only for their declared output type, Director shot output is selectable, and persisted tasks receive stable deterministic seeds. Focused routing and UI tests pass. | Qwen model weights and a successful RTX 3090 image-generation run are still outstanding. Hosted-provider routing, model comparison, usage/cost tracking, and model-key management are outside this local pilot. |
| End-to-end production pipeline | Partial; local image/video routes and video-to-export path | Director can route storyboard stills and video clips independently, explicitly approve generation, track outputs, require a visual-review confirmation before assembly, and optionally mix a user-supplied soundtrack. Final video/audio streams and complete decode are validated; silence remains the default. | The Blender preset is not driven by Director prompts or shot assets. Voiceover, SFX layering, subtitles, brand copy, generated-image-to-Blender composition, automated perceptual quality scoring, optional revision and a unified delivery report remain outstanding. |
| Git/version control | Available; repository initialized | Git commands and repository metadata are present in the workspace. | Review and commit changes using the project’s normal review process. |

## Test evidence

The configured project Python 3.13 environment ran the full suite after the
graph slice (2026-10-28): **46 passed**. Blender and ComfyUI health smoke
tests ran, with ComfyUI reporting one device. Ruff checks and Qt editor smoke
tests are recorded in the latest test report. ComfyUI generation remains
unverified because its installed checkpoint list is empty.

Latest full-suite run (2026-11-08): **89 passed, 1 skipped**. The single skip
is the ComfyUI live smoke test, which requires a running server at
`http://127.0.0.1:8188`; it was not listening during this run.

A subsequent full-suite run on 2026-11-08 (after fixing a startup-worker race
in `test_diagnostics_refresh_action`) completed with **92 passed**.

Latest full-suite run (2026-12-01): **136 passed, 1 skipped**. The skip is the
ComfyUI live health smoke test because the local server was not responding.
The preceding full-suite run after workflow-routing and visual-review changes
reported **137 passed**. Targeted Ruff checks for those changed Python source
and tests passed. Earlier live ComfyUI `/object_info` checks found no missing
node classes in the five configured Qwen/Wan profiles.

The VS Code extension compiled successfully and its two automated tests passed
on 2026-12-01. An Extension Host acceptance run remains outstanding.

Media tooling now has real-binary integration coverage:
`tests/test_media_tools.py` validates connected status against the actual
FFmpeg version banner, generates a 2-second H.264+AAC clip from FFmpeg lavfi
sources, and verifies probed width/height, frame rate, codecs, duration, and
frame count; missing-ffprobe and corrupt-file error paths are covered as well.
These tests skip cleanly when the FFmpeg suite is not on PATH.

The API tests exercised local authenticated HTTP requests and Windows DPAPI
round-tripping. ComfyUI tests use mocked responses; they are not evidence of
successful live generation. The VS Code extension's two client tests and
TypeScript compilation passed on 2026-12-01; Extension Host behavior remains
unverified.

See [TEST_REPORT.md](./TEST_REPORT.md) for command-level results and
[SETUP_AND_RECOVERY.md](./SETUP_AND_RECOVERY.md) for setup, recovery, and known
limitations.
