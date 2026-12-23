"""Abnahme am Fernseher der Senioren: führt Schritt für Schritt durch alle Tests.

Aufruf (per SSH, am Fernseher sitzend):
    sudo kirchenstream --abnahme

Ablauf:
  A  Automatische Prüfungen: Dienst, Internet und Geschwindigkeit, YouTube,
     nächste Übertragung, Programme, Temperatur, Fernwartung (Tailscale)
  B  Fernseher-Tests über HDMI-CEC (der Dienst ist dafür kurz angehalten):
     Standby erkennen, Einschalten, Ton, Test-Livestream, Umschalten auf Sat
     erkennen, Zurückholen, Zurückspringen zum Fernsehprogramm, Ausschalten,
     Standby per Fernbedienung erkennen
  C  Gesamttest mit dem Taster am Gehäuse
  D  Bericht speichern; auf Wunsch die passenden Einstellungen übernehmen

Der Bericht enthält alle CEC-Meldungen des Fernsehers. Damit lässt sich später
nachvollziehen, wie sich das Gerät verhält.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import tomllib
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from . import __version__, config
from .cec import CecController, CecMessage
from .schedule import ScheduleFinder, describe_start
from .screens import Screen, render
from .stream import Resolver, Status
from .vlc_player import VlcPlayer

SERVICE = "livestream-button"
DEFAULT_TEST_URL = "https://www.youtube.com/@LofiGirl/live"
REPORT_DIR = Path("/var/lib/kirchenstream")
WORK_DIR = Path("/run/kirchenstream-abnahme")

_TTY = sys.stdout.isatty()


def _color(code: str, text: str) -> str:
    return f"\033[{code}m{text}\033[0m" if _TTY else text


STATUS_COLORS = {"OK": "32", "WARNUNG": "33", "FEHLER": "31", "INFO": "36", "ÜBERSPRUNGEN": "90"}


@dataclass
class Check:
    name: str
    status: str
    detail: str = ""


# ---------------------------------------------------------------- Konfiguration ändern


def set_config_value(text: str, section: str, key: str, value: str) -> str:
    """Setzt key = value im Abschnitt [section] einer TOML-Datei, Kommentare bleiben erhalten.

    Eine vorhandene (auch auskommentierte) Zeile des Schlüssels wird ersetzt,
    sonst wird die Zeile direkt unter der Abschnittsüberschrift eingefügt.
    """
    lines = text.splitlines()
    header = f"[{section}]"
    start = next((i for i, line in enumerate(lines) if line.strip() == header), None)
    new_line = f"{key} = {value}"
    if start is None:
        lines += ["", header, new_line]
        return "\n".join(lines) + "\n"
    end = next((j for j in range(start + 1, len(lines)) if lines[j].lstrip().startswith("[")), len(lines))
    pattern = re.compile(rf"^\s*#?\s*{re.escape(key)}\s*=")
    for j in range(start + 1, end):
        if pattern.match(lines[j]):
            lines[j] = new_line
            break
    else:
        lines.insert(start + 1, new_line)
    return "\n".join(lines) + "\n"


def apply_changes(path: Path, changes: dict[tuple[str, str], str]) -> Path:
    """Schreibt die Änderungen in die Konfiguration (mit Sicherung). Liefert die Sicherung."""
    text = path.read_text() if path.exists() else ""
    for (section, key), value in changes.items():
        text = set_config_value(text, section, key, value)
    config.from_dict(tomllib.loads(text))  # nur gültige Dateien schreiben
    backup = path.with_name(path.name + f".vor-abnahme-{datetime.now():%Y%m%d-%H%M%S}")
    if path.exists():
        shutil.copy2(path, backup)
    path.write_text(text)
    return backup


# ---------------------------------------------------------------- Abnahme


class Abnahme:
    def __init__(self, cfg: config.Config, config_path: Path, test_url: str):
        self.cfg = cfg
        self.config_path = config_path
        self.test_url = test_url
        self.results: list[Check] = []
        self.cec_log: list[str] = []
        self.changes: dict[tuple[str, str], str] = {}
        self.events: asyncio.Queue = asyncio.Queue()
        self.cec: CecController | None = None
        self.player: VlcPlayer | None = None
        self.test_screen: Screen | None = None
        self.started = datetime.now()

    # ------------------------------------------------------------ Ein-/Ausgabe

    def record(self, name: str, status: str, detail: str = "") -> None:
        self.results.append(Check(name, status, detail))
        label = _color(STATUS_COLORS.get(status, "0"), f"[{status}]")
        print(f"  {label} {name}" + (f" – {detail}" if detail else ""))

    @staticmethod
    def heading(text: str) -> None:
        print()
        print(_color("1", f"=== {text} ==="))

    @staticmethod
    async def ask(prompt: str) -> str:
        # Eigener Daemon-Thread statt asyncio.to_thread: Bei Strg+C würde das Programm
        # sonst beim Beenden auf die offene Eingabe warten.
        loop = asyncio.get_running_loop()
        fut = loop.create_future()

        def read() -> None:
            try:
                value: str | None = input(f"  → {prompt} ")
            except (EOFError, OSError):
                value = None  # keine Eingabe mehr möglich (z. B. SSH getrennt)
            loop.call_soon_threadsafe(lambda: fut.done() or fut.set_result(value))

        threading.Thread(target=read, daemon=True).start()
        value = await fut
        if value is None:
            raise RuntimeError("Eingabe beendet – Abnahme abgebrochen")
        return value.strip().lower()

    async def pause(self, prompt: str) -> None:
        await self.ask(f"{prompt} [Enter]")

    async def yes_no(self, prompt: str) -> bool:
        while True:
            answer = await self.ask(f"{prompt} [j/n]")
            if answer in ("j", "ja", "y"):
                return True
            if answer in ("n", "nein"):
                return False

    async def run_cmd(self, *cmd: str, timeout: float = 30) -> tuple[int, str]:
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
            out, _ = await asyncio.wait_for(proc.communicate(), timeout)
            return proc.returncode or 0, out.decode(errors="replace").strip()
        except (OSError, asyncio.TimeoutError) as exc:
            return -1, str(exc)

    # ------------------------------------------------------------ A: automatisch

    async def automatic_checks(self) -> None:
        self.heading("A  Automatische Prüfungen")
        rc, out = await self.run_cmd("systemctl", "is-active", SERVICE)
        self.record("Dienst läuft", "OK" if out == "active" else "FEHLER", out)

        resolver = Resolver(self.cfg.stream)
        if await resolver.network_ok():
            self.record("Verbindung zu YouTube", "OK")
        else:
            self.record("Verbindung zu YouTube", "FEHLER", "keine Verbindung – LAN-Kabel und Router prüfen")

        rc, out = await self.run_cmd(
            "curl", "-o", "/dev/null", "-s", "-w", "%{speed_download}", "--max-time", "15",
            "https://speed.cloudflare.com/__down?bytes=25000000", timeout=25)
        try:
            mbit = float(out) * 8 / 1_000_000
            status = "OK" if mbit >= 8 else ("WARNUNG" if mbit >= 5 else "FEHLER")
            self.record("Internet-Geschwindigkeit", status,
                        f"{mbit:.1f} Mbit/s (für 1080p mindestens ca. 6–8 Mbit/s)")
        except ValueError:
            self.record("Internet-Geschwindigkeit", "INFO", "konnte nicht gemessen werden")

        print("  … frage YouTube ab (dauert etwas)")
        result = await resolver.resolve()
        if result.status is Status.LIVE:
            self.record("YouTube-Kanal", "OK", "es läuft gerade eine Übertragung")
        elif result.status is Status.NOT_LIVE:
            start = result.next_start
            if start is None and self.cfg.stream.schedule_enabled:
                start = await ScheduleFinder(self.cfg.stream).next_start()
            text = f"nächste Übertragung {describe_start(start, time.time())}" if start else "keine angekündigt"
            self.record("YouTube-Kanal", "OK", f"gerade keine Übertragung, {text}")
        else:
            self.record("YouTube-Kanal", "FEHLER", result.detail)

        rc, out = await self.run_cmd(self.cfg.stream.ytdlp, "--version")
        self.record("yt-dlp", "OK" if rc == 0 else "FEHLER", out.splitlines()[-1] if out else "")
        rc, out = await self.run_cmd("deno", "--version")
        self.record("Deno", "OK" if rc == 0 else "FEHLER", out.splitlines()[0] if out else "")
        rc, out = await self.run_cmd(self.cfg.player.vlc_python, "-c",
                                     "import vlc; print(vlc.libvlc_get_version().decode())")
        self.record("VLC/python-vlc", "OK" if rc == 0 else "FEHLER", out.splitlines()[-1] if out else "")

        rc, temp = await self.run_cmd("vcgencmd", "measure_temp")
        rc2, throttled = await self.run_cmd("vcgencmd", "get_throttled")
        ok = throttled.endswith("0x0")
        self.record("Temperatur/Stromversorgung", "OK" if ok else "WARNUNG",
                    f"{temp}, {throttled}" + ("" if ok else " – Netzteil/Kühlung prüfen"))

        await self.check_tailscale()

    async def check_tailscale(self) -> None:
        if not shutil.which("tailscale"):
            self.record("Fernwartung (Tailscale)", "WARNUNG", "nicht installiert")
            return
        rc, out = await self.run_cmd("tailscale", "status", "--json")
        try:
            data = json.loads(out)
        except json.JSONDecodeError:
            self.record("Fernwartung (Tailscale)", "WARNUNG", "Status nicht lesbar")
            return
        state = data.get("BackendState")
        me = data.get("Self") or {}
        ips = ", ".join(me.get("TailscaleIPs") or [])
        if state != "Running":
            self.record("Fernwartung (Tailscale)", "WARNUNG", f"nicht verbunden ({state}) – sudo tailscale up")
        elif me.get("KeyExpiry"):
            self.record("Fernwartung (Tailscale)", "WARNUNG",
                        f"verbunden ({ips}), aber Schlüssel läuft ab – in der Verwaltung "
                        "\"Disable key expiry\" wählen")
        else:
            self.record("Fernwartung (Tailscale)", "OK", f"verbunden ({ips}, {me.get('HostName', '')})")

    # ------------------------------------------------------------ B: Fernseher

    def _on_message(self, msg: CecMessage) -> None:
        params = ", ".join(f"{k}={v}" for k, v in msg.params.items())
        self.cec_log.append(f"{datetime.now():%H:%M:%S} {msg.opcode} von {msg.initiator} an "
                            f"{msg.destination} {params}".rstrip())

    def _on_event(self, kind: str, data: dict) -> None:
        self.events.put_nowait((kind, data))

    def _clear_events(self) -> None:
        while not self.events.empty():
            self.events.get_nowait()

    async def _wait_event(self, kinds: tuple[str, ...], timeout: float) -> tuple[str, dict] | None:
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            try:
                kind, data = await asyncio.wait_for(self.events.get(), remaining)
            except asyncio.TimeoutError:
                return None
            if kind in kinds:
                return kind, data

    def _arm(self) -> None:
        """Wie während einer Wiedergabe: Umschalten/Ausschalten wird gemeldet."""
        assert self.cec is not None
        self.cec.session_active = True
        self.cec._we_are_active = True
        self.cec._grace_until = 0.0
        self._clear_events()

    async def show_test_screen(self) -> None:
        if self.player is None:
            return
        if self.test_screen is None:
            path = WORK_DIR / "abnahme.png"
            try:
                render(self.cfg.screens, "Abnahme-Test",
                       "Wenn Sie diesen Text sehen, ist der Pi richtig angeschlossen.", path)
                self.test_screen = Screen("abnahme", "Abnahme-Test", "", path)
            except Exception as exc:  # noqa: BLE001
                print(f"  (Testbild nicht erzeugt: {exc})")
                self.test_screen = Screen("abnahme", "Abnahme-Test", "", None)
        await self.player.show_screen(self.test_screen)

    async def tv_tests(self) -> None:
        self.heading("B  Fernseher-Tests (HDMI-CEC)")
        print("  Der Dienst wird dafür kurz angehalten und danach wieder gestartet.")
        await self.run_cmd("systemctl", "stop", SERVICE)
        WORK_DIR.mkdir(parents=True, exist_ok=True)
        self.cec = CecController(self.cfg.cec, self._on_event)
        self.cec.on_message = self._on_message
        await self.cec.start()
        if not self.cec.available:
            self.record("CEC verfügbar", "FEHLER", "kein /dev/cec0 oder Anmeldung fehlgeschlagen")
            return
        self.record("CEC verfügbar", "OK", f"physische Adresse {self.cec.phys_addr}")
        self.player = VlcPlayer(self.cfg.player)
        try:
            await self.player.start()
        except Exception as exc:  # noqa: BLE001
            self.record("Bildausgabe (VLC)", "FEHLER", str(exc))
            self.player = None
        try:
            await self._tv_tests_inner()
        finally:
            if self.player:
                await self.player.stop()
            self.cec.end_session()
            await self.cec.close()

    async def _tv_tests_inner(self) -> None:
        cec = self.cec
        assert cec is not None

        # B1 Standby
        print()
        print("  B1  Schalten Sie den Fernseher mit seiner Fernbedienung in den Standby (nicht ganz aus).")
        await self.pause("Wenn er aus ist:")
        await asyncio.sleep(3)
        power = await cec.tv_power()
        await cec.refresh_phys_addr()
        if power == "standby":
            self.record("B1 Fernseher meldet Standby", "OK", f"Adresse im Standby: {cec.phys_addr}")
        else:
            self.record("B1 Fernseher meldet Standby", "WARNUNG",
                        f"Antwort: {power or 'keine'}, Adresse: {cec.phys_addr}")

        # B2 Einschalten
        print()
        print("  B2  Der Pi schaltet jetzt den Fernseher ein und wählt seinen Eingang")
        print("      (manche Fernseher brauchen dafür bis zu 30 s) …")
        await self.show_test_screen()
        t0 = time.monotonic()
        await cec.power_on_and_select(power)
        for _ in range(20):
            if await cec.tv_power() == "on":
                break
            await asyncio.sleep(1)
        elapsed = time.monotonic() - t0
        if await self.yes_no("Ist der Fernseher an und zeigt \"Abnahme-Test\"?"):
            self.record("B2 Einschalten und Eingang wählen", "OK", f"nach ca. {elapsed:.0f} s")
        else:
            await cec.assert_active_source()
            await asyncio.sleep(3)
            if await self.yes_no("Nochmals versucht – zeigt er jetzt \"Abnahme-Test\"?"):
                self.record("B2 Einschalten und Eingang wählen", "WARNUNG",
                            "erst im zweiten Anlauf (im Betrieb hilft ein zweiter Tastendruck)")
            else:
                on = await self.yes_no("Ist der Fernseher wenigstens angegangen?")
                self.record("B2 Einschalten und Eingang wählen", "FEHLER",
                            "Fernseher an, Eingang nicht gewählt" if on else "Fernseher geht nicht an")
                print("  Bitte mit der Fernbedienung auf den HDMI-Eingang des Pi schalten.")
                await self.pause("Wenn \"Abnahme-Test\" zu sehen ist:")

        # B3 Ton
        print()
        print("  B3  Tontest über HDMI: Eine Stimme sagt \"Front Left\" und \"Front Right\".")
        device = self.cfg.player.audio_device.removeprefix("alsa/")
        await self.run_cmd("speaker-test", "-D", device, "-c", "2", "-t", "wav", "-l", "1", timeout=20)
        if await self.yes_no("Waren beide Ansagen aus dem Fernseher zu hören?"):
            self.record("B3 Ton über HDMI", "OK")
        else:
            self.record("B3 Ton über HDMI", "FEHLER", f"Gerät {device} – Lautstärke/Ton am Fernseher prüfen")

        # B4 Test-Livestream
        print()
        if self.player and await self.yes_no(f"B4  Test-Livestream ca. 40 s abspielen ({self.test_url})?"):
            stream_cfg = dataclasses.replace(self.cfg.stream, url=self.test_url, allow_vod=False)
            print("  … frage YouTube ab")
            result = await Resolver(stream_cfg).resolve()
            if result.status is Status.LIVE and result.target:
                await self.player.play(result.target)
                try:
                    reason = await asyncio.wait_for(self.player.wait_ended(), 40)
                    print(f"  (Wiedergabe endete vorzeitig: {reason})")
                except asyncio.TimeoutError:
                    pass
                good = await self.yes_no("Lief das Bild flüssig und war Ton zu hören?")
                self.record("B4 Test-Livestream", "OK" if good else "FEHLER")
                await self.show_test_screen()
            else:
                self.record("B4 Test-Livestream", "WARNUNG", f"nicht abspielbar: {result.status.value}")
        else:
            self.record("B4 Test-Livestream", "ÜBERSPRUNGEN")

        # B5 Umschalten auf Sat erkennen
        print()
        print("  B5  Schalten Sie jetzt mit der Fernbedienung auf das normale Fernsehprogramm (Sat/TV).")
        self._arm()
        await self.pause("Wenn das Fernsehprogramm zu sehen ist:")
        event = await self._wait_event(("source_lost",), 10)
        if event:
            self.record("B5 Umschalten auf Sat wird erkannt", "OK", f"Meldung: {event[1].get('opcode')}")
        else:
            self.record("B5 Umschalten auf Sat wird erkannt", "WARNUNG",
                        "keine Meldung – der Gottesdienst liefe im Hintergrund weiter; "
                        "ein Tastendruck holt ihn zurück")

        # B6 Zurückholen
        print()
        print("  B6  Der Pi fragt den Fernseher, was er zeigt, und holt dann den Pi-Eingang zurück …")
        other = await cec.query_active_source()
        await cec.assert_active_source()
        await asyncio.sleep(3)
        back = await self.yes_no("Zeigt der Fernseher wieder \"Abnahme-Test\"?")
        detail = f"Antwort auf die Nachfrage: {other or 'keine'}"
        if back and other:
            self.record("B6 Zurückholen per Tastendruck", "OK", detail)
        elif back:
            self.record("B6 Zurückholen per Tastendruck", "WARNUNG",
                        detail + " – Zurückholen klappt, aber der Fernseher meldet die andere Quelle nicht")
        else:
            self.record("B6 Zurückholen per Tastendruck", "FEHLER", detail)
            print("  Bitte mit der Fernbedienung auf den HDMI-Eingang des Pi schalten.")
            await self.pause("Wenn \"Abnahme-Test\" zu sehen ist:")

        # B7 Zurückspringen zum Fernsehprogramm
        await self.test_return_to_tv()

        # B8 Ausschalten per HDMI
        print()
        print("  B8  Der Pi schaltet den Fernseher jetzt aus …")
        await cec.assert_active_source()
        await asyncio.sleep(2)
        await cec.send_standby()
        await asyncio.sleep(5)
        if await self.yes_no("Ist der Fernseher ausgegangen (Standby)?"):
            self.record("B8 Ausschalten per HDMI", "OK")
        else:
            self.record("B8 Ausschalten per HDMI", "FEHLER")

        # B9 Standby per Fernbedienung erkennen
        print()
        print("  B9  Der Pi schaltet den Fernseher wieder ein (das kann bis zu 30 s dauern) …")
        await cec.power_on_and_select(await cec.tv_power())
        await asyncio.sleep(3)
        print("      Schalten Sie ihn jetzt mit der Fernbedienung in den Standby.")
        self._arm()
        await self.pause("Wenn er aus ist:")
        event = await self._wait_event(("tv_standby",), 15)
        if event:
            how = "über die HDMI-Verbindung" if event[1].get("reason") == "hdmi" else "per CEC-Meldung"
            self.record("B9 Ausschalten per Fernbedienung wird erkannt", "OK", how)
        else:
            self.record("B9 Ausschalten per Fernbedienung wird erkannt", "WARNUNG",
                        "keine Meldung – der Gottesdienst liefe weiter, bis er endet")
        cec.end_session()

    async def test_return_to_tv(self) -> None:
        cec = self.cec
        assert cec is not None
        print()
        print("  B7  Fall \"Fernseher lief schon\": Am Ende soll er zurück zum Fernsehprogramm springen.")
        print("      Versuch 1: Der Pi gibt seinen Eingang frei …")
        cec._we_are_active = True
        await cec.send_inactive_source()
        await asyncio.sleep(5)
        if await self.yes_no("Ist der Fernseher zum Fernsehprogramm zurückgesprungen?"):
            self.record("B7 Zurückspringen zum Fernsehprogramm", "OK", "mit \"inactive_source\"")
            self.changes[("cec", "release_if_tv_was_on")] = '"inactive_source"'
            await cec.assert_active_source()
            await asyncio.sleep(3)
            return
        attempts = [
            ("tv_source", "Der Pi meldet den Fernseher selbst als Quelle", cec.send_tv_source),
            ("stream_path", "Der Pi bittet den Fernseher, auf sein Programm zu schalten",
             cec.send_stream_path_tv),
            ("routing_change", "Der Pi meldet eine Umschaltung zurück zum Fernseher", cec.send_routing_to_tv),
        ]
        worked = None
        for number, (mode, text, send) in enumerate(attempts, start=2):
            print(f"      Versuch {number}: {text} …")
            await send()
            await asyncio.sleep(5)
            if await self.yes_no("Ist der Fernseher jetzt zum Fernsehprogramm zurückgesprungen?"):
                worked = mode
                break
        if worked:
            self.record("B7 Zurückspringen zum Fernsehprogramm", "OK", f"mit \"{worked}\"")
            self.changes[("cec", "release_if_tv_was_on")] = f'"{worked}"'
        else:
            print("      Der Fernseher springt nicht von selbst zurück. Was soll am Ende passieren,")
            print("      wenn er vorher schon an war?  s = ausschalten,  a = anlassen (Pi-Eingang bleibt)")
            while (choice := await self.ask("[s/a]")) not in ("s", "a"):
                pass
            mode = '"standby"' if choice == "s" else '"none"'
            self.record("B7 Zurückspringen zum Fernsehprogramm", "WARNUNG",
                        f"klappt nicht – stattdessen {mode}")
            self.changes[("cec", "release_if_tv_was_on")] = mode
        print("  Bitte mit der Fernbedienung wieder auf den HDMI-Eingang des Pi schalten,")
        print("  falls \"Abnahme-Test\" nicht zu sehen ist.")
        await cec.assert_active_source()
        await self.pause("Wenn \"Abnahme-Test\" zu sehen ist:")

    # ------------------------------------------------------------ C: Gesamttest

    async def full_test(self) -> None:
        self.heading("C  Gesamttest mit dem Taster")
        if self.changes:
            print("  Vorgeschlagene Einstellungen aus den Tests:")
            for (section, key), value in self.changes.items():
                print(f"    [{section}] {key} = {value}")
            if await self.yes_no("Diese Einstellungen jetzt übernehmen?"):
                try:
                    backup = apply_changes(self.config_path, self.changes)
                    self.record("Einstellungen übernommen", "OK", f"Sicherung: {backup}")
                except Exception as exc:  # noqa: BLE001
                    self.record("Einstellungen übernommen", "FEHLER", str(exc))
            else:
                self.record("Einstellungen übernommen", "ÜBERSPRUNGEN")
        await self.run_cmd("systemctl", "restart", SERVICE)
        await asyncio.sleep(5)
        print()
        print("  Der Fernseher sollte jetzt im Standby sein.")
        print("  1. Drücken Sie den Taster am Gehäuse: Fernseher geht an (kann ca. 30 s dauern),")
        print("     danach erscheint die Tafel bzw. der Gottesdienst.")
        print("  2. Warten Sie, bis die Tafel verschwindet, oder drücken Sie nach einigen Sekunden erneut.")
        print("  Das Protokoll läuft hier mit:")
        lines: list[str] = []
        proc = await asyncio.create_subprocess_exec(
            "journalctl", "-u", SERVICE, "-f", "-n", "0", "-o", "cat",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)

        async def follow() -> None:
            assert proc.stdout is not None
            while line := await proc.stdout.readline():
                text = line.decode(errors="replace").rstrip()
                lines.append(text)
                print(_color("90", f"    | {text}"))

        task = asyncio.create_task(follow())
        await self.pause("Wenn der Ablauf fertig ist:")
        proc.kill()
        await proc.wait()
        task.cancel()
        pressed = any("Tastendruck" in line for line in lines)
        good = await self.yes_no("Hat alles so funktioniert, wie es soll?")
        if not pressed:
            self.record("C Taster", "FEHLER", "kein Tastendruck im Protokoll – Kabel an Pin 5/6 prüfen")
        self.record("C Gesamttest", "OK" if good else "FEHLER")
        self.cec_log.append("--- Protokoll Gesamttest ---")
        self.cec_log.extend(lines)

    # ------------------------------------------------------------ D: Bericht

    def write_report(self) -> Path:
        REPORT_DIR.mkdir(parents=True, exist_ok=True)
        path = REPORT_DIR / f"abnahme-{self.started:%Y%m%d-%H%M}.txt"
        rows = [
            f"Kirchenstream-Abnahme {self.started:%d.%m.%Y %H:%M}, Version {__version__}",
            "",
            "Ergebnisse:",
            *(f"  [{c.status}] {c.name}" + (f" – {c.detail}" if c.detail else "") for c in self.results),
            "",
            "Vorgeschlagene Einstellungen:",
            *(f"  [{s}] {k} = {v}" for (s, k), v in self.changes.items()),
            "",
            "Empfangene CEC-Meldungen und Protokoll:",
            *(f"  {line}" for line in self.cec_log),
        ]
        path.write_text("\n".join(rows) + "\n")
        return path

    async def run(self) -> int:
        # Nur Warnungen ins Terminal; die CEC-Meldungen stehen vollständig im Bericht.
        logging.getLogger().setLevel(logging.WARNING)
        logging.getLogger("vlc").setLevel(logging.ERROR)
        print(_color("1", f"Kirchenstream – Abnahme (Version {__version__})"))
        print("Für die Tests brauchen Sie die Fernbedienung des Fernsehers.")
        print("Abbrechen jederzeit mit Strg+C – der Dienst wird danach wieder gestartet.")
        try:
            await self.automatic_checks()
            await self.tv_tests()
            await self.full_test()
        except RuntimeError as exc:
            print(f"\n  {exc}")
            self.record("Abnahme vollständig", "FEHLER", str(exc))
        finally:
            rc, out = await self.run_cmd("systemctl", "is-active", SERVICE)
            if out != "active":
                await self.run_cmd("systemctl", "start", SERVICE)
            report = self.write_report()
        self.heading("D  Zusammenfassung")
        counts = {s: sum(1 for c in self.results if c.status == s) for s in STATUS_COLORS}
        print("  " + ", ".join(f"{n}× {s}" for s, n in counts.items() if n))
        for c in self.results:
            if c.status in ("FEHLER", "WARNUNG"):
                print(f"  {_color(STATUS_COLORS[c.status], c.status)}: {c.name} – {c.detail}")
        print(f"\n  Bericht gespeichert: {report}")
        print("  Bitte schicken Sie ihn mir (cat " + str(report) + ").")
        print()
        print("  Letzter Schritt – Neustart-Test: Fernseher in Standby, dann  sudo reboot")
        print("  Der Fernseher muss dabei AUS bleiben.")
        return 0 if counts["FEHLER"] == 0 else 1


async def run(cfg: config.Config, config_path: str, test_url: str) -> int:
    if os.geteuid() != 0:
        print("Bitte mit sudo starten:  sudo kirchenstream --abnahme")
        return 2
    return await Abnahme(cfg, Path(config_path), test_url).run()


def main_sync(cfg: config.Config, config_path: str, test_url: str) -> int:
    try:
        return asyncio.run(run(cfg, config_path, test_url))
    except KeyboardInterrupt:
        print("\nAbgebrochen.")
        subprocess.run(["systemctl", "start", SERVICE], check=False)
        return 130
