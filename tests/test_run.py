"""The hourly run with invented sites and an invented model."""
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from inboxwatch import run as runner
from inboxwatch.config import Account, Config
from inboxwatch.models import DayEvent, Message, ModelUnavailable, NeedsSignIn, SourceError, Triage, Repo
from inboxwatch.store import Store

START = (datetime.now() + timedelta(days=3)).replace(hour=14, minute=0, second=0, microsecond=0)


def message(source, id="1"):
    minutes = {"personal": 3, "school": 2, "linkedin": 1}[source]   # fixes the order they are read in
    return Message(source, id, "Kim", "Meet", "Can you meet?", datetime.now() - timedelta(minutes=minutes))


@pytest.fixture
def world(tmp_path, monkeypatch):
    cfg = Config(tmp_path, ("Alex",), (Account("personal", 0), Account("school", 1, "s@x.edu", "Profile 2")),
                 Account("school", 1, "s@x.edu", "Profile 2"), True, "m", False, 2)
    calls = {"events": [], "open": 0, "model_while_open": False}

    @contextmanager
    def open_context(profile, chrome_profile="", service_workers="allow"):
        calls["open"] += 1
        yield object()
        calls["open"] -= 1

    def classify(model, msg, names, now):
        calls["model_while_open"] |= calls["open"] > 0
        attend = msg.source == "personal"
        return Triage("meeting", True, attend, "s", "Meet Kim", START, START + timedelta(minutes=30))

    monkeypatch.setattr(runner.browser, "open_context", open_context)
    monkeypatch.setattr(runner.gmail, "fetch", lambda c, name, index, since, limit, email="": ([message(name)], False))
    monkeypatch.setattr(runner.linkedin, "fetch", lambda c, name, shots, now: [message(name)])
    monkeypatch.setattr(runner, "LocalModel", lambda *a, **k: object())
    monkeypatch.setattr(runner.triage, "triage", classify)
    monkeypatch.setattr(runner.gcal, "add_event", lambda c, i, e, email="": calls["events"].append(e) or "created")
    monkeypatch.setattr(runner.gcal, "read_day", lambda c, i, day, email="": [])
    return cfg, calls, monkeypatch


def fail(error):
    def f(*a, **k):
        raise error
    return f


def test_only_must_attend_becomes_an_event_and_only_once(world):
    cfg, calls, _ = world
    runner.run(cfg)
    runner.run(cfg)
    assert [e.title for e in calls["events"]] == ["Meet Kim"]
    assert not calls["model_while_open"]
    assert Store(cfg.db).pending(10) == []


def test_one_signed_out_site_does_not_stop_the_rest(world):
    cfg, calls, patch = world
    patch.setattr(runner.linkedin, "fetch", fail(NeedsSignIn("sign in again")))
    runner.run(cfg)
    assert len(calls["events"]) == 1
    assert "sign in again" in str(Store(cfg.db).missed())


def test_messages_wait_when_the_model_is_down(world):
    cfg, calls, patch = world
    good = runner.triage.triage
    patch.setattr(runner.triage, "triage", fail(ModelUnavailable("model down")))
    runner.run(cfg)
    assert len(Store(cfg.db).pending(10)) == 3 and "model down" in str(Store(cfg.db).missed())
    patch.setattr(runner.triage, "triage", good)
    runner.run(cfg)
    assert Store(cfg.db).pending(10) == [] and len(calls["events"]) == 1


def test_failed_event_is_reported_and_retried(world):
    cfg, calls, patch = world
    good = runner.gcal.add_event
    patch.setattr(runner.gcal, "add_event", fail(SourceError("could not confirm")))
    runner.run(cfg)
    assert "could not confirm" in str(Store(cfg.db).missed())
    patch.setattr(runner.gcal, "add_event", good)
    runner.run(cfg)
    assert len(calls["events"]) == 1


def test_failed_fetch_does_not_move_the_start_point(world):
    cfg, _, patch = world
    patch.setattr(runner.gmail, "fetch", fail(SourceError("layout changed")))
    runner.run(cfg)
    assert Store(cfg.db).last_fetch("personal") is None


