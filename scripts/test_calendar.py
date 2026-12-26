"""Add one test event to the real Google Calendar in a visible window, then check it is not added twice."""
import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from inboxwatch import browser, config, gcal
from inboxwatch.models import CalendarEvent, SourceError
from inboxwatch.run import single_run


def main():
    cfg = config.load()
    start = (datetime.now() + timedelta(days=1)).replace(hour=9, minute=0, second=0, microsecond=0)
    event = CalendarEvent("InboxWatch test, safe to delete", start, start + timedelta(minutes=15))
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    with single_run(cfg.data_dir / "run.lock") as mine:
        if not mine:
            return "A check is running. Try again in a few minutes."
        try:
            with browser.open_context(cfg.profile_dir, headless=False,
                                      chrome_profile=cfg.calendar.chrome_profile) as context:
                results = [gcal.add_event(context, cfg.calendar.index, event, email=cfg.calendar.email) for _ in range(2)]
        except SourceError as error:
            return f"FAILED: {error}"
    if results[1] != "exists":
        return f"FAILED: the event may have been added twice ({results}). Check your calendar."
    print(f"Works. Look for '{event.title}' on {start:%A} at 9:00 AM, check the time is right, then delete it.")


if __name__ == "__main__":
    sys.exit(main())
