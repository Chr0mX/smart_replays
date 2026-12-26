#  OBS Smart Replays is an OBS script that allows more flexible replay buffer management:
#  set the clip name depending on the current window, set the file name format, etc.
#  Copyright (C) 2024 qvvonk
#
#  This program is free software: you can redistribute it and/or modify
#  it under the terms of the GNU Affero General Public License as published by
#  the Free Software Foundation, either version 3 of the License, or
#  (at your option) any later version.
#
#  This program is distributed in the hope that it will be useful,
#  but WITHOUT ANY WARRANTY; without even the implied warranty of
#  MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#  GNU Affero General Public License for more details.

from .globals import user32
from .app_identity import AppSample
from .file_ops import build_hdrop_payload, CF_HDROP, rect_covers

import ctypes
from ctypes import wintypes
import winsound
from pathlib import Path
from datetime import datetime
from contextlib import suppress
from types import SimpleNamespace
import os
import time

GetTickCount64 = ctypes.windll.kernel32.GetTickCount64
GetTickCount64.restype = ctypes.c_ulonglong


class LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT),
                ("dwTime", wintypes.DWORD)]


def _print(*values, sep: str | None = None, end: str | None = None, file=None, flush: bool = False):
    str_time = datetime.now().strftime(f"%d.%m.%Y %H:%M:%S")
    print(f"[{str_time}]", *values, sep=sep, end=end, file=file, flush=flush)


def get_active_window_pid() -> int | None:
    """
    Gets process ID of the current active window.
    """
    hwnd = user32.GetForegroundWindow()
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


PROCESS_QUERY_LIMITED_INFORMATION = 0x1000  # does not include any right to read the process's memory
TH32CS_SNAPPROCESS = 0x2
GA_ROOT = 2
MONITOR_DEFAULTTONEAREST = 2
GMEM_MOVEABLE = 0x2


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD),
                ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t),
                ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", wintypes.LONG),
                ("dwFlags", wintypes.DWORD),
                ("szExeFile", ctypes.c_wchar * 260)]


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD),
                ("rcMonitor", wintypes.RECT),
                ("rcWork", wintypes.RECT),
                ("dwFlags", wintypes.DWORD)]


_WINAPI = None


def _winapi() -> SimpleNamespace:
    """
    Private kernel32 / user32 handles with explicit argument and result types (64-bit handles must not be
    truncated to int). They are private on purpose: argtypes set on the shared `ctypes.windll` functions would
    leak into every other Python script running inside OBS.
    """
    global _WINAPI
    if _WINAPI is None:
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        u = ctypes.WinDLL("user32", use_last_error=True)

        k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k.OpenProcess.restype = wintypes.HANDLE
        k.CloseHandle.argtypes = [wintypes.HANDLE]
        k.CloseHandle.restype = wintypes.BOOL
        k.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                 ctypes.POINTER(wintypes.DWORD)]
        k.QueryFullProcessImageNameW.restype = wintypes.BOOL
        k.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        k.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        k.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
        k.Process32FirstW.restype = wintypes.BOOL
        k.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
        k.Process32NextW.restype = wintypes.BOOL
        k.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
        k.GlobalAlloc.restype = wintypes.HANDLE
        k.GlobalLock.argtypes = [wintypes.HANDLE]
        k.GlobalLock.restype = ctypes.c_void_p
        k.GlobalUnlock.argtypes = [wintypes.HANDLE]
        k.GlobalUnlock.restype = wintypes.BOOL
        k.GlobalFree.argtypes = [wintypes.HANDLE]
        k.GlobalFree.restype = wintypes.HANDLE

        u.GetForegroundWindow.argtypes = []
        u.GetForegroundWindow.restype = wintypes.HWND
        u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        u.GetWindowThreadProcessId.restype = wintypes.DWORD
        u.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        u.GetWindowTextW.restype = ctypes.c_int
        u.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        u.GetClassNameW.restype = ctypes.c_int
        u.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        u.GetWindowRect.restype = wintypes.BOOL
        u.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
        u.MonitorFromWindow.restype = wintypes.HANDLE
        u.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MONITORINFO)]
        u.GetMonitorInfoW.restype = wintypes.BOOL
        u.OpenClipboard.argtypes = [wintypes.HWND]
        u.OpenClipboard.restype = wintypes.BOOL
        u.EmptyClipboard.argtypes = []
        u.EmptyClipboard.restype = wintypes.BOOL
        u.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
        u.SetClipboardData.restype = wintypes.HANDLE
        u.CloseClipboard.argtypes = []
        u.CloseClipboard.restype = wintypes.BOOL
        _WINAPI = SimpleNamespace(k=k, u=u)
    return _WINAPI


