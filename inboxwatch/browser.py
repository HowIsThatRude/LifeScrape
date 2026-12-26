"""Chrome with the dedicated profile, plus the page helpers the source readers share."""
from __future__ import annotations

import os
import re
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright

from .models import NeedsSignIn, SourceError

PAGE_TIMEOUT = 45.0    # seconds for a page to become recognisable
SIGN_IN_GRACE = 10.0   # single sign-on may pass through a login page and come straight back

_SIGN_IN_PATH = re.compile(
    r"/(login|signin|servicelogin|checkpoint|challenge|authwall|consent|captcha|sorry)\b", re.I)
_SIGN_IN_ELEMENT = """() => [...document.querySelectorAll(
    'input[type=password], iframe[src*=captcha], iframe[src*="challenges.cloudflare.com"]'
  )].some(e => e.checkVisibility({visibilityProperty: true}) && e.getBoundingClientRect().height > 1)"""


def _find_chrome() -> Path:
    for variable in ("ProgramFiles", "ProgramFiles(x86)", "LocalAppData"):
        if folder := os.environ.get(variable):
            path = Path(folder, "Google", "Chrome", "Application", "chrome.exe")
            if path.is_file():
                return path
    raise SourceError("Google Chrome is not installed.")


def _check_profile(profile_dir) -> Path:
    """Refuse the owner's everyday profile, and one that a running Chrome holds."""
    profile = Path(profile_dir).resolve()
    everyday = Path(os.environ.get("LocalAppData", ""), "Google", "Chrome", "User Data").resolve()
    if profile == everyday or everyday in profile.parents:
        raise SourceError("InboxWatch needs its own Chrome profile, not your everyday one.")
    try:
        open(profile / "lockfile", "rb").close()  # Chrome holds this open exclusively while running
    except FileNotFoundError:
        pass
    except PermissionError:
        raise SourceError("The InboxWatch Chrome window is still open. Close it and try again.") from None
    return profile


def _profile_flag(chrome_profile):
    return [f"--profile-directory={chrome_profile}"] if chrome_profile else []


@contextmanager
def open_context(profile_dir, headless=True, chrome_profile="", service_workers="allow"):
    """Yield a Playwright BrowserContext on the dedicated profile; Chrome is closed on exit.

    `chrome_profile` is the folder inside it to use; without one, Chrome picks the last used.
    """
    profile = _check_profile(profile_dir)
    _find_chrome()
    with sync_playwright() as playwright:
        try:
            context = playwright.chromium.launch_persistent_context(
                str(profile), channel="chrome", headless=headless,
                chromium_sandbox=True,  # Playwright turns the sandbox off by default; mail is untrusted
                accept_downloads=False, viewport={"width": 1400, "height": 1400},
                args=_profile_flag(chrome_profile), service_workers=service_workers)
        except PlaywrightError as error:
            raise SourceError("Chrome could not start with the InboxWatch profile. "
                              "Close any Chrome window using it and try again.") from error
        try:
            yield context
        finally:
            try:
                context.close()
            except PlaywrightError:
                pass  # Chrome already went away


def sign_in(profile_dir, windows):
    """Open ordinary Chrome on the dedicated profile and wait until the owner closes every window.

    `windows` is a list of (chrome_profile, urls).
    """
    profile = _check_profile(profile_dir)
    profile.mkdir(parents=True, exist_ok=True)
    started = []
    for chrome_profile, urls in windows:
        if started:
            time.sleep(2)   # let the first Chrome take the profile, so the next joins it
        started.append(subprocess.Popen([
            str(_find_chrome()), f"--user-data-dir={profile}", "--no-first-run",
            "--disable-background-mode",  # otherwise Chrome may outlive its last window
            *_profile_flag(chrome_profile), *urls]))
    for process in started:
        process.wait()


def _needs_sign_in(host):
    return NeedsSignIn(f"{host} is asking you to sign in or confirm something. "
                       "Run the InboxWatch sign-in and finish it there.")


def check_address(page, host):
    """Raise NeedsSignIn if the page's address is elsewhere, or is a sign-in or verification page."""
    url = urlsplit(page.url)
    if url.hostname != host or _SIGN_IN_PATH.search(url.path):
        raise _needs_sign_in(host)


def check_signed_in(page, host):
    """Like check_address, and also raise if the page shows a password box or a CAPTCHA."""
    check_address(page, host)
    if page.evaluate(_SIGN_IN_ELEMENT):
        raise _needs_sign_in(host)


@contextmanager
def browser_errors():
    """Turn browser failures into SourceError."""
    try:
        yield
    except PlaywrightError as error:
        raise SourceError("The page could not be loaded. Check the internet connection.") from error


@contextmanager
def open_page(context, url):
    """Yield a new tab at `url`. Browser failures become SourceError; the tab is always closed."""
    with browser_errors():
        page = context.new_page()
        try:
            page.goto(url, wait_until="domcontentloaded")
            yield page
        finally:
            page.close()


def wait_for(page, probe, host):
    """Poll the JavaScript `probe` until it returns something truthy, and return that.

    Raises NeedsSignIn if a sign-in page stays up, SourceError if the page is never recognised.
    """
    start = time.monotonic()
    sign_in_since = None
    while True:
        try:
            check_signed_in(page, host)
            sign_in_since = None
            if found := page.evaluate(probe):
                return found
        except NeedsSignIn:
            sign_in_since = sign_in_since or time.monotonic()
            if time.monotonic() - sign_in_since >= SIGN_IN_GRACE:
                raise
        except PlaywrightError:
            pass  # the page navigated while we looked
        if sign_in_since is None and time.monotonic() - start >= PAGE_TIMEOUT:
            raise SourceError(f"{host} loaded, but its layout was not recognised.")
        page.wait_for_timeout(250)
