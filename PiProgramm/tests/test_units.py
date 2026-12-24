"""Tests für Konfiguration, YouTube-Auswertung, CEC-Ausgabe und Tafeln."""

import asyncio
import json
import os
import stat
import textwrap

import pytest

from kirchenstream import config
from kirchenstream.cec import CecMessage, MonitorParser, PhysAddrEvent, parse_power
from kirchenstream.screens import Screens
from kirchenstream.stream import Resolver, Status, classify_error, target_from_info

# ---------------------------------------------------------------- Konfiguration


def test_defaults_load_without_file(tmp_path):
    cfg = config.load(tmp_path / "fehlt.toml")
    assert cfg.button.gpio == 3
    assert "@StNikolaiLivestream/live" in cfg.stream.url


def test_example_config_is_valid():
    path = os.path.join(os.path.dirname(__file__), "..", "config", "config.example.toml")
    cfg = config.load(path)
    assert cfg.cec.release_if_tv_was_off == "standby"
    assert cfg.player.backend == "vlc"


def test_override_and_int_to_float(tmp_path):
    path = tmp_path / "c.toml"
    path.write_text('[timing]\nnotice_duration = 25\n[screens.texts]\nended = ["Ende", "Tschüss"]\n')
    cfg = config.load(path)
    assert cfg.timing.notice_duration == 25.0
    assert cfg.screens.text_for("ended") == ("Ende", "Tschüss")


@pytest.mark.parametrize("content", [
    "[stream]\nurll = 'x'\n",
    "[streams]\nurl = 'x'\n",
    "[cec]\nrelease_if_tv_was_on = 'aus'\n",
    "[button]\nlockout = 'lang'\n",
    "[player]\nbackend = 'omxplayer'\n",
    "[screens.texts]\nwait = ['nur einer']\n",
])
def test_invalid_config_is_rejected(tmp_path, content):
    path = tmp_path / "c.toml"
    path.write_text(content)
    with pytest.raises(config.ConfigError):
        config.load(path)


# ---------------------------------------------------------------- YouTube


@pytest.mark.parametrize("stderr,status", [
    ("ERROR: [youtube:tab] @StNikolaiLivestream: The channel is not currently live", Status.NOT_LIVE),
    ("ERROR: [youtube] abc: This live event will begin in 2 hours.", Status.NOT_LIVE),
    ("ERROR: Unable to download webpage: <urlopen error [Errno -3] Temporary failure in name resolution>",
     Status.NO_NETWORK),
    ("ERROR: Unable to download webpage: HTTP Error 429: Too Many Requests", Status.ERROR),
    ("ERROR: [youtube] abc: Sign in to confirm you're not a bot", Status.ERROR),
])
def test_classify_error(stderr, status):
    assert classify_error(stderr) is status


def test_live_hls_target():
    info = {"live_status": "is_live", "url": "https://manifest/hls.m3u8", "title": "Gottesdienst"}
    result = target_from_info(info, allow_vod=False)
    assert result.status is Status.LIVE
    assert result.target.url == "https://manifest/hls.m3u8"
    assert result.target.live


def test_ended_stream_is_not_live():
    assert target_from_info({"live_status": "post_live", "url": "x"}, False).status is Status.NOT_LIVE
    assert target_from_info({"live_status": "was_live", "url": "x"}, False).status is Status.NOT_LIVE


def test_vod_only_in_test_mode():
    info = {
        "live_status": "was_live", "webpage_url": "https://www.youtube.com/watch?v=abc",
        "requested_formats": [{"url": "v", "vcodec": "avc1"}, {"url": "a", "vcodec": "none"}],
    }
    assert target_from_info(info, False).status is Status.NOT_LIVE
    result = target_from_info(info, True)
    assert result.status is Status.LIVE
    assert result.target.url == "v" and result.target.audio_url == "a"
    assert result.target.page_url == "https://www.youtube.com/watch?v=abc"
    assert not result.target.live


