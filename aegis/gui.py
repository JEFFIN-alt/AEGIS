"""AEGIS GUI observation (read-only, bounded, Windows-first).

Phase 1: reads foreground/top-level window metadata via Win32 APIs.
No screenshots, no UI Automation tree, no clicking or typing.
Non-Windows returns available=False so CI and other platforms stay safe.
"""
from __future__ import annotations

import sys
from dataclasses import asdict, dataclass
from typing import Any

MAX_WINDOWS = 20
MAX_TITLE_CHARS = 200
MAX_CLASS_CHARS = 100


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

    def _clean(text: str, limit: int) -> str:
        return " ".join(text.split())[:limit]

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