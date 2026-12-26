"""Types shared by every module. See DESIGN.md for who produces and consumes them."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime


@dataclass(frozen=True)
class DayEvent:
    """One entry of a calendar day. Times are minutes after midnight; no start means all day."""
    title: str
    start: int | None
    end: int | None         # None when it is all day or ends on another day
    location: str = ""


class SourceError(Exception):
    """A site could not be read this run. The text is shown to the user."""


class NeedsSignIn(SourceError):
    """A sign-in, consent, CAPTCHA or verification page appeared. Never work around it."""


class ModelUnavailable(Exception):
    """The local model could not answer; messages stay queued for the next run."""


@dataclass(frozen=True)
class Message:
    source: str          # account name from config, e.g. "personal" or "school"
    id: str              # stable id within the source
    sender: str
    subject: str
    body: str            # plain text, at most 6000 characters
    received: datetime   # local time, naive
    url: str = ""
    date_known: bool = True   # False when `received` is a guess; such a message can never become an event


@dataclass(frozen=True)
class Triage:
    category: str        # meeting | deadline | personal | newsletter | promo | other
    important: bool      # worth showing at the top of the digest
    must_attend: bool    # passed every check in triage.py; the only trigger for an event
    summary: str
    title: str = ""
    start: datetime | None = None   # local time, naive
    end: datetime | None = None
    location: str = ""
    action: str = ""         # what the owner has to do: due | reply | check (a meeting's time) | "" for nothing
    due: date | None = None  # only for "due", and only when the message states it


@dataclass(frozen=True)
class CalendarEvent:
    title: str
    start: datetime
    end: datetime
    location: str = ""
    notes: str = ""


@dataclass(frozen=True)
class Repo:
    name: str
    pushed: datetime
    private: bool
    url: str
