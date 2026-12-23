# Kirchenstream – Programm für den Raspberry Pi

Ein Tastendruck schaltet den Fernseher ein, wählt den Pi als Quelle und spielt den
Livestream von <https://www.youtube.com/@StNikolaiLivestream> ab. Ein weiterer Druck
beendet alles. Läuft gerade keine Übertragung, erscheint ein Hinweis und der Fernseher
geht danach wieder aus. Ohne Tastendruck greift der Pi nie in den Fernsehbetrieb ein.

Den Projektüberblick gibt [`../Uebersicht.md`](../Uebersicht.md).

## Installation auf dem Pi

Voraussetzung: Raspberry Pi OS Lite **64 Bit**, Pi per LAN im Internet, SSH-Zugang.

```bash
sudo apt install -y git
git clone https://github.com/jurijanner/Kirchenstream.git
cd Kirchenstream/PiProgramm
sudo ./install.sh
sudo reboot
```

Das Installationsskript
- installiert VLC (Raspberry-Pi-Version mit Hardware-Dekodierung), mpv (Rückfallebene),
  cec-ctl (v4l-utils), gpiozero, Pillow, Schriften,
- installiert yt-dlp und python-vlc in `/opt/kirchenstream/venv` und Deno nach `/usr/local/bin`,
- kopiert das Programm nach `/opt/kirchenstream/app`,
- legt `/etc/kirchenstream/config.toml` an (eine vorhandene bleibt unverändert),
- trägt in `/boot/firmware/config.txt` u. a. `hdmi_ignore_cec_init=1` ein
  (Sicherung: `config.txt.vor-kirchenstream`) und schaltet WLAN/Bluetooth ab
  (`--keep-wifi` lässt das WLAN an),
- schont die SD-Karte (Protokolle nur im RAM) und aktiviert den Hardware-Watchdog,
- richtet die Dienste `livestream-button.service` und `kirchenstream-update.timer`
  (yt-dlp/Deno jede Nacht aktualisieren) ein.

**Aktualisieren** nach Änderungen im Repository:

```bash
cd ~/Kirchenstream && git pull && cd PiProgramm && sudo ./install.sh
```

## Testen ohne Fernseher und ohne laufenden Gottesdienst

Ein Monitor ohne HDMI-CEC reicht: Das Programm überspringt dann die Fernsehersteuerung.

1. Testmodus einschalten – in `/etc/kirchenstream/config.toml`:
   ```toml
   [stream]
   url = "https://www.youtube.com/watch?v=..."   # ein alter Gottesdienst
   allow_vod = true

   [player]
   audio_device = "sysdefault:CARD=Headphones"   # nur falls der Monitor keinen Ton hat
   ```
   Danach: `sudo systemctl restart livestream-button`
2. Taster drücken – oder per SSH einen Druck auslösen:
   ```bash
   sudo systemctl kill -s SIGUSR1 livestream-button
   ```
3. Protokoll live mitlesen (zweites SSH-Fenster):
   ```bash
   journalctl -u livestream-button -f
   ```
4. **Nach dem Test** wieder auf den Kanal umstellen (`url = ".../@StNikolaiLivestream/live"`,
   `allow_vod = false`, `audio_device` entfernen) und den Dienst neu starten.

Weitere Hilfen:

```bash
kirchenstream --test-resolve     # fragt YouTube einmal ab: läuft gerade etwas?
kirchenstream --test-schedule    # sucht die nächste angekündigte Übertragung
kirchenstream --check-config     # zeigt die gültige Konfiguration
kirchenstream --render-screens ~/tafeln   # Hinweistafeln als PNG speichern
```

## Abnahme am Fernseher

Beim Aufstellen am Fernseher der Senioren (per SSH, Fernbedienung bereithalten):

```bash
sudo kirchenstream --abnahme
```

Das Skript prüft zuerst automatisch Dienst, Internet-Geschwindigkeit, YouTube,
Programme, Temperatur und Fernwartung. Dann führt es Schritt für Schritt durch
die Fernseher-Tests (Einschalten, Ton, Test-Livestream, Umschalten auf Sat,
Zurückholen, Zurückspringen zum Fernsehprogramm, Ausschalten, Standby per
Fernbedienung) und zum Schluss durch einen Gesamttest mit dem Taster. Passende
Einstellungen übernimmt es auf Wunsch selbst (mit Sicherung der alten Datei).
Der Bericht mit allen CEC-Meldungen des Fernsehers liegt danach unter
`/var/lib/kirchenstream/abnahme-*.txt`.

