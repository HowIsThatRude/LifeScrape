"""The recap page, as HTML. Everything read from messages is escaped; links are built here, never copied."""
from __future__ import annotations

import re
from datetime import datetime
from html import escape
from urllib.parse import quote

from .limits import Limit
from .store import Action, Digest, EventNote, Mail, Recap

APPS = {    # source -> name, address that opens no conversation by itself
    "linkedin": ("LinkedIn", "https://www.linkedin.com/messaging/thread/new/"),
    "groupme": ("GroupMe", "https://web.groupme.com/chats"),
    "whatsapp": ("WhatsApp", "https://web.whatsapp.com/"),
    "telegram": ("Telegram", "https://web.telegram.org/k/"),
}
TITLE = "Your recap"
MOST_SHOWN = 8      # emails shown in full for each account; the rest are one line each, folded away

_STYLE = """
:root{color-scheme:light dark;--page:#f1f3f4;--card:#fff;--ink:#1a2126;--soft:#56626b;--line:#e1e5e8;--track:#dde2e5;
--mark:#0b6e4f;--warn:#8a4b00;--warnbg:#fdf0db;--full:#b3261e}
@media(prefers-color-scheme:dark){:root{--page:#121517;--card:#1b1f22;--ink:#e8ebed;--soft:#9ba6ad;--line:#2b3135;
--track:#343b40;--mark:#5cc9a0;--warn:#ffc777;--warnbg:#33270f;--full:#ff8a80}}
*{box-sizing:border-box}
body{margin:0;background:var(--page);color:var(--ink);font:14px/20px "Segoe UI Variable Text","Segoe UI",system-ui,sans-serif;
font-variant-numeric:tabular-nums}
main{max-width:1760px;margin:0 auto;padding:20px 24px 24px;display:flex;flex-direction:column;gap:16px}
h1{font:600 28px/32px "Segoe UI Variable Display","Segoe UI",system-ui,sans-serif;margin:0}
h2{font-size:16px;line-height:24px;font-weight:600;margin:0}
h3{font-size:14px;font-weight:600;margin:0}
p,ul{margin:0;padding:0} ul{list-style:none}
header{display:flex;align-items:center;flex-wrap:wrap;gap:16px 32px}
header>div:first-child{margin-right:auto}
.soft,.at,.when,.why,.none,summary{color:var(--soft)}
.at,.when{font-size:12px;white-space:nowrap}
.limits{display:flex;gap:24px}
.limit{width:216px}
.limit svg{display:block;width:100%;height:8px;margin:4px 0;border-radius:4px;background:var(--track)}
.limit rect{fill:var(--mark)} .limit.high rect{fill:var(--warn)} .limit.full rect{fill:var(--full)}
.limit .soft{font-size:12px;line-height:16px}
.actions{display:flex;gap:8px}
.board{display:flex;gap:16px;align-items:stretch}
.side{flex:0 0 280px;display:flex;flex-direction:column;gap:16px;min-width:0}
.mail{flex:1 1 0;min-width:0} .chats{flex:0 0 312px}
section{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:12px 0;display:flex;flex-direction:column;min-height:0}
section>*{padding-inline:16px}
.top,.line{display:flex;justify-content:space-between;align-items:baseline;gap:12px}
.scroll{overflow-y:auto;min-height:0;scrollbar-width:thin}
li{padding:8px 0;border-top:1px solid var(--line)}
ul>li:first-child{border-top:0}
li a{color:inherit;text-decoration:none;display:block;border-radius:4px}
li a:hover .key,li a:focus-visible .key{text-decoration:underline}
:focus-visible{outline:2px solid var(--mark);outline-offset:2px}
.who,.what{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0}
.who{font-weight:600}
.why{overflow:hidden;display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:2;overflow-wrap:anywhere}
.new::before{content:"";display:inline-block;width:8px;height:8px;border-radius:4px;background:var(--mark);margin-right:8px}
.app{margin-top:16px} .app:first-child{margin-top:8px}
.app li:first-child{padding-top:4px}
.quiet{border-top:1px solid var(--line);padding-top:8px;margin-top:4px}
.today .key{white-space:normal;overflow-wrap:anywhere}
.past{opacity:.6} .now .when{color:var(--mark);font-weight:600} .now .when::before{content:"Now, "}
details{border-top:1px solid var(--line);padding-top:8px;margin-top:4px}
summary{cursor:pointer}
.warn{background:var(--warnbg);color:var(--warn);border-color:transparent;flex-direction:row;align-items:center;gap:16px;flex-wrap:wrap}
.warn ul{flex:1 1 320px} .warn li{border:0;padding:0}
.act{flex:0 0 auto}
.act ul{display:grid;grid-template-columns:repeat(auto-fill,minmax(320px,1fr));gap:0 32px}
.act li{display:flex;align-items:center;gap:12px;border:0} .act li a{flex:1;min-width:0}
.act .do{font-weight:600;color:var(--mark)} .act .soon{color:var(--warn)} .act .late{color:var(--full)}
.act button{padding:4px 12px}
button{font:inherit;font-weight:600;border:1px solid var(--line);border-radius:8px;background:var(--card);color:var(--ink);padding:8px 16px;cursor:pointer;white-space:nowrap}
button:hover{border-color:var(--soft)} button:disabled{opacity:.6;cursor:default}
.warn button{margin-right:16px}
.sr{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%)}
@media(min-width:1180px) and (min-height:560px){
main{height:100vh} .board{flex:1 1 0;min-height:0;align-items:flex-start} .board>*{max-height:100%} .side{min-height:0} .side>section{flex:0 1 auto} .warn{flex:0 0 auto;max-height:30vh;overflow:auto} .act{max-height:30vh}}
.picture main{max-width:none;padding:24px 24px 72px 112px}    /* room for desktop icons and the taskbar */
.picture .scroll{overflow:hidden}
@media(max-width:1179px){.board{flex-wrap:wrap} .mail{flex:1 1 calc(50% - 8px)} .side,.chats{flex:1 1 calc(50% - 8px)} .side{order:-2} .chats{order:-1}}
@media(max-width:699px){main{padding:16px} .limits{width:100%;gap:16px} .limit{width:auto;flex:1} .board{flex-direction:column}
.side,.mail,.chats{flex:none;width:100%}}
"""

