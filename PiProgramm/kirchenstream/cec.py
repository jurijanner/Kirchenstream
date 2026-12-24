"""Steuerung des Fernsehers über HDMI-CEC mit 'cec-ctl' (Paket v4l-utils).

cec-ctl spricht direkt mit dem CEC-Treiber des Kernels (/dev/cec0). Anders als
cec-client (libcec) sendet es nur genau die Befehle, die wir ausdrücklich
aufrufen. Das ist wichtig: Der Pi darf den Fernseher nie von sich aus einschalten.

Zwei Teile:
- Befehle (Einschalten, Quelle wählen, Standby, Abfragen) als kurze cec-ctl-Aufrufe.
- Ein dauerhaft laufendes 'cec-ctl --monitor', das mithört, was der Fernseher
  sendet: z. B. dass der Nutzer mit der Fernbedienung auf den Sat-Tuner umschaltet
  oder den Fernseher ausschaltet.
"""

from __future__ import annotations

import asyncio
import collections
import contextlib
import logging
import os
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .config import CecConfig

log = logging.getLogger(__name__)

INVALID_PA = "f.f.f.f"
_PA = r"[0-9a-f]\.[0-9a-f]\.[0-9a-f]\.[0-9a-f]"
INFO_PA_RE = re.compile(rf"Physical Address\s*:\s*({_PA})", re.IGNORECASE)
EVENT_PA_RE = re.compile(rf"\bPA:\s*({_PA})", re.IGNORECASE)
PA_RE = re.compile(rf"({_PA})", re.IGNORECASE)
HEADER_RE = re.compile(r"^\s*(Received|Transmitted|Transmit)\b.*?\((\d+) to (\d+)\):\s*([A-Z][A-Z0-9_]+)")
PARAM_RE = re.compile(r"^\s+([A-Za-z][\w-]*):\s*(.*?)\s*$")
POWER_RE = re.compile(r"pwr-state:\s*[^()\n]*\(0x0*([0-3])\)", re.IGNORECASE)

POWER_STATES = {"0": "on", "1": "standby", "2": "to_on", "3": "to_standby"}

TV = 0
BROADCAST = 15
# Meldungen des Fernsehers, die er nur im eingeschalteten Zustand schickt
TV_ON_OPCODES = {
    "ACTIVE_SOURCE", "ROUTING_CHANGE", "SET_STREAM_PATH", "REQUEST_ACTIVE_SOURCE",
    "GIVE_OSD_NAME", "GIVE_DEVICE_VENDOR_ID", "GET_CEC_VERSION", "MENU_REQUEST",
    "USER_CONTROL_PRESSED", "USER_CONTROL_RELEASED",
}


@dataclass
class CecMessage:
    received: bool
    initiator: int
    destination: int
    opcode: str
    params: dict[str, str] = field(default_factory=dict)

    def phys_addr(self, key: str = "phys-addr") -> str | None:
        match = PA_RE.search(self.params.get(key, ""))
        return match.group(1).lower() if match else None


@dataclass
class PhysAddrEvent:
    phys_addr: str


class MonitorParser:
    """Wandelt die Textausgabe von 'cec-ctl --monitor' in Nachrichten um.

    Beispiel einer Nachricht in der Ausgabe:
        Received from TV to all (0 to 15): ACTIVE_SOURCE (0x82):
            phys-addr: 0.0.0.0
    Die Parameterzeilen sind eingerückt und folgen direkt auf die Kopfzeile.
    """

    def __init__(self) -> None:
        self._current: CecMessage | None = None

    def feed(self, line: str) -> list[CecMessage | PhysAddrEvent]:
        out: list[CecMessage | PhysAddrEvent] = []
        header = HEADER_RE.search(line)
        if header:
            out.extend(self.flush())
            direction, initiator, destination, opcode = header.groups()
            self._current = CecMessage(direction == "Received", int(initiator), int(destination), opcode)
            return out
        param = PARAM_RE.match(line)
        if param and self._current is not None:
            self._current.params[param.group(1).lower()] = param.group(2)
            return out
        out.extend(self.flush())
        event = EVENT_PA_RE.search(line)
        if event and "event" in line.lower():
            out.append(PhysAddrEvent(event.group(1).lower()))
        return out

    def flush(self) -> list[CecMessage | PhysAddrEvent]:
        if self._current is None:
            return []
        msg, self._current = self._current, None
        return [msg]


