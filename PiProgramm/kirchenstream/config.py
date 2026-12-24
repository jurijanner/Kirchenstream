"""Konfiguration: Standardwerte und Laden aus einer TOML-Datei.

Alle Werte haben sinnvolle Standardwerte. Die Datei /etc/kirchenstream/config.toml
muss nur die Werte enthalten, die davon abweichen sollen. Unbekannte Schlüssel
führen zu einem Fehler, damit Tippfehler nicht unbemerkt bleiben.
"""

from __future__ import annotations

import dataclasses
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# Formatauswahl für yt-dlp.
# - Der Pi 3 kann nur H.264 (avc1) in Hardware dekodieren, maximal 1080p.
# - Livestreams liefert YouTube als HLS mit Bild und Ton in einem Datenstrom;
#   dafür greifen die "best[...]"-Varianten.
# - Die "bestvideo+bestaudio"-Variante greift nur bei normalen Videos
#   (Testbetrieb mit allow_vod), dort sind Bild und Ton getrennt.
DEFAULT_FORMAT = (
    "bestvideo[vcodec^=avc1][height<=1080][fps<=30]+bestaudio[acodec^=mp4a]"
    "/best[vcodec^=avc1][height<=1080][fps<=30]"
    "/best[vcodec^=avc1][height<=1080]"
    "/best[height<=1080]"
)

# Texte der Hinweistafeln: Überschrift und Untertitel.
DEFAULT_TEXTS: dict[str, list[str]] = {
    "wait": ["Bitte warten …", "Der Gottesdienst wird geladen."],
    "not_live": ["Aktuell läuft keine Übertragung.", "Bitte versuchen Sie es später noch einmal."],
    "no_network": ["Keine Internetverbindung.", "Bitte versuchen Sie es später noch einmal."],
    "error": ["Die Übertragung konnte nicht gestartet werden.", "Bitte versuchen Sie es später noch einmal."],
    "ended": ["Die Übertragung ist beendet.", ""],
    "reconnect": ["Verbindung unterbrochen …", "Bitte warten, die Übertragung wird fortgesetzt."],
    # Mit Platzhaltern, werden bei Bedarf gezeichnet:
    #   {wann} z. B. "am Samstag, den 26.12. um 10:00 Uhr", {uhrzeit} "10:00", {minuten} "12"
    "not_live_next": ["Aktuell läuft keine Übertragung.", "Nächste Übertragung:\n{wann}"],
    "waiting": ["Die Übertragung beginnt um {uhrzeit} Uhr.",
                "Noch etwa {minuten} Minuten.\nDer Gottesdienst startet von selbst."],
    "waiting_soon": ["Die Übertragung beginnt gleich.",
                     "Bitte noch einen Moment Geduld.\nDer Gottesdienst startet von selbst."],
}
# Tafeln mit Platzhaltern werden nicht beim Start, sondern bei Bedarf gezeichnet.
DYNAMIC_KINDS = ("not_live_next", "waiting", "waiting_soon")

# tv_source: meldet den Fernseher selbst (0.0.0.0) als aktive Quelle – manche
# Fernseher springen nur so zurück zum Tuner (Ergebnis der Abnahme).
RELEASE_MODES = ("standby", "inactive_source", "tv_source", "stream_path", "routing_change", "none")
PLAYER_BACKENDS = ("vlc", "mpv")


class ConfigError(ValueError):
    """Die Konfigurationsdatei ist fehlerhaft."""


@dataclass
class StreamConfig:
    # Kanal-URL mit /live: zeigt immer auf den gerade laufenden Livestream.
    url: str = "https://www.youtube.com/@StNikolaiLivestream/live"
    format: str = DEFAULT_FORMAT
    ytdlp: str = "/opt/kirchenstream/venv/bin/yt-dlp"
    # Maximale Zeit für die Abfrage bei YouTube (Sekunden).
    resolve_timeout: float = 60.0
    # Nur zum Testen: auch normale (nicht-live) Videos abspielen.
    allow_vod: bool = False
    # Kurzer Verbindungstest vor der Abfrage. Leer = abgeschaltet.
    network_check_host: str = "www.youtube.com"
    network_check_timeout: float = 8.0
    # Angekündigte Übertragungen nachschlagen, wenn gerade nichts läuft.
    schedule_enabled: bool = True
    # Liste der Livestreams des Kanals. Leer = aus url abgeleitet (…/live → …/streams).
    schedule_url: str = ""
    schedule_timeout: float = 45.0
    # Gemerkte Startzeiten angekündigter Übertragungen. YouTube nennt die Zeit nicht
    # mehr, sobald sie überschritten ist – so lässt sich "verspätet" von "ausgefallen"
    # unterscheiden.
    schedule_memory: str = "/var/lib/kirchenstream/termine.json"


