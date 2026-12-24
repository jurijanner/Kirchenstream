"""Live-Status prüfen und Stream-Adresse ermitteln (über yt-dlp).

yt-dlp wird als eigener Prozess mit Zeitlimit gestartet. So kann ein hängender
Aufruf sicher abgebrochen werden, und ein Absturz von yt-dlp reißt das
Hauptprogramm nicht mit.
"""

from __future__ import annotations

import asyncio
import enum
import json
import logging
import os
import signal
from dataclasses import dataclass

from .config import StreamConfig

log = logging.getLogger(__name__)


class Status(enum.Enum):
    LIVE = "live"            # läuft gerade, abspielbar
    NOT_LIVE = "not_live"    # keine Übertragung (auch: angekündigt, gerade beendet)
    NO_NETWORK = "no_network"
    ERROR = "error"          # YouTube/yt-dlp-Problem


@dataclass(frozen=True)
class PlayTarget:
    """Was abgespielt werden soll."""

    url: str                     # direkte Medien-Adresse (beim Livestream: HLS)
    title: str
    live: bool
    audio_url: str | None = None  # getrennte Tonspur (nur bei normalen Videos)
    page_url: str | None = None   # YouTube-Seite (für mpv bei getrennter Tonspur)


@dataclass(frozen=True)
class ResolveResult:
    status: Status
    target: PlayTarget | None = None
    detail: str = ""
    # Geplanter Beginn (Unix-Zeit), falls YouTube eine angekündigte Übertragung meldet
    next_start: float | None = None
    # Die /live-Seite zeigt auf eine angekündigte, noch nicht gestartete Übertragung.
    # Ist sie überfällig, liefert YouTube oft keine Startzeit mehr.
    upcoming: bool = False
    video_id: str | None = None
    title: str = ""


# Meldungen von yt-dlp, die bedeuten: Es läuft gerade nichts.
NOT_LIVE_MARKERS = (
    "not currently live",
    "will begin in",
    "live event will begin",
    "premieres in",
    "this live event has ended",
    "live stream recording is not available",
    "is offline",
    "waiting for",
)

# Meldungen, die auf ein Netzwerkproblem hindeuten.
NETWORK_MARKERS = (
    "temporary failure in name resolution",
    "name or service not known",
    "network is unreachable",
    "no route to host",
    "connection refused",
    "connection reset",
    "timed out",
    "getaddrinfo failed",
    "failed to resolve",
)


def classify_error(stderr: str) -> Status:
    """Ordnet eine Fehlermeldung von yt-dlp einer Ursache zu."""
    text = stderr.lower()
    if any(marker in text for marker in NOT_LIVE_MARKERS):
        return Status.NOT_LIVE
    if "http error" in text:  # z. B. 429 / 403: YouTube blockt, kein Netzproblem
        return Status.ERROR
    if any(marker in text for marker in NETWORK_MARKERS):
        return Status.NO_NETWORK
    return Status.ERROR


def target_from_info(info: dict, allow_vod: bool) -> ResolveResult:
    """Wertet die JSON-Ausgabe von yt-dlp aus."""
    live_status = info.get("live_status")
    is_live = live_status == "is_live" or info.get("is_live") is True
    title = str(info.get("title") or "")

    if not is_live:
        if live_status == "is_upcoming":
            ts = info.get("release_timestamp")
            return ResolveResult(Status.NOT_LIVE, detail="angekündigt", upcoming=True,
                                 next_start=float(ts) if isinstance(ts, (int, float)) else None,
                                 video_id=info.get("id"), title=title)
        playable_vod = allow_vod and live_status in (None, "not_live", "was_live")
        if not playable_vod:
            return ResolveResult(Status.NOT_LIVE, detail=f"live_status={live_status}")

    page = info.get("webpage_url") or info.get("original_url")
    formats = info.get("requested_formats") or []
    if len(formats) > 1:
        # Bild und Ton getrennt (nur bei normalen Videos, nicht beim Livestream).
        video = next((f for f in formats if f.get("vcodec") not in (None, "none")), formats[0])
        audio = next((f for f in formats if f is not video), formats[1])
        url, audio_url = video.get("url"), audio.get("url")
        if not url or not audio_url:
            return ResolveResult(Status.ERROR, detail="keine Stream-Adresse in der Antwort")
    else:
        url, audio_url = info.get("url"), None
        if not url:
            return ResolveResult(Status.ERROR, detail="keine Stream-Adresse in der Antwort")
    return ResolveResult(Status.LIVE, PlayTarget(url=url, title=title, live=is_live,
                                                 audio_url=audio_url, page_url=page))


