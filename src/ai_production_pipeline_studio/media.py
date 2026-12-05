from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from collections.abc import Sequence
from itertools import pairwise
from pathlib import Path
from typing import Any, TypeGuard, cast

from ai_production_pipeline_studio.director import (
    EndCard,
    SubtitleCue,
    TitleCue,
    TransitionStyle,
)
from ai_production_pipeline_studio.titles import build_title_filters


def _as_path(value: str | Path | None) -> Path | None:
    if value is None:
        return None
    candidate = Path(value).expanduser()
    return candidate if str(candidate).strip() else None


def find_media_executable(name: str, configured: str | Path | None = None) -> Path | None:
    """Resolve a media tool executable by name or explicit path.

    An explicitly configured path is authoritative: if it does not exist the
    lookup fails instead of silently falling back to another binary on PATH.
    When no path is configured, search PATH and common install locations.
    """
    candidate = _as_path(configured)
    if candidate is not None:
        return candidate.resolve() if candidate.is_file() else None

    system_path = shutil.which(name)
    if system_path:
        return Path(system_path).resolve()

    common_dirs = [
        Path(r"C:\ffmpeg\bin"),
        Path(r"C:\Program Files\ffmpeg\bin"),
        Path(r"C:\Program Files\FFmpeg\bin"),
        Path(r"C:\Program Files (x86)\ffmpeg\bin"),
        Path(r"C:\Program Files (x86)\FFmpeg\bin"),
    ]
    for directory in common_dirs:
        executable = directory / name
        if executable.exists():
            return executable.resolve()
        for suffix in (".exe", ".bat", ".cmd"):
            candidate_path = directory / f"{name}{suffix}"
            if candidate_path.exists():
                return candidate_path.resolve()
    return None


