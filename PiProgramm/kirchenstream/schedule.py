"""Angekündigte Übertragungen des Kanals nachschlagen.

Läuft gerade nichts, fragt das Programm die Livestream-Liste des Kanals ab
(…/streams). Angekündigte Übertragungen haben dort den Status "is_upcoming" und
eine geplante Startzeit. Die früheste davon ist die nächste Übertragung.

Die Liste wird ohne die aufwendige Video-Auflösung abgefragt (--flat-playlist),
das geht auch auf dem Pi 3 in wenigen Sekunden. Nur wenn dort keine Startzeit
steht, werden bis zu drei angekündigte Videos einzeln nachgeschlagen.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from datetime import date, datetime, timedelta
from pathlib import Path

from .config import StreamConfig
from .stream import _kill_group

log = logging.getLogger(__name__)

WEEKDAYS = ("Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag")
CACHE_SECONDS = 15 * 60
# Geplante Zeit darf so weit zurückliegen (Übertragung beginnt verspätet)
LATE_START_SECONDS = 2 * 3600


def describe_start(ts: float, now: float) -> str:
    """Beschreibt die Startzeit für Senioren, z. B. "heute um 17:00 Uhr"."""
    start = datetime.fromtimestamp(ts)
    today = datetime.fromtimestamp(now).date()
    clock = start.strftime("%H:%M")
    if start.date() == today:
        return f"heute um {clock} Uhr"
    if start.date() == today + timedelta(days=1):
        return f"morgen, {WEEKDAYS[start.weekday()]}, den {start:%d.%m.} um {clock} Uhr"
    return f"am {WEEKDAYS[start.weekday()]}, den {start:%d.%m.} um {clock} Uhr"


MONTHS = {
    "januar": 1, "februar": 2, "märz": 3, "maerz": 3, "april": 4, "mai": 5, "juni": 6,
    "juli": 7, "august": 8, "september": 9, "oktober": 10, "november": 11, "dezember": 12,
}
_DATE_WORDS = re.compile(r"(\d{1,2})\.\s*(" + "|".join(MONTHS) + r")\s*(\d{4})", re.IGNORECASE)
_DATE_NUM = re.compile(r"(\d{1,2})\.(\d{1,2})\.(\d{2,4})")


def date_from_title(title: str) -> date | None:
    """Liest ein Datum aus dem Titel, z. B. "Gottesdienst am 24. Dezember 2026"."""
    match = _DATE_WORDS.search(title or "")
    try:
        if match:
            return date(int(match.group(3)), MONTHS[match.group(2).lower()], int(match.group(1)))
        match = _DATE_NUM.search(title or "")
        if match:
            year = int(match.group(3))
            return date(year + 2000 if year < 100 else year, int(match.group(2)), int(match.group(1)))
    except ValueError:
        return None
    return None


def lookup_order(entries: list[dict], unknown: list[str], now: float) -> list[str]:
    """Reihenfolge zum Nachschlagen: zuerst nach Datum im Titel, frühestes zuerst.

    Ohne Datum im Titel: von hinten, denn YouTube listet angekündigte Übertragungen
    mit der spätesten zuerst (direkt vor den vergangenen).
    """
    titles = {str(e.get("id")): str(e.get("title") or "") for e in entries if isinstance(e, dict)}
    yesterday = datetime.fromtimestamp(now).date() - timedelta(days=1)
    dated, undated = [], []
    for index, vid in enumerate(unknown):
        d = date_from_title(titles.get(vid, ""))
        if d is None:
            undated.append((index, vid))
        elif d >= yesterday:
            dated.append((d, index, vid))
    return [vid for _, _, vid in sorted(dated)] + [vid for _, vid in reversed(undated)]


def upcoming_from_entries(entries: list[dict], now: float) -> tuple[list[float], list[str]]:
    """Liefert bekannte Startzeiten und die IDs angekündigter Videos ohne Startzeit."""
    times: list[float] = []
    unknown: list[str] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        status = entry.get("live_status")
        ts = entry.get("release_timestamp")
        has_ts = isinstance(ts, (int, float))
        upcoming = status == "is_upcoming" or (
            status is None and entry.get("duration") is None and has_ts and ts > now
        )
        if not upcoming:
            continue
        if has_ts:
            if ts > now - LATE_START_SECONDS:
                times.append(float(ts))
        elif entry.get("id"):
            unknown.append(str(entry["id"]))
    return times, unknown


def streams_url_for(cfg: StreamConfig) -> str | None:
    if cfg.schedule_url:
        return cfg.schedule_url
    url = cfg.url.rstrip("/")
    if url.endswith("/live"):
        return url[: -len("/live")] + "/streams"
    return None


class ScheduleMemory:
    """Merkt sich die Startzeiten angekündigter Videos (Video-ID → Unix-Zeit) in einer Datei."""

    KEEP_SECONDS = 14 * 86400

    def __init__(self, path: str | Path | None, clock=time.time):
        self.path = Path(path) if path else None
        self.clock = clock
        self._data: dict[str, float] = {}
        if self.path and self.path.exists():
            try:
                raw = json.loads(self.path.read_text())
                self._data = {str(k): float(v) for k, v in raw.items()}
            except (OSError, ValueError, AttributeError):
                log.warning("Terminspeicher %s unlesbar – beginne neu", self.path)

    def get(self, video_id: str | None) -> float | None:
        return self._data.get(video_id) if video_id else None

    def remember(self, video_id: str | None, ts: float | None) -> None:
        if not video_id or ts is None or self._data.get(video_id) == ts:
            return
        self._data[video_id] = float(ts)
        now = self.clock()
        self._data = {k: v for k, v in self._data.items() if v > now - self.KEEP_SECONDS}
        if self.path:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                self.path.write_text(json.dumps(self._data))
            except OSError as exc:
                log.warning("Terminspeicher nicht schreibbar: %s", exc)


class ScheduleFinder:
    def __init__(self, cfg: StreamConfig, clock=time.time, memory: ScheduleMemory | None = None):
        self.cfg = cfg
        self.clock = clock
        self.memory = memory
        self._cache: tuple[float, float | None] | None = None

    async def _json(self, args: list[str]) -> dict | None:
        cmd = [self.cfg.ytdlp, "--ignore-config", "--no-warnings", "--socket-timeout", "15", *args]
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                start_new_session=True,
            )
        except OSError as exc:
            log.warning("yt-dlp nicht startbar: %s", exc)
            return None
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout=self.cfg.schedule_timeout)
        except asyncio.TimeoutError:
            _kill_group(proc)
            await proc.wait()
            log.warning("Abfrage der geplanten Übertragungen: Zeitüberschreitung")
            return None
        except asyncio.CancelledError:
            _kill_group(proc)
            await proc.wait()
            raise
        if proc.returncode != 0:
            lines = err.decode(errors="replace").strip().splitlines()
            log.info("yt-dlp (Termine): %s", lines[-1] if lines else f"Exit-Code {proc.returncode}")
        try:
            return json.loads(out.decode(errors="replace").strip().splitlines()[-1])
        except (json.JSONDecodeError, IndexError):
            return None

    async def _lookup_video(self, video_id: str) -> float | None:
        info = await self._json(["--ignore-no-formats-error", "--skip-download", "-j",
                                 f"https://www.youtube.com/watch?v={video_id}"])
        if info and info.get("live_status") == "is_upcoming":
            ts = info.get("release_timestamp")
            if isinstance(ts, (int, float)):
                if self.memory:
                    self.memory.remember(video_id, float(ts))
                return float(ts)
        return self.memory.get(video_id) if self.memory else None

    async def next_start(self) -> float | None:
        """Geplanter Beginn der nächsten Übertragung (Unix-Zeit) oder None."""
        now = self.clock()
        if self._cache and now - self._cache[0] < CACHE_SECONDS:
            cached = self._cache[1]
            if cached is None or cached > now - LATE_START_SECONDS:
                return cached
        url = streams_url_for(self.cfg)
        if not url:
            return None
        log.info("Suche angekündigte Übertragungen: %s", url)
        data = await self._json(["--flat-playlist", "--playlist-items", "1-15", "-J", url])
        if data is None:
            return None  # Fehler nicht zwischenspeichern
        entries = data.get("entries") or []
        times, unknown = upcoming_from_entries(entries, now)
        if self.memory:
            for entry in entries:
                if isinstance(entry, dict) and isinstance(entry.get("release_timestamp"), (int, float)):
                    self.memory.remember(str(entry.get("id")), float(entry["release_timestamp"]))
        if not times and unknown:
            candidates = lookup_order(entries, unknown, now)[:3]
            log.info("Keine Startzeiten in der Liste – schlage %d Videos einzeln nach", len(candidates))
            results = await asyncio.gather(*(self._lookup_video(v) for v in candidates))
            times = [t for t in results if t is not None and t > now - LATE_START_SECONDS]
        result = min(times) if times else None
        if result is None:
            log.info("Keine angekündigte Übertragung gefunden")
        else:
            log.info("Nächste Übertragung: %s", describe_start(result, now))
        self._cache = (now, result)
        return result
