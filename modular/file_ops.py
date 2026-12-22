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

import struct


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
