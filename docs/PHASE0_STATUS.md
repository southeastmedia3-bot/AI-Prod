# Pre-development test pass and Phase 0 fixes (2026-12-03)

## Verification after the fixes

- Python suite: 148 passed with ComfyUI running (147 passed, 1 skipped without it).
- VS Code extension: compiles; 3 tests pass.
- `tests/live_smoke_check.py`: 14/14 with real Blender and ComfyUI.
- Live: basic planner to assembled video (draft workflow) completed; cancelling a
  running ComfyUI job interrupted it and emptied the queue.
- Source backup taken before the fixes:
  `outputs/backups/source-before-phase0-2026-12-03.zip`.

## Fixed

Regression tests are in `tests/test_phase0_regressions.py` and
`vscode-extension/test/client.test.ts`.

- Shots with an empty negative prompt failed on every Wan workflow.
- VS Code extension could not submit, cancel or retry tasks.
- Closing the app permanently cancelled a running Blender task.
- ComfyUI cancel failed on the empty reply; running or timed-out jobs kept going.
- Read Video / Write Video graph nodes could not run or save.
- New graphs opened with their nodes outside the view.
- A second app instance failed the first instance's running task.
- A queued plan could be approved again, duplicating tasks.
- Periodic refresh overwrote unsaved prompt edits, reset the plan JSON scroll
  position and hid the preflight failure reason.
- Invalid local API tasks dropped the connection; a second server could share the port.
- Legacy Tkinter app could not render on Blender 5.2.
- Unreadable settings file now shows a message instead of failing silently.

## Open, in suggested order

Done since the first commit: single-shot regeneration with a negative-prompt field
(see `AI_DIRECTOR.md`), and a scrollable Director panel, which lowered the window
minimum from 1374x1017 to about 1130x735.

1. Cap or split long shots; the planner can request 9 s or more in one generation.
2. Choose draft or full quality in the Director.
3. Basic planner writes "Storyboard still" into video prompts.
4. Tasks waiting for ComfyUI never resume; one slow status poll fails a job.
5. Automated clip quality checks. Mean brightness alone is not enough: a good
   low-key shot measured as dark as unusable ones.
6. Titles, end card, transitions, voiceover, subtitles.
7. No in-app browser for earlier takes or earlier final videos.
8. Graph: blur and grade are far too slow for full-size images; grade can crash with
   negative brightness plus gamma; Write Video exports a single frame and overwrites.
9. Recovery skips tasks older than the newest 1000.
10. Qwen API key is stored in plain text.
11. Older lint findings, formatting, partly stale or corrupted files in `docs/`,
    `pytest` and `setuptools` advisories.
12. Qwen-Image diffusion model and text encoder are not installed.
13. The campaign script is located relative to the source tree, which blocks packaging.

## Generation quality evidence (RTX 3090, Wan2.2 TI2V 5B, 5-second shots)

| Profile | Time | Observation |
|---|---|---|
| Draft 640x352, 8 steps | about 1 min | Sampled frames unusable (blurred or near black) |
| Full 1280x704, 20 steps | about 14 min | One dark-prompt shot was recognisable and on brief |

Only one full-quality shot was completed. Consistency across shots and the
reference-image workflow are untested at full quality.
