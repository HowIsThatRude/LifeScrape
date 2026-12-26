"""Offline tests: every request is answered from invented fixtures, and Chrome cannot resolve any host."""
import html
import json
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import sync_playwright

from inboxwatch import gcal
from inboxwatch.models import CalendarEvent, DayEvent, NeedsSignIn, SourceError

FIXTURES = Path(__file__).parent / "fixtures"
EVENT = CalendarEvent("Team sync", datetime(2026, 12, 25, 10), datetime(2026, 12, 25, 11, 30), "Room 1", "From mail")


@pytest.fixture(scope="module")
def context(tmp_path_factory):
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            tmp_path_factory.mktemp("profile"), channel="chrome", headless=True,
            args=["--host-resolver-rules=MAP * ~NOTFOUND"])
        yield ctx
        ctx.close()


class Calendar:
    """Stands in for calendar.google.com. `chips` are the screen reader texts of the day's events."""
    day_name = "Friday, December 25, 2026"

    def __init__(self):
        self.chips, self.saved, self.sent, self.edits = [], [], 0, 0
        self.mode, self.lose_save, self.day_html, self.count = "ok", False, None, None

    def handle(self, route):
        url = urlsplit(route.request.url)
        if url.hostname != "calendar.google.com":
            return route.fulfill(content_type="text/html", body="<h1>Sign in</h1>")
        if url.path == "/test/save":
            data = json.loads(route.request.post_data)
            self.saved.append(data)
            if not self.lose_save:
                self.chips.append(f"{data['start']} to {data['end']}, {data['title']}, Pat Doe, "
                                  "No location, December 25, 2026")
            return route.fulfill(body="ok")
        if url.path == "/test/sent":
            self.sent += 1
            return route.fulfill(body="ok")
        if "/eventedit" in url.path:
            self.edits += 1
            body = (FIXTURES / "gcal_edit.html").read_text("utf-8").replace("'MODE'", f"'{self.mode}'")
        else:
            body = self.day_html or self.day()
        route.fulfill(content_type="text/html; charset=utf-8", body=body)

    def day(self):
        chips = "".join(f'<div role="button" data-eventid="e{i}"><div>{html.escape(c)}</div><span>x</span></div>'
                        for i, c in enumerate(self.chips))
        count = self.count or (f"{len(self.chips)} events" if self.chips else "No events")
        return ((FIXTURES / "gcal_day.html").read_text("utf-8").replace("DAYNAME", self.day_name)
                .replace("COUNT", count).replace("CHIPS", chips.replace("\\", "\\\\").replace("`", "\\`").replace("${", "\\${")))


@pytest.fixture
def calendar(context, monkeypatch):
    monkeypatch.setattr(gcal, "TIMEOUT", 2.0)
    monkeypatch.setattr(gcal, "SETTLE", 0.3)
    monkeypatch.setattr(gcal, "CONFIRM_LOADS", 2)
    fake = Calendar()
    context.route("**/*", fake.handle)
    pages = len(context.pages)
    yield fake
    assert len(context.pages) == pages, "add_event left a page open"
    context.unroute_all()


def test_created_then_exists(context, calendar):
    assert gcal.add_event(context, 1, EVENT) == "created"
    assert calendar.saved == [{"title": "Team sync", "start": "10:00am", "end": "11:30am",
                               "location": "Room 1", "details": "From mail"}]
    assert gcal.add_event(context, 1, EVENT) == "exists"
    assert calendar.edits == 1


@pytest.mark.parametrize("chip", [
    "10am to 11am, TEAM  sync!, Pat Doe, Accepted, Location: Room 1, December 25, 2026",
    "10:00 to 11:30, Team sync, Pat Doe",
    "December 25, 2026 at 10am to December 26, 2026 at 1am, Meeting: team sync, Pat Doe",
])
def test_already_exists(context, calendar, chip):
    calendar.chips = [chip]
    assert gcal.add_event(context, 0, EVENT) == "exists"
    assert calendar.edits == 0


def test_visible_title_is_enough_when_the_hidden_text_is_worded_differently():
    chip = ["10am to 11am, Calendar: Pat, Team sync, December 25, 2026", "Team sync", "10 – 11am"]
    assert gcal._same_event(chip, "Team sync", EVENT.start)
    assert not gcal._same_event(chip, "Team sync", datetime(2026, 12, 25, 14))


def test_similar_events_are_not_duplicates(context, calendar):
    calendar.chips = ["2pm to 3pm, Team sync, Pat Doe", "10pm to 11pm, Team sync, Pat Doe",
                      "10am to 11am, Budget retro, Team sync room, Pat Doe", "All day, Team sync, Pat Doe",
                      "December 24, 2026 at 10am to December 25, 2026 at 11am, Team sync, Pat Doe"]
    assert gcal.add_event(context, 0, EVENT) == "created"