def _query_image_path(pid: int | None) -> str | None:
    """
    Full path of a process's executable, or None if it can't be read (process gone, access denied).
    Needs only PROCESS_QUERY_LIMITED_INFORMATION: no right to read the process's memory is requested.
    """
    if not pid:
        return None
    w = _winapi()
    handle = w.k.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        buffer = ctypes.create_unicode_buffer(32768)
        size = wintypes.DWORD(len(buffer))
        if w.k.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            return buffer.value or None
        return None
    finally:
        w.k.CloseHandle(handle)


def _toolhelp_exe_name(pid: int | None) -> str | None:
    """
    Executable FILE NAME of a process from a process snapshot. It needs no handle to the process at all, so it works
    when the path can't be read, but it gives no folder.
    """
    if not pid:
        return None
    w = _winapi()
    snapshot = w.k.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snapshot in (None, 0, ctypes.c_void_p(-1).value):
        return None
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        ok = w.k.Process32FirstW(snapshot, ctypes.byref(entry))
        while ok:
            if entry.th32ProcessID == pid:
                return entry.szExeFile or None
            ok = w.k.Process32NextW(snapshot, ctypes.byref(entry))
        return None
    finally:
        w.k.CloseHandle(snapshot)


def _get_window_title(hwnd) -> str:
    """
    Title of a top-level window. For a window of another process GetWindowText reads the stored caption and does
    not send it a message, so a hung game can't stall OBS here.
    """
    buffer = ctypes.create_unicode_buffer(512)
    _winapi().u.GetWindowTextW(hwnd, buffer, len(buffer))
    return buffer.value


def _real_app_pid(hwnd, host_pid: int) -> int:
    """
    UWP / Microsoft Store apps are hosted: the foreground window belongs to ApplicationFrameHost.exe and the real
    app is the process of one of its child windows.
    """
    w = _winapi()
    found: list[int] = []
    enum_proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def on_child(child_hwnd, _lparam):
        child_pid = wintypes.DWORD()
        w.u.GetWindowThreadProcessId(child_hwnd, ctypes.byref(child_pid))
        if child_pid.value and child_pid.value != host_pid:
            found.append(child_pid.value)
            return False
        return True

    w.u.EnumChildWindows.argtypes = [wintypes.HWND, enum_proc_type, wintypes.LPARAM]
    w.u.EnumChildWindows.restype = wintypes.BOOL
    w.u.EnumChildWindows(hwnd, enum_proc_type(on_child), 0)
    return found[0] if found else host_pid


def get_foreground_app() -> AppSample:
    """
    Identifies the foreground application as well as the system allows. Never raises: whatever can't be read is
    left empty in the result.

    Order: executable path (limited access right) -> executable file name from a process snapshot -> nothing.
    The window title is returned too, for the user's title rules.
    """
    try:
        w = _winapi()
        hwnd = w.u.GetForegroundWindow()
        if not hwnd:
            return AppSample()
        pid = wintypes.DWORD()
        w.u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        title = _get_window_title(hwnd)

        path = _query_image_path(pid.value)
        exe_name = Path(path).name if path else _toolhelp_exe_name(pid.value)
        real_pid, real_pid_found = pid.value, False
        if exe_name and exe_name.lower() == "applicationframehost.exe":
            real_pid = _real_app_pid(hwnd, pid.value)
            if real_pid != pid.value:
                real_pid_found = True
                path = _query_image_path(real_pid)
                exe_name = Path(path).name if path else _toolhelp_exe_name(real_pid)
        app_pid = real_pid if real_pid_found else pid.value
        return AppSample(path=path, exe_name=None if path else exe_name, title=title, pid=app_pid or None)
    except Exception:
        return AppSample()


