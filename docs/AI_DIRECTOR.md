# AI Director implementation status

The AI Director tab is an incremental local-first implementation, not a finished
autonomous film-generation system.

## Available now

- Enter a brief, select a deliverable, exact duration, supported UI frame-rate
  option and output resolution.
- Create an editable Pydantic-validated production plan with scenes, shots,
  prompts, workflow requirements, generation-job records, timeline clips, export
  settings and validation checks.
- Optionally generate scene descriptions, shot breakdowns, continuity notes and
  storyboard prompts with a locally hosted Qwen model through an
  OpenAI-compatible chat-completions API. Configure the loopback base URL and
  model identifier in **Configure paths**; use the identifier returned by the
  server's `/v1/models` endpoint. The adapter requests structured JSON using
  the plan's Pydantic-derived JSON Schema, so the endpoint must support
  `response_format.type = "json_schema"`. The network request runs in a worker
  thread; the plan is schema-validated before it is saved.
- Qwen-generated creative details cannot alter shot IDs, scene assignments,
  rational frame rate, frame ranges, or total duration. The deterministic
  planner remains available and does not require a model server.
- Edit and persist each shot prompt before approving the generation jobs.
- To find a saved prompt, open **AI Director**, choose the plan in the plan
  picker, and select a row in the **Shot** table. Its full prompt appears in
  the editor below the table; use **Save selected shot prompt** to persist
  edits. The lower details pane shows the complete validated plan JSON and
  provenance. After generation, select a shot and use **Open selected shot
  output**, or use **Open final video** after assembly.
- Allocate shot frame ranges contiguously against the selected rational timebase.
  Durations that cannot be represented as an integer number of frames are
  rejected rather than silently rounded.
- Preserve explicit timed beats when they are written one per line with a
  trailing range such as `Macro hinge detail (0–5s).` Ranges must be contiguous
  from zero through the selected duration and must land on whole frames at the
  selected frame rate. In a video plan, a beat longer than five seconds is split
  into near-equal consecutive shots with the same total frames; storyboard plans
  keep one shot per beat. Split shots are generated separately, so check
  continuity between them. Qwen receives the exact shot IDs, beat descriptions,
  and frame boundaries; it only enriches creative text and prompts.
- Persist and reopen plans in the same SQLite database as the durable task queue.
- When a local ComfyUI API workflow is configured, check its prompt mappings,
  server health and workflow node classes asynchronously. Explicitly approve
  before queuing one ComfyUI task per planned shot.
- Select **Shot output** to route storyboard images and video clips independently.
  Configure the image and video API workflow paths separately under
  **Configure paths**; a legacy workflow is used only when its declared output
  type matches the selected route. Each workflow's JSON defines its own prompt
  mappings; the shared settings mappings are retained only for legacy workflows.
  Image shots use image-generation tasks and do not enter video assembly.
- Video workflows can declare `"output_type": "video"` and provide explicit
  numeric `video_inputs.frame_count` and `video_inputs.frame_rate` mappings.
  The Director sends each shot's exact planned frame count and rational-plan
  frame rate to that workflow. Video tasks require FFprobe and fail visibly
  unless exactly one video is produced with the planned frame count and frame
  rate. Wan2.2's temporal decoder can return up to three fewer frames than the
  request; the Studio pads only that bounded shortfall by cloning the final
  frame, then validates the normalized clip.
- After all video shots complete, **Assemble final video** queues a dependent
  assembly task only after the user checks an explicit confirmation that every
  generated shot has been visually reviewed and accepted. FFmpeg concatenates
  clips in timeline order, normalizes them to the plan's dimensions and rational
  frame rate, and writes an H.264 MP4. The output is checked for exact frame
  count, dimensions, frame rate, codec, audio
  policy and complete FFmpeg decode before it is marked complete. By default,
  the video remains silent. An optional soundtrack can be selected in the
  Director panel; the source must contain audio, is looped or trimmed to the
  timeline duration, faded out over the final two seconds, and encoded as AAC.
  The selected source path is saved with the plan. Output is stored under the
  configured `data_dir/output/director/<plan-id>`; this workspace configures
  `data_dir` to `outputs/studio-data`.
- Track task status and verified output paths in the saved plan. Double-click
  a shot row to open its first verified output.

## Draft, standard and full quality

**Render quality** lists the configured workflow and, when it declares a profile,
its other quality versions from the same folder. **Standard** is preselected when
there is one: it is the level below the highest and the one for finished work.
**Full** is the largest size (1280x704) and keeps the GPU busy much longer; it is
used only when picked. The choice applies to the next approval or regeneration and
is saved on those tasks, so a later retry renders the same way. Draft output is
for checking the process; it is often blurred, washed out or nearly black.