def _fake_ytdlp(tmp_path, body):
    script = tmp_path / "yt-dlp"
    script.write_text("#!/usr/bin/env python3\nimport sys, json, time\n" + textwrap.dedent(body))
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return str(script)


def _resolver(tmp_path, body, **kw):
    cfg = config.StreamConfig(ytdlp=_fake_ytdlp(tmp_path, body), network_check_host="", **kw)
    return Resolver(cfg)


def test_resolver_live(tmp_path):
    info = {"live_status": "is_live", "url": "https://hls", "title": "Messe"}
    r = _resolver(tmp_path, f"print(json.dumps({json.dumps(info)}))")
    result = asyncio.run(r.resolve())
    assert result.status is Status.LIVE and result.target.url == "https://hls"


def test_resolver_not_live(tmp_path):
    r = _resolver(tmp_path, """
        print("ERROR: [youtube:tab] x: The channel is not currently live", file=sys.stderr)
        sys.exit(1)
    """)
    assert asyncio.run(r.resolve()).status is Status.NOT_LIVE


def test_resolver_timeout(tmp_path):
    r = _resolver(tmp_path, "time.sleep(10)", resolve_timeout=0.3)
    result = asyncio.run(r.resolve())
    assert result.status is Status.ERROR and "Zeit" in result.detail


def test_resolver_missing_binary(tmp_path):
    cfg = config.StreamConfig(ytdlp=str(tmp_path / "gibtsnicht"), network_check_host="")
    assert asyncio.run(Resolver(cfg).resolve()).status is Status.ERROR


# ---------------------------------------------------------------- CEC


def feed_all(lines):
    parser = MonitorParser()
    items = []
    for line in lines:
        items.extend(parser.feed(line))
    items.extend(parser.flush())
    return items


def test_monitor_parser_messages():
    items = feed_all([
        "Initial Event: State Change: PA: 1.0.0.0, LA mask: 0x0010, Conn Info: yes",
        "Received from TV to all (0 to 15): ACTIVE_SOURCE (0x82):",
        "\tphys-addr: 0.0.0.0",
        "Transmitted by Playback Device 1 to TV (4 to 0): IMAGE_VIEW_ON (0x04)",
        "Received from TV to all (0 to 15): ROUTING_CHANGE (0x80):",
        "\torig-phys-addr: 1.0.0.0",
        "\tnew-phys-addr: 2.0.0.0",
        "Received from TV to all (0 to 15): STANDBY (0x36)",
    ])
    assert isinstance(items[0], PhysAddrEvent) and items[0].phys_addr == "1.0.0.0"
    msgs = [i for i in items if isinstance(i, CecMessage)]
    assert [m.opcode for m in msgs] == ["ACTIVE_SOURCE", "IMAGE_VIEW_ON", "ROUTING_CHANGE", "STANDBY"]
    assert msgs[0].received and msgs[0].initiator == 0 and msgs[0].phys_addr() == "0.0.0.0"
    assert not msgs[1].received
    assert msgs[2].phys_addr("new-phys-addr") == "2.0.0.0"


def test_parse_power():
    assert parse_power("\t\tpwr-state: on (0x00)") == "on"
    assert parse_power("pwr-state: standby (0x01)") == "standby"
    assert parse_power("Timed out") is None


