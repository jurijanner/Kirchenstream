"""Hinweistafeln: große, kontrastreiche Textbilder für den Fernseher.

Die Tafeln werden beim Programmstart einmal als PNG gerendert (im RAM-Verzeichnis
/run/kirchenstream) und dann von mpv angezeigt. Klappt das Rendern nicht (z. B.
weil Pillow oder die Schrift fehlt), zeigt mpv den Text als Bildschirmeinblendung.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from .config import DEFAULT_TEXTS, ScreenConfig

log = logging.getLogger(__name__)

KINDS = tuple(DEFAULT_TEXTS)


@dataclass(frozen=True)
class Screen:
    kind: str
    title: str
    subtitle: str
    path: Path | None  # None = kein Bild, Text-Einblendung verwenden

    @property
    def text(self) -> str:
        return f"{self.title}\n\n{self.subtitle}" if self.subtitle else self.title


def _wrap(draw, text: str, font, max_width: int) -> list[str]:
    """Bricht Text in Zeilen um, die höchstens max_width Pixel breit sind."""
    lines: list[str] = []
    current = ""
    for word in text.split():
        candidate = f"{current} {word}".strip()
        if draw.textlength(candidate, font=font) <= max_width or not current:
            current = candidate
        else:
            lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines


def render(cfg: ScreenConfig, title: str, subtitle: str, path: Path) -> Path:
    """Zeichnet eine Tafel und speichert sie als PNG."""
    from PIL import Image, ImageDraw, ImageFont  # erst hier, damit Tests ohne Pillow laufen

    img = Image.new("RGB", (cfg.width, cfg.height), cfg.background)
    draw = ImageDraw.Draw(img)
    title_font = ImageFont.truetype(cfg.font_bold, cfg.title_size)
    text_font = ImageFont.truetype(cfg.font_regular, cfg.text_size)
    max_width = int(cfg.width * 0.92)

    blocks: list[tuple[list[str], object, str, int]] = [
        (_wrap(draw, title, title_font, max_width), title_font, cfg.title_color, int(cfg.title_size * 1.25)),
    ]
    if subtitle:
        blocks.append((_wrap(draw, subtitle, text_font, max_width), text_font, cfg.text_color, int(cfg.text_size * 1.35)))

    gap = int(cfg.title_size * 0.9)  # Abstand zwischen Überschrift und Untertitel
    total = sum(len(lines) * step for lines, _, _, step in blocks) + gap * (len(blocks) - 1)
    y = (cfg.height - total) // 2

    for index, (lines, font, color, step) in enumerate(blocks):
        if index:
            # Schmale Trennlinie zwischen Überschrift und Untertitel
            line_y = y - gap // 2
            draw.rectangle(
                [cfg.width // 2 - 160, line_y - 3, cfg.width // 2 + 160, line_y + 3], fill=cfg.text_color
            )
        for line in lines:
            width = draw.textlength(line, font=font)
            draw.text(((cfg.width - width) / 2, y), line, font=font, fill=color)
            y += step
        y += gap

    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, "PNG")
    return path


class Screens:
    """Stellt alle Hinweistafeln bereit."""

    def __init__(self, cfg: ScreenConfig, directory: Path):
        self.cfg = cfg
        self.directory = directory
        self._screens: dict[str, Screen] = {}

    def prepare(self) -> None:
        for kind in KINDS:
            title, subtitle = self.cfg.text_for(kind)
            path: Path | None = self.directory / f"{kind}.png"
            try:
                render(self.cfg, title, subtitle, path)
            except Exception as exc:  # noqa: BLE001 - Tafel ist nicht kritisch
                log.warning("Tafel %s konnte nicht gerendert werden (%s), nutze Texteinblendung", kind, exc)
                path = None
            self._screens[kind] = Screen(kind, title, subtitle, path)
        log.info("Hinweistafeln bereit in %s", self.directory)

    def get(self, kind: str) -> Screen:
        if kind not in self._screens:
            title, subtitle = self.cfg.text_for(kind)
            self._screens[kind] = Screen(kind, title, subtitle, None)
        return self._screens[kind]