| Level | Text-only shots (5B) | Picture-started shots |
|---|---|---|
| Draft | 960x544, 16 steps | 5B, 960x544, 16 steps |
| Standard | 960x544, 20 steps | 14B, 960x544, 4 steps |
| Full | 1280x704, 20 steps | 14B, 1280x704, 4 steps |

A workflow takes part by declaring a shared family name and its quality:

```json
"profile": {"family": "wan22-ti2v-5b-text", "quality": "draft"}
```

## Reviewing shots and takes

Each finished video clip is sampled for clearly broken pictures. The shot table
shows `check:` followed by **nearly black**, **nearly blank white**,
**mostly near-white** or **no visible motion**. These are warnings only. Blur,
dim murky pictures and wrong subject matter are not detected, so every shot still
needs a person to look at it. The assembly confirmation repeats the warnings and
lists shots whose current take has not been opened since the app started.

**Takes** lists every take of the selected shot with its quality and warnings.
**Open selected shot output** opens the chosen take. **Use this take** makes an
earlier completed take current again, restores its prompt, and requires the final
video to be assembled again. **Show plan JSON** reveals the full plan.

## Finishing: titles, subtitles, voiceover, end card and transitions

**Finishing…** edits what is added during final assembly. No shot is
rendered again. Enter one title per line with its time in seconds:

```text
Meet Aero (0-3s)
top: Forty hours of battery (9-13s)
```

Titles sit at the bottom unless a line starts with `top:` or `center:`. Long text
wraps, and titles fade in and out. Two titles cannot share a position and a time.

Subtitles use the same line form, or **Import .srt file…** reads a UTF-8 SubRip
file (line breaks inside a cue become spaces and styling is removed). Subtitles
cannot overlap each other or, when drawn, a bottom title. An `.srt` file is saved
on every assembly: beside the video when subtitles are not drawn, or in a
`captions` folder when they are, so that players do not show them twice. A plan
holds up to 500 cues. Long lists need FFmpeg 7 or newer.

A voiceover is a recording you supply, placed at a start time. It must fit in the
video after that time. A selected soundtrack is turned down while the voice is
heard and returns in the pauses. Without a soundtrack the rest of the video is
silent. The Studio does not generate speech or adjust the recording's loudness.

The end card has a headline and an optional second line. It covers the last
seconds of the timeline over heavily dimmed footage, so the video length does not
change; titles cannot overlap it. Shots under the end card are still rendered.
An optional PNG or JPEG logo sits above the headline, scaled to fit half the
width and a fifth of the height. Transparency is kept.

**Between shots** chooses a hard cut (default), a crossfade or a fade through
black, with one length for the whole video. A crossfade holds the last frame of
the outgoing shot while the next one appears, so every shot still starts on its
planned frame. The transition cannot be longer than the shortest shot. The
opening and closing fades to black use the same length.

These settings can be changed after assembly. The previous final video stays on disk and is
listed in the plan; assemble again to make the new one. Text uses Segoe UI Bold or
Arial Bold from the Windows Fonts folder, so scripts those fonts lack will not
display. Custom fonts and colours are not supported.

## Starting a shot from a picture

**Starts from** sets what the selected video shot begins with:

- **Text only** (default).
- **A photo:** the picture becomes the first frame of the clip. It is not a loose
  style reference, so use a photo that works as an opening frame. It is resized and
  centre-cropped to the workflow's resolution.
- **Previous shot's last frame:** the clip continues from the end of the shot before
  it. These shots render one after another.

Choose this before approval, or change it and then regenerate the shot. Shots that
start from a picture use the image-guided workflow found beside the selected one
(same quality, profile family differing only in its suffix). A workflow declares
where the picture goes:

```json
"image_input": {"node_id": "59", "input": "image"}
```

The Studio uploads the picture to ComfyUI's input folder when the job is submitted.
If the previous shot is regenerated or its take is switched, the following shot is
marked **previous shot changed since this take**; regenerate it to join them again.
If a shot fails, shots waiting for it fail too and need **Retry selected** after it.
Neither option has been judged on real renders yet. Long chains of continued shots
may drift in colour or sharpness.

### Drawing a new start picture

Choose **A new picture drawn first** to have the studio draw the shot's first frame
and then animate it. Type what the picture should show in the field below the shot,
or leave it empty to use the shot prompt. A picture prompt works best when it
describes one still moment (subject, setting, light, lens), while the shot prompt
describes what moves.