class Resolver:
    """Fragt YouTube, ob gerade live gesendet wird, und liefert die Stream-Adresse."""

    def __init__(self, cfg: StreamConfig):
        self.cfg = cfg

    async def network_ok(self) -> bool:
        host = self.cfg.network_check_host
        if not host:
            return True
        try:
            _, writer = await asyncio.wait_for(
                asyncio.open_connection(host, 443), timeout=self.cfg.network_check_timeout
            )
        except (OSError, asyncio.TimeoutError) as exc:
            log.warning("Netzwerktest zu %s fehlgeschlagen: %s", host, exc)
            return False
        writer.close()
        try:
            await writer.wait_closed()
        except OSError:
            pass
        return True

    def command(self) -> list[str]:
        return [
            self.cfg.ytdlp,
            "--ignore-config",
            "--no-playlist",
            "--no-warnings",
            "--socket-timeout", "15",
            # Angekündigte Übertragungen liefern dann JSON mit Startzeit statt eines Fehlers
            "--ignore-no-formats-error",
            "-f", self.cfg.format,
            "-j",
            self.cfg.url,
        ]

    async def resolve(self) -> ResolveResult:
        if not await self.network_ok():
            return ResolveResult(Status.NO_NETWORK, detail="keine Verbindung zu YouTube")

        cmd = self.command()
        log.info("Frage YouTube ab: %s", self.cfg.url)
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=True,  # eigene Prozessgruppe, damit auch Deno beendet wird
            )
        except OSError as exc:
            log.error("yt-dlp konnte nicht gestartet werden: %s", exc)
            return ResolveResult(Status.ERROR, detail=str(exc))

        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=self.cfg.resolve_timeout)
        except asyncio.TimeoutError:
            _kill_group(proc)
            await proc.wait()
            log.error("yt-dlp: Zeitüberschreitung nach %.0f s", self.cfg.resolve_timeout)
            return ResolveResult(Status.ERROR, detail="Zeitüberschreitung")
        except asyncio.CancelledError:
            _kill_group(proc)
            await proc.wait()
            raise

        err_text = stderr.decode(errors="replace").strip()
        if proc.returncode != 0:
            status = classify_error(err_text)
            last_line = err_text.splitlines()[-1] if err_text else f"Exit-Code {proc.returncode}"
            level = logging.INFO if status is Status.NOT_LIVE else logging.WARNING
            log.log(level, "yt-dlp: %s → %s", last_line, status.value)
            return ResolveResult(status, detail=last_line)

        try:
            info = json.loads(stdout.decode(errors="replace").strip().splitlines()[-1])
        except (json.JSONDecodeError, IndexError) as exc:
            log.error("yt-dlp lieferte keine gültige Antwort: %s", exc)
            return ResolveResult(Status.ERROR, detail="ungültige Antwort")

        result = target_from_info(info, self.cfg.allow_vod)
        log.info(
            "Ergebnis: %s (live_status=%s, Format=%s, Titel=%r)",
            result.status.value, info.get("live_status"), info.get("format_id"), info.get("title"),
        )
        return result


def _kill_group(proc: asyncio.subprocess.Process) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
