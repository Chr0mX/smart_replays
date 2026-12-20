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

from pathlib import Path
import io
import math
import os
import struct
import tempfile
import wave


# Built-in notification sounds. The script is a single .py file, so instead of shipping .wav assets the sounds are
# synthesized here (two short decaying chime notes) and written to a cache file the first time they are needed.
# This module is pure: no obspython, no winsound.

SOUND_SUCCESS = "success"
SOUND_FAILURE = "failure"

DEFAULT_SOUND_SAMPLE_RATE = 44100
DEFAULT_SOUND_REVISION = 1  # bump when the notes below change, so stale cache files are not reused.

# {kind: ((frequency in Hz, duration in seconds), ...)}
# success: E5 -> A5 (rising), failure: E4 -> A3 (falling, lower).
DEFAULT_SOUND_NOTES: dict[str, tuple[tuple[float, float], ...]] = {
    SOUND_SUCCESS: ((659.25, 0.16), (880.00, 0.30)),
    SOUND_FAILURE: ((329.63, 0.18), (220.00, 0.36)),
}


def synthesize_wav(notes: tuple[tuple[float, float], ...],
                   sample_rate: int = DEFAULT_SOUND_SAMPLE_RATE,
                   peak: float = 0.5) -> bytes:
    """
    Renders consecutive notes into a mono, 16-bit PCM .wav file (as bytes).

    :param notes: ((frequency in Hz, duration in seconds), ...)
    :param sample_rate: samples per second.
    :param peak: loudest sample as a fraction of full scale (0 < peak <= 1).
    """
    if not notes:
        raise ValueError("No notes.")
    if not 0 < peak <= 1:
        raise ValueError("peak must be in (0, 1].")

    samples: list[float] = []
    for freq, duration in notes:
        count = int(duration * sample_rate)
        if freq <= 0 or count <= 0:
            raise ValueError(f"Invalid note: {freq} Hz, {duration} s.")
        attack = max(1, int(0.005 * sample_rate))  # 5 ms linear fade-in
        release = max(1, int(0.010 * sample_rate))  # 10 ms linear fade-out (no click at the note's end)
        decay = 5.0 / duration  # exp(-5) ~ 0.7 % of the start level at the note's end
        for i in range(count):
            t = i / sample_rate
            envelope = math.exp(-decay * t)
            envelope *= min(1.0, i / attack)
            envelope *= min(1.0, (count - i) / release)
            tone = (math.sin(2 * math.pi * freq * t)
                    + 0.30 * math.sin(2 * math.pi * 2 * freq * t)
                    + 0.10 * math.sin(2 * math.pi * 3 * freq * t))
            samples.append(tone * envelope)

    loudest = max(abs(s) for s in samples)
    scale = (peak * 32767) / loudest if loudest else 0.0
    pcm = struct.pack(f"<{len(samples)}h", *(int(round(s * scale)) for s in samples))

    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(pcm)
    return buffer.getvalue()


def default_sound_bytes(kind: str) -> bytes:
    if kind not in DEFAULT_SOUND_NOTES:
        raise ValueError(f"Unknown sound kind: {kind}")
    return synthesize_wav(DEFAULT_SOUND_NOTES[kind])


def ensure_default_sound_file(kind: str, cache_dir: Path | str | None = None) -> Path:
    """
    Returns the path of the built-in sound file, creating it if it is missing or has a different size.
    The default cache folder is `<temp dir>/obs_smart_replays_sounds`.
    """
    data = default_sound_bytes(kind)
    folder = Path(cache_dir) if cache_dir is not None else Path(tempfile.gettempdir()) / "obs_smart_replays_sounds"
    path = folder / f"{kind}_r{DEFAULT_SOUND_REVISION}.wav"

    if path.is_file() and path.stat().st_size == len(data):
        return path

    folder.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(path.name + f".{os.getpid()}.tmp")
    tmp_path.write_bytes(data)
    os.replace(tmp_path, path)  # atomic: the player never sees a half-written file
    return path


def pick_sound_file(custom_path: str | None, kind: str, cache_dir: Path | str | None = None) -> tuple[Path, bool]:
    """
    Chooses what to play: the user's file if it is set and exists, otherwise the built-in sound.

    :return: (path, is_default)
    """
    custom = (custom_path or "").strip()
    if custom:
        candidate = Path(custom)
        if candidate.is_file():
            return candidate, False
    return ensure_default_sound_file(kind, cache_dir), True