The picture is drawn by the configured ComfyUI image workflow, or else by
`config/z_image_turbo_keyframe_api.json` (the file beside the video workflow that
declares `makes_start_pictures`). It needs these files from
`Comfy-Org/Z-Image-Turbo` (Apache 2.0):

- `models/z-image/diffusion_models/z_image_turbo_bf16.safetensors`
- `models/z-image/text_encoders/qwen_3_4b.safetensors`
- `models/z-image/vae/ae.safetensors`

On an RTX 3090, pictures took about 18 seconds each once the model was loaded, and
each 4-second 14B clip took 13 to 15 minutes (peak 23.4 GB of GPU memory, 81 C).
Starting ComfyUI with `--disable-dynamic-vram` did not shorten a clip.

When Qwen plans a video, it also writes a picture prompt for each shot, and those
shots are set to draw a new picture (later parts of one action continue from the
part before). Change the choice per shot before approval.

A video workflow that adds in-between frames itself declares
`output_frame_multiplier` (2 to 4). The 14B workflow does: it renders at 960x544,
adds frames with RIFE (`models/finishing/frame_interpolation/rife_v4.26.safetensors`
from `Comfy-Org/frame_interpolation`) and enlarges to 1920x1080. On an RTX 3090 a
4-second shot at that size took 215 s (peak 22.1 GB, 79 C, 266 W), against 13 to 15
minutes at 1280x704, and looked only slightly softer. In a full two-shot run, with
pictures drawn first, the clips took about 6 to 6.5 minutes each (peak 24.2 GB,
81 C), and Qwen planning took 279 s. The larger size is the Full level
(`config/wan2.2_i2v_14b_4step_720p_api.json`).

Do not add RealESRGAN x4 upscaling to this workflow on that card: it took about six
minutes per clip, and the GPU stopped responding during the second such run.

To look at the pictures before any video is rendered, choose **Draw start
pictures** and then **Review picture** on each shot: **Use this picture** makes it
the shot's starting photo, and **Draw another** draws a new one. Pictures first
drawn for one plan share a seed. Qwen also writes one shared description of the
place and light, which is added to every picture prompt.

All pictures of a plan are queued before its clips. Regenerating such a shot draws a
new picture; to keep one you like, choose **A photo** and select that file.

## Planning speed

The planner is asked not to reason at length (`reasoning_effort: none`; set
`qwen_reasoning` to true to allow it). On an RTX 3090 with `qwen3.8:27b` a two-shot
plan then took 54 s, against 124 to 279 s with reasoning, which also returned an
empty reply in some runs. The reply format requires the picture words, because
without reasoning the model left them out.

A later full run of the same two-shot brief planned in 37 s, drew both pictures in
66 s and rendered the two Standard clips in 728 s (about 6 minutes each, peak
24.3 GB, 82 C, power limit 350 W). A single clip in a fresh ComfyUI takes 215 to
279 s, so clip times vary for single clips too.

The cause is heat. During a measured clip the card reported a software thermal
slowdown for the whole of sampling: the core clock fell from 1,330 to about 850 MHz
and power to about 175 W, with the reported temperature at 70 to 79 C, below the
card's 83 C target. Nothing spilled into system memory. The likely hot part is the
video memory, which this card does not report through `nvidia-smi`. The app writes
a note in a task's log when heat slowed the card during a quarter or more of a job.

## Protecting the graphics card

Before each ComfyUI job the engine waits until the GPU is at 65 C or cooler (for at
most 10 minutes), and it stops a running job at 84 C or if `nvidia-smi` stops
answering. The settings `gpu_resume_temperature_c`, `gpu_stop_temperature_c` and
`gpu_cooldown_timeout_seconds` change this. It also asks ComfyUI to unload its
models when the next job uses another workflow. Without `nvidia-smi` nothing is
checked. Cooling is what shortens renders: a stronger fan curve, better case airflow, and a
check of the video-memory temperature (for example in HWiNFO) and of the card's
thermal pads. A power limit alone helps little while heat already holds the card
well below its limit. The app cannot change any of these.

Two other measures were tried on an RTX 3090 and not adopted: starting ComfyUI
with `--reserve-vram 1.5` made a shot slower (263 s against 215 s) without lowering
memory or temperature, and a 12,288 instead of 32,768 token context saved only
0.1 GB of the planner's 16.8 GB.

## When ComfyUI is unavailable

A task that finds ComfyUI offline waits and resumes by itself when the API answers
again. Tasks left waiting from an earlier session are not started automatically;
use **Retry selected**. While a job is running, status requests that fail are
tolerated for three minutes before the job is marked failed.

## Regenerating one shot

