"""Add one event to the owner's own Google Calendar through the web page (English interface)."""
from __future__ import annotations

import re
import time
import unicodedata
from datetime import date, datetime
from urllib.parse import quote, urlencode, urlsplit

from playwright.sync_api import BrowserContext, Error as PlaywrightError, Page

from .models import CalendarEvent, DayEvent, NeedsSignIn, SourceError
from .store import similar

HOST = "calendar.google.com"
TIMEOUT = 30.0        # seconds to wait for a page to become usable
SETTLE = 2.0          # the day view must stop changing for this long, since events load after the grid
SAVED_WAIT = 10.0     # seconds to wait for "Event saved"; the day view decides either way
CONFIRM_LOADS = 3     # day view loads to try after saving

UNCONFIRMED = "Save was pressed, but the event could not be confirmed on the calendar"

_TIME = r"(\d{1,2})(?::(\d\d))?\s*([ap]m)?"
# "10am to 11am, Title, Owner, ..." or "December 25, 2026 at 11pm to December 26, 2026 at 1am, Title, ..."
_CHIP = re.compile(
    rf"(?:from )?(?:(.{{3,30}}?),? at )?{_TIME}\s*(?:to|–|-)\s*(?:.{{3,30}}? at )?{_TIME},\s*(.+)", re.I | re.S)
_COUNT = re.compile(r"(no|\d+) events?\b", re.I)
_FILLER = {"a", "an", "the", "with", "for", "meeting"}

# Text of the day view, with event chips kept apart from everything else.
_DAY_JS = """() => {
  const main = document.querySelector('[role=main]');
  if (!main || !main.querySelector('[role=grid]') && !main.closest('[role=grid]')) return null;
  const chips = {}, other = [document.title];
  for (const chip of main.querySelectorAll('[data-eventid]'))
    (chips[chip.dataset.eventid] ||= []).push(...[chip, ...chip.querySelectorAll('*')]
      .flatMap(e => [e.getAttribute('aria-label'), e.textContent]).filter(Boolean));
  for (const e of main.querySelectorAll('*')) {
    if (e.closest('[data-eventid]')) continue;
    other.push(e.getAttribute('aria-label') || '');
    for (const n of e.childNodes) if (n.nodeType === 3) other.push(n.data);
  }
  return {chips: Object.values(chips), other: other.map(s => s.trim()).filter(Boolean)};
}"""


# The account button's label is "Google Account: Name (me@example.com)".
_OWNER_JS = r"""() => [...document.querySelectorAll('[aria-label*="Google Account"]')]
  .map(e => e.getAttribute('aria-label').match(/\(([^\s()@]+@[^\s()@]+)\)/)).filter(Boolean).map(m => m[1])[0] || null"""


def add_event(context: BrowserContext, account_index: int, event: CalendarEvent, email: str = "") -> str:
    """Return "created" or "exists". Raise SourceError unless the event is seen on the calendar.

    With `email`, any other account's calendar is refused.
    """
    title = " ".join(event.title.split())
    if not title or event.end <= event.start:
        raise SourceError("The event needs a title and an end after its start")
    page = None
    pressed = False
    try:
        page = context.new_page()
        if _on_day(page, account_index, title, event.start, email):
            return "exists"
        _open_form(page, account_index, title, event)
        pressed = True
        _save(page, account_index)
        for _ in range(CONFIRM_LOADS):
            if _on_day(page, account_index, title, event.start):
                return "created"
        raise SourceError("it is not on the day view")
    except (SourceError, PlaywrightError) as exc:
        # Playwright's own text can contain the URL, and so the event's details: keep only its type.
        text = str(exc) if isinstance(exc, SourceError) else f"Google Calendar page error ({type(exc).__name__})"
        kind = type(exc) if isinstance(exc, SourceError) else SourceError
        raise kind(f"{UNCONFIRMED}: {text}" if pressed and not isinstance(exc, _NotSaved) else text) from None
    finally:
        if page:
            page.close()


def read_day(context: BrowserContext, account_index: int, day: date, email: str = "") -> list[DayEvent]:
    """Return the events of one day, all-day ones first. Changes nothing."""
    page = None
    try:
        page = context.new_page()
        view = _day_view(page, account_index, day, email)
    except PlaywrightError as exc:
        raise SourceError(f"Google Calendar page error ({type(exc).__name__})") from None
    finally:
        if page:
            page.close()
    events = [event for strings in view["chips"] if (event := _read_chip(strings, day))]
    return sorted(events, key=lambda e: (e.start if e.start is not None else -1, e.title))