def test_cec_source_lost_and_grace():
    from kirchenstream.cec import CecController

    async def scenario():
        events = []
        ctl = CecController(config.CecConfig(), lambda k, d: events.append(k))
        ctl.available = True
        ctl.phys_addr = "1.0.0.0"
        ctl.session_active = True
        reasserts = []

        async def fake_assert():
            reasserts.append(1)
        ctl.assert_active_source = fake_assert

        msg = CecMessage(True, 0, 15, "ACTIVE_SOURCE", {"phys-addr": "0.0.0.0"})
        ctl._grace_until = float("inf")       # kurz nach dem Einschalten
        ctl._handle(msg)
        await asyncio.sleep(0)
        assert events == [] and reasserts == [1]

        ctl._grace_until = 0                  # später: Nutzer hat umgeschaltet
        ctl._handle(msg)
        assert events == ["source_lost"]

        ctl._handle(CecMessage(True, 0, 15, "ACTIVE_SOURCE", {"phys-addr": "1.0.0.0"}))
        ctl._handle(CecMessage(False, 4, 15, "ACTIVE_SOURCE", {"phys-addr": "2.0.0.0"}))
        assert events == ["source_lost"]      # eigene Adresse / eigene Sendung: kein Ereignis

        ctl._handle(CecMessage(True, 0, 15, "STANDBY"))
        assert events == ["source_lost", "tv_standby"]

        ctl.session_active = False            # außerhalb einer Sitzung nie reagieren
        ctl._handle(msg)
        ctl._handle(CecMessage(True, 0, 15, "STANDBY"))
        assert events == ["source_lost", "tv_standby"]

    asyncio.run(scenario())


# ---------------------------------------------------------------- Tafeln


def test_screens_fall_back_to_text_without_font(tmp_path):
    cfg = config.ScreenConfig(font_bold=str(tmp_path / "x.ttf"), font_regular=str(tmp_path / "y.ttf"))
    screens = Screens(cfg, tmp_path)
    screens.prepare()
    screen = screens.get("not_live")
    assert screen.path is None
    assert "keine Übertragung" in screen.text


def test_screens_render_png(tmp_path):
    pytest.importorskip("PIL")
    cfg = config.ScreenConfig()
    if not os.path.exists(cfg.font_bold):
        pytest.skip("DejaVu-Schrift nicht installiert")
    screens = Screens(cfg, tmp_path)
    screens.prepare()
    from PIL import Image
    with Image.open(screens.get("wait").path) as img:
        assert img.size == (1920, 1080)


def test_cec_monitor_reads_block_buffered_output(tmp_path):
    """Der Monitor muss Meldungen sofort sehen, auch wenn cec-ctl nicht selbst flusht."""
    from kirchenstream.cec import CecController

    fake = tmp_path / "cec-ctl"
    fake.write_text(textwrap.dedent("""\
        #!/usr/bin/env python3
        import time
        print("Received from TV to all (0 to 15): ACTIVE_SOURCE (0x82):")
        print("\\tphys-addr: 0.0.0.0")
        time.sleep(30)  # ohne flush: in einer Pipe käme nichts an
    """))
    fake.chmod(0o755)
    device = tmp_path / "cec0"
    device.write_text("")

    async def scenario():
        events = []
        cfg = config.CecConfig(cec_ctl=str(fake), cec_ctl_monitor=str(fake), device=str(device))
        ctl = CecController(cfg, lambda kind, data: events.append((kind, data)))
        ctl.phys_addr = "1.0.0.0"
        ctl.session_active = True
        task = asyncio.create_task(ctl._monitor_loop())
        for _ in range(40):
            if events:
                break
            await asyncio.sleep(0.05)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        assert events and events[0][0] == "source_lost"

    asyncio.run(scenario())