_SCRIPT = """
const version = document.body.dataset.version, shown = document.body.dataset.shown;
const post = (what, body) => fetch(what, {method: 'POST', body});
// Only the newest recap tab stays open.
const tabs = new BroadcastChannel('inboxwatch'), born = Date.now();
tabs.onmessage = e => { if (e.data > born) window.close(); };
if (performance.getEntriesByType('navigation')[0]?.type === 'navigate') tabs.postMessage(born);
async function look() {
  if (document.querySelector('details[open]') && !document.hidden) return;     // being read
  try { if (await (await fetch('version')).text() !== version) location.reload(); } catch { }
}
setInterval(look, document.querySelector('#check:disabled') ? 4000 : 30000);
// A reload keeps each list where it was scrolled to.
const lists = [...document.querySelectorAll('.scroll')];
try { JSON.parse(sessionStorage.lists || '[]').forEach((top, i) => { if (lists[i]) lists[i].scrollTop = top; }); } catch { }
addEventListener('pagehide', () => { sessionStorage.lists = JSON.stringify(lists.map(e => e.scrollTop)); });
function mark() {
  const now = new Date(), minute = now.getHours() * 60 + now.getMinutes();
  document.querySelectorAll('[data-start]').forEach(e => {
    const start = +e.dataset.start, end = +e.dataset.end;
    e.classList.toggle('past', end <= minute);
    e.classList.toggle('now', start <= minute && minute < end);
  });
}
mark(); setInterval(mark, 30000);
document.addEventListener('visibilitychange', () => document.hidden || look());
document.getElementById('seen')?.addEventListener('click', async () => { await post('seen', shown); location.reload(); });
document.querySelectorAll('[data-done]').forEach(b => b.addEventListener('click', async () => {
  b.disabled = true; await post('done', b.dataset.done); location.reload(); }));
for (const [id, action] of [['signin', 'sign-in'], ['check', 'check']])
  document.getElementById(id)?.addEventListener('click', async e => {
    e.target.disabled = true; await post(action); location.reload(); });
"""


