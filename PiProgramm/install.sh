#!/usr/bin/env bash
# Kirchenstream – Installation und Aktualisierung auf dem Raspberry Pi.
#
# Aufruf (im Ordner PiProgramm):
#     sudo ./install.sh              installieren oder aktualisieren
#     sudo ./install.sh --keep-wifi  WLAN nicht abschalten
#
# Das Skript kann beliebig oft ausgeführt werden. Eine vorhandene
# Konfiguration in /etc/kirchenstream/config.toml wird nie überschrieben.
set -euo pipefail

SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR=/opt/kirchenstream
CONF_DIR=/etc/kirchenstream
SERVICE_USER=kirchenstream
SERVICE=livestream-button.service
BOOT_DIR=/boot/firmware
[[ -d "$BOOT_DIR" ]] || BOOT_DIR=/boot
BOOT_CONFIG="$BOOT_DIR/config.txt"
BOOT_CMDLINE="$BOOT_DIR/cmdline.txt"
KEEP_WIFI=0
REBOOT_NEEDED=0

for arg in "$@"; do
    case "$arg" in
        --keep-wifi) KEEP_WIFI=1 ;;
        -h|--help) sed -n '2,10p' "$0"; exit 0 ;;
        *) echo "Unbekannte Option: $arg" >&2; exit 1 ;;
    esac
done

step() { echo; echo "==> $*"; }
info() { echo "    $*"; }

if [[ $EUID -ne 0 ]]; then
    echo "Bitte mit sudo ausführen: sudo $0" >&2
    exit 1
fi
if [[ "$(uname -m)" != "aarch64" ]]; then
    echo "WARNUNG: Kein 64-Bit-System erkannt. Deno (für yt-dlp) gibt es nur für 64 Bit." >&2
fi

# ---------------------------------------------------------------------------
step "Pakete installieren"
apt-get update -q
DEBIAN_FRONTEND=noninteractive apt-get install -y -q --no-install-recommends \
    vlc-bin vlc-plugin-base vlc-plugin-video-output mpv \
    v4l-utils python3 python3-venv python3-gpiozero python3-lgpio python3-pil \
    fonts-dejavu-core curl unzip ca-certificates libcap2-bin

# ---------------------------------------------------------------------------
step "Benutzer $SERVICE_USER anlegen"
if ! id "$SERVICE_USER" >/dev/null 2>&1; then
    useradd --system --home-dir /var/lib/kirchenstream --no-create-home \
        --shell /usr/sbin/nologin "$SERVICE_USER"
    info "angelegt"
fi
# Zugriff auf Bildausgabe (video, render), Ton (audio), Taster (gpio)
for group in video render audio gpio; do
    if getent group "$group" >/dev/null; then
        usermod -aG "$group" "$SERVICE_USER"
    else
        info "Gruppe $group fehlt – übersprungen"
    fi
done

# ---------------------------------------------------------------------------
step "Programm nach $APP_DIR kopieren"
mkdir -p "$APP_DIR"
rm -rf "$APP_DIR/app.new"
mkdir -p "$APP_DIR/app.new"
cp -r "$SRC_DIR/kirchenstream" "$APP_DIR/app.new/"
find "$APP_DIR/app.new" -name '__pycache__' -type d -prune -exec rm -rf {} +
rm -rf "$APP_DIR/app"
mv "$APP_DIR/app.new" "$APP_DIR/app"
install -m 755 "$SRC_DIR/update-tools.sh" "$APP_DIR/update-tools.sh"
# Kurzbefehl "kirchenstream" für Tests, z. B. kirchenstream --test-resolve
cat > /usr/local/bin/kirchenstream <<'EOF'
#!/bin/sh
PYTHONPATH=/opt/kirchenstream/app exec /usr/bin/python3 -m kirchenstream "$@"
EOF
chmod 755 /usr/local/bin/kirchenstream
info "Version: $(PYTHONPATH=$APP_DIR/app python3 -m kirchenstream --version)"

# ---------------------------------------------------------------------------
step "yt-dlp, python-vlc und Deno installieren/aktualisieren"
"$APP_DIR/update-tools.sh"

# ---------------------------------------------------------------------------
step "Konfiguration"
mkdir -p "$CONF_DIR"
if [[ -f "$CONF_DIR/config.toml" ]]; then
    info "$CONF_DIR/config.toml vorhanden – bleibt unverändert"
else
    install -m 644 "$SRC_DIR/config/config.example.toml" "$CONF_DIR/config.toml"
    info "$CONF_DIR/config.toml angelegt"
fi
install -m 644 "$SRC_DIR/config/config.example.toml" "$CONF_DIR/config.example.toml"
if ! PYTHONPATH="$APP_DIR/app" python3 -m kirchenstream --config "$CONF_DIR/config.toml" --check-config >/dev/null; then
    echo "FEHLER in $CONF_DIR/config.toml – bitte prüfen: kirchenstream --check-config" >&2
    exit 1
fi

