"""Shows the recap page in Chrome at every sign-in and unlock.

The first process serves the page to this computer only and keeps running. Later ones ask it to open the page.
"""
from __future__ import annotations

import ctypes
import hashlib
import http.client
import json
import secrets
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import front, limits
from .page import TITLE, render
from .store import Digest, Store

ROOT = Path(__file__).resolve().parent.parent
RECENT = timedelta(hours=24)    # mail this new stays on the page after it is marked as seen
PAGE, REPORT = "Local\\InboxWatchDigest", "Local\\InboxWatchReport"
OPEN_GAP = 20                   # seconds; signing in to Windows can count as an unlock too


def start_check(sign_in: bool) -> subprocess.Popen:
    """Run a check. With `sign_in`, first open Chrome to sign in and wait until it is closed."""
    return subprocess.Popen([sys.executable, "-m", "inboxwatch.run", *["--sign-in"] * sign_in], cwd=ROOT,
                            creationflags=subprocess.CREATE_NO_WINDOW)


def open_in_chrome(url: str) -> None:
    from .browser import _find_chrome
    subprocess.Popen([str(_find_chrome()), url])    # the owner's everyday Chrome
    time.sleep(1)   # let the new tab replace an older one
    front.bring(TITLE)


class PageServer(ThreadingHTTPServer):
    """Only programs that can read page.json know the address, so no website or other user can load the page."""
    daemon_threads = True
    allow_reuse_address = False     # on Windows, reuse would let another program share the port

    def __init__(self, cfg, open_url=open_in_chrome):
        self.cfg, self.open_url = cfg, open_url
        self.lock, self.opened = threading.Lock(), None
        self.check, self.with_sign_in = None, False     # the last check started from the page
        self.shown: dict[str, Digest] = {}
        self.stopping = False
        file = cfg.data_dir / "page.json"
        try:
            saved = json.loads(file.read_text("utf-8"))
            port, self.key = int(saved["port"]), str(saved["key"])
        except (OSError, ValueError, KeyError, TypeError):
            port, self.key = 0, secrets.token_urlsafe(24)
        try:
            super().__init__(("127.0.0.1", port), _Handler)
        except (OSError, OverflowError):    # something else has the port now
            super().__init__(("127.0.0.1", 0), _Handler)
        file.write_text(json.dumps({"port": self.server_port, "key": self.key}), "utf-8")

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_port}/{self.key}/"

    def open_page(self) -> None:
        with self.lock:
            if self.opened is not None and time.monotonic() - self.opened < OPEN_GAP:
                return
            self.opened = time.monotonic()
        self.open_url(self.url)

    def begin_check(self, sign_in: bool) -> None:
        with self.lock:
            if not self.checking():
                self.check, self.with_sign_in = start_check(sign_in), sign_in

    def checking(self) -> bool:
        return self.check is not None and self.check.poll() is None

    def note(self) -> str:
        if self.check is None:
            return ""
        waiting = "Sign in in the Chrome windows that opened, then close them. A check runs right after."
        return {None: waiting if self.with_sign_in else "",
                0: "", 2: "A check was already running. Try again in a few minutes."}.get(
                    self.check.poll(), "The check stopped early. It will try again within the hour.")

    def page(self) -> tuple[str, str, str]:
        """Return (html, version, nonce). The version changes when something on the page would."""
        now = datetime.now()
        with Store(self.cfg.db) as store:
            digest = store.missed()     # first, so anything newer in the recap stays unacknowledged
            recap = store.recap(now - RECENT, now.date())
        checking = self.checking()
        note, claude = self.note(), limits.read(self.cfg.data_dir / "claude-limits.json", now)
        version = hashlib.sha256(repr((digest, recap, note, checking, [(c.name, c.used, c.resets) for c in claude], now.date())).encode()).hexdigest()[:16]
        with self.lock:
            self.shown[version] = digest
            while len(self.shown) > 50:
                del self.shown[next(iter(self.shown))]
        nonce = secrets.token_urlsafe(16)
        html = render(self.cfg.accounts, self.cfg.chat_apps, digest, recap, now, version=version, shown=version,
                      nonce=nonce, note=note, checking=checking, claude=claude, github=self.cfg.github)
        return html, version, nonce

    def acknowledge(self, shown: str) -> None:
        with self.lock:
            digest = self.shown.get(shown)
        if digest:      # unknown after a restart: the page reloads and can be marked again
            with Store(self.cfg.db) as store:
                store.acknowledge(digest)

    def finish(self, action_id: str) -> None:
        if action_id.isdecimal():
            with Store(self.cfg.db) as store:
                store.finish_action(int(action_id))

    def handle_error(self, request, client_address):
        pass    # there is no console to print to


