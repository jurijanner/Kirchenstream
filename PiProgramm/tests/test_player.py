"""Tests der mpv-Steuerung gegen ein mpv-Double (tests/fake_mpv.py)."""

import asyncio
import sys
from pathlib import Path

from kirchenstream.config import PlayerConfig, StreamConfig
from kirchenstream.player import MpvPlayer
from kirchenstream.screens import Screen
from kirchenstream.stream import PlayTarget

FAKE = Path(__file__).with_name("fake_mpv.py")


def make_player(tmp_path, **kw):
    cfg = PlayerConfig(mpv=sys.executable, extra_args=[], **kw)
    player = MpvPlayer(cfg, StreamConfig(), tmp_path)
    # Das Double wird als Skript über den Python-Interpreter gestartet.
    original = player.command_line
    player.command_line = lambda: [original()[0], str(FAKE), *original()[1:]]
    return player


def test_command_line_contains_hardware_options(tmp_path):
    player = MpvPlayer(PlayerConfig(), StreamConfig(), tmp_path)
    cmd = player.command_line()
    assert "--hwdec=no" in cmd and "--vd-lavc-skiploopfilter=nonref" in cmd
    assert "--gpu-context=drm" in cmd
    assert any(a.startswith("--ytdl-format=") and "fps<=30" in a for a in cmd)
    assert "--audio-device=alsa/sysdefault:CARD=vc4hdmi" in cmd


def test_screen_then_stream_until_eof(tmp_path):
    async def scenario():
        player = make_player(tmp_path)
        await player.start()
        await player.show_screen(Screen("wait", "Bitte warten", "", tmp_path / "wait.png"))
        await player.play(PlayTarget("https://x/eof.m3u8", "Test", True))
        reason = await asyncio.wait_for(player.wait_ended(), 3)
        assert reason == "eof"
        await player.stop()
        assert not player.running

    asyncio.run(scenario())


def test_stall_is_detected(tmp_path):
    async def scenario():
        player = make_player(tmp_path, stall_timeout=0.5)
        await player.start()
        await player.play(PlayTarget("https://x/stall.m3u8", "Test", True))
        reason = await asyncio.wait_for(player.wait_ended(), 5)
        assert reason == "stall"
        await player.stop()

    asyncio.run(scenario())


def test_crash_is_detected(tmp_path):
    async def scenario():
        player = make_player(tmp_path)
        await player.start()
        await player.play(PlayTarget("https://x/crash.m3u8", "Test", True))
        reason = await asyncio.wait_for(player.wait_ended(), 3)
        assert reason == "crash"
        await player.stop()

    asyncio.run(scenario())


def test_replacing_stream_with_screen_does_not_end(tmp_path):
    async def scenario():
        player = make_player(tmp_path)
        await player.start()
        await player.play(PlayTarget("https://x/live.m3u8", "Test", True))
        await player.show_screen(Screen("reconnect", "Bitte warten", "", tmp_path / "r.png"))
        await asyncio.sleep(0.3)
        assert player._ended is not None and not player._ended.done()
        await player.stop()

    asyncio.run(scenario())
