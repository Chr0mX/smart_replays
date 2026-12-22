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

from dataclasses import dataclass, field
from pathlib import Path
from threading import Lock
from typing import Callable, Iterable
import json
import os
import stat
import tempfile
import time


# Clip retention. SAFETY MODEL: only files that this script itself saved (and recorded in its manifest) can ever be
# deleted. The clips folder is often OBS's own recording folder, so scanning it would also hit full recordings.

def default_manifest_path() -> Path:
    return Path(os.environ.get("APPDATA") or tempfile.gettempdir()) / "obs-smart-replays" / "saved_clips.json"


class ClipManifest:
    """
    {clip path: time it was saved}, stored as JSON. Loaded lazily; every change is written atomically.
    """

    def __init__(self, path: str | Path):
        self._path = Path(path)
        self._lock = Lock()
        self._clips: dict[str, float] | None = None

    def _loaded(self) -> dict[str, float]:
        if self._clips is None:
            self._clips = {}
            try:
                data = json.loads(self._path.read_text(encoding="utf-8"))
                for clip, saved_at in data.get("clips", {}).items():
                    if isinstance(clip, str) and isinstance(saved_at, (int, float)):
                        self._clips[clip] = float(saved_at)
            except (OSError, ValueError, AttributeError):
                pass  # no manifest yet, or an unreadable one: start empty
        return self._clips

    def _save(self):
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_name(self._path.name + f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps({"version": 1, "clips": self._clips}, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self._path)

    def add(self, clip_path: str | Path, saved_at: float | None = None):
        with self._lock:
            self._loaded()[str(clip_path)] = time.time() if saved_at is None else saved_at
            self._save()

    def paths(self) -> list[str]:
        with self._lock:
            return list(self._loaded())

    def remove_many(self, clip_paths: Iterable[str]):
        with self._lock:
            clips = self._loaded()
            changed = False
            for clip in clip_paths:
                changed |= clips.pop(clip, None) is not None
            if changed:
                self._save()


@dataclass(frozen=True)
class CleanupCandidate:
    path: str
    size: int
    mtime: float


@dataclass
class CleanupReport:
    dry_run: bool
    tracked: int = 0
    selected: list[CleanupCandidate] = field(default_factory=list)
    deleted: list[str] = field(default_factory=list)
    freed_bytes: int = 0
    pruned: int = 0  # manifest entries whose file no longer exists
    errors: list[str] = field(default_factory=list)


def _norm(path: str | Path) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


def plan_cleanup(candidates: Iterable[CleanupCandidate],
                 now: float,
                 max_age_days: int,
                 max_total_bytes: int,
                 protect_seconds: float = 3600,
                 protected_paths: Iterable[str | Path] = ()) -> list[CleanupCandidate]:
    """
    Chooses what to delete, oldest first: clips older than `max_age_days`, then, if the rest is still bigger than
    `max_total_bytes`, the oldest of the remaining ones. 0 disables a rule. Clips modified within
    `protect_seconds` and the `protected_paths` are never chosen.
    """
    candidates = list(candidates)
    protected = {_norm(p) for p in protected_paths}

    def is_protected(c: CleanupCandidate) -> bool:
        return now - c.mtime < protect_seconds or _norm(c.path) in protected

    selected: dict[str, CleanupCandidate] = {}
    if max_age_days > 0:
        cutoff = now - max_age_days * 86400
        for c in candidates:
            if c.mtime < cutoff and not is_protected(c):
                selected[c.path] = c

    if max_total_bytes > 0:
        remaining = sum(c.size for c in candidates if c.path not in selected)
        for c in sorted(candidates, key=lambda c: c.mtime):
            if remaining <= max_total_bytes:
                break
            if c.path in selected or is_protected(c):
                continue
            selected[c.path] = c
            remaining -= c.size

    return sorted(selected.values(), key=lambda c: c.mtime)


def run_cleanup(manifest: ClipManifest,
                now: float,
                max_age_days: int,
                max_total_bytes: int,
                dry_run: bool,
                links_folder: str | Path | None = None,
                protect_seconds: float = 3600,
                protected_paths: Iterable[str | Path] = (),
                remove: Callable[[str], None] = os.remove) -> CleanupReport:
    """
    Applies the retention rules to the clips recorded in the manifest. With `dry_run` nothing is deleted.
    A hard link of a deleted clip in `links_folder` (same file) is deleted too, otherwise no space is freed.
    """
    report = CleanupReport(dry_run=dry_run)
    candidates, missing = [], []
    for clip in manifest.paths():
        try:
            st = os.stat(clip)
        except FileNotFoundError:
            missing.append(clip)
            continue
        except OSError as e:
            report.errors.append(f"{clip}: {e}")
            continue
        if not stat.S_ISREG(st.st_mode):
            missing.append(clip)
            continue
        candidates.append(CleanupCandidate(clip, st.st_size, st.st_mtime))
    report.tracked = len(candidates)

    report.selected = plan_cleanup(candidates, now, max_age_days, max_total_bytes, protect_seconds, protected_paths)

    for c in report.selected:
        if dry_run:
            report.freed_bytes += c.size
            continue
        link = None
        if links_folder:
            candidate_link = Path(links_folder) / Path(c.path).name
            try:
                if candidate_link.is_file() and os.path.samefile(candidate_link, c.path):
                    link = candidate_link
            except OSError:
                link = None
        try:
            remove(c.path)
        except OSError as e:
            report.errors.append(f"{c.path}: {e}")
            continue
        report.deleted.append(c.path)
        report.freed_bytes += c.size
        if link is not None:
            try:
                remove(str(link))
            except OSError as e:
                report.errors.append(f"{link}: {e}")

    report.pruned = len(missing)
    if not dry_run:
        manifest.remove_many(report.deleted + missing)
    elif missing:
        manifest.remove_many(missing)
    return report