@pytest.mark.parametrize("change", [
    {"day_html": "<title>Google Calendar</title><div role=main>Something new</div>"},
    {"day_name": "Saturday, December 26, 2026"},
    {"count": "3 events"},                      # the page says there are events it has not drawn
    {"count": "Loading"},                       # an empty grid that never says it is empty
    {"chips": ["Team sync, sometime"]},         # same title, unreadable time
])
def test_unrecognised_day_view(context, calendar, change):
    vars(calendar).update(change)
    with pytest.raises(SourceError):
        gcal.add_event(context, 0, EVENT)
    assert calendar.edits == 0


def test_save_not_confirmed(context, calendar):
    calendar.lose_save = True
    with pytest.raises(SourceError, match="Save was pressed"):
        gcal.add_event(context, 0, EVENT)
    assert len(calendar.saved) == 1


def test_save_never_finishes(context, calendar):
    calendar.mode = "stuck"
    with pytest.raises(SourceError, match="Save was pressed"):
        gcal.add_event(context, 0, EVENT)


@pytest.mark.parametrize("mode, message", [("guest", "showed a guest"), ("dialog", "asked a question"),
                                           ("wrongtime", "expected title and times")])
def test_backs_out_without_saving(context, calendar, mode, message):
    calendar.mode = mode
    with pytest.raises(SourceError, match=message):
        gcal.add_event(context, 0, EVENT)
    assert calendar.saved == [] and calendar.sent == 0


def test_sign_in_redirect(context, calendar):
    calendar.day_html = "<script>location.replace('https://accounts.google.com/signin')</script>"
    with pytest.raises(NeedsSignIn):
        gcal.add_event(context, 0, EVENT)


def test_other_account_is_refused(context, calendar):
    calendar.day_html = "<script>history.replaceState(0, '', '/calendar/u/0/r/day')</script>"
    with pytest.raises(NeedsSignIn):
        gcal.add_event(context, 1, EVENT)


def test_the_address_is_checked(context, calendar):
    label = '<a aria-label="Google Account: Pat Doe&#10;(Pat@example.com)"></a>'
    calendar.day_html = label + calendar.day()
    with pytest.raises(NeedsSignIn, match="you@example.com is not signed in"):
        gcal.add_event(context, 0, EVENT, email="you@example.com")
    calendar.day_html = None
    with pytest.raises(SourceError):            # no address shown: nothing is added
        gcal.add_event(context, 0, EVENT, email="pat@example.com")
    assert calendar.edits == 0
    day = calendar.day
    calendar.day = lambda: label + day()
    assert gcal.add_event(context, 0, EVENT, email="pat@example.com") == "created"


@pytest.mark.parametrize("title", ["R&D: 50% off + Q&A, #1 / caf\u00e9 \u4f1a\u8bae?", "<b>\"Plan\"</b> &add=x@example.com", "\U0001f389"])
def test_special_characters(context, calendar, title):
    event = CalendarEvent(title, EVENT.start, EVENT.end, "A&B #2", "x=1&add=y@example.com\nline 2")
    assert gcal.add_event(context, 0, event) == "created"
    assert calendar.saved[0]["title"] == title and calendar.saved[0]["details"] == event.notes
    assert gcal.add_event(context, 0, event) == "exists"


def test_read_day(context, calendar):
    calendar.chips = [
        "9:30am to 10:45am, HI 101 - World History, Maps, and Trade, Calendar: Fall 2026, No location, December 25, 2026",
        "9am to 12pm, CH 200 FINAL EXAM (Exam Block 1), Calendar: Fall, Location: Main 100, Example College, December 25, 2026",
        "All day, Christmas Day, Calendar: Holidays in United States, No location, December 25, 2026",
        "1pm to 2pm, Skipped, Pat Doe, Declined, No location, December 25, 2026",
        "December 24, 2026 at 10pm to December 25, 2026 at 1am, Night shift, Pat Doe, No location"]
    # As on the real page, the visible title has an element of its own.
    day = calendar.day
    calendar.day = lambda: day().replace("<span>x</span>", "<span>HI 101 - World History, Maps, and Trade</span>", 1)
    assert gcal.read_day(context, 0, EVENT.start.date()) == [
        DayEvent("Christmas Day", None, None), DayEvent("Night shift", 0, 60),
        DayEvent("CH 200 FINAL EXAM (Exam Block 1)", 540, 720, "Main 100, Example College"),
        DayEvent("HI 101 - World History, Maps, and Trade", 570, 645)]
    calendar.chips = []
    assert gcal.read_day(context, 0, EVENT.start.date()) == []
    assert calendar.edits == 0


def test_reworded_title_at_the_same_time_is_the_same_event():
    chip = ["2:30pm to 3pm, Interview with Acme, Pat Doe"]
    assert gcal._same_event(chip, "Acme interview confirmation", datetime(2026, 12, 25, 14, 30))
    assert not gcal._same_event(chip, "Acme interview confirmation", datetime(2026, 12, 25, 15, 30))
