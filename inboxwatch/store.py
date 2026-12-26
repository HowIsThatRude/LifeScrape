"""SQLite state shared by the hourly run and the digest window, which are separate processes."""
from __future__ import annotations

import re
import sqlite3
import unicodedata
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

from .models import CalendarEvent, DayEvent, Message, Repo, Triage

MAX_ATTEMPTS = 2   # saves that could not be confirmed; more tries could add more copies
KEEP_UNDATED, KEEP_OVERDUE = timedelta(14), timedelta(3)     # how long something to do stays on the page
EVENT_STATUSES = {"pending", "created", "exists", "failed"}

# "seen" columns hold the state that was acknowledged, so a later change of state shows up again.
SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
    source TEXT NOT NULL, id TEXT NOT NULL, sender TEXT NOT NULL, subject TEXT NOT NULL,
    body TEXT NOT NULL, received TEXT NOT NULL, url TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'untriaged', category TEXT NOT NULL DEFAULT '',
    important INTEGER NOT NULL DEFAULT 0, summary TEXT NOT NULL DEFAULT '',
    date_known INTEGER NOT NULL DEFAULT 1, failures INTEGER NOT NULL DEFAULT 0,
    seen TEXT NOT NULL DEFAULT '', PRIMARY KEY (source, id));
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, start TEXT NOT NULL, end TEXT NOT NULL,
    location TEXT NOT NULL, notes TEXT NOT NULL, thread TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0, error TEXT NOT NULL DEFAULT '', seen TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS problems (
    id INTEGER PRIMARY KEY AUTOINCREMENT, source TEXT NOT NULL UNIQUE, text TEXT NOT NULL,
    needs_sign_in INTEGER NOT NULL DEFAULT 0, until_seen INTEGER NOT NULL DEFAULT 0, seen INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS fetches (source TEXT PRIMARY KEY, at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS agenda (
    source TEXT NOT NULL, day TEXT NOT NULL, title TEXT NOT NULL, start INTEGER, end INTEGER, location TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS agenda_days (
    source TEXT NOT NULL, day TEXT NOT NULL, at TEXT NOT NULL, PRIMARY KEY (source, day));
DROP TABLE IF EXISTS unread;
CREATE TABLE IF NOT EXISTS unread_chats (
    source TEXT NOT NULL, place INTEGER NOT NULL, sender TEXT NOT NULL, preview TEXT NOT NULL,
    received TEXT NOT NULL, date_known INTEGER NOT NULL, PRIMARY KEY (source, place));
CREATE TABLE IF NOT EXISTS actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, source TEXT NOT NULL, message TEXT NOT NULL, kind TEXT NOT NULL,
    due TEXT, done INTEGER NOT NULL DEFAULT 0, UNIQUE (source, message));
CREATE TABLE IF NOT EXISTS repos (name TEXT NOT NULL, pushed TEXT NOT NULL, private INTEGER NOT NULL, url TEXT NOT NULL);
"""


@dataclass(frozen=True)
class ImportantMessage:
    source: str
    sender: str
    subject: str
    summary: str
    received: datetime
    url: str = ""


@dataclass(frozen=True)
class EventNote:
    event: CalendarEvent
    status: str             # created | exists | failed
    error: str = ""
    gave_up: bool = False   # failed MAX_ATTEMPTS times; will not be retried


@dataclass(frozen=True)
class Digest:
    important: list[ImportantMessage] = field(default_factory=list)
    other_counts: dict[str, int] = field(default_factory=dict)      # category -> count
    untriaged: int = 0
    added: list[EventNote] = field(default_factory=list)            # created, or already on the calendar
    failed: list[EventNote] = field(default_factory=list)
    problems: list[tuple[str, str]] = field(default_factory=list)   # (source, text)
    # What acknowledge() needs: exactly the rows, in exactly the states, that are in this digest.
    message_keys: list[tuple[str, str, str]] = field(default_factory=list)  # (state, source, id)
    event_keys: list[tuple[str, int]] = field(default_factory=list)         # (state, id)
    problem_ids: list[int] = field(default_factory=list)
    needs_sign_in: bool = False

    @property
    def empty(self) -> bool:
        return not (self.message_keys or self.event_keys or self.problem_ids)


@dataclass(frozen=True)
class Mail:
    source: str
    sender: str
    subject: str
    summary: str
    category: str           # "" while not sorted yet
    important: bool
    received: datetime
    url: str
    new: bool               # not acknowledged yet


@dataclass(frozen=True)
class Chat:
    source: str
    sender: str
    preview: str
    received: datetime | None


@dataclass(frozen=True)
class Action:
    id: int
    kind: str               # due | reply | check
    due: date | None
    source: str
    sender: str
    subject: str
    received: datetime
    url: str


@dataclass(frozen=True)
class Recap:
    mail: list[Mail]
    chats: list[Chat]                   # unread at the last check
    checked: dict[str, datetime]        # source -> last successful check
    today: list[DayEvent] | None = None     # None if no calendar has been read for today
    today_at: datetime | None = None        # when the calendar read longest ago was read
    repos: list[Repo] = field(default_factory=list)     # last pushed first
    tomorrow: list[DayEvent] | None = None  # the same two for the day after
    tomorrow_at: datetime | None = None
    actions: list[Action] = field(default_factory=list)     # soonest due first, then the newest


_FILLER = {"a", "an", "the", "with", "and", "for", "of", "re", "fw", "fwd", "invitation", "invite",
           "reminder", "updated"}


def _visible(text: str) -> str:
    """One line without control or direction-changing characters, which can disguise what a text says."""
    return "".join(c for c in " ".join(text.split()) if unicodedata.category(c)[0] != "C")


def _for_calendar(text: str) -> str:
    return _visible(text).replace("<", "(").replace(">", ")")   # Google Calendar notes accept HTML


# Words that say what kind of event it is, not which one: "Lunch" is not "Lunch interview with Google".
_GENERIC = {"meeting", "meet", "call", "lunch", "dinner", "coffee", "work", "project", "interview", "appointment",
            "chat", "sync", "session", "visit", "class", "study", "group", "office", "hours", "zoom", "event"}


def similar(a: str, b: str) -> bool:
    """Same meeting? Leans towards False: a duplicate event is better than a missing one."""
    x, y = (set(re.findall(r"\w+", t.casefold())) - _FILLER for t in (a, b))
    if not x or not y:
        return x == y
    numbers = [{w for w in words if any(c.isdigit() for c in w)} for words in (x, y)]
    if all(numbers) and numbers[0] != numbers[1]:   # CS 101 exam / CS 102 exam
        return False
    if not x - _GENERIC or not y - _GENERIC:
        return x == y
    return x <= y or y <= x or len(x & y) / len(x | y) > 0.6


class Store:
    def __init__(self, path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, timeout=30, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA secure_delete=ON")   # erased bodies are overwritten on disk
        self._db.executescript(SCHEMA)

    def close(self) -> None:
        self._db.close()

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *_) -> None:
        self.close()

    @contextmanager
    def _transaction(self, mode: str = "IMMEDIATE"):
        self._db.execute(f"BEGIN {mode}")
        try:
            yield self._db
        except BaseException:
            self._db.execute("ROLLBACK")
            raise
        self._db.execute("COMMIT")

    # Messages

    def add_messages(self, messages: list[Message]) -> int:
        with self._transaction() as db:
            return sum(db.execute(
                "INSERT OR IGNORE INTO messages (source, id, sender, subject, body, received, url, date_known)"
                " VALUES (?,?,?,?,?,?,?,?)",
                (m.source, m.id, _visible(m.sender), _visible(m.subject), m.body, m.received.isoformat(), m.url,
                 m.date_known),
            ).rowcount for m in messages)

    def pending(self, limit: int = 50) -> list[Message]:
        rows = self._db.execute(
            "SELECT * FROM messages WHERE state = 'untriaged' ORDER BY failures > 0, failures DESC, received, source, id LIMIT ?", (limit,))
        return [Message(r["source"], r["id"], r["sender"], r["subject"], r["body"],
                        datetime.fromisoformat(r["received"]), r["url"], bool(r["date_known"])) for r in rows]

    def note_failure(self, message: Message, model_works: bool) -> int:
        """Send the message to the back of the line. Only a failure while the model reads others counts up."""
        key = (message.source, message.id)
        self._db.execute("UPDATE messages SET failures = CASE WHEN ? THEN failures + 1 ELSE max(failures, 1) END"
                         " WHERE source = ? AND id = ?", (model_works, *key))
        return self._db.execute("SELECT failures FROM messages WHERE source = ? AND id = ?", key).fetchone()[0]

    def save_triage(self, message: Message, triage: Triage) -> None:
        with self._transaction() as db:
            changed = db.execute(
                "UPDATE messages SET state = 'triaged', body = '', category = ?, important = ?, summary = ?"
                " WHERE source = ? AND id = ?",
                (triage.category, triage.important, triage.summary, message.source, message.id)).rowcount
            if not changed:
                raise KeyError(f"unknown message {message.source}/{message.id}")
            if triage.must_attend:
                self._queue_event(message, triage)
            self._add_action(message, triage)

    def _add_action(self, message: Message, triage: Triage) -> None:
        if triage.action:
            self._db.execute("INSERT OR IGNORE INTO actions (source, message, kind, due) VALUES (?,?,?,?)",
                             (message.source, message.id, triage.action, triage.due and triage.due.isoformat()))

    def finish_action(self, action_id: int) -> None:
        self._db.execute("UPDATE actions SET done = 1 WHERE id = ?", (action_id,))

    def _queue_event(self, message: Message, triage: Triage) -> None:
        if triage.start is None:
            raise ValueError("must_attend without a start time")
        title = _for_calendar(triage.title or message.subject)
        thread = message.url if "#" in message.url else ""   # LinkedIn has one address for everything
        start = triage.start.isoformat()
        same_time = self._db.execute("SELECT title, thread FROM events WHERE start = ?", (start,))
        if any(similar(title, r["title"]) or (thread and thread == r["thread"]) for r in same_time.fetchall()):
            return
        end = triage.end or triage.start + timedelta(hours=1)
        notes = "\n".join(filter(None, (
            f"Added by InboxWatch from {_for_calendar(message.sender)}: {_for_calendar(message.subject)}",
            _for_calendar(triage.summary), message.url)))
        self._db.execute("INSERT INTO events (title, start, end, location, notes, thread) VALUES (?,?,?,?,?,?)",
                         (title, start, end.isoformat(), _for_calendar(triage.location), notes, thread))

    # Events

    def events_to_create(self) -> list[tuple[int, CalendarEvent]]:
        rows = self._db.execute(
            "SELECT * FROM events WHERE status IN ('pending', 'failed') AND attempts < ? AND start > ?"
            " ORDER BY start, id", (MAX_ATTEMPTS, _now().isoformat()))
        return [(r["id"], _event(r)) for r in rows]

    def mark_event(self, event_id: int, status: str, error: str = "", maybe_saved: bool = False) -> None:
        """Only a save that may have worked uses up an attempt; signed out or offline, it keeps trying."""
        if status not in EVENT_STATUSES:
            raise ValueError(f"unknown event status {status!r}")
        self._db.execute("UPDATE events SET status = ?, error = ?, attempts = attempts + ? WHERE id = ?",
                         (status, error, maybe_saved, event_id))

    # Sources

    def last_fetch(self, source: str) -> datetime | None:
        row = self._db.execute("SELECT at FROM fetches WHERE source = ?", (source,)).fetchone()
        return datetime.fromisoformat(row["at"]) if row else None

    def set_last_fetch(self, source: str, when: datetime) -> None:
        self._db.execute("INSERT OR REPLACE INTO fetches (source, at) VALUES (?,?)", (source, when.isoformat()))

    def record_problem(self, source: str, text: str, needs_sign_in: bool = False,
                       until_seen: bool = False) -> None:
        """An unchanged problem keeps its row, so once acknowledged it does not reappear every hour."""
        with self._transaction() as db:
            # An unseen "until seen" problem keeps its first text, which covers the longest time.
            db.execute("DELETE FROM problems WHERE source = ? AND text <> ? AND NOT until_seen", (source, text))
            db.execute("INSERT OR IGNORE INTO problems (source, text, needs_sign_in, until_seen)"
                       " VALUES (?,?,?,?)", (source, text, needs_sign_in, until_seen))

    def clear_problem(self, source: str) -> None:
        self._db.execute("DELETE FROM problems WHERE source = ?", (source,))

    def forget_other_problems(self, sources) -> None:
        """Drop problems of sources that have been turned off."""
        marks = ",".join("?" * len(sources))
        self._db.execute(f"DELETE FROM problems WHERE NOT until_seen AND source NOT IN ({marks})", tuple(sources))

    def tidy(self) -> None:
        """Clear the write-ahead log, which can still hold erased message text."""
        self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    # Digest

    def missed(self) -> Digest:
        with self._transaction("DEFERRED") as db:   # one consistent snapshot
            messages = db.execute(
                "SELECT * FROM messages WHERE seen <> state ORDER BY received DESC, source, id").fetchall()
            events = db.execute(
                "SELECT * FROM events WHERE status <> 'pending' OR start <= ? ORDER BY start, id",
                                (_now().isoformat(),)).fetchall()
            problems = db.execute("SELECT * FROM problems WHERE needs_sign_in OR seen <> ? ORDER BY source",
                                  (date.today().toordinal(),)).fetchall()
            # Until fixed, a sign-in is asked for at every unlock and other problems return once a day.
        digest = Digest(untriaged=sum(r["state"] == "untriaged" for r in messages),
                        problems=[(r["source"], r["text"]) for r in problems],
                        problem_ids=[r["id"] for r in problems],
                        needs_sign_in=any(r["needs_sign_in"] for r in problems))
        for r in messages:
            digest.message_keys.append((r["state"], r["source"], r["id"]))
            if r["state"] == "untriaged":
                continue
            if r["important"]:
                digest.important.append(ImportantMessage(
                    r["source"], r["sender"], r["subject"], r["summary"],
                    datetime.fromisoformat(r["received"]), r["url"]))
            else:
                digest.other_counts[r["category"]] = digest.other_counts.get(r["category"], 0) + 1
        for r in events:
            done = r["status"] in ("created", "exists")
            gave_up = not done and (r["attempts"] >= MAX_ATTEMPTS or r["start"] <= _now().isoformat())
            state = "gave up" if gave_up else r["status"]
            if r["seen"] == state:
                continue
            digest.event_keys.append((state, r["id"]))
            error = r["error"] or ("" if done else "It started before it could be added")
            note = EventNote(_event(r), r["status"] if done else "failed", error, gave_up)
            (digest.added if done else digest.failed).append(note)
        return digest

    def set_unread(self, source: str, chats: list[Message]) -> None:
        """Replace the list of one app's conversations that are unread right now."""
        with self._transaction() as db:
            db.execute("DELETE FROM unread_chats WHERE source = ?", (source,))
            db.executemany("INSERT INTO unread_chats VALUES (?,?,?,?,?,?)", [
                (source, i, _visible(m.sender), _visible(m.body), m.received.isoformat(), m.date_known)
                for i, m in enumerate(chats)])

    def set_repos(self, repos: list[Repo]) -> None:
        with self._transaction() as db:
            db.execute("DELETE FROM repos")
            db.executemany("INSERT INTO repos VALUES (?,?,?,?)",
                           [(_visible(r.name), r.pushed.isoformat(), r.private, r.url) for r in repos])

    def set_agenda(self, source: str, day: date, events: list[DayEvent], at: datetime) -> None:
        """Replace what is known of one calendar's day, and forget that calendar's earlier days."""
        key = (source, day.isoformat())
        with self._transaction() as db:
            for table in ("agenda", "agenda_days"):
                db.execute(f"DELETE FROM {table} WHERE source = ? AND (day = ? OR day < ?)",
                           (*key, at.date().isoformat()))
            db.execute("INSERT INTO agenda_days VALUES (?,?,?)", (*key, at.isoformat()))
            db.executemany("INSERT INTO agenda VALUES (?,?,?,?,?,?)", [
                (*key, _visible(e.title), e.start, e.end, _visible(e.location)) for e in events])

    def recap(self, since: datetime, today: date) -> Recap:
        """Mail received at or after `since`, and older mail not acknowledged yet; newest first."""
        with self._transaction("DEFERRED") as db:
            mail = db.execute("SELECT * FROM messages WHERE source <> 'linkedin' AND (received >= ? OR seen <> state)"
                              " ORDER BY received DESC, source, id", (since.isoformat(),)).fetchall()
            chats = db.execute("SELECT * FROM unread_chats ORDER BY source, place").fetchall()
            fetches = db.execute("SELECT * FROM fetches").fetchall()
            repos = db.execute("SELECT * FROM repos ORDER BY pushed DESC").fetchall()
            days = [self._agenda(db, day) for day in (today, today + timedelta(1))]
            actions = self._actions(db, today)
        return Recap(
            [Mail(r["source"], r["sender"], r["subject"], r["summary"], r["category"], bool(r["important"]),
                  datetime.fromisoformat(r["received"]), r["url"], r["seen"] != r["state"]) for r in mail],
            [Chat(r["source"], r["sender"], r["preview"], datetime.fromisoformat(r["received"]) if r["date_known"] else None)
             for r in chats],
            {r["source"]: datetime.fromisoformat(r["at"]) for r in fetches},
            *days[0],
            [Repo(r["name"], datetime.fromisoformat(r["pushed"]), bool(r["private"]), r["url"]) for r in repos],
            *days[1], actions)

    @staticmethod
    def _actions(db, today: date) -> list[Action]:
        """What is still open. A newer message in the same thread, such as the owner's own reply, settles the older
        one, but a deadline stays unless the newer message has something to do too. Old ones drop off by themselves."""
        rows = db.execute("""
            SELECT a.id AS action, a.kind, a.due, m.* FROM actions a JOIN messages m ON m.source = a.source AND m.id = a.message
            WHERE NOT a.done AND CASE WHEN a.due IS NULL THEN m.received >= ? ELSE a.due >= ? END
              AND NOT EXISTS (SELECT 1 FROM messages n WHERE n.source = m.source AND n.url = m.url AND instr(m.url, '#')
                AND n.received > m.received AND (a.kind <> 'due' OR EXISTS
                  (SELECT 1 FROM actions b WHERE b.source = n.source AND b.message = n.id)))
            ORDER BY a.due IS NULL, a.due, m.received DESC""",
                          ((today - KEEP_UNDATED).isoformat(), (today - KEEP_OVERDUE).isoformat())).fetchall()
        return [Action(r["action"], r["kind"], date.fromisoformat(r["due"]) if r["due"] else None, r["source"], r["sender"],
                       r["subject"], datetime.fromisoformat(r["received"]), r["url"]) for r in rows]

    @staticmethod
    def _agenda(db, day: date) -> tuple[list[DayEvent] | None, datetime | None]:
        """One day's events and when they were read, or two Nones if no calendar has been read for it."""
        read = db.execute("SELECT min(at) FROM agenda_days WHERE day = ?", (day.isoformat(),)).fetchone()[0]
        if not read:
            return None, None
        events = {}     # the same event can be on both calendars
        for r in db.execute("SELECT * FROM agenda WHERE day = ? ORDER BY start IS NOT NULL, start, title", (day.isoformat(),)):
            events.setdefault((r["title"].casefold(), r["start"], r["end"]),
                              DayEvent(r["title"], r["start"], r["end"], r["location"]))
        return list(events.values()), datetime.fromisoformat(read)

    def acknowledge(self, digest: Digest) -> None:
        with self._transaction() as db:
            db.executemany("UPDATE messages SET seen = ? WHERE source = ? AND id = ?", digest.message_keys)
            db.executemany("UPDATE events SET seen = ? WHERE id = ?", digest.event_keys)
            db.executemany("UPDATE problems SET seen = ? WHERE id = ?",
                           [(date.today().toordinal(), i) for i in digest.problem_ids])
            db.executemany("DELETE FROM problems WHERE until_seen AND id = ?", [(i,) for i in digest.problem_ids])


def _now() -> datetime:
    return datetime.now()


def _event(row: sqlite3.Row) -> CalendarEvent:
    return CalendarEvent(row["title"], datetime.fromisoformat(row["start"]), datetime.fromisoformat(row["end"]),
                         row["location"], row["notes"])