"""Parse `todo:` blocks from calendar event notes. Pure functions, no Home Assistant state."""

from __future__ import annotations

import html
import re
from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime, timedelta

import yaml
from homeassistant.util import dt as dt_util


class TodoParseError(Exception):
    """A todo block (or an expression in it) could not be understood."""

    def __init__(self, problems: list[str]) -> None:
        """Keep every problem found, not just the first."""
        super().__init__("; ".join(problems))
        self.problems = problems


@dataclass(frozen=True, slots=True)
class Item:
    """One to-do item: its text and an optional `mdi:` icon."""

    text: str
    icon: str | None = None


@dataclass(frozen=True, slots=True)
class KidSpec:
    """What one kid gets from an event. Times are still unresolved expressions."""

    kid: str
    add: str
    due: str
    clear: str | None
    items: tuple[Item, ...]


@dataclass(frozen=True, slots=True)
class TodoSpec:
    """A parsed `todo:` block."""

    clear: str | None
    kids: tuple[KidSpec, ...]


@dataclass(frozen=True, slots=True)
class KidTimes:
    """Absolute times for one kid and one occurrence."""

    add_at: datetime
    due: datetime
    clear_at: datetime


# ---------------------------------------------------------------- normalising

_NBSP_LIKE = dict.fromkeys(map(ord, "      　"), " ")
_INVISIBLE = dict.fromkeys(map(ord, "​‌‍⁠﻿"), None)
_QUOTES = {
    ord("‘"): "'",
    ord("’"): "'",
    ord("‚"): "'",
    ord("‛"): "'",
    ord("“"): '"',
    ord("”"): '"',
    ord("„"): '"',
}
_DASHES = "‐‑‒–—−"

_BLOCK_TAGS = re.compile(r"(?i)<br\s*/?>|</(?:p|div|li|tr|h[1-6]|ul|ol)\s*>")
_TAGS = re.compile(r"</?[a-zA-Z][^>]*>")
_LEADING_DASH = re.compile(rf"(?m)^([ ]*)[{_DASHES}](?=\s)")
_TODO_LINE = re.compile(r"^([ ]*)(?:to-?do)[ ]*:[ ]*(?:#.*)?$", re.IGNORECASE)


def normalise(text: str) -> str:
    """Undo what phones and rich-text editors do to typed notes.

    Strips HTML, turns tabs and non-breaking spaces into spaces, straightens curly
    quotes, and turns a typographic dash that starts a list item back into `-`.
    """
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if "\n" not in text and "\\n" in text:
        # Notes that reached us with a literal backslash-n instead of a newline.
        text = text.replace("\\n", "\n")
    text = _BLOCK_TAGS.sub("\n", text)
    text = _TAGS.sub("", text)
    text = html.unescape(text)
    text = text.translate(_NBSP_LIKE).translate(_INVISIBLE).translate(_QUOTES)
    text = text.replace("\t", "  ")
    return _LEADING_DASH.sub(r"\1-", text)


def has_todo_block(description: str | None) -> bool:
    """Return whether the notes contain a `todo:` line at all."""
    if not description:
        return False
    return any(_TODO_LINE.match(line) for line in normalise(description).split("\n"))


def _extract_block(description: str) -> tuple[str, int] | None:
    """Return the indented body under `todo:` and the 1-based line it starts on."""
    lines = normalise(description).split("\n")
    for idx, line in enumerate(lines):
        match = _TODO_LINE.match(line)
        if not match:
            continue
        indent = len(match.group(1))
        body: list[str] = []
        for following in lines[idx + 1 :]:
            if following.strip() and len(following) - len(following.lstrip(" ")) <= indent:
                break
            body.append(following)
        while body and not body[-1].strip():
            body.pop()
        # Remove the common indentation, keeping relative structure.
        non_blank = [b for b in body if b.strip()]
        common = min((len(b) - len(b.lstrip(" ")) for b in non_blank), default=0)
        return "\n".join(b[common:] for b in body), idx + 2
    return None