def is_process_running(pid: int | None, expected_path: str) -> bool:
    """
    True if process `pid` is running the executable `expected_path` (the path check guards against a reused pid).
    """
    path = _query_image_path(pid)
    return path is not None and os.path.normcase(path) == os.path.normcase(expected_path)


def get_executable_path(pid: int) -> Path:
    """
    Gets path of process's executable.

    :param pid: process ID.
    :return: Executable path.
    """
    path = _query_image_path(pid)
    if path is None:
        raise OSError(f"Cannot get executable path for process {pid}.")
    return Path(path)


def is_foreground_fullscreen() -> bool:
    """
    True if the foreground window covers its whole monitor (a game in fullscreen or borderless mode).
    The desktop itself is not counted. Any failure counts as "not fullscreen".
    """
    try:
        w = _winapi()
        hwnd = w.u.GetForegroundWindow()
        if not hwnd:
            return False
        class_name = ctypes.create_unicode_buffer(256)
        w.u.GetClassNameW(hwnd, class_name, len(class_name))
        if class_name.value in ("Progman", "WorkerW"):
            return False
        rect = wintypes.RECT()
        info = MONITORINFO()
        info.cbSize = ctypes.sizeof(MONITORINFO)
        monitor = w.u.MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST)
        if not (w.u.GetWindowRect(hwnd, ctypes.byref(rect)) and w.u.GetMonitorInfoW(monitor, ctypes.byref(info))):
            return False
        mon = info.rcMonitor
        return rect_covers((rect.left, rect.top, rect.right, rect.bottom), (mon.left, mon.top, mon.right, mon.bottom))
    except Exception:
        return False


def copy_file_to_clipboard(path: str | Path) -> bool:
    """
    Puts a file on the clipboard like Explorer's "Copy" does (it can be pasted into Explorer, Discord, ...).
    """
    payload = build_hdrop_payload(str(path))
    w = _winapi()
    handle = w.k.GlobalAlloc(GMEM_MOVEABLE, len(payload))
    if not handle:
        return False
    try:
        pointer = w.k.GlobalLock(handle)
        if not pointer:
            w.k.GlobalFree(handle)
            return False
        ctypes.memmove(pointer, payload, len(payload))
        w.k.GlobalUnlock(handle)

        for _ in range(3):  # another program may hold the clipboard for a moment
            if w.u.OpenClipboard(None):
                break
            time.sleep(0.01)
        else:
            w.k.GlobalFree(handle)
            return False
        try:
            w.u.EmptyClipboard()
            if not w.u.SetClipboardData(CF_HDROP, handle):
                w.k.GlobalFree(handle)
                return False
            return True  # the clipboard owns the memory now
        finally:
            w.u.CloseClipboard()
    except Exception:
        return False


def play_sound(path: str | Path):
    """
    Plays a .wav file using windows engine (asynchronously).
    SND_FILENAME makes sure the string is only ever treated as a file path, SND_NODEFAULT prevents the system
    "default beep" from playing instead of a missing file.

    :param path: path to sound (.wav)
    """
    with suppress(Exception):
        winsound.PlaySound(str(path), winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)


def get_time_since_last_input() -> int:
    """
    Gets the time (in seconds) since the last mouse or keyboard input.
    """
    last_input_info = LASTINPUTINFO()
    last_input_info.cbSize = ctypes.sizeof(LASTINPUTINFO)

    if ctypes.windll.user32.GetLastInputInfo(ctypes.byref(last_input_info)):
        current_time = GetTickCount64()
        idle_time_ms = current_time - last_input_info.dwTime
        return max(idle_time_ms // 1000, 0)
    return 0


def create_hard_link(file_path: Path | str, links_folder: Path | str) -> None:
    """
    Creates a hard link for `file_path`.

    :param file_path: Original file path.
    :param links_folder: Folder where the link will be created.
    """
    link_path = Path(links_folder) / Path(file_path).name

    os.makedirs(str(links_folder), exist_ok=True)
    os.link(str(file_path), link_path)
