"""Tests der Ablaufsteuerung mit nachgebildeter Hardware."""

import asyncio
from datetime import datetime

from fakes import LIVE, NO_NETWORK, NOT_LIVE, FakeCec, FakePlayer, FakeResolver

from kirchenstream.app import App, State
from kirchenstream.config import Config
from kirchenstream.screens import Screens


def make_app(tmp_path, resolver, cec=None, **timing):
    cfg = Config()
    cfg.button.lockout = 0
    cfg.timing.notice_duration = 0.05
    cfg.timing.ended_duration = 0.05
    cfg.timing.reconnect_interval = 0.01
    cfg.timing.reconnect_window = 0.2
    for key, value in timing.items():
        setattr(cfg.timing, key, value)
    player = FakePlayer()
    cec = cec or FakeCec()
    app = App(cfg, player, cec, resolver, Screens(cfg.screens, tmp_path))
    return app, player, cec


async def until(predicate, timeout=2.0):
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("Bedingung nicht erreicht")
        await asyncio.sleep(0.005)


def test_not_live_shows_notice_and_puts_tv_to_standby(tmp_path):
    async def scenario():
        app, player, cec = make_app(tmp_path, FakeResolver(NOT_LIVE))
        app.press()
        await app.session_task
        assert player.screens == ["wait", "not_live"]
        assert player.played == []
        assert cec.calls == ["tv_power", "power_on", "release:off"]
        assert app.state is State.IDLE
        assert not player.running

    asyncio.run(scenario())


def test_live_plays_and_second_press_stops(tmp_path):
    async def scenario():
        app, player, cec = make_app(tmp_path, FakeResolver(LIVE), cec=FakeCec(power="standby"))
        app.press()
        await until(lambda: app.state is State.PLAYING)
        assert player.played == [LIVE.target.url]
        cec.power = "on"  # TV ist inzwischen an und zeigt den Pi
        app.press()
        await app.session_task
        assert "query" in cec.calls  # niemand meldet eine andere Quelle → beenden
        assert cec.calls[-1] == "release:off"  # vorher aus → Standby
        assert app.state is State.IDLE

    asyncio.run(scenario())


def test_tv_was_on_is_remembered_for_release(tmp_path):
    async def scenario():
        app, player, cec = make_app(tmp_path, FakeResolver(NOT_LIVE), cec=FakeCec(power="on"))
        app.press()
        await app.session_task
        assert cec.calls[-1] == "release:on"

    asyncio.run(scenario())


def test_user_switches_to_satellite_stops_without_touching_tv(tmp_path):
    async def scenario():
        app, player, cec = make_app(tmp_path, FakeResolver(LIVE))
        app.press()
        await until(lambda: app.state is State.PLAYING)
        app.on_cec_event("source_lost", {"phys_addr": "0.0.0.0"})
        await app.session_task
        assert cec.calls[-1] == "end_session"
        assert not any(c.startswith("release") for c in cec.calls)
        assert not player.running

    asyncio.run(scenario())


def test_tv_switched_off_by_remote_during_notice(tmp_path):
    async def scenario():
        app, player, cec = make_app(tmp_path, FakeResolver(NOT_LIVE), notice_duration=5)
        app.press()
        await until(lambda: app.state is State.NOTICE)
        app.on_cec_event("tv_standby", {})
        await app.session_task
        assert cec.calls[-1] == "end_session"

    asyncio.run(scenario())


def test_press_during_notice_ends_early(tmp_path):
    async def scenario():
        app, player, cec = make_app(tmp_path, FakeResolver(NOT_LIVE), notice_duration=5)
        app.press()
        await until(lambda: app.state is State.NOTICE)
        app.press()
        await asyncio.wait_for(app.session_task, 1)
        assert cec.calls[-1] == "release:off"

    asyncio.run(scenario())


def test_presses_during_start_are_ignored(tmp_path):
    async def scenario():
        resolver = FakeResolver(NOT_LIVE, delay=0.1)
        app, player, cec = make_app(tmp_path, resolver)
        app.press()
        first = app.session_task
        await until(lambda: app.state is State.STARTING)
        app.press()
        app.press()
        assert app.session_task is first
        await first
        assert resolver.calls == 1

    asyncio.run(scenario())


