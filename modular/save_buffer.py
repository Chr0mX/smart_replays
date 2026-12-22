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
from .obs_related import get_last_replay_file_name, get_base_path
from .clipname_gen import gen_clip_base_name, gen_filename, ensure_unique_filename, replace_filename_prefix
from .tech import _print, create_hard_link

from dataclasses import dataclass
from pathlib import Path
import obspython as obs
import os
import traceback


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
