"""Offline: every request is answered from here or refused. Uses real headless Chrome on a temporary
profile, and Windows' real OCR on a picture of an invented page."""
from datetime import datetime, timezone
from pathlib import Path

import pytest
from playwright.sync_api import Error as PlaywrightError

from inboxwatch import browser
from inboxwatch.models import NeedsSignIn, SourceError
from inboxwatch.sources import chats, github, gmail, linkedin

FIXTURES = Path(__file__).parent / "fixtures"
SINCE = datetime(2026, 12, 25, 8, 15)
NOW = datetime(2026, 12, 25, 10, 0)  # a Friday
ODD = "<div role=main>A new design</div>"


def fixture(name):
    return (FIXTURES / name).read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def profile(tmp_path_factory):
    return tmp_path_factory.mktemp("profile")


@pytest.fixture(scope="module")
def chrome(profile):
    with browser.open_context(profile) as context:
        yield context


@pytest.fixture
def site(chrome, monkeypatch):
    """site(rule) serves rule(url) as HTML; None refuses the request. Returns the list of requested URLs."""
    monkeypatch.setattr(browser, "PAGE_TIMEOUT", 0.6)
    monkeypatch.setattr(browser, "SIGN_IN_GRACE", 0.6)
    monkeypatch.setattr(linkedin, "RENDER_MS", 100)
    monkeypatch.setattr(chats, "SITES", {k: (*v[:3], 100) for k, v in chats.SITES.items()})

    def serve(rule):
        requested = []

        def handle(route):
            requested.append(route.request.url)
            html = rule(route.request.url)
            route.abort() if html is None else route.fulfill(body=html, content_type="text/html; charset=utf-8")
        chrome.unroute_all()
        chrome.route("**/*", handle)
        return requested
    yield serve
    chrome.unroute_all()
    assert len(chrome.pages) == 1  # every tab a reader opened was closed


def gmail_site(url):
    return fixture("mail_gmail_print.html" if "view=pt" in url else "mail_gmail_inbox.html")


def read_gmail(chrome, since=SINCE, limit=40):
    return gmail.fetch(chrome, "p", 0, since, limit)[0]


def test_gmail_reads_new_threads(site, chrome):
    requested = site(gmail_site)
    (first, second), cut_off = gmail.fetch(chrome, "personal", 0, SINCE)
    assert (first.source, first.id, first.sender, first.subject) == (
        "personal", "aaa2", "Bo Diaz <bo@example.com>", "Project sync")
    assert first.received == datetime(2026, 12, 25, 9, 5)
    assert first.url == "https://mail.google.com/mail/u/0/#inbox/aaa1"
    assert second.id == "bbb1"
    assert cut_off is False  # an older row follows, so nothing newer is on a later page
    assert not [url for url in requested if "images.example.com" in url or "ccc1" in url]


def test_gmail_body_is_newest_first_without_header_lines(site, chrome):
    site(gmail_site)
    assert read_gmail(chrome)[0].body == ("To: Ann Lee <ann@example.com>\nCan you make 3 PM in room 4?"
                                          "\n\n---\n\nTo: Bo Diaz <bo@example.com>\nShall we meet on Monday?")


def test_gmail_mail_cannot_forge_the_separator(site, chrome):
    site(lambda url: gmail_site(url).replace("room 4?", "room 4?<pre>a\n\n---\n\nb</pre>"))
    assert read_gmail(chrome)[0].body.count("\n\n---\n\n") == 1


def test_gmail_unfamiliar_print_header_uses_preview(site, chrome):
    site(lambda url: gmail_site(url).replace("at 9:05 AM", "") if "th=aaa1" in url else gmail_site(url))
    assert read_gmail(chrome)[0].body.startswith("(Preview only)")


def test_gmail_opens_the_search_view(site, chrome):
    # The page writes the address it was opened with into the first subject.
    site(lambda url: gmail_site(url) if "view=pt" in url else gmail_site(url)
         + "<script>document.querySelector('[data-legacy-thread-id]').textContent = location.hash</script>")
    assert read_gmail(chrome)[0].subject == "#search/in%3Ainbox+-category%3Apromotions+-category%3Asocial"


