"""Read unread LinkedIn conversations from one screenshot of the owner's messages tab.

LinkedIn forbids automated page reading; the owner allowed screenshots of this one tab and nothing more.
So: one page load, one picture of the conversation list, no clicks, scrolling, typing or reading of message text
from the page. The page is asked only where the list is and which entries are marked unread.

Nothing may be marked as read. The plain messages page opens the newest conversation by itself, so this opens
the "new message" page, which shows the same list, and refuses every messaging change the page tries to send.
"""
from __future__ import annotations

import hashlib
import json
import re
import statistics
import subprocess
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from ..browser import check_signed_in, open_page, wait_for
from ..models import Message, SourceError

HOST = "www.linkedin.com"
URL = f"https://{HOST}/messaging/"
LIST_URL = f"https://{HOST}/messaging/thread/new/"
HEIGHT = 2200     # tall enough for the 20 or so conversations LinkedIn loads at first
RENDER_MS = 8000  # the list appears after the page itself has loaded
_OCR = Path(__file__).resolve().parent.parent / "ocr.ps1"

_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_DATE_LIKE = re.compile(r"[a-z]{3,4}|[a-z]{3} \w{1,2}|\w{1,2}[:.]\w\w ?\w\w", re.I)
# Text that changes while the conversation does not.
_CHANGING = re.compile(r"\b(active (now|\d+\s*\w+ ago)|online|\d+\s*(s|m|h|d|w|mo|min|mins|hours?|days?|weeks?) ago)\b", re.I)


_NOTHING = "LinkedIn loaded, but no conversations could be recognised in the screenshot."

# Where the list is on screen, and each entry's place in it. An unread entry has a badge and a bold name.
# "Sponsored" and "InMail" labels (pills) and the "Load more" button are bold too, but mean nothing here.
_LIST = """() => {
  const visible = e => e.checkVisibility({visibilityProperty: true}) && e.getBoundingClientRect().height > 1;
  const list = [...document.querySelectorAll('[class*="conversations-container__conversations-list"]')].find(visible);
  if (!list) return null;
  const box = list.getBoundingClientRect();
  const x = Math.max(0, box.left), y = Math.max(0, box.top);
  const width = Math.min(innerWidth, box.right) - x, height = Math.min(innerHeight, box.bottom) - y;
  const hasText = e => [...e.childNodes].some(n => n.nodeType === 3 && n.data.trim());
  const kind = e => e.getAttribute('class') || '';
  const unread = e => /unread|notification-badge/i.test(kind(e))
    || hasText(e) && +getComputedStyle(e).fontWeight >= 600 && !/pill|button/i.test(kind(e));
  const rows = [...list.children].filter(visible).map(row => {
    const place = row.getBoundingClientRect();
    return {top: place.top - y, bottom: place.bottom - y,
            unread: [row, ...row.querySelectorAll('*')].some(e => visible(e) && unread(e))};
  });
  return rows.length && width > 0 && height > 0 ? {clip: {x, y, width, height}, rows} : null;
}"""


def _refuse_changes(route):
    if route.request.method != "GET" and "messag" in route.request.url.lower():
        route.abort()
    else:
        route.fallback()


def fetch(context, name, shots_dir, now):
    """Return one Message per visible unread conversation whose latest message is not the owner's own.

    `context` must block service workers: their requests would get past _refuse_changes.
    """
    shots = Path(shots_dir)
    shots.mkdir(parents=True, exist_ok=True)
    for stale in shots.glob("linkedin-*.png"):  # left by a run that was killed
        stale.unlink()
    shot = shots / f"linkedin-{uuid.uuid4().hex}.png"
    context.route("**/*", _refuse_changes)
    try:
        with open_page(context, LIST_URL) as page:
            page.set_viewport_size({"width": 1400, "height": HEIGHT})
            wait_for(page, "() => document.readyState === 'complete'", HOST)
            page.wait_for_timeout(RENDER_MS)
            check_signed_in(page, HOST)
            found = page.evaluate(_LIST)
            if not found:
                raise SourceError(_NOTHING)
            unread = [(row["top"], row["bottom"]) for row in found["rows"] if row["unread"]]
            if not unread:
                return []
            page.screenshot(path=shot, clip=found["clip"])
        lines = _read_text(shot)
    finally:
        shot.unlink(missing_ok=True)
        context.unroute("**/*", _refuse_changes)
    return _messages(lines, name, now, unread)


def _read_text(image):
    """Return the image's OCR lines, each a list of words with text, x, y, w and h."""
    try:
        done = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "RemoteSigned",
             "-File", str(_OCR), "-Path", str(Path(image).resolve())],
            capture_output=True, encoding="utf-8", errors="replace", timeout=90,
            creationflags=subprocess.CREATE_NO_WINDOW)
        if done.returncode == 0:
            return json.loads(done.stdout)["lines"]
    except (subprocess.TimeoutExpired, ValueError):
        pass
    raise SourceError("Windows could not read the text in the LinkedIn screenshot.")


def _text(words):
    return " ".join(word["text"] for word in words)


