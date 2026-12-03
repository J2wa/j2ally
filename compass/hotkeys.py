"""Optional Windows global hotkeys (Win32 RegisterHotKey) for Ghostly-style stealth control.

Uses documented user32.dll RegisterHotKey / UnregisterHotKey and Qt's QAbstractNativeEventFilter
so core interview hotkeys (Ctrl+B hide/show, Ctrl+H screenshot, Ctrl+Alt+Arrows window move,
Ctrl+Alt+M click-through) work even while another meeting or browser window has focus.
No-op on non-Windows platforms.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import sys
from typing import Callable

from PySide6.QtCore import QAbstractNativeEventFilter

WM_HOTKEY = 0x0312
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_NOREPEAT = 0x4000

_VK_MAP: dict[str, int] = {
    "RETURN": 0x0D,
    "ENTER": 0x0D,
    "BACKSPACE": 0x08,
    "UP": 0x26,
    "DOWN": 0x28,
    "LEFT": 0x25,
    "RIGHT": 0x27,
    "SPACE": 0x20,
    "ESC": 0x1B,
    "ESCAPE": 0x1B,
}
for _ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789":
    _VK_MAP[_ch] = ord(_ch)


def parse_win32_hotkey(sequence: str) -> tuple[int, int] | None:
    """Parse a Qt key sequence string (e.g. 'Ctrl+B', 'Ctrl+Alt+Up') into (modifiers, vk)."""
    if not sequence or not sequence.strip():
        return None
    parts = [p.strip().upper() for p in sequence.split("+") if p.strip()]
    if not parts:
        return None
    mods = MOD_NOREPEAT
    key = None
    for part in parts:
        if part in ("CTRL", "CONTROL"):
            mods |= MOD_CONTROL
        elif part == "ALT":
            mods |= MOD_ALT
        elif part == "SHIFT":
            mods |= MOD_SHIFT
        else:
            key = _VK_MAP.get(part)
            if key is None:
                return None
    if key is None:
        return None
    return mods, key


class _MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("message", wintypes.UINT),
        ("wParam", wintypes.WPARAM),
        ("lParam", wintypes.LPARAM),
        ("time", wintypes.DWORD),
        ("pt", wintypes.POINT),
    ]


class GlobalHotkeyManager(QAbstractNativeEventFilter):
    """Registers and dispatches Win32 global hotkeys cleanly; safe no-op off Windows."""

    def __init__(self, app):
        super().__init__()
        self.app = app
        self._callbacks: dict[int, Callable[[], None]] = {}
        self._next_id = 0xA110
        self._installed = False
        self._user32 = None
        if sys.platform == "win32":
            try:
                user32 = ctypes.WinDLL("user32", use_last_error=True)
                user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
                user32.RegisterHotKey.restype = wintypes.BOOL
                user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
                user32.UnregisterHotKey.restype = wintypes.BOOL
                self._user32 = user32
            except Exception:
                self._user32 = None

    def register(self, bindings: dict[str, Callable[[], None]]) -> int:
        """Replace all currently registered global hotkeys. Returns count registered."""
        self.unregister_all()
        if self._user32 is None:
            return 0
        if not self._installed:
            self.app.installNativeEventFilter(self)
            self._installed = True
        count = 0
        for sequence, callback in bindings.items():
            parsed = parse_win32_hotkey(sequence)
            if parsed is None:
                continue
            mods, vk = parsed
            hotkey_id = self._next_id
            self._next_id += 1
            if self._user32.RegisterHotKey(None, hotkey_id, mods, vk):
                self._callbacks[hotkey_id] = callback
                count += 1
        return count

    def unregister_all(self):
        if self._user32 is not None:
            for hotkey_id in list(self._callbacks):
                try:
                    self._user32.UnregisterHotKey(None, hotkey_id)
                except Exception:
                    pass
        self._callbacks.clear()
        if self._installed:
            try:
                self.app.removeNativeEventFilter(self)
            except Exception:
                pass
            self._installed = False

    def nativeEventFilter(self, event_type, message):
        if sys.platform != "win32" or not self._callbacks:
            return False, 0
        try:
            etype = bytes(event_type) if not isinstance(event_type, (bytes, str)) else event_type
            if etype not in (b"windows_generic_MSG", b"windows_dispatcher_MSG", "windows_generic_MSG", "windows_dispatcher_MSG"):
                return False, 0
            msg = ctypes.cast(int(message), ctypes.POINTER(_MSG)).contents
            if msg.message == WM_HOTKEY:
                cb = self._callbacks.get(int(msg.wParam))
                if cb is not None:
                    cb()
                    return True, 0
        except Exception:
            pass
        return False, 0
