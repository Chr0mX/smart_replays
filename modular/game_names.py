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
from pathlib import Path, PureWindowsPath
from threading import Lock, Thread
from typing import Callable, Iterable
import json
import os
import re
import time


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
        self._lock = Lock()
        self._index: GameIndex | None = None
        self._building = False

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
