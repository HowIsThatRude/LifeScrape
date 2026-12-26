import multiprocessing
from datetime import datetime, timedelta

import pytest

from inboxwatch.models import Message, Triage
from inboxwatch.store import MAX_ATTEMPTS, Store, similar

START = datetime(2026, 12, 28, 14, 0)


@pytest.fixture
def store(tmp_path):
    with Store(tmp_path / "data" / "test.db") as s:
        yield s


def msg(id="1", source="school", body="secret-body-text"):
    return Message(source, id, "Prof. Lee", "Advising", body, datetime(2026, 12, 25, 9, int(id) % 60), "https://x/1")


def tri(**changes):
    values = dict(category="meeting", important=True, must_attend=True, summary="Meet Prof. Lee",
                  title="Advising with Prof. Lee", start=START, end=START + timedelta(minutes=30), location="Room 2")
    return Triage(**{**values, **changes})


def triaged(store, id="1", **changes):
    store.add_messages([msg(id)])
    store.save_triage(msg(id), tri(**changes))


def test_messages_are_unique_per_source(store):
    assert store.add_messages([msg("1"), msg("1"), msg("1", "personal")]) == 2
    assert store.add_messages([msg("1"), msg("2")]) == 1
    assert store.pending(10)[0] == msg("1", "personal")
    assert len(store.pending(2)) == 2


def test_triage_queues_event_and_erases_body(store, tmp_path):
    triaged(store)
    assert store.pending(10) == []
    [(_, event)] = store.events_to_create()
    assert (event.title, event.start, event.end, event.location) == (
        "Advising with Prof. Lee", START, START + timedelta(minutes=30), "Room 2")
    store.close()
    for file in (tmp_path / "data").iterdir():
        assert b"secret-body-text" not in file.read_bytes()


def test_only_must_attend_queues(store):
    triaged(store, must_attend=False)
    assert store.events_to_create() == []


def test_triage_and_event_are_one_transaction(store):
    store.add_messages([msg()])
    with pytest.raises(ValueError):
        store.save_triage(msg(), tri(start=None))
    assert store.pending(10) == [msg()]
    with pytest.raises(KeyError):
        store.save_triage(msg("9"), tri())
    assert store.events_to_create() == []


def test_same_meeting_queued_once(store):
    triaged(store, "1")
    triaged(store, "2", title="Reminder: advising with Prof. Lee")
    assert len(store.events_to_create()) == 1
    triaged(store, "3", title="Dentist")
    triaged(store, "4", start=START + timedelta(days=1), end=None)
    assert len(store.events_to_create()) == 3


@pytest.mark.parametrize("a, b, same", [
    ("Interview: Acme", "Acme interview", True),
    ("Meeting", "Meeting with Bob", False),
    ("Lunch", "Lunch interview with Google", False),
    ("Work", "Work study interview", False),
    ("Call Mom", "Call", False),
    ("Meeting", "The meeting", True),
    ("Interview with Acme", "Acme interview confirmation", True),
    ("Meeting with Alice", "Meeting with Bob", False),
    ("Math 201 final exam", "Math 202 final exam", False),
    ("", "Dentist", False),
])
def test_similar(a, b, same):
    assert similar(a, b) is similar(b, a) is same


def test_failed_events_retry_then_give_up(store):
    triaged(store)
    [(event_id, _)] = store.events_to_create()
    for attempt in range(1, MAX_ATTEMPTS + 1):
        assert len(store.events_to_create()) == 1
        store.mark_event(event_id, "failed", "not confirmed", maybe_saved=True)
        [note] = store.missed().failed
        assert note.error == "not confirmed" and note.gave_up is (attempt == MAX_ATTEMPTS)
    assert store.events_to_create() == []
    with pytest.raises(ValueError):
        store.mark_event(event_id, "done")


def test_acknowledged_failure_returns_when_its_outcome_changes(store):
    triaged(store)
    [(event_id, _)] = store.events_to_create()
    store.mark_event(event_id, "failed", "x")
    store.acknowledge(store.missed())
    store.mark_event(event_id, "failed", "x")
    assert store.missed().empty
    store.mark_event(event_id, "created")
    assert [n.status for n in store.missed().added] == ["created"]


def test_acknowledge_hides_exactly_what_was_shown(store):
    triaged(store, "1")
    store.add_messages([msg("2")])
    store.record_problem("school", "sign in again")
    shown = store.missed()
    assert (len(shown.important), shown.untriaged, shown.problems) == (1, 1, [("school", "sign in again")])
    # All of this happens while the window is open.
    store.save_triage(msg("2"), tri(must_attend=False))
    store.add_messages([msg("3")])
    [(event_id, _)] = store.events_to_create()
    store.mark_event(event_id, "created")
    store.record_problem("school", "page changed")
    store.acknowledge(shown)
    left = store.missed()
    assert [k[2] for k in left.message_keys] == ["3", "2"]
    assert len(left.important) == 1 and len(left.added) == 1
    assert left.problems == [("school", "page changed")]
    store.acknowledge(left)
    assert store.missed().empty


def test_other_counts(store):
    for id, category in (("1", "promo"), ("2", "promo"), ("3", "newsletter")):
        triaged(store, id, category=category, important=False, must_attend=False)
    assert store.missed().other_counts == {"promo": 2, "newsletter": 1}


