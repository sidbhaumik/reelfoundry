"""Caption images: drawn with Pillow, overlaid by FFmpeg.

Many FFmpeg builds (including Homebrew's) have neither `subtitles` (libass) nor `drawtext`
(freetype), so captions are rendered as transparent PNGs, one per caption, full frame width.
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

FALLBACK_FONTS = [
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",  # macOS
    "/System/Library/Fonts/Helvetica.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",  # Debian / Ubuntu
    "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf",  # Fedora
    "C:/Windows/Fonts/arialbd.ttf",
]


def load_font(path: str, size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for candidate in ([path] if path else []) + FALLBACK_FONTS:
        if candidate and Path(candidate).exists():
            return ImageFont.truetype(candidate, size)
    return ImageFont.load_default(size=size)  # Pillow's built-in font (always available)


def wrap(text: str, font, max_width: int, draw: ImageDraw.ImageDraw) -> list[str]:
    lines, cur = [], ""
    for word in text.split():
        trial = f"{cur} {word}".strip()
        if cur and draw.textlength(trial, font=font) > max_width:
            lines.append(cur)
            cur = word
        else:
            cur = trial
    return lines + ([cur] if cur else [])


def caption_png(text: str, out: Path, width: int, font_path: str = "", size: int = 64) -> Path:
    """White bold text with a dark outline on a transparent strip as wide as the frame."""
    font = load_font(font_path, size)
    stroke = max(2, size // 12)
    probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    margin = width // 12
    lines = wrap(text, font, width - 2 * margin, probe)
    line_h = int(size * 1.25)
    height = line_h * len(lines) + 2 * stroke + size // 4
    img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    for i, line in enumerate(lines):
        w = d.textlength(line, font=font)
        d.text(
            ((width - w) / 2, stroke + i * line_h),
            line,
            font=font,
            fill=(255, 255, 255, 255),
            stroke_width=stroke,
            stroke_fill=(0, 0, 0, 230),
        )
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(out)
    return out
