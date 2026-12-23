"""Taster an GPIO 3 (Pin 5) gegen GND (Pin 6).

GPIO 3 hat auf dem Pi einen festen 1,8-kΩ-Pull-Up: Offen = high, gedrückt = low.
gpiozero ruft die Rückmeldung in einem eigenen Thread auf, deshalb wird sie
thread-sicher an die asyncio-Schleife weitergereicht. Das Entprellen übernimmt
gpiozero (bounce_time), die Sperrzeit gegen Doppeldrücken die Ablaufsteuerung.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Callable

from .config import ButtonConfig

log = logging.getLogger(__name__)


class GpioButton:
    def __init__(self, cfg: ButtonConfig, loop: asyncio.AbstractEventLoop, on_press: Callable[[], None]):
        self.cfg = cfg
        self.loop = loop
        self.on_press = on_press
        self._button = None

    def start(self) -> bool:
        if not self.cfg.enabled:
            log.info("Taster ist in der Konfiguration abgeschaltet")
            return False
        try:
            from gpiozero import Button
        except ImportError as exc:
            log.warning("gpiozero nicht verfügbar (%s) – Taster aus, nur Signal SIGUSR1", exc)
            return False
        try:
            self._button = Button(self.cfg.gpio, pull_up=True, bounce_time=self.cfg.bounce_time)
        except Exception as exc:  # noqa: BLE001 - z. B. kein GPIO auf diesem Rechner
            log.warning("Taster an GPIO %d nicht nutzbar: %s – nur Signal SIGUSR1", self.cfg.gpio, exc)
            return False
        self._button.when_pressed = self._pressed
        log.info("Taster an GPIO %d bereit", self.cfg.gpio)
        return True

    def _pressed(self) -> None:
        # Läuft im gpiozero-Thread.
        self.loop.call_soon_threadsafe(self.on_press)

    def close(self) -> None:
        if self._button is not None:
            self._button.close()
            self._button = None