def test_lockout_blocks_double_press(tmp_path):
    async def scenario():
        app, player, cec = make_app(tmp_path, FakeResolver(LIVE))
        app.cfg.button.lockout = 10
        app.press()
        await until(lambda: app.state is State.PLAYING)
        app.press()  # innerhalb der Sperrzeit
        await asyncio.sleep(0.05)
        assert app.state is State.PLAYING
        app.on_cec_event("source_lost", {})
        await app.session_task

    asyncio.run(scenario())


def test_stream_end_shows_ended_screen(tmp_path):
    async def scenario():
        app, player, cec = make_app(tmp_path, FakeResolver(LIVE, NOT_LIVE))
        app.press()
        await until(lambda: app.state is State.PLAYING)
        player.end("eof")
        await app.session_task
        assert player.screens == ["wait", "reconnect", "ended"]
        assert cec.calls[-1] == "release:off"

    asyncio.run(scenario())


def test_stream_interruption_reconnects(tmp_path):
    async def scenario():
        app, player, cec = make_app(tmp_path, FakeResolver(LIVE, NO_NETWORK, LIVE))
        app.press()
        await until(lambda: app.state is State.PLAYING)
        player.end("error")
        await until(lambda: len(player.played) == 2)
        await until(lambda: app.state is State.PLAYING)
        assert "reconnect" in player.screens
        cec.power = "on"
        app.press()
        await app.session_task

    asyncio.run(scenario())


def test_reconnect_gives_up_after_window(tmp_path):
    async def scenario():
        app, player, cec = make_app(tmp_path, FakeResolver(LIVE, NO_NETWORK))
        app.press()
        await until(lambda: app.state is State.PLAYING)
        player.end("stall")
        await app.session_task
        assert player.screens[-1] == "no_network"
        assert cec.calls[-1] == "release:off"

    asyncio.run(scenario())


def test_press_while_tv_off_switches_tv_back_on(tmp_path):
    async def scenario():
        app, player, cec = make_app(tmp_path, FakeResolver(LIVE), cec=FakeCec(power="standby"))
        app.press()
        await until(lambda: app.state is State.PLAYING)
        app.press()  # TV wurde mit der Fernbedienung ausgeschaltet, ohne CEC-Meldung
        await until(lambda: cec.calls.count("power_on") == 2)
        assert app.state is State.PLAYING
        app.on_cec_event("source_lost", {})
        await app.session_task

    asyncio.run(scenario())


def test_press_while_tv_shows_other_source_switches_back(tmp_path):
    async def scenario():
        app, player, cec = make_app(tmp_path, FakeResolver(LIVE), cec=FakeCec(power="on"))
        app.cfg.cec.smart_press_query = True
        app.press()
        await until(lambda: app.state is State.PLAYING)
        cec.active_source = "0.0.0.0"  # TV meldet: Sat-Tuner aktiv
        app.press()
        await until(lambda: "assert" in cec.calls)
        assert app.state is State.PLAYING
        app.on_cec_event("source_lost", {})
        await app.session_task

    asyncio.run(scenario())


def test_works_without_cec(tmp_path):
    async def scenario():
        app, player, cec = make_app(tmp_path, FakeResolver(LIVE), cec=FakeCec(available=False))
        app.press()
        await until(lambda: app.state is State.PLAYING)
        app.press()
        await app.session_task
        assert "query" not in cec.calls  # ohne CEC: Druck beendet direkt
        assert app.state is State.IDLE

    asyncio.run(scenario())


def test_shutdown_during_playback_leaves_tv_alone(tmp_path):
    async def scenario():
        app, player, cec = make_app(tmp_path, FakeResolver(LIVE))
        app.press()
        await until(lambda: app.state is State.PLAYING)
        await app.shutdown()
        assert not any(c.startswith("release") for c in cec.calls)
        assert not player.running

    asyncio.run(scenario())


def test_press_when_tv_does_not_answer_stops(tmp_path):
    async def scenario():
        app, player, cec = make_app(tmp_path, FakeResolver(LIVE), cec=FakeCec(power=None))
        app.press()
        await until(lambda: app.state is State.PLAYING)
        app.press()
        await app.session_task
        assert "query" not in cec.calls
        assert app.state is State.IDLE

    asyncio.run(scenario())


