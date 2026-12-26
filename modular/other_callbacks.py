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


from .globals import VARIABLES, PN, LastClipActions
from .obs_related import get_replay_buffer_max_time, restart_replay_buffering
from .tech import (get_time_since_last_input, get_active_window_pid, get_executable_path, get_foreground_app,
                   copy_file_to_clipboard, is_foreground_fullscreen, _print)
from .script_helpers import show_popup
from .clipname_gen import identify_game
from .game_names import GAME_INDEX_CACHE

import obspython as obs
from threading import Thread
from contextlib import suppress
from pathlib import Path
import os
import subprocess
import time
import traceback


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
