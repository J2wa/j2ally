"""Small, explicit Windows integration boundary (capture affinity and DPAPI)."""
import base64
import ctypes
from ctypes import wintypes
import sys


WDA_NONE = 0x00000000
WDA_MONITOR = 0x00000001
WDA_EXCLUDEFROMCAPTURE = 0x00000011

GWL_EXSTYLE = -20
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_APPWINDOW = 0x00040000
SWP_NOMOVE = 0x0002
SWP_NOSIZE = 0x0001
SWP_NOZORDER = 0x0004
SWP_FRAMECHANGED = 0x0020


def set_capture_protection(window_id: int, enabled: bool) -> tuple[bool, str]:
    if sys.platform != "win32":
        return False, "Capture protection is available on Windows only."
    build = sys.getwindowsversion().build
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
    user32.SetWindowDisplayAffinity.restype = wintypes.BOOL
    user32.GetWindowDisplayAffinity.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowDisplayAffinity.restype = wintypes.BOOL
    if not enabled:
        if not user32.SetWindowDisplayAffinity(window_id, WDA_NONE):
            return False, f"Windows could not disable capture protection (error {ctypes.get_last_error()})."
        actual = wintypes.DWORD()
        if not user32.GetWindowDisplayAffinity(window_id, ctypes.byref(actual)) or actual.value != WDA_NONE:
            return False, "Windows could not verify capture protection."
        return True, "Capture protection is off"
    # Try strongest WDA_EXCLUDEFROMCAPTURE (Win10 2004+) first, then fall back to WDA_MONITOR.
    targets = [(WDA_EXCLUDEFROMCAPTURE, "Capture exclusion active (WDA_EXCLUDEFROMCAPTURE) · verify in your meeting app")]
    if build < 19041:
        targets = [(WDA_MONITOR, "Standard capture exclusion active (WDA_MONITOR · update to Win10 2004+ for full exclusion)")]
    else:
        targets.append((WDA_MONITOR, "Standard capture exclusion active (WDA_MONITOR fallback) · verify in your meeting app"))
    last_error = 0
    for target, label_text in targets:
        if user32.SetWindowDisplayAffinity(window_id, target):
            actual = wintypes.DWORD()
            if user32.GetWindowDisplayAffinity(window_id, ctypes.byref(actual)) and actual.value == target:
                return True, label_text
        last_error = ctypes.get_last_error()
    if build < 19041:
        return False, "Capture exclusion requires Windows 10 version 2004 or Windows 11."
    return False, f"Windows could not set capture protection (error {last_error})."


def _set_ex_style_bits(window_id: int, add_bits: int = 0, remove_bits: int = 0) -> bool:
    if sys.platform != "win32":
        return False
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    get_long = getattr(user32, "GetWindowLongPtrW", user32.GetWindowLongW)
    set_long = getattr(user32, "SetWindowLongPtrW", user32.SetWindowLongW)
    get_long.argtypes = [wintypes.HWND, ctypes.c_int]
    get_long.restype = ctypes.c_ssize_t
    set_long.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
    set_long.restype = ctypes.c_ssize_t
    current = int(get_long(window_id, GWL_EXSTYLE))
    updated = (current | add_bits) & ~remove_bits
    set_long(window_id, GWL_EXSTYLE, updated)
    user32.SetWindowPos.argtypes = [
        wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
        ctypes.c_int, ctypes.c_int, wintypes.UINT,
    ]
    user32.SetWindowPos.restype = wintypes.BOOL
    user32.SetWindowPos(window_id, 0, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_FRAMECHANGED)
    return True


def set_click_through(window_id: int, enabled: bool) -> tuple[bool, str]:
    """Enable or disable mouse click-through (Ghost mode) on Windows."""
    if sys.platform != "win32":
        return False, "Click-through Ghost mode uses Windows extended styles on Windows."
    try:
        if enabled:
            _set_ex_style_bits(window_id, add_bits=WS_EX_LAYERED | WS_EX_TRANSPARENT)
            return True, "Ghost click-through ON · press Ctrl+Alt+M or Ctrl+B to interact"
        _set_ex_style_bits(window_id, remove_bits=WS_EX_TRANSPARENT)
        return True, "Interactive mode"
    except Exception:
        return False, "Could not update click-through mode."


def set_taskbar_hidden(window_id: int, hidden: bool) -> bool:
    """Hide or show the floating overlay window in the Windows taskbar and Alt-Tab switcher."""
    if sys.platform != "win32":
        return False
    try:
        if hidden:
            return _set_ex_style_bits(window_id, add_bits=WS_EX_TOOLWINDOW, remove_bits=WS_EX_APPWINDOW)
        return _set_ex_style_bits(window_id, add_bits=WS_EX_APPWINDOW, remove_bits=WS_EX_TOOLWINDOW)
    except Exception:
        return False


class _Blob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]


def _dpapi(data: bytes, encrypt: bool) -> bytes:
    if sys.platform != "win32":
        raise RuntimeError("Remembering API keys requires Windows DPAPI.")
    buffer = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    source = _Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    output = _Blob()
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    function = crypt32.CryptProtectData if encrypt else crypt32.CryptUnprotectData
    function.argtypes = [ctypes.POINTER(_Blob), ctypes.c_void_p, ctypes.POINTER(_Blob),
                         ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_Blob)]
    function.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    if not function(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(output)):
        raise RuntimeError("Windows could not encrypt or unlock the saved API keys.")
    try:
        return ctypes.string_at(output.pbData, output.cbData)
    finally:
        kernel32.LocalFree(output.pbData)


def encrypt_keys(text: str) -> str:
    return base64.b64encode(_dpapi(text.encode("utf-8"), True)).decode("ascii")


def decrypt_keys(text: str) -> str:
    return _dpapi(base64.b64decode(text, validate=True), False).decode("utf-8")
