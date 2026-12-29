"""Writes the synthetic rasters of ``fixtures/ocr/``: invented lines, printed with DejaVu Sans,
which has the Nordic letters that the font of Pillow lacks. Run it from the repository's root:

    uv run python -m tests.extraction.make_ocr_pages /usr/share/fonts/truetype/dejavu/DejaVuSans.ttf

The files are committed, so that no test needs a font of the machine it runs on.
"""

from __future__ import annotations

import sys

from PIL import Image, ImageDraw, ImageFont

from tests.extraction.ocr_inputs import LANGUAGES, PAGES

SIZE = (1400, 320)
POINTS = 34


def main(font_file: str) -> None:
    font = ImageFont.truetype(font_file, POINTS)
    PAGES.mkdir(parents=True, exist_ok=True)
    for language, (lines, _) in LANGUAGES.items():
        image = Image.new("L", SIZE, 255)
        ImageDraw.Draw(image).multiline_text((60, 70), lines, font=font, fill=0, spacing=40)
        image.point(lambda value: 255 if value > 140 else 0).convert("1").save(
            PAGES / f"{language}.png", optimize=True
        )


if __name__ == "__main__":
    main(sys.argv[1])