def test_second_run_is_refused_while_one_is_active(tmp_path):
    with runner.single_run(tmp_path / "l") as first, runner.single_run(tmp_path / "l") as second:
        assert first and not second


@pytest.mark.parametrize("bad", [{"personal"}, {"school"}, {"linkedin"}, {"personal", "school"}])
def test_messages_the_model_cannot_read_do_not_block_the_rest(world, bad):
    cfg, calls, patch = world
    good, serial = runner.triage.triage, iter(range(1000))

    def classify(model, msg, names, now):
        if msg.source in bad:
            raise ModelUnavailable("crash")
        return good(model, msg, names, now)
    patch.setattr(runner.triage, "triage", classify)
    patch.setattr(runner.linkedin, "fetch", lambda c, name, shots, now: [message(name, str(next(serial)))])
    patch.setattr(runner.gmail, "fetch", lambda c, name, index, since, limit, email="": (
        [message(name, str(next(serial)) if name not in bad else "1")], False))
    for _ in range(5):
        runner.run(cfg)
    with Store(cfg.db) as store:
        left = store.pending(100)
        if bad == {"linkedin"}:      # a new unreadable one each hour: older ones are set aside after 3 tries
            assert len(left) < 5 and all(m.source == "linkedin" for m in left)
        else:
            assert left == []
        assert "could not read this" in str(store.missed())
    assert len(calls["events"]) == ("personal" not in bad)


def test_cut_off_mail_is_reported_until_seen(world):
    cfg, _, patch = world
    patch.setattr(runner.gmail, "fetch", lambda c, name, index, since, limit, email="": ([message(name)], name == "personal"))
    runner.run(cfg)
    patch.setattr(runner.gmail, "fetch", lambda *a, **k: ([], False))
    runner.run(cfg)
    with Store(cfg.db) as store:
        assert "More mail arrived" in str(store.missed())
        store.acknowledge(store.missed())
        assert store.missed().empty


def test_being_signed_out_does_not_use_up_attempts(world):
    cfg, calls, patch = world
    good = runner.gcal.add_event
    patch.setattr(runner.gcal, "add_event", fail(NeedsSignIn("sign in")))
    for _ in range(7):
        runner.run(cfg)
    patch.setattr(runner.gcal, "add_event", good)
    runner.run(cfg)
    assert len(calls["events"]) == 1


def test_unconfirmed_saves_stop_after_two_tries(world):
    cfg, _, patch = world
    tries = []

    def unconfirmed(c, i, e, email=""):
        tries.append(e)
        raise SourceError(runner.gcal.UNCONFIRMED)
    patch.setattr(runner.gcal, "add_event", unconfirmed)
    for _ in range(4):
        runner.run(cfg)
    assert len(tries) == 2


def test_turning_a_source_off_drops_its_problem(world):
    cfg, _, patch = world
    patch.setattr(runner.linkedin, "fetch", fail(NeedsSignIn("sign in")))
    runner.run(cfg)
    runner.run(replace(cfg, linkedin=False))
    assert not Store(cfg.db).missed().needs_sign_in


def test_a_stored_time_in_the_future_reads_further_back(world):
    cfg, _, patch = world
    now, asked = datetime.now(), []
    with Store(cfg.db) as store:
        store.set_last_fetch("personal", now + timedelta(hours=9))
    patch.setattr(runner.gmail, "fetch", lambda c, name, index, since, limit, email="": asked.append(since) or ([], False))
    runner.run(cfg)
    assert asked[0] < now - timedelta(days=1)


def test_old_linkedin_conversations_are_not_reported_as_new(world):
    cfg, _, patch = world
    old = Message("linkedin", "old", "Ann", "LinkedIn message", "hi", datetime.now() - timedelta(days=30))
    patch.setattr(runner.linkedin, "fetch", lambda c, name, shots, now: [old, message(name)])
    patch.setattr(runner.gmail, "fetch", lambda *a, **k: ([], False))
    runner.run(cfg)
    assert len(Store(cfg.db).missed().message_keys) == 1


