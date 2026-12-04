"""Read and write Director subtitle cues as editor lines and SubRip (.srt) files."""

from __future__ import annotations

import re
from collections.abc import Sequence
from fractions import Fraction

from ai_production_pipeline_studio.director import SubtitleCue, format_seconds

# Unlike timed beats, a leading dash is kept because it marks a change of speaker.
_LINE_PATTERN = re.compile(
    r"^(?P<text>.+?)\s*\(\s*(?P<start>\d+(?:\.\d+)?)\s*(?:-|–|—|to)\s*"
    r"(?P<end>\d+(?:\.\d+)?)\s*(?:s|sec(?:onds?)?)\s*\)\s*$",
    re.IGNORECASE,
)
_SRT_TIME = r"(\d+):([0-5]\d):([0-5]\d)[,.](\d{1,3})"
_SRT_RANGE = re.compile(rf"^\s*{_SRT_TIME}\s*-->\s*{_SRT_TIME}")
_SRT_MARKUP = re.compile(r"</?(?:b|i|u|font)\b[^>]*>|\{\\[^}]*\}", re.IGNORECASE)


def _cue(text: str, start_seconds: Fraction, end_seconds: Fraction, rate: Fraction) -> SubtitleCue:
    if end_seconds <= start_seconds:
        raise ValueError(f"Subtitle {text!r} must end after it starts.")
    start = round(start_seconds * rate)
    # A very short cue still has to be visible for one frame.
    return SubtitleCue(text=text, start_frame=start, end_frame=max(start + 1, round(end_seconds * rate)))


def parse_subtitle_lines(lines: str, frame_rate: Fraction) -> list[SubtitleCue]:
    """Parse one subtitle per line, such as "Quiet, all day. (3-5.5s)"."""
    cues = []
    for raw_line in lines.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        match = _LINE_PATTERN.match(line)
        if match is None:
            raise ValueError(
                f"Subtitle line {line!r} needs a time range at the end, such as (0-3s)."
            )
        cues.append(
            _cue(match["text"], Fraction(match["start"]), Fraction(match["end"]), frame_rate)
        )
    return cues


def format_subtitle_lines(cues: Sequence[SubtitleCue], frame_rate: Fraction) -> str:
    """Write cues back in the form parse_subtitle_lines accepts."""
    return "\n".join(
        f"{cue.text} ({format_seconds(cue.start_frame, frame_rate)}-"
        f"{format_seconds(cue.end_frame, frame_rate)}s)"
        for cue in cues
    )


def parse_srt(content: str, frame_rate: Fraction) -> list[SubtitleCue]:
    """Parse SubRip text. Line breaks inside a cue become spaces and styling is removed."""
    cues = []
    blocks = re.split(r"\n[ \t]*\n", content.lstrip("\ufeff").replace("\r\n", "\n"))
    for block in blocks:
        lines = block.strip().split("\n")
        timing = next((i for i, line in enumerate(lines[:2]) if _SRT_RANGE.match(line)), None)
        if timing is None:
            if block.strip():
                raise ValueError(f"Not a SubRip subtitle block: {lines[0][:60]!r}")
            continue
        numbers = _SRT_RANGE.match(lines[timing]).groups()
        start, end = (
            Fraction(int(h) * 3600 + int(m) * 60 + int(s)) + Fraction(int(ms.ljust(3, "0")), 1000)
            for h, m, s, ms in (numbers[:4], numbers[4:])
        )
        text = " ".join(_SRT_MARKUP.sub("", " ".join(lines[timing + 1 :])).split())
        if text:
            cues.append(_cue(text, start, end, frame_rate))
    if not cues:
        raise ValueError("The file contains no subtitles.")
    return cues


def _srt_time(frame: int, frame_rate: Fraction) -> str:
    milliseconds = round(frame * 1000 / frame_rate)
    seconds, milliseconds = divmod(milliseconds, 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{milliseconds:03d}"


def format_srt(cues: Sequence[SubtitleCue], frame_rate: Fraction) -> str:
    return "".join(
        f"{number}\n{_srt_time(cue.start_frame, frame_rate)} --> "
        f"{_srt_time(cue.end_frame, frame_rate)}\n{cue.text}\n\n"
        for number, cue in enumerate(sorted(cues, key=lambda item: item.start_frame), start=1)
    )
