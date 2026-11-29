"""本ツールの画面のウィンドウの、タスクバーのアイコンを点滅させます（v1.8.6。依頼 2026-11-29（8））。

ブラウザーの画面からは、タスクバーを点滅させられません。本ツールは同じ PC で動いているため、
タイトルに「 - FinFeT」を含むウィンドウ（本ツールのタブが表示されているブラウザーのウィンドウ）を探し、
Windows の FlashWindowEx で点滅させます。点滅は、そのウィンドウが前面になると止まります。

前面にあるウィンドウは点滅させません。Windows 以外では何もしません。追加の依存はありません（ctypes）。
"""

from __future__ import annotations

import logging
import re
import sys

log = logging.getLogger(__name__)

#: 本ツールの画面のタイトル（main.js の「<ページ名> - FinFeT」）。ブラウザーは後ろに「 - <ブラウザー名>」を付けます
TITLE_RE = re.compile(r"(?:^| - )FinFeT(?: - |$)")

FLASHW_TRAY = 0x2
FLASHW_TIMERNOFG = 0xC


def flash_windows() -> int:
    """本ツールの画面のウィンドウ（前面のものを除く）を点滅させ、その数を返します。"""
    if sys.platform != "win32":
        return 0
    try:
        return _flash()
    except Exception as exc:  # noqa: BLE001
        log.warning("タスクバーのアイコンを点滅させられません（%s）", type(exc).__name__)
        return 0


def find_titles(titles: list[tuple[int, str]], foreground: int) -> list[int]:
    """(ウィンドウ, タイトル) の一覧から、点滅させるウィンドウを選びます（テストのために分けています）。"""
    return [hwnd for hwnd, title in titles if hwnd != foreground and TITLE_RE.search(title)]


def _flash() -> int:
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)

    class FLASHWINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.UINT), ("hwnd", wintypes.HWND), ("dwFlags", wintypes.DWORD),
                    ("uCount", wintypes.UINT), ("dwTimeout", wintypes.DWORD)]

    enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = [enum_proc, wintypes.LPARAM]
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.FlashWindowEx.argtypes = [ctypes.POINTER(FLASHWINFO)]

    titles: list[tuple[int, str]] = []

    def each(hwnd, _lparam):
        if user32.IsWindowVisible(hwnd):
            n = user32.GetWindowTextLengthW(hwnd)
            if n:
                buf = ctypes.create_unicode_buffer(n + 1)
                user32.GetWindowTextW(hwnd, buf, n + 1)
                titles.append((hwnd, buf.value))
        return True

    user32.EnumWindows(enum_proc(each), 0)
    targets = find_titles(titles, user32.GetForegroundWindow() or 0)
    for hwnd in targets:
        info = FLASHWINFO(ctypes.sizeof(FLASHWINFO), hwnd, FLASHW_TRAY | FLASHW_TIMERNOFG, 0, 0)
        user32.FlashWindowEx(ctypes.byref(info))
    return len(targets)
