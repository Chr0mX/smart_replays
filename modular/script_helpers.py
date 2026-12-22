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

from .globals import (VARIABLES, CONSTANTS, PN)

from .exceptions import AliasInvalidFormat, AliasInvalidCharacters, AliasPathAlreadyExists
from .globals import ConfigTypes, PopupPathDisplayModes
from .obs_related import get_obs_config
from .tech import play_sound, _print
from .default_sounds import SOUND_SUCCESS, SOUND_FAILURE, pick_sound_file
from .popup_themes import PopupTheme, resolve_popup_theme, theme_to_json, DEFAULT_THEME_ID

from pathlib import Path
import os
import obspython as obs
import subprocess
import traceback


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
