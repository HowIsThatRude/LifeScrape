"""Draw the recap page as a picture and make it the desktop wallpaper. The lock screen is left alone.

    python -m inboxwatch.wallpaper            draw it now
    python -m inboxwatch.wallpaper --restore  put the earlier picture back
"""
from __future__ import annotations

import ctypes
import json
import os
import re
import shutil
import sys
import winreg
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright

from . import limits
from .digest import RECENT
from .models import SourceError
from .page import render
from .store import Store

# Sign-in codes must not be readable on a desktop: "Enter the code 123456", "G-482913 is your code"
CODE = re.compile(r"(?i)(\b(?:code|pin|passcode|otp)\b[^\d\n]{0,30})\d[\d -]{2,8}\d\b|\b(?:[A-Z]-)?\d[\d -]{2,8}\d(?=[^\d\n]{0,30}\b(?:code|pin|passcode|otp)\b)")
GET, SET, SAVE_AND_TELL = 0x73, 0x14, 3      # SystemParametersInfo: read, change, and make it last


def update(cfg, store: Store, now: datetime | None = None) -> None:
    now = now or datetime.now()
    recap = store.recap(now - RECENT, now.date())
    recap = replace(recap, mail=[replace(m, subject=_hide(m.subject), summary=_hide(m.summary)) for m in recap.mail],
                    chats=[replace(c, preview=_hide(c.preview)) for c in recap.chats],
                    actions=[replace(a, subject=_hide(a.subject)) for a in recap.actions])
    html = render(cfg.accounts, cfg.chat_apps, store.missed(), recap, now, version="", shown="",
                  nonce="", claude=limits.read(cfg.data_dir / "claude-limits.json", now), github=cfg.github, picture=True)
    picture = cfg.data_dir / "wallpaper.png"
    draw(html, picture, *_screen(), dark=_dark())
    keep_current(cfg.data_dir, picture)
    show(picture)


def _hide(text: str) -> str:
    return CODE.sub(lambda m: (m[1] or "") + "(hidden)", text)


def draw(html: str, picture: Path, width: int, height: int, scale: float, dark: bool) -> None:
    """A Chrome of its own, without any of the signed-in profiles, scripts or network."""
    new = picture.with_name("wallpaper.new.png")
    try:
        with sync_playwright() as playwright:
            chrome = playwright.chromium.launch(channel="chrome", chromium_sandbox=True)
            try:
                page = chrome.new_page(viewport={"width": round(width / scale), "height": round(height / scale)}, offline=True,
                                       device_scale_factor=scale, color_scheme="dark" if dark else "light", java_script_enabled=False)
                page.set_content(html)
                page.screenshot(path=str(new))
            finally:
                chrome.close()
    except PlaywrightError as error:
        raise SourceError("The wallpaper picture could not be drawn.") from error
    os.replace(new, picture)


def keep_current(data_dir: Path, ours: Path) -> None:
    """Once, before the first change, copy the owner's picture: Windows may delete its own copy."""
    note, current = data_dir / "wallpaper-before.json", current_path()
    if note.exists() or current and Path(current) == ours:
        return
    copy = ""
    if current and Path(current).is_file():
        copy = str(data_dir / f"wallpaper-before{Path(current).suffix}")
        shutil.copyfile(current, copy)
    note.write_text(json.dumps({"path": current, "copy": copy}), "utf-8")


def restore(data_dir: Path) -> bool:
    note = data_dir / "wallpaper-before.json"
    if not note.exists():
        return False
    saved = json.loads(note.read_text("utf-8"))
    show(Path(saved["copy"]) if saved["copy"] else "")
    (data_dir / "wallpaper.png").unlink(missing_ok=True)
    note.unlink()       # the copy stays, because it is the wallpaper now
    return True


def current_path() -> str:
    text = ctypes.create_unicode_buffer(1024)
    ctypes.windll.user32.SystemParametersInfoW(GET, len(text), text, 0)
    return text.value


def show(picture: Path | str) -> None:
    if not ctypes.windll.user32.SystemParametersInfoW(SET, 0, ctypes.c_wchar_p(str(picture)), SAVE_AND_TELL):
        raise SourceError("Windows did not accept the wallpaper picture.")


def _screen() -> tuple[int, int, float]:
    """Width and height in real pixels, and the scaling chosen in Windows' display settings."""
    user, gdi = ctypes.WinDLL("user32"), ctypes.WinDLL("gdi32")
    user.GetDC.restype = ctypes.c_void_p
    screen = ctypes.c_void_p(user.GetDC(None))
    try:
        width, height = (gdi.GetDeviceCaps(screen, i) for i in (118, 117))
    finally:
        user.ReleaseDC(None, screen)
    return width, height, ctypes.WinDLL("shcore").GetScaleFactorForDevice(0) / 100


def _dark() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as key:
            return winreg.QueryValueEx(key, "AppsUseLightTheme")[0] == 0
    except OSError:
        return False


def main() -> None:
    from .config import load
    cfg = load()
    if "--restore" in sys.argv[1:]:
        restore(cfg.data_dir)
        return
    with Store(cfg.db) as store:
        update(cfg, store)


if __name__ == "__main__":
    main()
