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

from .globals import VARIABLES, CONSTANTS, PN, ClipNamingModes

from .tech import get_foreground_app, _print
from .obs_related import get_current_scene_name
from .game_names import GAME_INDEX_CACHE
from .app_identity import AppSample, NON_GAME_EXES, dominant_sample, match_title_rule
from .tech import is_process_running

import obspython as obs
from pathlib import Path
from datetime import datetime
from typing import Callable
import time
import traceback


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
