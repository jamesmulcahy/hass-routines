"""Tests for parsing `todo:` blocks and time expressions."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from custom_components.routines.parser import (
    Item,
    TodoParseError,
    has_todo_block,
    normalise,
    parse_todo_block,
    resolve_kid_times,
    resolve_time,
)

KIDS = ["oliver", "alex"]
LA = ZoneInfo("America/Los_Angeles")

# The School Bus event's notes, exactly as Home Assistant returns them.
SCHOOL_BUS = (
    'todo:\n    clear: start+15m          # default: the event\'s end. Also "end+1h", '
    'or a clock time like "23:59"\n    oliver:\n      add: start-2h\n      items:\n'
    "        - Eat breakfast | mdi:food\n        - Brush teeth | mdi:toothbrush\n"
    "    alex:\n      add: start-2h\n      due: start-10m          # default: the event's start\n"
    "      items:\n        - Eat breakfast | mdi:food\n        - Brush teeth | mdi:toothbrush\n"
    "        - Shoes & bag"
)


def test_school_bus_fixture() -> None:
    spec = parse_todo_block(SCHOOL_BUS, KIDS)
    assert spec is not None
    assert spec.clear == "start+15m"
    oliver, alex = spec.kids
    assert (oliver.kid, oliver.add, oliver.due, oliver.clear) == ("oliver", "start-2h", "start", None)
    assert oliver.items == (Item("Eat breakfast", "mdi:food"), Item("Brush teeth", "mdi:toothbrush"))
    assert (alex.kid, alex.due) == ("alex", "start-10m")
    assert alex.items[-1] == Item("Shoes & bag", None)


def test_school_bus_times() -> None:
    spec = parse_todo_block(SCHOOL_BUS, KIDS)
    assert spec is not None
    start = datetime(2026, 12, 7, 9, 5, tzinfo=LA)
    times = resolve_kid_times(spec, spec.kids[1], start, start)
    assert times.add_at == datetime(2026, 12, 7, 7, 5, tzinfo=LA)
    assert times.due == datetime(2026, 12, 7, 8, 55, tzinfo=LA)
    assert times.clear_at == datetime(2026, 12, 7, 9, 20, tzinfo=LA)


def test_literal_backslash_n_notes() -> None:
    """Notes that arrive with a literal backslash-n still parse."""
    spec = parse_todo_block(SCHOOL_BUS.replace("\n", "\\n"), KIDS)
    assert spec is not None
    assert len(spec.kids) == 2


def test_ics_fixture_description() -> None:
    """The real feed's notes parse after iCalendar unfolding and unescaping."""
    raw = Path(__file__).parent.joinpath("fixtures/kids.ics").read_text()
    unfolded = raw.replace("\n ", "")
    line = next(x for x in unfolded.splitlines() if x.startswith("DESCRIPTION:"))
    description = line.removeprefix("DESCRIPTION:").replace("\\n", "\n").replace("\\,", ",")
    spec = parse_todo_block(description, KIDS)
    assert spec is not None
    assert [k.kid for k in spec.kids] == ["oliver", "alex"]


def test_no_block_is_none() -> None:
    assert parse_todo_block(None, KIDS) is None
    assert parse_todo_block("Pick up the bus pass", KIDS) is None
    assert not has_todo_block("Remember todo items tomorrow")
    assert has_todo_block("hi\ntodo:\n  oliver:\n    items: [a]")


def test_text_outside_block_is_ignored() -> None:
    notes = "Bring the form\n\ntodo:\n  oliver:\n    items:\n      - Teeth\nCall mum: 5pm\n- not an item"
    spec = parse_todo_block(notes, KIDS)
    assert spec is not None
    assert spec.kids[0].items == (Item("Teeth"),)


def test_indented_block_and_capitalised_names() -> None:
    notes = "Notes\n        Todo:\n          Clear: End+30m\n          Oliver:\n            Add: Start-1h\n            Items:\n              - Teeth | MDI:Toothbrush\n"
    spec = parse_todo_block(notes, KIDS)
    assert spec is not None
    assert spec.clear == "End+30m"
    assert spec.kids[0].kid == "oliver"
    assert spec.kids[0].items == (Item("Teeth", "mdi:toothbrush"),)


def test_kid_shorthand_list_and_icon_without_prefix() -> None:
    spec = parse_todo_block("todo:\n  alex:\n    - Shoes | shoe-sneaker\n    - Bag\n", KIDS)
    assert spec is not None
    assert spec.kids[0].items == (Item("Shoes", "mdi:shoe-sneaker"), Item("Bag"))
    assert (spec.kids[0].add, spec.kids[0].due) == ("start", "start")


def test_colon_in_item_text_and_odd_scalars() -> None:
    spec = parse_todo_block(
        "todo:\n  clear: 23:59\n  alex:\n    items:\n      - Pack: lunch\n      - Yes\n      - 5\n", KIDS
    )
    assert spec is not None
    assert spec.clear == "23:59"
    assert [i.text for i in spec.kids[0].items] == ["Pack: lunch", "Yes", "5"]


def test_smart_punctuation() -> None:
    notes = "todo:\n  clear: start+15m\n  alex:\n    items:\n— Don’t forget “bag” | mdi:bag-personal\n"
    # a typographic dash that begins a list item is a list marker again
    notes = notes.replace("— ", "      — ")
    spec = parse_todo_block(notes, KIDS)
    assert spec is not None
    assert spec.kids[0].items == (Item('Don\'t forget "bag"', "mdi:bag-personal"),)


