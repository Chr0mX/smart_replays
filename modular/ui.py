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

from .popup_themes import DEFAULT_THEME, normalize_hex_color, theme_from_json
from .popup_layout import compute_popup_geometry, font_pixels

import ctypes
from ctypes import wintypes
import tkinter as tk
from tkinter import font as f

import time
import sys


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
