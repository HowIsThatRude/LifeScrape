"""The hourly run: read new messages, classify them locally, add must-attend events."""
from __future__ import annotations

import argparse
import ctypes
import logging
import msvcrt
import random
import sys
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from logging.handlers import RotatingFileHandler

from . import browser, config, gcal, triage, wallpaper
from .llm import LocalModel
from .models import ModelUnavailable, NeedsSignIn, SourceError, Triage
from .sources import chats, github, gmail, linkedin
from .store import Store

log = logging.getLogger("inboxwatch")
TIME_BUDGET = 15 * 60        # stop classifying after this; the task is killed at 50 minutes
SPREAD = 5 * 60              # a scheduled run starts up to this many seconds after its time
MAIL_LIMIT = 40
BUSY = 2                     # exit code when another run is active
OVERLAP = timedelta(hours=2)  # re-read a little; the store ignores messages it already has
KEEP_AWAKE, RELEASE = 0x80000001, 0x80000000


@contextmanager
def single_run(path):
    """Yield False if another run holds the lock. The lock ends with the process."""
    with open(path, "a+b") as f:
        f.seek(0)
        try:
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            yield False
            return
        yield True


def guarded(store, name, action):
    """Run one step; record a failure for the digest and carry on."""
    try:
        result = action()
    except Exception as e:
        known = isinstance(e, (SourceError, ModelUnavailable))
        store.record_problem(name, str(e) if known else f"Unexpected {type(e).__name__}",
                             isinstance(e, NeedsSignIn))
        log.error("%s failed: %s", name, type(e).__name__)
        return None
    store.clear_problem(name)
    return result


def start_point(cfg, store, source, now):
    """Where to read from. A stored time in the future means the clock was wrong, so look further back."""
    last = store.last_fetch(source)
    return last if last and last <= now else now - timedelta(days=cfg.first_run_days)


def opened(cfg, account):
    return browser.open_context(cfg.profile_dir, chrome_profile=account.chrome_profile)


def due(cfg, store, app, now):
    """Whether it is time to open this app again. Failed tries count too, so trouble never means more visits."""
    last = store.last_fetch(f"{app} try")
    # Runs start up to SPREAD seconds late, so allow for one late start followed by a punctual one.
    wait = timedelta(hours=cfg.every_hours.get(app, 0), seconds=-2 * SPREAD)
    return not last or last > now or now - last >= wait


def fetch_all(cfg, store, now, everything=False):
    def app_step(app, action):
        if everything or due(cfg, store, app, now):
            store.set_last_fetch(f"{app} try", now)
            guarded(store, app, action)

    def mail(account):
        since = start_point(cfg, store, account.name, now) - OVERLAP
        with opened(cfg, account) as context:
            found, cut_off = gmail.fetch(context, account.name, account.index, since, limit=MAIL_LIMIT,
                                         email=account.email)
        new = store.add_messages(found)
        if cut_off:
            store.record_problem(f"{account.name}, older mail", f"More mail arrived than could be read since "
                                 f"{since:%b} {since.day}. Please check the older messages yourself.", until_seen=True)
        store.set_last_fetch(account.name, now)
        log.info("%s: %d new", account.name, new)

    def linked():
        # The list also shows old conversations, dated by day only, so allow one extra day.
        since = start_point(cfg, store, "linkedin", now) - timedelta(days=1)
        with browser.open_context(cfg.profile_dir, chrome_profile=cfg.linkedin_profile,
                                  service_workers="block") as context:
            found = linkedin.fetch(context, "linkedin", cfg.data_dir / "shots", now)
        store.set_unread("linkedin", found)
        new = store.add_messages([m for m in found if m.received >= since])
        store.set_last_fetch("linkedin", now)
        log.info("linkedin: %d new", new)

    def chat_app(app):
        # Only for the recap page: group chatter is too loose to make calendar events from.
        with browser.open_context(cfg.profile_dir, chrome_profile=cfg.chats_profile,
                                  service_workers="block") as context:
            found = chats.fetch(context, app, now)
        store.set_unread(app, found)
        store.set_last_fetch(app, now)
        log.info("%s: %d unread", app, len(found))

    def repositories():
        with browser.open_context(cfg.profile_dir, chrome_profile=cfg.chats_profile,
                                  service_workers="block") as context:
            store.set_repos(github.fetch(context))
        store.set_last_fetch("github", now)

    for account in cfg.accounts:
        guarded(store, account.name, lambda: mail(account))
    if cfg.linkedin:
        app_step("linkedin", linked)
    for app in cfg.chats:
        app_step(app, lambda: chat_app(app))
    if cfg.github:
        app_step("github", repositories)


def read_calendars(cfg, store, now):
    """Read today and tomorrow, so the recap page is right first thing in the morning."""
    def read(account):
        with opened(cfg, account) as context:
            for day in (now.date(), now.date() + timedelta(days=1)):
                store.set_agenda(account.name, day, gcal.read_day(context, account.index, day, account.email), now)

    for account in cfg.accounts:
        guarded(store, f"{account.name} calendar", lambda: read(account))