def test_signing_in_is_followed_by_a_normal_run(world):
    cfg, calls, patch = world
    good, order = runner.gmail.fetch, []
    patch.setattr(runner.config, "load", lambda path: cfg)
    patch.setattr(runner.gmail, "fetch", fail(NeedsSignIn("sign in again")))
    runner.main([])
    assert Store(cfg.db).missed().needs_sign_in
    patch.setattr(runner.browser, "sign_in", lambda profile, urls: order.append("sign in"))
    patch.setattr(runner.gmail, "fetch", lambda *a, **k: order.append("check") or good(*a, **k))
    assert runner.main(["--sign-in"]) == 0
    assert order == ["sign in", "check", "check"]
    assert not Store(cfg.db).missed().needs_sign_in and len(calls["events"]) == 1


def test_a_slow_failing_model_is_still_reported(world):
    cfg, _, patch = world
    patch.setattr(runner.triage, "triage", fail(ModelUnavailable("model down")))
    clock = iter([0, 0] + [10**6] * 50)
    patch.setattr(runner.time, "monotonic", lambda: next(clock))
    runner.run(cfg)
    assert "model down" in str(Store(cfg.db).missed())


def test_a_long_outage_does_not_count_against_messages(world):
    cfg, _, patch = world
    good = runner.triage.triage
    patch.setattr(runner.triage, "triage", fail(ModelUnavailable("down")))
    for _ in range(5):
        runner.run(cfg)
    down = iter([True])
    patch.setattr(runner.triage, "triage", lambda model, m, names, now: (
        fail(ModelUnavailable("hiccup"))() if m.source == "personal" and next(down, False) else good(model, m, names, now)))
    runner.run(cfg)
    runner.run(cfg)
    assert "could not read" not in str(Store(cfg.db).missed()) and Store(cfg.db).pending(9) == []


def test_each_account_uses_its_own_chrome_profile_and_address(world):
    cfg, _, patch = world
    opened, seen = [], []
    real = runner.browser.open_context
    patch.setattr(runner.browser, "open_context", lambda p, chrome_profile="": opened.append(chrome_profile) or real(p))
    fetch = runner.gmail.fetch
    patch.setattr(runner.gmail, "fetch", lambda c, name, *a, email="", **k: seen.append((name, email)) or fetch(c, name, *a, **k))
    patch.setattr(runner.gcal, "add_event", lambda c, i, e, email="": seen.append(("calendar", email)) or "created")
    runner.run(replace(cfg, linkedin=False))
    assert opened == ["", "Profile 2", "Profile 2", "", "Profile 2"]     # mail, adding an event, reading calendars
    assert seen == [("personal", ""), ("school", "s@x.edu"), ("calendar", "s@x.edu")]


def test_sign_in_opens_each_profile_once(world):
    cfg, _, patch = world
    windows = []
    patch.setattr(runner.config, "load", lambda path: replace(cfg, linkedin=False))
    patch.setattr(runner.browser, "sign_in", lambda profile, w: windows.extend(w))
    runner.main(["--sign-in"])
    assert [p for p, _ in windows] == ["", "Profile 2"]


def test_calendars_are_read_for_today_and_tomorrow(world):
    cfg, _, patch = world
    today = datetime.now().date()

    def read_day(c, index, day, email=""):
        if not email:
            raise NeedsSignIn("sign in")
        return [DayEvent(f"Lab {(day - today).days}", 540, 600, "Main 1")]
    patch.setattr(runner.gcal, "read_day", read_day)
    runner.run(cfg)
    with Store(cfg.db) as store:
        for days in (0, 1):
            assert store.recap(datetime.now(), today + timedelta(days)).today == [DayEvent(f"Lab {days}", 540, 600, "Main 1")]
        assert store.recap(datetime.now(), today + timedelta(2)).today is None
        assert ("personal calendar", "sign in") in store.missed().problems