class _PlainLoader(yaml.SafeLoader):
    """YAML where every scalar is a string.

    Stops `23:59` becoming the integer 1439 and `Yes` becoming a boolean.
    """


_PlainLoader.yaml_implicit_resolvers = {}


# ---------------------------------------------------------------- expressions

_TIME_EXPR = re.compile(
    r"""^(?P<anchor>start|end)
        (?:\s*(?P<sign>[+-])\s*
            (?:(?P<h>\d+)\s*h)?\s*(?:(?P<m>\d+)\s*m)?)?$""",
    re.IGNORECASE | re.VERBOSE,
)
_CLOCK = re.compile(
    r"^(?P<h>\d{1,2})(?::(?P<m>\d{2}))?\s*(?P<ap>[ap]\.?m\.?)?$",
    re.IGNORECASE,
)


def _clean_expr(expr: str) -> str:
    return re.sub(rf"[{_DASHES}]", "-", expr).strip()


def validate_time_expr(expr: str) -> str | None:
    """Return a problem description, or None when the expression is valid."""
    try:
        resolve_time(expr, _EPOCH, _EPOCH)
    except ValueError as err:
        return str(err)
    return None


_EPOCH = datetime(2000, 1, 1, 12, 0, tzinfo=dt_util.UTC)


def resolve_time(expr: str, start: datetime, end: datetime) -> datetime:
    """Turn `start-1h30m`, `end+15m`, `HH:MM` or `7am`/`9:10pm` into an absolute time.

    A clock time is on the date of the event's start, in the start's time zone
    (callers pass local times). Offsets are exact
    durations, so they stay correct across a daylight-saving change.
    Raises ValueError for anything else.
    """
    cleaned = _clean_expr(expr)
    if clock := _CLOCK.match(cleaned):
        hour, minute = int(clock["h"]), int(clock["m"] or 0)
        meridiem = clock["ap"]
        if meridiem is None and clock["m"] is None:
            raise ValueError(f"'{expr}' is not a time: add minutes or am/pm (7:00, 7am)")
        if meridiem:
            if not 1 <= hour <= 12 or minute > 59:
                raise ValueError(f"'{expr}' is not a valid clock time")
            hour = hour % 12 + (12 if meridiem[0].lower() == "p" else 0)
        elif hour > 23 or minute > 59:
            raise ValueError(f"'{expr}' is not a valid clock time")
        return start.replace(hour=hour, minute=minute, second=0, microsecond=0)
    match = _TIME_EXPR.match(cleaned)
    if not match:
        raise ValueError(
            f"'{expr}' is not a time: use start, end, start-1h30m, end+15m or a clock time like 07:30"
        )
    base = start if match["anchor"].lower() == "start" else end
    if match["sign"] is None:
        return base
    if match["h"] is None and match["m"] is None:
        raise ValueError(f"'{expr}' has a sign but no amount (try {expr}15m)")
    delta = timedelta(hours=int(match["h"] or 0), minutes=int(match["m"] or 0))
    if match["sign"] == "-":
        delta = -delta
    return (dt_util.as_utc(base) + delta).astimezone(base.tzinfo)


# -------------------------------------------------------------------- parsing

_ICON = re.compile(r"^(?:mdi:)?([a-z0-9][a-z0-9-]*)$")
_RESERVED = {"clear", "skip"}
_KID_KEYS = {"add", "due", "clear", "items"}


def _parse_item(raw: object, where: str, problems: list[str]) -> Item | None:
    if isinstance(raw, dict) and len(raw) == 1:
        # "Pack: lunch" is read by YAML as a one-entry mapping; put it back.
        ((key, value),) = raw.items()
        raw = f"{key}: {value}"
    if not isinstance(raw, str):
        problems.append(f"{where}: each item must be text like 'Brush teeth | mdi:toothbrush'")
        return None
    text, sep, icon_raw = raw.rpartition("|")
    if not sep:
        text, icon_raw = raw, ""
    text = text.strip()
    icon_raw = icon_raw.strip().lower()
    if not text:
        problems.append(f"{where}: an item has no text ('{raw.strip()}')")
        return None
    icon = None
    if icon_raw:
        icon_match = _ICON.match(icon_raw)
        if not icon_match:
            problems.append(f"{where}: '{icon_raw}' is not an icon (use mdi:name)")
            return None
        icon = f"mdi:{icon_match.group(1)}"
    return Item(text, icon)