def _read_pty(fd: int, loop: asyncio.AbstractEventLoop, lines: asyncio.Queue) -> None:
    """Liest Zeilen aus dem Pseudo-Terminal (in eigenem Thread) und reicht sie weiter.

    Endet der Kindprozess, liefert read() einen Fehler (EIO); dann kommt None als Ende.
    """
    buf = b""
    try:
        while True:
            try:
                chunk = os.read(fd, 4096)
            except OSError:
                break
            if not chunk:
                break
            buf += chunk
            *complete, buf = buf.split(b"\n")
            for line in complete:
                loop.call_soon_threadsafe(lines.put_nowait, line.rstrip(b"\r"))
    finally:
        os.close(fd)
        try:
            loop.call_soon_threadsafe(lines.put_nowait, None)
        except RuntimeError:
            pass  # Ereignisschleife schon beendet


def parse_power(text: str) -> str | None:
    match = POWER_RE.search(text)
    return POWER_STATES.get(match.group(1)) if match else None


EventCallback = Callable[[str, dict], None]


class CecController:
    """Fernsehersteuerung über cec-ctl."""

    def __init__(self, cfg: CecConfig, on_event: EventCallback):
        self.cfg = cfg
        self.on_event = on_event
        # Optional: bekommt jede empfangene Nachricht (für die Abnahme)
        self.on_message: Callable[[CecMessage], None] | None = None
        self.phys_addr: str | None = None
        self.available = False
        self.session_active = False
        self._we_are_active = False
        self._grace_until = 0.0
        self._querying = False  # eigene Abfrage läuft: Antworten sind kein Umschalten
        # Letzte gültige Adresse: Beim Ein-/Ausschalten des Fernsehers fällt die
        # Adresse kurz weg (f.f.f.f), Meldungen an "uns" sollen trotzdem erkannt werden.
        self._last_valid_pa: str | None = None
        self._pa_valid = asyncio.Event()
        self._pa_invalid_since: float | None = None
        self._pa_valid_since = 0.0
        self._last_power_on = 0.0        # Zeitpunkt der letzten Meldung "an" vom Fernseher
        self._booting = False
        # Letzter bekannter Zustand des Fernsehers aus seinen eigenen Meldungen. Hilft,
        # wenn er auf die Zustandsabfrage nicht antwortet (Metz nach dem Hochfahren).
        self._power_hint: str | None = None
        # HDMI war während des Hochfahrens kurz weg: Bildausgabe sollte neu starten
        self.hdmi_reconnected = False
        self._lock = asyncio.Lock()
        self._monitor_task: asyncio.Task | None = None
        self._side_tasks: set[asyncio.Task] = set()
        self._waiters: list[tuple[Callable[[CecMessage], bool], asyncio.Future]] = []

    # ------------------------------------------------------------------ Grundlagen

    @property
    def phys_addr_valid(self) -> bool:
        return bool(self.phys_addr) and self.phys_addr != INVALID_PA

    async def _run(self, *args: str) -> tuple[int, str]:
        cmd = [self.cfg.cec_ctl, "-d", self.cfg.device, *args]
        async with self._lock:
            try:
                proc = await asyncio.create_subprocess_exec(
                    *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT
                )
            except OSError as exc:
                log.error("cec-ctl nicht ausführbar: %s", exc)
                return -1, ""
            try:
                out, _ = await asyncio.wait_for(proc.communicate(), timeout=self.cfg.command_timeout)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
                log.warning("cec-ctl %s: Zeitüberschreitung", " ".join(args))
                return -1, ""
        text = out.decode(errors="replace")
        if proc.returncode != 0:
            log.warning("cec-ctl %s fehlgeschlagen (Exit-Code %s): %s",
                        " ".join(args), proc.returncode, text.strip().splitlines()[-1:] or "")
        else:
            log.debug("cec-ctl %s → %s", " ".join(args), text.strip().replace("\n", " | ")[:300])
        return proc.returncode, text

    async def start(self) -> None:
        if not self.cfg.enabled:
            log.info("CEC ist in der Konfiguration abgeschaltet")
            return
        if not Path(self.cfg.device).exists():
            log.warning("CEC-Gerät %s fehlt – Fernsehersteuerung nicht verfügbar", self.cfg.device)
            return
        # Als Abspielgerät anmelden. Das sendet nur "Report Physical Address",
        # was keinen Fernseher einschaltet oder umschaltet.
        rc, out = await self._run("--playback", "--osd-name", self.cfg.osd_name)
        if rc != 0:
            log.warning("CEC-Anmeldung fehlgeschlagen – Fernsehersteuerung nicht verfügbar")
            return
        self._update_pa_from_info(out)
        self.available = True
        log.info("CEC bereit (physische Adresse %s)", self.phys_addr or "unbekannt")
        self._monitor_task = asyncio.create_task(self._monitor_loop(), name="cec-monitor")

    async def close(self) -> None:
        tasks = [t for t in [self._monitor_task, *self._side_tasks] if t]
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task

    def _set_pa(self, pa: str) -> None:
        if pa != self.phys_addr:
            log.info("Physische HDMI-Adresse: %s → %s", self.phys_addr or "unbekannt", pa)
        self.phys_addr = pa
        if pa != INVALID_PA:
            if self._pa_invalid_since is not None and self._booting:
                self.hdmi_reconnected = True
            if self._pa_invalid_since is not None or not self._pa_valid.is_set():
                self._pa_valid_since = time.monotonic()
            self._last_valid_pa = pa
            self._pa_invalid_since = None
            self._pa_valid.set()
        else:
            self._pa_valid.clear()
            self._power_hint = "standby"  # HDMI weg: Fernseher aus oder fährt hoch
            if self._pa_invalid_since is None:
                self._pa_invalid_since = time.monotonic()
                if self.session_active:
                    self._spawn(self._watch_hpd_lost())

    def _our_pa(self) -> str | None:
        return self.phys_addr if self.phys_addr_valid else self._last_valid_pa

    async def _watch_hpd_lost(self) -> None:
        """Adresse bleibt weg = Fernseher wurde ausgeschaltet (viele senden kein "Standby")."""
        while self.session_active and self._pa_invalid_since is not None:
            start = max(self._pa_invalid_since, self._grace_until)
            if time.monotonic() - start >= self.cfg.hpd_lost_delay:
                log.info("HDMI-Verbindung seit %.0f s weg – Fernseher ist vermutlich aus",
                         self.cfg.hpd_lost_delay)
                self._we_are_active = False
                self.on_event("tv_standby", {"reason": "hdmi"})
                return
            await asyncio.sleep(0.5)

    def _update_pa_from_info(self, text: str) -> None:
        match = INFO_PA_RE.search(text)
        if match:
            self._set_pa(match.group(1).lower())

    async def refresh_phys_addr(self) -> None:
        rc, out = await self._run()
        if rc == 0:
            self._update_pa_from_info(out)

    def _spawn(self, coro) -> None:
        task = asyncio.create_task(coro)
        self._side_tasks.add(task)
        task.add_done_callback(self._side_tasks.discard)

    # ------------------------------------------------------------------ Mithören

    async def _monitor_loop(self) -> None:
        backoff = 1.0
        loop = asyncio.get_running_loop()
        while True:
            binary = self.cfg.cec_ctl_monitor if Path(self.cfg.cec_ctl_monitor).exists() else self.cfg.cec_ctl
            cmd = [binary, "-d", self.cfg.device, "--monitor"]
            # Ausgabe über ein Pseudo-Terminal: Dann schreibt cec-ctl jede Zeile sofort
            # (in eine Pipe würde es puffern; stdbuf wirkt bei Programmen mit
            # Sonderrechten nicht). stdin bleibt eine offene Leitung.
            master, slave = os.openpty()
            lines: asyncio.Queue = asyncio.Queue()
            try:
                proc = await asyncio.create_subprocess_exec(
                    *cmd, stdin=asyncio.subprocess.PIPE, stdout=slave, stderr=slave
                )
            except OSError as exc:
                os.close(master)
                os.close(slave)
                log.error("CEC-Monitor nicht startbar: %s", exc)
                await asyncio.sleep(30)
                continue
            os.close(slave)
            threading.Thread(target=_read_pty, args=(master, loop, lines), daemon=True).start()
            parser = MonitorParser()
            started = time.monotonic()
            recent: collections.deque[str] = collections.deque(maxlen=6)
            try:
                while True:
                    try:
                        raw = await asyncio.wait_for(lines.get(), timeout=0.3)
                    except asyncio.TimeoutError:
                        items = parser.flush()
                    else:
                        if raw is None:
                            break
                        text = raw.decode(errors="replace")
                        recent.append(text)
                        items = parser.feed(text)
                    for item in items:
                        self._handle(item)
            finally:
                if proc.returncode is None:
                    proc.kill()
                await proc.wait()
            if time.monotonic() - started > 60:
                backoff = 1.0
            log.warning("CEC-Monitor beendet (Exit-Code %s), Neustart in %.0f s. Letzte Ausgabe: %s",
                        proc.returncode, backoff, " | ".join(recent) or "(keine)")
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 30)

    def _handle(self, item: CecMessage | PhysAddrEvent) -> None:
        if isinstance(item, PhysAddrEvent):
            self._set_pa(item.phys_addr)
            return
        msg = item
        if not msg.received:
            return
        level = logging.DEBUG if msg.opcode.startswith("VENDOR_") else logging.INFO
        log.log(level, "CEC empfangen: %s von %d an %d %s", msg.opcode, msg.initiator, msg.destination,
                msg.params or "")
        if self.on_message is not None:
            self.on_message(msg)
        for predicate, fut in list(self._waiters):
            if not fut.done() and predicate(msg):
                fut.set_result(msg)

        op = msg.opcode
        if msg.initiator == TV:
            if op == "REPORT_POWER_STATUS":
                state = parse_power("pwr-state: " + msg.params.get("pwr-state", ""))
                if state:
                    self._power_hint = state
                if state == "on":
                    self._last_power_on = time.monotonic()
            elif op == "STANDBY":
                self._power_hint = "standby"
            elif op in TV_ON_OPCODES:
                self._power_hint = "on"  # solche Meldungen schickt nur ein eingeschalteter Fernseher
        if op == "STANDBY":
            if self.session_active:
                self._we_are_active = False
                self.on_event("tv_standby", {"initiator": msg.initiator})
        elif op == "REQUEST_ACTIVE_SOURCE":
            if self.session_active and self._we_are_active:
                self._spawn(self.assert_active_source())
        elif op in ("ACTIVE_SOURCE", "SET_STREAM_PATH", "ROUTING_CHANGE", "ROUTING_INFORMATION"):
            pa = msg.phys_addr("new-phys-addr" if op == "ROUTING_CHANGE" else "phys-addr")
            if pa is None or not self.session_active:
                return
            if op == "ACTIVE_SOURCE" and self._querying:
                return  # Antwort auf unsere eigene Abfrage, wird dort ausgewertet
            if pa == self._our_pa():
                if op == "SET_STREAM_PATH":  # Fernseher wählt uns aus: bestätigen
                    self._spawn(self.assert_active_source())
                return
            if time.monotonic() < self._grace_until:
                log.info("Quellwechsel zu %s kurz nach dem Einschalten – schalte erneut auf den Pi", pa)
                self._spawn(self.assert_active_source())
                return
            self._we_are_active = False
            self.on_event("source_lost", {"opcode": op, "phys_addr": pa})

    async def _send_and_wait(self, predicate: Callable[[CecMessage], bool], timeout: float,
                             *args: str, done_in_output: Callable[[str], bool] | None = None
                             ) -> tuple[str, CecMessage | None]:
        """Sendet einen Befehl und wartet auf eine passende Antwort im Monitor.

        Steht die Antwort schon in der Ausgabe von cec-ctl, oder hat niemand den
        Befehl bestätigt (z. B. Monitor ohne CEC), wird nicht weiter gewartet.
        """
        fut = asyncio.get_running_loop().create_future()
        entry = (predicate, fut)
        self._waiters.append(entry)
        try:
            rc, out = await self._run(*args)
            if done_in_output and done_in_output(out):
                return out, None
            if rc != 0 or "nack" in out.lower():
                return out, None
            try:
                return out, await asyncio.wait_for(asyncio.shield(fut), timeout)
            except asyncio.TimeoutError:
                return out, None
        finally:
            self._waiters.remove(entry)
            if not fut.done():
                fut.cancel()

    # ------------------------------------------------------------------ Abfragen

    async def tv_power(self, quiet: bool = False) -> str | None:
        """Fragt den Ein/Aus-Zustand des Fernsehers ab: on, standby, to_on, to_standby oder None."""
        if not self.available:
            return None

        def is_reply(m: CecMessage) -> bool:
            return m.opcode == "REPORT_POWER_STATUS" and m.initiator == TV

        state = None
        for attempt in range(2):
            # Ein zweiter Versuch, falls der Fernseher gerade beschäftigt ist (z. B. kurz
            # nach dem Hochfahren). Sonst würde "an" fälschlich als "aus" gewertet.
            if attempt:
                await asyncio.sleep(1)
            out, msg = await self._send_and_wait(
                is_reply, 2.0, "-t", str(TV), "--give-device-power-status",
                done_in_output=lambda text: parse_power(text) is not None)
            state = parse_power(out)
            if state is None and msg is not None:
                state = parse_power("pwr-state: " + msg.params.get("pwr-state", ""))
            if state is not None or quiet:
                break
        if state is not None:
            self._power_hint = state
        elif not quiet and self._power_hint is not None:
            log.info("Fernseher antwortet nicht – letzter bekannter Zustand: %s", self._power_hint)
            return self._power_hint
        log.log(logging.DEBUG if quiet else logging.INFO, "Fernseher-Zustand: %s", state or "unbekannt")
        return state

    async def query_active_source(self, timeout: float = 2.0) -> str | None:
        """Fragt, welches Gerät gerade angezeigt wird. Liefert dessen Adresse oder None."""
        if not self.available:
            return None

        def is_reply(m: CecMessage) -> bool:
            return m.opcode == "ACTIVE_SOURCE"

        self._querying = True
        try:
            _, msg = await self._send_and_wait(is_reply, timeout, "-t", str(BROADCAST),
                                               "--request-active-source")
        finally:
            self._querying = False
        return msg.phys_addr() if msg else None

    # ------------------------------------------------------------------ Aktionen

    async def assert_active_source(self) -> None:
        """Meldet den Pi als aktive Quelle: Der Fernseher schaltet auf seinen Eingang."""
        if not self.available:
            return
        if not self.phys_addr_valid:
            await self.refresh_phys_addr()
        if not self.phys_addr_valid:
            log.warning("Keine gültige HDMI-Adresse – kann den Eingang nicht wählen")
            return
        await self._run("-t", str(BROADCAST), "--active-source", f"phys-addr={self.phys_addr}")
        self._we_are_active = True

    async def power_on_and_select(self, initial_power: str | None = None) -> None:
        """Schaltet den Fernseher ein und wählt den Pi als Quelle (One Touch Play).

        initial_power: Zustand vor dem Einschalten. War er "standby", wird gewartet,
        bis der Fernseher wirklich an ist – während des Hochfahrens trennen manche
        Geräte kurz die HDMI-Verbindung, das darf nicht als "ausgeschaltet" gelten.
        """
        if not self.available:
            return
        self.session_active = True
        booting = initial_power in ("standby", "to_on", "to_standby")
        self._grace_until = time.monotonic() + self.cfg.grace_period + (
            self.cfg.boot_timeout if booting else self.cfg.pa_wait)
        await self.refresh_phys_addr()
        if self.phys_addr_valid:
            await self._run("-t", str(TV), "--image-view-on")
        else:
            # Ohne gültige Adresse ist der Pi nicht angemeldet. Als "nicht registriertes
            # Gerät" (15) darf er dem Fernseher trotzdem "Einschalten" schicken.
            log.warning("HDMI-Adresse ungültig – versuche Einschalten als unregistriertes Gerät")
            await self._run("--from", str(BROADCAST), "-t", str(TV), "--image-view-on")
        await asyncio.sleep(self.cfg.power_on_delay)
        if booting:
            await self._wait_until_on()
        # Viele Fernseher trennen beim Hochfahren kurz die HDMI-Verbindung (Adresse
        # f.f.f.f). Erst wenn sie wieder gültig ist, kann der Pi als Quelle gewählt werden.
        self._grace_until = time.monotonic() + self.cfg.grace_period + self.cfg.pa_wait
        if not self.phys_addr_valid:
            await self.refresh_phys_addr()
        if not self.phys_addr_valid:
            log.info("Warte auf HDMI-Verbindung zum Fernseher …")
            try:
                await asyncio.wait_for(self._pa_valid.wait(), timeout=self.cfg.pa_wait)
            except asyncio.TimeoutError:
                await self.refresh_phys_addr()
        await self.assert_active_source()
        self._grace_until = time.monotonic() + self.cfg.grace_period
        self._spawn(self._reassert_later(5.0))

    async def _wait_until_on(self) -> None:
        """Wartet, bis der Fernseher hochgefahren ist.

        Als "an" gilt: Er meldet "on" (auf Nachfrage oder von selbst), oder die
        HDMI-Verbindung war beim Hochfahren weg und steht seit 2 s wieder
        (Metz: antwortet danach eine Weile nicht auf Nachfragen).
        """
        log.info("Warte, bis der Fernseher hochgefahren ist …")
        start = time.monotonic()
        self._booting = True
        self.hdmi_reconnected = False
        try:
            while time.monotonic() - start < self.cfg.boot_timeout:
                if self._last_power_on > start:
                    reason = "meldet \"an\""
                    break
                if (self.hdmi_reconnected and self.phys_addr_valid
                        and time.monotonic() - self._pa_valid_since >= 2):
                    reason = "HDMI-Verbindung wieder da"
                    break
                if self.phys_addr_valid and await self.tv_power(quiet=True) == "on":
                    reason = "meldet \"an\""
                    break
                await asyncio.sleep(1)
            else:
                log.warning("Fernseher meldet nach %.0f s nicht \"an\" – mache trotzdem weiter",
                            self.cfg.boot_timeout)
                return
            log.info("Fernseher ist an (%s, nach %.0f s)", reason,
                     time.monotonic() - start + self.cfg.power_on_delay)
        finally:
            self._booting = False

    def take_hdmi_reconnected(self) -> bool:
        """True, wenn die HDMI-Verbindung beim Einschalten weg war (einmalig abfragen)."""
        value, self.hdmi_reconnected = self.hdmi_reconnected, False
        return value

    def schedule_reassert(self, delay: float = 5.0) -> None:
        self._spawn(self._reassert_later(delay))

    async def _reassert_later(self, delay: float) -> None:
        # Manche Fernseher ignorieren die Quellwahl, solange sie noch hochfahren.
        await asyncio.sleep(delay)
        if self.session_active:
            await self.assert_active_source()

    async def release(self, tv_was_on: bool) -> None:
        """Gibt den Fernseher am Ende einer Sitzung wieder frei."""
        self.session_active = False
        was_active, self._we_are_active = self._we_are_active, False
        if not self.available:
            return
        mode = self.cfg.release_if_tv_was_on if tv_was_on else self.cfg.release_if_tv_was_off
        log.info("Fernseher freigeben (vorher %s): %s", "an" if tv_was_on else "aus", mode)
        if mode == "standby":
            await self._run("-t", str(TV), "--standby")
        elif mode == "inactive_source" and was_active and self.phys_addr_valid:
            await self.send_inactive_source()
        elif mode == "tv_source" and was_active:
            await self.send_tv_source()
        elif mode == "stream_path" and was_active:
            await self.send_stream_path_tv()
        elif mode == "routing_change" and was_active:
            await self.send_routing_to_tv()

    async def send_inactive_source(self) -> None:
        """"Der Pi zeigt nichts mehr" – der Fernseher sucht sich selbst eine Quelle."""
        if self.phys_addr_valid:
            await self._run("-t", str(TV), "--inactive-source", f"phys-addr={self.phys_addr}")

    async def send_tv_source(self) -> None:
        """Meldet den Fernseher (Adresse 0.0.0.0) als aktive Quelle: zurück zum Tuner."""
        await self._run("-t", str(BROADCAST), "--active-source", "phys-addr=0.0.0.0")

    async def send_stream_path_tv(self) -> None:
        """Bittet darum, den Pfad zum Fernseher selbst (0.0.0.0) zu schalten."""
        await self._run("-t", str(BROADCAST), "--set-stream-path", "phys-addr=0.0.0.0")

    async def send_routing_to_tv(self) -> None:
        """Meldet eine Umschaltung vom Pi-Eingang zum Fernseher (0.0.0.0)."""
        own = self._our_pa() or "1.0.0.0"
        await self._run("-t", str(BROADCAST), "--routing-change",
                        f"orig-phys-addr={own},new-phys-addr=0.0.0.0")

    async def send_standby(self) -> None:
        await self._run("-t", str(TV), "--standby")

    def end_session(self) -> None:
        """Sitzung ohne Aktion am Fernseher beenden (z. B. Nutzer hat selbst umgeschaltet)."""
        self.session_active = False
        self._we_are_active = False