def test_tabs_html_and_entities() -> None:
    notes = (
        "<div>Please note</div><div>todo:</div>"
        "<div>\talex:</div><div>\t\titems:</div>"
        "<div>\t\t\t- Shoes &amp; bag | mdi:bag-personal</div><br>"
        "<p>\t\t\t- Teeth</p>"
    )
    spec = parse_todo_block(notes, KIDS)
    assert spec is not None
    assert [i.text for i in spec.kids[0].items] == ["Shoes & bag", "Teeth"]


def test_normalise_basics() -> None:
    assert normalise("a b\tc") == "a b  c"
    assert normalise("’x”") == "'x\""
    assert normalise("<b>x</b><br/>y") == "x\ny"


@pytest.mark.parametrize(
    ("notes", "fragment"),
    [
        ("todo:\n  bob:\n    items:\n      - a", "'bob' is not a configured kid"),
        ("todo:\n  alex:\n    add: soonish\n    items:\n      - a", "'soonish' is not a time"),
        ("todo:\n  alex:\n    add: start-\n    items:\n      - a", "no amount"),
        ("todo:\n  alex:\n    items:\n      - a | not an icon!", "is not an icon"),
        ("todo:\n  alex:\n    items:\n      - ' | mdi:food'", "has no text"),
        ("todo:\n  alex:\n    items: []", "at least one item"),
        ("todo:\n  alex:\n    colour: red\n    items:\n      - a", "unknown setting 'colour'"),
        ("todo:\n  clear: 25:99\n  alex:\n    items:\n      - a", "not a valid clock time"),
        ("todo:\n  alex: [unclosed\n", "line"),
        ("todo:\n", "needs entries"),
        ("todo:\n  clear: end+1h\n", "no kid is listed"),
    ],
)
def test_bad_blocks(notes: str, fragment: str) -> None:
    with pytest.raises(TodoParseError) as err:
        parse_todo_block(notes, KIDS)
    assert fragment in "; ".join(err.value.problems)


def test_all_problems_reported() -> None:
    notes = "todo:\n  bob:\n    items:\n      - a\n  alex:\n    add: later\n    items:\n      - b\n"
    with pytest.raises(TodoParseError) as err:
        parse_todo_block(notes, KIDS)
    assert len(err.value.problems) == 2


START = datetime(2026, 12, 7, 9, 5, tzinfo=LA)
END = START + timedelta(hours=1)


@pytest.mark.parametrize(
    ("expr", "expected"),
    [
        ("start", START),
        ("end", END),
        ("start-2h", START - timedelta(hours=2)),
        ("start - 1h30m", START - timedelta(minutes=90)),
        ("start-1h 30m", START - timedelta(minutes=90)),
        ("start+15m", START + timedelta(minutes=15)),
        ("END+1H", END + timedelta(hours=1)),
        ("start−2h", START - timedelta(hours=2)),
        ("start–2h", START - timedelta(hours=2)),
        ("23:59", datetime(2026, 12, 7, 23, 59, tzinfo=LA)),
        ("7:30", datetime(2026, 12, 7, 7, 30, tzinfo=LA)),
        ("7am", datetime(2026, 12, 7, 7, 0, tzinfo=LA)),
        ("9:10am", datetime(2026, 12, 7, 9, 10, tzinfo=LA)),
        ("12am", datetime(2026, 12, 7, 0, 0, tzinfo=LA)),
        ("12:30 PM", datetime(2026, 12, 7, 12, 30, tzinfo=LA)),
        ("5pm", datetime(2026, 12, 7, 17, 0, tzinfo=LA)),
    ],
)
def test_time_expressions(expr: str, expected: datetime) -> None:
    assert resolve_time(expr, START, END) == expected


def test_offsets_are_exact_across_dst() -> None:
    """2 h before 02:30 the morning clocks go forward is 2 h of real time."""
    start = datetime(2026, 3, 8, 3, 30, tzinfo=LA)  # first PDT morning
    result = resolve_time("start-2h", start, start)
    assert result.astimezone(UTC) == start.astimezone(UTC) - timedelta(hours=2)


@pytest.mark.parametrize(
    "expr", ["", "tomorrow", "start*2", "2h", "start+h", "start+5", "24:00", "7", "13pm", "0am", "7:60am"]
)
def test_bad_time_expressions(expr: str) -> None:
    with pytest.raises(ValueError, match="time|amount"):
        resolve_time(expr, START, END)


def test_clear_must_follow_add() -> None:
    """The default clear is the event's end, so a zero-length event needs `clear:`."""
    spec = parse_todo_block("todo:\n  alex:\n    items:\n      - a\n", KIDS)
    assert spec is not None
    with pytest.raises(ValueError, match="not after add"):
        resolve_kid_times(spec, spec.kids[0], START, START)


def test_library_day_block_with_12_hour_times() -> None:
    notes = "todo:\n    clear: 9:10am\n    oliver:\n      add: 7am\n      items:\n        - Library Books\n\n"
    spec = parse_todo_block(notes, ["oliver"])
    assert spec is not None
    kid = spec.kids[0]
    times = resolve_kid_times(spec, kid, START, END)
    assert times.add_at == datetime(2026, 12, 7, 7, 0, tzinfo=LA)
    assert times.clear_at == datetime(2026, 12, 7, 9, 10, tzinfo=LA)