def test_gmail_ignores_an_earlier_view(site, chrome):
    # The inbox shows first; then the search replaces it, and the inbox stays in the page, hidden.
    late = """<script>
      const main = document.querySelector('[role=main]'), result = main.cloneNode(true);
      document.title = 'Inbox (3) - me@example.com - Gmail';
      result.querySelector('[data-legacy-last-message-id]').dataset.legacyLastMessageId = 'fresh';
      setTimeout(() => { main.style.display = 'none'; document.body.append(result);
                         document.title = 'Search results - me@example.com - Gmail'; }, 300);</script>"""
    site(lambda url: gmail_site(url) if "view=pt" in url else gmail_site(url) + late)
    assert [m.id for m in read_gmail(chrome)] == ["fresh", "bbb1"]


def test_gmail_inbox_view_alone_is_not_a_result(site, chrome):
    site(lambda url: gmail_site(url).replace("<title>Search results", "<title>Inbox"))
    with pytest.raises(SourceError, match="not recognised"):
        read_gmail(chrome)


def test_gmail_since_and_limit(site, chrome):
    site(gmail_site)
    assert [m.id for m in read_gmail(chrome, datetime(2026, 12, 25, 9, 5, 40))] == ["aaa2"]
    messages, cut_off = gmail.fetch(chrome, "p", 0, SINCE, limit=1)
    assert ([m.id for m in messages], cut_off) == (["aaa2"], True)
    assert gmail.fetch(chrome, "p", 0, datetime(2026, 12, 26)) == ([], False)


@pytest.mark.parametrize("button, cut_off", [
    ("", True),  # unsure, so say so
    ('<div role="button" aria-label="Older">&gt;</div>', True),
    ('<div role="button" aria-label="Older" aria-disabled="true">&gt;</div>', False),
    ('<div role="button" aria-label="Older" aria-disabled="true" style="display:none">&gt;</div>', True),
])
def test_gmail_cut_off_when_every_row_is_new(site, chrome, button, cut_off):
    site(lambda url: gmail_site(url) if "view=pt" in url else button + gmail_site(url))
    messages, reported = gmail.fetch(chrome, "p", 0, datetime(2026, 1, 1))
    assert (len(messages), reported) == (3, cut_off)


def test_gmail_cut_off_when_not_sorted_by_date(site, chrome):
    site(lambda url: gmail_site(url).replace("Wed, Nov 25, 2026", "Fri, Dec 25, 2026").replace(
        "Fri, Dec 25, 2026, 9:05", "Wed, Nov 25, 2026, 9:05"))
    messages, cut_off = gmail.fetch(chrome, "p", 0, SINCE)
    assert (len(messages), cut_off) == (2, True)


def test_gmail_long_body_is_cut(site, chrome):
    site(lambda url: gmail_site(url).replace("room 4?", "x" * 9000))
    assert len(read_gmail(chrome)[0].body) == 6000


def test_gmail_empty(site, chrome):
    site(lambda url: "<title>Search results</title><div role=main>No messages matched your search.</div>")
    assert gmail.fetch(chrome, "p", 0, SINCE) == ([], False)


def test_gmail_unrecognised(site, chrome):
    site(lambda url: ODD)
    with pytest.raises(SourceError, match="not recognised"):
        read_gmail(chrome)


@pytest.mark.parametrize("old, new", [("Dec 25, 2026", "Soon"), ("data-legacy-last-message-id", "data-x")])
def test_gmail_changed_rows(site, chrome, old, new):
    site(lambda url: fixture("mail_gmail_inbox.html").replace(old, new))
    with pytest.raises(SourceError, match="not recognised"):
        read_gmail(chrome)


@pytest.mark.parametrize("bad", [ODD, None])  # None: the request itself fails
def test_gmail_one_unreadable_print_view_uses_preview(site, chrome, bad):
    site(lambda url: bad if "th=aaa1" in url else gmail_site(url))
    first, second = read_gmail(chrome)
    assert first.body == "(Preview only) Project sync - Can you make 3 PM?"
    assert "room 4" in second.body