def test_cec_hdmi_address_drop():
    """Panasonic: Beim Aus-/Einschalten fällt die Adresse kurz weg (f.f.f.f)."""
    from kirchenstream.cec import CecController

    async def scenario():
        events = []
        cfg = config.CecConfig(hpd_lost_delay=0.2)
        ctl = CecController(cfg, lambda k, d: events.append(k))
        ctl.available = True
        ctl.session_active = True
        reasserts = []

        async def fake_assert():
            reasserts.append(1)
        ctl.assert_active_source = fake_assert

        ctl._handle(PhysAddrEvent("1.0.0.0"))
        ctl._handle(PhysAddrEvent("f.f.f.f"))
        # Fernseher schaltet auf unseren Eingang, während die Adresse noch fehlt
        ctl._handle(CecMessage(True, 0, 15, "ROUTING_CHANGE",
                               {"orig-phys-addr": "0.0.0.0", "new-phys-addr": "1.0.0.0"}))
        ctl._handle(CecMessage(True, 0, 15, "SET_STREAM_PATH", {"phys-addr": "1.0.0.0"}))
        ctl._handle(PhysAddrEvent("1.0.0.0"))  # kurz darauf wieder da
        await asyncio.sleep(0.4)
        assert "source_lost" not in events and "tv_standby" not in events
        assert reasserts  # SET_STREAM_PATH an uns wird bestätigt

        ctl._handle(PhysAddrEvent("f.f.f.f"))  # bleibt weg: Fernseher aus
        await asyncio.sleep(0.6)
        assert events == ["tv_standby"]
        await ctl.close()

    asyncio.run(scenario())


# ---------------------------------------------------------------- angekündigte Übertragungen

from datetime import datetime  # noqa: E402

from kirchenstream.schedule import (  # noqa: E402
    ScheduleFinder, describe_start, streams_url_for, upcoming_from_entries,
)


def test_describe_start():
    now = datetime(2026, 12, 23, 14, 0).timestamp()
    assert describe_start(datetime(2026, 12, 23, 17, 0).timestamp(), now) == "heute um 17:00 Uhr"
    assert describe_start(datetime(2026, 12, 24, 10, 0).timestamp(), now) == \
        "morgen, Donnerstag, den 24.12. um 10:00 Uhr"
    assert describe_start(datetime(2026, 12, 26, 10, 0).timestamp(), now) == \
        "am Samstag, den 26.12. um 10:00 Uhr"


def test_streams_url():
    assert streams_url_for(config.StreamConfig()) == "https://www.youtube.com/@StNikolaiLivestream/streams"
    assert streams_url_for(config.StreamConfig(url="https://www.youtube.com/watch?v=x")) is None


def test_upcoming_from_entries():
    now = 1_800_000_000
    entries = [
        {"id": "a", "live_status": "is_upcoming", "release_timestamp": now + 7200},
        {"id": "b", "live_status": "is_upcoming", "release_timestamp": now + 3600},
        {"id": "c", "live_status": "was_live", "duration": 3600, "release_timestamp": now - 86400},
        {"id": "d", "live_status": "is_upcoming"},
        {"id": "e", "live_status": "is_upcoming", "release_timestamp": now - 30 * 86400},  # verwaist
    ]
    times, unknown = upcoming_from_entries(entries, now)
    assert sorted(times) == [now + 3600, now + 7200]
    assert unknown == ["d"]


def test_resolver_reports_upcoming_start():
    info = {"live_status": "is_upcoming", "release_timestamp": 1_800_003_600}
    result = target_from_info(info, allow_vod=False)
    assert result.status is Status.NOT_LIVE and result.next_start == 1_800_003_600


def test_schedule_finder_with_fake_ytdlp(tmp_path):
    entries = [{"id": "x", "live_status": "is_upcoming", "release_timestamp": 1_800_007_200},
               {"id": "y", "live_status": "is_upcoming", "release_timestamp": 1_800_003_600}]
    script = _fake_ytdlp(tmp_path, f"print(json.dumps({json.dumps({'entries': entries})}))")
    cfg = config.StreamConfig(ytdlp=script)
    finder = ScheduleFinder(cfg, clock=lambda: 1_800_000_000)
    assert asyncio.run(finder.next_start()) == 1_800_003_600


def test_schedule_finder_looks_up_videos_without_time(tmp_path):
    script = _fake_ytdlp(tmp_path, """
        if "--flat-playlist" in sys.argv:
            print(json.dumps({"entries": [{"id": "x", "live_status": "is_upcoming"}]}))
        else:
            print(json.dumps({"live_status": "is_upcoming", "release_timestamp": 1_800_001_800}))
    """)
    finder = ScheduleFinder(config.StreamConfig(ytdlp=script), clock=lambda: 1_800_000_000)
    assert asyncio.run(finder.next_start()) == 1_800_001_800


