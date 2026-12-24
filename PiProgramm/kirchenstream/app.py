"""Ablaufsteuerung: verbindet Taster, Fernseher (CEC), YouTube-Abfrage und mpv.

Zustände:

    RUHE ──Taste──► START: TV-Zustand merken, TV an, Pi als Quelle, „Bitte warten …“,
                           gleichzeitig YouTube abfragen
    START ──live──► WIEDERGABE
    START ──nicht live / kein Netz / Fehler──► HINWEIS (Tafel, 30 s)
    HINWEIS ──Zeit um oder Taste──► FREIGEBEN ──► RUHE
    WIEDERGABE ──Taste──► FREIGEBEN ──► RUHE
    WIEDERGABE ──Stream bricht ab──► NEUVERBINDEN ──live──► WIEDERGABE
                                                  └─beendet──► Tafel „beendet“ ──► FREIGEBEN
    jederzeit ──Nutzer schaltet am TV um / TV aus──► mpv beenden, TV NICHT anfassen ──► RUHE

FREIGEBEN heißt: Standby, wenn der Fernseher vorher aus war. War er schon an,
wird nur der Eingang freigegeben (einstellbar).

Tastendrücke während START werden ignoriert: Der Fernseher braucht einige Sekunden,
bis er ein Bild zeigt, und ein zweiter, unsicherer Druck soll nichts abbrechen.
"""

from __future__ import annotations

import asyncio
import contextlib
import enum
import logging
import math
import time
from dataclasses import dataclass, field
from typing import Awaitable, Callable

from .config import Config
from .schedule import describe_start
from .screens import Screen, Screens
from .stream import PlayTarget, ResolveResult, Status

log = logging.getLogger(__name__)


class State(enum.Enum):
    IDLE = "Ruhe"
    STARTING = "Start"
    PLAYING = "Wiedergabe"
    RECONNECTING = "Neuverbinden"
    WAITING = "Warten auf Beginn"
    NOTICE = "Hinweis"
    STOPPING = "Beenden"


class Outcome(enum.Enum):
    DONE = "fertig"
    BUTTON = "Taste"
    ABORTED = "abgebrochen"


@dataclass
class Session:
    stop_requested: asyncio.Event = field(default_factory=asyncio.Event)
    aborted: asyncio.Event = field(default_factory=asyncio.Event)
    abort_reason: str = ""
    tv_was_on: bool = False


STATUS_SCREENS = {
    Status.NOT_LIVE: "not_live",
    Status.NO_NETWORK: "no_network",
    Status.ERROR: "error",
}


