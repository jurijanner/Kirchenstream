#!/usr/bin/env bash
# Installiert bzw. aktualisiert yt-dlp und python-vlc (in eigener Python-Umgebung) und Deno.
# Läuft nachts über kirchenstream-update.timer und beim Installieren.
set -euo pipefail

VENV=/opt/kirchenstream/venv
DENO_URL=https://github.com/denoland/deno/releases/latest/download/deno-aarch64-unknown-linux-gnu.zip

log() { echo "[update] $*"; }

# --- yt-dlp ---------------------------------------------------------------
if [[ ! -x "$VENV/bin/python" ]]; then
    log "Lege Python-Umgebung $VENV an"
    python3 -m venv "$VENV"
fi
log "Aktualisiere yt-dlp"
"$VENV/bin/pip" install --disable-pip-version-check --quiet --upgrade "yt-dlp[default]"
log "yt-dlp $("$VENV/bin/yt-dlp" --version)"
# python-vlc: Anbindung an libvlc für die Wiedergabe (passend zu VLC 3)
"$VENV/bin/pip" install --disable-pip-version-check --quiet --upgrade "python-vlc<4"

# --- Deno (JavaScript-Laufzeit, von yt-dlp für YouTube benötigt) ------------
install_deno() {
    local tmp
    tmp=$(mktemp -d)
    log "Lade Deno herunter"
    if curl -fsSL --retry 3 -o "$tmp/deno.zip" "$DENO_URL" && unzip -q -o "$tmp/deno.zip" -d "$tmp"; then
        install -m 755 "$tmp/deno" /usr/local/bin/deno
        rm -rf "$tmp"
    else
        rm -rf "$tmp"
        log "FEHLER: Deno konnte nicht heruntergeladen werden"
        return 1
    fi
}

if [[ "$(uname -m)" != "aarch64" ]]; then
    log "WARNUNG: kein 64-Bit-System – Deno wird übersprungen"
elif ! command -v deno >/dev/null 2>&1; then
    install_deno
else
    log "Aktualisiere Deno"
    deno upgrade --quiet || { log "deno upgrade fehlgeschlagen, lade neu"; install_deno; }
fi
command -v deno >/dev/null 2>&1 && log "$(deno --version | head -n1)"
log "fertig"
