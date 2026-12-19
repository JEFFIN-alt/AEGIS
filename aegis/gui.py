"""AEGIS GUI observation and bounded Win32 actions (Windows-first).

Observation is read-only. Action helpers are bounded and must only be called
through Guardian Policy risk='external' with explicit strict approved=True.
Non-Windows returns available=False / raises GuiActionError.
"""
from __future__ import annotations

import sys
from dataclasses import asdict, dataclass
from typing import Any

MAX_WINDOWS = 20
MAX_TITLE_CHARS = 200
MAX_CLASS_CHARS = 100
MAX_TYPE_TEXT_CHARS = 200

ALLOWED_KEYS: dict[str, int] = {
    "enter": 0x0D,
    "tab": 0x09,
    "escape": 0x1B,
    "backspace": 0x08,
    "delete": 0x2E,
    "up": 0x26,
    "down": 0x28,
    "left": 0x25,
    "right": 0x27,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pagedown": 0x22,
}


class GuiActionError(ValueError):
    """Bounded GUI action rejected or unavailable."""


@dataclass(frozen=True)
class WindowInfo:
    title: str
    class_name: str
    pid: int


@dataclass(frozen=True)
class GuiObservation:
    available: bool
    platform: str
    reason: str | None
    active_window: WindowInfo | None
    windows: list[WindowInfo]
    screen: dict[str, int] | None
    truncated: bool

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _clean(text: str, limit: int) -> str:
    return " ".join(text.split())[:limit]


def _win32_observation() -> GuiObservation:
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.EnumWindows.argtypes = [EnumProc, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    user32.GetSystemMetrics.restype = ctypes.c_int

    width = int(user32.GetSystemMetrics(0))
    height = int(user32.GetSystemMetrics(1))
    if width <= 0 or height <= 0:
        return GuiObservation(
            available=False,
            platform="win32",
            reason="No interactive desktop session",
            active_window=None,
            windows=[],
            screen=None,
            truncated=False,
        )

    def _window_info(hwnd: int) -> WindowInfo | None:
        length = user32.GetWindowTextLengthW(hwnd)
        title_buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, title_buf, length + 1)
        class_buf = ctypes.create_unicode_buffer(MAX_CLASS_CHARS + 1)
        user32.GetClassNameW(hwnd, class_buf, MAX_CLASS_CHARS + 1)
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        title = _clean(title_buf.value, MAX_TITLE_CHARS)
        class_name = _clean(class_buf.value, MAX_CLASS_CHARS)
        if not title and not class_name:
            return None
        return WindowInfo(title=title, class_name=class_name, pid=int(pid.value))

    windows: list[WindowInfo] = []
    truncated = False

    def callback(hwnd, _lparam):
        nonlocal truncated
        if not user32.IsWindowVisible(hwnd):
            return True
        info = _window_info(hwnd)
        if info and info.title:
            if len(windows) >= MAX_WINDOWS:
                truncated = True
                return False
            windows.append(info)
        return True

    user32.EnumWindows(EnumProc(callback), 0)
    fg = user32.GetForegroundWindow()
    active = _window_info(fg) if fg else None
    return GuiObservation(
        available=True,
        platform="win32",
        reason=None,
        active_window=active,
        windows=windows,
        screen={"width": width, "height": height},
        truncated=truncated,
    )

    def _window_info(hwnd: int) -> WindowInfo | None:
        length = user32.GetWindowTextLengthW(hwnd)
        title_buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, title_buf, length + 1)
        class_buf = ctypes.create_unicode_buffer(MAX_CLASS_CHARS + 1)
        user32.GetClassNameW(hwnd, class_buf, MAX_CLASS_CHARS + 1)
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        title = _clean(title_buf.value, MAX_TITLE_CHARS)
        class_name = _clean(class_buf.value, MAX_CLASS_CHARS)
        if not title and not class_name:
            return None
        return WindowInfo(title=title, class_name=class_name, pid=int(pid.value))

    windows: list[WindowInfo] = []
    truncated = False

    def callback(hwnd, _lparam):
        nonlocal truncated
        if not user32.IsWindowVisible(hwnd):
            return True
        info = _window_info(hwnd)
        if info and info.title:
            if len(windows) >= MAX_WINDOWS:
                truncated = True
                return False
            windows.append(info)
        return True

    user32.EnumWindows(EnumProc(callback), 0)
    fg = user32.GetForegroundWindow()
    active = _window_info(fg) if fg else None
    width = int(user32.GetSystemMetrics(0))
    height = int(user32.GetSystemMetrics(1))
    return GuiObservation(
        available=True,
        platform="win32",
        reason=None,
        active_window=active,
        windows=windows,
        screen={"width": width, "height": height},
        truncated=truncated,
    )