def classify(cfg, store, now, deadline):
    model, worked, in_a_row = None, False, 0
    for message in store.pending(100):   # messages that failed before come last
        if time.monotonic() > deadline:
            log.info("time budget reached; the rest waits for the next run")
            break
        model = model or LocalModel(cfg.model, allow_restart=cfg.restart_model)
        try:
            result = triage.triage(model, message, cfg.user_names, now)
        except Exception as e:
            log.error("classifying failed: %s", type(e).__name__)
            failures, error, model = store.note_failure(message, worked), e, None
            if worked and failures >= 3:   # the model reads others, just not this one
                result = Triage("other", True, False, "The local model could not read this. Please check it.")
            else:
                in_a_row += 1
                if in_a_row == 2:          # probably the model, not the messages; everything stays queued
                    raise
                continue
        else:
            worked = True
        store.save_triage(message, result)
        in_a_row = 0
    if in_a_row and not worked:
        raise error


def add_events(cfg, store, context):
    failed = None
    for event_id, event in store.events_to_create():
        try:
            store.mark_event(event_id, gcal.add_event(context, cfg.calendar.index, event, email=cfg.calendar.email))
        except Exception as e:
            text = str(e) if isinstance(e, SourceError) else type(e).__name__
            store.mark_event(event_id, "failed", text, maybe_saved=text.startswith(gcal.UNCONFIRMED))
            failed = failed or e
    if failed:
        raise failed


def run(cfg, everything=False):
    """`everything` also opens the apps that are not due yet."""
    now, deadline = datetime.now(), time.monotonic() + TIME_BUDGET
    with Store(cfg.db) as store:
        store.forget_other_problems([a.name for a in cfg.accounts] + list(cfg.chat_apps) + ["github"] * cfg.github
                                    + [f"{a.name} calendar" for a in cfg.accounts] + ["local model", "calendar"] + ["wallpaper"] * cfg.wallpaper)
        steps(cfg, store, now, deadline, everything)
        store.tidy()


def steps(cfg, store, now, deadline, everything=False):
    def calendar():
        if store.events_to_create():
            with opened(cfg, cfg.calendar) as context:
                add_events(cfg, store, context)

    # The browser is closed while the model runs: together they do not fit well in 16 GB.
    fetch_all(cfg, store, now, everything)
    guarded(store, "local model", lambda: classify(cfg, store, now, deadline))
    guarded(store, "calendar", calendar)
    read_calendars(cfg, store, now)     # after adding events, so it includes them
    if cfg.wallpaper:
        guarded(store, "wallpaper", lambda: wallpaper.update(cfg, store))


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--config")
    parser.add_argument("--sign-in", action="store_true", help="open Chrome to sign in, then check right away")
    parser.add_argument("--spread", action="store_true", help="first wait a random time of up to 5 minutes")
    args = parser.parse_args(argv)
    cfg = config.load(args.config)
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(cfg.data_dir / "inboxwatch.log", maxBytes=500_000, backupCount=2, encoding="utf-8")
    logging.basicConfig(level=logging.INFO, handlers=[handler], format="%(asctime)s %(levelname)s %(message)s")

    if args.spread:
        wait = random.uniform(0, SPREAD)
        log.info("starting in %d:%02d", *divmod(round(wait), 60))
        ctypes.windll.kernel32.SetThreadExecutionState(KEEP_AWAKE)  # or a laptop woken for this sleeps again
        try:
            time.sleep(wait)
        finally:
            ctypes.windll.kernel32.SetThreadExecutionState(RELEASE)

    with single_run(cfg.data_dir / "run.lock") as mine:
        if not mine:
            print("InboxWatch is already running. Try again in a few minutes.", file=sys.stderr)
            return BUSY
        if args.sign_in:
            profiles = dict.fromkeys(a.chrome_profile for a in (*cfg.accounts, cfg.calendar))
            windows = [(p, ["https://mail.google.com/", "https://calendar.google.com/"]) for p in profiles]
            if cfg.linkedin:
                # Not the messages page: that opens the newest conversation and marks it as read.
                windows.append((cfg.linkedin_profile, ["https://www.linkedin.com/login"]))
            if pages := [chats.SITES[app][1] for app in cfg.chats] + [github.START] * cfg.github:
                windows.append((cfg.chats_profile, pages))
            browser.sign_in(cfg.profile_dir, windows)
        ctypes.windll.kernel32.SetThreadExecutionState(KEEP_AWAKE)
        try:
            run(cfg, everything=args.sign_in)
        except Exception as e:
            log.error("run stopped: %s", type(e).__name__)
            raise
        finally:
            ctypes.windll.kernel32.SetThreadExecutionState(RELEASE)
    return 0


if __name__ == "__main__":
    sys.exit(main())
