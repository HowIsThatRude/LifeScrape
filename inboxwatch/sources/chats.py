"""Read which GroupMe, WhatsApp and Telegram chats are unread, from the chat list alone.

No chat is ever opened and nothing is clicked, because opening a chat marks it as read. Everything the page
tries to send by web request is refused too; the lists load without it.
"""
from __future__ import annotations

import re
from datetime import datetime

from ..browser import _needs_sign_in, check_signed_in, open_page, wait_for
from ..models import Message, SourceError
from .linkedin import _parse_shown

# Text of an element, with emoji (drawn as images) but without icons and the hidden "2 unread messages" label.
_TEXT = """const text = e => {
    if (!e) return '';
    const parts = [];
    const walk = n => {
      if (n.nodeType === 3) parts.push(n.data);
      else if (n.nodeType !== 1 || n.matches('svg, [data-icon]')) return;
      else if (n.tagName === 'IMG') parts.push(n.alt || '');
      else if (!n.children.length && /^\\d* ?unread messages?$/i.test(n.textContent.trim())) return;
      else n.childNodes.forEach(walk);
    };
    walk(e);
    return parts.join('').replace(/\\s+/g, ' ').trim();
  };"""

# Each returns null until the list is there, then {unread: [{name, preview, shown, count}]}, top first.
_GROUPME = "() => {" + _TEXT + """
  const list = [...document.querySelectorAll('[data-testid="chat-list-sidebar-pane"] [data-chat-id][data-unread]')];
  if (!list.length) return null;
  return {unread: list.filter(row => row.dataset.unread === 'true').map(row => {
    const open = row.querySelector('[data-chat-open-button]');
    return {name: open?.title || '', preview: '', shown: text(row.querySelector('.indicators')), count: 0};
  })};
}"""
_WHATSAPP = "() => {" + _TEXT + """
  const list = [...document.querySelectorAll('[data-testid="chat-list"] [role="row"]')];
  if (!list.length) return null;
  const part = (row, id) => row.querySelector(`[data-testid="${id}"]`);
  return {unread: list.sort((a, b) => a.getBoundingClientRect().top - b.getBoundingClientRect().top)
    .filter(row => part(row, 'icon-unread-count')).map(row => ({
      name: text(part(row, 'cell-frame-title')), preview: text(part(row, 'last-msg-status')),
      shown: text(part(row, 'chat-list-timestamp')),
      count: parseInt(part(row, 'icon-unread-count').getAttribute('aria-label')) || 0}))};
}"""
# Telegram keeps its sign-in page at the same address.
_TELEGRAM = "() => {" + _TEXT + """
  if (document.body.classList.contains('has-auth-pages')) return {signedOut: true};
  const list = [...document.querySelectorAll('.chatlist-chat[data-peer-id]')].filter(row => row.checkVisibility());
  if (!list.length) return null;
  const badge = row => row.querySelector('.dialog-subtitle-badge-unread.unread');
  return {unread: list.sort((a, b) => a.getBoundingClientRect().top - b.getBoundingClientRect().top)
    .filter(badge).map(row => ({
      name: text(row.querySelector('.peer-title')), preview: text(row.querySelector('.dialog-subtitle-parts')),
      shown: text(row.querySelector('.message-time')), count: parseInt(text(badge(row))) || 0}))};
}"""

# source -> (host, address, list script, milliseconds for new messages to arrive after the list appears)
SITES = {
    "groupme": ("web.groupme.com", "https://web.groupme.com/chats", _GROUPME, 5000),
    "whatsapp": ("web.whatsapp.com", "https://web.whatsapp.com/", _WHATSAPP, 12000),
    "telegram": ("web.telegram.org", "https://web.telegram.org/k/", _TELEGRAM, 8000),
}


def _refuse_changes(route):
    if route.request.method in ("GET", "HEAD", "OPTIONS"):
        route.fallback()
    else:
        route.abort()


def _date(shown: str, now: datetime) -> datetime | None:
    if match := re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", shown):
        try:
            return datetime(int(match[3]), int(match[1]), int(match[2]))
        except ValueError:
            return None
    if match := re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", shown):     # Telegram's 24-hour clock
        return now.replace(hour=int(match[1]), minute=int(match[2]), second=0, microsecond=0)
    return _parse_shown(shown, now)


def fetch(context, source: str, now: datetime) -> list[Message]:
    """Return one Message per unread chat, in the order of the list.

    `context` must block service workers: their requests would get past _refuse_changes.
    """
    host, url, script, settle = SITES[source]
    context.route("**/*", _refuse_changes)
    try:
        with open_page(context, url) as page:
            page.set_viewport_size({"width": 1400, "height": 2200})     # only chats on screen are in the page
            wait_for(page, script, host)
            page.wait_for_timeout(settle)
            check_signed_in(page, host)
            found = page.evaluate(script)
    finally:
        context.unroute("**/*", _refuse_changes)
    if found and found.get("signedOut"):
        raise _needs_sign_in(host)
    if not found or not all(chat["name"] for chat in found["unread"]):
        raise SourceError(f"{host} loaded, but its chat list was not recognised.")
    messages = []
    for place, chat in enumerate(found["unread"]):
        received = _date(chat["shown"], now)
        preview = chat["preview"][:300] or "New messages"
        if chat["count"] > 1:
            preview += f" ({chat['count']} unread)"
        messages.append(Message(source, str(place), chat["name"], "", preview, received or now, url,
                                date_known=received is not None))
    return messages
