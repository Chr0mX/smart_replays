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

from .globals import VARIABLES, PN, CleanupModes
from .tech import _print
from .clip_cleanup import ClipManifest, default_manifest_path, run_cleanup

import obspython as obs
from pathlib import Path
from threading import Thread
import time
import traceback


CLIP_MANIFEST = ClipManifest(default_manifest_path())
CLEANUP_INTERVAL_S = 3600  # automatic runs: at most once an hour


def cleanup_enabled() -> bool:
    return obs.obs_data_get_bool(VARIABLES.script_settings, PN.GR_CLEANUP_SETTINGS)


def track_saved_clip(path: Path | str):
    """
    Records a clip saved by the script, so the cleanup is allowed to delete it later (and nothing else).
    """
    if not cleanup_enabled():
        return
    try:
        CLIP_MANIFEST.add(str(path))
    except Exception:
        _print("The clip could not be added to the cleanup manifest:")
        _print(traceback.format_exc())


def maybe_start_cleanup(force: bool = False) -> bool:
    """
    Starts the cleanup in a background thread (it only scans a short list and deletes files, but it must never run
    on OBS's thread). Automatic runs happen only when the option is on and at most once an hour; `force` is used by
    the "Run cleanup now" button. The settings are read here, in OBS's thread, and handed to the worker.
    """
    if VARIABLES.cleanup_running:
        return False
    if not force:
        if not cleanup_enabled():
            return False
        last = VARIABLES.cleanup_last_run
        if last is not None and time.monotonic() - last < CLEANUP_INTERVAL_S:
            return False

    settings = VARIABLES.script_settings
    links_folder = None
    if obs.obs_data_get_bool(settings, PN.PROP_CLIPS_CREATE_LINKS):
        links_folder = obs.obs_data_get_string(settings, PN.PROP_CLIPS_LINKS_FOLDER_PATH) or None

    VARIABLES.cleanup_running = True
    VARIABLES.cleanup_last_run = time.monotonic()
    Thread(target=cleanup_worker, daemon=True, kwargs=dict(
        max_age_days=obs.obs_data_get_int(settings, PN.PROP_CLEANUP_MAX_AGE_DAYS),
        max_total_bytes=obs.obs_data_get_int(settings, PN.PROP_CLEANUP_MAX_SIZE_GB) * 1024 ** 3,
        dry_run=obs.obs_data_get_int(settings, PN.PROP_CLEANUP_MODE) != CleanupModes.DELETE.value,
        links_folder=links_folder,
        protected_paths=[VARIABLES.last_clip_path] if VARIABLES.last_clip_path else [],
    )).start()
    return True


def cleanup_worker(max_age_days, max_total_bytes, dry_run, links_folder, protected_paths):
    try:
        now = time.time()
        report = run_cleanup(CLIP_MANIFEST, now, max_age_days, max_total_bytes, dry_run,
                             links_folder=links_folder, protected_paths=protected_paths)
        mode = "DRY RUN, nothing is deleted" if dry_run else "deleting"
        _print(f"Clip cleanup ({mode}): {report.tracked} tracked clips, {len(report.selected)} selected, "
               f"{report.freed_bytes / 1024 ** 3:.2f} GB; deleted: {len(report.deleted)}; "
               f"forgotten missing files: {report.pruned}; errors: {len(report.errors)}.")
        for clip in report.selected[:20]:
            _print(f"    {'would delete' if dry_run else 'selected'}: {clip.path} "
                   f"({(now - clip.mtime) / 86400:.0f} days old, {clip.size / 1024 ** 2:.0f} MB)")
        for error in report.errors[:10]:
            _print(f"    error: {error}")
    except Exception:
        _print("Clip cleanup failed:")
        _print(traceback.format_exc())
    finally:
        VARIABLES.cleanup_running = False
