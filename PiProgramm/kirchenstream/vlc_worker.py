"""Hilfsprozess für die Wiedergabe mit VLC (libvlc über das Paket python-vlc).

Läuft als eigener Prozess, damit ein Hänger oder Absturz in libvlc nie das
Hauptprogramm blockiert. Der Raspberry-Pi-Build von VLC dekodiert H.264 auf dem
Video-Chip und gibt das Bild ohne Umweg über die CPU direkt per DRM aus.

Steuerung über JSON-Zeilen:
  stdin  (Befehle):  {"cmd": "load", "request_id": 1, "id": 7, "kind": "stream"|"image",
                      "url": "...", "audio_url": "..."}
                     {"cmd": "stop", "request_id": 2}   {"cmd": "quit"}
  stdout (Ereignisse): {"event": "ready"} {"event": "ack", "request_id": 1}
                       {"event": "playing"|"buffering"|"ended"|"time", "id": 7, ...}

Dieses Modul importiert nur die Standardbibliothek und vlc.
"""

from __future__ import annotations

import json
import queue
import sys
import threading
import time

_out_lock = threading.Lock()


def emit(obj: dict) -> None:
    with _out_lock:
        sys.stdout.write(json.dumps(obj) + "\n")
        sys.stdout.flush()


def vlc_arguments(opts: dict) -> list[str]:
    args = [
        "--no-xlib",
        "--quiet",
        "--vout=drm_vout",          # Bild direkt per DRM/KMS, ohne Desktop
        "--aout=alsa",
        "--no-video-title-show",
        "--no-osd",
        "--no-spu",
        "--no-snapshot-preview",
        "--no-sub-autodetect-file",
        f"--network-caching={int(opts.get('network_caching', 3000))}",
    ]
    device = opts.get("audio_device")
    if device and device != "auto":
        if device.startswith("alsa/"):
            device = device[len("alsa/"):]
        args.append(f"--alsa-audio-device={device}")
    args.extend(opts.get("extra_args", []))
    return args


def _read_commands(events: queue.Queue) -> None:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            events.put(("cmd", json.loads(line)))
        except json.JSONDecodeError:
            continue
    events.put(("cmd", {"cmd": "quit"}))  # Hauptprogramm ist weg


def _drain_player_events(events: queue.Queue) -> None:
    """Verwirft noch ausstehende Ereignisse des vorherigen Mediums, Befehle bleiben erhalten."""
    keep = []
    while True:
        try:
            item = events.get_nowait()
        except queue.Empty:
            break
        if item[0] == "cmd":
            keep.append(item)
    for item in keep:
        events.put(item)


def main(argv: list[str]) -> int:
    opts = json.loads(argv[1]) if len(argv) > 1 else {}
    try:
        import vlc
    except ImportError as exc:
        emit({"event": "fatal", "message": f"python-vlc fehlt: {exc}"})
        return 2

    instance = vlc.Instance(vlc_arguments(opts))
    if instance is None:
        emit({"event": "fatal", "message": "libvlc konnte nicht gestartet werden"})
        return 2
    player = instance.media_player_new()
    events: queue.Queue = queue.Queue()

    # Rückmeldungen von libvlc kommen in einem libvlc-Thread an. Dort darf libvlc
    # nicht aufgerufen werden, deshalb nur in die Warteschlange legen.
    em = player.event_manager()
    E = vlc.EventType
    em.event_attach(E.MediaPlayerPlaying, lambda e: events.put(("playing", None)))
    em.event_attach(E.MediaPlayerEndReached, lambda e: events.put(("ended", "eof")))
    em.event_attach(E.MediaPlayerEncounteredError, lambda e: events.put(("ended", "error")))
    em.event_attach(E.MediaPlayerBuffering, lambda e: events.put(("buffering", e.u.new_cache)))

    threading.Thread(target=_read_commands, args=(events,), daemon=True).start()
    emit({"event": "ready"})

    current_id = None
    current_kind = None
    next_tick = 0.0
    while True:
        try:
            kind, data = events.get(timeout=0.5)
        except queue.Empty:
            kind, data = None, None

        if kind == "cmd":
            cmd = data.get("cmd")
            if cmd == "quit":
                break
            if cmd in ("load", "stop"):
                player.stop()
                _drain_player_events(events)
                current_id = current_kind = None
            if cmd == "load":
                media = instance.media_new(data["url"])
                if data.get("audio_url"):
                    media.add_option(f":input-slave={data['audio_url']}")
                if data.get("kind") == "image":
                    media.add_option(":image-duration=-1")  # Bild bleibt stehen
                player.set_media(media)
                media.release()
                player.play()
                current_id, current_kind = data.get("id"), data.get("kind")
            emit({"event": "ack", "request_id": data.get("request_id")})
        elif kind is not None and current_id is not None:
            msg = {"event": kind, "id": current_id}
            if kind == "ended":
                msg["reason"] = data
            elif kind == "buffering":
                msg["percent"] = data
                if data is not None and data < 100 and int(data) % 25:
                    msg = None  # nicht jede Pufferstufe melden
            if msg:
                emit(msg)

        now = time.monotonic()
        if current_id is not None and current_kind == "stream" and now >= next_tick:
            emit({"event": "time", "id": current_id, "ms": player.get_time()})
            next_tick = now + 1.0

    player.stop()
    player.release()
    instance.release()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
