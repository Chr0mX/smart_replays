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

import json
import re
import ctypes
import tkinter as tk
import time
import sys
import struct
import os
import stat
import tempfile
import traceback
import io
import math
import wave
import webbrowser
import winsound
import subprocess
from dataclasses import dataclass
from dataclasses import field
from ctypes import wintypes
from tkinter import font as f
from typing import Callable
from typing import Iterable
from typing import Sequence
from typing import Any
from typing import Iterator
from pathlib import Path
from pathlib import PureWindowsPath
from threading import Lock
from threading import Thread
from enum import Enum
from collections import deque
from collections import defaultdict
from urllib.request import urlopen
from datetime import datetime
from contextlib import suppress
from types import SimpleNamespace

if __name__ != '__main__':
    import obspython as obs


# -------------------- popup_themes.py --------------------
# This module is pure (no obspython, no tkinter, no relative imports): it is placed BEFORE the `ui` section in the
# one-file script, because the pop-up process (the script run as __main__) needs it before anything else is defined.

HEX_COLOR_RE = re.compile(r"^#?([0-9a-fA-F]{6})$")

# The pop-up window uses this exact color as its "transparent" color key, so no theme color may be equal to it.
POPUP_TRANSPARENT_KEY = "#000001"


@dataclass(frozen=True)
class PopupTheme:
    bg: str  # window background
    text: str  # message text
    success: str  # accent (title + side bar) of "clip saved"
    failure: str  # accent (title + side bar) of "clip not saved"


CUSTOM_THEME_ID = "custom"
DEFAULT_THEME_ID = "nvidia"

# {theme id: (label shown in OBS, theme)}. The "nvidia" values are what the pop-up used before themes existed.
POPUP_THEMES: dict[str, tuple[str, PopupTheme]] = {
    "nvidia": ("NVIDIA (default)", PopupTheme(bg="#000000", text="#FFFFFF", success="#78B900", failure="#C00000")),
    "light": ("Light", PopupTheme(bg="#F2F2F2", text="#1A1A1A", success="#2E7D32", failure="#C62828")),
    "midnight": ("Midnight blue", PopupTheme(bg="#0B1220", text="#E6EDF7", success="#4FC3F7", failure="#FF5252")),
    "amethyst": ("Amethyst", PopupTheme(bg="#14101F", text="#F0EAFB", success="#B388FF", failure="#FF4D6D")),
}

DEFAULT_THEME: PopupTheme = POPUP_THEMES[DEFAULT_THEME_ID][1]


def normalize_hex_color(value: object, fallback: str) -> str:
    """
    Returns `value` as an upper-case "#RRGGBB" string, or `fallback` if it is not a valid 6-digit hex color.
    The leading "#" is optional in the input. The transparency key color is shifted by one step so a user color can
    never make the pop-up window see-through.
    """
    if not isinstance(value, str):
        return fallback
    m = HEX_COLOR_RE.match(value.strip())
    if not m:
        return fallback
    color = "#" + m.group(1).upper()
    if color == POPUP_TRANSPARENT_KEY.upper():
        color = "#000000"
    return color


def resolve_popup_theme(theme_id: str | None,
                        custom_bg: str | None = None,
                        custom_text: str | None = None,
                        custom_success: str | None = None,
                        custom_failure: str | None = None) -> PopupTheme:
    """
    Builds the theme for a theme id. Unknown ids fall back to the default theme.
    For the custom theme every invalid color falls back to the default theme's color.
    """
    if theme_id == CUSTOM_THEME_ID:
        base = DEFAULT_THEME
        return PopupTheme(
            bg=normalize_hex_color(custom_bg, base.bg),
            text=normalize_hex_color(custom_text, base.text),
            success=normalize_hex_color(custom_success, base.success),
            failure=normalize_hex_color(custom_failure, base.failure),
        )
    return POPUP_THEMES.get(theme_id or "", POPUP_THEMES[DEFAULT_THEME_ID])[1]


def theme_to_json(theme: PopupTheme) -> str:
    return json.dumps({"bg": theme.bg, "text": theme.text, "success": theme.success, "failure": theme.failure})


def theme_from_json(text: str | None) -> PopupTheme:
    """
    Parses what `theme_to_json` produced (it travels through the command line to the pop-up process).
    Anything unparsable gives the default theme; individual bad colors fall back one by one.
    """
    try:
        data = json.loads(text) if text else {}
    except (ValueError, TypeError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    base = DEFAULT_THEME
    return PopupTheme(
        bg=normalize_hex_color(data.get("bg"), base.bg),
        text=normalize_hex_color(data.get("text"), base.text),
        success=normalize_hex_color(data.get("success"), base.success),
        failure=normalize_hex_color(data.get("failure"), base.failure),
    )


# -------------------- popup_layout.py --------------------

# Pure geometry / font helpers of the pop-up window (no tkinter, no relative imports; placed before `ui` in the
# one-file script because the pop-up process needs it before anything else is defined).

def compute_popup_geometry(mon_left: int, mon_top: int, mon_width: int, mon_height: int) -> tuple[int, int, int, int]:
    """
    Pop-up size and position on a monitor: (width, height, x, y). The pop-up is attached to the right edge of the
    monitor, a tenth of its height from the top. Same proportions the pop-up always had.
    """
    width = round(mon_width / 6.4)
    height = round(mon_height / 12)
    return width, height, mon_left + mon_width - width, mon_top + round(mon_height / 10)


def font_pixels(size_in_points: int) -> int:
    """
    Tk font size in PIXELS (a negative number) equal to `size_in_points` at 96 DPI. Positive Tk sizes are points,
    which grow with the system DPI scaling while the window size does not.
    """
    return -max(1, round(size_in_points * 4 / 3))


# -------------------- ui.py --------------------
# This part of the script uses only when it is run as a main program, not imported by OBS.
#
# You can run this script to show notification:
# python smart_replays.py <Notification Title> <Notification Text> <Accent Color> <Theme JSON>
# The last two arguments are optional (see popup_themes.py for the theme format).
class PopupMonitorInfo(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD),
                ("rcMonitor", wintypes.RECT),
                ("rcWork", wintypes.RECT),
                ("dwFlags", wintypes.DWORD)]


def enable_dpi_awareness():
    """
    Makes this pop-up process DPI-aware, so the window isn't bitmap-stretched (blurry) at a display scale above 100 %
    and the screen size Tk reports is in real pixels. Must be called before the first Tk window is created.
    """
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # per-monitor
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def get_foreground_monitor_rect() -> tuple[int, int, int, int] | None:
    """
    (left, top, width, height) of the monitor that shows the foreground window (the game), or None.
    """
    try:
        user32 = ctypes.windll.user32
        user32.GetForegroundWindow.restype = wintypes.HWND
        user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
        user32.MonitorFromWindow.restype = wintypes.HANDLE
        user32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PopupMonitorInfo)]
        user32.GetMonitorInfoW.restype = wintypes.BOOL

        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return None
        info = PopupMonitorInfo()
        info.cbSize = ctypes.sizeof(PopupMonitorInfo)
        if not user32.GetMonitorInfoW(user32.MonitorFromWindow(hwnd, 2), ctypes.byref(info)):  # 2: nearest monitor
            return None
        r = info.rcMonitor
        if r.right - r.left <= 0 or r.bottom - r.top <= 0:
            return None
        return r.left, r.top, r.right - r.left, r.bottom - r.top
    except Exception:
        return None


class ScrollingText:
    def __init__(self,
                 canvas: tk.Canvas,
                 text,
                 visible_area_width,
                 start_pos,
                 font,
                 delay: int = 10,
                 speed=1,
                 on_finish_callback=None,
                 text_color: str = "#ffffff"):
        """
        Scrolling text widget.

        :param canvas: canvas
        :param text: text
        :param visible_area_width: width of the visible area of the text
        :param start_pos: text's start position (most likely padding from left border)
        :param font: font
        :param delay: Delay between text moves (in ms)
        :param speed: scrolling speed
        :param on_finish_callback: callback function when text animation is finished
        :param text_color: text color
        """

        self.canvas = canvas
        self.text = text
        self.area_width = visible_area_width
        self.start_pos = start_pos
        self.font = font
        self.delay = delay
        self.speed = speed
        self.on_finish_callback = on_finish_callback

        self.text_width = font.measure(text)
        self.text_height = font.metrics("ascent") + font.metrics("descent")
        self.text_id = self.canvas.create_text(0, round(self.text_height / 2),
                                               anchor=tk.NW, text=self.text, font=self.font, fill=text_color)
        self.text_curr_pos = start_pos

    def update_scroll(self):
        if self.text_curr_pos + self.text_width > self.area_width:
            self.canvas.move(self.text_id, -self.speed, 0)
            self.text_curr_pos -= self.speed

            self.canvas.after(self.delay, self.update_scroll)
        else:
            if self.on_finish_callback:
                self.on_finish_callback()


class NotificationWindow:
    def __init__(self,
                 title: str,
                 message: str,
                 primary_color: str = DEFAULT_THEME.success,
                 bg_color: str = DEFAULT_THEME.bg,
                 text_color: str = DEFAULT_THEME.text,
                 monitor_rect: tuple[int, int, int, int] | None = None):
        self.title = title
        self.message = message
        self.primary_color = primary_color
        self.bg_color = bg_color
        self.text_color = text_color

        self.root = tk.Tk()
        self.root.withdraw()
        self.window = tk.Toplevel(bg="#000001")
        self.window.overrideredirect(True)
        self.window.attributes("-topmost", True, "-alpha", 0.99, "-transparentcolor", "#000001")

        self.make_non_activating()

        # The pop-up appears on the monitor of the active window (the game), or on the primary one.
        mon_left, mon_top, self.scr_w, self.scr_h = monitor_rect or (0, 0,
                                                                     self.window.winfo_screenwidth(),
                                                                     self.window.winfo_screenheight())
        self.wnd_w, self.wnd_h, self.wnd_x, self.wnd_y = compute_popup_geometry(mon_left, mon_top,
                                                                                self.scr_w, self.scr_h)
        self.title_font_size = round(self.wnd_h / 5)
        self.message_font_size = round(self.wnd_h / 8)
        self.second_frame_padding_x = round(self.wnd_w / 40)
        self.message_right_padding = round(self.wnd_w / 40)
        self.content_frame_padding_x, self.content_frame_padding_y = (round(self.wnd_w / 40),
                                                                      round(self.wnd_h / 12))

        self.window.geometry(f"{self.wnd_w}x{self.wnd_h}+{self.wnd_x}+{self.wnd_y}")

        self.first_frame = tk.Frame(self.window, bg=self.primary_color, bd=0, width=1, height=self.wnd_h)
        self.first_frame.place(x=self.wnd_w-1, y=0)

        self.second_frame = tk.Frame(self.window, bg=self.bg_color, bd=0, width=1, height=self.wnd_h)
        self.second_frame.pack_propagate(False)
        self.second_frame.place(x=self.wnd_w-1, y=0)

        self.content_frame = tk.Frame(self.second_frame, bg=self.bg_color, bd=0, height=self.wnd_h)
        self.content_frame.pack(fill=tk.X,
                                padx=self.content_frame_padding_x,
                                pady=self.content_frame_padding_y)


        self.title_label = tk.Label(self.content_frame,
                                    text=self.title,
                                    font=("Bahnschrift", font_pixels(self.title_font_size), "bold"),
                                    bg=self.bg_color,
                                    fg=self.primary_color)
        self.title_label.pack(anchor=tk.W)


        self.canvas = tk.Canvas(self.content_frame, bg=self.bg_color, highlightthickness=0)
        self.canvas.pack()
        self.canvas.update()

        font = f.Font(family="Cascadia Mono", size=font_pixels(self.message_font_size))
        self.message = ScrollingText(canvas=self.canvas,
                                     text=message,
                                     visible_area_width=self.wnd_w - self.second_frame_padding_x,
                                     start_pos=self.second_frame_padding_x + self.message_right_padding,
                                     font=font,
                                     delay=10,
                                     speed=2,
                                     on_finish_callback=self.on_text_anim_finished_callback,
                                     text_color=self.text_color)


    def make_non_activating(self):
        """
        Makes the pop-up click-through and never activated, so showing it can't take the focus from a game
        (which would minimize an exclusive-fullscreen one). Purely cosmetic if it fails.
        """
        try:
            user32 = ctypes.windll.user32
            user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
            user32.GetAncestor.restype = wintypes.HWND
            user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
            user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
            user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
            user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
            user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                            ctypes.c_int, ctypes.c_int, wintypes.UINT]
            user32.SetWindowPos.restype = wintypes.BOOL

            hwnd = user32.GetAncestor(self.window.winfo_id(), 2)  # GA_ROOT: the top-level window Tk wraps it in
            ex_style = user32.GetWindowLongPtrW(hwnd, -20)  # GWL_EXSTYLE
            # WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_TRANSPARENT | WS_EX_LAYERED
            user32.SetWindowLongPtrW(hwnd, -20, ex_style | 0x08000000 | 0x80 | 0x20 | 0x80000)
            # SWP_NOSIZE | SWP_NOMOVE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED: apply the new style
            user32.SetWindowPos(hwnd, None, 0, 0, 0, 0, 0x1 | 0x2 | 0x4 | 0x10 | 0x20)
        except Exception:
            pass

    def animate_frame(self, frame: tk.Frame, target_w, delay: float = 0.00001, speed: int = 3):
        init_w, init_h = frame.winfo_width(), self.wnd_h
        speed = speed if init_w < target_w else -speed

        for curr_w in range(init_w, target_w, speed):
            frame.config(width=curr_w)
            frame.place(x=self.wnd_w-curr_w, y=0)
            frame.update()
            time.sleep(delay)

        if frame.winfo_width() != target_w:
            frame.config(width=target_w)
            frame.place(x=self.wnd_w - target_w, y=0)
            frame.update()

    def show(self):
        self.animate_frame(self.first_frame, self.wnd_w)
        time.sleep(0.1)
        self.second_frame.lift()
        self.animate_frame(self.second_frame, self.wnd_w - self.second_frame_padding_x)
        self.root.after(1000, self.message.update_scroll)
        self.root.mainloop()

    def close(self):
        self.animate_frame(self.second_frame, 0)
        time.sleep(0.1)
        self.animate_frame(self.first_frame, 0)
        self.window.destroy()
        self.root.destroy()

    def on_text_anim_finished_callback(self):
        time.sleep(2.5)
        self.close()


if __name__ == '__main__':
    t = sys.argv[1] if len(sys.argv) > 1 else "Test Title"
    m = sys.argv[2] if len(sys.argv) > 2 else "Test Message"
    theme = theme_from_json(sys.argv[4] if len(sys.argv) > 4 else None)
    color = normalize_hex_color(sys.argv[3] if len(sys.argv) > 3 else None, theme.success)
    enable_dpi_awareness()
    monitor = get_foreground_monitor_rect()  # asked before the pop-up exists, while the game is still in front
    NotificationWindow(t, m, color, theme.bg, theme.text, monitor).show()
    sys.exit(0)


# -------------------- app_identity.py --------------------
# Pure helpers (no obspython, no Win32) describing "which application was in the foreground".

@dataclass(frozen=True)
class AppSample:
    """
    One look at the foreground window. Any field can be missing: anti-cheats and elevated processes can deny
    access to the executable path, and a window may have no title.
    """
    path: str | None = None  # full path of the executable
    exe_name: str | None = None  # executable file name only (used when the path could not be read)
    title: str = ""  # window title. Only used for user rules; it is never written to the log.
    pid: int | None = None  # process id of the application (the real app for hosted UWP apps)

    @property
    def key(self) -> str | None:
        """What counts as "the same application" when the most recorded one is chosen."""
        if self.path:
            return self.path.lower()
        if self.exe_name:
            return self.exe_name.lower()
        return None

    @property
    def is_empty(self) -> bool:
        return self.key is None and not self.title


def dominant_sample(samples: Iterable[AppSample]) -> AppSample | None:
    """
    The application that was in the foreground most often. `samples` must be newest first; on a tie the one that
    was seen most recently wins, and the returned sample is the newest one of that application.
    """
    counts: dict[str, int] = {}
    newest: dict[str, AppSample] = {}
    for sample in samples:
        key = sample.key
        if key is None:
            continue
        counts[key] = counts.get(key, 0) + 1
        newest.setdefault(key, sample)
    if not counts:
        return None
    best = max(counts, key=lambda k: counts[k])  # max() keeps the first maximum: the most recently seen
    return newest[best]


def match_title_rule(title: str, rules: Sequence[tuple[str, str]]) -> str | None:
    """
    Returns the name of the first rule whose pattern is contained in the window title (case-insensitive).
    """
    lowered = title.lower()
    if not lowered:
        return None
    for pattern, name in rules:
        if pattern and pattern.lower() in lowered:
            return name
    return None


# Executables that are never treated as a game, even if a launcher list (e.g. the Windows installed-programs list)
# contains them: browsers, the shell, chat / streaming / music apps and the launchers themselves. Best effort.
NON_GAME_EXES = frozenset({
    "explorer.exe", "brave.exe", "chrome.exe", "msedge.exe", "firefox.exe", "opera.exe", "vivaldi.exe",
    "discord.exe", "obs64.exe", "obs32.exe", "spotify.exe", "steam.exe", "epicgameslauncher.exe",
    "eadesktop.exe", "battle.net.exe", "galaxyclient.exe", "upc.exe", "riotclientservices.exe",
})

STICKY_GAME_EXPIRY_S = 2 * 3600  # a game not seen in the foreground for this long stops naming clips


@dataclass
class GameSession:
    key: str
    name: str
    pid: int | None
    path: str
    foreground_s: float = 0.0  # time it has been the foreground application
    last_seen: float = 0.0  # time.monotonic() of its last foreground tick