def _clock(t: datetime) -> str:
    return f"{t.hour % 12 or 12}:{t:%M %p}"


def _when(t: datetime, now: datetime) -> str:
    days = (now.date() - t.date()).days
    return _clock(t) if days == 0 else "Yesterday" if days == 1 else f"{t:%b} {t.day}"


def _plural(n: int, one: str) -> str:
    return f"{n} {one}{'' if n == 1 else 's'}"


def _name(sender: str) -> str:
    return re.sub(r"\s*<[^<>]*>\s*$", "", sender).strip() or sender


def _item(link: str, who: str, when: str, what: str, why: str = "", new: bool = False) -> str:
    lines = (f'<div class="what key">{escape(what)}</div>' if what else "") + \
        (f'<div class="why">{escape(why)}</div>' if why else "")
    return (f'<li><a href="{escape(link)}" target="_blank" rel="noreferrer"><div class="line">'
            f'<span class="who{" new" if new else ""}{"" if what else " key"}">{"<span class=sr>New: </span>" if new else ""}'
            f'{escape(who)}</span><span class="when">{escape(when)}</span></div>{lines}</a></li>')


def _mail_link(mail: Mail | Action, email: str) -> str:
    """Open the thread in the right account, whatever order the accounts are signed in in."""
    thread = re.search(r"#inbox/(\w+)$", mail.url)
    account = f"?authuser={quote(email)}" if email else ""
    return f"https://mail.google.com/mail/{account}#{f'all/{thread[1]}' if thread else 'inbox'}"


def _matters(mail: Mail) -> bool:
    if mail.category in ("promo", "newsletter"):
        return False
    return mail.important or mail.category in ("", "meeting", "deadline", "personal")


def _at(checked: datetime | None, now: datetime) -> str:
    if not checked:
        return "Not checked yet"
    return f"Checked {_when(checked, now)}" + ("" if checked.date() == now.date() else f", {_clock(checked)}")


def _section(id: str, kind: str, title: str, at: str, body: str) -> str:
    return (f'<section id="{escape(id)}" class="{kind}"><div class="top"><h2>{escape(title)}</h2><p class="at">{escape(at)}</p></div>'
            f'<div class="scroll">{body}</div></section>')


def _chats(apps, recap: Recap, now: datetime) -> str:
    """One list for every app. Apps with nothing unread share a line at the end."""
    groups, quiet, total = "", [], 0
    for app in apps:
        name, link = APPS[app]
        chats, at = [c for c in recap.chats if c.source == app], _at(recap.checked.get(app), now)
        total += len(chats)
        if chats:
            items = "".join(_item(link, c.sender, _when(c.received, now) if c.received else "", "", c.preview) for c in chats)
            groups += (f'<div class="app" id="{app}"><div class="top"><h3>{name}: {len(chats)} unread</h3><p class="at">{at}</p></div>'
                       f'<ul>{items}</ul></div>')
        else:
            quiet.append(f'<div class="line" id="{app}"><span class="soft">{name}: '
                         f'{"nothing unread" if app in recap.checked else "no reading yet"}</span><span class="at">{at}</span></div>')
    body = groups + (f'<div class="{"quiet" if groups else ""}">{"".join(quiet)}</div>' if quiet else "")
    return _section("chats", "chats", "Chats", f"{total} unread" if total else "", body)