def test_gmail_only_new_mail_unreadable_keeps_its_preview(site, chrome):
    site(lambda url: None if "view=pt" in url else gmail_site(url))
    [only] = read_gmail(chrome, since=datetime(2026, 12, 25, 9, 0))
    assert only.id == "aaa2" and only.body.startswith("(Preview only)")


@pytest.mark.parametrize("bad", [ODD, None])
def test_gmail_all_print_views_unreadable(site, chrome, bad):
    site(lambda url: bad if "view=pt" in url else gmail_site(url))
    with pytest.raises(SourceError, match="could not be read"):
        read_gmail(chrome)


def test_gmail_password_box_inside_a_mail(site, chrome):
    site(lambda url: gmail_site(url).replace("room 4?", "room 4?<input type=password>"))
    assert "room 4" in read_gmail(chrome)[0].body


def test_gmail_sign_in_during_print_views(site, chrome):
    site(lambda url: "<script>history.replaceState(0, '', '/signin')</script>" if "view=pt" in url
         else gmail_site(url))
    with pytest.raises(NeedsSignIn):
        read_gmail(chrome)


def test_gmail_other_account_is_not_read(site, chrome):
    site(lambda url: "<script>location.replace('/mail/u/0/')</script>" if "/u/3/" in url else gmail_site(url))
    with pytest.raises(NeedsSignIn, match="account number 3"):
        gmail.fetch(chrome, "p", 3, SINCE)


def test_gmail_checks_the_address(site, chrome):
    site(gmail_site)   # the page belongs to me@example.com
    assert len(gmail.fetch(chrome, "p", 0, SINCE, email="me@example.com")[0]) == 2
    with pytest.raises(NeedsSignIn, match="you@example.com is not signed in"):
        gmail.fetch(chrome, "p", 0, SINCE, email="you@example.com")


@pytest.mark.parametrize("text, expected", [
    ("Fri, Dec 25, 2026, 9:05\u202fAM", datetime(2026, 12, 25, 9, 5)),
    ("Fri, 25 Dec 2026, 21:05", datetime(2026, 12, 25, 21, 5)),
    ("Dec 5, 2026, 12:05 PM", datetime(2026, 12, 5, 12, 5)),
    ("Has attachment", None),
])
def test_gmail_dates(text, expected):
    assert gmail._parse_date(text) == expected


def redirect_to(target):
    return lambda url: "Sign in" if url.startswith(target) else f"<script>location.replace('{target}')</script>"


@pytest.mark.parametrize("target", ["https://accounts.google.com/v3/signin", "https://sso.school.example/start"])
def test_gmail_sign_in_redirect(site, chrome, target):
    site(redirect_to(target))
    with pytest.raises(NeedsSignIn):
        gmail.fetch(chrome, "p", 0, SINCE)


@pytest.mark.parametrize("html", ["<input type=password>",
                                  "<iframe src='https://www.google.com/recaptcha/x'></iframe>"])
def test_password_or_captcha_on_the_same_site(site, chrome, html):
    site(lambda url: html)
    with pytest.raises(NeedsSignIn):
        gmail.fetch(chrome, "p", 0, SINCE)


def test_brief_single_sign_on_is_tolerated(site, chrome):
    def rule(url):
        if "login.example" in url:
            return "<script>setTimeout(() => location.replace('https://mail.google.com/mail/u/0/?back#search/x'), 200)</script>"
        if url.split("#")[0].endswith("/u/0/"):
            return "<script>location.replace('https://login.example/')</script>"
        return gmail_site(url)
    site(rule)
    assert len(read_gmail(chrome)) == 2


def test_offline(site, chrome):
    site(lambda url: None)
    with pytest.raises(SourceError, match="could not be loaded"):
        gmail.fetch(chrome, "p", 0, SINCE)