# ---------------------------------------------------------------- angekündigte Übertragungen

from fakes import FakeSchedule  # noqa: E402

from kirchenstream.stream import ResolveResult, Status  # noqa: E402


def make_sched_app(tmp_path, resolver, start_in, clock):
    app, player, cec = make_app(tmp_path, resolver)
    app.cfg.timing.wait_poll_interval = 0.01
    app.schedule = FakeSchedule(clock[0] + start_in if start_in is not None else None)
    app.wallclock = lambda: clock[0]
    return app, player, cec


def test_next_stream_far_away_is_announced(tmp_path):
    async def scenario():
        clock = [1_800_000_000.0]
        app, player, cec = make_sched_app(tmp_path, FakeResolver(NOT_LIVE), 5 * 3600, clock)
        app.press()
        await app.session_task
        assert player.screens == ["wait", "not_live_next"]
        assert cec.calls[-1] == "release:off"

    asyncio.run(scenario())


def test_no_schedule_shows_plain_notice(tmp_path):
    async def scenario():
        clock = [1_800_000_000.0]
        app, player, cec = make_sched_app(tmp_path, FakeResolver(NOT_LIVE), None, clock)
        app.press()
        await app.session_task
        assert player.screens == ["wait", "not_live"]

    asyncio.run(scenario())


def test_stream_starting_soon_waits_and_plays(tmp_path):
    async def scenario():
        clock = [1_800_000_000.0]
        app, player, cec = make_sched_app(tmp_path, FakeResolver(NOT_LIVE, NOT_LIVE, LIVE), 10 * 60, clock)
        app.press()
        await until(lambda: app.state is State.PLAYING)
        assert player.screens[:2] == ["wait", "waiting"]
        assert "release:off" not in cec.calls  # Fernseher blieb an
        app.on_cec_event("source_lost", {})
        await app.session_task

    asyncio.run(scenario())


def test_waiting_can_be_ended_with_button(tmp_path):
    async def scenario():
        clock = [1_800_000_000.0]
        app, player, cec = make_sched_app(tmp_path, FakeResolver(NOT_LIVE), 60, clock)
        app.cfg.timing.wait_poll_interval = 5
        app.press()
        await until(lambda: bool(player.screens) and player.screens[-1] == "waiting_soon")
        app.press()
        await asyncio.wait_for(app.session_task, 2)
        assert cec.calls[-1] == "release:off"

    asyncio.run(scenario())


def test_waiting_gives_up_when_stream_never_starts(tmp_path):
    async def scenario():
        clock = [1_800_000_000.0]
        app, player, cec = make_sched_app(tmp_path, FakeResolver(NOT_LIVE), 5 * 60, clock)
        app.press()
        await until(lambda: app.state is State.WAITING)
        clock[0] += 60 * 60  # eine Stunde später
        await asyncio.wait_for(app.session_task, 2)
        assert player.screens[-1] == "not_live"

    asyncio.run(scenario())


def test_upcoming_from_live_url_is_used_directly(tmp_path):
    async def scenario():
        clock = [1_800_000_000.0]
        upcoming = ResolveResult(Status.NOT_LIVE, next_start=clock[0] + 3 * 3600)
        app, player, cec = make_sched_app(tmp_path, FakeResolver(upcoming), None, clock)
        app.press()
        await app.session_task
        assert player.screens[-1] == "not_live_next"

    asyncio.run(scenario())


def test_output_restarted_when_hdmi_dropped_during_boot(tmp_path):
    """Metz: HDMI fällt beim Hochfahren weg – danach Bildausgabe neu starten und Eingang wählen."""
    async def scenario():
        cec = FakeCec(power="standby")
        cec.hdmi_reconnected = True
        app, player, cec = make_app(tmp_path, FakeResolver(NOT_LIVE), cec=cec)
        app.press()
        await app.session_task
        assert player.starts == 2  # Bildausgabe neu gestartet
        assert player.screens[:2] == ["wait", "wait"]
        assert cec.calls[:4] == ["tv_power", "power_on", "assert", "reassert_later"]

    asyncio.run(scenario())


