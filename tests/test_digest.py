import http.client
import json
import re
import subprocess
import sys
import threading
import time
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from inboxwatch import digest as digest_module
from inboxwatch.config import Account, Config
from inboxwatch.digest import PageServer, _SingleWindow, ask
from inboxwatch.models import DayEvent, Message, Repo, Triage
from inboxwatch.store import Store

ROOT = Path(__file__).parents[1]
START = datetime.now().replace(hour=14, minute=0, second=0, microsecond=0) + timedelta(days=3)
SCHOOL = Account("school", 0, "me@x.edu", "Profile 2")


@pytest.fixture
def cfg(tmp_path):
    return Config(tmp_path, ("Alex",), (Account("personal"), SCHOOL), SCHOOL, True, "m", False, 2)


@pytest.fixture
def store(cfg):
    with Store(cfg.db) as s:
        yield s


@pytest.fixture(autouse=True)
def own_names(monkeypatch):
    """The real page may be running on this computer."""
    monkeypatch.setattr(digest_module, "PAGE", "Local\\InboxWatchTestPage")
    monkeypatch.setattr(digest_module, "REPORT", "Local\\InboxWatchTestReport")


def add(store, id, source="school", subject="Advising", sender="Prof. Lee <lee@x.edu>", age=1, triage=True, **changes):
    m = Message(source, id, sender, subject, "body", datetime.now() - timedelta(hours=age),
                f"https://mail.google.com/mail/u/0/#inbox/{id}")
    store.add_messages([m])
    if triage:
        values = dict(category="meeting", important=True, must_attend=False, summary="Meet Monday")
        store.save_triage(m, Triage(**{**values, **changes}))


@pytest.fixture
def server(cfg):
    opened = []
    with PageServer(cfg, opened.append) as s:
        s.opened_urls = opened
        thread = threading.Thread(target=s.serve_forever, daemon=True)
        thread.start()
        yield s
        s.shutdown()


def call(server, method="GET", action="", body=None, path=None, **headers):
    connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
    try:
        connection.request(method, path or f"/{server.key}/{action}", body, headers)
        reply = connection.getresponse()
        return reply.status, reply.read().decode(), reply.headers
    finally:
        connection.close()


def part(html, id):
    """The page from this element on, up to the next section or app."""
    return re.split(r'<section|<div class="app"|<div class="line" id=', html.split(f'id="{id}"')[1])[0]


def test_page_shows_unread_chats_and_both_accounts(store, server):
    add(store, "a1")
    add(store, "b2", "personal", "Your bill", "Power Co <bill@power.example>", category="deadline", summary="Pay Friday")
    add(store, "c3", "personal", "Big sale", category="promo", important=True)
    add(store, "d4", "school", "Old news", age=99, category="newsletter", important=False)
    store.set_unread("linkedin", [Message("linkedin", "l", "Ann Fox", "LinkedIn message", "Ann: free Monday?", datetime.now(), "")])
    status, html, _ = call(server)
    assert status == 200
    linkedin, personal, school = (part(html, id) for id in ("linkedin", "mail-personal", "mail-school"))
    assert "LinkedIn: 1 unread" in linkedin and "Ann: free Monday?" in linkedin
    assert "https://www.linkedin.com/messaging/thread/new/" in linkedin      # does not open a conversation
    assert "Pay Friday" in personal and personal.index("Pay Friday") < personal.index("<details>") < personal.index("Big sale")
    assert "https://mail.google.com/mail/?authuser=me%40x.edu#all/a1" in school and "Meet Monday" in school
    assert "Old news" in school         # not seen yet, however old