def _right(words):
    return words[-1]["x"] + words[-1]["w"]


def _rows(words):
    """Group words into rows by height on the page, each split into pieces at wide gaps."""
    rows = []
    for word in sorted(words, key=lambda w: w["y"] + w["h"] / 2):
        middle = word["y"] + word["h"] / 2
        if rows and middle - rows[-1][0] < 7:
            rows[-1][1].append(word)
        else:
            rows.append((middle, [word]))
    for middle, row in rows:
        row.sort(key=lambda w: w["x"])
        pieces = [[row[0]]]
        for word in row[1:]:
            if word["x"] - _right(pieces[-1]) > 14:
                pieces.append([word])
            else:
                pieces[-1].append(word)
        yield middle, pieces


def _parse_shown(text, now):
    """Turn the list's short date ("9:05 AM", "Mon", "Dec 24") into a datetime, or None."""
    text = text.lower().replace(".", "").strip()
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if match := re.fullmatch(r"(\d{1,2}):(\d\d)\s*([ap])m", text):
        hour, minute = int(match[1]) % 12 + 12 * (match[3] == "p"), int(match[2])
        if minute > 59:
            return None
        return min(today.replace(hour=hour, minute=minute), now)
    if text in ("today", "yesterday"):
        return today - timedelta(days=text == "yesterday")
    if re.fullmatch(r"(mon|tue|tues|wed|thu|thur|thurs|fri|sat|sun|(mon|tues|wednes|thurs|fri|satur|sun)day)", text):
        return today - timedelta(days=(now.weekday() - _DAYS.index(text[:3])) % 7)
    if match := re.fullmatch(r"([a-z]{3}) (\d{1,2})(?:,? (\d{4}))?", text):
        try:
            found = datetime(int(match[3] or now.year), _MONTHS.index(match[1]) + 1, int(match[2]))
            return found if match[3] or found <= now else found.replace(year=now.year - 1)
        except ValueError:
            return None
    return None


def _split_header(pieces, right, now, after_gap):
    """Return (sender, shown date) if this row starts a conversation, else None.

    `after_gap` says the row stands apart from a conversation above it.
    """
    if abs(_right(pieces[-1]) - right) > 12:
        return None
    if len(pieces) > 1:
        shown = _text(pieces[-1])
        # A date the OCR garbled still starts a conversation, or its text would join the one above.
        if _parse_shown(shown, now) or _DATE_LIKE.fullmatch(shown) or (after_gap and len(shown) <= 12):
            return _text(sum(pieces[:-1], [])), shown
        return None
    words = pieces[0]
    for count in (2, 1):  # a long name can touch the date
        if len(words) > count and _parse_shown(_text(words[-count:]), now):
            return _text(words[:-count]), _text(words[-count:])
    return None


def _conversations(lines, now):
    """Return [sender, shown date, preview, height on the page] for each entry of the list, the leftmost dated column."""
    words = [word for line in lines for word in line]
    dated = [(_right(piece), pieces[i - 1][0]["x"]) for _, pieces in _rows(words)
             for i, piece in enumerate(pieces) if i and _parse_shown(_text(piece), now)]
    if not dated:
        return []
    right = min(edge for edge, _ in dated)
    left = statistics.median(start for edge, start in dated if edge - right < 12)
    column = [w for w in words if w["x"] >= left - 8 and w["x"] + w["w"] <= right + 12]
    found, last = [], 0
    for middle, pieces in _rows(column):
        if header := _split_header(pieces, right, now, found and middle - last > 30):
            found.append([*header, "", middle])
        elif found and middle - last < 40:
            if len(pieces) > 1 and len(_text(pieces[-1])) <= 2 and right - _right(pieces[-1]) < 12:
                pieces = pieces[:-1]  # unread badge, which the OCR may not read as a number
            found[-1][2] = f"{found[-1][2]} {_text(sum(pieces, []))}".strip()
        else:
            continue
        last = middle
    if found and not found[-1][2]:
        found.pop()  # cut off at the bottom of the list
    return found


def _fingerprint(sender, preview):
    """Hash of the letters and digits, with the characters OCR confuses folded together."""
    parts = []
    for text in (sender, preview):
        text = re.sub(r"[^\w|]|_", "", _CHANGING.sub("", text).lower())
        parts.append(text.translate(str.maketrans("i1|0", "lllo")).replace("rn", "m"))
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()[:24]


def _messages(lines, name, now, unread=None):
    """`unread` holds the (top, bottom) of each unread entry; without it, every entry counts."""
    conversations = _conversations(lines, now)
    if not conversations:
        raise SourceError(_NOTHING)
    messages = []
    for sender, shown, preview, middle in conversations:
        if unread is not None and not any(top <= middle <= bottom for top, bottom in unread):
            continue
        if not re.match(r"you\s*:|sponsored\b", preview, re.I):
            received = _parse_shown(shown, now)
            messages.append(Message(name, _fingerprint(sender, preview), sender, "LinkedIn message",
                                    preview or "(preview could not be read)", received or now, URL,
                                    date_known=received is not None))
    return messages
