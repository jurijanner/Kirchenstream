# Projektkontext: 1-Knopf YouTube-Livestream-Player für Senioren

## 1. Projektziel & Bedienkonzept
Bau eines vollautomatischen, fehlertoleranten YouTube-Livestream-Zuspielers für ältere Menschen, die Schwierigkeiten mit komplexen TV-Menüs haben.
- **Kernprinzip:** Ein einziger physischer Drucktaster auf einem 3D-gedruckten Tischgehäuse vor dem Fernseher.
- **Koexistenz mit Satelliten-TV (kritisch):** Der normale Fernsehbetrieb über den internen Satelliten-Tuner darf **niemals** gestört werden. Der Raspberry Pi darf den Fernseher **nicht** selbstständig umschalten, wenn ein Stream online geht, und **nicht** nach einem Stromausfall/Neustart einschalten. Umschalten erfolgt ausschließlich aktiv durch Tastendruck.

## 2. Ziel-Fernseher
- **Modell:** Metz Lunis 42 TY92 OLED twin R
- **Schnittstellen:** 4× HDMI (alle unterstützen HDMI-CEC), interner Twin-Sat-Tuner.
- **IR-Empfänger:** Sitzt mittig unten am TV-Rahmen (Gehäuse wird leicht seitlich versetzt davor platziert).

## 3. Vorhandene Hardware-Komponenten
- **SBC:** Raspberry Pi 3 Model B+ (1 GB RAM, SoC BCM2837B0, integriertem RJ45-LAN, HDMI 1.4).
  - *Video-Limit:* Hardware-Dekodierung nur für **H.264 (`avc1`) bis max. 1080p60**. Kein Hardware-Decoder für VP9 oder AV1 (4K nicht ruckelfrei möglich).
- **Speicher:** Intenso Premium microSDHC 32 GB (Class 10, UHS-I).
- **Netzteil:** Aukru Micro-USB 5 V / 3000 mA (3 A).
- **Kühlung:** VooGenzek Aluminium-Kühlkörper-Set (schwarz, selbstklebende Wärmeleitfolie; ca. 14 × 14 × 6–7 mm für CPU/SoC und ca. 9 × 9 × 5 mm für USB/LAN-Chip).
- **Taster:** 16 mm Momentary Drucktastenschalter (Schließer / selbstrückstellend, 2-polig mit Lötösen, Einbaudurchmesser 16 mm, Betätigungsfläche ca. 10–12 mm).
- **Verkabelung:** LAN-Kabel, HDMI-Kabel, Dupont-Jumper-Kabel (Female) + verlötete 2-adrige Litze zum Taster.
  - **GPIO-Belegung Taster:** `BCM GPIO 3` (Physischer Pin 5, hat internen 1,8-kΩ-Pull-Up) und `GND` (Physischer Pin 6).

## 4. Software-Architektur (Raspberry Pi)
- **Betriebssystem:** Raspberry Pi OS Lite (ohne Desktop-Umgebung, um innerhalb von 1 GB RAM sparsam zu bleiben; Zielverbrauch < 450 MB RAM).
- **Abhängigkeiten:** `python3`, `yt-dlp`, `mpv`, `cec-utils` (`cec-client`), `python3-gpiozero` (oder `RPi.GPIO`).
- **Boot-Konfiguration (`/boot/firmware/config.txt`):**
  - `hdmi_ignore_cec_init=1` zwingend setzen (verhindert TV-Einschalten bei Pi-Reboot/Stromausfall).
- **Stream-Format für `yt-dlp`:**
  - Zwingend auf H.264 (`avc1`) und max. 1080p einschränken, damit die GPU hardwarebeschleunigt dekodiert:
    `yt-dlp -g -f "bestvideo[vcodec^=avc1][height<=1080]+bestaudio[acodec^=mp4a]/best[vcodec^=avc1][height<=1080]/best[height<=1080]" "https://www.youtube.com/@KANALNAME/live"`
- **Wiedergabe:** Über `mpv` direkt auf der Konsole im Vollbild (`--fs --hwdec=auto`) ohne X11/Wayland-Overhead.
- **Zustandslogik & Ablauf:**
  1. **Hintergrund-Check (optional / Cache):** Prüft regelmäßig (z. B. alle 60 s) still den Live-Status, ohne CEC-Befehle zu senden.
  2. **Tastendruck im Ruhezustand:**
     - TV per CEC einschalten (`on 0`) und Pi als aktive Quelle setzen (`as`).
     - **Falls Stream LIVE:** `mpv` im Vollbild starten.
     - **Falls Stream NICHT LIVE:** Gut lesbare, kontrastreiche Hinweistafel auf Deutsch anzeigen (*„Aktuell läuft keine Übertragung“*), 25–30 Sekunden warten, danach aktive Quelle freigeben / TV in Standby (`standby 0`) versetzen.
  3. **Tastendruck während Wiedergabe ODER Stream-Ende:**
     - `mpv` sauber beenden und TV in Standby schalten (`standby 0`).
  4. **Rückkehr zu Satelliten-TV über Metz-Fernbedienung:**
     - Hintergrund-Listener überwacht `cec-client`. Sobald der Nutzer auf der TV-Fernbedienung auf den Sat-Tuner wechselt (Active Source ändert sich weg vom Pi), beendet das Skript sofort `mpv`, schaltet den TV aber **nicht** aus.