class GameSessionTracker:
    """
    Remembers which games are being played and for how long, so a clip saved while a browser or Explorer is in
    front can still be named after the game that has been running for a long time.
    Time is counted only while the game is the foreground application. Pure: the caller supplies the clock.
    """
    MAX_TICK_S = 5.0  # longer gaps (OBS busy, the buffer was restarting) are not counted as played time

    def __init__(self):
        self.sessions: dict[str, GameSession] = {}
        self._last_tick: float | None = None

    def observe(self, game: tuple[str, str, int | None, str] | None, now: float):
        """
        One look at the foreground application (call about once per second).

        :param game: (key, clip name, pid, executable path) if the foreground application is a game, else None.
        :param now: time.monotonic().
        """
        elapsed = 0.0 if self._last_tick is None else min(max(now - self._last_tick, 0.0), self.MAX_TICK_S)
        self._last_tick = now
        if game is None:
            return
        key, name, pid, path = game
        session = self.sessions.get(key)
        if session is None or (pid is not None and session.pid is not None and pid != session.pid):
            # first time, or the game was restarted (new process): its time starts from zero
            session = self.sessions[key] = GameSession(key, name, pid, path)
        session.name = name
        session.pid = pid if pid is not None else session.pid
        session.foreground_s += elapsed
        session.last_seen = now

    def sticky(self,
               now: float,
               min_foreground_s: float,
               is_alive: Callable[[GameSession], bool],
               expiry_s: float = STICKY_GAME_EXPIRY_S) -> GameSession | None:
        """
        The game that should name a clip while something else is in front: still running, played for at least
        `min_foreground_s`, seen in the foreground within `expiry_s`. The most recently played one wins.
        Games that are no longer running are forgotten.
        """
        best = None
        for key, session in list(self.sessions.items()):
            if not is_alive(session):
                del self.sessions[key]
                continue
            if session.foreground_s >= min_foreground_s and now - session.last_seen <= expiry_s:
                if best is None or session.last_seen > best.last_seen:
                    best = session
        return best


# -------------------- file_ops.py --------------------
# Pure helpers for file moves, the clipboard and window geometry (no obspython, no Win32 calls).

RETRY_DELAYS_S = (0.5, 1.0, 2.0, 4.0)  # waits before the 1st..4th retry of a failed clip move
_RETRYABLE_WINERRORS = frozenset({5, 32, 33})  # access denied, sharing violation, lock violation
CF_HDROP = 15  # clipboard format "list of files"


def is_retryable_move_error(error: BaseException) -> bool:
    """
    True for errors that usually go away by themselves: the file is briefly locked (antivirus scan, sync client,
    the muxer still closing it). A missing file or a different drive will not fix itself.
    """
    if isinstance(error, PermissionError):
        return True
    return isinstance(error, OSError) and getattr(error, "winerror", None) in _RETRYABLE_WINERRORS


def build_hdrop_payload(path: str) -> bytes:
    """
    Memory block of the CF_HDROP clipboard format with one file: a DROPFILES header
    (pFiles=20, pt=(0, 0), fNC=0, fWide=1) followed by the double-null-terminated UTF-16 path.
    """
    return struct.pack("<IiiII", 20, 0, 0, 0, 1) + (str(path) + "\0\0").encode("utf-16-le")


def rect_covers(window: tuple[int, int, int, int], monitor: tuple[int, int, int, int]) -> bool:
    """
    True if the window rectangle (left, top, right, bottom) covers the whole monitor rectangle.
    """
    return (window[0] <= monitor[0] and window[1] <= monitor[1]
            and window[2] >= monitor[2] and window[3] >= monitor[3])


# -------------------- clip_cleanup.py --------------------
# Clip retention. SAFETY MODEL: only files that this script itself saved (and recorded in its manifest) can ever be
# deleted. The clips folder is often OBS's own recording folder, so scanning it would also hit full recordings.

def default_manifest_path() -> Path:
    return Path(os.environ.get("APPDATA") or tempfile.gettempdir()) / "obs-smart-replays" / "saved_clips.json"


class ClipManifest:
    """
    {clip path: time it was saved}, stored as JSON. Loaded lazily; every change is written atomically.
    """

    def __init__(self, path: str | Path):
        self._path = Path(path)
        self._lock = Lock()
        self._clips: dict[str, float] | None = None

    def _loaded(self) -> dict[str, float]:
        if self._clips is None:
            self._clips = {}
            try:
                data = json.loads(self._path.read_text(encoding="utf-8"))
                for clip, saved_at in data.get("clips", {}).items():
                    if isinstance(clip, str) and isinstance(saved_at, (int, float)):
                        self._clips[clip] = float(saved_at)
            except (OSError, ValueError, AttributeError):
                pass  # no manifest yet, or an unreadable one: start empty
        return self._clips

    def _save(self):
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_name(self._path.name + f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps({"version": 1, "clips": self._clips}, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self._path)

    def add(self, clip_path: str | Path, saved_at: float | None = None):
        with self._lock:
            self._loaded()[str(clip_path)] = time.time() if saved_at is None else saved_at
            self._save()

    def paths(self) -> list[str]:
        with self._lock:
            return list(self._loaded())

    def remove_many(self, clip_paths: Iterable[str]):
        with self._lock:
            clips = self._loaded()
            changed = False
            for clip in clip_paths:
                changed |= clips.pop(clip, None) is not None
            if changed:
                self._save()


@dataclass(frozen=True)
class CleanupCandidate:
    path: str
    size: int
    mtime: float


@dataclass
class CleanupReport:
    dry_run: bool
    tracked: int = 0
    selected: list[CleanupCandidate] = field(default_factory=list)
    deleted: list[str] = field(default_factory=list)
    freed_bytes: int = 0
    pruned: int = 0  # manifest entries whose file no longer exists
    errors: list[str] = field(default_factory=list)


def _norm(path: str | Path) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


def plan_cleanup(candidates: Iterable[CleanupCandidate],
                 now: float,
                 max_age_days: int,
                 max_total_bytes: int,
                 protect_seconds: float = 3600,
                 protected_paths: Iterable[str | Path] = ()) -> list[CleanupCandidate]:
    """
    Chooses what to delete, oldest first: clips older than `max_age_days`, then, if the rest is still bigger than
    `max_total_bytes`, the oldest of the remaining ones. 0 disables a rule. Clips modified within
    `protect_seconds` and the `protected_paths` are never chosen.
    """
    candidates = list(candidates)
    protected = {_norm(p) for p in protected_paths}

    def is_protected(c: CleanupCandidate) -> bool:
        return now - c.mtime < protect_seconds or _norm(c.path) in protected

    selected: dict[str, CleanupCandidate] = {}
    if max_age_days > 0:
        cutoff = now - max_age_days * 86400
        for c in candidates:
            if c.mtime < cutoff and not is_protected(c):
                selected[c.path] = c

    if max_total_bytes > 0:
        remaining = sum(c.size for c in candidates if c.path not in selected)
        for c in sorted(candidates, key=lambda c: c.mtime):
            if remaining <= max_total_bytes:
                break
            if c.path in selected or is_protected(c):
                continue
            selected[c.path] = c
            remaining -= c.size

    return sorted(selected.values(), key=lambda c: c.mtime)


def run_cleanup(manifest: ClipManifest,
                now: float,
                max_age_days: int,
                max_total_bytes: int,
                dry_run: bool,
                links_folder: str | Path | None = None,
                protect_seconds: float = 3600,
                protected_paths: Iterable[str | Path] = (),
                remove: Callable[[str], None] = os.remove) -> CleanupReport:
    """
    Applies the retention rules to the clips recorded in the manifest. With `dry_run` nothing is deleted.
    A hard link of a deleted clip in `links_folder` (same file) is deleted too, otherwise no space is freed.
    """
    report = CleanupReport(dry_run=dry_run)
    candidates, missing = [], []
    for clip in manifest.paths():
        try:
            st = os.stat(clip)
        except FileNotFoundError:
            missing.append(clip)
            continue
        except OSError as e:
            report.errors.append(f"{clip}: {e}")
            continue
        if not stat.S_ISREG(st.st_mode):
            missing.append(clip)
            continue
        candidates.append(CleanupCandidate(clip, st.st_size, st.st_mtime))
    report.tracked = len(candidates)

    report.selected = plan_cleanup(candidates, now, max_age_days, max_total_bytes, protect_seconds, protected_paths)

    for c in report.selected:
        if dry_run:
            report.freed_bytes += c.size
            continue
        link = None
        if links_folder:
            candidate_link = Path(links_folder) / Path(c.path).name
            try:
                if candidate_link.is_file() and os.path.samefile(candidate_link, c.path):
                    link = candidate_link
            except OSError:
                link = None
        try:
            remove(c.path)
        except OSError as e:
            report.errors.append(f"{c.path}: {e}")
            continue
        report.deleted.append(c.path)
        report.freed_bytes += c.size
        if link is not None:
            try:
                remove(str(link))
            except OSError as e:
                report.errors.append(f"{link}: {e}")

    report.pruned = len(missing)
    if not dry_run:
        manifest.remove_many(report.deleted + missing)
    elif missing:
        manifest.remove_many(missing)
    return report


# -------------------- globals.py --------------------
user32 = ctypes.windll.user32


class CONSTANTS:
    VERSION = "1.3.0"
    OBS_VERSION_STRING = obs.obs_get_version_string()
    OBS_VERSION_RE = re.compile(r'(\d+)\.(\d+)\.(\d+)')
    OBS_VERSION = [int(i) for i in OBS_VERSION_RE.match(OBS_VERSION_STRING).groups()]
    CLIPS_FORCE_MODE_LOCK = Lock()
    VIDEOS_FORCE_MODE_LOCK = Lock()
    FILENAME_PROHIBITED_CHARS = r'/\:"<>*?|%'
    PATH_PROHIBITED_CHARS = r'"<>*?|%'
    DEFAULT_FILENAME_FORMAT = "%NAME_%d.%m.%Y_%H-%M-%S"
    DEFAULT_ALIASES = (
        {"value": "C:\\Windows\\explorer.exe > Desktop", "selected": False, "hidden": False},
        {"value": f"{sys.executable} > OBS", "selected": False, "hidden": False}
    )


class VARIABLES:
    update_available: bool = False
    clip_exe_history: deque | None = None  # deque[AppSample], newest first
    video_exe_history: defaultdict[Path, int] | None = None  # {Path(path/to/executable): active_seconds_amount
    exe_path_on_video_stopping_event: Path | None = None
    aliases: dict[Path, str] = {}
    title_rules: list[tuple[str, str]] = []  # [(window title part, clip name)], from "title: ... > Name" aliases
    last_clip_path: Path | None = None
    game_tracker = GameSessionTracker()
    pending_moves: list = []  # clip moves waiting for a retry (see obs_events_callbacks.py)
    pending_timer_active: bool = False
    cleanup_running: bool = False
    cleanup_last_run: float | None = None  # time.monotonic() of the last start
    script_settings = None
    hotkey_ids: dict = {}
    force_mode = None


class ConfigTypes(Enum):
    PROFILE = 0
    APP = 1
    USER = 2


class ClipNamingModes(Enum):
    CURRENT_PROCESS = 0
    MOST_RECORDED_PROCESS = 1
    CURRENT_SCENE = 2


class VideoNamingModes(Enum):
    CURRENT_PROCESS = 0
    MOST_RECORDED_PROCESS = 1
    CURRENT_SCENE = 2


class LastClipActions(Enum):
    COPY_TO_CLIPBOARD = 0
    REVEAL_IN_EXPLORER = 1
    OPEN_FILE = 2


class CleanupModes(Enum):
    DRY_RUN = 0
    DELETE = 1


class PopupPathDisplayModes(Enum):
    FULL_PATH = 0
    FOLDER_AND_FILE = 1
    JUST_FOLDER = 2
    JUST_FILE = 3


class PropertiesNames:
    # Prop groups
    GR_CLIPS_PATH_SETTINGS = "clips_path_settings"
    GR_VIDEOS_PATH_SETTINGS = "videos_path_settings"
    GR_SOUND_NOTIFICATION_SETTINGS = "sound_notification_settings"
    GR_POPUP_NOTIFICATION_SETTINGS = "popup_notification_settings"
    GR_ALIASES_SETTINGS = "aliases_settings"
    GR_OTHER_SETTINGS = "other_settings"
    GR_CLEANUP_SETTINGS = "cleanup_settings"

    # Clips path settings
    PROP_CLIPS_BASE_PATH = "clips_base_path"
    TXT_CLIPS_BASE_PATH_WARNING = "clips_base_path_warning"
    PROP_CLIPS_NAMING_MODE = "clips_naming_mode"
    PROP_CLIPS_ENABLE_HOTKEYS = "clips_enable_hotkeys"
    TXT_CLIPS_HOTKEY_TIP = "clips_hotkey_tip"
    PROP_CLIPS_USE_TEMPLATE = "clips_use_filename_template"
    PROP_CLIPS_FILENAME_TEMPLATE = "clips_filename_template"
    PROP_CLIPS_REPLACE_PREFIX = "clips_replace_prefix"
    PROP_CLIPS_PREFIX_TO_REPLACE = "clips_prefix_to_replace"
    TXT_CLIPS_FILENAME_TEMPLATE_ERR = "clips_filename_template_err"
    PROP_CLIPS_SAVE_TO_FOLDER = "clips_save_to_folder"
    PROP_CLIPS_ONLY_FORCE_MODE = "clips_only_force_mode" # todo
    PROP_CLIPS_CREATE_LINKS = "clips_create_links"
    PROP_CLIPS_LINKS_FOLDER_PATH = "clips_links_folder_path"
    TXT_CLIPS_LINKS_FOLDER_PATH_WARNING = "clips_links_folder_path_warning"
    PROP_CLIPS_USE_ALIASES = "clips_use_aliases"
    PROP_CLIPS_DETECT_GAME_NAMES = "clips_detect_game_names"
    PROP_CLIPS_DETECT_WINDOWS_PROGRAMS = "clips_detect_windows_programs"
    PROP_STICKY_GAME_ENABLE = "sticky_game_enable"
    PROP_STICKY_GAME_MINUTES = "sticky_game_minutes"
    TXT_CLIPS_GAME_NAMES_DESC = "clips_game_names_desc"
    TXT_CLIPS_GAME_NAMES_FOUND = "clips_game_names_found"
    BTN_CLIPS_RESCAN_GAMES = "clips_rescan_games_btn"

    # Videos path settings
    PROP_VIDEOS_NAMING_MODE = "videos_naming_mode"
    TXT_VIDEOS_HOTKEY_TIP = "videos_hotkey_tip"
    PROP_VIDEOS_FILENAME_FORMAT = "videos_filename_format"
    TXT_VIDEOS_FILENAME_FORMAT_ERR = "videos_filename_format_err"
    PROP_VIDEOS_SAVE_TO_FOLDER = "videos_save_to_folder"
    PROP_VIDEOS_ONLY_FORCE_MODE = "videos_only_force_mode"

    # Sound notification settings
    PROP_NOTIFY_CLIPS_ON_SUCCESS = "notify_clips_on_success"
    PROP_NOTIFY_CLIPS_ON_SUCCESS_PATH = "notify_clips_on_success_path"
    PROP_NOTIFY_CLIPS_ON_FAILURE = "notify_clips_on_failure"
    PROP_NOTIFY_CLIPS_ON_FAILURE_PATH = "notify_clips_on_failure_path"
    TXT_NOTIFY_DEFAULT_SOUND_TIP = "notify_default_sound_tip"
    BTN_NOTIFY_TEST_SUCCESS = "notify_test_success_btn"
    BTN_NOTIFY_TEST_FAILURE = "notify_test_failure_btn"
    PROP_NOTIFY_VIDEOS_ON_SUCCESS = "notify_videos_on_success"
    PROP_NOTIFY_VIDEOS_ON_SUCCESS_PATH = "notify_videos_on_success_path"
    PROP_NOTIFY_VIDEOS_ON_FAILURE = "notify_videos_on_failure"
    PROP_NOTIFY_VIDEOS_ON_FAILURE_PATH = "notify_videos_on_failure_path"

    # Popup notification settings
    PROP_POPUP_CLIPS_ON_SUCCESS = "popup_clips_on_success"
    PROP_POPUP_CLIPS_ON_FAILURE = "popup_clips_on_failure"
    PROP_POPUP_VIDEOS_ON_SUCCESS = "popup_videos_on_success"
    PROP_POPUP_VIDEOS_ON_FAILURE = "popup_videos_on_failure"
    PROP_POPUP_PATH_DISPLAY_MODE = "prop_popup_path_display_mode"
    PROP_POPUP_THEME = "popup_theme"
    PROP_POPUP_CUSTOM_BG = "popup_custom_bg"
    PROP_POPUP_CUSTOM_TEXT = "popup_custom_text"
    PROP_POPUP_CUSTOM_SUCCESS = "popup_custom_success"
    PROP_POPUP_CUSTOM_FAILURE = "popup_custom_failure"
    TXT_POPUP_CUSTOM_HINT = "popup_custom_hint"
    BTN_POPUP_PREVIEW_SUCCESS = "popup_preview_success_btn"
    BTN_POPUP_PREVIEW_FAILURE = "popup_preview_failure_btn"

    # Aliases settings
    PROP_ALIASES_LIST = "aliases_list"
    TXT_ALIASES_DESC = "aliases_desc"

    # Aliases parsing error texts
    TXT_ALIASES_PATH_EXISTS = "aliases_path_exists_err"
    TXT_ALIASES_INVALID_FORMAT = "aliases_invalid_format_err"
    TXT_ALIASES_INVALID_CHARACTERS = "aliases_invalid_characters_err"

    # Export / Import aliases section
    PROP_ALIASES_EXPORT_PATH = "aliases_export_path"
    BTN_ALIASES_EXPORT = "aliases_export_btn"
    PROP_ALIASES_IMPORT_PATH = "aliases_import_path"
    BTN_ALIASES_IMPORT = "aliases_import_btn"

    # Other section
    # Last clip hotkey
    PROP_LASTCLIP_ENABLE = "lastclip_enable"
    PROP_LASTCLIP_ACTION = "lastclip_action"
    TXT_LASTCLIP_DESC = "lastclip_desc"

    # Clip cleanup
    TXT_CLEANUP_DESC = "cleanup_desc"
    PROP_CLEANUP_MAX_AGE_DAYS = "cleanup_max_age_days"
    PROP_CLEANUP_MAX_SIZE_GB = "cleanup_max_size_gb"
    PROP_CLEANUP_MODE = "cleanup_mode"
    BTN_CLEANUP_RUN_NOW = "cleanup_run_now_btn"

    PROP_RESTART_BUFFER = "restart_buffer"
    PROP_RESTART_BUFFER_LOOP = "restart_buffer_loop"
    TXT_RESTART_BUFFER_LOOP = "restart_buffer_loop_desc"

    # Hotkeys
    HK_SAVE_BUFFER_MODE_1 = "save_buffer_force_mode_1"
    HK_SAVE_BUFFER_MODE_2 = "save_buffer_force_mode_2"
    HK_SAVE_BUFFER_MODE_3 = "save_buffer_force_mode_3"
    HK_LAST_CLIP = "last_clip_action"
    HK_SAVE_VIDEO_MODE_1 = "save_video_force_mode_1"
    HK_SAVE_VIDEO_MODE_2 = "save_video_force_mode_2"
    HK_SAVE_VIDEO_MODE_3 = "save_video_force_mode_3"

PN = PropertiesNames


# -------------------- exceptions.py --------------------
class AliasParsingError(Exception):
    """
    Base exception for all alias related exceptions.
    """
    def __init__(self, index):
        """
        :param index: alias index.
        """
        super(Exception).__init__()
        self.index = index


class AliasPathAlreadyExists(AliasParsingError):
    """
    Exception raised when an alias is already exists.
    """


class AliasInvalidCharacters(AliasParsingError):
    """
    Exception raised when an alias has invalid characters.
    """


class AliasInvalidFormat(AliasParsingError):
    """
    Exception raised when an alias is invalid format.
    """


# -------------------- updates_check.py --------------------
def get_latest_release_tag() -> dict | None:  # todo: for future updates
    url = "https://api.github.com/repos/qvvonk/smart_replays/releases/latest"

    try:
        with urlopen(url, timeout=2) as response:
            if response.status == 200:
                data = json.load(response)
                return data.get('tag_name')
    except:
        _print(f"Failed to check updates.")
        _print(traceback.format_exc())
    return None


def check_updates(current_version: str):  # todo: for future updates
    latest_version = get_latest_release_tag()
    _print(latest_version)
    if latest_version and f'v{current_version}' != latest_version:
        return True
    return False


# -------------------- game_names.py --------------------
# Maps an executable path to the game's real name using the install data that game launchers keep on disk
# (there is no universal "exe -> game title" list, so the launchers' own records are the source):
#   * Steam: <library>\steamapps\appmanifest_<appid>.acf   -> "name" + "installdir" (folder in steamapps\common)
#            <steam>\steamapps\libraryfolders.vdf          -> list of Steam library folders
#   * Epic:  %ProgramData%\Epic\EpicGamesLauncher\Data\Manifests\*.item -> DisplayName + InstallLocation
#   * GOG:   HKLM\SOFTWARE\WOW6432Node\GOG.com\Games\<id>  -> gameName + path
# A game is recognised by its INSTALL FOLDER, so any .exe inside it (project8.exe, a launcher, a shipping exe...)
# resolves to the same name.
#
# This module is pure apart from file/registry reads: no obspython and no relative imports, so it can be tested
# without OBS. Windows-only parts (winreg) are imported lazily.


GAME_NAME_MAX_LENGTH = 100

_CHARS_TO_DASH = "/\\|"
_CHARS_TO_DROP = '"<>*?%'
_SYMBOLS_TO_DROP = "\u2122\u00ae\u00a9"  # TM, (R), (C)
_WINDOWS_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)