def test_overdue_upcoming_stream_waits_for_late_start(tmp_path):
    """24.12.: /live zeigt die 17-Uhr-Übertragung noch als angekündigt, ohne Zeit (verspätet)."""
    async def scenario():
        clock = [1_800_000_000.0]
        overdue = ResolveResult(Status.NOT_LIVE, upcoming=True, next_start=None)
        app, player, cec = make_sched_app(tmp_path, FakeResolver(overdue, overdue, LIVE), 5 * 3600, clock)
        app.press()
        await until(lambda: app.state is State.PLAYING)
        assert "waiting_soon" in player.screens  # "Die Übertragung beginnt gleich"
        assert "not_live_next" not in player.screens  # nicht auf 22 Uhr vertröstet
        app.on_cec_event("source_lost", {})
        await app.session_task

    asyncio.run(scenario())


def test_overdue_with_past_time_also_waits(tmp_path):
    async def scenario():
        clock = [1_800_000_000.0]
        late = ResolveResult(Status.NOT_LIVE, upcoming=True, next_start=clock[0] - 40 * 60)
        app, player, cec = make_sched_app(tmp_path, FakeResolver(late), None, clock)
        app.press()
        await until(lambda: app.state is State.WAITING)
        clock[0] += 30 * 60  # Übertragung beginnt nie
        await asyncio.wait_for(app.session_task, 2)
        assert player.screens[-1] == "not_live"

    asyncio.run(scenario())


def make_memory_app(tmp_path, resolver, sched_in, clock):
    from kirchenstream.schedule import ScheduleMemory
    app, player, cec = make_sched_app(tmp_path, resolver, sched_in, clock)
    app.memory = ScheduleMemory(tmp_path / "termine.json", clock=lambda: clock[0])
    return app, player, cec


def test_failed_stream_hours_ago_points_to_next(tmp_path):
    """Übertragung um 17 Uhr ausgefallen, Druck um 19 Uhr: Hinweis auf 22 Uhr, kein Warten."""
    async def scenario():
        clock = [1_800_000_000.0]
        app, player, cec = make_memory_app(
            tmp_path, FakeResolver(ResolveResult(Status.NOT_LIVE, upcoming=True, video_id="v17",
                                                 title="Gottesdienst")), 3 * 3600, clock)
        app.memory.remember("v17", clock[0] - 2 * 3600)  # um 17 Uhr geplant, gemerkt
        app.press()
        await app.session_task
        assert player.screens[-1] == "not_live_next"
        assert "waiting_soon" not in player.screens

    asyncio.run(scenario())


def test_failed_stream_but_next_soon_shows_countdown(tmp_path):
    """Druck um 21:40: ausgefallene 17-Uhr-Übertragung ignorieren, Countdown bis 22 Uhr."""
    async def scenario():
        clock = [1_800_000_000.0]
        app, player, cec = make_memory_app(
            tmp_path, FakeResolver(ResolveResult(Status.NOT_LIVE, upcoming=True, video_id="v17",
                                                 title="Gottesdienst")), 20 * 60, clock)
        app.memory.remember("v17", clock[0] - 4 * 3600)
        app.press()
        await until(lambda: bool(player.screens) and player.screens[-1] == "waiting")
        app.press()
        await app.session_task

    asyncio.run(scenario())


def test_stream_late_by_25_minutes_still_waits(tmp_path):
    async def scenario():
        clock = [1_800_000_000.0]
        app, player, cec = make_memory_app(
            tmp_path, FakeResolver(ResolveResult(Status.NOT_LIVE, upcoming=True, video_id="v17",
                                                 title="Gottesdienst")), 5 * 3600, clock)
        app.memory.remember("v17", clock[0] - 25 * 60)
        app.press()
        await until(lambda: bool(player.screens) and player.screens[-1] == "waiting_soon")
        app.press()
        await app.session_task

    asyncio.run(scenario())


def test_old_upcoming_without_time_from_yesterday_is_ignored(tmp_path):
    async def scenario():
        clock = [datetime(2026, 12, 25, 9, 0).timestamp()]
        old = ResolveResult(Status.NOT_LIVE, upcoming=True, video_id="x",
                            title="Gottesdienst am 24. Dezember 2026")
        app, player, cec = make_memory_app(tmp_path, FakeResolver(old), 3 * 3600, clock)
        app.press()
        await app.session_task
        assert player.screens[-1] == "not_live_next"

    asyncio.run(scenario())
