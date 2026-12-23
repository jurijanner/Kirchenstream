"""Wiedergabe mit VLC: steuert den Hilfsprozess vlc_worker.py.

Gleiche Schnittstelle wie MpvPlayer (start, show_screen, play, wait_ended, stop).
Pro Sitzung läuft ein Hilfsprozess. Er zeigt zuerst eine Hinweistafel und dann
den Stream im selben Vollbild.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import time
from pathlib import Path

from .config import PlayerConfig
from .player import PlayerError
from .screens import Screen
from .stream import PlayTarget

log = logging.getLogger(__name__)
vlc_log = logging.getLogger("vlc")


class VlcPlayer:
    def __init__(self, cfg: PlayerConfig):
        self.cfg = cfg
        self._proc: asyncio.subprocess.Process | None = None
        self._tasks: list[asyncio.Task] = []
        self._pending: dict[int, asyncio.Future] = {}
        self._ready: asyncio.Future | None = None
        self._request_id = 0
        self._media_id = 0
        self._stopping = False
        self._stream_id: int | None = None
        self._ended: asyncio.Future | None = None
        self._loaded_at: float | None = None
        self._playing = False
        self._last_ms = -1
        self._last_progress = 0.0
        # Nach einem abgebrochenen Stream wird VLC neu gestartet: libvlc kann beim
        # Stoppen eines hängenden Netzwerk-Streams lange blockieren.
        self._needs_restart = False

    # ------------------------------------------------------------------ Start/Stop

    def command_line(self) -> list[str]:
        opts = {
            "audio_device": self.cfg.audio_device,
            "network_caching": self.cfg.vlc_network_caching,
            "extra_args": self.cfg.vlc_args,
        }
        return [self.cfg.vlc_python, "-m", "kirchenstream.vlc_worker", json.dumps(opts)]

    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.returncode is None

    async def start(self) -> None:
        if self.running:
            return
        self._stopping = False
        env = dict(os.environ)
        # Der Hilfsprozess läuft mit einem anderen Python, braucht aber unser Paket.
        package_root = str(Path(__file__).resolve().parent.parent)
        env["PYTHONPATH"] = os.pathsep.join(p for p in (package_root, env.get("PYTHONPATH")) if p)
        if not env.get("XDG_RUNTIME_DIR"):
            # VLC beschwert sich sonst (z. B. beim Start mit sudo); eigenes Verzeichnis 0700
            runtime = Path(f"/tmp/kirchenstream-vlc-{os.getuid()}")
            runtime.mkdir(mode=0o700, exist_ok=True)
            env["XDG_RUNTIME_DIR"] = str(runtime)
        log.info("Starte VLC")
        try:
            self._proc = await asyncio.create_subprocess_exec(
                *self.command_line(), stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=env,
            )
        except OSError as exc:
            raise PlayerError(f"VLC-Hilfsprozess nicht startbar: {exc}") from exc
        self._ready = asyncio.get_running_loop().create_future()
        self._tasks = [
            asyncio.create_task(self._read_stdout(), name="vlc-out"),
            asyncio.create_task(self._read_stderr(), name="vlc-err"),
            asyncio.create_task(self._watch_process(), name="vlc-proc"),
            asyncio.create_task(self._watchdog(), name="vlc-watchdog"),
        ]
        try:
            await asyncio.wait_for(asyncio.shield(self._ready), timeout=20)
        except (asyncio.TimeoutError, PlayerError) as exc:
            await self.stop()
            raise PlayerError(f"VLC startet nicht: {exc}") from exc

    async def stop(self, timeout: float = 5.0) -> None:
        self._stopping = True
        self._stream_id = None
        proc = self._proc
        if proc is not None and proc.returncode is None:
            with contextlib.suppress(Exception):
                await self._send({"cmd": "quit"})
            try:
                await asyncio.wait_for(proc.wait(), timeout=timeout)
            except asyncio.TimeoutError:
                log.warning("VLC reagiert nicht, wird beendet")
                proc.kill()
                await proc.wait()
        for task in self._tasks:
            task.cancel()
        for task in self._tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        self._tasks = []
        self._proc = None
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(PlayerError("VLC beendet"))
        self._pending.clear()
        self._finish("stopped")

    # ------------------------------------------------------------------ Befehle

    async def _send(self, payload: dict) -> None:
        if self._proc is None or self._proc.stdin is None:
            raise PlayerError("VLC läuft nicht")
        self._proc.stdin.write((json.dumps(payload) + "\n").encode())
        await self._proc.stdin.drain()

    async def _request(self, payload: dict, timeout: float = 10.0) -> None:
        self._request_id += 1
        rid = payload["request_id"] = self._request_id
        fut = asyncio.get_running_loop().create_future()
        self._pending[rid] = fut
        try:
            await self._send(payload)
            await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError as exc:
            raise PlayerError(f"VLC antwortet nicht auf {payload.get('cmd')}") from exc
        finally:
            self._pending.pop(rid, None)

    async def _load(self, kind: str, url: str, audio_url: str | None = None) -> int:
        self._media_id += 1
        await self._request({"cmd": "load", "id": self._media_id, "kind": kind,
                             "url": url, "audio_url": audio_url})
        return self._media_id

    async def _restart(self, reason: str) -> None:
        log.info("Starte VLC neu (%s)", reason)
        await self.stop(timeout=2.0)
        await self.start()

    async def _prepare(self) -> None:
        if self._needs_restart or not self.running:
            await self._restart("nach Abbruch der Wiedergabe" if self._needs_restart else "nicht aktiv")
        self._needs_restart = False

    async def show_screen(self, screen: Screen) -> None:
        self._stream_id = None
        self._playing = False
        await self._prepare()
        try:
            if screen.path is None:
                log.warning("Tafel %s ohne Bild – zeige schwarzes Bild", screen.kind)
                await self._request({"cmd": "stop"})
            else:
                await self._load("image", str(screen.path))
        except PlayerError as exc:
            # VLC hängt: neu starten und einmal wiederholen
            await self._restart(str(exc))
            if screen.path is not None:
                await self._load("image", str(screen.path))

    async def play(self, target: PlayTarget) -> None:
        loop = asyncio.get_running_loop()
        self._ended = loop.create_future()
        self._playing = False
        self._last_ms = -1
        self._loaded_at = self._last_progress = time.monotonic()
        log.info("Starte Wiedergabe: %s", target.title or target.url[:80])
        await self._prepare()
        self._stream_id = self._media_id + 1  # Ereignisse schon während des Ladens zuordnen
        self._stream_id = await self._load("stream", target.url, target.audio_url)

    async def wait_ended(self) -> str:
        if self._ended is None:
            raise PlayerError("keine Wiedergabe aktiv")
        return await asyncio.shield(self._ended)

    def _finish(self, reason: str) -> None:
        if self._stream_id is not None and reason != "stopped":
            self._needs_restart = True
        self._stream_id = None
        self._playing = False
        if self._ended is not None and not self._ended.done():
            self._ended.set_result(reason)

    # ------------------------------------------------------------------ Ereignisse

    async def _read_stdout(self) -> None:
        assert self._proc is not None and self._proc.stdout is not None
        while True:
            line = await self._proc.stdout.readline()
            if not line:
                return
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                vlc_log.info("%s", line.decode(errors="replace").rstrip())
                continue
            self._on_event(msg)

    def _on_event(self, msg: dict) -> None:
        event = msg.get("event")
        if event == "ready":
            if self._ready and not self._ready.done():
                self._ready.set_result(True)
        elif event == "fatal":
            log.error("VLC: %s", msg.get("message"))
            if self._ready and not self._ready.done():
                self._ready.set_exception(PlayerError(msg.get("message", "Fehler")))
        elif event == "ack":
            fut = self._pending.get(msg.get("request_id"))
            if fut and not fut.done():
                fut.set_result(msg)
        elif msg.get("id") is not None and msg.get("id") == self._stream_id:
            if event == "playing":
                if not self._playing:
                    log.info("Wiedergabe läuft")
                self._playing = True
                self._last_progress = time.monotonic()
            elif event == "time":
                ms = msg.get("ms") or 0
                if ms > self._last_ms:
                    self._last_ms = ms
                    self._last_progress = time.monotonic()
            elif event == "ended":
                reason = msg.get("reason", "error")
                log.warning("VLC meldet Ende der Wiedergabe: %s", reason)
                self._finish("eof" if reason == "eof" else "error")

    async def _read_stderr(self) -> None:
        assert self._proc is not None and self._proc.stderr is not None
        while True:
            line = await self._proc.stderr.readline()
            if not line:
                return
            text = line.decode(errors="replace").rstrip()
            if text:
                level = logging.WARNING if ("error" in text.lower() or "Traceback" in text) else logging.DEBUG
                vlc_log.log(level, "%s", text)

    async def _watch_process(self) -> None:
        assert self._proc is not None
        code = await self._proc.wait()
        if self._ready and not self._ready.done():
            self._ready.set_exception(PlayerError(f"Hilfsprozess beendet (Exit-Code {code})"))
        if not self._stopping:
            log.error("VLC ist unerwartet beendet worden (Exit-Code %s)", code)
            self._finish("crash")

    async def _watchdog(self) -> None:
        """Erkennt hängende Wiedergabe: Start dauert zu lange oder die Zeit läuft nicht weiter."""
        while True:
            await asyncio.sleep(1)
            if self._stream_id is None or self._ended is None or self._ended.done():
                continue
            now = time.monotonic()
            if not self._playing and self._loaded_at and now - self._loaded_at > self.cfg.start_timeout:
                log.warning("Wiedergabe startet nicht (%.0f s)", self.cfg.start_timeout)
                await self._abort_stream("start_timeout")
            elif self._playing and now - self._last_progress > self.cfg.stall_timeout:
                log.warning("Wiedergabe hängt seit %.0f s", self.cfg.stall_timeout)
                await self._abort_stream("stall")

    async def _abort_stream(self, reason: str) -> None:
        # Kein "stop" an VLC schicken: Das kann bei hängendem Netzwerk blockieren.
        # Die nächste Tafel oder Wiedergabe startet VLC ohnehin neu.
        self._finish(reason)