def sanitize_game_name(name: str) -> str:
    """
    Makes a launcher's game title safe to use as a clip name (it becomes a folder name and part of a file name).
    Returns "" if nothing usable is left.

    Characters that are illegal in Windows paths are replaced or removed; "%" is removed because the clip name is
    substituted into a strftime template. Example: "DOOM: The Dark Ages" -> "DOOM - The Dark Ages".
    """
    out = []
    for ch in name:
        if ch.isspace():
            out.append(" ")
        elif ord(ch) < 32:
            continue
        elif ch == ":":
            out.append(" -")
        elif ch in _CHARS_TO_DASH:
            out.append("-")
        elif ch in _CHARS_TO_DROP or ch in _SYMBOLS_TO_DROP:
            continue
        else:
            out.append(ch)

    result = re.sub(r"\s+", " ", "".join(out)).strip(" .")
    result = result[:GAME_NAME_MAX_LENGTH].strip(" .")
    if result.split(".")[0].upper() in _WINDOWS_RESERVED_NAMES:
        result += "_"
    return result


# ----------------------------------------------------------------------------------------------------------------------
# Valve's KeyValues text format (.vdf / .acf)

_VDF_TOKEN_RE = re.compile(r'"((?:[^"\\]|\\.)*)"|([{}])|//[^\n]*')
_VDF_ESCAPES = {"n": "\n", "t": "\t", "\\": "\\", '"': '"'}


def _vdf_unescape(value: str) -> str:
    return re.sub(r"\\(.)", lambda m: _VDF_ESCAPES.get(m.group(1), m.group(0)), value)


def parse_vdf(text: str) -> dict:
    """
    Parses Valve KeyValues text into nested dicts. Keys are lower-cased (Steam treats them case-insensitively);
    values are strings or dicts. Raises ValueError on malformed input.
    """
    tokens: list[str] = []
    kinds: list[str] = []  # per token: "s" (string), "{" or "}"
    for m in _VDF_TOKEN_RE.finditer(text):
        if m.group(1) is not None:
            tokens.append(_vdf_unescape(m.group(1)))
            kinds.append("s")
        elif m.group(2) is not None:
            tokens.append(m.group(2))
            kinds.append(m.group(2))
        # comments are skipped

    root: dict = {}
    stack = [root]
    i = 0
    while i < len(tokens):
        kind = kinds[i]
        if kind == "}":
            if len(stack) == 1:
                raise ValueError("Unbalanced '}'.")
            stack.pop()
            i += 1
            continue
        if kind != "s":
            raise ValueError("Key expected.")
        key = tokens[i].lower()
        if i + 1 >= len(tokens):
            raise ValueError("Value expected.")
        if kinds[i + 1] == "{":
            child: dict = {}
            stack[-1][key] = child
            stack.append(child)
            i += 2
        elif kinds[i + 1] == "s":
            stack[-1][key] = tokens[i + 1]
            i += 2
        else:
            raise ValueError("Value expected.")
    if len(stack) != 1:
        raise ValueError("Unbalanced '{'.")
    return root


def parse_steam_library_paths(vdf_text: str) -> list[str]:
    """
    Extracts the Steam library folders from libraryfolders.vdf. Handles both layouts:
    new:  "libraryfolders" { "0" { "path" "D:\\\\SteamLibrary" ... } }
    old:  "libraryfolders" { "1" "D:\\\\SteamLibrary" }
    """
    folders = parse_vdf(vdf_text).get("libraryfolders")
    if not isinstance(folders, dict):
        return []
    paths = []
    for key, value in folders.items():
        if isinstance(value, dict):
            path = value.get("path")
        elif key.isdigit():
            path = value
        else:
            path = None
        if isinstance(path, str) and path.strip():
            paths.append(path.strip())
    return paths


def parse_steam_appmanifest(acf_text: str) -> tuple[str, str] | None:
    """
    Extracts (game name, installdir) from an appmanifest_<appid>.acf. Returns None if either is missing.
    """
    state = parse_vdf(acf_text).get("appstate")
    if not isinstance(state, dict):
        return None
    name, installdir = state.get("name"), state.get("installdir")
    if isinstance(name, str) and isinstance(installdir, str) and name.strip() and installdir.strip():
        return name.strip(), installdir.strip()
    return None


# ----------------------------------------------------------------------------------------------------------------------
# Index

@dataclass(frozen=True)
class GameEntry:
    name: str  # raw title as the launcher reports it (NOT sanitized)
    install_dir: str
    source: str  # "steam" / "epic" / "gog"
    priority: int = 0  # lower wins when two entries claim the same folder


def path_key(path: str | Path) -> str:
    """
    Case-insensitive, separator-insensitive key of a Windows path ("D:/Games/X/" == "d:\\games\\x").
    """
    return str(PureWindowsPath(str(path))).rstrip("\\").lower()


class GameIndex:
    """
    {install folder -> game}. `lookup` finds the game whose install folder contains the given executable.
    """

    def __init__(self):
        self._dirs: dict[str, GameEntry] = {}
        self.built_at: float | None = None

    def __len__(self) -> int:
        return len(self._dirs)

    def add(self, entry: GameEntry) -> bool:
        pure = PureWindowsPath(entry.install_dir)
        if not pure.name:  # empty path or a drive root: would match everything on that drive
            return False
        key = path_key(entry.install_dir)
        current = self._dirs.get(key)
        if current is None or entry.priority < current.priority:
            self._dirs[key] = entry
            return True
        return False

    def lookup(self, executable_path: str | Path) -> GameEntry | None:
        for parent in PureWindowsPath(str(executable_path)).parents:
            if not parent.name:
                continue
            entry = self._dirs.get(path_key(parent))
            if entry is not None:
                return entry
        return None


Discoverer = Callable[[], Iterable[GameEntry]]


def discover_steam_games(steam_root: str | Path | None = None) -> list[GameEntry]:
    """
    Reads every Steam library's appmanifests. `steam_root` is auto-detected when omitted.
    """
    root = Path(steam_root) if steam_root else find_steam_root()
    if root is None:
        return []

    libraries = [root]
    for vdf in (root / "steamapps" / "libraryfolders.vdf", root / "config" / "libraryfolders.vdf"):
        try:
            libraries += [Path(p) for p in parse_steam_library_paths(vdf.read_text(encoding="utf-8", errors="replace"))]
            break
        except (OSError, ValueError):
            continue

    entries: list[GameEntry] = []
    seen_libraries: set[str] = set()
    for library in libraries:
        if path_key(library) in seen_libraries:
            continue
        seen_libraries.add(path_key(library))
        steamapps = library / "steamapps"
        try:
            manifests = sorted(steamapps.glob("appmanifest_*.acf"))
        except OSError:
            continue
        for acf in manifests:
            try:
                parsed = parse_steam_appmanifest(acf.read_text(encoding="utf-8", errors="replace"))
            except (OSError, ValueError):
                continue
            if parsed:
                name, installdir = parsed
                entries.append(GameEntry(name, str(steamapps / "common" / installdir), "steam"))
    return entries


def find_steam_root() -> Path | None:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
            value, _ = winreg.QueryValueEx(key, "SteamPath")
        if isinstance(value, str) and value:
            return Path(value)
    except (ImportError, OSError):
        pass

    program_files = os.environ.get("ProgramFiles(x86)")
    if program_files and (Path(program_files) / "Steam").is_dir():
        return Path(program_files) / "Steam"
    return None


def parse_epic_item(item_text: str) -> GameEntry | None:
    """
    Parses an Epic Games Launcher manifest (*.item, JSON). DLC / add-on entries (their MainGameAppName differs
    from their AppName) get a lower priority than the base game entry for the same folder.
    """
    data = json.loads(item_text.lstrip("\ufeff"))
    if not isinstance(data, dict):
        return None
    name, location = data.get("DisplayName"), data.get("InstallLocation")
    if not (isinstance(name, str) and name.strip() and isinstance(location, str) and location.strip()):
        return None

    priority = 0
    app_name, main_app_name = data.get("AppName"), data.get("MainGameAppName")
    if isinstance(app_name, str) and isinstance(main_app_name, str) and app_name and main_app_name \
            and app_name != main_app_name:
        priority = 2
    categories = data.get("AppCategories")
    if isinstance(categories, list) and categories and "games" not in categories:
        priority = max(priority, 1)
    return GameEntry(name.strip(), location.strip(), "epic", priority)


def discover_epic_games(manifests_dir: str | Path | None = None) -> list[GameEntry]:
    if manifests_dir is None:
        program_data = os.environ.get("ProgramData", r"C:\ProgramData")
        manifests_dir = Path(program_data) / "Epic" / "EpicGamesLauncher" / "Data" / "Manifests"

    entries: list[GameEntry] = []
    try:
        items = sorted(Path(manifests_dir).glob("*.item"))
    except OSError:
        return entries
    for item in items:
        try:
            entry = parse_epic_item(item.read_text(encoding="utf-8", errors="replace"))
        except (OSError, ValueError):
            continue
        if entry:
            entries.append(entry)
    return entries


def discover_gog_games() -> list[GameEntry]:
    """
    Reads GOG Galaxy's install records from the registry (values `gameName` and `path` of each game's key).
    """
    try:
        import winreg
    except ImportError:
        return []

    entries: list[GameEntry] = []
    for subkey_path in (r"SOFTWARE\WOW6432Node\GOG.com\Games", r"SOFTWARE\GOG.com\Games"):
        try:
            games_key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, subkey_path)
        except OSError:
            continue
        with games_key:
            index = 0
            while True:
                try:
                    game_id = winreg.EnumKey(games_key, index)
                except OSError:
                    break
                index += 1
                try:
                    with winreg.OpenKey(games_key, game_id) as game_key:
                        name, _ = winreg.QueryValueEx(game_key, "gameName")
                        path, _ = winreg.QueryValueEx(game_key, "path")
                except OSError:
                    continue
                if isinstance(name, str) and isinstance(path, str) and name.strip() and path.strip():
                    entries.append(GameEntry(name.strip(), path.strip(), "gog"))
        if entries:
            break
    return entries


