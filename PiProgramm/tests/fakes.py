"""Nachbildungen von mpv, Fernseher und YouTube für die Tests."""

from __future__ import annotations

import asyncio

from kirchenstream.stream import PlayTarget, ResolveResult, Status

LIVE = ResolveResult(Status.LIVE, PlayTarget("https://example/live.m3u8", "Gottesdienst", True))
NOT_LIVE = ResolveResult(Status.NOT_LIVE)
NO_NETWORK = ResolveResult(Status.NO_NETWORK)


class FakePlayer:
    def __init__(self):
        self.running = False
        self.screens: list[str] = []
        self.played: list[str] = []
        self.starts = 0
        self.stops = 0
        self._ended: asyncio.Future | None = None

    async def start(self):
        self.running = True
        self.starts += 1

    async def stop(self):
        self.running = False
        self.stops += 1
        if self._ended and not self._ended.done():
            self._ended.set_result("stopped")

    async def show_screen(self, screen):
        self.screens.append(screen.kind)

    async def play(self, target):
        self.played.append(target.url)
        self._ended = asyncio.get_running_loop().create_future()

    async def wait_ended(self):
        return await asyncio.shield(self._ended)

    def end(self, reason="eof"):
        """Test: Stream endet von selbst."""
        self._ended.set_result(reason)


class FakeCec:
    def __init__(self, available=True, power="standby"):
        self.available = available
        self.phys_addr = "1.0.0.0"
        self.power = power
        self.active_source = None
        self.calls: list[str] = []
        self.hdmi_reconnected = False

    def take_hdmi_reconnected(self):
        value, self.hdmi_reconnected = self.hdmi_reconnected, False
        return value

    def schedule_reassert(self, delay=5.0):
        self.calls.append("reassert_later")

    async def start(self):
        self.calls.append("start")

    async def close(self):
        self.calls.append("close")

    async def tv_power(self):
        self.calls.append("tv_power")
        return self.power if self.available else None

    async def power_on_and_select(self, initial_power=None):
        self.calls.append("power_on")

    async def assert_active_source(self):
        self.calls.append("assert")

    async def query_active_source(self):
        self.calls.append("query")
        return self.active_source

    async def release(self, tv_was_on):
        self.calls.append(f"release:{'on' if tv_was_on else 'off'}")

    def end_session(self):
        self.calls.append("end_session")


class FakeResolver:
    def __init__(self, *results, delay=0.0):
        self.results = list(results)
        self.delay = delay
        self.calls = 0

    async def resolve(self):
        self.calls += 1
        if self.delay:
            await asyncio.sleep(self.delay)
        if len(self.results) > 1:
            return self.results.pop(0)
        return self.results[0]


class FakeSchedule:
    def __init__(self, start=None):
        self.start = start
        self.calls = 0

    async def next_start(self):
        self.calls += 1
        return self.start
