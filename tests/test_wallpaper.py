import struct
from datetime import datetime

import pytest

from inboxwatch import wallpaper
from inboxwatch.config import Account, Config
from inboxwatch.models import Message, SourceError, Triage
from inboxwatch.store import Store


@pytest.fixture
def desktop(monkeypatch, tmp_path):
    """Stands in for Windows, so the tests never change the real wallpaper."""
    shown = [str(tmp_path / "mine.jpg")]
    (tmp_path / "mine.jpg").write_bytes(b"my picture")
    monkeypatch.setattr(wallpaper, "current_path", lambda: shown[-1])
    monkeypatch.setattr(wallpaper, "show", lambda p: shown.append(str(p)))
    monkeypatch.setattr(wallpaper, "_screen", lambda: (2304, 1536, 1.5))
    return shown


def test_draw_show_and_put_back(desktop, tmp_path):
    cfg = Config(tmp_path / "data", ("Alex",), (Account("school"),), Account("school"), False, "m", False, 2, wallpaper=True)
    with Store(cfg.db) as store:
        m = Message("school", "1", "Kim <k@x.edu>", "Draft <b>", "b", datetime.now(), "https://mail.google.com/mail/u/0/#inbox/1")
        store.add_messages([m])
        store.save_triage(m, Triage("personal", True, False, "s", action="reply"))
        wallpaper.update(cfg, store)
        wallpaper.update(cfg, store)
        assert store.missed().message_keys      # drawing it does not count as having seen anything
    picture = cfg.data_dir / "wallpaper.png"
    assert desktop[1:] == [str(picture)] * 2
    assert struct.unpack(">II", picture.read_bytes()[16:24]) == (2304, 1536)
    assert wallpaper.restore(cfg.data_dir) and not wallpaper.restore(cfg.data_dir)
    assert open(desktop[-1], "rb").read() == b"my picture"
    assert not picture.exists()


def test_picture_has_nothing_to_press(monkeypatch, desktop, tmp_path):
    cfg = Config(tmp_path / "data", ("Alex",), (Account("school"),), Account("school"), False, "m", False, 2)
    drawn = []
    monkeypatch.setattr(wallpaper, "draw", lambda html, *a, **k: drawn.append(html))
    with Store(cfg.db) as store:
        store.record_problem("school", "Sign in again", needs_sign_in=True)
        wallpaper.update(cfg, store)
    assert "<button" not in drawn[0] and "<script" not in drawn[0]
    assert "Sign in again" in drawn[0] and "Updated " in drawn[0]


def test_failed_drawing_keeps_the_old_one(monkeypatch, desktop, tmp_path):
    def broken():
        raise wallpaper.PlaywrightError("no Chrome")
    monkeypatch.setattr(wallpaper, "sync_playwright", broken)
    (tmp_path / "wallpaper.png").write_bytes(b"old")
    with pytest.raises(SourceError):
        wallpaper.draw("x", tmp_path / "wallpaper.png", 100, 100, 1, False)
    assert (tmp_path / "wallpaper.png").read_bytes() == b"old"


@pytest.mark.parametrize("text, shown", [
    ("Enter the code 123456 or set up", "Enter the code (hidden) or set up"), ("G-482913 is your code", "(hidden) is your code"),
    ("Your PIN: 12 34 56.", "Your PIN: (hidden)."), ("Room 204 at 3:30, call 555-0100", "Room 204 at 3:30, call 555-0100")])
def test_sign_in_codes_are_hidden(text, shown):
    assert wallpaper._hide(text) == shown