# Windows "Uninstall" list: nearly every client (EA app, Ubisoft Connect, Battle.net, Riot, Rockstar, Wargaming,
# HoYoPlay...) registers the games it installs here with a DisplayName and an InstallLocation. Not every game or
# launcher does, and a few entries are not games, hence the filters below and the lowest priority.
UNINSTALL_PRIORITY = 5
_UNINSTALL_KEYS = (
    ("HKLM", r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    ("HKLM", r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
    ("HKCU", r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
)
_UNINSTALL_VALUES = ("DisplayName", "InstallLocation", "Publisher", "SystemComponent")
_NOT_A_GAME_RE = re.compile(r"redistributable|runtime|visual c\+\+|\.net|driver|update|redist|\bsdk\b|^steam app \d+$",
                            re.IGNORECASE)
_TOO_BROAD_FOLDERS = frozenset({"program files", "program files (x86)", "windows", "programdata", "users",
                                "system32", "common files", "windowsapps"})


def parse_uninstall_record(record: dict[str, Any]) -> GameEntry | None:
    """
    Turns one Uninstall-list record into an entry, or None if it is not usable as a game
    (system component, runtime / driver / SDK, Microsoft's own products, or a folder that is too broad).
    """
    name, location = record.get("DisplayName"), record.get("InstallLocation")
    if not (isinstance(name, str) and name.strip() and isinstance(location, str)):
        return None
    name, location = name.strip(), location.strip().strip('"').rstrip("\\/")
    if not location or record.get("SystemComponent") == 1 or _NOT_A_GAME_RE.search(name):
        return None
    publisher = record.get("Publisher")
    if isinstance(publisher, str) and publisher.strip().lower() == "microsoft corporation":
        return None
    pure = PureWindowsPath(location)
    if not pure.name or (pure.name.lower() in _TOO_BROAD_FOLDERS and len(pure.parts) <= 2):
        return None
    return GameEntry(name, location, "windows", UNINSTALL_PRIORITY)


def read_uninstall_records() -> Iterator[dict[str, Any]]:
    try:
        import winreg
    except ImportError:
        return
    for hive_name, path in _UNINSTALL_KEYS:
        hive = winreg.HKEY_LOCAL_MACHINE if hive_name == "HKLM" else winreg.HKEY_CURRENT_USER
        try:
            root = winreg.OpenKey(hive, path)
        except OSError:
            continue
        with root:
            index = 0
            while True:
                try:
                    sub_name = winreg.EnumKey(root, index)
                except OSError:
                    break
                index += 1
                record: dict[str, Any] = {}
                try:
                    with winreg.OpenKey(root, sub_name) as sub_key:
                        for value_name in _UNINSTALL_VALUES:
                            try:
                                record[value_name] = winreg.QueryValueEx(sub_key, value_name)[0]
                            except OSError:
                                pass
                except OSError:
                    continue
                yield record


def discover_windows_programs(records: Iterable[dict[str, Any]] | None = None) -> list[GameEntry]:
    entries = []
    for record in (read_uninstall_records() if records is None else records):
        entry = parse_uninstall_record(record)
        if entry:
            entries.append(entry)
    return entries


def build_game_index(discoverers: Iterable[Discoverer] | None = None) -> GameIndex:
    """
    Runs every discoverer; a failing launcher never prevents the others from being read.
    """
    if discoverers is None:
        discoverers = (discover_steam_games, discover_epic_games, discover_gog_games)

    index = GameIndex()
    for discover in discoverers:
        try:
            for entry in discover():
                index.add(entry)
        except Exception as e:
            print(f"[game names] {getattr(discover, '__name__', 'discoverer')} failed: {e!r}")
    index.built_at = time.monotonic()
    return index


class GameIndexCache:
    """
    Lazily built, thread-safe holder of the game index.
    """

    def __init__(self, discoverers: Iterable[Discoverer] | None = None):
        self._discoverers = discoverers
        self._windows_programs: bool | None = None
        self._lock = Lock()
        self._index: GameIndex | None = None
        self._building = False

    def configure(self, windows_programs: bool) -> bool:
        """
        Chooses whether the Windows Uninstall list is read too. Changing it drops the current index.
        Not for caches built with explicit discoverers. Returns True if the index was dropped.
        """
        if windows_programs == self._windows_programs:
            return False
        self._windows_programs = windows_programs
        self._discoverers = [discover_steam_games, discover_epic_games, discover_gog_games]
        if windows_programs:
            self._discoverers.append(discover_windows_programs)
        with self._lock:
            self._index = None
        return True

    def get(self, force: bool = False) -> GameIndex:
        with self._lock:
            if self._index is None or force:
                self._index = build_game_index(self._discoverers)
            return self._index

    def prewarm(self) -> bool:
        """
        Builds the index in a background thread unless it already exists or is being built.
        Meant for script start-up, so that nothing is read from disk or the registry while a game is running.
        """
        if self._index is not None or self._building:
            return False
        self._building = True

        def work():
            try:
                self.get()
            finally:
                self._building = False

        Thread(target=work, daemon=True).start()
        return True

    def lookup(self, executable_path: str | Path) -> str | None:
        """
        Returns the sanitized game name for an executable, or None if it is not inside any known game folder
        or the index has not been built yet. It NEVER scans: the launchers are read only by `prewarm()` (script
        start-up / enabling the option) and by the "Rescan installed games" button (`get(force=True)`).
        """
        index = self._index
        if index is None:
            return None
        entry = index.lookup(executable_path)
        if entry is None:
            return None
        return sanitize_game_name(entry.name) or None

    def describe(self) -> str:
        if self._index is None:
            return "Game list has not been scanned yet."
        counts: dict[str, int] = {}
        for entry in self._index._dirs.values():
            counts[entry.source] = counts.get(entry.source, 0) + 1
        if not counts:
            return "No installed games found (looked for Steam, Epic Games and GOG)."
        parts = ", ".join(f"{src}: {n}" for src, n in sorted(counts.items()))
        return f"{len(self._index)} installed games found ({parts})."


GAME_INDEX_CACHE = GameIndexCache()


# -------------------- default_sounds.py --------------------
# Built-in notification sounds. The script is a single .py file, so instead of shipping .wav assets the sounds are
# synthesized here (two short decaying chime notes) and written to a cache file the first time they are needed.
# This module is pure: no obspython, no winsound.

SOUND_SUCCESS = "success"
SOUND_FAILURE = "failure"

DEFAULT_SOUND_SAMPLE_RATE = 44100
DEFAULT_SOUND_REVISION = 1  # bump when the notes below change, so stale cache files are not reused.

# {kind: ((frequency in Hz, duration in seconds), ...)}
# success: E5 -> A5 (rising), failure: E4 -> A3 (falling, lower).
DEFAULT_SOUND_NOTES: dict[str, tuple[tuple[float, float], ...]] = {
    SOUND_SUCCESS: ((659.25, 0.16), (880.00, 0.30)),
    SOUND_FAILURE: ((329.63, 0.18), (220.00, 0.36)),
}


def synthesize_wav(notes: tuple[tuple[float, float], ...],
                   sample_rate: int = DEFAULT_SOUND_SAMPLE_RATE,
                   peak: float = 0.5) -> bytes:
    """
    Renders consecutive notes into a mono, 16-bit PCM .wav file (as bytes).

    :param notes: ((frequency in Hz, duration in seconds), ...)
    :param sample_rate: samples per second.
    :param peak: loudest sample as a fraction of full scale (0 < peak <= 1).
    """
    if not notes:
        raise ValueError("No notes.")
    if not 0 < peak <= 1:
        raise ValueError("peak must be in (0, 1].")

    samples: list[float] = []
    for freq, duration in notes:
        count = int(duration * sample_rate)
        if freq <= 0 or count <= 0:
            raise ValueError(f"Invalid note: {freq} Hz, {duration} s.")
        attack = max(1, int(0.005 * sample_rate))  # 5 ms linear fade-in
        release = max(1, int(0.010 * sample_rate))  # 10 ms linear fade-out (no click at the note's end)
        decay = 5.0 / duration  # exp(-5) ~ 0.7 % of the start level at the note's end
        for i in range(count):
            t = i / sample_rate
            envelope = math.exp(-decay * t)
            envelope *= min(1.0, i / attack)
            envelope *= min(1.0, (count - i) / release)
            tone = (math.sin(2 * math.pi * freq * t)
                    + 0.30 * math.sin(2 * math.pi * 2 * freq * t)
                    + 0.10 * math.sin(2 * math.pi * 3 * freq * t))
            samples.append(tone * envelope)

    loudest = max(abs(s) for s in samples)
    scale = (peak * 32767) / loudest if loudest else 0.0
    pcm = struct.pack(f"<{len(samples)}h", *(int(round(s * scale)) for s in samples))

    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(pcm)
    return buffer.getvalue()


def default_sound_bytes(kind: str) -> bytes:
    if kind not in DEFAULT_SOUND_NOTES:
        raise ValueError(f"Unknown sound kind: {kind}")
    return synthesize_wav(DEFAULT_SOUND_NOTES[kind])


def ensure_default_sound_file(kind: str, cache_dir: Path | str | None = None) -> Path:
    """
    Returns the path of the built-in sound file, creating it if it is missing or has a different size.
    The default cache folder is `<temp dir>/obs_smart_replays_sounds`.
    """
    data = default_sound_bytes(kind)
    folder = Path(cache_dir) if cache_dir is not None else Path(tempfile.gettempdir()) / "obs_smart_replays_sounds"
    path = folder / f"{kind}_r{DEFAULT_SOUND_REVISION}.wav"

    if path.is_file() and path.stat().st_size == len(data):
        return path

    folder.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(path.name + f".{os.getpid()}.tmp")
    tmp_path.write_bytes(data)
    os.replace(tmp_path, path)  # atomic: the player never sees a half-written file
    return path


def pick_sound_file(custom_path: str | None, kind: str, cache_dir: Path | str | None = None) -> tuple[Path, bool]:
    """
    Chooses what to play: the user's file if it is set and exists, otherwise the built-in sound.

    :return: (path, is_default)
    """
    custom = (custom_path or "").strip()
    if custom:
        candidate = Path(custom)
        if candidate.is_file():
            return candidate, False
    return ensure_default_sound_file(kind, cache_dir), True


# -------------------- properties.py --------------------
variables_tip = """<table>
<tr><th align='left'>%NAME</th><td> - name of the clip.</td></tr>

<tr><th align='left'>%a</th><td> - Weekday as locale’s abbreviated name.<br/>
Example: Sun, Mon, …, Sat (en_US); So, Mo, …, Sa (de_DE)</td></tr>

<tr><th align='left'>%A</th><td> - Weekday as locale’s full name.<br/>
Example: Sunday, Monday, …, Saturday (en_US); Sonntag, Montag, …, Samstag (de_DE)</td></tr>

<tr><th align='left'>%w</th><td> - Weekday as a decimal number, where 0 is Sunday and 6 is Saturday.<br/>
Example: 0, 1, …, 6</td></tr>

<tr><th align='left'>%d</th><td> - Day of the month as a zero-padded decimal number.<br/>
Example: 01, 02, …, 31</td></tr>

<tr><th align='left'>%b</th><td> - Month as locale’s abbreviated name.<br/>
Example: Jan, Feb, …, Dec (en_US); Jan, Feb, …, Dez (de_DE)</td></tr>

<tr><th align='left'>%B</th><td> - Month as locale’s full name.<br/>
Example: January, February, …, December (en_US); Januar, Februar, …, Dezember (de_DE)</td></tr>

<tr><th align='left'>%m</th><td> - Month as a zero-padded decimal number.<br/>
Example: 01, 02, …, 12</td></tr>

<tr><th align='left'>%y</th><td> - Year without century as a zero-padded decimal number.<br/>
Example: 00, 01, …, 99</td></tr>

<tr><th align='left'>%Y</th><td> - Year with century as a decimal number.<br/>
Example: 0001, 0002, …, 2013, 2014, …, 9998, 9999</td></tr>

<tr><th align='left'>%H</th><td> - Hour (24-hour clock) as a zero-padded decimal number.<br/>
Example: 00, 01, …, 23</td></tr>

<tr><th align='left'>%I</th><td> - Hour (12-hour clock) as a zero-padded decimal number.<br/>
Example: 01, 02, …, 12</td></tr>

<tr><th align='left'>%p</th><td> - Locale’s equivalent of either AM or PM.<br/>
Example: AM, PM (en_US); am, pm (de_DE)</td></tr>

<tr><th align='left'>%M</th><td> - Minute as a zero-padded decimal number.<br/>
Example: 00, 01, …, 59</td></tr>

<tr><th align='left'>%S</th><td> - Second as a zero-padded decimal number.<br/>
Example: 00, 01, …, 59</td></tr>

<tr><th align='left'>%f</th><td> - Microsecond as a decimal number, zero-padded to 6 digits.<br/>
Example: 000000, 000001, …, 999999</td></tr>

<tr><th align='left'>%z</th><td> - UTC offset in the form ±HHMM[SS[.ffffff]]<br/>
Example: +0000, -0400, +1030, +063415, -030712.345216</td></tr>

<tr><th align='left'>%Z</th><td> - Time zone name<br/>
Example: UTC, GMT</td></tr>

<tr><th align='left'>%j</th><td> - Day of the year as a zero-padded decimal number.<br/>
Example: 001, 002, …, 366</td></tr>

<tr><th align='left'>%U</th><td> - Week number of the year (Sunday as the first day of the week) as a zero-padded decimal number. All days in a new year preceding the first Sunday are considered to be in week 0.<br/>
Example: 00, 01, …, 53</td></tr>

<tr><th align='left'>%W</th><td> - Week number of the year (Monday as the first day of the week) as a zero-padded decimal number. All days in a new year preceding the first Monday are considered to be in week 0.<br/>
Example: 00, 01, …, 53</td></tr>

<tr><th align='left'>%%</th><td> - A literal '%' character.</td></tr>
</table>"""


def add_tip(prop, text: str):
    """
    Long explanations go into the tooltip: a long label widens OBS's whole label column and squeezes the controls.
    """
    obs.obs_property_set_long_description(prop, text)
    return prop


def setup_clip_paths_settings(group_obj):
    # ----- Clips base path -----
    base_path_prop = obs.obs_properties_add_path(
        props=group_obj,
        name=PN.PROP_CLIPS_BASE_PATH,
        description="Base path for clips",
        type=obs.OBS_PATH_DIRECTORY,
        filter=None,
        default_path=str(get_base_path())
    )

    t = obs.obs_properties_add_text(
        props=group_obj,
        name=PN.TXT_CLIPS_BASE_PATH_WARNING,
        description="The path must be on the same disk as the path for OBS records "
                    "(File -> Settings -> Output -> Recording -> Recording Path).\n"
                    "Otherwise, the script will not be able to move the clip to the correct folder.",
        type=obs.OBS_TEXT_INFO
    )

    obs.obs_property_text_set_info_type(t, obs.OBS_TEXT_INFO_WARNING)

    # ----- Clip naming mode -----
    clip_naming_mode_prop = obs.obs_properties_add_list(
        props=group_obj,
        name=PN.PROP_CLIPS_NAMING_MODE,
        description="Clip name based on",
        type=obs.OBS_COMBO_TYPE_RADIO,
        format=obs.OBS_COMBO_FORMAT_INT
    )
    obs.obs_property_list_add_int(
        p=clip_naming_mode_prop,
        name="the name of an active app (.exe file name) at the moment of clip saving;",
        val=ClipNamingModes.CURRENT_PROCESS.value
    )
    obs.obs_property_list_add_int(
        p=clip_naming_mode_prop,
        name="the name of an app (.exe file name) that was active most of the time during the clip recording;",
        val=ClipNamingModes.MOST_RECORDED_PROCESS.value
    )
    obs.obs_property_list_add_int(
        p=clip_naming_mode_prop,
        name="the name of the current scene;",
        val=ClipNamingModes.CURRENT_SCENE.value
    )

    # ----- Hotkeys -----
    add_tip(obs.obs_properties_add_bool(
        props=group_obj,
        name=PN.PROP_CLIPS_ENABLE_HOTKEYS,
        description="Enable naming mode hotkeys",
    ), "Lets the hotkeys set in File -> Settings -> Hotkeys save a clip with a specific naming mode.")

    t = obs.obs_properties_add_text(
        props=group_obj,
        name=PN.TXT_CLIPS_HOTKEY_TIP,
        description="You can set up hotkeys for each mode in File -> Settings -> Hotkeys",
        type=obs.OBS_TEXT_INFO
    )
    obs.obs_property_text_set_info_type(t, obs.OBS_TEXT_INFO_WARNING)

    # ----- Game names -----
    add_tip(obs.obs_properties_add_bool(
        props=group_obj,
        name=PN.PROP_CLIPS_DETECT_GAME_NAMES,
        description="Use game names instead of .exe names",
    ), "Reads the install records of Steam, Epic Games and GOG once, when the script loads.")
    add_tip(obs.obs_properties_add_bool(
        props=group_obj,
        name=PN.PROP_CLIPS_DETECT_WINDOWS_PROGRAMS,
        description="Also use installed programs from Windows",
    ), "Adds the Windows installed-programs list, which the EA app, Ubisoft Connect, Battle.net, Riot, Rockstar, "
       "Wargaming, HoYoPlay... fill in for their games. May contain non-game apps.")
    obs.obs_properties_add_text(
        props=group_obj,
        name=PN.TXT_CLIPS_GAME_NAMES_DESC,
        description="Games are recognised by their install folder, so any .exe inside it gets the game's name "
                    "(e.g. project8.exe -> Deadlock). Your aliases still take priority. "
                    "Anything not found keeps its .exe name: add an alias for it.",
        type=obs.OBS_TEXT_INFO
    )
    obs.obs_properties_add_text(
        props=group_obj,
        name=PN.TXT_CLIPS_GAME_NAMES_FOUND,
        description=GAME_INDEX_CACHE.describe(),
        type=obs.OBS_TEXT_INFO
    )
    obs.obs_properties_add_button(
        group_obj,
        PN.BTN_CLIPS_RESCAN_GAMES,
        "Rescan installed games",
        rescan_games_callback,
    )

    # ----- Keep the game's name -----
    add_tip(obs.obs_properties_add_bool(
        props=group_obj,
        name=PN.PROP_STICKY_GAME_ENABLE,
        description="Keep the game's name after switching away",
    ), "When the active window is not a game at the moment of saving (browser, Explorer...), a game you have played "
       "for the time below that is still running names the clip. Uses the game list above: games it doesn't "
       "know are not tracked. Browsers, Explorer and launchers are never counted as games.")
    add_tip(obs.obs_properties_add_int(
        props=group_obj,
        name=PN.PROP_STICKY_GAME_MINUTES,
        description="...after playing for (min)",
        min=1, max=600, step=1
    ), "Time the game has been the active window. A game that has not been active for 2 hours stops counting.")

    # ----- Clip file name format -----
    use_template_prop = add_tip(obs.obs_properties_add_bool(
        props=group_obj,
        name=PN.PROP_CLIPS_USE_TEMPLATE,
        description="Use file name template",
    ), "Off: the clip keeps the file name OBS gave it.")

    filename_format_prop = obs.obs_properties_add_text(
        props=group_obj,
        name=PN.PROP_CLIPS_FILENAME_TEMPLATE,
        description="File name format",
        type=obs.OBS_TEXT_DEFAULT
    )
    obs.obs_property_set_long_description(
        filename_format_prop,
        variables_tip)

    t = obs.obs_properties_add_text(
        props=group_obj,
        name=PN.TXT_CLIPS_FILENAME_TEMPLATE_ERR,
        description="<font color=\"red\"><pre> Invalid format!</pre></font>",
        type=obs.OBS_TEXT_INFO
    )
    obs.obs_property_set_visible(t, False)

    use_template = obs.obs_data_get_bool(VARIABLES.script_settings, PN.PROP_CLIPS_USE_TEMPLATE)
    obs.obs_property_set_visible(filename_format_prop, use_template)

    # ----- Replace OBS's file name prefix -----
    add_tip(obs.obs_properties_add_bool(
        props=group_obj,
        name=PN.PROP_CLIPS_REPLACE_PREFIX,
        description="Replace OBS name prefix with clip name",
    ), "Keeps OBS's file name but replaces its beginning (e.g. \"Replay\") with the clip name. "
       "Ignored while the file name template is used.")
    add_tip(obs.obs_properties_add_text(
        props=group_obj,
        name=PN.PROP_CLIPS_PREFIX_TO_REPLACE,
        description="Prefix to replace",
        type=obs.OBS_TEXT_DEFAULT
    ), "Your OBS Replay Buffer Filename Prefix (Settings -> Advanced -> Recording).")

    # ----- Save to folders checkbox -----
    obs.obs_properties_add_bool(
        props=group_obj,
        name=PN.PROP_CLIPS_SAVE_TO_FOLDER,
        description="Sort clips into folders",
    )

    # ----- Create links -----
    create_links_prop = obs.obs_properties_add_bool(
        props=group_obj,
        name=PN.PROP_CLIPS_CREATE_LINKS,
        description="Create hard links for clips",
    )

    links_path_prop = obs.obs_properties_add_path(
        props=group_obj,
        name=PN.PROP_CLIPS_LINKS_FOLDER_PATH,
        description="Links folder",
        type=obs.OBS_PATH_DIRECTORY,
        filter=None,
        default_path=str(get_base_path())
    )
    links_path_warn = obs.obs_properties_add_text(
        props=group_obj,
        name=PN.TXT_CLIPS_LINKS_FOLDER_PATH_WARNING,
        description="The path must be on the same disk as the path for OBS records "
                    "(File -> Settings -> Output -> Recording -> Recording Path).\n"
                    "Otherwise, the script will not be able to create link to the file.",
        type=obs.OBS_TEXT_INFO
    )
    obs.obs_property_text_set_info_type(links_path_warn, obs.OBS_TEXT_INFO_WARNING)

    obs.obs_property_set_visible(links_path_prop,
                                 obs.obs_data_get_bool(VARIABLES.script_settings,
                                                       PN.PROP_CLIPS_CREATE_LINKS))
    obs.obs_property_set_visible(links_path_warn,
                                 obs.obs_data_get_bool(VARIABLES.script_settings,
                                                       PN.PROP_CLIPS_CREATE_LINKS))

    # ----- Callbacks -----
    obs.obs_property_set_modified_callback(base_path_prop, check_base_path_callback)
    obs.obs_property_set_modified_callback(filename_format_prop, check_filename_template_callback)
    obs.obs_property_set_modified_callback(use_template_prop, update_template_visibility)
    obs.obs_property_set_modified_callback(create_links_prop, update_links_path_prop_visibility)
    obs.obs_property_set_modified_callback(links_path_prop, check_clips_links_folder_path_callback)


def setup_video_paths_settings(group_obj):
    # ----- Video name condition -----
    filename_condition = obs.obs_properties_add_list(
        props=group_obj,
        name=PN.PROP_VIDEOS_NAMING_MODE,
        description="Video name based on",
        type=obs.OBS_COMBO_TYPE_RADIO,
        format=obs.OBS_COMBO_FORMAT_INT
    )
    obs.obs_property_list_add_int(
        p=filename_condition,
        name="the name of an active app (.exe file name) at the moment of video saving",
        val=1
    )
    obs.obs_property_list_add_int(
        p=filename_condition,
        name="the name of an app (.exe file name) that was active most of the time during the video recording",
        val=2
    )
    obs.obs_property_list_add_int(
        p=filename_condition,
        name="the name of the current scene",
        val=3
    )

    t = obs.obs_properties_add_text(
        props=group_obj,
        name=PN.TXT_VIDEOS_HOTKEY_TIP,
        description="You can set up hotkeys for each mode in File -> Settings -> Hotkeys",
        type=obs.OBS_TEXT_INFO
    )
    obs.obs_property_text_set_info_type(t, obs.OBS_TEXT_INFO_WARNING)

    # ----- Video file name format -----
    filename_format_prop = obs.obs_properties_add_text(
        props=group_obj,
        name=PN.PROP_VIDEOS_FILENAME_FORMAT,
        description="File name format",
        type=obs.OBS_TEXT_DEFAULT
    )
    obs.obs_property_set_long_description(
        filename_format_prop,
        variables_tip)

    t = obs.obs_properties_add_text(
        props=group_obj,
        name=PN.TXT_VIDEOS_FILENAME_FORMAT_ERR,
        description="<font color=\"red\"><pre> Invalid format!</pre></font>",
        type=obs.OBS_TEXT_INFO
    )
    obs.obs_property_set_visible(t, False)

    # ----- Save to folders checkbox -----
    obs.obs_properties_add_bool(
        props=group_obj,
        name=PN.PROP_VIDEOS_SAVE_TO_FOLDER,
        description="Create different folders for different video names",
    )

    # ----- Rename only if force mode -----
    obs.obs_properties_add_bool(
        props=group_obj,
        name=PN.PROP_VIDEOS_ONLY_FORCE_MODE,
        description="Rename and move the video only if it was saved using the script's hotkeys"
    )


def setup_notifications_settings(group_obj):
    t = obs.obs_properties_add_text(
        props=group_obj,
        name=PN.TXT_NOTIFY_DEFAULT_SOUND_TIP,
        description="Pick your own .wav file, or leave the path empty to use the built-in sound.",
        type=obs.OBS_TEXT_INFO
    )
    obs.obs_property_text_set_info_type(t, obs.OBS_TEXT_INFO_WARNING)

    notification_success_prop = obs.obs_properties_add_bool(
        props=group_obj,
        name=PN.PROP_NOTIFY_CLIPS_ON_SUCCESS,
        description="On success"
    )
    success_path_prop = obs.obs_properties_add_path(
        props=group_obj,
        name=PN.PROP_NOTIFY_CLIPS_ON_SUCCESS_PATH,
        description="",
        type=obs.OBS_PATH_FILE,
        filter=None,
        default_path="C:\\"
    )

    notification_failure_prop = obs.obs_properties_add_bool(
        props=group_obj,
        name=PN.PROP_NOTIFY_CLIPS_ON_FAILURE,
        description="On failure"
    )
    failure_path_prop = obs.obs_properties_add_path(
        props=group_obj,
        name=PN.PROP_NOTIFY_CLIPS_ON_FAILURE_PATH,
        description="",
        type=obs.OBS_PATH_FILE,
        filter=None,
        default_path="C:\\"
    )

    obs.obs_properties_add_button(group_obj, PN.BTN_NOTIFY_TEST_SUCCESS, "Play the success sound",
                                  play_success_sound_callback)
    obs.obs_properties_add_button(group_obj, PN.BTN_NOTIFY_TEST_FAILURE, "Play the failure sound",
                                  play_failure_sound_callback)

    obs.obs_property_set_visible(success_path_prop,
                                 obs.obs_data_get_bool(VARIABLES.script_settings, PN.PROP_NOTIFY_CLIPS_ON_SUCCESS))
    obs.obs_property_set_visible(failure_path_prop,
                                 obs.obs_data_get_bool(VARIABLES.script_settings, PN.PROP_NOTIFY_CLIPS_ON_FAILURE))

    # ----- Callbacks ------
    obs.obs_property_set_modified_callback(notification_success_prop, update_notifications_menu_callback)
    obs.obs_property_set_modified_callback(notification_failure_prop, update_notifications_menu_callback)


def setup_popup_notification_settings(group_obj):
    obs.obs_properties_add_bool(
        props=group_obj,
        name=PN.PROP_POPUP_CLIPS_ON_SUCCESS,
        description="On success"
    )

    obs.obs_properties_add_bool(
        props=group_obj,
        name=PN.PROP_POPUP_CLIPS_ON_FAILURE,
        description="On failure"
    )

    popup_path_type = obs.obs_properties_add_list(
        props=group_obj,
        name=PN.PROP_POPUP_PATH_DISPLAY_MODE,
        description="Show",
        type=obs.OBS_COMBO_TYPE_RADIO,
        format=obs.OBS_COMBO_FORMAT_INT
    )
    obs.obs_property_list_add_int(
        p=popup_path_type,
        name="full path",
        val=PopupPathDisplayModes.FULL_PATH.value
    )
    obs.obs_property_list_add_int(
        p=popup_path_type,
        name="folder and file name",
        val=PopupPathDisplayModes.FOLDER_AND_FILE.value
    )
    obs.obs_property_list_add_int(
        p=popup_path_type,
        name="just folder",
        val=PopupPathDisplayModes.JUST_FOLDER.value
    )

    obs.obs_property_list_add_int(
        p=popup_path_type,
        name="just file name",
        val=PopupPathDisplayModes.JUST_FILE.value
    )

    # ----- Theme -----
    theme_prop = obs.obs_properties_add_list(
        props=group_obj,
        name=PN.PROP_POPUP_THEME,
        description="Theme",
        type=obs.OBS_COMBO_TYPE_LIST,
        format=obs.OBS_COMBO_FORMAT_STRING
    )
    for theme_id, (label, _) in POPUP_THEMES.items():
        obs.obs_property_list_add_string(theme_prop, label, theme_id)
    obs.obs_property_list_add_string(theme_prop, "Custom colors", CUSTOM_THEME_ID)

    custom_names = []
    for name, label in ((PN.PROP_POPUP_CUSTOM_BG, "Background"),
                        (PN.PROP_POPUP_CUSTOM_TEXT, "Message text"),
                        (PN.PROP_POPUP_CUSTOM_SUCCESS, "Success accent"),
                        (PN.PROP_POPUP_CUSTOM_FAILURE, "Failure accent")):
        obs.obs_properties_add_text(group_obj, name, label, obs.OBS_TEXT_DEFAULT)
        custom_names.append(name)
    obs.obs_properties_add_text(
        props=group_obj,
        name=PN.TXT_POPUP_CUSTOM_HINT,
        description="Colors are written as #RRGGBB. An invalid value falls back to the default theme's color.",
        type=obs.OBS_TEXT_INFO
    )

    is_custom = obs.obs_data_get_string(VARIABLES.script_settings, PN.PROP_POPUP_THEME) == CUSTOM_THEME_ID
    for name in custom_names + [PN.TXT_POPUP_CUSTOM_HINT]:
        obs.obs_property_set_visible(obs.obs_properties_get(group_obj, name), is_custom)
    obs.obs_property_set_modified_callback(theme_prop, update_popup_theme_visibility)

    obs.obs_properties_add_button(group_obj, PN.BTN_POPUP_PREVIEW_SUCCESS, "Preview: clip saved",
                                  preview_popup_success_callback)
    obs.obs_properties_add_button(group_obj, PN.BTN_POPUP_PREVIEW_FAILURE, "Preview: clip not saved",
                                  preview_popup_failure_callback)


def setup_aliases_settings(group_obj):
    add_tip(obs.obs_properties_add_bool(
        props=group_obj,
        name=PN.PROP_CLIPS_USE_ALIASES,
        description="Use aliases",
    ), "Off: clips are named after the .exe or the game, and the list below is ignored.")

    obs.obs_properties_add_text(
        props=group_obj,
        name=PN.TXT_ALIASES_DESC,
        description="Executable (.exe) files often have names that don't match the actual game title "
                    "(e.g., the game is called Deadlock, but the .exe file is named project8.exe)."
                    "You can create an alias for the executable file or folder. "
                    "Smart Replays will use this alias for renaming, rather than the .exe file name. "
                    "A line starting with title: matches the window title instead, e.g. "
                    "title: Minecraft > Minecraft (for programs like javaw.exe).",
        type=obs.OBS_TEXT_INFO
    )

    err_text_1 = obs.obs_properties_add_text(
        props=group_obj,
        name=PN.TXT_ALIASES_INVALID_CHARACTERS,
        description="""
    <div style="font-size: 14px">
    <span style="color: red">Invalid path or clip name value.<br></span>
    <span style="color: orange">Clip name cannot contain <code style="color: cyan">&lt; &gt; / \\ | * ? : " %</code> characters.<br>
    Path cannot contain <code style="color: cyan">&lt; &gt; | * ? " %</code> characters.</span>
    </div>
    """,
        type=obs.OBS_TEXT_INFO
    )

    err_text_2 = obs.obs_properties_add_text(
        props=group_obj,
        name=PN.TXT_ALIASES_PATH_EXISTS,
        description="""<div style="font-size: 14px; color: red">This path has already been added to the list.</div>""",
        type=obs.OBS_TEXT_INFO
    )

    err_text_3 = obs.obs_properties_add_text(
        props=group_obj,
        name=PN.TXT_ALIASES_INVALID_FORMAT,
        description="""
    <div style="font-size: 14px">
    <span style="color: red">Invalid format.<br></span>
    <span style="color: orange">Required format: DISK:\\path\\to\\folder\\or\\executable > ClipName<br>
    or: title: part of the window title > ClipName<br></span>
    <span style="color: lightgreen">Example: C:\\Program Files\\Minecraft > Minecraft</span>
    </div>""",
        type=obs.OBS_TEXT_INFO
    )

    obs.obs_property_set_visible(err_text_1, False)
    obs.obs_property_set_visible(err_text_2, False)
    obs.obs_property_set_visible(err_text_3, False)

    aliases_list = obs.obs_properties_add_editable_list(
        props=group_obj,
        name=PN.PROP_ALIASES_LIST,
        description="",
        type=obs.OBS_EDITABLE_LIST_TYPE_STRINGS,
        filter=None,
        default_path=None
    )

    t = obs.obs_properties_add_text(
        props=group_obj,
        name="temp",
        description="Format:  DISK:\\path\\to\\folder\\or\\executable > ClipName\n"
                    f"Example: {sys.executable} > OBS",
        type=obs.OBS_TEXT_INFO
    )
    obs.obs_property_text_set_info_type(t, obs.OBS_TEXT_INFO_WARNING)

    obs.obs_properties_add_path(
        props=group_obj,
        name=PN.PROP_ALIASES_IMPORT_PATH,
        description="",
        type=obs.OBS_PATH_FILE,
        filter=None,
        default_path="C:\\"
    )

    obs.obs_properties_add_button(
        group_obj,
        PN.BTN_ALIASES_IMPORT,
        "Import aliases",
        import_aliases_from_json_callback,
    )

    obs.obs_properties_add_path(
        props=group_obj,
        name=PN.PROP_ALIASES_EXPORT_PATH,
        description="",
        type=obs.OBS_PATH_DIRECTORY,
        filter=None,
        default_path="C:\\"
    )

    obs.obs_properties_add_button(
        group_obj,
        PN.BTN_ALIASES_EXPORT,
        "Export aliases",
        export_aliases_to_json_callback,
    )

    # ----- Callbacks -----
    obs.obs_property_set_modified_callback(aliases_list, update_aliases_callback)


def setup_cleanup_settings(group_obj):
    obs.obs_properties_add_text(
        props=group_obj,
        name=PN.TXT_CLEANUP_DESC,
        description="Deletes old clips saved by this script (only those: a clip is remembered from the moment "
                    "it is saved while this group is checked). Runs in the background, at most once an hour. "
                    "Start with Dry run: it only writes into the Script Log what would be deleted.",
        type=obs.OBS_TEXT_INFO
    )
    add_tip(obs.obs_properties_add_int(
        props=group_obj,
        name=PN.PROP_CLEANUP_MAX_AGE_DAYS,
        description="Delete clips older than (days)",
        min=0, max=3650, step=1
    ), "0 = don't delete by age.")
    add_tip(obs.obs_properties_add_int(
        props=group_obj,
        name=PN.PROP_CLEANUP_MAX_SIZE_GB,
        description="Keep at most (GB)",
        min=0, max=100000, step=1
    ), "0 = no size limit. The oldest clips are deleted first. Clips saved in the last hour are never deleted.")

    mode_prop = obs.obs_properties_add_list(
        props=group_obj,
        name=PN.PROP_CLEANUP_MODE,
        description="Action",
        type=obs.OBS_COMBO_TYPE_LIST,
        format=obs.OBS_COMBO_FORMAT_INT
    )
    obs.obs_property_list_add_int(mode_prop, "Dry run (log only)", CleanupModes.DRY_RUN.value)
    obs.obs_property_list_add_int(mode_prop, "Delete permanently", CleanupModes.DELETE.value)

    obs.obs_properties_add_button(group_obj, PN.BTN_CLEANUP_RUN_NOW, "Run cleanup now", run_cleanup_now_callback)


def setup_other_settings(group_obj):
    # ----- Last clip hotkey -----
    add_tip(obs.obs_properties_add_bool(
        props=group_obj,
        name=PN.PROP_LASTCLIP_ENABLE,
        description="Enable the last clip hotkey",
    ), "Set the hotkey in File -> Settings -> Hotkeys: \"[Smart Replays] Copy / open the last clip\".")
    last_clip_action = obs.obs_properties_add_list(
        props=group_obj,
        name=PN.PROP_LASTCLIP_ACTION,
        description="Last clip action",
        type=obs.OBS_COMBO_TYPE_LIST,
        format=obs.OBS_COMBO_FORMAT_INT
    )
    add_tip(last_clip_action, "Showing or opening is skipped while a fullscreen window is active: "
                              "it would minimize the game. Copying to the clipboard has no such limit.")
    obs.obs_property_list_add_int(last_clip_action, "Copy the file to the clipboard", LastClipActions.COPY_TO_CLIPBOARD.value)
    obs.obs_property_list_add_int(last_clip_action, "Show it in Explorer", LastClipActions.REVEAL_IN_EXPLORER.value)
    obs.obs_property_list_add_int(last_clip_action, "Open it in the default player", LastClipActions.OPEN_FILE.value)


    obs.obs_properties_add_text(
        props=group_obj,
        name=PN.TXT_RESTART_BUFFER_LOOP,
        description="""If replay buffering runs too long without a restart, saving clips may become slow, and bugs can occur (thanks, OBS).
It's recommended to restart it every 1-2 hours (3600-7200 seconds). Before restarting, the script checks OBS's max clip length and detects keyboard or mouse input. If input is detected, the restart is delayed by the max clip length; otherwise, it proceeds immediately.
To disable scheduled restarts, set the value to 0.""",
        type=obs.OBS_TEXT_INFO
    )

    obs.obs_properties_add_int(
        props=group_obj,
        name=PN.PROP_RESTART_BUFFER_LOOP,
        description="Restart every (s)",
        min=0, max=7200,
        step=10
    )

    obs.obs_properties_add_bool(
        props=group_obj,
        name=PN.PROP_RESTART_BUFFER,
        description="Restart replay buffer after clip saving"
    )


def script_properties():
    p = obs.obs_properties_create()  # main properties object

    # ----- Ungrouped properties -----
    # Updates text
    t = obs.obs_properties_add_text(p, 'check_updates', 'New update available', obs.OBS_TEXT_INFO)
    obs.obs_property_set_visible(t, VARIABLES.update_available)

    # Like btn
    obs.obs_properties_add_button(
        p,
        "like_btn",
        "🌟 Like this script? Star it! 🌟",
        open_github_callback
    )

    # ----- Groups -----
    clip_path_gr = obs.obs_properties_create()
    # video_path_gr = obs.obs_properties_create()  # todo: for future updates
    notification_gr = obs.obs_properties_create()
    popup_gr = obs.obs_properties_create()
    aliases_gr = obs.obs_properties_create()
    cleanup_gr = obs.obs_properties_create()
    other_gr = obs.obs_properties_create()

    obs.obs_properties_add_group(p, PN.GR_CLIPS_PATH_SETTINGS, "Clip path settings", obs.OBS_GROUP_NORMAL, clip_path_gr)
    # obs.obs_properties_add_group(p, PN.GR_VIDEOS_PATH_SETTINGS, "Video path settings", obs.OBS_GROUP_NORMAL, video_path_gr)   # todo: for future updates
    obs.obs_properties_add_group(p, PN.GR_SOUND_NOTIFICATION_SETTINGS, "Sound notifications", obs.OBS_GROUP_CHECKABLE, notification_gr)
    obs.obs_properties_add_group(p, PN.GR_POPUP_NOTIFICATION_SETTINGS, "Popup notifications", obs.OBS_GROUP_CHECKABLE, popup_gr)
    obs.obs_properties_add_group(p, PN.GR_ALIASES_SETTINGS, "Aliases", obs.OBS_GROUP_NORMAL, aliases_gr)
    obs.obs_properties_add_group(p, PN.GR_CLEANUP_SETTINGS, "Clip cleanup", obs.OBS_GROUP_CHECKABLE, cleanup_gr)
    obs.obs_properties_add_group(p, PN.GR_OTHER_SETTINGS, "Other", obs.OBS_GROUP_NORMAL, other_gr)

    # ------ Setup properties ------
    setup_clip_paths_settings(clip_path_gr)
    # setup_video_paths_settings(video_path_gr)   # todo: for future updates
    setup_notifications_settings(notification_gr)
    setup_popup_notification_settings(popup_gr)
    setup_aliases_settings(aliases_gr)
    setup_cleanup_settings(cleanup_gr)
    setup_other_settings(other_gr)

    return p


# -------------------- properties_callbacks.py --------------------
# All UI callbacks have the same parameters:
# p: properties object (controls the properties UI)
# prop: property that changed
# data: script settings
# Usually I don't use `data`, cuz we have script_settings global variable.
def open_github_callback(*args):
    webbrowser.open("https://github.com/qvvonk/smart_replays", 1)


def update_aliases_callback(p, prop, data):
    """
    Checks the list of aliases and updates aliases menu (shows / hides error texts).
    """
    invalid_format_err_text = obs.obs_properties_get(p, PN.TXT_ALIASES_INVALID_FORMAT)
    invalid_chars_err_text = obs.obs_properties_get(p, PN.TXT_ALIASES_INVALID_CHARACTERS)
    path_exists_err_text = obs.obs_properties_get(p, PN.TXT_ALIASES_PATH_EXISTS)

    settings_json: dict = json.loads(obs.obs_data_get_json(data))
    if not settings_json:
        return False

    try:
        load_aliases(settings_json)
        obs.obs_property_set_visible(invalid_format_err_text, False)
        obs.obs_property_set_visible(invalid_chars_err_text, False)
        obs.obs_property_set_visible(path_exists_err_text, False)
        return True

    except AliasInvalidCharacters as e:
        obs.obs_property_set_visible(invalid_format_err_text, False)
        obs.obs_property_set_visible(invalid_chars_err_text, True)
        obs.obs_property_set_visible(path_exists_err_text, False)
        index = e.index

    except AliasInvalidFormat as e:
        obs.obs_property_set_visible(invalid_format_err_text, True)
        obs.obs_property_set_visible(invalid_chars_err_text, False)
        obs.obs_property_set_visible(path_exists_err_text, False)
        index = e.index

    except AliasPathAlreadyExists as e:
        obs.obs_property_set_visible(invalid_format_err_text, False)
        obs.obs_property_set_visible(invalid_chars_err_text, False)
        obs.obs_property_set_visible(path_exists_err_text, True)
        index = e.index

    except AliasParsingError as e:
        index = e.index

    # If error in parsing
    settings_json[PN.PROP_ALIASES_LIST].pop(index)
    new_aliases_array = obs.obs_data_array_create()

    for index, alias in enumerate(settings_json[PN.PROP_ALIASES_LIST]):
        alias_data = obs.obs_data_create_from_json(json.dumps(alias))
        obs.obs_data_array_insert(new_aliases_array, index, alias_data)

    obs.obs_data_set_array(data, PN.PROP_ALIASES_LIST, new_aliases_array)
    obs.obs_data_array_release(new_aliases_array)
    return True


def check_filename_template_callback(p, prop, data):
    """
    Checks filename template.
    If template is invalid, shows warning.
    """
    error_text = obs.obs_properties_get(p, PN.TXT_CLIPS_FILENAME_TEMPLATE_ERR)

    try:
        gen_filename("clipname", obs.obs_data_get_string(data, PN.PROP_CLIPS_FILENAME_TEMPLATE))
        obs.obs_property_set_visible(error_text, False)
    except:
        obs.obs_property_set_visible(error_text, True)
    return True


def update_template_visibility(p, prop, data):
    """
    Shows the file name template field only while "Use file name template" is checked.
    """
    use_template = obs.obs_data_get_bool(data, PN.PROP_CLIPS_USE_TEMPLATE)
    obs.obs_property_set_visible(obs.obs_properties_get(p, PN.PROP_CLIPS_FILENAME_TEMPLATE), use_template)
    if not use_template:
        obs.obs_property_set_visible(obs.obs_properties_get(p, PN.TXT_CLIPS_FILENAME_TEMPLATE_ERR), False)
    else:
        check_filename_template_callback(p, prop, data)
    return True


def rescan_games_callback(p, prop):
    """
    Re-reads the installed games from Steam / Epic Games / GOG and shows how many were found.
    """
    GAME_INDEX_CACHE.configure(obs.obs_data_get_bool(VARIABLES.script_settings, PN.PROP_CLIPS_DETECT_WINDOWS_PROGRAMS))
    GAME_INDEX_CACHE.get(force=True)
    obs.obs_property_set_description(obs.obs_properties_get(p, PN.TXT_CLIPS_GAME_NAMES_FOUND),
                                     GAME_INDEX_CACHE.describe())
    return True


def run_cleanup_now_callback(*args):
    """
    "Run cleanup now" button: runs the clip cleanup once with the current settings (see the log).
    """
    if not maybe_start_cleanup(force=True):
        print("The clip cleanup is already running.")
    return False


def play_success_sound_callback(*args):
    play_notification_sound(True)
    return False


def play_failure_sound_callback(*args):
    play_notification_sound(False)
    return False


def update_popup_theme_visibility(p, prop, data):
    """
    Shows the custom color fields only for the "Custom" popup theme.
    """
    is_custom = obs.obs_data_get_string(data, PN.PROP_POPUP_THEME) == CUSTOM_THEME_ID
    for name in (PN.PROP_POPUP_CUSTOM_BG, PN.PROP_POPUP_CUSTOM_TEXT, PN.PROP_POPUP_CUSTOM_SUCCESS,
                 PN.PROP_POPUP_CUSTOM_FAILURE, PN.TXT_POPUP_CUSTOM_HINT):
        obs.obs_property_set_visible(obs.obs_properties_get(p, name), is_custom)
    return True


def preview_popup_success_callback(*args):
    show_popup("Clip saved", "Clip saved to C:\\Videos\\Some Game\\Some Game_01.01.2025_12-00-00.mp4", True)
    return False


def preview_popup_failure_callback(*args):
    show_popup("Clip not saved", "More in the logs.", False)
    return False


def update_links_path_prop_visibility(p, prop, data):
    path_prop = obs.obs_properties_get(p, PN.PROP_CLIPS_LINKS_FOLDER_PATH)
    path_warn_prop = obs.obs_properties_get(p, PN.TXT_CLIPS_LINKS_FOLDER_PATH_WARNING)
    is_visible = obs.obs_data_get_bool(data, obs.obs_property_name(prop))

    obs.obs_property_set_visible(path_prop, is_visible)
    obs.obs_property_set_visible(path_warn_prop, is_visible)
    return True


def check_clips_links_folder_path_callback(p, prop, data):
    """
    Checks clips links folder path is in the same disk as OBS recordings path.
    If it's not - sets OBS records path as base path for clips + '_links' and shows warning.
    """
    warn_text = obs.obs_properties_get(p, PN.TXT_CLIPS_LINKS_FOLDER_PATH_WARNING)

    obs_records_path = Path(get_base_path())
    curr_path = Path(obs.obs_data_get_string(data, PN.PROP_CLIPS_LINKS_FOLDER_PATH))

    if not len(curr_path.parts) or obs_records_path.parts[0] == curr_path.parts[0]:
        obs.obs_property_text_set_info_type(warn_text, obs.OBS_TEXT_INFO_WARNING)
    else:
        obs.obs_property_text_set_info_type(warn_text, obs.OBS_TEXT_INFO_ERROR)
        obs.obs_data_set_string(data,
                                PN.PROP_CLIPS_LINKS_FOLDER_PATH,
                                str(obs_records_path / '_links'))
    return True


def update_notifications_menu_callback(p, prop, data):
    """
    Updates notifications settings menu.
    If notification is enabled, shows path widget.
    """
    success_path_prop = obs.obs_properties_get(p, PN.PROP_NOTIFY_CLIPS_ON_SUCCESS_PATH)
    failure_path_prop = obs.obs_properties_get(p, PN.PROP_NOTIFY_CLIPS_ON_FAILURE_PATH)

    on_success = obs.obs_data_get_bool(data, PN.PROP_NOTIFY_CLIPS_ON_SUCCESS)
    on_failure = obs.obs_data_get_bool(data, PN.PROP_NOTIFY_CLIPS_ON_FAILURE)

    obs.obs_property_set_visible(success_path_prop, on_success)
    obs.obs_property_set_visible(failure_path_prop, on_failure)
    return True


def check_base_path_callback(p, prop, data):
    """
    Checks base path is in the same disk as OBS recordings path.
    If it's not - sets OBS records path as base path for clips and shows warning.
    """
    warn_text = obs.obs_properties_get(p, PN.TXT_CLIPS_BASE_PATH_WARNING)

    obs_records_path = Path(get_base_path())
    curr_path = Path(obs.obs_data_get_string(data, PN.PROP_CLIPS_BASE_PATH))

    if not len(curr_path.parts) or obs_records_path.parts[0] == curr_path.parts[0]:
        obs.obs_property_text_set_info_type(warn_text, obs.OBS_TEXT_INFO_WARNING)
    else:
        obs.obs_property_text_set_info_type(warn_text, obs.OBS_TEXT_INFO_ERROR)
        obs.obs_data_set_string(data, PN.PROP_CLIPS_BASE_PATH, str(obs_records_path))
        print("WARN")
    return True


def import_aliases_from_json_callback(*args):
    """
    Imports aliases from JSON file.
    """
    path = obs.obs_data_get_string(VARIABLES.script_settings, PN.PROP_ALIASES_IMPORT_PATH)
    if not path or not os.path.exists(path) or not os.path.isfile(path):
        return False

    with open(path, "r") as f:
        data = f.read()

    try:
        data = json.loads(data)
    except:
        return False

    arr = obs.obs_data_array_create()
    for index, i in enumerate(data):
        item = obs.obs_data_create_from_json(json.dumps(i))
        obs.obs_data_array_insert(arr, index, item)

    obs.obs_data_set_array(VARIABLES.script_settings, PN.PROP_ALIASES_LIST, arr)
    return True


def export_aliases_to_json_callback(*args):
    """
    Exports aliases to JSON file.
    """
    path = obs.obs_data_get_string(VARIABLES.script_settings, PN.PROP_ALIASES_EXPORT_PATH)
    if not path or not os.path.exists(path) or not os.path.isdir(path):
        return False

    aliases_dict = json.loads(obs.obs_data_get_last_json(VARIABLES.script_settings))
    aliases_dict = aliases_dict.get(PN.PROP_ALIASES_LIST) or CONSTANTS.DEFAULT_ALIASES

    with open(os.path.join(path, "obs_smart_replays_aliases.json"), "w", encoding="utf-8") as f:
        f.write(json.dumps(aliases_dict, ensure_ascii=False))


# -------------------- tech.py --------------------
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


# -------------------- obs_related.py --------------------
def get_obs_config(section_name: str | None = None,
                   param_name: str | None = None,
                   value_type: type[str, int, bool, float] = str,
                   config_type: ConfigTypes = ConfigTypes.PROFILE):
    """
    Gets a value from OBS config.
    If the value is not set, it will use the default value. If there is no default value, it will return NULL.
    If section_name or param_name are not specified, returns OBS config obj.

    :param section_name: Section name. If not specified, returns the OBS config.
    :param param_name: Parameter name. If not specified, returns the OBS config.
    :param value_type: Type of value (str, int, bool, float).
    :param config_type: Which config search in? (global / profile / user (obs v31 or higher)
    """
    if config_type is ConfigTypes.PROFILE:
        cfg = obs.obs_frontend_get_profile_config()
    elif config_type is ConfigTypes.APP:
        cfg = obs.obs_frontend_get_global_config()
    else:
        if CONSTANTS.OBS_VERSION[0] < 31:
            cfg = obs.obs_frontend_get_global_config()
        else:
            cfg = obs.obs_frontend_get_user_config()

    if not section_name or not param_name:
        return cfg

    functions = {
        str: obs.config_get_string,
        int: obs.config_get_int,
        bool: obs.config_get_bool,
        float: obs.config_get_double
    }

    if value_type not in functions.keys():
        raise ValueError("Unsupported type.")

    return functions[value_type](cfg, section_name, param_name)


def get_last_replay_file_name() -> str:
    """
    Returns the last saved buffer file name.
    """
    replay_buffer = obs.obs_frontend_get_replay_buffer_output()
    cd = obs.calldata_create()
    proc_handler = obs.obs_output_get_proc_handler(replay_buffer)
    obs.proc_handler_call(proc_handler, 'get_last_replay', cd)
    path = obs.calldata_string(cd, 'path')
    obs.calldata_destroy(cd)
    obs.obs_output_release(replay_buffer)
    return path


def get_current_scene_name() -> str:
    """
    Returns the current OBS scene name.
    """
    current_scene = obs.obs_frontend_get_current_scene()
    name = obs.obs_source_get_name(current_scene)
    obs.obs_source_release(current_scene)
    return name


def get_replay_buffer_max_time() -> int:
    """
    Returns replay buffer max time from OBS config (in seconds).
    """
    config_mode = get_obs_config("Output", "Mode")
    if config_mode == "Simple":
        return get_obs_config("SimpleOutput", "RecRBTime", int)
    else:
        return get_obs_config("AdvOut", "RecRBTime", int)


def get_base_path(script_settings: Any | None = None) -> Path:
    """
    Returns the base path for clips, either from the script settings or OBS config.

    :param script_settings: Script config. If not provided, base path returns from OBS config.
    :return: The base path as a `Path` object.
    """
    if script_settings is not None:
        script_path = obs.obs_data_get_string(script_settings, PN.PROP_CLIPS_BASE_PATH)
        # If PN.PROP_CLIPS_BASE_PATH is not saved in the script config, then it has a default value,
        # which is the value from the OBS config.
        if script_path:
            return Path(script_path)

    config_mode = get_obs_config("Output", "Mode")
    if config_mode == "Simple":
        return Path(get_obs_config("SimpleOutput", "FilePath"))
    else:
        return Path(get_obs_config("AdvOut", "RecFilePath"))


def restart_replay_buffering():
    """
    Restarts replay buffering, obviously -_-
    """
    _print("Stopping replay buffering...")
    replay_output = obs.obs_frontend_get_replay_buffer_output()
    obs.obs_frontend_replay_buffer_stop()

    while not obs.obs_output_can_begin_data_capture(replay_output, 0):
        time.sleep(0.1)
    _print("Replay buffering stopped.")
    _print("Starting replay buffering...")
    obs.obs_frontend_replay_buffer_start()
    _print("Replay buffering started.")


# -------------------- script_helpers.py --------------------
def get_popup_theme() -> PopupTheme:
    """
    Returns the pop-up theme chosen in the script settings.
    """
    settings = VARIABLES.script_settings
    theme_id = obs.obs_data_get_string(settings, PN.PROP_POPUP_THEME) or DEFAULT_THEME_ID
    return resolve_popup_theme(theme_id,
                               obs.obs_data_get_string(settings, PN.PROP_POPUP_CUSTOM_BG),
                               obs.obs_data_get_string(settings, PN.PROP_POPUP_CUSTOM_TEXT),
                               obs.obs_data_get_string(settings, PN.PROP_POPUP_CUSTOM_SUCCESS),
                               obs.obs_data_get_string(settings, PN.PROP_POPUP_CUSTOM_FAILURE))


def show_popup(title: str, text: str, success: bool):
    """
    Shows a pop-up notification in the selected theme.
    The pop-up is a separate process (this script run as __main__): Tkinter can't live in the OBS process.
    """
    python_exe = os.path.join(get_obs_config("Python", "Path64bit", str, ConfigTypes.USER), "pythonw.exe")
    theme = get_popup_theme()
    accent = theme.success if success else theme.failure
    subprocess.Popen([python_exe, __file__, title, text, accent, theme_to_json(theme)])


def play_notification_sound(success: bool):
    """
    Plays the user's sound for success / failure, or the built-in one if no file is set or the file doesn't exist.
    """
    prop = PN.PROP_NOTIFY_CLIPS_ON_SUCCESS_PATH if success else PN.PROP_NOTIFY_CLIPS_ON_FAILURE_PATH
    custom_path = obs.obs_data_get_string(VARIABLES.script_settings, prop)
    try:
        path, is_default = pick_sound_file(custom_path, SOUND_SUCCESS if success else SOUND_FAILURE)
    except Exception:
        _print("Couldn't prepare the notification sound.")
        _print(traceback.format_exc())
        return

    if is_default and custom_path.strip():
        _print(f"Sound file {custom_path} doesn't exist. The built-in sound is used.")
    play_sound(path)


def notify(success: bool, clip_path: Path, path_display_mode: PopupPathDisplayModes):
    """
    Plays and shows success / failure notification if it's enabled in notifications settings.
    """
    sound_notifications = obs.obs_data_get_bool(VARIABLES.script_settings, PN.GR_SOUND_NOTIFICATION_SETTINGS)
    popup_notifications = obs.obs_data_get_bool(VARIABLES.script_settings, PN.GR_POPUP_NOTIFICATION_SETTINGS)

    if path_display_mode == PopupPathDisplayModes.JUST_FILE:
        clip_path = clip_path.name
    elif path_display_mode == PopupPathDisplayModes.JUST_FOLDER:
        clip_path = clip_path.parent.name
    elif path_display_mode == PopupPathDisplayModes.FOLDER_AND_FILE:
        clip_path = Path(clip_path.parent.name) / clip_path.name

    if success:
        if sound_notifications and obs.obs_data_get_bool(VARIABLES.script_settings, PN.PROP_NOTIFY_CLIPS_ON_SUCCESS):
            play_notification_sound(True)

        if popup_notifications and obs.obs_data_get_bool(VARIABLES.script_settings, PN.PROP_POPUP_CLIPS_ON_SUCCESS):
            show_popup("Clip saved", f"Clip saved to {clip_path}", True)
    else:
        if sound_notifications and obs.obs_data_get_bool(VARIABLES.script_settings, PN.PROP_NOTIFY_CLIPS_ON_FAILURE):
            play_notification_sound(False)

        if popup_notifications and obs.obs_data_get_bool(VARIABLES.script_settings, PN.PROP_POPUP_CLIPS_ON_FAILURE):
            show_popup("Clip not saved", "More in the logs.", False)


def load_aliases(script_settings_dict: dict):
    """
    Loads aliases to `VARIABLES.aliases`.
    Raises exception if path or name are invalid.

    :param script_settings_dict: Script settings as dict.
    """
    _print("Loading aliases...")

    new_aliases = {}
    new_title_rules = []
    seen_title_patterns = set()
    aliases_list = script_settings_dict.get(PN.PROP_ALIASES_LIST)
    if aliases_list is None:
        aliases_list = CONSTANTS.DEFAULT_ALIASES

    for index, i in enumerate(aliases_list):
        value = i.get("value")
        spl = value.split(">", 1)
        try:
            path, name = spl[0].strip(), spl[1].strip()
        except IndexError:
            raise AliasInvalidFormat(index)

        if path.lower().startswith("title:"):
            # "title: part of the window title > ClipName": matched against the active window's title.
            pattern = path[len("title:"):].strip()
            if not pattern or not name:
                raise AliasInvalidFormat(index)
            if any(c in name for c in CONSTANTS.FILENAME_PROHIBITED_CHARS):
                raise AliasInvalidCharacters(index)
            if pattern.lower() in seen_title_patterns:
                raise AliasPathAlreadyExists(index)
            seen_title_patterns.add(pattern.lower())
            new_title_rules.append((pattern, name))
            continue

        path = os.path.expandvars(path)
        if any(i in path for i in CONSTANTS.PATH_PROHIBITED_CHARS) or any(i in name for i in CONSTANTS.FILENAME_PROHIBITED_CHARS):
            raise AliasInvalidCharacters(index)

        if Path(path) in new_aliases.keys():
            raise AliasPathAlreadyExists(index)

        new_aliases[Path(path)] = name

    VARIABLES.aliases = new_aliases
    VARIABLES.title_rules = new_title_rules
    _print(f"{len(VARIABLES.aliases)} aliases and {len(VARIABLES.title_rules)} title rules are loaded.")


# -------------------- clipname_gen.py --------------------
def gen_clip_base_name(mode: ClipNamingModes | None = None) -> str:
    """
    Generates the base name of the clip based on the selected naming mode.
    It does NOT generate a new path for the clip or filename, only its base name.

    :param mode: Clip naming mode. If None, the mode is fetched from the script config.
                 If a value is provided, it overrides the configs value.
    :return: The base name of the clip based on the selected naming mode.
    """
    _print("Generating clip base name...")
    mode = obs.obs_data_get_int(VARIABLES.script_settings, PN.PROP_CLIPS_NAMING_MODE) if mode is None else mode
    mode = ClipNamingModes(mode)

    if mode in [ClipNamingModes.CURRENT_PROCESS, ClipNamingModes.MOST_RECORDED_PROCESS]:
        if mode is ClipNamingModes.CURRENT_PROCESS:
            _print("Clip file name depends on the name of an active app (.exe file name) at the moment of clip saving.")
            sample = get_foreground_app()
        else:
            _print("Clip file name depends on the name of an app (.exe file name) "
                   "that was active most of the time during the clip recording.")
            sample = dominant_sample(VARIABLES.clip_exe_history or ()) or get_foreground_app()
        _print(f"Active application: executable {sample.path or sample.exe_name or 'unknown'}")

        use_aliases = obs.obs_data_get_bool(VARIABLES.script_settings, PN.PROP_CLIPS_USE_ALIASES)
        detect_games = obs.obs_data_get_bool(VARIABLES.script_settings, PN.PROP_CLIPS_DETECT_GAME_NAMES)
        aliases = VARIABLES.aliases if use_aliases else {}
        sticky_game = obs.obs_data_get_bool(VARIABLES.script_settings, PN.PROP_STICKY_GAME_ENABLE)
        detect_games = detect_games or sticky_game  # the same names in the game and after switching away from it

        # A game that has been played for a long time keeps naming the clips while something else is in front.
        if sticky_game and identify_game(sample, aliases, GAME_INDEX_CACHE.lookup) is None:
            minutes = obs.obs_data_get_int(VARIABLES.script_settings, PN.PROP_STICKY_GAME_MINUTES)
            game = VARIABLES.game_tracker.sticky(time.monotonic(), minutes * 60,
                                                 lambda s: is_process_running(s.pid, s.path))
            if game is not None:
                _print(f"The active application is not a game, but {game.name} is still running after "
                       f"{game.foreground_s / 60:.0f} minutes of play. The clip is named after the game.")
                return game.name

        name = resolve_sample_clip_name(sample,
                                        aliases,
                                        VARIABLES.title_rules if use_aliases else [],
                                        GAME_INDEX_CACHE.lookup if detect_games else None)
        if name:
            return name

        _print("The active application could not be identified (access to the process is probably blocked). "
               "The name of the current scene is used instead.")
        return get_current_scene_name()

    else:
        _print("Clip filename depends on the name of the current scene name.")
        return get_current_scene_name()


def identify_game(sample: AppSample,
                  aliases_dict: dict[Path, str],
                  game_lookup: Callable[[Path], str | None]) -> str | None:
    """
    Clip name of the application if it is a game (it lives in a folder the game launchers know about), else None.
    Browsers, the shell and launchers are never games (see NON_GAME_EXES). A user alias only changes the name.
    """
    if not sample.path or Path(sample.path).name.lower() in NON_GAME_EXES:
        return None
    path = Path(sample.path)
    try:
        game_name = game_lookup(path)
    except Exception:
        return None
    if not game_name:
        return None
    return get_alias(path, aliases_dict) or game_name


def resolve_sample_clip_name(sample: AppSample,
                             aliases_dict: dict[Path, str],
                             title_rules: list[tuple[str, str]],
                             game_lookup: Callable[[Path], str | None] | None = None) -> str | None:
    """
    Chooses the clip name for an application. Priority:
      1. the user's alias for the executable or one of its parent folders;
      2. the user's title rule matching the window title (e.g. javaw.exe running Minecraft);
      3. the game name from the installed launchers (only if `game_lookup` is given);
      4. the executable's file name without extension.
    Returns None if nothing identifies the application. The window title is never written to the log.
    """
    if sample.path:
        executable_path = Path(sample.path)
        _print(f'Searching for {executable_path} in aliases list...')
        if alias := get_alias(executable_path, aliases_dict):
            _print(f'Alias found: {alias}.')
            return alias

    if sample.title and (rule_name := match_title_rule(sample.title, title_rules)):
        _print(f"A title rule matched: {rule_name}.")
        return rule_name

    if sample.path:
        if game_lookup is not None:
            try:
                game_name = game_lookup(executable_path)
            except Exception:
                _print("Game name lookup failed:")
                _print(traceback.format_exc())
                game_name = None
            if game_name:
                _print(f"Game name found: {game_name}.")
                return game_name
            _print(f"{executable_path} doesn't belong to any known game.")

        _print(f"{executable_path} or its parents weren't found in aliases list. "
               f"Assigning the name of the executable: {executable_path.stem}")
        return executable_path.stem

    if sample.exe_name:
        _print(f"The folder of the executable is unknown. Assigning the name of the executable: {Path(sample.exe_name).stem}")
        return Path(sample.exe_name).stem
    return None


def resolve_process_clip_name(executable_path: str | Path,
                              aliases_dict: dict[Path, str],
                              game_lookup: Callable[[Path], str | None] | None = None) -> str:
    """
    Clip name for an executable whose path is known (alias, game name, file name; see `resolve_sample_clip_name`).
    """
    return resolve_sample_clip_name(AppSample(path=str(executable_path)), aliases_dict, [], game_lookup)


def get_alias(executable_path: str | Path, aliases_dict: dict[Path, str]) -> str | None:
    """
    Retrieves an alias for the given executable path from the provided dictionary.

    The function first checks if the exact `executable_path` exists in `aliases_dict`.
    If not, it searches for the closest parent directory that is present in the dictionary.

    :param executable_path: A file path or string representing the executable.
    :param aliases_dict: A dictionary where keys are `Path` objects representing executable file paths
                         or directories, and values are their corresponding aliases.
    :return: The corresponding alias if found, otherwise `None`.
    """
    exe_path = Path(executable_path)
    if exe_path in aliases_dict:
        return aliases_dict[exe_path]

    for parent in exe_path.parents:
        if parent in aliases_dict:
            return aliases_dict[parent]



def gen_filename(base_name: str, template: str, dt: datetime | None = None) -> str:
    """
    Generates a file name based on the template.
    If the template is invalid or formatting fails, raises ValueError.
    If the generated name contains prohibited characters, raises SyntaxError.

    :param base_name: Base name for the file.
    :param template: Template for generating the file name.
    :param dt: Optional datetime object; uses current time if None.
    :return: Formatted file name.
    """
    if not template:
        raise ValueError

    dt = dt or datetime.now()
    filename = template.replace("%NAME", base_name)

    try:
        filename = dt.strftime(filename)
    except Exception as e:
        _print(f"An error occurred while generating the file name using the template {template}.")
        _print(traceback.format_exc())
        raise ValueError from e

    if any(i in filename for i in CONSTANTS.FILENAME_PROHIBITED_CHARS):
        raise SyntaxError
    return filename


def replace_filename_prefix(file_stem: str, prefix: str, new_prefix: str) -> str | None:
    """
    Replaces the beginning of a file name (without extension) with `new_prefix`, keeping the rest as it is:
    ("Replay_2026-12-20(Sunday)_10-07-41-[1920x1080@180]", "Replay", "Apex Legends")
        -> "Apex Legends_2026-12-20(Sunday)_10-07-41-[1920x1080@180]".
    The comparison ignores case. Returns None if the name doesn't start with the prefix (or the prefix is empty).
    """
    prefix = prefix.strip()
    if not prefix or not new_prefix or not file_stem.lower().startswith(prefix.lower()):
        return None
    return new_prefix + file_stem[len(prefix):]


def ensure_unique_filename(file_path: str | Path) -> Path:
    """
    Generates a unique filename by adding a numerical suffix if the file already exists.

    :param file_path: A string or Path object representing the target file.
    :return: A unique Path object with a modified name if necessary.
    """
    file_path = Path(file_path)
    parent, stem, suffix = file_path.parent, file_path.stem, file_path.suffix
    counter = 1

    while file_path.exists():
        file_path = parent / f"{stem} ({counter}){suffix}"
        counter += 1

    return file_path


# -------------------- save_buffer.py --------------------
@dataclass
class ClipMovePlan:
    """
    Everything decided about a clip move (clip name, destination), before any file is touched.
    Made once per saved clip, so a retry doesn't re-read the foreground application or the settings.
    """
    old_path: Path
    new_folder: Path
    filename: str
    clip_name: str
    links_folder: str | None = None  # None: don't create a hard link


def plan_clip_move(mode: ClipNamingModes | None = None) -> ClipMovePlan:
    """
    Decides how the clip OBS has just saved is renamed / moved, according to the script settings.

    * "Use file name template" off -> the clip keeps the file name OBS gave it, except that, if "replace the prefix"
      is on, the prefix OBS put in front of it (e.g. "Replay") becomes the clip name.
    * "Sort clips into folders" off -> the clip is not put into a per-application folder.
    * If neither applies and the base path is OBS's own recording folder, the clip is left exactly where it is.
    """
    old_file_path = Path(get_last_replay_file_name())
    _print(f"Old clip file path: {old_file_path}")

    use_template = obs.obs_data_get_bool(VARIABLES.script_settings, PN.PROP_CLIPS_USE_TEMPLATE)
    save_to_folder = obs.obs_data_get_bool(VARIABLES.script_settings, PN.PROP_CLIPS_SAVE_TO_FOLDER)

    replace_prefix = obs.obs_data_get_bool(VARIABLES.script_settings, PN.PROP_CLIPS_REPLACE_PREFIX)

    # The clip name is only needed for the file name template / prefix replacement and for the per-application folder.
    clip_name = gen_clip_base_name(mode) if (use_template or replace_prefix or save_to_folder) else ""

    if use_template:
        filename_template = obs.obs_data_get_string(VARIABLES.script_settings,
                                                    PN.PROP_CLIPS_FILENAME_TEMPLATE)
        filename = gen_filename(clip_name, filename_template) + old_file_path.suffix
    else:
        filename = old_file_path.name
        if replace_prefix:
            prefix = obs.obs_data_get_string(VARIABLES.script_settings, PN.PROP_CLIPS_PREFIX_TO_REPLACE)
            new_stem = replace_filename_prefix(old_file_path.stem, prefix, clip_name)
            if new_stem is None:
                _print(f'The file name "{old_file_path.name}" does not start with "{prefix}": the name is kept.')
            else:
                filename = new_stem + old_file_path.suffix

    new_folder = Path(get_base_path(script_settings=VARIABLES.script_settings))
    if save_to_folder:
        new_folder = new_folder / clip_name

    links_folder = None
    if obs.obs_data_get_bool(VARIABLES.script_settings, PN.PROP_CLIPS_CREATE_LINKS):
        links_folder = obs.obs_data_get_string(VARIABLES.script_settings, PN.PROP_CLIPS_LINKS_FOLDER_PATH)

    return ClipMovePlan(old_file_path, new_folder, filename, clip_name, links_folder)


def execute_clip_move(plan: ClipMovePlan) -> Path:
    """
    Moves the clip as planned and returns its final path. Raises OSError if the move fails
    (see `is_retryable_move_error` for the errors worth retrying). The hard link is best-effort.
    """
    new_path = plan.new_folder / plan.filename
    if os.path.normcase(os.path.abspath(new_path)) == os.path.normcase(os.path.abspath(plan.old_path)):
        # Without this check ensure_unique_filename() would see the clip itself and rename it to "name (1)".
        _print("The clip is already at the destination path, it is left as it is.")
        new_path = plan.old_path
    else:
        os.makedirs(str(plan.new_folder), exist_ok=True)
        new_path = ensure_unique_filename(new_path)
        _print(f"New clip file path: {new_path}")

        os.rename(str(plan.old_path), str(new_path))
        _print("Clip file successfully moved.")
        os.utime(plan.new_folder)

    if plan.links_folder:
        try:
            create_hard_link(new_path, plan.links_folder)
        except Exception:
            _print("The hard link of the clip could not be created:")
            _print(traceback.format_exc())
    return new_path


def move_clip_file(mode: ClipNamingModes | None = None) -> tuple[str, Path]:
    """
    Plans and executes the clip move in one go (no retries).
    """
    plan = plan_clip_move(mode)
    return plan.clip_name, execute_clip_move(plan)


def save_buffer_with_force_mode(mode: ClipNamingModes):
    """
    Sends a request to save the replay buffer and setting a specific clip naming mode.
    Can only be called using hotkeys.
    """
    if not obs.obs_frontend_replay_buffer_active():
        return

    if not obs.obs_data_get_bool(VARIABLES.script_settings, PN.PROP_CLIPS_ENABLE_HOTKEYS):
        return

    if CONSTANTS.CLIPS_FORCE_MODE_LOCK.locked():
        return

    CONSTANTS.CLIPS_FORCE_MODE_LOCK.acquire()
    VARIABLES.force_mode = mode
    obs.obs_frontend_replay_buffer_save()


# -------------------- obs_events_callbacks.py --------------------
def on_buffer_recording_started_callback(event):
    """
    Resets and starts recording executables history.
    Starts replay buffer auto restart loop.
    """
    if event is not obs.OBS_FRONTEND_EVENT_REPLAY_BUFFER_STARTED:
        return

    # Reset and restart exe history
    VARIABLES.clip_exe_history = deque([], maxlen=get_replay_buffer_max_time())
    _print(f"Exe history deque created. Maxlen={VARIABLES.clip_exe_history.maxlen}.")
    obs.timer_add(append_clip_exe_history, 1000)

    # Start replay buffer auto restart loop.
    if restart_loop_time := obs.obs_data_get_int(VARIABLES.script_settings, PN.PROP_RESTART_BUFFER_LOOP):
        obs.timer_add(restart_replay_buffering_callback, restart_loop_time * 1000)


def on_buffer_recording_stopped_callback(event):
    """
    Stops recording executables history.
    Stops replay buffer auto restart loop.
    """
    if event is not obs.OBS_FRONTEND_EVENT_REPLAY_BUFFER_STOPPED:
        return

    obs.timer_remove(append_clip_exe_history)
    obs.timer_remove(restart_replay_buffering_callback)
    VARIABLES.clip_exe_history.clear()


@dataclass
class PendingMove:
    """
    A clip move that failed because the file was locked and is waiting for a retry.
    """
    plan: ClipMovePlan
    display_mode: PopupPathDisplayModes
    attempt: int = 0  # retries already scheduled
    due: float = 0.0  # time.monotonic() of the next try


def release_force_mode():
    """
    Ends the hotkey's "force mode" of a save request (the naming mode was already read).
    """
    if VARIABLES.force_mode:
        VARIABLES.force_mode = None
        if CONSTANTS.CLIPS_FORCE_MODE_LOCK.locked():
            CONSTANTS.CLIPS_FORCE_MODE_LOCK.release()


def complete_clip_save(path: Path, display_mode: PopupPathDisplayModes):
    """
    Everything that follows a saved clip once it is at its final place.
    """
    VARIABLES.last_clip_path = path
    track_saved_clip(path)

    if obs.obs_data_get_bool(VARIABLES.script_settings, PN.PROP_RESTART_BUFFER):
        # IMPORTANT
        # I don't know why, but it seems like stopping and starting replay buffering should be in the separate thread.
        # Otherwise it can "stuck" on stopping.
        Thread(target=restart_replay_buffering, daemon=True).start()

    notify(True, path, path_display_mode=display_mode)
    maybe_start_cleanup()


def attempt_clip_move(pending: PendingMove):
    """
    Moves the clip. If it is locked (antivirus, sync client...) the move is retried a few times with growing delays
    from OBS's timer (never by sleeping). If it stays locked the clip keeps the file name OBS gave it: it is saved,
    just not renamed. Other errors are raised.
    """
    try:
        new_path = execute_clip_move(pending.plan)
    except Exception as e:
        if not is_retryable_move_error(e):
            raise
        if pending.attempt < len(RETRY_DELAYS_S):
            delay = RETRY_DELAYS_S[pending.attempt]
            pending.attempt += 1
            pending.due = time.monotonic() + delay
            VARIABLES.pending_moves.append(pending)
            if not VARIABLES.pending_timer_active:
                VARIABLES.pending_timer_active = True
                obs.timer_add(process_pending_moves, 250)
            _print(f"The clip file is locked ({e}). Retry {pending.attempt} of {len(RETRY_DELAYS_S)} in {delay}s.")
            return
        _print(f"The clip file stayed locked ({e}). It keeps the file name OBS gave it: {pending.plan.old_path}")
        new_path = pending.plan.old_path
    complete_clip_save(new_path, pending.display_mode)


def process_pending_moves():
    """
    OBS timer callback: retries the clip moves that are due. Removes itself when nothing is left to retry.
    """
    now = time.monotonic()
    due = [p for p in VARIABLES.pending_moves if p.due <= now]
    VARIABLES.pending_moves = [p for p in VARIABLES.pending_moves if p.due > now]

    for pending in due:
        try:
            attempt_clip_move(pending)
        except Exception:
            _print("An error occurred while moving file to the new destination.")
            _print(traceback.format_exc())
            notify(False, Path(), path_display_mode=pending.display_mode)

    if not VARIABLES.pending_moves:
        obs.timer_remove(process_pending_moves)
        VARIABLES.pending_timer_active = False


def stop_pending_moves():
    """
    Forgets the clip moves waiting for a retry (script unload). Those clips keep the file name OBS gave them.
    """
    obs.timer_remove(process_pending_moves)
    VARIABLES.pending_moves = []
    VARIABLES.pending_timer_active = False
    release_force_mode()


def on_buffer_save_callback(event):
    if event is not obs.OBS_FRONTEND_EVENT_REPLAY_BUFFER_SAVED:
        return

    path_display_type = obs.obs_data_get_int(VARIABLES.script_settings,
                                             PN.PROP_POPUP_PATH_DISPLAY_MODE)
    path_display_type = PopupPathDisplayModes(path_display_type)

    _print(f"{'SAVING BUFFER':->50}")

    try:
        try:
            plan = plan_clip_move(mode=VARIABLES.force_mode)
        finally:
            # The naming mode of the hotkey is used up now. Released even when planning fails, otherwise
            # the hotkeys would stay blocked.
            release_force_mode()
        attempt_clip_move(PendingMove(plan, path_display_type))
    except Exception:
        _print("An error occurred while moving file to the new destination.")
        _print(traceback.format_exc())
        notify(False, Path(), path_display_mode=path_display_type)
    _print("-" * 50)


def on_video_recording_started_callback(event):  # todo: for future updates
    if event is not obs.OBS_FRONTEND_EVENT_RECORDING_STARTED:
        return

    VARIABLES.video_exe_history = defaultdict(int)
    obs.timer_add(append_video_exe_history, 1000)


def on_video_recording_stopping_callback(event):  # todo: for future updates
    if event is not obs.OBS_FRONTEND_EVENT_RECORDING_STOPPING:
        return

    obs.timer_remove(append_video_exe_history)


def on_video_recording_stopped_callback(event):  # todo: for future updates
    if event is not obs.OBS_FRONTEND_EVENT_RECORDING_STOPPED:
        return

    VARIABLES.video_exe_history = None


# -------------------- other_callbacks.py --------------------
def restart_replay_buffering_callback():
    """
    Restarts replay buffering and adds itself to obs timer.

    This callback is only called by the obs timer.
    """
    _print("Restart replay buffering callback.")
    obs.timer_remove(restart_replay_buffering_callback)

    replay_length = get_replay_buffer_max_time()
    last_input_time = get_time_since_last_input()
    if last_input_time < replay_length:
        next_call = int((replay_length - last_input_time) * 1000)
        next_call = next_call if next_call >= 2000 else 2000

        _print(f"Replay length ({replay_length}s) is greater then time since last input ({last_input_time}s). Next call in {next_call / 1000}s.")
        obs.timer_add(restart_replay_buffering_callback, next_call)
        return

    # IMPORTANT
    # I don't know why, but it seems like stopping and starting replay buffering should be in the separate thread.
    # Otherwise it can "stuck" at stopping state.
    Thread(target=restart_replay_buffering, daemon=True).start()
    # I don't re-add this callback to timer again, cz it will be automatically added in on buffering start callback.


def append_clip_exe_history():
    """
    Adds current active executable path in clip exe history.
    """
    with suppress(Exception):
        sample = get_foreground_app()
        if not sample.is_empty:
            VARIABLES.clip_exe_history.appendleft(sample)
        track_foreground_game(sample)


def track_foreground_game(sample):
    """
    Feeds the "keep the game's name" tracker (only when that option is on): is the foreground application a game?
    """
    if not obs.obs_data_get_bool(VARIABLES.script_settings, PN.PROP_STICKY_GAME_ENABLE):
        return
    use_aliases = obs.obs_data_get_bool(VARIABLES.script_settings, PN.PROP_CLIPS_USE_ALIASES)
    name = identify_game(sample, VARIABLES.aliases if use_aliases else {}, GAME_INDEX_CACHE.lookup)
    game = (sample.key, name, sample.pid, sample.path) if name else None
    VARIABLES.game_tracker.observe(game, time.monotonic())


def append_video_exe_history():
    """
    Adds current active executable path in video exe history.
    """
    with suppress(Exception):
        pid = get_active_window_pid()
        exe = get_executable_path(pid)
        VARIABLES.video_exe_history[exe] += 1


def last_clip_hotkey_action(pressed: bool):
    """
    Hotkey: copies the last saved clip to the clipboard (as a file), shows it in Explorer or opens it.
    Showing / opening is skipped while a fullscreen window is active: it would minimize the game.
    """
    if not pressed or not obs.obs_data_get_bool(VARIABLES.script_settings, PN.PROP_LASTCLIP_ENABLE):
        return

    path = VARIABLES.last_clip_path
    if path is None or not Path(path).is_file():
        _print("There is no last clip to work with.")
        return
    if VARIABLES.pending_moves:
        _print("The last clip is still being moved. Try again in a few seconds.")
        return

    try:
        action = LastClipActions(obs.obs_data_get_int(VARIABLES.script_settings, PN.PROP_LASTCLIP_ACTION))
        if action is LastClipActions.COPY_TO_CLIPBOARD:
            if copy_file_to_clipboard(path):
                _print(f"The clip is copied to the clipboard: {path}")
                if (obs.obs_data_get_bool(VARIABLES.script_settings, PN.GR_POPUP_NOTIFICATION_SETTINGS)
                        and obs.obs_data_get_bool(VARIABLES.script_settings, PN.PROP_POPUP_CLIPS_ON_SUCCESS)):
                    show_popup("Clip copied", f"Copied to the clipboard: {Path(path).name}", True)
            else:
                _print("The clip could not be copied to the clipboard.")
            return

        if is_foreground_fullscreen():
            _print("A fullscreen window is active, the clip is not opened (it would minimize the game).")
            return
        if action is LastClipActions.REVEAL_IN_EXPLORER:
            subprocess.Popen(f'explorer /select,"{path}"')
        else:
            os.startfile(str(path))
    except Exception:
        _print("The last clip action failed:")
        _print(traceback.format_exc())


# -------------------- cleanup_tasks.py --------------------
CLIP_MANIFEST = ClipManifest(default_manifest_path())
CLEANUP_INTERVAL_S = 3600  # automatic runs: at most once an hour


def cleanup_enabled() -> bool:
    return obs.obs_data_get_bool(VARIABLES.script_settings, PN.GR_CLEANUP_SETTINGS)


def track_saved_clip(path: Path | str):
    """
    Records a clip saved by the script, so the cleanup is allowed to delete it later (and nothing else).
    """
    if not cleanup_enabled():
        return
    try:
        CLIP_MANIFEST.add(str(path))
    except Exception:
        _print("The clip could not be added to the cleanup manifest:")
        _print(traceback.format_exc())


def maybe_start_cleanup(force: bool = False) -> bool:
    """
    Starts the cleanup in a background thread (it only scans a short list and deletes files, but it must never run
    on OBS's thread). Automatic runs happen only when the option is on and at most once an hour; `force` is used by
    the "Run cleanup now" button. The settings are read here, in OBS's thread, and handed to the worker.
    """
    if VARIABLES.cleanup_running:
        return False
    if not force:
        if not cleanup_enabled():
            return False
        last = VARIABLES.cleanup_last_run
        if last is not None and time.monotonic() - last < CLEANUP_INTERVAL_S:
            return False

    settings = VARIABLES.script_settings
    links_folder = None
    if obs.obs_data_get_bool(settings, PN.PROP_CLIPS_CREATE_LINKS):
        links_folder = obs.obs_data_get_string(settings, PN.PROP_CLIPS_LINKS_FOLDER_PATH) or None

    VARIABLES.cleanup_running = True
    VARIABLES.cleanup_last_run = time.monotonic()
    Thread(target=cleanup_worker, daemon=True, kwargs=dict(
        max_age_days=obs.obs_data_get_int(settings, PN.PROP_CLEANUP_MAX_AGE_DAYS),
        max_total_bytes=obs.obs_data_get_int(settings, PN.PROP_CLEANUP_MAX_SIZE_GB) * 1024 ** 3,
        dry_run=obs.obs_data_get_int(settings, PN.PROP_CLEANUP_MODE) != CleanupModes.DELETE.value,
        links_folder=links_folder,
        protected_paths=[VARIABLES.last_clip_path] if VARIABLES.last_clip_path else [],
    )).start()
    return True


def cleanup_worker(max_age_days, max_total_bytes, dry_run, links_folder, protected_paths):
    try:
        now = time.time()
        report = run_cleanup(CLIP_MANIFEST, now, max_age_days, max_total_bytes, dry_run,
                             links_folder=links_folder, protected_paths=protected_paths)
        mode = "DRY RUN, nothing is deleted" if dry_run else "deleting"
        _print(f"Clip cleanup ({mode}): {report.tracked} tracked clips, {len(report.selected)} selected, "
               f"{report.freed_bytes / 1024 ** 3:.2f} GB; deleted: {len(report.deleted)}; "
               f"forgotten missing files: {report.pruned}; errors: {len(report.errors)}.")
        for clip in report.selected[:20]:
            _print(f"    {'would delete' if dry_run else 'selected'}: {clip.path} "
                   f"({(now - clip.mtime) / 86400:.0f} days old, {clip.size / 1024 ** 2:.0f} MB)")
        for error in report.errors[:10]:
            _print(f"    error: {error}")
    except Exception:
        _print("Clip cleanup failed:")
        _print(traceback.format_exc())
    finally:
        VARIABLES.cleanup_running = False


# -------------------- hotkeys.py --------------------
def load_hotkeys():
    keys = (
        (PN.HK_SAVE_BUFFER_MODE_1, "[Smart Replays] Save buffer (active exe)",
         lambda pressed: save_buffer_with_force_mode(ClipNamingModes.CURRENT_PROCESS) if pressed else None),

        (PN.HK_SAVE_BUFFER_MODE_2, "[Smart Replays] Save buffer (most recorded exe)",
         lambda pressed: save_buffer_with_force_mode(ClipNamingModes.MOST_RECORDED_PROCESS) if pressed else None),

        (PN.HK_SAVE_BUFFER_MODE_3, "[Smart Replays] Save buffer (active scene)",
         lambda pressed: save_buffer_with_force_mode(ClipNamingModes.CURRENT_SCENE) if pressed else None),

        (PN.HK_LAST_CLIP, "[Smart Replays] Copy / open the last clip", last_clip_hotkey_action)
    )

    for key_name, key_desc, key_callback in keys:
        key_id = obs.obs_hotkey_register_frontend(key_name, key_desc, key_callback)
        VARIABLES.hotkey_ids.update({key_name: key_id})
        key_data = obs.obs_data_get_array(VARIABLES.script_settings, key_name)
        obs.obs_hotkey_load(key_id, key_data)
        obs.obs_data_array_release(key_data)


# -------------------- obs_script_other.py --------------------
def script_defaults(s):
    _print("Loading default values...")
    obs.obs_data_set_default_string(s, PN.PROP_CLIPS_BASE_PATH, str(get_base_path()))
    obs.obs_data_set_default_int(s, PN.PROP_CLIPS_NAMING_MODE, ClipNamingModes.CURRENT_PROCESS.value)
    obs.obs_data_set_default_string(s, PN.PROP_CLIPS_FILENAME_TEMPLATE, CONSTANTS.DEFAULT_FILENAME_FORMAT)
    # All naming features are opt-in: with the defaults OBS's own file names and folder are left untouched.
    obs.obs_data_set_default_bool(s, PN.PROP_CLIPS_SAVE_TO_FOLDER, False)
    obs.obs_data_set_default_bool(s, PN.PROP_CLIPS_ENABLE_HOTKEYS, False)
    obs.obs_data_set_default_bool(s, PN.PROP_CLIPS_USE_TEMPLATE, False)
    obs.obs_data_set_default_bool(s, PN.PROP_CLIPS_USE_ALIASES, False)
    obs.obs_data_set_default_bool(s, PN.PROP_LASTCLIP_ENABLE, False)
    obs.obs_data_set_default_int(s, PN.PROP_LASTCLIP_ACTION, LastClipActions.COPY_TO_CLIPBOARD.value)
    obs.obs_data_set_default_bool(s, PN.GR_CLEANUP_SETTINGS, False)
    obs.obs_data_set_default_int(s, PN.PROP_CLEANUP_MAX_AGE_DAYS, 30)
    obs.obs_data_set_default_int(s, PN.PROP_CLEANUP_MAX_SIZE_GB, 0)
    obs.obs_data_set_default_int(s, PN.PROP_CLEANUP_MODE, CleanupModes.DRY_RUN.value)
    obs.obs_data_set_default_bool(s, PN.PROP_CLIPS_REPLACE_PREFIX, False)
    obs.obs_data_set_default_string(s, PN.PROP_CLIPS_PREFIX_TO_REPLACE, "Replay")
    obs.obs_data_set_default_bool(s, PN.PROP_CLIPS_DETECT_GAME_NAMES, False)
    obs.obs_data_set_default_bool(s, PN.PROP_CLIPS_DETECT_WINDOWS_PROGRAMS, False)
    obs.obs_data_set_default_bool(s, PN.PROP_STICKY_GAME_ENABLE, False)
    obs.obs_data_set_default_int(s, PN.PROP_STICKY_GAME_MINUTES, 30)
    obs.obs_data_set_default_string(s, PN.PROP_CLIPS_LINKS_FOLDER_PATH, str(get_base_path() / '_links'))

    # obs.obs_data_set_default_int(s, PN.PROP_VIDEOS_NAMING_MODE, VideoNamingModes.MOST_RECORDED_PROCESS.value)
    # obs.obs_data_set_default_string(s, PN.PROP_VIDEOS_FILENAME_FORMAT, CONSTANTS.DEFAULT_FILENAME_FORMAT)
    # obs.obs_data_set_default_bool(s, PN.PROP_VIDEOS_SAVE_TO_FOLDER, True)

    obs.obs_data_set_default_bool(s, PN.PROP_NOTIFY_CLIPS_ON_SUCCESS, False)
    obs.obs_data_set_default_bool(s, PN.PROP_NOTIFY_CLIPS_ON_FAILURE, False)
    obs.obs_data_set_default_bool(s, PN.PROP_POPUP_CLIPS_ON_SUCCESS, False)
    obs.obs_data_set_default_bool(s, PN.PROP_POPUP_CLIPS_ON_FAILURE, False)
    obs.obs_data_set_default_int(s, PN.PROP_POPUP_PATH_DISPLAY_MODE, PopupPathDisplayModes.FULL_PATH.value)
    obs.obs_data_set_default_string(s, PN.PROP_POPUP_THEME, DEFAULT_THEME_ID)
    obs.obs_data_set_default_string(s, PN.PROP_POPUP_CUSTOM_BG, DEFAULT_THEME.bg)
    obs.obs_data_set_default_string(s, PN.PROP_POPUP_CUSTOM_TEXT, DEFAULT_THEME.text)
    obs.obs_data_set_default_string(s, PN.PROP_POPUP_CUSTOM_SUCCESS, DEFAULT_THEME.success)
    obs.obs_data_set_default_string(s, PN.PROP_POPUP_CUSTOM_FAILURE, DEFAULT_THEME.failure)

    obs.obs_data_set_default_int(s, PN.PROP_RESTART_BUFFER_LOOP, 3600)
    obs.obs_data_set_default_bool(s, PN.PROP_RESTART_BUFFER, True)

    arr = obs.obs_data_array_create()
    for index, i in enumerate(CONSTANTS.DEFAULT_ALIASES):
        data = obs.obs_data_create_from_json(json.dumps(i))
        obs.obs_data_array_insert(arr, index, data)

    obs.obs_data_set_default_array(s, PN.PROP_ALIASES_LIST, arr)
    _print("The default values are set.")


def script_update(settings):
    _print("Updating script...")

    VARIABLES.script_settings = settings
    _print(obs.obs_data_get_json(VARIABLES.script_settings))
    # Read the launchers' install records now (script load / option enabled), never while saving a clip in-game.
    if obs.obs_data_get_bool(settings, PN.GR_CLEANUP_SETTINGS):
        maybe_start_cleanup()
    if (obs.obs_data_get_bool(settings, PN.PROP_CLIPS_DETECT_GAME_NAMES)
            or obs.obs_data_get_bool(settings, PN.PROP_STICKY_GAME_ENABLE)):
        GAME_INDEX_CACHE.configure(obs.obs_data_get_bool(settings, PN.PROP_CLIPS_DETECT_WINDOWS_PROGRAMS))
        GAME_INDEX_CACHE.prewarm()
    _print("Script updated")


def script_save(settings):
    _print("Saving script...")

    for key_name in VARIABLES.hotkey_ids:
        k = obs.obs_hotkey_save(VARIABLES.hotkey_ids[key_name])
        obs.obs_data_set_array(settings, key_name, k)
    _print("Script saved")


def script_load(script_settings):
    _print("Loading script...")
    VARIABLES.script_settings = script_settings
    # VARIABLES.update_available = check_updates(CONSTANTS.VERSION)  # todo: for future updates

    json_settings = json.loads(obs.obs_data_get_json(script_settings))
    load_aliases(json_settings)

    obs.obs_frontend_add_event_callback(on_buffer_save_callback)
    obs.obs_frontend_add_event_callback(on_buffer_recording_started_callback)
    obs.obs_frontend_add_event_callback(on_buffer_recording_stopped_callback)

    # obs.obs_frontend_add_event_callback(on_video_recording_started_callback)  # todo: for future updates
    # obs.obs_frontend_add_event_callback(on_video_recording_stopping_callback)  # todo: for future updates
    # obs.obs_frontend_add_event_callback(on_video_recording_stopped_callback)  # todo: for future updates
    load_hotkeys()

    if obs.obs_frontend_replay_buffer_active():
        on_buffer_recording_started_callback(obs.OBS_FRONTEND_EVENT_REPLAY_BUFFER_STARTED)

    _print("Script loaded.")


def script_unload():
    stop_pending_moves()
    obs.timer_remove(append_clip_exe_history)
    obs.timer_remove(restart_replay_buffering_callback)

    _print("Script unloaded.")


def script_description():
    return f"""
<div style="font-size: 60pt; text-align: center;">
Smart Replays 
</div>

<div style="font-size: 12pt; text-align: left;">
Smart Replays is an OBS script whose main purpose is to save clips with different names and to separate folders depending on the application being recorded (imitating NVIDIA Shadow Play functionality). This script also has additional functionality, such as sound and pop-up notifications, auto-restart of the replay buffer, etc.
</div>

<div style="font-size: 10pt; text-align: left; margin-top: 20px;">
Version: {CONSTANTS.VERSION}<br/>
Developed by: Qvvonk<br/>
</div>
"""