class _Handler(BaseHTTPRequestHandler):
    timeout = 30

    def log_message(self, *_):
        pass    # there is no console, and the address is private

    def _reply(self, status: int, body: str = "", kind: str = "text/plain", nonce: str = "") -> None:
        data = body.encode()
        self.send_response(status)
        for name, value in {
            "Content-Type": f"{kind}; charset=utf-8", "Content-Length": str(len(data)), "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY",
            "Content-Security-Policy": f"default-src 'none'; style-src 'nonce-{nonce}'; script-src 'nonce-{nonce}'; "
                                       "connect-src 'self'; img-src data:; base-uri 'none'; form-action 'none'; "
                                       "frame-ancestors 'none'"}.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)

    def _action(self) -> str | None:
        """The part after the secret key, or None if the request may not be answered."""
        here = f"127.0.0.1:{self.server.server_port}"
        key, _, action = self.path.lstrip("/").partition("/")
        if (self.headers.get("Host") != here or self.headers.get("Origin", f"http://{here}") != f"http://{here}"
                or not secrets.compare_digest(key.encode(), self.server.key.encode())):
            return None
        return action

    def do_GET(self):
        action = self._action()
        if action not in ("", "version"):
            return self._reply(404)
        html, version, nonce = self.server.page()
        self._reply(200, version) if action else self._reply(200, html, "text/html", nonce)

    def do_POST(self):
        action = self._action()
        body = self.rfile.read(min(int(self.headers.get("Content-Length") or 0), 100)).decode("ascii", "replace")
        if action == "seen":
            self.server.acknowledge(body)
        elif action == "done":
            self.server.finish(body)
        elif action in ("check", "sign-in"):
            self.server.begin_check(sign_in=action == "sign-in")
        elif action == "open" and not self.server.stopping:     # refused, the caller takes over
            threading.Thread(target=self.server.open_page, daemon=True).start()     # takes a few seconds
        elif action == "stop":
            self.server.stopping = True
            threading.Thread(target=self.server.shutdown, daemon=True).start()
        else:
            return self._reply(404)
        self._reply(204)


class _SingleWindow:
    """A named mutex: Windows frees it when the process ends, however it ends."""
    def __init__(self, name: str):
        self._name = name

    def __enter__(self) -> bool:
        self._kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self._kernel.CreateMutexW.restype = ctypes.c_void_p
        self._handle = self._kernel.CreateMutexW(None, False, self._name)
        return ctypes.get_last_error() != 183   # ERROR_ALREADY_EXISTS

    def __exit__(self, *_) -> None:
        self._kernel.CloseHandle(ctypes.c_void_p(self._handle))


def _report(text: str) -> None:
    ctypes.windll.user32.MessageBoxW(None, text, "InboxWatch", 0x10030)   # warning, in front


def ask(data_dir: Path, action: str) -> bool:
    """Send "open" or "stop" to the process that serves the page. Return whether it answered."""
    try:
        saved = json.loads((data_dir / "page.json").read_text("utf-8"))
        connection = http.client.HTTPConnection("127.0.0.1", int(saved["port"]), timeout=5)
        try:
            connection.request("POST", f"/{saved['key']}/{action}", b"")
            if connection.getresponse().status == 204:
                return True
        finally:
            connection.close()
    except (OSError, ValueError, KeyError, http.client.HTTPException):
        pass
    return False


def main(argv=None) -> None:
    from .config import load
    if "--stop" in (sys.argv[1:] if argv is None else argv):     # before an update or removal
        ask(load().data_dir, "stop")
        return
    try:
        cfg = load()
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        with _SingleWindow(REPORT) as only_one:     # not PAGE: the page may still be running from before
            if only_one:
                _report(f"InboxWatch is not running because config.json could not be read:\n\n{error!r}")
        return
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    for _ in range(10):     # the other process may be just starting, or just stopping: then take its place
        with _SingleWindow(PAGE) as only_one:
            if only_one:
                with PageServer(cfg) as server:
                    threading.Thread(target=server.open_page, daemon=True).start()
                    server.serve_forever()
                return
            if ask(cfg.data_dir, "open"):
                return
        time.sleep(1)
    _report("The InboxWatch recap page is not answering. Sign out of Windows and in again to restart it.")


if __name__ == "__main__":
    main()
