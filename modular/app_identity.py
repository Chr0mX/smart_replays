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

from dataclasses import dataclass
from typing import Iterable, Sequence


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
