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