def validate_media_tool(
    tool_name: str,
    configured_path: str | Path | None = None,
) -> dict[str, Any]:
    display_name = tool_name.upper()
    resolved = find_media_executable(tool_name, configured_path)
    status = {
        "name": tool_name,
        "display_name": display_name,
        "configured": bool(configured_path),
        "path": str(resolved) if resolved else None,
        "connected": False,
        "version": None,
        "status": "not_found",
        "error": None,
    }
    if resolved is None:
        status["error"] = (
            f"Configured {display_name} executable does not exist: {configured_path}"
            if configured_path
            else f"{display_name} was not found. Set the configured path in Settings or install the FFmpeg suite."
        )
        return status
    if not resolved.exists():
        status["error"] = f"Configured {display_name} path does not exist: {resolved}"
        return status
    if not os.access(resolved, os.X_OK) and resolved.suffix.lower() not in {".bat", ".cmd", ".ps1"}:
        status["error"] = f"Configured {display_name} path is not executable: {resolved}"
        return status

    try:
        result = subprocess.run(
            [str(resolved), "-version"],
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        status["error"] = f"{display_name} exists but could not be queried: {exc}"
        return status

    combined = (result.stdout or "") + "\n" + (result.stderr or "")
    first_line = next((line.strip() for line in combined.splitlines() if line.strip()), "").strip()
    if result.returncode != 0:
        status["error"] = f"{display_name} version probe failed: {first_line or 'exit code ' + str(result.returncode)}"
        return status
    status["connected"] = True
    status["status"] = "connected"
    status["version"] = first_line or f"{display_name} is available"
    return status


def detect_media_tools(
    ffmpeg_executable: str | Path | None = None,
    ffprobe_executable: str | Path | None = None,
) -> tuple[Path | None, Path | None]:
    ffmpeg = find_media_executable("ffmpeg", ffmpeg_executable)
    ffprobe = find_media_executable("ffprobe", ffprobe_executable)
    return ffmpeg, ffprobe


def _coerce_float(value: Any, default: float | None = None) -> float | None:
    if value is None:
        return default
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if number == float("inf") or number == float("-inf"):
        return default
    return number


def _is_audio_stream_list(value: object) -> TypeGuard[list[dict[str, Any]]]:
    return isinstance(value, list) and all(
        isinstance(stream, dict) for stream in cast(list[object], value)
    )


def _coerce_int(value: Any, default: int | None = None) -> int | None:
    if value is None:
        return default
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return number


def _frame_rate_from_stream(stream: dict[str, Any]) -> float | None:
    for key in ("r_frame_rate", "avg_frame_rate"):
        value = stream.get(key)
        if not value:
            continue
        if isinstance(value, str):
            if "/" in value:
                numerator, denominator = value.split("/", 1)
                try:
                    return float(numerator) / float(denominator)
                except ValueError:
                    continue
            try:
                return float(value)
            except ValueError:
                continue
    return None


def probe_media_file(
    media_path: str | Path,
    *,
    ffprobe_executable: str | Path | None = None,
) -> dict[str, Any]:
    media = Path(media_path).expanduser()
    if not media.is_file():
        raise FileNotFoundError(f"Media file not found: {media}")

    executable = find_media_executable("ffprobe", ffprobe_executable)
    if executable is None:
        raise FileNotFoundError(
            "FFprobe was not found. Configure ffprobe_executable or install FFmpeg/FFprobe."
        )

    command = [
        str(executable),
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(media),
    ]
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        message = (result.stderr or result.stdout).strip() or "ffprobe failed"
        raise RuntimeError(f"FFprobe could not inspect {media}: {message}")

    try:
        payload = json.loads(result.stdout or "{}")
    except json.JSONDecodeError as exc:
        raise ValueError(f"FFprobe output was not valid JSON for {media}: {exc}") from exc

    streams = payload.get("streams", [])
    video_streams = [stream for stream in streams if stream.get("codec_type") == "video"]
    audio_streams = [stream for stream in streams if stream.get("codec_type") == "audio"]
    video_stream = video_streams[0] if video_streams else {}
    audio_stream = audio_streams[0] if audio_streams else {}
    format_data = payload.get("format", {})

    duration = _coerce_float(format_data.get("duration"))
    if duration is None:
        duration = _coerce_float(video_stream.get("duration"))
    if duration is None and audio_stream:
        duration = _coerce_float(audio_stream.get("duration"))

    frame_rate = _frame_rate_from_stream(video_stream)
    if frame_rate is None:
        frame_rate = _coerce_float(video_stream.get("avg_frame_rate"))
    if frame_rate is not None and frame_rate > 0:
        frame_rate = float(frame_rate)

    width = _coerce_int(video_stream.get("width"))
    height = _coerce_int(video_stream.get("height"))
    frame_count = _coerce_int(video_stream.get("nb_frames"))
    if frame_count is None and duration is not None and frame_rate is not None and frame_rate > 0:
        frame_count = round(duration * frame_rate)

    return {
        "path": str(media.resolve()),
        "file_size": _coerce_int(format_data.get("size")),
        "duration_seconds": duration,
        "width": width,
        "height": height,
        "frame_rate": frame_rate,
        "frame_count": frame_count,
        "has_video": bool(video_streams),
        "has_audio": bool(audio_streams),
        "video_streams": video_streams,
        "audio_streams": audio_streams,
        "video_codec": video_stream.get("codec_name"),
        "audio_codec": audio_stream.get("codec_name"),
        "pixel_format": video_stream.get("pix_fmt"),
        "format": format_data,
        "streams": streams,
    }


def read_media_metadata(
    media_path: str | Path,
    *,
    ffprobe_executable: str | Path | None = None,
) -> dict[str, Any]:
    return probe_media_file(media_path, ffprobe_executable=ffprobe_executable)


def frame_index_to_timestamp(frame_index: int, frame_rate: float | None = None) -> float:
    if frame_rate is None or frame_rate <= 0:
        return float(frame_index)
    return float(frame_index) / float(frame_rate)


def extract_video_frame(
    media_path: str | Path,
    *,
    output_path: str | Path,
    frame_index: int | None = None,
    timestamp: float | None = None,
    ffmpeg_executable: str | Path | None = None,
) -> Path:
    media = Path(media_path).expanduser()
    if not media.is_file():
        raise FileNotFoundError(f"Video file not found: {media}")

    ffmpeg = find_media_executable("ffmpeg", ffmpeg_executable)
    if ffmpeg is None:
        raise FileNotFoundError(
            "FFmpeg was not found. Configure ffmpeg_executable or install FFmpeg/FFprobe."
        )

    destination = Path(output_path).expanduser()
    destination.parent.mkdir(parents=True, exist_ok=True)

    command = [str(ffmpeg), "-y", "-hide_banner", "-loglevel", "error"]
    if timestamp is not None:
        command.extend(["-ss", str(timestamp), "-i", str(media), "-frames:v", "1"])
    else:
        if frame_index is None:
            frame_index = 0
        if frame_index < 0:
            raise ValueError("Frame index must be zero or greater.")
        command.extend(["-i", str(media), "-vf", f"select=eq(n\\,{frame_index})", "-frames:v", "1"])
    command.append(str(destination))
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        message = (result.stderr or result.stdout).strip() or "ffmpeg frame extraction failed"
        raise RuntimeError(f"FFmpeg could not extract a frame from {media}: {message}")
    if not destination.exists() or destination.stat().st_size == 0:
        raise RuntimeError(f"FFmpeg frame extraction produced no output: {destination}")
    return destination


def extract_last_frame(
    media_path: str | Path,
    *,
    output_path: str | Path,
    ffmpeg_executable: str | Path | None = None,
    ffprobe_executable: str | Path | None = None,
) -> Path:
    frames = probe_media_file(media_path, ffprobe_executable=ffprobe_executable)["frame_count"]
    if not isinstance(frames, int) or frames < 1:
        raise ValueError(f"Could not count the frames of {media_path}.")
    return extract_video_frame(
        media_path,
        output_path=output_path,
        frame_index=frames - 1,
        ffmpeg_executable=ffmpeg_executable,
    )


def generate_video_thumbnail(
    media_path: str | Path,
    *,
    output_path: str | Path,
    frame_index: int = 0,
    ffmpeg_executable: str | Path | None = None,
) -> Path:
    return extract_video_frame(
        media_path,
        output_path=output_path,
        frame_index=frame_index,
        ffmpeg_executable=ffmpeg_executable,
    )


_SAMPLE_WIDTH, _SAMPLE_HEIGHT = 160, 90


def inspect_clip_picture(
    path: str | Path,
    *,
    ffmpeg_executable: str | Path | None = None,
    timeout_seconds: float = 120.0,
) -> list[str]:
    """Return warnings for clearly broken pictures, measured on every eighth frame.

    Only blank, near-white, near-black and motionless clips are detected. Blur and
    wrong subject matter are not, so an empty result does not mean a shot is good.
    Darkness alone is not flagged because good low-key shots are mostly dark.
    """
    ffmpeg = find_media_executable("ffmpeg", ffmpeg_executable)
    if ffmpeg is None:
        raise RuntimeError("FFmpeg was not found; the clip picture could not be checked.")
    completed = subprocess.run(
        [
            str(ffmpeg), "-v", "error", "-i", str(path), "-an",
            "-vf", f"select='not(mod(n,8))',scale={_SAMPLE_WIDTH}:{_SAMPLE_HEIGHT},format=gray",
            "-fps_mode", "vfr", "-f", "rawvideo", "-",
        ],
        capture_output=True,
        check=False,
        timeout=timeout_seconds,
    )
    size = _SAMPLE_WIDTH * _SAMPLE_HEIGHT
    data = completed.stdout
    if completed.returncode != 0 or len(data) < size:
        detail = completed.stderr.decode(errors="replace").strip()
        raise RuntimeError(f"Could not sample frames from {path}: {detail[-1000:]}")
    frames = [data[start : start + size] for start in range(0, len(data) - size + 1, size)]
    ordered = sorted(b"".join(frames))
    low, median, high = (ordered[int((len(ordered) - 1) * q)] for q in (0.02, 0.5, 0.98))

    warnings = []
    if high < 20:
        warnings.append("nearly black")
    elif low >= 200 and high - low <= 40:
        warnings.append("nearly blank white")
    elif median >= 230:
        warnings.append("mostly near-white")
    if len(frames) > 1:
        change = max(
            sum(abs(a - b) for a, b in zip(first, second)) / size
            for first, second in pairwise(frames)
        )
        if change < 0.02:
            warnings.append("no visible motion")
    return warnings


def build_ffmpeg_export_command(
    *,
    output_path: str | Path,
    frame_pattern: str,
    frame_rate: float = 24.0,
    codec: str = "libx264",
    pixel_format: str = "yuv420p",
    ffmpeg_executable: str | Path | None = None,
) -> list[str]:
    if ffmpeg_executable is not None:
        ffmpeg = Path(ffmpeg_executable).expanduser()
        if not ffmpeg.name:
            raise FileNotFoundError(
                "FFmpeg was not found. Configure ffmpeg_executable or install FFmpeg/FFprobe."
            )
    else:
        ffmpeg = find_media_executable("ffmpeg", ffmpeg_executable)
        if ffmpeg is None:
            raise FileNotFoundError(
                "FFmpeg was not found. Configure ffmpeg_executable or install FFmpeg/FFprobe."
            )
    destination_value = str(output_path) if isinstance(output_path, str) else str(Path(output_path).expanduser())
    destination = Path(output_path).expanduser()
    destination.parent.mkdir(parents=True, exist_ok=True)
    command = [
        str(ffmpeg),
        "-y",
        "-framerate",
        str(max(frame_rate, 1.0)),
        "-i",
        str(frame_pattern),
        "-c:v",
        codec,
        "-pix_fmt",
        pixel_format,
        "-movflags",
        "+faststart",
        destination_value,
    ]
    return command


def export_video_from_frames(
    frame_files: list[str | Path],
    *,
    output_path: str | Path,
    frame_rate: float = 24.0,
    codec: str = "libx264",
    pixel_format: str = "yuv420p",
    ffmpeg_executable: str | Path | None = None,
) -> dict[str, Any]:
    if not frame_files:
        raise ValueError("At least one frame is required to export a video.")

    ffmpeg = find_media_executable("ffmpeg", ffmpeg_executable)
    if ffmpeg is None:
        raise FileNotFoundError(
            "FFmpeg was not found. Configure ffmpeg_executable or install FFmpeg/FFprobe."
        )

    destination = Path(output_path).expanduser()
    destination.parent.mkdir(parents=True, exist_ok=True)
    prefix = destination.parent / f".{destination.stem}.frames"
    prefix.mkdir(parents=True, exist_ok=True)
    for index, source in enumerate(frame_files):
        frame_source = Path(source).expanduser()
        if not frame_source.exists():
            raise FileNotFoundError(f"Frame file does not exist: {frame_source}")
        copied = prefix / f"frame_{index:04d}{frame_source.suffix.lower() or '.png'}"
        if copied != frame_source:
            shutil.copy2(frame_source, copied)

    pattern = str(prefix / "frame_%04d.png")
    command = build_ffmpeg_export_command(
        output_path=destination,
        frame_pattern=pattern,
        frame_rate=frame_rate,
        codec=codec,
        pixel_format=pixel_format,
        ffmpeg_executable=ffmpeg,
    )
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        message = (result.stderr or result.stdout).strip() or "ffmpeg export failed"
        raise RuntimeError(f"FFmpeg could not export video to {destination}: {message}")
    if not destination.exists() or destination.stat().st_size == 0:
        raise RuntimeError(f"FFmpeg export produced no output: {destination}")
    return {"output_path": str(destination.resolve()), "frame_rate": float(frame_rate), "frame_count": len(frame_files)}


def normalize_video_clip(
    media_path: str | Path,
    *,
    expected_frame_count: int,
    frame_rate_numerator: int,
    frame_rate_denominator: int,
    source_frame_rate: float | None = None,
    expected_source_frame_count: int | None = None,
    max_surplus_frames: int = 0,
    interpolate: bool = False,
    ffmpeg_executable: str | Path | None = None,
    ffprobe_executable: str | Path | None = None,
    cancel_event: threading.Event | None = None,
    timeout_seconds: float = 1800,
) -> dict[str, Any]:
    if min(expected_frame_count, frame_rate_numerator, frame_rate_denominator) <= 0:
        raise ValueError("Video frame count and frame rate must be positive.")
    if (source_frame_rate is None) != (expected_source_frame_count is None):
        raise ValueError(
            "Source frame rate and expected source frame count must be provided together."
        )
    if source_frame_rate is not None and (
        isinstance(source_frame_rate, bool)
        or not math.isfinite(source_frame_rate)
        or source_frame_rate <= 0
    ):
        raise ValueError("Source frame rate must be positive and finite.")
    if expected_source_frame_count is not None and expected_source_frame_count <= 0:
        raise ValueError("Expected source frame count must be positive.")
    if timeout_seconds <= 0:
        raise ValueError("Video normalization timeout must be greater than zero.")
    if cancel_event is not None and cancel_event.is_set():
        raise RuntimeError("Video normalization was cancelled before it started.")

    source = Path(media_path).expanduser().resolve()
    metadata = probe_media_file(source, ffprobe_executable=ffprobe_executable)
    if metadata["has_video"] is not True:
        raise ValueError(f"Generated clip has no video stream: {source}")
    actual_frames = metadata["frame_count"]
    if isinstance(actual_frames, bool) or not isinstance(actual_frames, int):
        raise TypeError(f"Generated clip has no measurable frame count: {source}")

    fps = frame_rate_numerator / frame_rate_denominator
    actual_fps = metadata["frame_rate"]
    source_fps = source_frame_rate if source_frame_rate is not None else fps
    source_count = (
        expected_source_frame_count
        if expected_source_frame_count is not None
        else expected_frame_count
    )
    if actual_fps is None or abs(actual_fps - source_fps) > 0.02:
        raise ValueError(
            f"Generated clip has frame rate {actual_fps}; expected {source_fps:g} fps."
        )
    if (
        actual_frames == expected_frame_count
        and source_count == expected_frame_count
        and abs(source_fps - fps) <= 0.02
    ):
        return metadata
    missing_frames = source_count - actual_frames
    if not -max_surplus_frames <= missing_frames <= 3:
        raise ValueError(
            f"Generated clip has {actual_frames} frames; expected {source_count}. "
            "Only a shortfall of up to three latent-decoding frames can be padded."
        )
    target_duration = expected_frame_count / fps
    source_duration = source_count / source_fps
    if abs(source_duration - target_duration) > 1 / source_fps:
        raise ValueError(
            "Generated clip duration cannot be conformed to the planned timeline duration: "
            f"{source_duration:.6f}s source versus {target_duration:.6f}s target."
        )

    ffmpeg = find_media_executable("ffmpeg", ffmpeg_executable)
    if ffmpeg is None:
        raise FileNotFoundError(
            "FFmpeg was not found. Configure ffmpeg_executable or install FFmpeg."
        )
    destination = source.with_name(f"{source.stem}.validated.mp4")
    if destination.exists():
        raise FileExistsError(f"Refusing to overwrite an existing normalized clip: {destination}")
    temporary_output = destination.with_name(
        f".{destination.stem}.{uuid.uuid4().hex}.tmp{destination.suffix}"
    )
    fps_text = f"{frame_rate_numerator}/{frame_rate_denominator}"
    rate_filter = (
        f"minterpolate=fps={fps_text}:mi_mode=mci:mc_mode=aobmc:me_mode=bidir:vsbmc=1"
        if interpolate and source_fps < fps
        else f"fps=fps={fps_text}:round=near"
    )
    filter_graph = (
        f"tpad=stop_mode=clone:stop={max(missing_frames, 0)},"
        f"{rate_filter},"
        f"tpad=stop_mode=clone:stop={expected_frame_count},"
        f"trim=end_frame={expected_frame_count},setpts=PTS-STARTPTS"
    )
    command = [
        str(ffmpeg),
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(source),
        "-map",
        "0:v:0",
        "-vf",
        filter_graph,
        "-an",
        "-frames:v",
        str(expected_frame_count),
        "-r",
        fps_text,
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
        str(temporary_output),
    ]
    process = subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    deadline = time.monotonic() + timeout_seconds
    try:
        while True:
            if cancel_event is not None and cancel_event.is_set():
                process.terminate()
                try:
                    _, stderr = process.communicate(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    _, stderr = process.communicate()
                raise RuntimeError(f"Video normalization was cancelled. {stderr.strip()[-2000:]}")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                process.kill()
                _, stderr = process.communicate()
                raise TimeoutError(
                    f"Video normalization exceeded {timeout_seconds:g} seconds. "
                    f"{stderr.strip()[-2000:]}"
                )
            try:
                _, stderr = process.communicate(timeout=min(0.25, remaining))
                break
            except subprocess.TimeoutExpired:
                continue
        if process.returncode != 0:
            raise RuntimeError(
                f"FFmpeg could not normalize the generated clip: {stderr.strip()[-4000:]}"
            )
        if not temporary_output.is_file() or temporary_output.stat().st_size == 0:
            raise RuntimeError("FFmpeg completed without producing a non-empty normalized clip.")
        normalized = probe_media_file(
            temporary_output,
            ffprobe_executable=ffprobe_executable,
        )
        if (
            normalized["has_video"] is not True
            or normalized["frame_count"] != expected_frame_count
            or normalized["frame_rate"] is None
            or abs(normalized["frame_rate"] - fps) > 0.02
            or normalized["video_codec"] != "h264"
            or normalized["has_audio"] is True
        ):
            raise ValueError(
                "Normalized clip failed validation: expected "
                f"{expected_frame_count} H.264 frames at {fps:g} fps without audio; got "
                f"{normalized['frame_count']} frames at {normalized['frame_rate']} fps "
                f"(codec={normalized['video_codec']}, audio={normalized['has_audio']})."
            )
        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError("Video normalization was cancelled during output verification.")
        os.replace(temporary_output, destination)
        normalized["path"] = str(destination)
        return normalized
    finally:
        if temporary_output.exists():
            temporary_output.unlink()


_LONGEST_INLINE_GRAPH = 20_000


def check_voiceover(
    path: str | Path,
    *,
    available_seconds: float,
    ffprobe_executable: str | Path | None = None,
) -> None:
    """Reject a recording that has no sound or would be cut off by the end of the video."""
    metadata = probe_media_file(path, ffprobe_executable=ffprobe_executable)
    if metadata["has_audio"] is not True:
        raise ValueError(f"Voiceover file has no audio stream: {path}")
    length = metadata.get("duration_seconds")
    if length is None:
        raise ValueError(f"The length of the voiceover could not be read: {path}")
    # Compressed formats report a few hundredths of a second of padding.
    if length > available_seconds + 0.1:
        raise ValueError(
            f"The voiceover is {length:.1f} s long but only {available_seconds:.1f} s "
            "of video remain after its start."
        )


def _audio_filters(
    *,
    music_input: int | None,
    voice_input: int | None,
    duration_seconds: float,
    voice_delay_seconds: float,
) -> list[str]:
    """Filter-graph parts that produce [outa] from the soundtrack and the voiceover."""
    parts: list[str] = []
    stereo = "aresample=48000,aformat=channel_layouts=stereo"
    if music_input is not None:
        fade_duration = min(2.0, duration_seconds)
        fade_start = duration_seconds - fade_duration
        shaping = f",{stereo}[music]" if voice_input is not None else "[outa]"
        parts.append(
            f"[{music_input}:a:0]atrim=duration={duration_seconds:.9f},"
            "asetpts=PTS-STARTPTS,"
            f"afade=t=out:st={fade_start:.9f}:d={fade_duration:.9f}{shaping}"
        )
    if voice_input is None:
        return parts
    label = "outa" if music_input is None else "voice"
    parts.append(
        f"[{voice_input}:a:0]asetpts=PTS-STARTPTS,{stereo},"
        f"adelay={round(voice_delay_seconds * 1000)}:all=1,apad,"
        f"atrim=duration={duration_seconds:.9f}[{label}]"
    )
    if music_input is not None:
        # The voice drives a compressor on the music, which recovers during pauses.
        parts.extend(
            [
                "[voice]asplit=2[key][speech]",
                (
                    "[music][key]sidechaincompress=threshold=0.02:ratio=10:"
                    "attack=20:release=500[ducked]"
                ),
                (
                    "[ducked][speech]amix=inputs=2:duration=first:normalize=0,"
                    "alimiter=limit=0.95:level=disabled[outa]"
                ),
            ]
        )
    return parts


def _transition_filters(
    style: TransitionStyle, length: int, frame_count: int, index: int, clip_count: int
) -> str:
    """Per-clip filters that prepare one normalized clip for the chosen transition."""
    first, last = index == 0, index == clip_count - 1
    if style == "crossfade" and not last:
        # The overlap comes from holding the last frame, so no later shot moves.
        return f",tpad=stop_mode=clone:stop={length}"
    if style == "fade_black":
        fade_out = length // 2
        parts = "" if first else f",fade=t=in:s=0:n={length - fade_out}"
        if not last:
            parts += f",fade=t=out:s={frame_count - fade_out}:n={fade_out}"
        return parts
    return ""


def _crossfade_filters(
    frame_counts: list[int], length: int, fps: float, output_label: str
) -> list[str]:
    """Dissolve into each clip over its first frames while keeping the timeline length."""
    parts = []
    current = "clip0"
    start = 0
    for index in range(1, len(frame_counts)):
        start += frame_counts[index - 1]
        label = output_label if index == len(frame_counts) - 1 else f"mix{index}"
        parts.append(
            f"[{current}][clip{index}]xfade=transition=fade:"
            f"duration={length / fps:.9f}:offset={start / fps:.9f}[{label}]"
        )
        current = label
    return parts


def assemble_video_clips(
    clips: Sequence[tuple[str | Path, int]],
    *,
    output_path: str | Path,
    width: int,
    height: int,
    frame_rate_numerator: int,
    frame_rate_denominator: int,
    total_frames: int,
    ffmpeg_executable: str | Path | None = None,
    ffprobe_executable: str | Path | None = None,
    soundtrack_path: str | Path | None = None,
    titles: Sequence[TitleCue] = (),
    end_card: EndCard | None = None,
    transition: TransitionStyle = "cut",
    transition_frames: int = 0,
    fade_in_and_out: bool = False,
    subtitles: Sequence[SubtitleCue] = (),
    voiceover_path: str | Path | None = None,
    voiceover_start_frame: int = 0,
    cancel_event: threading.Event | None = None,
    timeout_seconds: float = 1800,
) -> dict[str, Any]:
    if not clips:
        raise ValueError("At least one video clip is required for assembly.")
    if min(width, height, frame_rate_numerator, frame_rate_denominator, total_frames) <= 0:
        raise ValueError("Video dimensions, frame rate and frame count must be positive.")
    if sum(frame_count for _, frame_count in clips) != total_frames:
        raise ValueError("Clip frame counts must sum to the exact target timeline length.")
    if timeout_seconds <= 0:
        raise ValueError("Assembly timeout must be greater than zero.")
    if (transition != "cut" or fade_in_and_out) and transition_frames < 2:
        raise ValueError("Transitions and fades must last at least two frames.")
    if transition != "cut" and transition_frames > min(count for _, count in clips):
        raise ValueError("The transition is longer than the shortest clip.")
    if fade_in_and_out and transition_frames * 2 > total_frames:
        raise ValueError("The opening and closing fades are longer than the video.")
    if cancel_event is not None and cancel_event.is_set():
        raise RuntimeError("Video assembly was cancelled before it started.")

    ffmpeg = find_media_executable("ffmpeg", ffmpeg_executable)
    if ffmpeg is None:
        raise FileNotFoundError(
            "FFmpeg was not found. Configure ffmpeg_executable or install FFmpeg."
        )
    fps = frame_rate_numerator / frame_rate_denominator
    for clip_path, expected_frames in clips:
        if expected_frames <= 0:
            raise ValueError("Every timeline clip must contain at least one frame.")
        metadata = probe_media_file(clip_path, ffprobe_executable=ffprobe_executable)
        if metadata["has_video"] is not True:
            raise ValueError(f"Timeline input has no video stream: {clip_path}")
        if metadata["frame_count"] != expected_frames:
            raise ValueError(
                f"Timeline input {clip_path} has {metadata['frame_count']} frames; "
                f"expected {expected_frames}."
            )
        actual_fps = metadata["frame_rate"]
        if actual_fps is None or abs(actual_fps - fps) > 0.02:
            raise ValueError(
                f"Timeline input {clip_path} has frame rate {actual_fps}; expected {fps:g} fps."
            )
    soundtrack = Path(soundtrack_path).expanduser().resolve() if soundtrack_path else None
    if soundtrack is not None:
        soundtrack_metadata = probe_media_file(
            soundtrack,
            ffprobe_executable=ffprobe_executable,
        )
        if soundtrack_metadata["has_audio"] is not True:
            raise ValueError(f"Soundtrack input has no audio stream: {soundtrack}")
    voiceover = Path(voiceover_path).expanduser().resolve() if voiceover_path else None
    if voiceover is not None:
        if not 0 <= voiceover_start_frame < total_frames:
            raise ValueError("The voiceover must start before the video ends.")
        check_voiceover(
            voiceover,
            available_seconds=(total_frames - voiceover_start_frame) / fps,
            ffprobe_executable=ffprobe_executable,
        )
    has_audio = soundtrack is not None or voiceover is not None

    logo: Path | None = None
    if end_card is not None and end_card.logo_path:
        logo = Path(end_card.logo_path).expanduser().resolve()
        if not logo.is_file():
            raise FileNotFoundError(f"End card logo not found: {logo}")
    destination = Path(output_path).expanduser().resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        raise FileExistsError(f"Refusing to overwrite an existing final video: {destination}")
    temporary_output = destination.with_name(
        f".{destination.stem}.{uuid.uuid4().hex}.tmp{destination.suffix or '.mp4'}"
    )
    fps_text = f"{frame_rate_numerator}/{frame_rate_denominator}"
    command = [str(ffmpeg), "-y", "-hide_banner", "-loglevel", "error"]
    for clip_path, _ in clips:
        command.extend(["-i", str(Path(clip_path).expanduser().resolve())])
    if soundtrack is not None:
        command.extend(["-stream_loop", "-1", "-i", str(soundtrack)])
    if voiceover is not None:
        command.extend(["-i", str(voiceover)])
    logo_input: int | None = None
    if logo is not None:
        logo_input = len(clips) + (soundtrack is not None) + (voiceover is not None)
        command.extend(
            ["-loop", "1", "-framerate", fps_text, "-t", f"{total_frames / fps:.9f}",
             "-i", str(logo)]
        )
    filter_parts: list[str] = []
    labels: list[str] = []
    for index, (_, frame_count) in enumerate(clips):
        label = f"clip{index}"
        filter_parts.append(
            f"[{index}:v:0]trim=end_frame={frame_count},setpts=PTS-STARTPTS,"
            f"fps=fps={fps_text}:round=near,trim=end_frame={frame_count},"
            f"setpts=PTS-STARTPTS,scale={width}:{height}:"
            "force_original_aspect_ratio=decrease,"
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p"
            + _transition_filters(
                transition, transition_frames, frame_count, index, len(clips)
            )
            + f"[{label}]"
        )
        labels.append(f"[{label}]")
    has_text = bool(titles) or bool(subtitles) or end_card is not None
    joined = "joined" if has_text or fade_in_and_out else "outv"
    if transition == "crossfade" and len(clips) > 1:
        filter_parts.extend(
            _crossfade_filters([count for _, count in clips], transition_frames, fps, joined)
        )
    else:
        filter_parts.append(f"{''.join(labels)}concat=n={len(clips)}:v=1:a=0[{joined}]")
    text_output = "texted" if fade_in_and_out else "outv"
    text_directory: tempfile.TemporaryDirectory[str] | None = None
    if has_text:
        text_directory = tempfile.TemporaryDirectory(prefix=".titles-", dir=destination.parent)
        try:
            text_filters = build_title_filters(
                Path(text_directory.name),
                titles=titles,
                end_card=end_card,
                width=width,
                height=height,
                total_frames=total_frames,
                frames_per_second=fps,
                input_label=joined,
                output_label=text_output,
                logo_input=logo_input,
                subtitles=subtitles,
            )
        except BaseException:
            text_directory.cleanup()
            raise
        filter_parts.extend(text_filters)
    if fade_in_and_out:
        # Applied last so that titles and the end card fade with the picture. The
        # closing fade is one frame shorter so that the final frame is fully black.
        filter_parts.append(
            f"[{text_output if has_text else joined}]"
            f"fade=t=in:s=0:n={transition_frames},"
            f"fade=t=out:s={total_frames - transition_frames}:n={transition_frames - 1}[outv]"
        )
    command.extend(["-filter_complex", ";".join(filter_parts), "-map", "[outv]"])
    if not has_audio:
        command.append("-an")
    else:
        filter_parts.extend(
            _audio_filters(
                music_input=len(clips) if soundtrack is not None else None,
                voice_input=(
                    len(clips) + (soundtrack is not None) if voiceover is not None else None
                ),
                duration_seconds=total_frames / fps,
                voice_delay_seconds=voiceover_start_frame / fps,
            )
        )
        command[command.index("-filter_complex") + 1] = ";".join(filter_parts)
        command.extend(["-map", "[outa]", "-c:a", "aac", "-b:a", "192k"])
    command.extend(
        [
            "-frames:v",
            str(total_frames),
            "-r",
            fps_text,
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            str(temporary_output),
        ]
    )
    graph_index = command.index("-filter_complex") + 1
    if text_directory and len(command[graph_index]) > _LONGEST_INLINE_GRAPH:
        # Many subtitles exceed the Windows command-line limit, so pass the graph as a
        # file. The "-/option" form needs FFmpeg 7 or newer.
        graph_file = Path(text_directory.name) / "graph.txt"
        graph_file.write_text(command[graph_index], encoding="utf-8")
        command[graph_index - 1 : graph_index + 1] = ["-/filter_complex", graph_file.name]
    try:
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            cwd=text_directory.name if text_directory else None,
        )
    except OSError:
        if text_directory:
            text_directory.cleanup()
        raise
    deadline = time.monotonic() + timeout_seconds
    try:
        while True:
            if cancel_event is not None and cancel_event.is_set():
                process.terminate()
                try:
                    _, stderr = process.communicate(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    _, stderr = process.communicate()
                raise RuntimeError(f"Video assembly was cancelled. {stderr.strip()[-2000:]}")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                process.kill()
                _, stderr = process.communicate()
                raise TimeoutError(
                    f"Video assembly exceeded {timeout_seconds:g} seconds. "
                    f"{stderr.strip()[-2000:]}"
                )
            try:
                _, stderr = process.communicate(timeout=min(0.25, remaining))
                break
            except subprocess.TimeoutExpired:
                continue
        if process.returncode != 0:
            raise RuntimeError(
                f"FFmpeg could not assemble the timeline: {stderr.strip()[-4000:]}"
            )
        if not temporary_output.is_file() or temporary_output.stat().st_size == 0:
            raise RuntimeError("FFmpeg completed without producing a non-empty video.")
        result_metadata = validate_exported_video(
            temporary_output,
            ffprobe_executable=ffprobe_executable,
        )
        expected_width, expected_height = width, height
        audio_streams = result_metadata.get("audio_streams")
        audio_duration = None
        audio_stream_count = 0
        if _is_audio_stream_list(audio_streams):
            audio_stream_count = len(audio_streams)
            if has_audio and audio_stream_count == 1:
                audio_duration = _coerce_float(audio_streams[0].get("duration"))
        if (
            result_metadata["frame_count"] != total_frames
            or result_metadata["width"] != expected_width
            or result_metadata["height"] != expected_height
            or result_metadata["frame_rate"] is None
            or abs(result_metadata["frame_rate"] - fps) > 0.02
            or result_metadata["video_codec"] != "h264"
            or result_metadata["has_audio"] is not has_audio
            or (
                has_audio
                and result_metadata.get("audio_codec") != "aac"
            )
            or (
                has_audio
                and audio_stream_count != 1
            )
            or (
                has_audio
                and (
                    audio_duration is None
                    or abs(audio_duration - total_frames / fps) > 0.1
                )
            )
        ):
            raise ValueError(
                "FFmpeg output failed delivery validation: expected "
                f"{total_frames} H.264 frames at {fps:g} fps and {width}x{height} with "
                f"{'AAC audio' if has_audio else 'no audio'}; got "
                f"{result_metadata['frame_count']} frames at {result_metadata['frame_rate']} "
                f"fps and {result_metadata['width']}x{result_metadata['height']} "
                f"(video codec={result_metadata['video_codec']}, "
                f"audio={result_metadata['has_audio']}, "
                f"audio codec={result_metadata.get('audio_codec')}, "
                f"audio duration={audio_duration})."
            )
        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError("Video assembly was cancelled during output verification.")
        try:
            decode_result = subprocess.run(
                [
                    str(ffmpeg),
                    "-v",
                    "error",
                    "-i",
                    str(temporary_output),
                    "-f",
                    "null",
                    "-",
                ],
                capture_output=True,
                text=True,
                check=False,
                timeout=timeout_seconds,
            )
        except subprocess.TimeoutExpired as exc:
            raise TimeoutError(
                f"FFmpeg could not decode the assembled video within {timeout_seconds:g} seconds."
            ) from exc
        if decode_result.returncode != 0:
            raise RuntimeError(
                "FFmpeg could not fully decode the assembled video: "
                f"{decode_result.stderr.strip()[-4000:]}"
            )
        os.replace(temporary_output, destination)
        result_metadata["path"] = str(destination)
        return result_metadata
    finally:
        if temporary_output.exists():
            temporary_output.unlink()
        if text_directory:
            text_directory.cleanup()


def validate_exported_video(
    media_path: str | Path,
    *,
    ffprobe_executable: str | Path | None = None,
) -> dict[str, Any]:
    metadata = probe_media_file(media_path, ffprobe_executable=ffprobe_executable)
    if not metadata.get("has_video"):
        raise ValueError(f"Exported media is missing a video stream: {media_path}")
    size = metadata.get("file_size")
    if size is None or size <= 0:
        raise ValueError(f"Exported media file is empty or unreadable: {media_path}")
    return metadata


def read_media_metadata_by_path(
    media_path: str | Path,
    *,
    ffprobe_executable: str | Path | None = None,
) -> dict[str, Any]:
    return read_media_metadata(media_path, ffprobe_executable=ffprobe_executable)
