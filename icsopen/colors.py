"""Calendar colours: parsing, nearest colour emoji (zenity lists show plain text) and terminal swatches."""

from __future__ import annotations

import colorsys
import re

NAMED = {
    "red": "#D50000", "orange": "#F4511E", "yellow": "#F6BF26", "green": "#0B8043",
    "blue": "#039BE5", "purple": "#8E24AA", "pink": "#E67C73", "brown": "#795548",
    "gray": "#616161", "grey": "#616161", "black": "#000000", "white": "#FFFFFF",
}

_HEX_RE = re.compile(r"#?([0-9a-fA-F]{3}|[0-9a-fA-F]{6})(?:[0-9a-fA-F]{2})?")
_RGB_RE = re.compile(r"rgba?\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})\s*(?:,[^)]*)?\)")


def normalize(value) -> str | None:
    """'#rgb', '#rrggbb', '#rrggbbaa', 'rrggbb', 'rgb(r,g,b)' (zenity) or a colour name -> '#RRGGBB'."""
    if not isinstance(value, str) or not value.strip():
        return None
    value = value.strip()
    if value.lower() in NAMED:
        return NAMED[value.lower()]
    m = _RGB_RE.fullmatch(value)
    if m:
        rgb = [int(x) for x in m.groups()]
        return "#" + "".join(f"{min(c, 255):02X}" for c in rgb)
    m = _HEX_RE.fullmatch(value)
    if not m:
        return None
    digits = m.group(1)
    if len(digits) == 3:
        digits = "".join(c * 2 for c in digits)
    return "#" + digits.upper()


def _rgb(color: str) -> tuple[int, int, int]:
    return int(color[1:3], 16), int(color[3:5], 16), int(color[5:7], 16)


def emoji(color: str | None) -> str:
    """Nearest of 🔴🟠🟡🟢🔵🟣🟤⚫⚪ (by hue), '' for no colour."""
    color = normalize(color)
    if not color:
        return ""
    h, s, v = colorsys.rgb_to_hsv(*(c / 255 for c in _rgb(color)))
    h *= 360
    if s < 0.15 or v < 0.15:
        return "⚪" if v >= 0.5 else "⚫"
    if h < 40 and v < 0.6 and s > 0.3:
        return "🟤"
    for limit, mark in ((15, "🔴"), (40, "🟠"), (70, "🟡"), (165, "🟢"), (255, "🔵"), (340, "🟣")):
        if h < limit:
            return mark
    return "🔴"


def swatch(color: str | None, ansi: bool) -> str:
    """Exact colour as a true-colour dot on a terminal, otherwise the nearest emoji."""
    color = normalize(color)
    if not ansi:
        return emoji(color) or "  "
    if not color:
        return " "
    r, g, b = _rgb(color)
    return f"\x1b[38;2;{r};{g};{b}m●\x1b[0m"