def _account(account, recap: Recap, now: datetime) -> str:
    mail = [m for m in recap.mail if m.source == account.name]
    first = [m for m in mail if _matters(m)][:MOST_SHOWN]
    rest = [m for m in mail if m not in first]

    def item(m, why):
        return _item(_mail_link(m, account.email), _name(m.sender), _when(m.received, now), m.subject or "(no subject)",
                     why, m.new)
    body = "<ul>" + "".join(item(m, m.summary if m.category else "Not sorted yet") for m in first) + "</ul>" if first else ""
    if rest:
        label = f"{len(rest)} more, such as promotions and newsletters"
        body += f"<details><summary>{label}</summary><ul>{''.join(item(m, '') for m in rest)}</ul></details>"
    return _section(f"mail-{account.name}", "mail", f"{account.name.capitalize()} email", _at(recap.checked.get(account.name), now),
                    body or '<p class="none">No recent email</p>')


def _repos(recap: Recap, now: datetime) -> str:
    items = "".join(_item(r.url, r.name, _when(r.pushed, now), "", "Private" if r.private else "") for r in recap.repos)
    checked = recap.checked.get("github")
    body = f"<ul>{items}</ul>" if items else f'<p class="none">{"No repositories yet" if checked else "Waiting for the next check"}</p>'
    return _section("github", "", "GitHub", "Last push" if items else "", body)


def _limits(limits: list[Limit], now: datetime) -> str:
    if not limits:
        return '<p class="soft">Claude limits appear after your next Claude Code message</p>'

    def meter(m: Limit) -> str:
        level = " full" if m.used >= 90 else " high" if m.used >= 75 else ""
        if not m.resets:
            reset = ""
        elif m.resets <= now:
            reset = f"Reset at {_clock(m.resets)}"
        else:
            day = "" if m.resets.date() == now.date() else f"{m.resets:%a} "
            reset = f"Resets {day}{_clock(m.resets)}"
        return (f'<div class="limit{level}" title="Claude reported this at {_clock(m.at)} on {m.at:%b} {m.at.day}">'
                f'<div class="line"><span>Claude {m.name[0].lower()}{m.name[1:]}</span><b>{m.used}%</b></div>'
                f'<svg role="img" aria-label="{m.used}% used"><rect width="{m.used}%" height="8" rx="4"/></svg>'
                f'<div class="soft">{reset}</div></div>')
    return f'<div class="limits">{"".join(map(meter, limits))}</div>'


def _minute(m: int) -> str:
    return f"{m // 60 % 12 or 12}:{m % 60:02} {'PM' if m // 60 % 24 >= 12 else 'AM'}"


def _day(name: str, events, read: datetime | None, now: datetime) -> str:
    def row(e):
        time = "All day" if e.start is None else _minute(e.start) + (f" to {_minute(e.end)}" if e.end else "")
        place = f'<div class="why">{escape(e.location)}</div>' if e.location else ""
        span = "" if e.start is None or name != "today" else f' data-start="{e.start}" data-end="{e.end or e.start + 60}"'
        return f'<li{span}><div class="when">{time}</div><div class="who key">{escape(e.title)}</div>{place}</li>'
    if events:
        body = f"<ul>{''.join(map(row, events))}</ul>"
    else:
        body = f'<p class="none">{f"Nothing on your calendar {name}" if events is not None else "Waiting for the next check"}</p>'
    return _section(name, "today", name.capitalize(), _at(read, now) if read else "", body)


def _todo(action: Action, accounts, now: datetime, picture: bool) -> str:
    days = (action.due - now.date()).days if action.due else None
    if action.kind == "due":
        level = "" if days is None or days > 2 else " late" if days < 0 else " soon"
        label = ("Due, see the message for when" if days is None else "Due today" if days == 0 else "Due tomorrow" if days == 1
                 else "Was due yesterday" if days == -1 else f"{'Was due' if days < 0 else 'Due'} {action.due:%a, %b} {action.due.day}")
    else:
        level, label = "", {"reply": "Waiting for your reply", "check": "Check this meeting's time"}[action.kind]
    if action.source in APPS:
        link, place = APPS[action.source][1], APPS[action.source][0]
    else:
        link, place = _mail_link(action, next((a.email for a in accounts if a.name == action.source), "")), action.source.capitalize()
    what = action.subject or "(no subject)"
    done = "" if picture else f'<button data-done="{action.id}" aria-label="Done: {escape(what)}">Done</button>'
    return (f'<li><a href="{escape(link)}" target="_blank" rel="noreferrer"><div class="do{level}">{escape(label)}</div>'
            f'<div class="what key">{escape(what)}</div><div class="what soft">{escape(_name(action.sender))}, {escape(place)}, '
            f'{escape(_when(action.received, now))}</div></a>{done}</li>')