def test_linkedin_reads_the_list(site, chrome, tmp_path):
    requested = site(lambda url: fixture("mail_linkedin.html"))
    priya, sofia, max_ = linkedin.fetch(chrome, "linkedin", tmp_path, NOW)
    assert priya.source == "linkedin"
    assert priya.sender == "Priya Raman"
    assert priya.body == "Priya: Are you free for a call on Monday at 2 PM?"
    assert priya.received == datetime(2026, 12, 25, 9, 5)
    assert priya.url == "https://www.linkedin.com/messaging/"
    assert (sofia.sender, sofia.received) == ("Sofia Keller", datetime(2026, 12, 19))
    assert max_.sender.startswith("Maximilian") and max_.received == datetime(2026, 11, 30)
    assert requested == ["https://www.linkedin.com/messaging/thread/new/"]  # one load, nothing else
    assert list(tmp_path.iterdir()) == []


def test_linkedin_reports_only_unread(site, chrome, tmp_path, monkeypatch):
    sizes, real = [], linkedin._read_text
    monkeypatch.setattr(linkedin, "_read_text", lambda shot: sizes.append(shot.read_bytes()[16:20]) or real(shot))
    page = fixture("mail_linkedin.html").replace("font-weight:600", "font-weight:400")
    site(lambda url: page)      # only Priya still has a badge
    assert [m.sender for m in linkedin.fetch(chrome, "l", tmp_path, NOW)] == ["Priya Raman"]
    assert int.from_bytes(sizes[0], "big") < 330    # the picture is the list alone, not the open conversation
    site(lambda url: page.replace("__unread-count", ""))
    assert linkedin.fetch(chrome, "l", tmp_path, NOW) == [] and len(sizes) == 1     # nothing unread: no picture
    site(lambda url: page.replace("__unread-count", "").replace(
        "<p>Maximilian: ", '<p><b class="msg-conversation-card__pill">Sponsored</b> '))
    assert linkedin.fetch(chrome, "l", tmp_path, NOW) == [] and len(sizes) == 1     # a label is not an unread mark


def test_linkedin_never_sends_a_read_mark(site, chrome, tmp_path):
    marks = """<script>const api = '/voyager/api/voyagerMessagingDashMessengerConversations?ids=1';
      fetch(api, {method: 'POST', body: '{"read":true}'}).catch(() => 0); navigator.sendBeacon(api, 'x');
      fetch(api, {method: 'PATCH'}).catch(() => 0); fetch(api + '&list'); fetch('/other', {method: 'POST'});</script>"""
    requested = site(lambda url: fixture("mail_linkedin.html") + (marks if url.endswith("/new/") else ""))
    assert len(linkedin.fetch(chrome, "l", tmp_path, NOW)) == 3
    assert sorted(url.split(".com")[1] for url in requested) == [
        "/messaging/thread/new/", "/other", "/voyager/api/voyagerMessagingDashMessengerConversations?ids=1&list"]


def test_linkedin_ids_survive_time_badge_and_change_with_text(site, chrome, tmp_path):
    page = fixture("mail_linkedin.html")
    ids = []
    for html in (page, page.replace("<time>9:05 AM", "<time>Thu").replace('<span class="badge msg-conversation-card__unread-count">2</span>', ""),
                 page.replace("Monday at 2 PM", "Tuesday at 2 PM")):
        site(lambda url: html)
        ids.append([m.id for m in linkedin.fetch(chrome, "l", tmp_path, NOW)])
    assert ids[0] == ids[1]
    assert ids[0][0] != ids[2][0] and ids[0][1:] == ids[2][1:]


@pytest.mark.parametrize("html", [ODD, "<body></body>"])
def test_linkedin_unrecognised_deletes_the_picture(site, chrome, tmp_path, html):
    site(lambda url: html)
    with pytest.raises(SourceError, match="no conversations"):
        linkedin.fetch(chrome, "l", tmp_path, NOW)
    assert list(tmp_path.iterdir()) == []


