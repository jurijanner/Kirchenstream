"""Hinweistafeln: große, kontrastreiche Textbilder für den Fernseher.

Die Tafeln werden beim Programmstart einmal als PNG gerendert (im RAM-Verzeichnis
/run/kirchenstream) und dann von mpv angezeigt. Klappt das Rendern nicht (z. B.
weil Pillow oder die Schrift fehlt), zeigt mpv den Text als Bildschirmeinblendung.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from .config import DEFAULT_TEXTS, DYNAMIC_KINDS, ScreenConfig

log = logging.getLogger(__name__)

KINDS = tuple(k for k in DEFAULT_TEXTS if k not in DYNAMIC_KINDS)
# Kleine Verschiebungen, damit lange stehende Tafeln nicht in den OLED-Bildschirm einbrennen
SHIFTS = ((0, 0), (-40, -30), (40, 30), (-40, 30), (40, -30))


class _Keep(dict):
    """Unbekannte Platzhalter bleiben stehen statt einen Fehler auszulösen."""

    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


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
    for paragraph in text.split("\n"):  # "\n" im Text erzwingt einen Zeilenumbruch
        current = ""
        for word in paragraph.split():
            candidate = f"{current} {word}".strip()
            if draw.textlength(candidate, font=font) <= max_width or not current:
                current = candidate
            else:
                lines.append(current)
                current = word
        if current:
            lines.append(current)
    return lines


def render(cfg: ScreenConfig, title: str, subtitle: str, path: Path,
           offset: tuple[int, int] = (0, 0)) -> Path:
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
    y = (cfg.height - total) // 2 + offset[1]

    for index, (lines, font, color, step) in enumerate(blocks):
        if index:
            # Schmale Trennlinie zwischen Überschrift und Untertitel
            line_y = y - gap // 2
            cx = cfg.width // 2 + offset[0]
            draw.rectangle([cx - 160, line_y - 3, cx + 160, line_y + 3], fill=cfg.text_color)
        for line in lines:
            width = draw.textlength(line, font=font)
            draw.text(((cfg.width - width) / 2 + offset[0], y), line, font=font, fill=color)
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

    def custom(self, kind: str, shift: int = 0, **values: str) -> Screen:
        """Zeichnet eine Tafel mit Platzhaltern (z. B. Uhrzeit der nächsten Übertragung)."""
        title, subtitle = self.cfg.text_for(kind)
        title = title.format_map(_Keep(values))
        subtitle = subtitle.format_map(_Keep(values))
        # Abwechselnd zwei Dateien, damit nie eine gerade angezeigte überschrieben wird
        self._counter = getattr(self, "_counter", 0) + 1
        path: Path | None = self.directory / f"{kind}-{self._counter % 2}.png"
        try:
            render(self.cfg, title, subtitle, path, SHIFTS[shift % len(SHIFTS)])
        except Exception as exc:  # noqa: BLE001
            log.warning("Tafel %s konnte nicht gerendert werden (%s)", kind, exc)
            path = None
        return Screen(kind, title, subtitle, path)

    def get(self, kind: str) -> Screen:
        if kind not in self._screens:
            title, subtitle = self.cfg.text_for(kind)
            self._screens[kind] = Screen(kind, title, subtitle, None)
        return self._screens[kind]