def observe_gui() -> GuiObservation:
    if sys.platform != "win32":
        return GuiObservation(
            False, sys.platform, "Windows-only Phase 1 observation",
            None, [], None, False,
        )
    try:
        return _win32_observation()
    except Exception as exc:
        return GuiObservation(
            False, "win32", f"observation failed: {type(exc).__name__}",
            None, [], None, False,
        )


def _require_windows() -> None:
    if sys.platform != "win32":
        raise GuiActionError("GUI actions are Windows-only")


def focus_window_by_title(title: str) -> dict[str, Any]:
    """Focus an already-visible window whose title matches case-insensitively."""
    _require_windows()
    if not isinstance(title, str) or not 1 <= len(title.strip()) <= MAX_TITLE_CHARS:
        raise GuiActionError("Invalid window title")
    target = title.strip().casefold()

    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.EnumWindows.argtypes = [EnumProc, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL

    found: list[int] = []

    def callback(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        if _clean(buf.value, MAX_TITLE_CHARS).casefold() == target:
            found.append(int(hwnd))
            return False
        return True

    user32.EnumWindows(EnumProc(callback), 0)
    if not found:
        raise GuiActionError("No visible window matched the requested title")

    hwnd = found[0]
    user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    focused = bool(user32.SetForegroundWindow(hwnd))
    return {"executed": True, "hwnd": hwnd, "title": title.strip(), "foregrounded": focused}


def _send_inputs(inputs: list[Any]) -> None:
    import ctypes

    user32 = ctypes.windll.user32
    count = len(inputs)
    arr_type = type(inputs[0]) * count
    arr = arr_type(*inputs)
    sent = user32.SendInput(count, arr, ctypes.sizeof(inputs[0]))
    if sent != count:
        raise GuiActionError("SendInput was blocked or failed")


def _keyboard_structs():
    import ctypes
    from ctypes import wintypes

    ULONG_PTR = ctypes.c_size_t

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", wintypes.WORD),
            ("wScan", wintypes.WORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", wintypes.LONG),
            ("dy", wintypes.LONG),
            ("mouseData", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = [
            ("uMsg", wintypes.DWORD),
            ("wParamL", wintypes.WORD),
            ("wParamH", wintypes.WORD),
        ]

    class _INPUTUNION(ctypes.Union):
        _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]

    class INPUT(ctypes.Structure):
        _anonymous_ = ("u",)
        _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]

    return INPUT, KEYBDINPUT


def type_text(text: str) -> dict[str, Any]:
    """Type bounded printable text via KEYEVENTF_UNICODE (no clipboard)."""
    _require_windows()
    if not isinstance(text, str) or not 1 <= len(text) <= MAX_TYPE_TEXT_CHARS:
        raise GuiActionError("Text must be 1-200 characters")
    for ch in text:
        if ch in ("\n", "\t"):
            continue
        if not ch.isprintable():
            raise GuiActionError("Text contains non-printable characters")

    INPUT, KEYBDINPUT = _keyboard_structs()
    KEYEVENTF_KEYUP = 0x0002
    KEYEVENTF_UNICODE = 0x0004
    INPUT_KEYBOARD = 1

    encoded = text.encode("utf-16-le")
    inputs = []
    for i in range(0, len(encoded), 2):
        code_unit = int.from_bytes(encoded[i:i + 2], "little")
        ki_down = KEYBDINPUT(0, code_unit, KEYEVENTF_UNICODE, 0, 0)
        ki_up = KEYBDINPUT(0, code_unit, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, 0, 0)
        inp_down = INPUT(type=INPUT_KEYBOARD)
        inp_down.ki = ki_down
        inp_up = INPUT(type=INPUT_KEYBOARD)
        inp_up.ki = ki_up
        inputs.extend([inp_down, inp_up])

    _send_inputs(inputs)
    return {"executed": True, "chars": len(text)}


def press_key(key: str) -> dict[str, Any]:
    """Press one allowlisted virtual key."""
    _require_windows()
    if not isinstance(key, str):
        raise GuiActionError("Invalid key")
    normalized = key.strip().lower()
    if normalized not in ALLOWED_KEYS:
        raise GuiActionError("Key is not in the allowlist")

    INPUT, KEYBDINPUT = _keyboard_structs()
    KEYEVENTF_KEYUP = 0x0002
    INPUT_KEYBOARD = 1
    vk = ALLOWED_KEYS[normalized]

    inp_down = INPUT(type=INPUT_KEYBOARD)
    inp_down.ki = KEYBDINPUT(vk, 0, 0, 0, 0)
    inp_up = INPUT(type=INPUT_KEYBOARD)
    inp_up.ki = KEYBDINPUT(vk, 0, KEYEVENTF_KEYUP, 0, 0)

    _send_inputs([inp_down, inp_up])
    return {"executed": True, "key": normalized}