- **Autostart:** Als `systemd`-Service (`livestream-button.service`) mit automatischem Neustart bei Fehlern.

## 5. Mechanik & CAD-Spezifikationen (FreeCAD)
- **Ziel:** Einteilige bzw. zweiteilige Tischbox (Unterteil + Deckel) zur Platzierung vor dem TV. Unten sitzt der Raspberry Pi 3B+, oben im Deckel ist der 16-mm-Taster vertikal montiert.
- **Fertigung (Ohmlab TH Nürnberg):**
  - Verfügbare Drucker: Prusa MINI (180 × 180 × 180 mm), Creality CR20pro (220 × 220 × 250 mm), FLSUN Q5 (Ø 200 × 200 mm), Raise Pro2 (300 × 300 × 300 mm).
  - Bevorzugtes Material: **PETG** (wärmebeständig bis ~80 °C; PLA als Alternative).
  - Exportformate: `.step` (CAD-Austausch) und `.stl` (Slicer, feine Auflösung).
- **Exakte Maße Raspberry Pi 3 Model B+ (Referenz: untere linke Platinenecke = X=0, Y=0):**
  - **Platinenmaß:** `85.0 mm (X) × 56.0 mm (Y)`, Dicke `1.5 mm`, Eckenradius `3.0 mm`.
  - **4× Befestigungsbohrungen (M2.5, Ø 2.75 mm):**
    - Unten-Links: `(3.5, 3.5)`
    - Oben-Links: `(3.5, 52.5)`
    - Unten-Rechts: `(61.5, 3.5)`
    - Oben-Rechts: `(61.5, 52.5)`
  - **Anschlüsse (Y = 0 Kante, Rückseite der Box — inkl. ca. 0.5–1.0 mm Drucktoleranz einplanen):**
    - Micro-USB (Strom): Mitte bei `X = 10.6 mm` (Breite ~8.5 mm, Höhe ~3.5 mm ab Platinenoberseite)
    - HDMI (Typ A): Mitte bei `X = 32.0 mm` (Breite ~16.0 mm, Höhe ~7.0 mm ab Platinenoberseite)
    - 3,5 mm Klinke: Mitte bei `X = 53.5 mm` (Ø ~7.0 mm)
  - **Anschlüsse (X = 85.0 mm Kante, Seitenwand):**
    - RJ45-Ethernet (hinten, an der HDMI-/Strom-Seite, `Y ≈ 10.25 mm`) und 2× Dual-USB-2.0 (`Y ≈ 29.0 mm` und `Y ≈ 47.0 mm`, Richtung GPIO-Seite), stehen ca. `2.5 mm` über die Platinenkante über, Bauhöhe bis `16.0 mm` ab Platinenoberseite.
  - **microSD-Slot (X = 0 Kante, Platinenunterseite):** Mitte bei `Y = 28.0 mm`, Karte steht ca. `2.5 mm` über.
- **Höhenaufbau & Sicherheitsabstände (Z-Achse):**
  - Abstandshalter unten (Standoffs): mind. `4.5 mm` unter Platine.
  - Bauhöhe SoC + aufgeklebter Alu-Kühlkörper: ca. `9.5 mm` über Platinenoberseite (**Aluminium leitet Strom — Kurzschlussgefahr bei Berührung mit Taster-Kontakten!**).
  - Bauhöhe GPIO + Dupont-Stecker: ca. `16–22 mm` über Platinenoberseite.
  - **16-mm-Taster im Deckel:** Bohrung `Ø 16.3–16.5 mm` (Toleranz für 3D-Druck). Einbautiefe unter Deckel inkl. Lötösen und gebogener Kabel ca. `20 mm`.
  - **Empfehlung Positionierung:** Taster im Deckel nicht direkt über dem CPU-Kühlkörper platzieren, sondern versetzt (z. B. über dem vorderen Bereich oder über USB/Ethernet) und mindestens `38–42 mm` lichte Innenhöhe ab Platinenoberseite vorsehen.
- **Gehäuse-Details:**
  - Lüftungsschlitze unten seitlich (Zuluft) und oben seitlich direkt unter dem Deckel (Abluft / Kamineffekt).
  - Kabelzugentlastung (Öse für Kabelbinder) an der Rückseite.
  - Ausreichend breite Standfläche (rutschfest beim Drücken von oben, optional Vertiefungen für Gummifüße).

## 6. Arbeitsweise für Claude Code
- **Für Software-Aufgaben:** Schreibe sauberen, gut kommentierten Python-Code mit robustem Error-Handling (Netzwerkabbrüche, `yt-dlp`-Timeouts, Entprellen des GPIO-Tasters) sowie passende `systemd`-Unit-Dateien und Installationsskripte.
- **Für FreeCAD-Aufgaben:** Erstelle parametrische **FreeCAD-Python-Skripte** (nutze `import FreeCAD as App` und `import Part`), die alle Maße als leicht anpassbare Variablen am Dateianfang definieren, Unterteil und Deckel sauber getrennt erzeugen und direkt als `.step` und `.stl` exportieren können.