def _expr(value: object, where: str, field: str, problems: list[str]) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        problems.append(f"{where}: '{field}' must be a time expression")
        return None
    if (problem := validate_time_expr(value)) is not None:
        problems.append(f"{where}: '{field}': {problem}")
        return None
    return value


def parse_todo_block(description: str | None, kids: Collection[str]) -> TodoSpec | None:
    """Parse the `todo:` block in event notes.

    Returns None when there is no block. Raises TodoParseError, listing every
    problem found, when there is one that cannot be used. `kids` are the
    configured kid names; matching is case-insensitive.
    """
    if not description:
        return None
    extracted = _extract_block(description)
    if extracted is None:
        return None
    body, first_line = extracted
    known = {k.lower() for k in kids}

    try:
        data = yaml.load(body, Loader=_PlainLoader)  # noqa: S506 - plain loader, strings only
    except yaml.YAMLError as err:
        mark = getattr(err, "problem_mark", None)
        line = f"line {mark.line + first_line}: " if mark else ""
        problem = getattr(err, "problem", None) or "invalid YAML"
        raise TodoParseError([f"{line}{problem}"]) from err

    problems: list[str] = []
    if not isinstance(data, dict) or not data:
        raise TodoParseError(
            ["the todo: block needs entries under it, such as 'clear:' and a kid's name with 'items:'"]
        )
    data = {str(k).strip().lower(): v for k, v in data.items()}

    event_clear = _expr(data.get("clear"), "todo", "clear", problems)
    parsed: list[KidSpec] = []
    for name, value in data.items():
        if name in _RESERVED:
            continue
        if name not in known:
            options = ", ".join(sorted(known)) or "none"
            problems.append(f"'{name}' is not a configured kid (configured: {options})")
            continue
        if isinstance(value, list):
            value = {"items": value}
        if not isinstance(value, dict):
            problems.append(f"{name}: expected 'items:' with a list under it")
            continue
        value = {str(k).strip().lower(): v for k, v in value.items()}
        for key in value:
            if key not in _KID_KEYS:
                problems.append(f"{name}: unknown setting '{key}' (use add, due, clear, items)")
        raw_items = value.get("items")
        if not isinstance(raw_items, list) or not raw_items:
            problems.append(f"{name}: 'items:' must be a list with at least one item")
            continue
        items = [item for raw in raw_items if (item := _parse_item(raw, name, problems)) is not None]
        add = _expr(value.get("add"), name, "add", problems) or "start"
        due = _expr(value.get("due"), name, "due", problems) or "start"
        clear = _expr(value.get("clear"), name, "clear", problems)
        parsed.append(KidSpec(name, add, due, clear, tuple(items)))

    if not parsed and not problems:
        problems.append("no kid is listed under todo:")
    if problems:
        raise TodoParseError(problems)
    return TodoSpec(event_clear, tuple(parsed))


def resolve_kid_times(spec: TodoSpec, kid: KidSpec, start: datetime, end: datetime) -> KidTimes:
    """Resolve one kid's expressions for an occurrence, applying the defaults."""
    clear_expr = kid.clear or spec.clear or "end"
    times = KidTimes(
        add_at=resolve_time(kid.add, start, end),
        due=resolve_time(kid.due, start, end),
        clear_at=resolve_time(clear_expr, start, end),
    )
    if times.clear_at <= times.add_at:
        raise ValueError(
            f"{kid.kid}: clear ({clear_expr}) is not after add ({kid.add});"
            " the default clear is the event's end, so set 'clear:' for an event with no duration"
        )
    return times
