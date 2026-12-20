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
import json
import re


# This module is pure (no obspython, no tkinter, no relative imports): it is placed BEFORE the `ui` section in the
# one-file script, because the pop-up process (the script run as __main__) needs it before anything else is defined.

HEX_COLOR_RE = re.compile(r"^#?([0-9a-fA-F]{6})$")

# The pop-up window uses this exact color as its "transparent" color key, so no theme color may be equal to it.
POPUP_TRANSPARENT_KEY = "#000001"


@dataclass(frozen=True)
class PopupTheme:
    bg: str  # window background
    text: str  # message text
    success: str  # accent (title + side bar) of "clip saved"
    failure: str  # accent (title + side bar) of "clip not saved"


CUSTOM_THEME_ID = "custom"
DEFAULT_THEME_ID = "nvidia"

# {theme id: (label shown in OBS, theme)}. The "nvidia" values are what the pop-up used before themes existed.
POPUP_THEMES: dict[str, tuple[str, PopupTheme]] = {
    "nvidia": ("NVIDIA (default)", PopupTheme(bg="#000000", text="#FFFFFF", success="#78B900", failure="#C00000")),
    "light": ("Light", PopupTheme(bg="#F2F2F2", text="#1A1A1A", success="#2E7D32", failure="#C62828")),
    "midnight": ("Midnight blue", PopupTheme(bg="#0B1220", text="#E6EDF7", success="#4FC3F7", failure="#FF5252")),
    "amethyst": ("Amethyst", PopupTheme(bg="#14101F", text="#F0EAFB", success="#B388FF", failure="#FF4D6D")),
}

DEFAULT_THEME: PopupTheme = POPUP_THEMES[DEFAULT_THEME_ID][1]


def normalize_hex_color(value: object, fallback: str) -> str:
    """
    Returns `value` as an upper-case "#RRGGBB" string, or `fallback` if it is not a valid 6-digit hex color.
    The leading "#" is optional in the input. The transparency key color is shifted by one step so a user color can
    never make the pop-up window see-through.
    """
    if not isinstance(value, str):
        return fallback
    m = HEX_COLOR_RE.match(value.strip())
    if not m:
        return fallback
    color = "#" + m.group(1).upper()
    if color == POPUP_TRANSPARENT_KEY.upper():
        color = "#000000"
    return color


def resolve_popup_theme(theme_id: str | None,
                        custom_bg: str | None = None,
                        custom_text: str | None = None,
                        custom_success: str | None = None,
                        custom_failure: str | None = None) -> PopupTheme:
    """
    Builds the theme for a theme id. Unknown ids fall back to the default theme.
    For the custom theme every invalid color falls back to the default theme's color.
    """
    if theme_id == CUSTOM_THEME_ID:
        base = DEFAULT_THEME
        return PopupTheme(
            bg=normalize_hex_color(custom_bg, base.bg),
            text=normalize_hex_color(custom_text, base.text),
            success=normalize_hex_color(custom_success, base.success),
            failure=normalize_hex_color(custom_failure, base.failure),
        )
    return POPUP_THEMES.get(theme_id or "", POPUP_THEMES[DEFAULT_THEME_ID])[1]


def theme_to_json(theme: PopupTheme) -> str:
    return json.dumps({"bg": theme.bg, "text": theme.text, "success": theme.success, "failure": theme.failure})


def theme_from_json(text: str | None) -> PopupTheme:
    """
    Parses what `theme_to_json` produced (it travels through the command line to the pop-up process).
    Anything unparsable gives the default theme; individual bad colors fall back one by one.
    """
    try:
        data = json.loads(text) if text else {}
    except (ValueError, TypeError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    base = DEFAULT_THEME
    return PopupTheme(
        bg=normalize_hex_color(data.get("bg"), base.bg),
        text=normalize_hex_color(data.get("text"), base.text),
        success=normalize_hex_color(data.get("success"), base.success),
        failure=normalize_hex_color(data.get("failure"), base.failure),
    )
