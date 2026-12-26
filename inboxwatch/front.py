"""Bring a window to the front. Windows normally refuses this to a program running in the background."""
from __future__ import annotations

import ctypes
import time
from ctypes import wintypes

_user32 = ctypes.WinDLL("user32")
_VISIT = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
_user32.EnumWindows.argtypes = [_VISIT, wintypes.LPARAM]
_user32.GetForegroundWindow.restype = wintypes.HWND
_user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, *[ctypes.c_int] * 4, wintypes.UINT]
for _name in ("IsWindowVisible", "IsIconic", "SetForegroundWindow"):
    getattr(_user32, _name).argtypes = [wintypes.HWND]
_user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
_user32.GetWindowTextW.argtypes = _user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
MINIMIZE, RESTORE = 6, 9


def _text(read, window) -> str:
    buffer = ctypes.create_unicode_buffer(300)
    read(window, buffer, 300)
    return buffer.value


def find(title: str, kind: str = "Chrome_WidgetWin_1"):
    """Return the frontmost visible window of this kind whose title starts with `title`, or None."""
    found = []

    def visit(window, _):
        if (_user32.IsWindowVisible(window) and _text(_user32.GetWindowTextW, window).startswith(title)
                and _text(_user32.GetClassNameW, window) == kind):
            found.append(window)
        return not found
    _user32.EnumWindows(_VISIT(visit), 0)
    return found[0] if found else None


def _raise(window) -> bool:
    if _user32.IsIconic(window):
        _user32.ShowWindow(window, RESTORE)
    _user32.SetForegroundWindow(window)
    if _user32.GetForegroundWindow() != window:
        for order in (-1, -2):      # always on top, then normal again: puts it above the others
            _user32.SetWindowPos(window, order, 0, 0, 0, 0, 0x13)   # keep its size and place
        _user32.ShowWindow(window, MINIMIZE)    # a window being restored is allowed to take the focus
        _user32.ShowWindow(window, RESTORE)
        _user32.SetForegroundWindow(window)
        time.sleep(0.3)
    return _user32.GetForegroundWindow() == window


def bring(title: str, wait: float = 15.0) -> bool:
    """Wait for the window to appear and put it in front. Return whether it got there."""
    deadline = time.monotonic() + wait
    while not (window := find(title)):
        if time.monotonic() > deadline:
            return False
        time.sleep(0.2)
    _raise(window)
    time.sleep(1.5)     # just after an unlock, Windows may put the previous window back in front
    return _user32.GetForegroundWindow() == window or _raise(window)