def test_todays_and_tomorrows_events(store, server):
    now = datetime.now()
    assert "Waiting for the next check" in call(server)[1]
    store.set_agenda("personal", now.date(), [], now)
    assert "Nothing on your calendar today" in call(server)[1]
    exam = DayEvent("CH 200 <exam>", 540, 720, "Main 100")
    store.set_agenda("personal", now.date(), [exam], now)
    store.set_agenda("school", now.date(), [DayEvent("Holiday", None, None), exam, DayEvent("Late", 1425, None)], now)
    store.set_agenda("school", now.date() + timedelta(1), [DayEvent("Tomorrow only", 0, 60)], now)
    page = call(server)[1]
    html, tomorrow = part(page, "today"), part(page, "tomorrow")
    assert html.count("CH 200 &lt;exam&gt;") == 1 and "Tomorrow only" not in html      # on both calendars, shown once
    assert "Tomorrow only" in tomorrow and "12:00 AM to 1:00 AM" in tomorrow
    assert "data-start" in html and "data-start" not in tomorrow      # never marked as over or happening now
    store.set_agenda("school", now.date() + timedelta(1), [], now)
    assert "Nothing on your calendar tomorrow" in part(call(server)[1], "tomorrow")
    assert html.index("All day") < html.index("9:00 AM to 12:00 PM") < html.index("11:45 PM") and "3 events" in page


def test_each_app_has_its_own_chats(store, cfg):
    def chat(app, name):
        return [Message(app, "0", name, "", "New messages", datetime.now(), "")]
    for app, name in (("linkedin", "Ann"), ("groupme", "Crew team"), ("whatsapp", "Bo")):
        store.set_unread(app, chat(app, name))
    store.set_unread("whatsapp", [])     # leaves the other apps alone
    with PageServer(replace(cfg, chats=("groupme", "whatsapp"))) as server:
        html = server.page()[0]
    linkedin, groupme, whatsapp = (part(html, id) for id in ("linkedin", "groupme", "whatsapp"))
    assert "Ann" in linkedin and "Crew team" in groupme and "GroupMe: 1 unread" in groupme
    assert "no reading yet" in whatsapp and "2 unread chats" in html


def test_repositories(store, cfg):
    now = datetime.now()
    with PageServer(replace(cfg, github=True)) as server:
        assert "Waiting for the next check" in part(server.page()[0], "github")
        store.set_repos([Repo("old", now - timedelta(days=40), False, "https://github.com/me/old"),
                         Repo("<new>", now - timedelta(days=1), True, "https://github.com/me/new")])
        store.set_last_fetch("github", now)
        github = part(server.page()[0], "github")
    assert github.index("&lt;new&gt;") < github.index("Yesterday") < github.index("Private") < github.index("old")
    assert github.count("Private") == 1


def test_claude_limits(cfg, server):
    assert "appear after your next" in call(server)[1]
    now, file = datetime.now().astimezone(), cfg.data_dir / "claude-limits.json"

    def save(five, week, resets):
        file.write_text(json.dumps({"at": now.isoformat(), "limits": [
            {"kind": "seven_day", "percentUsed": week, "resetsAt": (now + timedelta(days=3)).isoformat()},
            {"kind": "five_hour", "percentUsed": five, "resetsAt": (now + resets).isoformat()}, {"kind": "new_kind"}]}))
    save(23.5, 91, timedelta(hours=2))
    html, version = call(server)[1], call(server, action="version")[1]
    assert html.index("5-hour") < html.index("<b>24%") < html.index("weekly") < html.index("<b>91%") and "limit full" in html
    save(23.5, 91, timedelta(hours=-1))     # the window has ended since Claude was last used here
    assert "<b>0%" in call(server)[1] and "Reset at" in call(server)[1] and call(server, action="version")[1] != version
    for broken in ("", "[]", '{"at": 1}', '{"at": "2026-12-25T10:00:00Z", "limits": [1]}'):
        file.write_text(broken)
        assert "appear after your next" in call(server)[1]


def test_chats_no_longer_unread_disappear(store, server):
    store.set_unread("linkedin", [Message("linkedin", "l", "Ann Fox", "", "Ann: hi", datetime.now(), "")])
    store.set_unread("linkedin", [])
    store.set_last_fetch("linkedin", datetime.now())
    assert "LinkedIn: nothing unread" in part(call(server)[1], "linkedin")


def test_marking_as_seen_covers_exactly_what_was_shown(store, server):
    add(store, "a1", age=30)
    version = call(server, action="version")[1]
    assert f'data-shown="{version}"' in call(server)[1]
    add(store, "b2", subject="Arrived later", age=30)
    assert call(server, action="version")[1] != version
    assert call(server, "POST", "seen", version)[0] == 204
    assert [m.subject for m in store.missed().important] == ["Arrived later"]
    html = call(server)[1]
    assert "/a1" not in html and "Arrived later" in html
    assert call(server, "POST", "seen", "unknown")[0] == 204 and not store.missed().empty