def _event(note: EventNote) -> str:
    e = note.event
    state = {"created": "Added", "exists": "Already there"}.get(note.status, "Not added: " + note.error)
    if note.gave_up:
        state += ". Please add this one yourself"
    return (f'<li><div class="line"><span class="who">{escape(e.title)}</span><span class="when">{e.start:%a %b} '
            f'{e.start.day}, {_clock(e.start)}</span></div><div class="why">{escape(state)}</div></li>')


def render(accounts, chat_apps, digest: Digest, recap: Recap, now: datetime, *, version: str, shown: str,
           nonce: str, note: str = "", checking: bool = False, claude: list[Limit] = (), github: bool = False, picture: bool = False) -> str:
    """`picture` is for the wallpaper, where nothing can be pressed."""
    warning, off = "", " disabled" if checking else ""
    if digest.problems or note:
        lines = "".join(f"<li>{escape(source)}: {escape(text)}</li>" for source, text in digest.problems)
        button = f'<button id="signin"{off}>Sign in</button>' if digest.needs_sign_in and not picture else ""
        warning = (f'<section id="warning" class="warn"><h2>Needs attention</h2>'
                   f'<ul>{f"<li>{escape(note)}</li>" if note else ""}{lines}</ul>{button}</section>')
    if recap.actions:
        warning += _section("actions", "act", "Needs action", "",
                            f'<ul>{"".join(_todo(a, accounts, now, picture) for a in recap.actions)}</ul>')
    side = (_day("today", recap.today, recap.today_at, now)
            + _day("tomorrow", recap.tomorrow, recap.tomorrow_at, now)) if accounts else ""
    if events := digest.failed + digest.added:
        side += _section("changes", "", "Calendar changes", "", f'<ul>{"".join(map(_event, events))}</ul>')
    if github:
        side += _repos(recap, now)
    board = (f'<div class="side">{side}</div>' if side else "") + "".join(_account(a, recap, now) for a in accounts)
    if chat_apps:
        board += _chats(chat_apps, recap, now)
    new = sum(m.new for m in recap.mail)
    counts = ([f"{len(recap.actions)} to act on"] if recap.actions else []) + ([_plural(len(recap.today), "event")] if recap.today else []) \
        + ([_plural(sum(c.source in chat_apps for c in recap.chats), "unread chat")] if chat_apps else []) \
        + [_plural(new, "new email")]
    check = f'<button id="check"{off}>{"Checking" if checking else "Check now"}</button>'
    seen = '<button id="seen">Mark all as seen</button>' if not digest.empty else ""
    actions = f'<p class="soft">Updated {_clock(now)}</p>' if picture else f'<div class="actions">{check}{seen}</div>'
    script = "" if picture else f'<script nonce="{nonce}">{_SCRIPT}</script>'
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><title>{TITLE}</title>'
            f'<meta name="viewport" content="width=device-width,initial-scale=1"><link rel="icon" href="data:,">'
            f'<style nonce="{nonce}">{_STYLE}</style></head><body{' class="picture"' if picture else ""} data-version="{version}" data-shown="{shown}"><main>'
            f'<header><div><h1>{now:%A, %B} {now.day}</h1><p class="soft">{escape(", ".join(counts))}</p></div>'
            f'{_limits(claude, now)}{actions}</header>{warning}<div class="board">{board}</div></main>'
            f'{script}</body></html>')
