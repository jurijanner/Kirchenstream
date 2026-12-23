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
import time
from datetime import datetime, timedelta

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
        return f"morgen, {WEEKDAYS[start.weekday()]}, den {start:%d.%m.}, um {clock} Uhr"
    return f"am {WEEKDAYS[start.weekday()]}, den {start:%d.%m.}, um {clock} Uhr"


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


class ScheduleFinder:
    def __init__(self, cfg: StreamConfig, clock=time.time):
        self.cfg = cfg
        self.clock = clock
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
                return float(ts)
        return None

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
        times, unknown = upcoming_from_entries(data.get("entries") or [], now)
        if not times and unknown:
            log.info("Keine Startzeiten in der Liste – schlage %d Videos einzeln nach", min(3, len(unknown)))
            results = await asyncio.gather(*(self._lookup_video(v) for v in unknown[:3]))
            times = [t for t in results if t is not None]
        result = min(times) if times else None
        if result is None:
            log.info("Keine angekündigte Übertragung gefunden")
        else:
            log.info("Nächste Übertragung: %s", describe_start(result, now))
        self._cache = (now, result)
        return result