## Ablauf

| Situation | Verhalten |
|---|---|
| Taste, Stream läuft | TV an, Pi als Quelle, „Bitte warten …“, dann Gottesdienst |
| Taste, kein Stream | Tafel „Aktuell läuft keine Übertragung“ (30 s), danach TV aus |
| … und eine Übertragung ist angekündigt | zusätzlich „Nächste Übertragung: am Samstag, den 26.12. um 10:00 Uhr“ |
| … und sie beginnt in höchstens 30 Minuten | TV bleibt an, „Die Übertragung beginnt um … Uhr – noch etwa … Minuten“, der Gottesdienst startet von selbst |
| Taste während der Wiedergabe | Wiedergabe beenden, TV aus |
| Taste, aber TV zeigt gerade etwas anderes oder ist aus | zurück zum Gottesdienst (statt beenden) |
| Gottesdienst endet | Tafel „Die Übertragung ist beendet“ (10 s), danach TV aus |
| Verbindung bricht ab | Tafel „Verbindung unterbrochen“, bis zu 2 Minuten Neuverbinden |
| Umschalten auf Sat mit der Fernbedienung | Wiedergabe endet, **TV bleibt an** |
| TV mit der Fernbedienung ausgeschaltet | Wiedergabe endet |
| War der TV vor dem Druck schon an | am Ende nur Eingang freigeben statt Standby |
| Stromausfall / Neustart | nichts passiert, TV bleibt wie er ist |
| Weitere Drücke innerhalb von 3 s / während „Bitte warten“ | werden ignoriert |

## Fehlersuche

```bash
systemctl status livestream-button          # läuft der Dienst?
journalctl -u livestream-button -n 100      # letzte Meldungen
journalctl -u kirchenstream-update -n 30    # letzte Aktualisierung von yt-dlp/Deno
sudo /opt/kirchenstream/update-tools.sh     # yt-dlp/Deno sofort aktualisieren
cec-ctl -d /dev/cec0                        # CEC-Status, physische Adresse
aplay -L | grep CARD                        # verfügbare Tonausgänge
```

## Aufbau

```
PiProgramm/
  kirchenstream/
    __main__.py   Start, Signale, Hilfsbefehle
    app.py        Ablaufsteuerung (Zustandsautomat)
    button.py     Taster an GPIO 3 (gpiozero)
    cec.py        Fernsehersteuerung über cec-ctl, Mithören von Umschaltungen
    stream.py     Live-Abfrage über yt-dlp
    schedule.py   angekündigte Übertragungen des Kanals (…/streams)
    vlc_player.py Wiedergabe mit VLC (steuert vlc_worker.py als eigenen Prozess)
    vlc_worker.py VLC-Hilfsprozess (libvlc, Hardware-Dekodierung, DRM-Ausgabe)
    player.py     mpv-Steuerung über JSON-IPC (Rückfallebene)
    screens.py    Hinweistafeln (Pillow)
    config.py     Standardwerte und Laden der TOML-Konfiguration
  config/config.example.toml
  systemd/        Dienst- und Timer-Dateien
  install.sh      Installation/Aktualisierung
  update-tools.sh yt-dlp und Deno aktualisieren
  tests/          automatische Tests (ohne Pi lauffähig)
```

Tests auf einem beliebigen Linux-Rechner (Python ≥ 3.11, pytest):

```bash
cd PiProgramm && python3 -m pytest tests
```

## Warum VLC?

Gemessen auf dem Pi 3 B+ mit einem 1080p30-Ausschnitt (2 Minuten, viel Bewegung):

| Wiedergabe | ausgelassene Bilder | CPU |
|---|---|---|
| mpv, Video-Chip mit Kopieren (`v4l2m2m-copy`) | ca. 2/3 | 93 % |
| mpv, nur Prozessor, Filter vereinfacht | 61 von 3600 | ca. 210 % |
| **VLC (Raspberry-Pi-Build, Video-Chip direkt)** | **flüssig** | **ca. 23 %** |