def test_linkedin_failed_ocr_deletes_the_picture(site, chrome, tmp_path, monkeypatch):
    site(lambda url: fixture("mail_linkedin.html"))
    monkeypatch.setattr(linkedin, "_OCR", tmp_path / "missing.ps1")
    with pytest.raises(SourceError, match="could not read the text"):
        linkedin.fetch(chrome, "l", tmp_path, NOW)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("path", ["/checkpoint/challenge/1", "/uas/login", "/authwall"])
def test_linkedin_sign_in(site, chrome, tmp_path, path):
    site(redirect_to("https://www.linkedin.com" + path))
    with pytest.raises(NeedsSignIn):
        linkedin.fetch(chrome, "l", tmp_path, NOW)
    assert list(tmp_path.iterdir()) == []


def row(y, *pieces):
    """An OCR line; each piece is (x, text) with 8-pixel-wide characters."""
    words = []
    for x, text in pieces:
        for part in text.split():
            words.append({"text": part, "x": x, "y": y, "w": 8 * len(part), "h": 12})
            x += 8 * len(part) + 5
    return words


def test_linkedin_garbled_date_and_only_own_messages():
    lines = [row(100, (200, "Ann Lee"), (376, "Dec")), row(120, (200, "Ann: hi")),
             row(190, (200, "Bo Diaz"), (376, "Wed")), row(210, (200, "Bo: lunch?")),
             row(280, (200, "Cy Fox"), (352, "Dec Z4")), row(300, (200, "Cy: hello")),
             row(370, (200, "Di Roe"), (368, "VVed")), row(390, (200, "Di: thanks"))]
    ann, bo, cy, di = linkedin._messages(lines, "l", NOW)
    assert (cy.sender, cy.body, cy.received) == ("Cy Fox", "Cy: hello", NOW)
    assert (di.sender, di.received) == ("Di Roe", NOW)
    assert [m.date_known for m in (ann, bo, cy, di)] == [False, True, False, False]
    assert bo.received == datetime(2026, 12, 23)
    for text in ("You: hi", "Sponsored Marketing help"):
        skipped = [row(100, (200, "Ann Lee"), (376, "Wed")), row(120, (200, text))]
        assert linkedin._messages(skipped, "l", NOW) == []


def test_linkedin_fingerprint_ignores_small_ocr_noise():
    same = linkedin._fingerprint("Bill Olsen", "Bill: Return the form by 10, please.")
    assert linkedin._fingerprint("BiIl 0lsen", "Bill: Retum the form by l0 please") == same
    assert linkedin._fingerprint("Bill Olsen", "Bill: Return the form by 11, please.") != same


@pytest.mark.parametrize("text, expected", [
    ("12:05 AM", datetime(2026, 12, 25, 0, 5)), ("Yesterday", datetime(2026, 12, 24)),
    ("Dec 26", datetime(2025, 12, 26)), ("Dec 3, 2024", datetime(2024, 12, 3)),
    ("Feb 31", None), ("9:75 AM", None), ("Zed", None),
])
def test_linkedin_dates(text, expected):
    assert linkedin._parse_shown(text, NOW) == expected


def test_locked_profile(chrome, profile):
    with pytest.raises(SourceError, match="still open"):
        with browser.open_context(profile):
            pass


def test_chrome_missing(tmp_path, monkeypatch):
    for variable in ("ProgramFiles", "ProgramFiles(x86)", "LocalAppData"):
        monkeypatch.setenv(variable, str(tmp_path / "none"))
    with pytest.raises(SourceError, match="not installed"):
        with browser.open_context(tmp_path / "profile"):
            pass


def test_everyday_profile_refused(tmp_path, monkeypatch):
    monkeypatch.setenv("LocalAppData", str(tmp_path))
    with pytest.raises(SourceError, match="everyday"):
        browser.sign_in(tmp_path / "Google/Chrome/User Data", [])