def test_dynamic_screen_renders(tmp_path):
    pytest.importorskip("PIL")
    if not os.path.exists(config.ScreenConfig().font_bold):
        pytest.skip("DejaVu-Schrift nicht installiert")
    screens = Screens(config.ScreenConfig(), tmp_path)
    screen = screens.custom("waiting", 1, uhrzeit="17:00", minuten="12")
    assert screen.path is not None and screen.path.exists()
    assert "17:00" in screen.title and "12" in screen.subtitle


def test_date_from_title():
    from kirchenstream.schedule import date_from_title
    from datetime import date
    assert date_from_title("Gottesdienst am 24. Dezember 2026 - St. Nikolai") == date(2026, 12, 24)
    assert date_from_title("Christmette am 24. Dezember 2026") == date(2026, 12, 24)
    assert date_from_title("Andacht 3.1.27") == date(2027, 1, 3)
    assert date_from_title("Gottesdienst") is None


def test_schedule_finder_picks_earliest_from_descending_list(tmp_path):
    """Echte Kanal-Liste: angekündigte Übertragungen, späteste zuerst, ohne Startzeit."""
    now = datetime(2026, 12, 23, 15, 0).timestamp()
    starts = {
        "a": datetime(2027, 1, 6, 10, 0).timestamp(),
        "b": datetime(2026, 12, 31, 17, 0).timestamp(),
        "c": datetime(2026, 12, 26, 10, 0).timestamp(),
        "d": datetime(2026, 12, 25, 10, 0).timestamp(),
        "e": datetime(2026, 12, 24, 22, 0).timestamp(),
        "f": datetime(2026, 12, 24, 17, 0).timestamp(),
    }
    titles = {"a": "Gottesdienst am 06. Januar 2027", "b": "Gottesdienst am 31. Dezember 2026",
              "c": "Gottesdienst am 26. Dezember 2026", "d": "Gottesdienst am 25. Dezember 2026",
              "e": "Christmette am 24. Dezember 2026", "f": "Gottesdienst am 24. Dezember 2026"}
    entries = [{"id": k, "title": titles[k], "live_status": "is_upcoming"} for k in starts]
    entries.append({"id": "old", "title": "Gottesdienst am 20. Dezember 2026", "live_status": "was_live",
                    "duration": 4321})
    script = _fake_ytdlp(tmp_path, f"""
        starts = {json.dumps(starts)}
        if "--flat-playlist" in sys.argv:
            print(json.dumps({{"entries": {json.dumps(entries)}}}))
        else:
            vid = sys.argv[-1].split("v=")[1]
            print(json.dumps({{"live_status": "is_upcoming", "release_timestamp": starts[vid]}}))
    """)
    finder = ScheduleFinder(config.StreamConfig(ytdlp=script), clock=lambda: now)
    assert asyncio.run(finder.next_start()) == starts["f"]


# ---------------------------------------------------------------- Abnahme: Konfiguration schreiben

from kirchenstream.acceptance import apply_changes, set_config_value  # noqa: E402


def test_set_config_value_replaces_commented_line():
    text = '[cec]\n# Kommentar\n# release_if_tv_was_on  = "inactive_source"\n\n[timing]\n'
    out = set_config_value(text, "cec", "release_if_tv_was_on", '"tv_source"')
    assert 'release_if_tv_was_on = "tv_source"' in out
    assert "# Kommentar" in out
    assert config.from_dict(__import__("tomllib").loads(out)).cec.release_if_tv_was_on == "tv_source"


def test_set_config_value_inserts_and_creates_section():
    out = set_config_value("[stream]\nurl = 'x'\n", "cec", "smart_press_query", "false")
    assert "[cec]\nsmart_press_query = false" in out
    out2 = set_config_value("[cec]\n[timing]\n", "cec", "osd_name", '"Kirche"')
    assert out2.startswith('[cec]\nosd_name = "Kirche"\n[timing]')


