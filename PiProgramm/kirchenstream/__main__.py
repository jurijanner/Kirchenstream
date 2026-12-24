"""Einstiegspunkt: python3 -m kirchenstream [--config DATEI]

Zusätzliche Hilfsfunktionen zum Testen:
    --check-config        Konfiguration prüfen und anzeigen
    --test-resolve        YouTube einmal abfragen und das Ergebnis ausgeben
    --test-schedule       nächste angekündigte Übertragung suchen
    --abnahme             geführte Abnahme am Fernseher (sudo kirchenstream --abnahme)
    --render-screens DIR  Hinweistafeln als PNG in DIR speichern (zum Anschauen)

Ein Tastendruck lässt sich auch ohne Taster auslösen:
    sudo systemctl kill -s SIGUSR1 livestream-button
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import logging
import signal
import sys
from pathlib import Path

from . import __version__, config
from .app import App
from .button import GpioButton
from .cec import CecController
from .player import MpvPlayer, default_runtime_dir
from .screens import Screens
from .schedule import ScheduleFinder, ScheduleMemory, describe_start
from .stream import Resolver
from .vlc_player import VlcPlayer

log = logging.getLogger("kirchenstream")


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(prog="kirchenstream", description="Ein-Knopf-Livestream-Player")
    ap.add_argument("--config", default="/etc/kirchenstream/config.toml", help="Konfigurationsdatei")
    ap.add_argument("--runtime-dir", type=Path, default=None, help="Verzeichnis für Laufzeitdateien")
    ap.add_argument("--debug", action="store_true", help="ausführliche Protokollierung")
    ap.add_argument("--check-config", action="store_true", help="Konfiguration prüfen und anzeigen")
    ap.add_argument("--test-resolve", action="store_true", help="YouTube einmal abfragen")
    ap.add_argument("--test-schedule", action="store_true", help="nächste angekündigte Übertragung suchen")
    ap.add_argument("--abnahme", action="store_true", help="geführte Abnahme am Fernseher (mit sudo)")
    ap.add_argument("--test-url", default=None, help="Livestream für den Bildtest der Abnahme")
    ap.add_argument("--render-screens", type=Path, metavar="DIR", help="Hinweistafeln als PNG speichern")
    ap.add_argument("--version", action="version", version=f"kirchenstream {__version__}")
    return ap.parse_args(argv)


def setup_logging(debug: bool) -> None:
    # Unter systemd versieht das Journal jede Zeile mit Zeitstempel.
    logging.basicConfig(
        level=logging.DEBUG if debug else logging.INFO,
        format="%(levelname)-7s %(name)s: %(message)s",
        stream=sys.stderr,
    )


async def run_service(cfg: config.Config, runtime_dir: Path) -> None:
    loop = asyncio.get_running_loop()
    runtime_dir.mkdir(parents=True, exist_ok=True)

    screens = Screens(cfg.screens, runtime_dir / "screens")
    await asyncio.to_thread(screens.prepare)

    if cfg.player.backend == "vlc":
        player = VlcPlayer(cfg.player)
    else:
        player = MpvPlayer(cfg.player, cfg.stream, runtime_dir)
    log.info("Wiedergabe mit %s", cfg.player.backend)
    resolver = Resolver(cfg.stream)
    app: App
    cec = CecController(cfg.cec, lambda kind, data: app.on_cec_event(kind, data))
    memory = ScheduleMemory(cfg.stream.schedule_memory)
    schedule = ScheduleFinder(cfg.stream, memory=memory) if cfg.stream.schedule_enabled else None
    app = App(cfg, player, cec, resolver, screens, schedule=schedule, memory=memory)

    button = GpioButton(cfg.button, loop, app.press)
    button.start()

    stop_event = asyncio.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop_event.set)
    loop.add_signal_handler(signal.SIGUSR1, app.press)

    try:
        await app.run(stop_event)
    finally:
        button.close()


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    setup_logging(args.debug)
    try:
        cfg = config.load(args.config)
    except config.ConfigError as exc:
        log.error("Konfigurationsfehler: %s", exc)
        return 2
    if not Path(args.config).exists():
        log.warning("Konfigurationsdatei %s fehlt – verwende Standardwerte", args.config)

    if args.check_config:
        for section in dataclasses.fields(cfg):
            print(f"[{section.name}]")
            for key, value in dataclasses.asdict(getattr(cfg, section.name)).items():
                print(f"  {key} = {value!r}")
        return 0

    if args.render_screens:
        screens = Screens(cfg.screens, args.render_screens)
        screens.prepare()
        print(f"Tafeln gespeichert in {args.render_screens}")
        return 0

    if args.abnahme:
        from . import acceptance
        return acceptance.main_sync(cfg, args.config, args.test_url or acceptance.DEFAULT_TEST_URL)

    if args.test_schedule:
        import time as _time
        # Wie im Betrieb: zuerst meldet oft schon die /live-Seite die nächste Übertragung
        live = asyncio.run(Resolver(cfg.stream).resolve())
        if live.next_start:
            print(f"Laut Live-Seite: nächste Übertragung {describe_start(live.next_start, _time.time())}")
        start = asyncio.run(ScheduleFinder(cfg.stream).next_start())
        if start is None:
            print("Keine angekündigte Übertragung gefunden")
        else:
            print(f"Laut Streams-Liste: nächste Übertragung {describe_start(start, _time.time())}")
        return 0

    if args.test_resolve:
        result = asyncio.run(Resolver(cfg.stream).resolve())
        print(f"Status: {result.status.value}")
        if result.detail:
            print(f"Detail: {result.detail}")
        if result.next_start:
            import time as _time
            print(f"Beginn: {describe_start(result.next_start, _time.time())}")
        if result.target:
            print(f"Titel:  {result.target.title}")
            print(f"Live:   {result.target.live}")
            print(f"URL:    {result.target.url[:120]}…")
        return 0

    log.info("Kirchenstream %s startet", __version__)
    try:
        asyncio.run(run_service(cfg, args.runtime_dir or default_runtime_dir()))
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
