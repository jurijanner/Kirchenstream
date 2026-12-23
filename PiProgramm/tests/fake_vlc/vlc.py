"""Minimales Double von python-vlc für die Tests von vlc_worker/VlcPlayer.

URLs mit "eof" enden nach kurzer Zeit, "stall" bleibt stehen (Zeit läuft nicht),
"fail" meldet einen Fehler, "crash" beendet den Prozess.
"""

import os
import threading
import time


class EventType:
    MediaPlayerPlaying = "playing"
    MediaPlayerEndReached = "end"
    MediaPlayerEncounteredError = "error"
    MediaPlayerBuffering = "buffering"


class _U:
    new_cache = 100.0


class _Event:
    u = _U()


class _EventManager:
    def __init__(self):
        self.callbacks = {}

    def event_attach(self, kind, callback):
        self.callbacks[kind] = callback

    def fire(self, kind):
        if kind in self.callbacks:
            self.callbacks[kind](_Event())


class Media:
    def __init__(self, url):
        self.url = url
        self.options = []

    def add_option(self, option):
        self.options.append(option)

    def release(self):
        pass


class MediaPlayer:
    def __init__(self):
        self.em = _EventManager()
        self.media = None
        self.started = None
        self.generation = 0

    def event_manager(self):
        return self.em

    def set_media(self, media):
        self.media = media

    def play(self):
        self.generation += 1
        gen = self.generation
        url = self.media.url
        if url.endswith(".png"):
            return

        def run():
            time.sleep(0.05)
            if gen != self.generation:
                return
            if "crash" in url:
                os._exit(3)
            if "fail" in url:
                self.em.fire(EventType.MediaPlayerEncounteredError)
                return
            self.started = None if ("stall" in url or "hang" in url) else time.monotonic()
            self.em.fire(EventType.MediaPlayerPlaying)
            if "eof" in url:
                time.sleep(0.3)
                if gen == self.generation:
                    self.em.fire(EventType.MediaPlayerEndReached)

        threading.Thread(target=run, daemon=True).start()

    def stop(self):
        self.generation += 1
        self.started = None
        if self.media is not None and "hang" in self.media.url:
            time.sleep(60)  # libvlc blockiert beim Stoppen eines hängenden Streams

    def get_time(self):
        return int((time.monotonic() - self.started) * 1000) if self.started else 0

    def release(self):
        pass


class Instance:
    def __init__(self, args):
        self.args = args

    def media_player_new(self):
        return MediaPlayer()

    def media_new(self, url):
        return Media(url)

    def release(self):
        pass
