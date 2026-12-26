"""Read a Gmail inbox. Opens only a search list and each thread's print view, never the thread itself.

Bodies hold the thread's messages newest first, so replies keep their context.
"""
from __future__ import annotations

import json
import re
from datetime import datetime
from urllib.parse import quote_plus

from playwright.sync_api import Error as PlaywrightError

from ..browser import browser_errors, check_address, open_page, wait_for
from ..models import Message, NeedsSignIn, SourceError

HOST = "mail.google.com"
SEARCH = "#search/" + quote_plus("in:inbox -category:promotions -category:social")
MAX_BODY = 6000
SEPARATOR = "\n\n---\n\n"   # between the messages of a thread; triage.py relies on it
PRINT_TIMEOUT_MS = 10_000

# Everything is read in one step, so the state, the rows and the paging button belong together.
# Gmail keeps earlier views in the page, hidden, and names the current one in the title.
_LIST = """() => {
  if (!location.pathname.startsWith(PATH)) return {state: 'other account'};
  if (!location.hash.startsWith('#search/') || /^(inbox|gmail$)/i.test(document.title.trim())) return null;
  if (EMAIL) {   // the title is "Search results - me@example.com - Gmail"
    const shown = document.title.toLowerCase().match(/[^\\s@]+@[^\\s@]+/);
    if (!shown) return null;
    if (shown[0] !== EMAIL) return {state: 'other account'};
  }
  const visible = e => e.checkVisibility({visibilityProperty: true});
  const mains = [...document.querySelectorAll('[role=main]')].filter(visible);
  const rows = mains.flatMap(m => [...m.querySelectorAll('tr')]).filter(visible).flatMap(row => {
    const subject = row.querySelector('[data-legacy-thread-id]');
    if (!subject) return [];
    const sender = [...row.querySelectorAll('[email]')].pop();
    return [{
      thread: subject.dataset.legacyThreadId,
      last: subject.dataset.legacyLastMessageId,
      subject: subject.textContent.trim(),
      sender: sender ? `${sender.getAttribute('name') || ''} <${sender.getAttribute('email')}>`.trim() : '(unknown)',
      preview: (subject.closest('[role=link]') || subject.closest('td')).textContent.trim(),
      titles: [...row.querySelectorAll('[title]')].map(e => e.title),
    }];
  });
  const older = [...document.querySelectorAll('[aria-label="Older"]')].filter(visible);
  const complete = older.length > 0 && older.every(e => e.getAttribute('aria-disabled') === 'true' || e.disabled);
  if (rows.length) return {state: 'rows', rows, complete};
  const empty = /no messages matched|didn.t match any|no results found|nothing matched/i;
  return mains.some(m => empty.test(m.innerText)) ? {state: 'empty', rows, complete: true} : null;
}"""

# Each message is a table: a line with sender and date, a "To" line, then the text. The first line is
# left out, because its date would look like a stated meeting time. null means an unfamiliar layout.
_PRINTED = """() => {
  const texts = [...document.querySelectorAll('table.message')].map(message => {
    const [header, ...rest] = message.rows;
    if (!rest.length || !/\\d[:.]\\d\\d/.test(header.innerText)) return null;
    return rest.map(row => row.innerText).join('\\n').trim();
  });
  return texts.length && !texts.includes(null) ? texts : null;
}"""


def _parse_date(text):
    """Read a full date such as "Fri, Dec 25, 2026, 9:05 AM", or return None."""
    text = " ".join(text.replace(",", " ").split())  # also turns the narrow no-break space into a space
    text = re.sub(r"^[A-Za-z]+ (?=\w+ \w+ \d{4} )", "", text)
    for day in ("%b %d %Y", "%d %b %Y"):
        for clock in ("%I:%M %p", "%H:%M"):
            try:
                return datetime.strptime(text, f"{day} {clock}")
            except ValueError:
                pass
    return None


def _read_list(context, base, account_index, email):
    """Return the search result as {rows, complete}, once two looks in a row agree."""
    probe = _LIST.replace("PATH", json.dumps(f"/mail/u/{account_index}/")).replace("EMAIL", json.dumps(email))
    with open_page(context, base + SEARCH) as page:
        seen = None
        for _ in range(20):
            found = wait_for(page, probe, HOST)
            if found == seen:
                break
            seen = found
            page.wait_for_timeout(500)
        else:
            raise SourceError("Gmail loaded, but its message list kept changing.")
    if seen["state"] == "other account":  # Gmail falls back to another account
        raise NeedsSignIn(f"{email or f'Google account number {account_index}'} is not signed in. "
                          "Run the InboxWatch sign-in and add it there.")
    return seen


def _read_thread(context, url):
    """Return the text of a thread's messages, oldest first, or None if this one cannot be read."""
    page = context.new_page()
    try:
        # Loading a mail's images would tell its sender it was opened; the text needs none of them.
        page.route("**/*", lambda route: route.fallback()
                   if route.request.resource_type == "document" else route.abort())
        page.add_init_script("window.print = () => {}")
        page.goto(url, wait_until="domcontentloaded", timeout=PRINT_TIMEOUT_MS)
        check_address(page, HOST)  # address only: the mail itself may contain a password box
        return page.evaluate(_PRINTED)
    except PlaywrightError:
        if page.is_closed():  # we did not close it, so the whole browser is going away
            raise
        context.cookies(url)  # raises if the browser is gone but the page has not noticed yet
        return None
    finally:
        page.close()


def fetch(context, name, account_index, since, limit=40, email=""):
    """Return (messages, cut_off) for inbox threads whose last message arrived at or after `since`.

    Messages are the newest `limit`, newest first. cut_off is True when newer mail than `since` was
    left out, or may have been. Promotions and Social are not read. With `email`, any other
    account's mail is refused.
    """
    base = f"https://{HOST}/mail/u/{account_index}/"
    listing = _read_list(context, base, account_index, email)

    since = since.replace(second=0, microsecond=0)  # Gmail shows minutes only
    dated = []
    for row in listing["rows"]:
        received = next(filter(None, map(_parse_date, row["titles"])), None)
        if not received or not row["last"]:
            raise SourceError("Gmail loaded, but the layout of its message list was not recognised.")
        dated.append((received, row))
    times = [received for received, _ in dated]
    wanted = sorted((item for item in dated if item[0] >= since), key=lambda item: item[0], reverse=True)
    # An old row proves later pages are old too, but only if Gmail sorted by date, not by relevance.
    reached_old = len(wanted) < len(dated) and times == sorted(times, reverse=True)
    cut_off = len(wanted) > limit or not (listing["complete"] or reached_old)

    messages, printed_any = [], False
    with browser_errors():
        for received, row in wanted[:limit]:
            url = f"{base}?ui=2&view=pt&search=all&th={row['thread']}"
            printed = _read_thread(context, url)
            if printed:
                printed_any = True
                # A mail must not be able to pass part of itself off as another message.
                body = SEPARATOR.join(text.replace(SEPARATOR, "\n---\n") for text in reversed(printed))
            else:
                body = f"(Preview only) {row['preview']}"
            messages.append(Message(name, row["last"], row["sender"], row["subject"], body[:MAX_BODY],
                                    received, f"{base}#inbox/{row['thread']}"))
    if len(messages) > 1 and not printed_any:   # a single one may just be an odd message; its preview is kept
        raise SourceError("Gmail loaded, but the text of its messages could not be read.")
    return messages, cut_off