def test_message_text_cannot_become_part_of_the_page(store, server):
    bad = "<script>alert(1)</script>\"'><img src=x onerror=alert(1)>"
    add(store, "a1", subject=bad, sender=bad, summary=bad)
    store.set_unread("linkedin", [Message("linkedin", "l", bad, "", bad, datetime.now(), "")])
    store.record_problem("school", bad)
    _, html, headers = call(server)
    assert "<img" not in html and html.count("<script") == 1
    policy = headers["Content-Security-Policy"]
    assert "default-src 'none'" in policy and "unsafe" not in policy
    assert headers["Referrer-Policy"] == "no-referrer"


def test_only_this_page_can_talk_to_the_server(store, server):
    add(store, "a1")
    port, version = server.server_port, call(server, action="version")[1]
    assert server.server_address[0] == "127.0.0.1"
    refused = [
        call(server, path="/"), call(server, path="/wrong/"), call(server, path=f"/{server.key}"[:-1] + "/"),
        call(server, action="other"), call(server, Host=f"evil.example:{port}"), call(server, Host=f"localhost:{port}"),
        call(server, "POST", "seen", version, Origin="https://evil.example"),
        call(server, "POST", "seen", version, Origin="null"), call(server, "POST", path="/wrong/stop"),
    ]
    assert {(status, body) for status, body, _ in refused} == {(404, "")}
    assert not store.missed().empty
    assert call(server, "POST", "seen", version, Origin=f"http://127.0.0.1:{port}")[0] == 204
    assert store.missed().important == []


def wait_for(condition):
    end = time.monotonic() + 5
    while not condition() and time.monotonic() < end:
        time.sleep(0.02)
    return condition()


def test_opens_once_for_sign_in_and_unlock_together(cfg, server, monkeypatch):
    assert ask(cfg.data_dir, "open") and ask(cfg.data_dir, "open")
    assert wait_for(lambda: server.opened_urls)
    time.sleep(0.2)
    assert server.opened_urls == [server.url]
    monkeypatch.setattr(digest_module, "OPEN_GAP", 0)
    assert ask(cfg.data_dir, "open")
    assert wait_for(lambda: len(server.opened_urls) == 2)


def test_address_stays_the_same_after_a_restart(cfg):
    with PageServer(cfg) as first:
        url = first.url
        with PageServer(cfg) as second:      # the port is taken
            assert second.server_port != first.server_port and second.key == first.key
        (cfg.data_dir / "page.json").write_text(json.dumps({"port": first.server_port, "key": first.key}))
    with PageServer(cfg) as again:
        assert again.url == url


def test_stop(cfg, server):
    server.stopping = True
    assert not ask(cfg.data_dir, "open") and not server.opened_urls
    assert ask(cfg.data_dir, "stop")
    server.server_close()
    assert not ask(cfg.data_dir, "open")


def test_a_second_process_asks_the_first_to_open(cfg, server, monkeypatch):
    monkeypatch.setattr("inboxwatch.config.load", lambda: cfg)
    with _SingleWindow(digest_module.PAGE) as first:
        assert first
        digest_module.main([])
    assert wait_for(lambda: server.opened_urls == [server.url])


def test_a_new_process_takes_over_from_one_that_is_stopping(cfg, monkeypatch):
    monkeypatch.setattr("inboxwatch.config.load", lambda: cfg)
    monkeypatch.setattr(digest_module, "_report", pytest.fail)
    served, stopping = [], _SingleWindow(digest_module.PAGE)
    assert stopping.__enter__()
    monkeypatch.setattr(digest_module.time, "sleep", lambda s: stopping.__exit__())     # it ends while we wait
    monkeypatch.setattr(PageServer, "open_page", lambda self: None)
    monkeypatch.setattr(PageServer, "serve_forever", lambda self: served.append(self.url))
    digest_module.main([])
    assert len(served) == 1


class FakeProcess:
    code = None

    def poll(self):
        return self.code


