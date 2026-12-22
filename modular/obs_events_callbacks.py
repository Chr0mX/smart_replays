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

from .globals import VARIABLES, PN, CONSTANTS, PopupPathDisplayModes
from .tech import _print
from .obs_related import get_replay_buffer_max_time, restart_replay_buffering
from .script_helpers import notify
from .other_callbacks import restart_replay_buffering_callback, append_clip_exe_history, append_video_exe_history
from .save_buffer import ClipMovePlan, plan_clip_move, execute_clip_move
from .file_ops import is_retryable_move_error, RETRY_DELAYS_S
from .cleanup_tasks import track_saved_clip, maybe_start_cleanup
from pathlib import Path

import obspython as obs
from collections import deque, defaultdict
from dataclasses import dataclass
from threading import Thread
import time
import traceback


def on_buffer_recording_started_callback(event):
    """
    Resets and starts recording executables history.
    Starts replay buffer auto restart loop.
    """
    if event is not obs.OBS_FRONTEND_EVENT_REPLAY_BUFFER_STARTED:
        return

    # Reset and restart exe history
    VARIABLES.clip_exe_history = deque([], maxlen=get_replay_buffer_max_time())
    _print(f"Exe history deque created. Maxlen={VARIABLES.clip_exe_history.maxlen}.")
    obs.timer_add(append_clip_exe_history, 1000)

    # Start replay buffer auto restart loop.
    if restart_loop_time := obs.obs_data_get_int(VARIABLES.script_settings, PN.PROP_RESTART_BUFFER_LOOP):
        obs.timer_add(restart_replay_buffering_callback, restart_loop_time * 1000)


def on_buffer_recording_stopped_callback(event):
    """
    Stops recording executables history.
    Stops replay buffer auto restart loop.
    """
    if event is not obs.OBS_FRONTEND_EVENT_REPLAY_BUFFER_STOPPED:
        return

    obs.timer_remove(append_clip_exe_history)
    obs.timer_remove(restart_replay_buffering_callback)
    VARIABLES.clip_exe_history.clear()


@dataclass
class PendingMove:
    """
    A clip move that failed because the file was locked and is waiting for a retry.
    """
    plan: ClipMovePlan
    display_mode: PopupPathDisplayModes
    attempt: int = 0  # retries already scheduled
    due: float = 0.0  # time.monotonic() of the next try


def release_force_mode():
    """
    Ends the hotkey's "force mode" of a save request (the naming mode was already read).
    """
    if VARIABLES.force_mode:
        VARIABLES.force_mode = None
        if CONSTANTS.CLIPS_FORCE_MODE_LOCK.locked():
            CONSTANTS.CLIPS_FORCE_MODE_LOCK.release()


def complete_clip_save(path: Path, display_mode: PopupPathDisplayModes):
    """
    Everything that follows a saved clip once it is at its final place.
    """
    VARIABLES.last_clip_path = path
    track_saved_clip(path)

    if obs.obs_data_get_bool(VARIABLES.script_settings, PN.PROP_RESTART_BUFFER):
        # IMPORTANT
        # I don't know why, but it seems like stopping and starting replay buffering should be in the separate thread.
        # Otherwise it can "stuck" on stopping.
        Thread(target=restart_replay_buffering, daemon=True).start()

    notify(True, path, path_display_mode=display_mode)
    maybe_start_cleanup()


def attempt_clip_move(pending: PendingMove):
    """
    Moves the clip. If it is locked (antivirus, sync client...) the move is retried a few times with growing delays
    from OBS's timer (never by sleeping). If it stays locked the clip keeps the file name OBS gave it: it is saved,
    just not renamed. Other errors are raised.
    """
    try:
        new_path = execute_clip_move(pending.plan)
    except Exception as e:
        if not is_retryable_move_error(e):
            raise
        if pending.attempt < len(RETRY_DELAYS_S):
            delay = RETRY_DELAYS_S[pending.attempt]
            pending.attempt += 1
            pending.due = time.monotonic() + delay
            VARIABLES.pending_moves.append(pending)
            if not VARIABLES.pending_timer_active:
                VARIABLES.pending_timer_active = True
                obs.timer_add(process_pending_moves, 250)
            _print(f"The clip file is locked ({e}). Retry {pending.attempt} of {len(RETRY_DELAYS_S)} in {delay}s.")
            return
        _print(f"The clip file stayed locked ({e}). It keeps the file name OBS gave it: {pending.plan.old_path}")
        new_path = pending.plan.old_path
    complete_clip_save(new_path, pending.display_mode)


def process_pending_moves():
    """
    OBS timer callback: retries the clip moves that are due. Removes itself when nothing is left to retry.
    """
    now = time.monotonic()
    due = [p for p in VARIABLES.pending_moves if p.due <= now]
    VARIABLES.pending_moves = [p for p in VARIABLES.pending_moves if p.due > now]

    for pending in due:
        try:
            attempt_clip_move(pending)
        except Exception:
            _print("An error occurred while moving file to the new destination.")
            _print(traceback.format_exc())
            notify(False, Path(), path_display_mode=pending.display_mode)

    if not VARIABLES.pending_moves:
        obs.timer_remove(process_pending_moves)
        VARIABLES.pending_timer_active = False


def stop_pending_moves():
    """
    Forgets the clip moves waiting for a retry (script unload). Those clips keep the file name OBS gave them.
    """
    obs.timer_remove(process_pending_moves)
    VARIABLES.pending_moves = []
    VARIABLES.pending_timer_active = False
    release_force_mode()


def on_buffer_save_callback(event):
    if event is not obs.OBS_FRONTEND_EVENT_REPLAY_BUFFER_SAVED:
        return

    path_display_type = obs.obs_data_get_int(VARIABLES.script_settings,
                                             PN.PROP_POPUP_PATH_DISPLAY_MODE)
    path_display_type = PopupPathDisplayModes(path_display_type)

    _print(f"{'SAVING BUFFER':->50}")

    try:
        try:
            plan = plan_clip_move(mode=VARIABLES.force_mode)
        finally:
            # The naming mode of the hotkey is used up now. Released even when planning fails, otherwise
            # the hotkeys would stay blocked.
            release_force_mode()
        attempt_clip_move(PendingMove(plan, path_display_type))
    except Exception:
        _print("An error occurred while moving file to the new destination.")
        _print(traceback.format_exc())
        notify(False, Path(), path_display_mode=path_display_type)
    _print("-" * 50)


def on_video_recording_started_callback(event):  # todo: for future updates
    if event is not obs.OBS_FRONTEND_EVENT_RECORDING_STARTED:
        return

    VARIABLES.video_exe_history = defaultdict(int)
    obs.timer_add(append_video_exe_history, 1000)


def on_video_recording_stopping_callback(event):  # todo: for future updates
    if event is not obs.OBS_FRONTEND_EVENT_RECORDING_STOPPING:
        return

    obs.timer_remove(append_video_exe_history)


def on_video_recording_stopped_callback(event):  # todo: for future updates
    if event is not obs.OBS_FRONTEND_EVENT_RECORDING_STOPPED:
        return

    VARIABLES.video_exe_history = None
