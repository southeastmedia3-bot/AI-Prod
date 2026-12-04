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

## Shot review loop (2026-12-04)

Single-shot regeneration, draft/full quality choice, splitting of video beats
longer than five seconds, clearer video prompts, take history with "Use this
take", picture warnings, automatic resume after a ComfyUI outage, tolerance of
slow status polls, recorded seeds and a more compact Director layout are in place
(see `AI_DIRECTOR.md`). Tests are in `tests/test_review_loop.py`.

Verified with automated tests and an off-screen screenshot. These changes have not
yet been run against live ComfyUI or Qwen, or clicked through by hand. Picture
warning thresholds were set from about twenty earlier local renders.

## Finishing (2026-12-04)

Timed titles, typed or imported subtitles, a recorded voiceover mixed over the
soundtrack, an end card with a logo, crossfades or fades through black, and
opening and closing fades are applied during final assembly and can be changed
afterwards without rendering shots again (see `AI_DIRECTOR.md`). Tests are in
`tests/test_titles.py`, `tests/test_subtitles.py`, `tests/test_voiceover.py` and
`tests/test_transitions.py`, including real FFmpeg renders. The picture features
were also assembled from a copy of the earlier draft run's clips. Voiceover has
only been tried with test tones. None of it has been clicked through by hand.

## Preparation for the next real run (2026-12-04)

- Shots can start from a photo or from the previous shot's last frame (see
  `AI_DIRECTOR.md`). Tests are in `tests/test_start_pictures.py`. The upload route
  was checked against the installed ComfyUI source; no render has used it.
- Saving "Configure paths" no longer moves an untouched legacy workflow, recovery
  covers every interrupted task and the saved Qwen API key is encrypted
  (`tests/test_pre_run_fixes.py`).
- The AI Director fits a maximized 1920x1080 window without scrolling (measured
  off screen), and the render queue height can be dragged.

## Open, in suggested order

1. Live check of the shot review loop, then a 30 s ad made only with the app.
2. Generated speech, if wanted; sound effects.
3. Judge start photos and continuation on real renders.
4. Picture checks do not detect blur, murky pictures or wrong subject matter.
5. The Director panel scrolls on windows smaller than about 1920x1080.
6. Graph: blur and grade are far too slow for full-size images; grade can crash with
   negative brightness plus gamma; Write Video exports a single frame and overwrites.
7. Older lint findings, formatting, partly stale or corrupted files in `docs/`,
   `pytest` and `setuptools` advisories.
8. Qwen-Image diffusion model and text encoder are not installed.
9. The campaign script is located relative to the source tree, which blocks packaging.

## Generation quality evidence (RTX 3090, Wan2.2 TI2V 5B, 5-second shots)

| Profile | Time | Observation |
|---|---|---|
| Draft 640x352, 8 steps | about 1 min | Sampled frames unusable (blurred, near black or washed out) |
| Full 1280x704, 20 steps | about 14 min | One dark-prompt shot was recognisable and on brief |

Only one full-quality shot was completed. Consistency across shots and the
reference-image workflow are untested at full quality.