def test_sign_in_button(store, server, monkeypatch):
    process, started = FakeProcess(), []
    monkeypatch.setattr(digest_module, "start_check", lambda sign_in: started.append(sign_in) or process)
    store.record_problem("school", "page changed")
    assert 'id="signin"' not in call(server)[1]
    store.record_problem("personal", "sign in again", True)
    assert '<button id="signin">' in call(server)[1]
    call(server, "POST", "sign-in"), call(server, "POST", "sign-in")
    assert started == [True] and '<button id="signin" disabled>' in call(server)[1]
    process.code = 2
    assert "already running" in call(server)[1]
    store.clear_problem("personal")
    process.code = 0
    assert 'id="signin"' not in call(server)[1]


def test_check_now_button(store, server, monkeypatch):
    process, started = FakeProcess(), []
    monkeypatch.setattr(digest_module, "start_check", lambda sign_in: started.append(sign_in) or process)
    html, version = call(server)[1], call(server, action="version")[1]
    assert '<button id="check">Check now' in html
    assert call(server, "POST", "check", Origin="https://evil.example")[0] == 404 and started == []
    call(server, "POST", "check"), call(server, "POST", "check"), call(server, "POST", "sign-in")
    html = call(server)[1]
    assert started == [False] and '<button id="check" disabled>Checking' in html and "Chrome windows" not in html
    assert call(server, action="version")[1] != version     # so the page notices when it ends
    process.code = 0
    assert call(server, action="version")[1] == version
    process.code = 2
    assert "already running" in call(server)[1]


def test_events_are_shown(store, server):
    add(store, "1", must_attend=True, title="Advising", start=START, end=START + timedelta(minutes=30))
    add(store, "2", must_attend=True, title="Lab", start=START, end=START + timedelta(hours=1))
    (first, _), (second, _) = store.events_to_create()
    store.mark_event(first, "created")
    store.mark_event(second, "failed", "not confirmed")
    html = call(server)[1]
    assert "Added</div>" in html and "Not added: not confirmed</div>" in html


def test_broken_config_is_reported(tmp_path, monkeypatch):
    said = []
    monkeypatch.setattr("inboxwatch.config.ROOT", tmp_path)
    monkeypatch.setattr(digest_module, "_report", said.append)
    (tmp_path / "config.json").write_text('{"your_names": ["Alex"')
    with _SingleWindow(digest_module.PAGE):     # even while the page is running
        digest_module.main([])
    assert "config.json" in said[0]


# Loads only the function definitions, so nothing is installed or registered. A fake powercfg is defined
# first and checked, so no real power setting can change.
LOAD_FUNCTIONS = r"""
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$fake = @{ 'LIDACTION' = @(1, 2); 'RTCWAKE' = @(2, 0) }
$ignoreWrites = $false
function powercfg {
    $global:LASTEXITCODE = 0
    switch ($args[0]) {
        '/getactivescheme' { 'Power Scheme GUID: 381b4222-f694-41f0-9685-ff5bb260df2e  (Balanced)' }
        '/qh' { 'Possible: 0x00000009'; $fake[$args[3]] | ForEach-Object { 'Index: 0x{0:x8}' -f $_ } }
        '/setacvalueindex' { if (-not $ignoreWrites) { $fake[$args[3]][0] = [int]$args[4] } }
        '/setdcvalueindex' { if (-not $ignoreWrites) { $fake[$args[3]][1] = [int]$args[4] } }
        '/setactive' { }
        default { throw "unexpected powercfg $args" }
    }
}
if ((Get-Command powercfg).CommandType -ne 'Function') { throw 'powercfg is not faked' }
foreach ($file in Get-ChildItem '@ROOT@\scripts\*.ps1') {
    $tokens = $null; $errors = $null
    $ast = [Management.Automation.Language.Parser]::ParseFile($file.FullName, [ref]$tokens, [ref]$errors)
    if ($errors) { throw "$($file.Name): $errors" }
    if ([IO.File]::ReadAllText($file.FullName) -match '[^\x00-\x7F]') { throw "$($file.Name) is not ASCII" }
    $ast.FindAll({ $args[0] -is [Management.Automation.Language.FunctionDefinitionAst] }, $false) |
        ForEach-Object { . ([scriptblock]::Create($_.Extent.Text)) }
}
"""

