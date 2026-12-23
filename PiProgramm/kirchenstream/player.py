"""Steuerung von mpv über dessen JSON-IPC-Schnittstelle.

Pro Sitzung (Tastendruck bis Ende) läuft genau ein mpv-Prozess. Er zeigt zuerst
eine Hinweistafel und lädt dann den Stream in dasselbe Vollbild. So gibt es
keinen Wechsel zurück zur Textkonsole und keinen Flackern zwischen den Bildern.
mpv gibt direkt über DRM/KMS aus, ohne Desktop-Umgebung.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import time
from pathlib import Path

from .config import PlayerConfig, StreamConfig
from .screens import Screen
from .stream import PlayTarget

log = logging.getLogger(__name__)
mpv_log = logging.getLogger("mpv")


class PlayerError(RuntimeError):
    pass


class MpvPlayer:
    def __init__(self, cfg: PlayerConfig, stream_cfg: StreamConfig, runtime_dir: Path):
        self.cfg = cfg
        self.stream_cfg = stream_cfg
        self.socket_path = runtime_dir / "mpv.sock"
        self._proc: asyncio.subprocess.Process | None = None
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._tasks: list[asyncio.Task] = []
        self._request_id = 0
        self._pending: dict[int, asyncio.Future] = {}
        self._stopping = False
        # Zustand der aktuellen Stream-Wiedergabe
        self._stream_entry: int | None = None
        self._await_redirect = False
        self._ended: asyncio.Future | None = None
        self._loaded_at: float | None = None
        self._playing = False
        self._buffering_since: float | None = None

    # ------------------------------------------------------------------ Start/Stop

    def command_line(self) -> list[str]:
        c = self.cfg
        args = [
            c.mpv,
            "--no-config",
            "--idle=yes",
            "--force-window=yes",
            f"--input-ipc-server={self.socket_path}",
            "--no-terminal",
            "--fullscreen",
            "--osc=no",
            "--osd-bar=no",
            "--osd-on-seek=no",
            "--osd-font-size=56",
            "--input-default-bindings=no",
            "--input-vo-keyboard=no",
            "--cursor-autohide=always",
            "--keep-open=no",
            "--image-display-duration=inf",
            f"--vo={c.vo}",
            f"--hwdec={c.hwdec}",
            "--sid=no",
            "--msg-level=ffmpeg/video=error",
            "--audio-fallback-to-null=yes",
            f"--volume={c.volume}",
            "--cache=yes",
            f"--demuxer-max-bytes={c.cache_mb}MiB",
            "--demuxer-max-back-bytes=8MiB",
            "--network-timeout=30",
            f"--ytdl-format={self.stream_cfg.format}",
            f"--script-opts=ytdl_hook-ytdl_path={self.stream_cfg.ytdlp}",
        ]
        if c.vo == "gpu" and c.gpu_context:
            args.append(f"--gpu-context={c.gpu_context}")
        if c.hwdec == "no":
            # Software-Dekodierung entlasten (im Test kaum sichtbar, deutlich flüssiger)
            args += ["--vd-lavc-fast", "--vd-lavc-skiploopfilter=nonref"]
        if c.audio_device and c.audio_device != "auto":
            device = c.audio_device if c.audio_device.startswith("alsa") else f"alsa/{c.audio_device}"
            args.append(f"--audio-device={device}")
        args.extend(c.extra_args)
        return args

    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.returncode is None

    async def start(self) -> None:
        if self.running:
            return
        self._stopping = False
        with contextlib.suppress(FileNotFoundError):
            self.socket_path.unlink()
        cmd = self.command_line()
        log.info("Starte mpv")
        log.debug("mpv-Aufruf: %s", " ".join(cmd))
        try:
            self._proc = await asyncio.create_subprocess_exec(
                *cmd, stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            )
        except OSError as exc:
            raise PlayerError(f"mpv konnte nicht gestartet werden: {exc}") from exc

        deadline = time.monotonic() + 10
        while True:
            if not self.running:
                raise PlayerError(f"mpv hat sich sofort beendet (Exit-Code {self._proc.returncode})")
            try:
                self._reader, self._writer = await asyncio.open_unix_connection(str(self.socket_path))
                break
            except (FileNotFoundError, ConnectionRefusedError):
                if time.monotonic() > deadline:
                    await self.stop()
                    raise PlayerError("mpv-Steuerung nicht erreichbar")
                await asyncio.sleep(0.1)

        self._tasks = [
            asyncio.create_task(self._read_loop(), name="mpv-read"),
            asyncio.create_task(self._watch_process(), name="mpv-proc"),
            asyncio.create_task(self._watchdog(), name="mpv-watchdog"),
        ]
        await self.command("request_log_messages", "warn")
        await self.command("observe_property", 1, "paused-for-cache")

    async def stop(self) -> None:
        """Beendet mpv sauber (oder notfalls hart)."""
        self._stopping = True
        self._stream_entry = None
        proc = self._proc
        if proc is not None and proc.returncode is None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._send({"command": ["quit"]}), timeout=2)
            try:
                await asyncio.wait_for(proc.wait(), timeout=5)
            except asyncio.TimeoutError:
                log.warning("mpv reagiert nicht, wird beendet")
                proc.kill()
                await proc.wait()
        for task in self._tasks:
            task.cancel()
        for task in self._tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        self._tasks = []
        if self._writer is not None:
            self._writer.close()
            with contextlib.suppress(Exception):
                await self._writer.wait_closed()
        self._reader = self._writer = None
        self._proc = None
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(PlayerError("mpv beendet"))
        self._pending.clear()
        self._finish("stopped")
        with contextlib.suppress(FileNotFoundError):
            self.socket_path.unlink()

    # ------------------------------------------------------------------ Befehle

    async def _send(self, payload: dict) -> None:
        if self._writer is None:
            raise PlayerError("mpv läuft nicht")
        self._writer.write((json.dumps(payload) + "\n").encode())
        await self._writer.drain()

    async def command(self, *args, timeout: float = 5.0):
        """Schickt einen Befehl an mpv und wartet auf die Antwort."""
        return await self._request(list(args), timeout)

    async def _request(self, command, timeout: float = 5.0):
        self._request_id += 1
        rid = self._request_id
        fut = asyncio.get_running_loop().create_future()
        self._pending[rid] = fut
        try:
            await self._send({"command": command, "request_id": rid})
            reply = await asyncio.wait_for(fut, timeout)
        finally:
            self._pending.pop(rid, None)
        if reply.get("error") != "success":
            raise PlayerError(f"mpv-Befehl {command!r} fehlgeschlagen: {reply.get('error')}")
        return reply.get("data")

    async def show_screen(self, screen: Screen) -> None:
        """Zeigt eine Hinweistafel (beendet ggf. eine laufende Wiedergabe)."""
        self._stream_entry = None
        self._playing = False
        if screen.path is not None:
            await self._request({"name": "loadfile", "url": str(screen.path), "flags": "replace"})
        else:
            await self.command("stop")
            await self.command("show-text", screen.text, 24 * 3600 * 1000)

    async def play(self, target: PlayTarget) -> None:
        """Startet die Wiedergabe. Das Ende meldet wait_ended()."""
        loop = asyncio.get_running_loop()
        self._ended = loop.create_future()
        self._playing = False
        self._buffering_since = None
        self._await_redirect = False
        self._loaded_at = time.monotonic()
        log.info("Starte Wiedergabe: %s", target.title or target.url[:80])
        # Getrennte Tonspur: mpv löst die Seite selbst über yt-dlp auf.
        url = f"ytdl://{target.page_url}" if target.audio_url and target.page_url else target.url
        data = await self._request({"name": "loadfile", "url": url, "flags": "replace"})
        self._stream_entry = (data or {}).get("playlist_entry_id")
        if self._stream_entry is None:
            # Ältere mpv-Versionen liefern keine Eintrags-ID: nächsten Dateistart übernehmen.
            self._await_redirect = True

    async def wait_ended(self) -> str:
        """Wartet, bis die Wiedergabe von selbst endet. Liefert den Grund."""
        if self._ended is None:
            raise PlayerError("keine Wiedergabe aktiv")
        return await asyncio.shield(self._ended)

    def _finish(self, reason: str) -> None:
        self._stream_entry = None
        self._playing = False
        if self._ended is not None and not self._ended.done():
            self._ended.set_result(reason)

    # ------------------------------------------------------------------ Ereignisse

    async def _read_loop(self) -> None:
        assert self._reader is not None
        while True:
            line = await self._reader.readline()
            if not line:
                return
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            if "request_id" in msg and msg.get("request_id") in self._pending:
                fut = self._pending[msg["request_id"]]
                if not fut.done():
                    fut.set_result(msg)
                continue
            event = msg.get("event")
            if event:
                self._on_event(event, msg)

    def _on_event(self, event: str, msg: dict) -> None:
        entry = msg.get("playlist_entry_id")
        if event == "log-message":
            level = logging.ERROR if msg.get("level") in ("fatal", "error") else logging.WARNING
            mpv_log.log(level, "[%s] %s", msg.get("prefix"), str(msg.get("text", "")).rstrip())
        elif event == "start-file" and self._await_redirect:
            self._stream_entry = entry
            self._await_redirect = False
        elif event == "playback-restart" and self._stream_entry is not None:
            if not self._playing:
                log.info("Wiedergabe läuft")
            self._playing = True
        elif event == "property-change" and msg.get("name") == "paused-for-cache":
            if msg.get("data"):
                self._buffering_since = self._buffering_since or time.monotonic()
            else:
                self._buffering_since = None
        elif event == "end-file" and entry is not None and entry == self._stream_entry:
            reason = msg.get("reason", "unknown")
            if reason == "redirect":
                self._await_redirect = True
                return
            if reason in ("stop", "quit"):
                return  # von uns selbst ausgelöst
            if msg.get("file_error"):
                log.warning("Wiedergabe-Fehler: %s", msg.get("file_error"))
            self._finish("eof" if reason == "eof" else "error")

    async def _watch_process(self) -> None:
        assert self._proc is not None
        code = await self._proc.wait()
        if not self._stopping:
            log.error("mpv ist unerwartet beendet worden (Exit-Code %s)", code)
            self._finish("crash")

    async def _watchdog(self) -> None:
        """Erkennt hängende Wiedergabe: Start dauert zu lange oder Puffern hört nicht auf."""
        while True:
            await asyncio.sleep(1)
            if self._stream_entry is None or self._ended is None or self._ended.done():
                continue
            now = time.monotonic()
            if not self._playing and self._loaded_at and now - self._loaded_at > self.cfg.start_timeout:
                log.warning("Wiedergabe startet nicht (%.0f s)", self.cfg.start_timeout)
                await self._abort_stream("start_timeout")
            elif self._buffering_since and now - self._buffering_since > self.cfg.stall_timeout:
                log.warning("Wiedergabe hängt seit %.0f s beim Puffern", self.cfg.stall_timeout)
                await self._abort_stream("stall")

    async def _abort_stream(self, reason: str) -> None:
        self._finish(reason)
        with contextlib.suppress(Exception):
            await self.command("stop")


def default_runtime_dir() -> Path:
    return Path(os.environ.get("RUNTIME_DIRECTORY", "/run/kirchenstream"))