class App:
    def __init__(self, cfg: Config, player, cec, resolver, screens: Screens,
                 clock: Callable[[], float] = time.monotonic, schedule=None,
                 wallclock: Callable[[], float] = time.time):
        self.cfg = cfg
        self.player = player
        self.cec = cec
        self.resolver = resolver
        self.screens = screens
        self.clock = clock
        self.schedule = schedule      # sucht angekündigte Übertragungen (optional)
        self.wallclock = wallclock    # echte Uhrzeit für Startzeiten
        self._state = State.IDLE
        self._session: Session | None = None
        self._session_task: asyncio.Task | None = None
        self._last_press = float("-inf")
        self._press_busy = False
        self._shutting_down = False

    # ------------------------------------------------------------------ Zustand

    @property
    def state(self) -> State:
        return self._state

    def _set_state(self, state: State) -> None:
        if state is not self._state:
            log.info("Zustand: %s → %s", self._state.value, state.value)
            self._state = state

    @property
    def session_task(self) -> asyncio.Task | None:
        return self._session_task

    # ------------------------------------------------------------------ Eingänge

    def press(self) -> None:
        """Tastendruck (vom GPIO-Taster oder per Signal SIGUSR1)."""
        now = self.clock()
        if now - self._last_press < self.cfg.button.lockout:
            log.info("Tastendruck ignoriert (Sperrzeit)")
            return
        self._last_press = now
        state = self._state
        log.info("Tastendruck im Zustand %s", state.value)
        if state is State.IDLE:
            self._session_task = asyncio.create_task(self._run_session(), name="session")
        elif state is State.PLAYING:
            if not self._press_busy:
                asyncio.create_task(self._press_while_playing(), name="press")
        elif state in (State.NOTICE, State.RECONNECTING, State.WAITING) and self._session is not None:
            self._session.stop_requested.set()
        else:
            log.info("Tastendruck in diesem Zustand ohne Wirkung")

    def on_cec_event(self, kind: str, data: dict) -> None:
        """Meldung vom Fernseher: Nutzer hat umgeschaltet (source_lost) oder ausgeschaltet (tv_standby)."""
        session = self._session
        if session is None:
            return
        log.info("Fernseher meldet %s %s – beende Wiedergabe, Fernseher bleibt unberührt", kind, data)
        session.abort_reason = kind
        session.aborted.set()

    async def _press_while_playing(self) -> None:
        self._press_busy = True
        try:
            session = self._session
            if session is None:
                return
            if self.cfg.cec.smart_press and self.cec.available:
                # Zeigt der Fernseher den Pi überhaupt noch? Wenn nicht, ist der Druck
                # als "Gottesdienst anzeigen" gemeint und nicht als "aus".
                power = await self.cec.tv_power()
                if self._session is not session or self._state is not State.PLAYING:
                    return
                if power is None:
                    # Fernseher antwortet nicht (kein CEC): Druck heißt einfach "aus".
                    session.stop_requested.set()
                    return
                if power in ("standby", "to_standby"):
                    log.info("Fernseher ist aus – schalte wieder ein, Wiedergabe läuft weiter")
                    await self.cec.power_on_and_select(power)
                    return
                if not self.cfg.cec.smart_press_query:
                    session.stop_requested.set()
                    return
                other = await self.cec.query_active_source()
                if self._session is not session or self._state is not State.PLAYING:
                    return
                if other and other != self.cec.phys_addr:
                    log.info("Fernseher zeigt eine andere Quelle (%s) – schalte zurück auf den Pi", other)
                    await self.cec.assert_active_source()
                    return
            session.stop_requested.set()
        except Exception:  # noqa: BLE001
            log.exception("Fehler beim Tastendruck während der Wiedergabe")
            if self._session is not None:
                self._session.stop_requested.set()
        finally:
            self._press_busy = False

    # ------------------------------------------------------------------ Hilfen

    async def _wait(self, session: Session, awaitable: Awaitable) -> tuple[Outcome, object]:
        """Wartet auf awaitable, bricht aber bei Tastendruck oder Abbruch vom Fernseher ab."""
        task = asyncio.ensure_future(awaitable)
        stop = asyncio.create_task(session.stop_requested.wait())
        abort = asyncio.create_task(session.aborted.wait())
        try:
            await asyncio.wait({task, stop, abort}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for helper in (stop, abort):
                helper.cancel()
        if session.aborted.is_set() or session.stop_requested.is_set():
            if not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
            return (Outcome.ABORTED if session.aborted.is_set() else Outcome.BUTTON), None
        return Outcome.DONE, task.result()

    async def _open_player(self) -> None:
        await self.player.start()
        await self.player.show_screen(self.screens.get("wait"))

    async def _ensure_player(self) -> None:
        if not self.player.running:
            await self.player.stop()
            await self.player.start()

    # ------------------------------------------------------------------ Sitzung

    async def _run_session(self) -> None:
        session = self._session = Session()
        release = True
        self._set_state(State.STARTING)
        # YouTube sofort abfragen; das dauert am längsten.
        resolve_task = asyncio.create_task(self.resolver.resolve(), name="resolve")
        # Gleichzeitig nach angekündigten Übertragungen suchen (falls gerade nichts läuft)
        schedule_task = (asyncio.create_task(self.schedule.next_start(), name="schedule")
                         if self.schedule is not None else None)
        try:
            async def switch_tv_on() -> None:
                # Erst merken, ob der Fernseher schon an war, dann einschalten.
                power = await self.cec.tv_power()
                session.tv_was_on = power == "on"
                # Bei Standby wird gewartet, bis der Fernseher ganz an ist (Metz: ca. 30 s).
                # Tafel und Stream kommen erst danach, damit nichts "ins Leere" läuft.
                await self.cec.power_on_and_select(power)

            results = await asyncio.gather(self._open_player(), switch_tv_on(), return_exceptions=True)
            for result in results:
                if isinstance(result, BaseException):
                    raise result
            if self.cec.take_hdmi_reconnected():
                # Die HDMI-Verbindung war beim Hochfahren weg. Danach liefert der Pi oft
                # kein Bild mehr, und der Fernseher bleibt auf seinem Programm. Deshalb
                # die Bildausgabe neu starten und den Pi-Eingang erneut wählen.
                log.info("HDMI-Verbindung war beim Einschalten weg – starte Bildausgabe neu")
                await self.player.stop()
                await self._open_player()
                await self.cec.assert_active_source()
                self.cec.schedule_reassert(5.0)
            outcome, result = await self._wait(session, resolve_task)
            if outcome is Outcome.ABORTED:
                release = False
                return
            release = await self._handle_result(session, result, schedule_task)
        except asyncio.CancelledError:
            release = False
            raise
        except Exception:  # noqa: BLE001 - Sitzung immer sauber beenden
            log.exception("Fehler in der Sitzung")
        finally:
            for task in (resolve_task, schedule_task):
                if task is not None and not task.done():
                    task.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await task
            self._set_state(State.STOPPING)
            with contextlib.suppress(Exception):
                await self.player.stop()
            if release and not self._shutting_down:
                with contextlib.suppress(Exception):
                    await self.cec.release(session.tv_was_on)
            else:
                self.cec.end_session()
            self._session = None
            self._set_state(State.IDLE)
            log.info("Sitzung beendet")

    async def _handle_result(self, session: Session, result: ResolveResult,
                             schedule_task: asyncio.Task | None = None) -> bool:
        """Liefert True, wenn der Fernseher am Ende freigegeben werden soll."""
        timing = self.cfg.timing
        if result.status is Status.LIVE and result.target is not None:
            return await self._play(session, result.target)
        if result.status is not Status.NOT_LIVE:
            return await self._notice(session, STATUS_SCREENS.get(result.status, "error"),
                                      timing.notice_duration)

        # Keine Übertragung: Ist eine angekündigt?
        now = self.wallclock()
        if result.upcoming and (result.next_start is None or result.next_start <= now) \
                and timing.wait_before_start > 0:
            # Die /live-Seite zeigt auf eine angekündigte Übertragung, deren Beginn schon
            # erreicht ist (YouTube nennt dann oft keine Zeit mehr): Sie beginnt verspätet.
            if schedule_task is not None and not schedule_task.done():
                schedule_task.cancel()
            log.info("Angekündigte Übertragung ist überfällig – warte auf den verspäteten Beginn")
            return await self._wait_for_start(session, now)
        next_start = result.next_start
        if next_start is not None and schedule_task is not None and not schedule_task.done():
            schedule_task.cancel()  # /live kennt den Termin schon, Liste nicht nötig
        if next_start is None and schedule_task is not None:
            outcome, value = await self._wait(session, schedule_task)
            if outcome is Outcome.ABORTED:
                return False
            if outcome is Outcome.BUTTON:
                return True
            next_start = value
        if next_start is not None:
            until_start = next_start - now
            if (timing.wait_before_start > 0 and until_start <= timing.wait_before_start * 60
                    and -until_start <= timing.wait_after_start * 60):
                return await self._wait_for_start(session, next_start)
            if until_start > 0:
                screen = await asyncio.to_thread(
                    self.screens.custom, "not_live_next", wann=describe_start(next_start, now))
                return await self._notice(session, screen, timing.notice_duration)
        return await self._notice(session, "not_live", timing.notice_duration)

    async def _notice(self, session: Session, kind: str | Screen, duration: float) -> bool:
        self._set_state(State.NOTICE)
        await self._ensure_player()
        screen = kind if isinstance(kind, Screen) else self.screens.get(kind)
        await self.player.show_screen(screen)
        outcome, _ = await self._wait(session, asyncio.sleep(duration))
        return outcome is not Outcome.ABORTED

    async def _wait_for_start(self, session: Session, start: float) -> bool:
        """Übertragung beginnt bald: Hinweis zeigen, Fernseher anlassen, von selbst starten."""
        timing = self.cfg.timing
        self._set_state(State.WAITING)
        log.info("Übertragung beginnt %s – warte darauf", describe_start(start, self.wallclock()))
        shift = 0
        while True:
            now = self.wallclock()
            minutes = math.ceil((start - now) / 60)
            if minutes >= 2:
                values = {"uhrzeit": time.strftime("%H:%M", time.localtime(start)), "minuten": str(minutes)}
                screen = await asyncio.to_thread(self.screens.custom, "waiting", shift, **values)
            else:
                screen = await asyncio.to_thread(self.screens.custom, "waiting_soon", shift)
            shift += 1
            await self._ensure_player()
            await self.player.show_screen(screen)

            interval = timing.wait_poll_interval if start - now > 180 else min(20.0, timing.wait_poll_interval)
            outcome, _ = await self._wait(session, asyncio.sleep(interval))
            if outcome is not Outcome.DONE:
                return outcome is Outcome.BUTTON
            outcome, result = await self._wait(session, self.resolver.resolve())
            if outcome is not Outcome.DONE:
                return outcome is Outcome.BUTTON
            assert isinstance(result, ResolveResult)
            if result.status is Status.LIVE and result.target is not None:
                log.info("Übertragung hat begonnen")
                return await self._play(session, result.target)
            if result.next_start and result.next_start > self.wallclock():
                start = result.next_start  # Beginn wurde nach hinten verschoben
            if self.wallclock() - start > timing.wait_after_start * 60:
                log.info("Übertragung hat nicht begonnen – gebe auf")
                return await self._notice(session, "not_live", timing.notice_duration)

    async def _play(self, session: Session, target: PlayTarget) -> bool:
        timing = self.cfg.timing
        attempts = 0
        while True:
            await self.player.play(target)
            self._set_state(State.PLAYING)
            started = self.clock()
            outcome, reason = await self._wait(session, self.player.wait_ended())
            if outcome is Outcome.BUTTON:
                return True
            if outcome is Outcome.ABORTED:
                return False
            log.warning("Wiedergabe von selbst beendet: %s", reason)
            if self.clock() - started > 300:
                attempts = 0  # lief eine Weile stabil
            if not target.live and reason == "eof":
                return await self._notice(session, "ended", timing.ended_duration)

            # Prüfen, ob der Stream noch läuft, und ggf. neu verbinden.
            self._set_state(State.RECONNECTING)
            await self._ensure_player()
            await self.player.show_screen(self.screens.get("reconnect"))
            deadline = self.clock() + timing.reconnect_window
            while True:
                outcome, result = await self._wait(session, self.resolver.resolve())
                if outcome is Outcome.BUTTON:
                    return True
                if outcome is Outcome.ABORTED:
                    return False
                assert isinstance(result, ResolveResult)
                if result.status is Status.LIVE and result.target is not None:
                    attempts += 1
                    if attempts > timing.max_reconnects:
                        log.error("Zu viele Abbrüche hintereinander – gebe auf")
                        # Endet der Stream immer wieder regulär, ist er vermutlich vorbei.
                        kind = "ended" if reason == "eof" else "error"
                        duration = timing.ended_duration if reason == "eof" else timing.notice_duration
                        return await self._notice(session, kind, duration)
                    target = result.target
                    break
                if result.status is Status.NOT_LIVE:
                    return await self._notice(session, "ended", timing.ended_duration)
                if self.clock() >= deadline:
                    kind = "no_network" if result.status is Status.NO_NETWORK else "error"
                    return await self._notice(session, kind, timing.notice_duration)
                outcome, _ = await self._wait(session, asyncio.sleep(timing.reconnect_interval))
                if outcome is Outcome.BUTTON:
                    return True
                if outcome is Outcome.ABORTED:
                    return False

    # ------------------------------------------------------------------ Lebenszyklus

    async def run(self, stop_event: asyncio.Event) -> None:
        await self.cec.start()
        log.info("Bereit – warte auf Tastendruck")
        await stop_event.wait()
        await self.shutdown()

    async def shutdown(self) -> None:
        log.info("Programm wird beendet")
        self._shutting_down = True
        task = self._session_task
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        with contextlib.suppress(Exception):
            await self.player.stop()
        await self.cec.close()
