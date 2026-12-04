"""Draw Director titles, subtitles, end cards and logos onto the timeline with FFmpeg."""

from __future__ import annotations

import os
import shutil
import textwrap
from collections.abc import Sequence
from pathlib import Path

from ai_production_pipeline_studio.director import EndCard, SubtitleCue, TitleCue

_FADE_SECONDS = 0.25


def find_title_font() -> Path:
    """Return a bold font file for on-screen text."""
    windows_fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    candidates = (
        windows_fonts / "segoeuib.ttf",
        windows_fonts / "arialbd.ttf",
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
        Path("/System/Library/Fonts/Supplemental/Arial Bold.ttf"),
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(
        "No font was found for titles. Expected Segoe UI Bold or Arial Bold in the "
        "Windows Fonts folder."
    )


def _wrap(text: str, font_size: int, width: int) -> list[str]:
    """Break text into lines that fit, using an average glyph width for the font."""
    glyph_width = font_size * (0.72 if text.isupper() else 0.6)
    return textwrap.wrap(text, width=max(1, int(width * 0.88 / glyph_width))) or [text]


def build_title_filters(
    work_directory: Path,
    *,
    titles: Sequence[TitleCue],
    end_card: EndCard | None,
    width: int,
    height: int,
    total_frames: int,
    frames_per_second: float,
    input_label: str,
    output_label: str,
    logo_input: int | None = None,
    subtitles: Sequence[SubtitleCue] = (),
) -> list[str]:
    """Write the font and text files, and return the filter-graph parts that draw them.

    logo_input is the FFmpeg input index of the end card logo, supplied as a looped
    image at the timeline frame rate.

    FFmpeg must run with work_directory as its current directory. Files are referred
    to by name so that drive letters and user text never need filter-graph escaping.
    """
    shutil.copyfile(find_title_font(), work_directory / "font.ttf")
    base = min(width, height)
    fade = max(1, round(frames_per_second * _FADE_SECONDS))
    filters: list[str] = []
    text_files = 0

    def draw(line: str, size: int, baseline: int, start: int, end: int, alpha: str) -> None:
        nonlocal text_files
        name = f"text{text_files:03d}.txt"
        text_files += 1
        (work_directory / name).write_bytes(line.encode("utf-8"))
        filters.append(
            f"drawtext=fontfile=font.ttf:textfile={name}:expansion=none:"
            f"fontsize={size}:fontcolor=white:"
            f"borderw={max(1, size // 18)}:bordercolor=black@0.8:"
            f"shadowcolor=black@0.5:shadowx={max(1, size // 24)}:shadowy={max(1, size // 24)}:"
            f"x=(w-text_w)/2:y={baseline}-max_glyph_a:"
            f"alpha='{alpha}':enable='between(n,{start},{end - 1})'"
        )

    for title in titles:
        size = max(12, round(base * 0.065))
        step = round(size * 1.3)
        lines = _wrap(title.text, size, width)
        block = step * len(lines)
        top = {
            "top": round(height * 0.08),
            "center": (height - block) // 2,
            "bottom": round(height * 0.9) - block,
        }[title.position]
        alpha = f"clip(min((n-{title.start_frame})/{fade},({title.end_frame}-n)/{fade}),0,1)"
        for index, line in enumerate(lines):
            draw(line, size, top + step * index + size, title.start_frame, title.end_frame, alpha)

    def draw_subtitles() -> None:
        size = max(10, round(base * 0.045))
        step = round(size * 1.3)
        for cue in subtitles:
            lines = _wrap(cue.text, size, width)
            top = round(height * 0.94) - step * len(lines)
            for index, line in enumerate(lines):
                # Subtitles appear and disappear without fading.
                draw(line, size, top + step * index + size, cue.start_frame, cue.end_frame, "1")

    if end_card is not None:
        start = total_frames - end_card.duration_frames
        filters.append(
            f"drawbox=x=0:y=0:w=iw:h=ih:color=black@0.78:t=fill:enable='gte(n,{start})'"
        )
        headline_size = max(14, round(base * 0.09))
        subline_size = max(10, round(base * 0.045))
        rows = [(line, headline_size) for line in _wrap(end_card.headline, headline_size, width)]
        if end_card.subline:
            rows += [(line, subline_size) for line in _wrap(end_card.subline, subline_size, width)]
        slot_width, slot_height = round(width * 0.5), round(height * 0.2)
        logo_space = slot_height + round(base * 0.03) if logo_input is not None else 0
        top = (height - logo_space - sum(round(size * 1.4) for _, size in rows)) // 2
        logo_top = top
        top += logo_space
        # The card fades in and stays up through the final frame.
        alpha = f"clip((n-{start})/{fade},0,1)"
        for line, size in rows:
            draw(line, size, top + size, start, total_frames, alpha)
            top += round(size * 1.4)

        if logo_input is not None:
            draw_subtitles()  # After the dimming, so the card does not darken them.
            return [
                f"[{input_label}]{','.join(filters)}[lettered]",
                (
                    f"[{logo_input}:v:0]scale={slot_width}:{slot_height}:"
                    "force_original_aspect_ratio=decrease,format=rgba,"
                    f"fade=t=in:s={start}:n={fade}:alpha=1[logo]"
                ),
                (
                    f"[lettered][logo]overlay=x=(W-w)/2:y={logo_top}+({slot_height}-h)/2:"
                    f"enable='gte(n,{start})',format=yuv420p[{output_label}]"
                ),
            ]

    draw_subtitles()
    return [f"[{input_label}]{','.join(filters)}[{output_label}]"]
