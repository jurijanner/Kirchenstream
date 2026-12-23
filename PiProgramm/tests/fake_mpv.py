#!/usr/bin/env python3
"""Minimales mpv-Double: beantwortet IPC-Befehle wie mpv und erzeugt Ereignisse.

URLs mit "eof" enden nach kurzer Zeit von selbst, URLs mit "stall" bleiben im
Puffern hängen, URLs mit "crash" beenden den Prozess.
"""

import json
import socket
import sys
import threading
import time

path = next(a.split("=", 1)[1] for a in sys.argv if a.startswith("--input-ipc-server="))
server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
server.bind(path)
server.listen(1)
conn, _ = server.accept()
lock = threading.Lock()
entry = 0


def send(obj):
    with lock:
        conn.sendall((json.dumps(obj) + "\n").encode())


def later(delay, obj):
    def run():
        time.sleep(delay)
        send(obj)
    threading.Thread(target=run, daemon=True).start()


buf = b""
while True:
    data = conn.recv(4096)
    if not data:
        break
    buf += data
    while b"\n" in buf:
        line, buf = buf.split(b"\n", 1)
        msg = json.loads(line)
        cmd = msg.get("command")
        rid = msg.get("request_id")
        name = cmd["name"] if isinstance(cmd, dict) else cmd[0]
        if name == "quit":
            sys.exit(0)
        if name == "loadfile":
            url = cmd["url"] if isinstance(cmd, dict) else cmd[1]
            if entry:
                send({"event": "end-file", "reason": "stop", "playlist_entry_id": entry})
            entry += 1
            send({"request_id": rid, "error": "success", "data": {"playlist_entry_id": entry}})
            send({"event": "start-file", "playlist_entry_id": entry})
            if "crash" in url:
                sys.exit(3)
            if "stall" in url:
                send({"event": "property-change", "name": "paused-for-cache", "data": True, "id": 1})
                continue
            send({"event": "playback-restart"})
            if "eof" in url:
                later(0.2, {"event": "end-file", "reason": "eof", "playlist_entry_id": entry})
            continue
        send({"request_id": rid, "error": "success", "data": None})
