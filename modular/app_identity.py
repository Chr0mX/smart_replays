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
from typing import Callable, Iterable, Sequence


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