@dataclass
class PlayerConfig:
    # "vlc": Hardware-Dekodierung ohne Umweg über die CPU (empfohlen, ca. 25 % CPU).
    # "mpv": Software-Dekodierung als Rückfallebene (ca. 200 % CPU bei 1080p).
    backend: str = "vlc"
    # ALSA-Tonausgang. HDMI: "sysdefault:CARD=vc4hdmi", Klinke: "sysdefault:CARD=Headphones".
    # Verfügbare Geräte anzeigen: aplay -L
    audio_device: str = "sysdefault:CARD=vc4hdmi"
    # Bis wann das Bild spätestens laufen muss (Sekunden).
    start_timeout: float = 40.0
    # So lange darf die Wiedergabe hängen, bevor neu verbunden wird (Sekunden).
    stall_timeout: float = 45.0

    # --- nur VLC ---
    # Python mit dem Paket python-vlc (liegt in der Umgebung von yt-dlp).
    vlc_python: str = "/opt/kirchenstream/venv/bin/python"
    # Puffer für Netzwerk-Streams in Millisekunden.
    vlc_network_caching: int = 3000
    vlc_args: list[str] = field(default_factory=list)

    # --- nur mpv ---
    mpv: str = "mpv"
    vo: str = "gpu"
    gpu_context: str = "drm"
    # Auf dem Pi 3 ist Software-Dekodierung schneller als "v4l2m2m-copy".
    hwdec: str = "no"
    volume: int = 100
    cache_mb: int = 50
    extra_args: list[str] = field(default_factory=list)


@dataclass
class ButtonConfig:
    enabled: bool = True
    gpio: int = 3
    bounce_time: float = 0.05
    # Nach einem Tastendruck werden weitere Drücke so lange ignoriert (Sekunden).
    lockout: float = 3.0


@dataclass
class CecConfig:
    enabled: bool = True
    device: str = "/dev/cec0"
    cec_ctl: str = "cec-ctl"
    # Kopie von cec-ctl mit dem Recht CAP_NET_ADMIN, nur für das Mithören
    # (der Monitor-Modus des Kernels verlangt dieses Recht). Fehlt sie, wird cec_ctl benutzt.
    cec_ctl_monitor: str = "/opt/kirchenstream/bin/cec-ctl-monitor"
    # Name, den der Fernseher für diesen Eingang anzeigt (max. 14 Zeichen).
    osd_name: str = "Gottesdienst"
    # Pause zwischen "Fernseher an" und "Pi als Quelle wählen" (Sekunden).
    power_on_delay: float = 3.0
    # Nach dem Umschalten werden Quellwechsel-Meldungen so lange nicht als
    # "Nutzer hat umgeschaltet" gewertet, sondern mit erneutem Umschalten beantwortet.
    grace_period: float = 15.0
    # Was beim Beenden passiert, wenn der Fernseher vorher schon an war bzw. aus war:
    # "standby" (ausschalten), "inactive_source" (Eingang freigeben) oder "none".
    release_if_tv_was_on: str = "inactive_source"
    release_if_tv_was_off: str = "standby"
    # Tastendruck während der Wiedergabe: erst prüfen, ob der Fernseher den Pi
    # überhaupt noch zeigt. Wenn nicht, wird zurückgeschaltet statt beendet.
    smart_press: bool = True
    # Zusätzlich beim Fernseher nachfragen, welche Quelle er zeigt. Zeigt er etwas
    # anderes (z. B. weil das Umschalten beim Einschalten nicht geklappt hat), holt
    # der Tastendruck den Gottesdienst zurück, statt auszuschalten.
    smart_press_query: bool = True
    # Fällt die HDMI-Adresse so lange weg (Fernseher ausgeschaltet, ohne CEC-Meldung),
    # endet die Wiedergabe (Sekunden).
    hpd_lost_delay: float = 5.0
    # So lange nach dem Einschalten auf eine gültige HDMI-Adresse warten (Sekunden).
    pa_wait: float = 20.0
    # So lange darf der Fernseher zum Hochfahren aus dem Standby brauchen (Sekunden).
    # Der Metz Lunis braucht knapp 30 s. Erst danach erscheint die Tafel bzw. der Stream.
    boot_timeout: float = 60.0
    command_timeout: float = 5.0


@dataclass
class TimingConfig:
    # Anzeigedauer der Hinweistafel "keine Übertragung" usw. (Sekunden).
    notice_duration: float = 30.0
    # Anzeigedauer der Tafel "Übertragung beendet" (Sekunden).
    ended_duration: float = 10.0
    # So lange wird nach einem Abbruch versucht, die Verbindung wiederherzustellen.
    reconnect_window: float = 120.0
    reconnect_interval: float = 10.0
    # Maximale Anzahl Neuverbindungen ohne längere stabile Wiedergabe dazwischen.
    max_reconnects: int = 5
    # Beginnt die nächste Übertragung in höchstens so vielen Minuten, bleibt der
    # Fernseher an und der Gottesdienst startet von selbst. 0 = nie warten.
    wait_before_start: float = 30.0
    # So lange wird nach einem Tastendruck höchstens gewartet, wenn die Übertragung
    # nicht pünktlich beginnt (Minuten).
    wait_after_start: float = 20.0
    # Bis so lange nach der geplanten Zeit gilt eine nicht gestartete Übertragung als
    # "verspätet" (Countdown/Warten). Danach als ausgefallen: Hinweis auf die nächste.
    late_start_window: float = 60.0
    # Abstand der Nachfragen bei YouTube während des Wartens (Sekunden).
    wait_poll_interval: float = 60.0