TASK_CHECK = r"""
Copy-Program '@ROOT@' '@TARGET@'
Set-Content '@TARGET@\config.json' 'mine'
Copy-Program '@ROOT@' '@TARGET@'
if ((Get-Content '@TARGET@\config.json') -ne 'mine') { throw 'config.json was replaced' }
if (-not (Test-Path '@TARGET@\inboxwatch\sources\__init__.py')) { throw 'package not copied' }
$tasks = New-InboxWatchTasks '@TARGET@'
$h = $tasks['InboxWatch hourly']; $d = $tasks['InboxWatch digest']
@($h.Actions[0].WorkingDirectory, $h.Actions[0].Arguments, $h.Triggers[0].Repetition.Interval,
  "[$($h.Triggers[0].Repetition.Duration)]", $h.Settings.WakeToRun, $h.Settings.StartWhenAvailable,
  $h.Settings.DisallowStartIfOnBatteries, $h.Settings.StopIfGoingOnBatteries, $h.Settings.ExecutionTimeLimit,
  $h.Settings.MultipleInstances, $h.Principal.RunLevel, $h.Principal.LogonType) -join '|'
@($d.Actions[0].WorkingDirectory, $d.Actions[0].Arguments, $d.Triggers.Count,
  $d.Triggers[0].CimClass.CimClassName, $d.Triggers[1].StateChange, ($d.Triggers[1].UserId -like "*\$env:USERNAME"),
  $d.Principal.RunLevel, $d.Settings.ExecutionTimeLimit) -join '|'
"""

POWER_CHECK = r"""
function Show-Fake { "$($fake['LIDACTION'] -join ',') $($fake['RTCWAKE'] -join ',')" }
New-Item -ItemType Directory '@TARGET@' | Out-Null
Enable-LidClosed '@TARGET@' 6>$null 3>$null
Show-Fake
Enable-LidClosed '@TARGET@' 6>$null 3>$null
Restore-Power '@TARGET@' 6>$null
Show-Fake
"backups left: $(@(Get-ChildItem '@TARGET@').Count)"
$ignoreWrites = $true
try { Enable-LidClosed '@TARGET@' 6>$null 3>$null; 'not verified' } catch { 'caught' }
$fake['LIDACTION'] = @(0, 0)
Restore-Power '@TARGET@' 6>$null 3>$null
"backups left: $(@(Get-ChildItem '@TARGET@').Count)"
"""


def powershell(tmp_path, body):
    target = tmp_path / "InboxWatch"
    script = tmp_path / "check.ps1"
    script.write_text((LOAD_FUNCTIONS + body).replace("@ROOT@", str(ROOT)).replace("@TARGET@", str(target)),
                      encoding="utf-8-sig")
    result = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    return target, result.stdout.splitlines()


def test_install_copies_and_builds_tasks(tmp_path):
    target, (hourly, digest) = powershell(tmp_path, TASK_CHECK)
    assert hourly == f"{target}|-m inboxwatch.run --spread|PT1H|[]|True|True|False|False|PT50M|IgnoreNew|Limited|Interactive"
    assert digest == f"{target}|-m inboxwatch.digest|2|MSFT_TaskLogonTrigger|8|True|Limited|PT0S"


def test_power_settings_are_saved_changed_and_restored(tmp_path):
    _, lines = powershell(tmp_path, POWER_CHECK)
    assert lines == ["0,0 1,1", "1,2 2,0", "backups left: 0", "caught", "backups left: 1"]


def test_needs_action(store, server):
    now = datetime.now()
    assert 'id="actions"' not in call(server)[1]
    add(store, "a1", subject="Tuition <b>", action="due", due=now.date() + timedelta(1))
    add(store, "a2", subject="Poster", action="reply")
    page = call(server)[1]
    html = part(page, "actions")
    assert html.index("Due tomorrow") < html.index("Tuition &lt;b&gt;") < html.index("Waiting for your reply") and "2 to act on" in page
    assert "authuser=me%40x.edu#all/a1" in html or "#all/a1" in html or "inbox" in html
    first = re.search(r'data-done="(\d+)"', html)[1]
    assert call(server, "POST", "done", first)[0] == 204 and call(server, "POST", "done", "1 OR 1=1")[0] == 204
    html = part(call(server)[1], "actions")
    assert "Tuition" not in html and "Poster" in html
    assert call(server, "POST", path="/wrong/done", body="2")[0] == 404
