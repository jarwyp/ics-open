"""Minimal, lenient iCalendar (RFC 5545) and vCalendar 1.0 reader."""

from __future__ import annotations

import quopri
import re
from dataclasses import dataclass, field


class ParseError(Exception):
    pass


_UNESCAPE_RE = re.compile(r"\\([\\;,nN:])")


def unescape(value: str) -> str:
    """Undo iCalendar TEXT escaping (\\n, \\, \\; \\\\)."""
    return _UNESCAPE_RE.sub(lambda m: "\n" if m.group(1) in "nN" else m.group(1), value)


@dataclass
class Property:
    name: str
    params: dict[str, str] = field(default_factory=dict)
    value: str = ""

    def param(self, key: str, default: str = "") -> str:
        return self.params.get(key.upper(), default)

    def text(self) -> str:
        return unescape(self.value)


@dataclass
class Component:
    name: str
    props: list[Property] = field(default_factory=list)
    children: list["Component"] = field(default_factory=list)

    def get(self, name: str) -> Property | None:
        name = name.upper()
        return next((p for p in self.props if p.name == name), None)

    def get_all(self, name: str) -> list[Property]:
        name = name.upper()
        return [p for p in self.props if p.name == name]

    def value(self, name: str, default: str = "") -> str:
        """Unescaped text value of the first property with this name."""
        p = self.get(name)
        return p.text() if p else default

    def raw(self, name: str, default: str = "") -> str:
        """Raw (still escaped) value of the first property, stripped."""
        p = self.get(name)
        return p.value.strip() if p else default

    def sub(self, name: str) -> list["Component"]:
        name = name.upper()
        return [c for c in self.children if c.name == name]


def decode_bytes(raw: bytes) -> str:
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace")


def _qp_soft_break(line: str) -> bool:
    head = line.split(":", 1)[0].upper()
    return "QUOTED-PRINTABLE" in head and line.endswith("=")


def unfold(text: str) -> list[str]:
    """Join folded lines (RFC 5545) and quoted-printable soft breaks (vCalendar 1.0)."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out: list[str] = []
    qp_continues = False
    for line in lines:
        if out and line[:1] in (" ", "\t"):
            out[-1] += line[1:]
            continue
        if out and qp_continues:
            out[-1] += "\n" + line  # quopri removes the "=\n" soft break
            qp_continues = line.endswith("=")
            continue
        if not line.strip():
            continue
        out.append(line)
        qp_continues = _qp_soft_break(line)
    return out


_BARE_ENCODINGS = {"QUOTED-PRINTABLE", "BASE64", "8BIT", "7BIT"}


def parse_line(line: str) -> Property:
    segments: list[str] = []
    start = 0
    in_quotes = False
    value = None
    for i, ch in enumerate(line):
        if ch == '"':
            in_quotes = not in_quotes
        elif not in_quotes and ch in ";:":
            segments.append(line[start:i])
            start = i + 1
            if ch == ":":
                value = line[i + 1:]
                break
    if value is None or not segments:
        raise ParseError(f"Malformed line: {line[:60]!r}")
    name = segments[0].strip().upper()
    params: dict[str, str] = {}
    for seg in segments[1:]:
        if "=" in seg:
            k, v = seg.split("=", 1)
            params[k.strip().upper()] = v.replace('"', "").strip()
        elif seg.strip():
            bare = seg.strip().upper()
            if bare in _BARE_ENCODINGS:
                params["ENCODING"] = bare
            else:
                params[bare] = ""
    if params.get("ENCODING", "").upper() == "QUOTED-PRINTABLE":
        charset = params.get("CHARSET") or "utf-8"
        decoded = quopri.decodestring(value.encode("utf-8"))
        try:
            value = decoded.decode(charset, errors="replace")
        except LookupError:
            value = decoded.decode("utf-8", errors="replace")
        del params["ENCODING"]
    return Property(name, params, value)


def parse(text: str) -> list[Component]:
    """Parse text into top-level components. Malformed lines are skipped."""
    roots: list[Component] = []
    stack: list[Component] = []
    for line in unfold(text):
        try:
            prop = parse_line(line)
        except ParseError:
            continue
        if prop.name == "BEGIN":
            comp = Component(prop.value.strip().upper())
            (stack[-1].children if stack else roots).append(comp)
            stack.append(comp)
        elif prop.name == "END":
            name = prop.value.strip().upper()
            if any(c.name == name for c in stack):
                while stack:
                    if stack.pop().name == name:
                        break
        elif stack:
            stack[-1].props.append(prop)
    return roots