def test_problem_reappears_after_clearing(store):
    store.record_problem("school", "sign in again")
    store.acknowledge(store.missed())
    store.record_problem("school", "sign in again")
    assert store.missed().empty
    store.clear_problem("school")
    store.record_problem("school", "sign in again")
    assert not store.missed().empty


def test_last_fetch(store):
    assert store.last_fetch("school") is None
    store.set_last_fetch("school", START)
    store.set_last_fetch("school", START + timedelta(hours=1))
    assert store.last_fetch("school") == START + timedelta(hours=1)


def _writer(path, source):
    with Store(path) as s:
        for i in range(100):
            s.add_messages([msg(str(i), source)])
            s.missed()


def test_two_processes_share_the_database(tmp_path):
    path = tmp_path / "shared.db"
    workers = [multiprocessing.Process(target=_writer, args=(path, name)) for name in ("a", "b")]
    for w in workers:
        w.start()
    for w in workers:
        w.join(30)
    assert [w.exitcode for w in workers] == [0, 0]
    with Store(path) as s:
        assert len(s.pending(500)) == 200

def test_an_unfixed_problem_comes_back_the_next_day(tmp_path):
    with Store(tmp_path / "p.db") as store:
        store.record_problem("personal", "sign in again")
        store.acknowledge(store.missed())
        assert store.missed().empty
        store._db.execute("UPDATE problems SET seen = seen - 1")   # a day passes
        assert store.missed().problems == [("personal", "sign in again")]


def test_a_needed_sign_in_shows_at_every_unlock_until_fixed(tmp_path):
    with Store(tmp_path / "p.db") as store:
        store.record_problem("personal", "sign in again", True)
        store.acknowledge(store.missed())
        assert store.missed().needs_sign_in and not store.missed().empty
        store.clear_problem("personal")
        assert store.missed().empty


def thread_message(id, subject="Re: draft", url="https://mail.google.com/mail/u/0/#inbox/abc", **more):
    return Message("school", id, "Kim <k@x.edu>", subject, "b", datetime(2026, 12, 25, 9), url, **more)


def meeting(title):
    start = datetime(2026, 12, 29, 14)
    return Triage("meeting", True, True, "See <b>this</b>", title, start, start + timedelta(minutes=30))


def test_a_reply_about_the_same_meeting_does_not_add_it_twice(tmp_path):
    with Store(tmp_path / "s.db") as store:
        for id, title, url in (("1", "Thesis draft review", None), ("2", "Meeting with Dr. Lee", None),
                               ("3", "Coffee", "https://mail.google.com/mail/u/0/#inbox/other")):
            m = thread_message(id, **({"url": url} if url else {}))
            store.add_messages([m])
            store.save_triage(m, meeting(title))
        assert [e.title for _, e in store.events_to_create()] == ["Thesis draft review", "Coffee"]


def test_disguised_text_does_not_reach_the_calendar(tmp_path):
    with Store(tmp_path / "s.db") as store:
        m = thread_message("1", subject='Hi\u202e <a href="https://evil.example">Join</a>', date_known=False)
        store.add_messages([m])
        assert not store.pending()[0].date_known
        store.save_triage(m, meeting("<i>Call</i>"))
        event = store.events_to_create()[0][1]
        assert not set("<>\u202e") & set(event.title + event.notes)
        assert "\u202e" not in store.missed().important[0].subject


def test_event_that_started_before_it_was_added_is_reported(tmp_path, monkeypatch):
    with Store(tmp_path / "s.db") as store:
        m = thread_message("1")
        store.add_messages([m])
        store.save_triage(m, meeting("Call"))
        assert not store.missed().failed
        monkeypatch.setattr("inboxwatch.store._now", lambda: datetime(2026, 12, 30))
        assert store.events_to_create() == [] and store.missed().failed[0].gave_up


def test_an_unseen_warning_keeps_the_earlier_date(tmp_path):
    with Store(tmp_path / "s.db") as store:
        store.record_problem("personal, older mail", "since Dec 15", until_seen=True)
        store.record_problem("personal, older mail", "since Dec 23", until_seen=True)
        assert store.missed().problems == [("personal, older mail", "since Dec 15")]


def test_actions(store):
    today = datetime(2026, 12, 25, 12)

    def add(id, at, thread, action="", due=None):
        m = Message("school", id, "Kim <k@x.edu>", f"Mail {id}", "b", at, f"https://mail.google.com/mail/u/0/#inbox/{thread}")
        store.add_messages([m])
        store.save_triage(m, tri(must_attend=False, action=action, due=due))

    def shown():
        return [a.subject[5:] for a in store.recap(today, today.date()).actions]
    day = timedelta(1)
    add("reply", today - day, "t1", "reply")
    add("undated", today - 2 * day, "t2", "due")
    add("later", today - day, "t3", "due", today.date() + 5 * day)
    add("soon", today - 30 * day, "t4", "due", today.date())
    add("late", today - 9 * day, "t5", "due", today.date() - 3 * day)
    add("too late", today - 9 * day, "t6", "due", today.date() - 4 * day)
    add("too old", today - 20 * day, "t7", "reply")
    add("nothing", today, "t8")
    assert shown() == ["late", "soon", "later", "reply", "undated"]
    add("my answer", today, "t1")
    add("chatter", today, "t3")         # a deadline still stands
    assert shown() == ["late", "soon", "later", "undated"]
    store.finish_action(store.recap(today, today.date()).actions[0].id)
    assert shown() == ["soon", "later", "undated"]