@dataclass
class ScreenConfig:
    width: int = 1920
    height: int = 1080
    font_bold: str = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
    font_regular: str = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
    title_size: int = 100
    text_size: int = 62
    background: str = "#000000"
    title_color: str = "#FFFFFF"
    text_color: str = "#FFD54A"
    # Abweichende Texte, z. B. not_live = ["Überschrift", "Untertitel"].
    texts: dict[str, list[str]] = field(default_factory=dict)

    def text_for(self, kind: str) -> tuple[str, str]:
        title, subtitle = self.texts.get(kind, DEFAULT_TEXTS[kind])
        return title, subtitle


@dataclass
class Config:
    stream: StreamConfig = field(default_factory=StreamConfig)
    player: PlayerConfig = field(default_factory=PlayerConfig)
    button: ButtonConfig = field(default_factory=ButtonConfig)
    cec: CecConfig = field(default_factory=CecConfig)
    timing: TimingConfig = field(default_factory=TimingConfig)
    screens: ScreenConfig = field(default_factory=ScreenConfig)


def _coerce(section: str, name: str, value: Any, default: Any) -> Any:
    """Prüft den Typ eines Werts anhand des Standardwerts und wandelt int → float um."""
    where = f"[{section}] {name}"
    if isinstance(default, bool):
        if not isinstance(value, bool):
            raise ConfigError(f"{where}: true oder false erwartet, nicht {value!r}")
        return value
    if isinstance(default, float):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ConfigError(f"{where}: Zahl erwartet, nicht {value!r}")
        return float(value)
    if isinstance(default, int):
        if isinstance(value, bool) or not isinstance(value, int):
            raise ConfigError(f"{where}: ganze Zahl erwartet, nicht {value!r}")
        return value
    if isinstance(default, str):
        if not isinstance(value, str):
            raise ConfigError(f"{where}: Text erwartet, nicht {value!r}")
        return value
    if isinstance(default, list):
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise ConfigError(f"{where}: Liste von Texten erwartet")
        return value
    if isinstance(default, dict):
        if not isinstance(value, dict):
            raise ConfigError(f"{where}: Tabelle erwartet")
        return value
    return value


def _validate(cfg: Config) -> None:
    if cfg.player.backend not in PLAYER_BACKENDS:
        raise ConfigError(f"[player] backend: erlaubt sind {', '.join(PLAYER_BACKENDS)}, nicht {cfg.player.backend!r}")
    for name in ("release_if_tv_was_on", "release_if_tv_was_off"):
        value = getattr(cfg.cec, name)
        if value not in RELEASE_MODES:
            raise ConfigError(f"[cec] {name}: erlaubt sind {', '.join(RELEASE_MODES)}, nicht {value!r}")
    if len(cfg.cec.osd_name) > 14:
        raise ConfigError("[cec] osd_name: höchstens 14 Zeichen")
    for kind, value in cfg.screens.texts.items():
        if kind not in DEFAULT_TEXTS:
            raise ConfigError(f"[screens.texts] {kind}: unbekannt, erlaubt sind {', '.join(DEFAULT_TEXTS)}")
        if not (isinstance(value, list) and len(value) == 2 and all(isinstance(v, str) for v in value)):
            raise ConfigError(f"[screens.texts] {kind}: zwei Texte erwartet, z. B. [\"Überschrift\", \"Untertitel\"]")
    if cfg.button.lockout < 0 or cfg.timing.notice_duration < 0:
        raise ConfigError("Zeitangaben dürfen nicht negativ sein")


def from_dict(data: dict[str, Any]) -> Config:
    """Baut eine Config aus einem (aus TOML gelesenen) Wörterbuch."""
    cfg = Config()
    known_sections = {f.name for f in dataclasses.fields(Config)}
    unknown = set(data) - known_sections
    if unknown:
        raise ConfigError(f"Unbekannte Abschnitte: {', '.join(sorted(unknown))}")
    for section_name, values in data.items():
        if not isinstance(values, dict):
            raise ConfigError(f"[{section_name}] muss ein Abschnitt sein")
        section = getattr(cfg, section_name)
        known = {f.name: f for f in dataclasses.fields(section)}
        for key, value in values.items():
            if key not in known:
                raise ConfigError(f"[{section_name}] unbekannter Schlüssel: {key}")
            default = getattr(section, key)
            setattr(section, key, _coerce(section_name, key, value, default))
    _validate(cfg)
    return cfg


def load(path: str | Path | None) -> Config:
    """Lädt die Konfiguration. Fehlt die Datei, gelten die Standardwerte."""
    if path is None:
        return Config()
    path = Path(path)
    if not path.exists():
        return Config()
    try:
        with path.open("rb") as fh:
            data = tomllib.load(fh)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{path}: {exc}") from exc
    return from_dict(data)