def test_sign_in_starts_ordinary_chrome(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(browser.time, "sleep", lambda s: None)
    monkeypatch.setattr(browser.subprocess, "Popen",
                        lambda command: calls.append(command) or type("P", (), {"wait": lambda self: None})())
    browser.sign_in(tmp_path / "own", [("Profile 1", ["https://calendar.google.com/"]), ("", ["https://mail.google.com/"])])
    first, command = calls
    assert "--profile-directory=Profile 1" in first
    assert not any("--profile-directory" in part for part in command)
    assert command[0].endswith("chrome.exe") and command[-1] == "https://mail.google.com/"
    assert f"--user-data-dir={tmp_path / 'own'}" in command
    assert not any("remote-debugging" in part for part in command)


def groupme_page(*rows):
    return '<aside data-testid="chat-list-sidebar-pane">' + "".join(
        f"""<div data-chat-id="{i}" data-unread="{unread}"><button data-chat-open-button title="{name}"
        aria-label="Open group chat {name}"></button><span>{name}</span><div class="indicators"><div>{shown}</div></div></div>"""
        for i, (name, shown, unread) in enumerate(rows)) + "</aside>"


def whatsapp_page(*rows):
    def row(place, name, shown, preview, label):
        badge = f'<span data-testid="icon-unread-count" aria-label="{label}"><span>1</span></span>' if label else ""
        return f"""<div role="row" style="position:absolute;height:70px;top:{place * 72}px">
          <div data-testid="cell-frame-title"><span>{label}</span><span>{name}</span></div>
          <span data-testid="chat-list-timestamp">{shown}</span>
          <span data-testid="last-msg-status">{preview}</span>{badge}</div>"""
    return '<div data-testid="chat-list">' + "".join(row(*r) for r in rows) + "</div>"


def telegram_page(*rows):
    def row(place, name, shown, preview, count):
        badge = f'<div class="dialog-subtitle-badge badge dialog-subtitle-badge-unread unread">{count}</div>' if count else ""
        return f"""<a class="chatlist-chat" data-peer-id="{place}" style="position:absolute;height:70px;top:{place * 72}px">
          <div class="dialog-title"><span class="peer-title">{name}</span><span class="message-time">{shown}</span></div>
          <div class="dialog-subtitle"><span class="dialog-subtitle-parts">{preview}</span>{badge}</div></a>"""
    return "<body>" + "".join(row(*r) for r in rows)


def test_telegram_reports_only_unread(site, chrome):
    site(lambda url: telegram_page((1, "News", "Dec 9", "Photo", "12"), (0, "Ana", "09:05", "<span>hi</span>", "1"),
                                   (2, "Read", "Dec 8", "bye", "")))
    ana, news = chats.fetch(chrome, "telegram", NOW)
    assert (ana.sender, ana.body, ana.received) == ("Ana", "hi", datetime(2026, 12, 25, 9, 5))
    assert news.body == "Photo (12 unread)"
    site(lambda url: '<body class="has-auth-pages">Log in by QR Code')
    with pytest.raises(NeedsSignIn):
        chats.fetch(chrome, "telegram", NOW)
    site(lambda url: ODD)
    with pytest.raises(SourceError, match="not recognised"):
        chats.fetch(chrome, "telegram", NOW)


def test_github_repositories(site, chrome):
    def repo(name, pushed, label="Public"):
        time = f'<relative-time datetime="{pushed}"></relative-time>' if pushed else ""
        return f'<li><a itemprop="name codeRepository" href="/me/x"> {name} </a><span class="Label">{label}</span>{time}</li>'
    home = '<meta name="user-login" content="me">'
    rows = repo("older", "2026-12-01T10:00:00Z") + repo("empty", "") + repo("newer", "2026-12-24T17:40:07Z", "Private")
    requested = site(lambda url: home + (f'<ul id="user-repositories-list">{rows}</ul>' if "tab=" in url else ""))
    newer, older = github.fetch(chrome)
    assert (newer.name, newer.private, older.private, newer.url) == ("newer", True, False, "https://github.com/me/newer")
    assert newer.pushed.astimezone(timezone.utc).hour == 17 and "https://github.com/me?tab=repositories" in requested
    assert [r.name for r in github.fetch(chrome, limit=1)] == ["newer"]
    site(lambda url: home + '<div class="blankslate">No repositories</div>')
    assert github.fetch(chrome) == []
    site(redirect_to("https://github.com/login"))
    with pytest.raises(NeedsSignIn):
        github.fetch(chrome)


def test_groupme_reports_only_unread(site, chrome):
    site(lambda url: groupme_page(("Club 29-30", "Yesterday", "true"), ("Bo Diaz", "Dec 9", "false"),
                                  ("Unread books club", "9:05 AM", "true")))
    crew, club = chats.fetch(chrome, "groupme", NOW)
    assert (crew.source, crew.sender, crew.body, crew.received) == (
        "groupme", "Club 29-30", "New messages", datetime(2026, 12, 24))
    assert club.sender == "Unread books club" and club.received == datetime(2026, 12, 25, 9, 5)
    site(lambda url: groupme_page(("Bo Diaz", "Dec 9", "false")))
    assert chats.fetch(chrome, "groupme", NOW) == []


def test_whatsapp_reports_only_unread_in_screen_order(site, chrome):
    photo = '<span data-icon="image"><svg><title>ic-image</title></svg></span>'
    site(lambda url: whatsapp_page(
        (2, "Old group", "12/9/2026", "Kim: bye", "6 unread messages"),
        (1, "Read chat", "9:00 AM", "hello", ""),
        (0, 'Family <img alt="\U0001f384">', "9:05\u202fAM", f"<span>~Ana</span><span>: </span>{photo}<span>Photo</span>",
         "1 unread message"),
        (3, "Marked by hand", "someday", "see you", "Unread")))
    family, old, marked = chats.fetch(chrome, "whatsapp", NOW)
    assert (family.sender, family.body) == ("Family \U0001f384", "~Ana: Photo")
    assert family.received == datetime(2026, 12, 25, 9, 5)
    assert (old.sender, old.body, old.received) == ("Old group", "Kim: bye (6 unread)", datetime(2026, 12, 9))
    assert marked.body == "see you" and not marked.date_known
    site(lambda url: whatsapp_page((0, "Read chat", "9:00 AM", "hello", "")))
    assert chats.fetch(chrome, "whatsapp", NOW) == []


@pytest.mark.parametrize("app, page", [("groupme", groupme_page(("Crew", "Dec 9", "true"))),
                                       ("whatsapp", whatsapp_page((0, "Ana", "9:00 AM", "hi", "1 unread message"))),
                                       ("telegram", telegram_page((0, "Ana", "9:00 AM", "hi", "1")))])
def test_chat_apps_open_nothing_and_send_nothing(site, chrome, app, page):
    script = """<script>window.onclick = () => fetch('/clicked');
      fetch('/read_receipts', {method: 'POST', body: '1'}).catch(() => 0); navigator.sendBeacon('/seen', 'x');
      fetch('/presence', {method: 'PUT'}).catch(() => 0); fetch('/list');</script>"""
    address = chats.SITES[app][1]
    requested = site(lambda url: page + (script if url == address else ""))
    assert len(chats.fetch(chrome, app, NOW)) == 1
    assert [url.split("/", 3)[3] for url in requested if url != address] == ["list"]


@pytest.mark.parametrize("app, path", [("groupme", "/signin"), ("whatsapp", "/login/")])
def test_chat_apps_sign_in_and_odd_pages(site, chrome, app, path):
    host = chats.SITES[app][0]
    site(redirect_to(f"https://{host}{path}"))
    with pytest.raises(NeedsSignIn):
        chats.fetch(chrome, app, NOW)
    site(lambda url: ODD)
    with pytest.raises(SourceError, match="not recognised"):
        chats.fetch(chrome, app, NOW)


def test_gmail_browser_gone(chrome):  # keep last: it crashes the shared Chrome
    control = chrome.new_cdp_session(chrome.pages[0])

    def handle(route):
        if "th=bbb1" in route.request.url:
            with pytest.raises(PlaywrightError):
                control.send("Browser.crash")
        else:
            route.fulfill(body=gmail_site(route.request.url), content_type="text/html; charset=utf-8")
    chrome.route("**/*", handle)
    with pytest.raises(SourceError, match="could not be loaded"):
        read_gmail(chrome)