# ---------------------------------------------------------------------------
step "Bootkonfiguration ($BOOT_CONFIG)"
# Unser Block steht zwischen festen Markierungen und wird bei jedem Lauf ersetzt.
BLOCK_START="# >>> kirchenstream >>>"
BLOCK_END="# <<< kirchenstream <<<"
{
    echo "$BLOCK_START"
    echo "[all]"
    echo "# Fernseher beim Booten NICHT per CEC einschalten (wichtig nach Stromausfall)"
    echo "hdmi_ignore_cec_init=1"
    echo "# Bluetooth wird nicht gebraucht"
    echo "dtoverlay=disable-bt"
    if [[ $KEEP_WIFI -eq 0 ]]; then
        echo "# WLAN wird nicht gebraucht (Pi hängt am LAN)"
        echo "dtoverlay=disable-wifi"
    fi
    echo "$BLOCK_END"
} > /tmp/kirchenstream-block.txt
cp -n "$BOOT_CONFIG" "$BOOT_CONFIG.vor-kirchenstream" 2>/dev/null || true
OLD_HASH=$(md5sum "$BOOT_CONFIG" | cut -d' ' -f1)
sed -i "/^$BLOCK_START\$/,/^$BLOCK_END\$/d" "$BOOT_CONFIG"
cat /tmp/kirchenstream-block.txt >> "$BOOT_CONFIG"
rm -f /tmp/kirchenstream-block.txt
if [[ "$(md5sum "$BOOT_CONFIG" | cut -d' ' -f1)" != "$OLD_HASH" ]]; then
    REBOOT_NEEDED=1
    info "geändert (Sicherung: $BOOT_CONFIG.vor-kirchenstream)"
else
    info "unverändert"
fi

step "Kernel-Kommandozeile ($BOOT_CMDLINE)"
# Keine blinkende Schreibmarke, kein Logo, wenig Meldungen auf dem Bildschirm
cp -n "$BOOT_CMDLINE" "$BOOT_CMDLINE.vor-kirchenstream" 2>/dev/null || true
CMDLINE=$(head -n1 "$BOOT_CMDLINE")
# Startmeldungen auf die unsichtbare Konsole 3 statt auf den Bildschirm
NEW_CMDLINE=$(sed -E 's/(^| )console=tty1( |$)/\1console=tty3\2/' <<<"$CMDLINE")
for token in consoleblank=0 vt.global_cursor_default=0 logo.nologo loglevel=3 quiet; do
    key="${token%%=*}"
    if ! grep -qE "(^| )${key}(=| |$)" <<<"$NEW_CMDLINE"; then
        NEW_CMDLINE="$NEW_CMDLINE $token"
    fi
done
if [[ "$NEW_CMDLINE" != "$CMDLINE" ]]; then
    echo "$NEW_CMDLINE" > "$BOOT_CMDLINE"
    REBOOT_NEEDED=1
    info "geändert"
else
    info "unverändert"
fi

# ---------------------------------------------------------------------------
step "System für Dauerbetrieb einrichten"
# Protokolle nur im RAM: schont die SD-Karte, wenn der Stecker gezogen wird
mkdir -p /etc/systemd/journald.conf.d
cat > /etc/systemd/journald.conf.d/kirchenstream.conf <<'EOF'
[Journal]
Storage=volatile
RuntimeMaxUse=32M
EOF
# Hardware-Watchdog: startet den Pi neu, falls das System komplett hängt
mkdir -p /etc/systemd/system.conf.d
cat > /etc/systemd/system.conf.d/kirchenstream-watchdog.conf <<'EOF'
[Manager]
RuntimeWatchdogSec=15s
RebootWatchdogSec=2min
EOF
# Keine Anmeldeaufforderung auf dem Fernseher (Wartung erfolgt per SSH)
systemctl disable getty@tty1.service >/dev/null 2>&1 || true
# Auslagerungsdatei auf der SD-Karte vermeiden (zram im RAM bleibt erhalten)
if systemctl list-unit-files dphys-swapfile.service >/dev/null 2>&1; then
    systemctl disable --now dphys-swapfile.service >/dev/null 2>&1 || true
fi
systemctl disable --now hciuart.service bluetooth.service >/dev/null 2>&1 || true
systemctl restart systemd-journald

# ---------------------------------------------------------------------------
step "Dienste einrichten"
install -m 644 "$SRC_DIR/systemd/livestream-button.service" /etc/systemd/system/
install -m 644 "$SRC_DIR/systemd/kirchenstream-update.service" /etc/systemd/system/
install -m 644 "$SRC_DIR/systemd/kirchenstream-update.timer" /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now kirchenstream-update.timer >/dev/null
systemctl enable "$SERVICE" >/dev/null
systemctl restart "$SERVICE"
sleep 3
if systemctl is-active --quiet "$SERVICE"; then
    info "$SERVICE läuft"
else
    echo "FEHLER: $SERVICE läuft nicht. Protokoll: journalctl -u $SERVICE -n 50" >&2
fi

echo
echo "Fertig."
if [[ $REBOOT_NEEDED -eq 1 ]]; then
    echo "Bitte einmal neu starten, damit die Bootkonfiguration greift:  sudo reboot"
fi
echo "Protokoll ansehen:       journalctl -u $SERVICE -f"
echo "Tastendruck simulieren:  sudo systemctl kill -s SIGUSR1 $SERVICE"