def test_apply_changes_with_backup_and_validation(tmp_path):
    path = tmp_path / "config.toml"
    example = os.path.join(os.path.dirname(__file__), "..", "config", "config.example.toml")
    path.write_text(open(example).read())
    backup = apply_changes(path, {("cec", "release_if_tv_was_on"): '"standby"'})
    assert backup.exists()
    assert config.load(path).cec.release_if_tv_was_on == "standby"
    with pytest.raises(Exception):
        apply_changes(path, {("cec", "release_if_tv_was_on"): '"quatsch"'})
    assert config.load(path).cec.release_if_tv_was_on == "standby"  # unverändert


def test_power_on_waits_for_slow_tv_and_ignores_hdmi_drop():
    """Metz: fährt lange hoch, trennt dabei kurz HDMI und antwortet danach nicht mit "on"."""
    from kirchenstream.cec import CecController

    async def scenario():
        events = []
        cfg = config.CecConfig(power_on_delay=0, grace_period=0.1, hpd_lost_delay=0.1, boot_timeout=8)
        ctl = CecController(cfg, lambda k, d: events.append(k))
        ctl.available = True
        ctl.phys_addr = "4.0.0.0"
        ctl._pa_valid.set()
        sent = []

        async def fake_run(*args):
            sent.append(args)
            return 0, ""

        async def fake_power(quiet=False):
            return "to_on"  # Metz meldet nie "on" (wie im Protokoll)

        async def fake_refresh():
            pass

        async def hdmi_drop():
            await asyncio.sleep(0.3)
            ctl._handle(PhysAddrEvent("f.f.f.f"))
            await asyncio.sleep(0.5)
            ctl._handle(PhysAddrEvent("4.0.0.0"))

        ctl._run = fake_run
        ctl.tv_power = fake_power
        ctl.refresh_phys_addr = fake_refresh
        ctl._reassert_later = lambda delay: asyncio.sleep(0)
        drop = asyncio.create_task(hdmi_drop())
        started = asyncio.get_running_loop().time()
        await ctl.power_on_and_select("standby")
        elapsed = asyncio.get_running_loop().time() - started
        await drop
        assert elapsed < 5  # nicht bis zum Zeitlimit gewartet
        assert events == []  # Hochfahren ist kein "ausgeschaltet"
        assert any("--active-source" in a for a in sent)  # danach Quelle gewählt
        assert ctl.take_hdmi_reconnected() is True
        await ctl.close()

    asyncio.run(scenario())


def test_upcoming_without_time_is_flagged():
    result = target_from_info({"live_status": "is_upcoming"}, allow_vod=False)
    assert result.status is Status.NOT_LIVE and result.upcoming and result.next_start is None


def test_tv_power_falls_back_to_last_known_state():
    """Metz kurz nach dem Hochfahren: keine Antwort auf die Abfrage, aber vorher Meldungen."""
    from kirchenstream.cec import CecController

    async def scenario():
        ctl = CecController(config.CecConfig(), lambda k, d: None)
        ctl.available = True
        ctl.phys_addr = "4.0.0.0"

        async def no_reply(predicate, timeout, *args, done_in_output=None):
            return "", None
        ctl._send_and_wait = no_reply
        ctl._handle(CecMessage(True, 0, 15, "STANDBY"))
        assert await ctl.tv_power() == "standby"
        ctl._handle(CecMessage(True, 0, 15, "ACTIVE_SOURCE", {"phys-addr": "0.0.0.0"}))
        assert await ctl.tv_power() == "on"  # zuletzt an (Fernsehprogramm)
        assert await ctl.tv_power(quiet=True) is None  # beim Hochfahren-Warten keine Vermutung

    asyncio.run(scenario())