def test_chat_apps_reach_the_recap_but_not_the_model_or_calendar(world):
    cfg, _, patch = world
    cfg = replace(cfg, chats=("groupme", "whatsapp"), chats_profile="Profile 1")

    def fetch(context, app, now):
        if app == "groupme":
            raise NeedsSignIn("sign in")
        return [Message(app, "0", "Ana", "", "Dinner at 7 tomorrow?", now, "")]
    patch.setattr(runner.chats, "fetch", fetch)
    runner.run(cfg)
    with Store(cfg.db) as store:
        recap = store.recap(datetime.now() - timedelta(1), datetime.now().date())
        assert [c.sender for c in recap.chats if c.source == "whatsapp"] == ["Ana"]
        assert "Ana" not in [m.sender for m in recap.mail]
        assert "whatsapp" in recap.checked and "groupme" not in recap.checked
        assert ("groupme", "sign in") in store.missed().problems


def test_repositories_reach_the_recap(world):
    cfg, _, patch = world
    repo = Repo("inbox", datetime(2026, 12, 24, 9), True, "https://github.com/me/inbox")
    patch.setattr(runner.github, "fetch", lambda context: [repo])
    runner.run(cfg)
    with Store(cfg.db) as store:
        assert store.recap(datetime.now(), datetime.now().date()).repos == []       # turned off
    runner.run(replace(cfg, github=True))
    with Store(cfg.db) as store:
        recap = store.recap(datetime.now(), datetime.now().date())
        assert recap.repos == [repo] and "github" in recap.checked
    patch.setattr(runner.github, "fetch", lambda context: (_ for _ in ()).throw(NeedsSignIn("sign in")))
    runner.run(replace(cfg, github=True))
    with Store(cfg.db) as store:
        assert store.recap(datetime.now(), datetime.now().date()).repos == [repo]
        assert ("github", "sign in") in store.missed().problems


def test_a_scheduled_run_waits_a_random_time_first(world):
    cfg, calls, patch = world
    order, good = [], runner.gmail.fetch
    patch.setattr(runner.config, "load", lambda path: cfg)
    patch.setattr(runner.time, "sleep", order.append)
    patch.setattr(runner.gmail, "fetch", lambda *a, **k: order.append("check") or good(*a, **k))
    for _ in range(5):
        assert runner.main(["--spread"]) == 0
    waits = order[::3]
    assert order[1:3] == ["check", "check"] and len(set(waits)) == 5 and all(0 <= w <= 300 for w in waits)
    order.clear()
    runner.main([])     # started by hand: no wait
    assert order == ["check", "check"]


@pytest.mark.parametrize("works", [True, False])
def test_some_apps_are_read_every_three_hours(world, works):
    cfg, _, patch = world
    cfg = replace(cfg, chats=("groupme", "whatsapp"), every_hours={"linkedin": 3, "whatsapp": 3})
    opened = []

    def read(app):
        opened.append(app)
        if not works:
            raise NeedsSignIn("sign in")
        return []
    patch.setattr(runner.linkedin, "fetch", lambda *a: read("linkedin"))
    patch.setattr(runner.chats, "fetch", lambda c, app, now: read(app))
    start = datetime.now().replace(minute=57, second=0) - timedelta(days=1)
    with Store(cfg.db) as store:
        seen = []
        for hour, late in enumerate((5, 0, 5, 0, 0, 5, 0)):     # minutes each run starts late
            opened.clear()
            runner.fetch_all(cfg, store, start + timedelta(hours=hour, minutes=late))
            seen.append("linkedin" in opened)
            assert "groupme" in opened and ("whatsapp" in opened) == seen[-1]
        assert seen == [True, False, False, True, False, False, True]
        opened.clear()
        runner.fetch_all(cfg, store, start + timedelta(hours=7), everything=True)   # after a sign-in
        assert opened == ["linkedin", "groupme", "whatsapp"]


def test_wallpaper_only_when_turned_on(world):
    cfg, _, patch = world
    drawn = []
    patch.setattr(runner.wallpaper, "update", lambda cfg, store: drawn.append(1))
    runner.run(cfg)
    assert not drawn
    runner.run(replace(cfg, wallpaper=True))
    assert drawn