class _NotSaved(SourceError):
    """Save was pressed but Google asked a question first, and we backed out."""


# --- pages ---------------------------------------------------------------------------------------

def _url(index: int, path: str) -> str:
    return f"https://{HOST}/calendar/u/{index}/r/{path}"


def _check_page(page: Page, index: int) -> None:
    """Signed-out, consent and verification pages live on other hosts; so does a wrong /u/<index>/."""
    url = urlsplit(page.url)
    if url.hostname != HOST:
        raise NeedsSignIn("Google Calendar needs you to sign in")
    account = re.search(r"/u/(\d+)(/|$)", url.path)
    if int(account[1] if account else 0) != index:
        raise NeedsSignIn(f"Google Calendar opened a different account than number {index}")


def _wait(page: Page, index: int, probe, problem: str):
    deadline = time.monotonic() + TIMEOUT
    while True:
        _check_page(page, index)
        try:
            result = probe()
        except PlaywrightError:
            result = None       # the page was navigating; look again
        if result:
            return result
        if time.monotonic() > deadline:
            _check_page(page, index)
            raise SourceError(problem)
        page.wait_for_timeout(100)


def _day_view(page: Page, index: int, day: date, email: str = "") -> dict:
    """Open a day and return its texts (see _DAY_JS) once they stop changing."""
    page.goto(_url(index, f"day/{day.year}/{day.month}/{day.day}"), wait_until="domcontentloaded",
              timeout=TIMEOUT * 1000)
    last, since = None, 0.0

    def settled():
        nonlocal last, since
        if email:
            owner = page.evaluate(_OWNER_JS)
            if not owner:
                return None
            if owner.lower() != email:
                raise NeedsSignIn(f"{email} is not signed in to Google Calendar")
        view = page.evaluate(_DAY_JS)
        if not view or not any(_mentions(text, day) for text in view["other"]):
            return None
        if view != last:
            last, since = view, time.monotonic()
        if time.monotonic() - since < SETTLE:
            return None
        # An empty grid may just not have loaded, so it needs the page's own "No events".
        counts = [0 if m[1].lower() == "no" else int(m[1]) for m in map(_COUNT.match, view["other"]) if m]
        return view if len(view["chips"]) >= (max(counts) if counts else 1) else None

    return _wait(page, index, settled, "The Google Calendar day view was not recognised")


def _on_day(page: Page, index: int, title: str, start: datetime, email: str = "") -> bool:
    view = _day_view(page, index, start.date(), email)
    return any(_same_event(strings, title, start) for strings in view["chips"])


def _open_form(page: Page, index: int, title: str, event: CalendarEvent) -> None:
    query = urlencode({"text": title, "dates": f"{event.start:%Y%m%dT%H%M%S}/{event.end:%Y%m%dT%H%M%S}",
                       "location": event.location, "details": event.notes}, quote_via=quote, safe="")
    page.goto(_url(index, "eventedit?" + query), wait_until="domcontentloaded", timeout=TIMEOUT * 1000)

    def value(label: str) -> str:
        field = page.get_by_label(re.compile(rf"^\s*{label}\s*$", re.I)).filter(visible=True).first
        # Short timeout: a missing field is retried by _wait, with a sign-in check each time.
        return " ".join((field.evaluate("e => e.value ?? e.textContent", timeout=300) or "").split())

    def filled() -> bool:
        return (value("(?:add )?title") == title
                and _mentions(value("start date"), event.start.date(), year=True)
                and _mentions(value("end date"), event.end.date(), year=True)
                and _clock(value("start time")) == _minute(event.start)
                and _clock(value("end time")) == _minute(event.end)
                and _save_button(page).is_visible())

    _wait(page, index, filled, "The Google Calendar event page did not show the expected title and times")
    if page.locator("[data-email], [data-hovercard-id], [aria-label*='guests invited' i] [role=treeitem]").count():
        raise SourceError("The Google Calendar event page showed a guest, so nothing was saved")


def _save_button(page: Page):
    return page.get_by_role("button", name="Save", exact=True)