After a shot's render has completed, failed or been cancelled, select it, edit its
prompt or negative prompt if needed, and use **Regenerate selected shot**. Only that
shot is queued again, with a new seed and the selected render quality for the
plan's output type. An empty negative prompt keeps the workflow's own default; the
Wan workflows add a shot's negative prompt to that default instead of replacing it.

Earlier takes and final videos stay on disk and are listed in the plan JSON
(`previous_task_ids`, `previous_final_videos`). A regenerated plan must be reviewed
and assembled again; the new final video gets a `-v2`, `-v3`, ... suffix. A shot
cannot be regenerated while it is still rendering or while assembly is active.

## Workspace model profiles

The local image pilot is `config/qwen_image_fp8_api.json`. Its ComfyUI node
classes and required inputs were checked against the running server's live
`/object_info` schema. The profile uses Qwen-Image FP8 with a 16:9, 1664x928
latent and 50 sampling steps. Put the diffusion model, Qwen 2.5-VL FP8 text
encoder and Qwen image VAE in the project directories configured by
`config/wan2.2_extra_model_paths.yaml`:
`models/qwen-image/diffusion_models`,
`models/qwen-image/text_encoders`, and `models/qwen-image/vae`.
Those Qwen weights are not installed yet, and no Qwen still has been generated;
the profile is not considered operational until a local run produces a
decodable image. RTX 3090 memory use and run time therefore remain unverified.

The Director keeps storyboard-image generation separate from Wan video
generation. The image workflow can be selected now, but do not approve a Qwen
job until its model files have been installed and the live preflight succeeds.

## Workspace Wan2.2 profile

The Wan workflows declare `frame_count_step: 4`: clips are rendered at the next
frame count of the form 4n+1 and trimmed to the planned length. Before a render,
and after Qwen planning, the Studio asks Ollama to unload the planning model so
that it does not occupy GPU memory.

This workspace includes an API-format ComfyUI workflow at
`config/wan2.2_ti2v_video_api.json` and a model-path configuration at
`config/wan2.2_extra_model_paths.yaml`. The profile uses Wan2.2 TI2V 5B for
text-to-video and image-to-video at up to 720p; the official Wan model page
describes 24-fps generation. The Studio workflow sets the saved clip's frame
rate from the exact timeline plan.

At standard quality, shots that start from a picture use
`config/wan2.2_i2v_14b_4step_api.json` (Wan2.2 I2V 14B with 4-step LoRAs), which
declares `start_picture_for`. It needs the two 14B diffusion models in
`models/wan2.2/diffusion_models`, the two LoRAs in `models/wan2.2/loras` and
`wan_2.1_vae.safetensors` in `models/wan2.2/vae`; remove that line to return to 5B.
It renders at 960x544 and 16 fps, adds the in-between frames itself and saves
1920x1080 (see "Drawing a new start picture" for its files and timings).
It runs at CFG 1, so negative prompts have no effect. Wording about moving lights
produced glowing outlines in testing; ask for steady lighting. Text-only shots and
drafts stay on 5B.
At the earlier 1280x704 size on an RTX 3090, three consecutive 2-second 14B shots
took 847 s and peaked at 24.1 GB of the 24 GB GPU memory and 83 C.

For quick drafts, `config/wan2.2_ti2v_video_fast_preview_api.json` keeps the
planned clip frame counts and frame rate but renders at 960x544 with 16 sampling
steps (one 2-second test shot took 88 s on an RTX 3090, against 197 s at full quality). This substantially reduces render cost; expect less fine detail and
upscaling softness in the final 1080p assembly. Use the standard workflow for
final-quality shots.

An image-guided fast preview workflow is also available at
`config/wan2.2_ti2v_image_guided_fast_preview_api.json`. It reads
`outputs/comfyui-input/headphones-cg-reference.png` as the starting frame and
conditions Wan2.2 on that consistent, unbranded headphone design. The reference
is a generated Blender concept model, not a reconstruction of a specific
commercial product. Review a short image-guided test before using it for a full
campaign render; image conditioning can improve design continuity but does not
guarantee motion or exact detail preservation.

The matching 1280x704, 20-step quality profile is
`config/wan2.2_ti2v_image_guided_video_api.json`. Test short clips with it before
queueing a long campaign, since the quality profile is substantially slower.

For a deterministic unbranded CGI alternative, `scripts/render_headphones_cg.py`
builds the Blender headphone concept and `scripts/render_headphones_cg_campaign.py`
animates a four-shot 30-second camera move. It renders PNG frames in Blender and
encodes them to H.264 with FFmpeg. Example from the workspace root:

```powershell
& "C:\Program Files\Blender Foundation\Blender 5.2\blender.exe" --background `
  --python scripts\render_headphones_cg_campaign.py -- `
  outputs\studio-data\output\headphones-cg.mp4 --ffmpeg `
  "C:\path\to\ffmpeg.exe"
```

The script defaults to 900 frames at 1920x1080 and 30 fps. Shorter pilot renders
can specify `--frames`, `--width` and `--height`. The CGI concept is not a
specific product reconstruction, has no audio or campaign copy, and should be
reviewed before being treated as a finished branded advertisement.

The same fixed preset can be queued in the desktop app: select **Add task**,
choose **Blender CGI headphones campaign (30s)**, then choose a render profile:
**Draft** renders at 960x540 for faster review, while **Final** renders at
1920x1080. Both retain the complete 900-frame, 30-fps, 30-second animation.
Configure Blender, FFmpeg and FFprobe under **Configure paths** first. The task
can be cancelled from the queue and stores a profile-named MP4 and `.blend`
project in the task output folder. It is only marked complete after FFprobe
checks the exact frame count, selected dimensions, 30 fps, H.264 video-only
output and FFmpeg decodes the complete file. A draft is not a full-resolution
delivery. The task is a fixed headphones preset; its description does not
customize the product, creative brief, branding or soundtrack. The campaign
timeout is configurable in **Configure paths**. Render progress reports the
current frame and encoding stage in the durable task queue; cancelling or
timing out terminates Blender and removes incomplete frame-sequence/output files.

The Wan diffusion model, VAE and FP8 text encoder live under
`models/wan2.2/{diffusion_models,vae,text_encoders}` and are excluded from Git.
ComfyUI's project input/output/temp/user folders and the Studio's runtime data
are kept under `outputs/`. The Studio's small machine-local settings file stays
in `%LOCALAPPDATA%` and points to these workspace paths. Wan2.2 is released
under Apache-2.0; verify upstream terms before redistributing model files.

For a video workflow, wrap the ComfyUI API prompt graph in a JSON object with
these mappings (replace the node IDs and input names with ones from that graph):

```json
{
  "workflow": {},
  "prompt_inputs": {
    "positive": {"node_id": "<positive-prompt-node>", "input": "<text-input>"}
  },
  "output_type": "video",
  "video_inputs": {
    "frame_count": {"node_id": "<frame-count-node>", "input": "<integer-input>"},
    "frame_rate": {"node_id": "<frame-rate-node>", "input": "<numeric-input>"}
  }
}
```

The frame-count and frame-rate mappings must target separate numeric inputs in
the API workflow. The `workflow` object must be the full exported API graph,
including an output node that saves a video file.
For ComfyUI's current `SaveVideo` node, encode its dynamic output selection in
the API prompt inputs as `"format": "mp4"` and `"format.codec": "h264"`; the
nested widget-value object from a UI workflow is not the API prompt shape.

## Current limitations and blockers

- Qwen planning requires an already-running local OpenAI-compatible endpoint
  and an installed/loaded model. Cloud endpoints and non-loopback hosts are
  rejected to keep production briefs local.
- Qwen output must match the validated scene/shot schema and is limited to 100
  shots per request; invalid or unreachable responses fail visibly without
  saving a partial plan.
- The deterministic planner does not call an LLM or infer a creative brief.
- Briefs without explicit timed-beat lines use default five-second shot
  segmentation. This is an editorial planning preference, not a verified model
  duration limit.
- Other video models still need a compatible ComfyUI API-format workflow,
  installed model files and any required custom nodes. The preflight validates
  declared prompt/frame-count/frame-rate mappings and available nodes, but does
  not inspect model licenses or guarantee hardware fit.
- The video is silent unless a soundtrack or voiceover is selected. Speech is not
  generated, there is one voiceover recording per video and separate sound effects
  are not added. Subtitles are typed or imported; they are not generated from
  speech.
- Production-quality generation still needs a real per-shot run of the
  headphones brief; the synthetic-clip and mocked tests do not establish visual
  quality, consistency between shots or prompt adherence.
- Paid remote providers, remote model catalogues, arbitrary custom-node
  installation, model comparison and workflow-library scanning are not part of
  this slice.

## Running and testing

Launch with the existing command:

```powershell
.\.venv\Scripts\python.exe -m ai_production_pipeline_studio
```

The plan and storage behavior is covered by `tests/test_director.py` and the
Director-related cases in `tests/test_storage.py`. Real ComfyUI generation is
available only when a local server, a compatible API workflow, required nodes and
usable model files are installed and verified on that machine.
