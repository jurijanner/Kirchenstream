"""Tests von VlcPlayer und vlc_worker gegen ein python-vlc-Double (tests/fake_vlc)."""

import asyncio
import sys
from pathlib import Path

import pytest

from kirchenstream.config import PlayerConfig
from kirchenstream.screens import Screen
from kirchenstream.stream import PlayTarget
from kirchenstream.vlc_player import VlcPlayer
from kirchenstream.vlc_worker import vlc_arguments

FAKE_VLC = str(Path(__file__).with_name("fake_vlc"))


@pytest.fixture
def player(monkeypatch):
    monkeypatch.setenv("PYTHONPATH", FAKE_VLC)
    return VlcPlayer(PlayerConfig(vlc_python=sys.executable, stall_timeout=0.5))


def test_vlc_arguments_use_drm_and_alsa_device():
    args = vlc_arguments({"audio_device": "alsa/sysdefault:CARD=Headphones", "network_caching": 2000})
    assert "--vout=drm_vout" in args
    assert "--alsa-audio-device=sysdefault:CARD=Headphones" in args
    assert "--network-caching=2000" in args


def test_screen_then_stream_until_eof(player, tmp_path):
    async def scenario():
        await player.start()
        await player.show_screen(Screen("wait", "Bitte warten", "", tmp_path / "wait.png"))
        await player.play(PlayTarget("https://x/eof.m3u8", "Test", True))
        assert await asyncio.wait_for(player.wait_ended(), 5) == "eof"
        await player.stop()
        assert not player.running

    asyncio.run(scenario())


def test_error_is_reported(player):
    async def scenario():
        await player.start()
        await player.play(PlayTarget("https://x/fail.m3u8", "Test", True, audio_url="https://x/a"))
        assert await asyncio.wait_for(player.wait_ended(), 5) == "error"
        await player.stop()

    asyncio.run(scenario())


def test_stall_is_detected(player):
    async def scenario():
        await player.start()
        await player.play(PlayTarget("https://x/stall.m3u8", "Test", True))
        assert await asyncio.wait_for(player.wait_ended(), 5) == "stall"
        await player.stop()

    asyncio.run(scenario())


def test_crash_is_detected(player):
    async def scenario():
        await player.start()
        await player.play(PlayTarget("https://x/crash.m3u8", "Test", True))
        assert await asyncio.wait_for(player.wait_ended(), 5) == "crash"
        await player.stop()

    asyncio.run(scenario())


def test_switching_to_screen_does_not_end_stream_future(player, tmp_path):
    async def scenario():
        await player.start()
        await player.play(PlayTarget("https://x/eof.m3u8", "Test", True))
        await player.show_screen(Screen("reconnect", "x", "", tmp_path / "r.png"))
        await asyncio.sleep(0.6)
        assert not player._ended.done()
        await player.stop()

    asyncio.run(scenario())


def test_missing_python_vlc_fails_cleanly(monkeypatch, tmp_path):
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))  # kein vlc-Modul
    p = VlcPlayer(PlayerConfig(vlc_python=sys.executable))

    async def scenario():
        with pytest.raises(Exception, match="VLC"):
            await p.start()
        assert not p.running

    asyncio.run(scenario())


def test_hanging_vlc_is_restarted_for_next_screen(player, tmp_path):
    """Netz weg: Stream hängt, VLC blockiert beim Stoppen. Die Tafel muss trotzdem kommen."""
    async def scenario():
        await player.start()
        first_pid = player._proc.pid
        await player.play(PlayTarget("https://x/hang.m3u8", "Test", True))
        assert await asyncio.wait_for(player.wait_ended(), 5) == "stall"
        await asyncio.wait_for(
            player.show_screen(Screen("reconnect", "x", "", tmp_path / "r.png")), 15)
        assert player.running and player._proc.pid != first_pid
        await asyncio.wait_for(player.stop(), 10)

    asyncio.run(scenario())