def _save(page: Page, index: int) -> None:
    _save_button(page).click(timeout=TIMEOUT * 1000)
    dialog = page.locator("[role=dialog], [role=alertdialog]").filter(visible=True)
    _wait(page, index, lambda: "/eventedit" not in page.url or dialog.count(), "the event page did not close")
    if "/eventedit" in page.url:
        page.keyboard.press("Escape")   # never answer it: the page is closed without sending
        raise _NotSaved("Google Calendar asked a question when saving (such as sending invitations), "
                        "so the event was not saved")
    # The form closes before the event is sent, and leaving the page too early loses it.
    try:
        page.get_by_text("Event saved").first.wait_for(timeout=SAVED_WAIT * 1000)
    except PlaywrightError:
        pass


# --- text ----------------------------------------------------------------------------------------

def _mentions(text: str, day: date, year: bool = False) -> bool:
    month = rf"(?:{day:%B}|{day:%b})\.?"
    y = str(day.year) if year else ""
    us = rf"\b{month} {day.day}\b" + (rf",? {y}\b" if year else "")
    uk = rf"\b{day.day} {month}" + (rf",? {y}\b" if year else r"(?!\w)")
    return bool(re.search(f"{us}|{uk}", _plain(text), re.I))


def _plain(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).split())


def _minute(when: datetime) -> int:
    return when.hour * 60 + when.minute


def _minutes(hour: str, minute: str | None, half: str | None) -> int:
    h = int(hour)
    if half:
        h = h % 12 + (12 if half.lower() == "pm" else 0)
    return h * 60 + int(minute or 0)


def _clock(text: str) -> int | None:
    match = re.fullmatch(_TIME, _plain(text), re.I)
    return _minutes(*match.groups()) if match else None


def _key(title: str) -> frozenset[str] | str:
    """Titles are equivalent when they differ only in case, punctuation, word order or filler words."""
    text = _plain(title).casefold()
    words = frozenset(re.findall(r"\w+", text.replace("'", "").replace("’", "")))
    return words - _FILLER or words or text


def _has_title(text: str, title: str) -> bool:
    """The title comes first, followed by ", owner, location, ..."; it may contain commas itself."""
    parts = _plain(text).split(", ")
    return any(_key(", ".join(parts[:n])) == _key(title) for n in range(1, len(parts) + 1))


def _read_chip(strings: list[str], day: date) -> DayEvent | None:
    """Read "9am to 12pm, Title, Calendar: ..., Location: ..., December 16, 2026". None if it is no event or declined."""
    texts = [_plain(s) for s in strings]
    timed = next((m for m in map(_CHIP.fullmatch, texts) if m), None)
    all_day = next((s[len("all day, "):] for s in texts if s.lower().startswith("all day, ")), None)
    if not timed and all_day is None:
        return None
    rest = timed[8] if timed else all_day
    # The visible title has a string of its own; it may contain commas, so take the longest that fits.
    title = max((s for s in texts if rest.startswith(s + ",")), key=len, default="") or rest.split(", ")[0]
    details = rest[len(title):]
    if re.search(r", Declined\b", details):
        return None
    place = re.search(r", Location: (.+?)(?:, [A-Z][a-z]+ \d{1,2}, \d{4}.*)?$", details)
    location = place[1].strip(" ,") if place else ""
    if not timed:
        return DayEvent(title, None, None, location)
    end = _minutes(timed[5], timed[6], timed[7])
    start = _minutes(timed[2], timed[3], timed[4] or timed[7])
    if timed[1] and not _mentions(timed[1], day):
        start = 0       # it began on an earlier day
    return DayEvent(title, start, end if end > start else None, location)


def _same_event(strings: list[str], title: str, start: datetime) -> bool:
    titled = any(_has_title(s, title) for s in strings)    # the visible title has a string of its own
    timed = [m for m in (_CHIP.fullmatch(_plain(s)) for s in strings) if m]
    for m in timed:
        begins = {_minutes(m[2], m[3], m[4])}
        if m[7] and not m[4]:   # "9 – 10am": the start's half of the day is not stated
            begins = {_minutes(m[2], m[3], "am"), _minutes(m[2], m[3], "pm")}
        if (_minute(start) in begins and (not m[1] or _mentions(m[1], start.date()))
                and (titled or _has_title(m[8], title) or similar(_plain(m[8]).split(", ")[0], title))):
            return True
    all_day = any(_plain(s).lower().startswith("all day") for s in strings)
    if not timed and not all_day and titled:
        raise SourceError("An event with this title is on that day, but its time could not be read; nothing was added")
    return False
