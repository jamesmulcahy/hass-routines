"""Integration tests: a fake calendar, local to-do lists and frozen time."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component
from pytest_homeassistant.common import MockConfigEntry, async_capture_events, async_fire_time_changed

from custom_components.routines.manager import RoutinesManager

from .conftest import BUS, KID_CONFIG, LA, FakeCalendar, add_by_hand, get_items, make_event

OLIVER = "todo.oliver_routine"
ALEX = "todo.alex_routine"


def at(hour: int, minute: int = 0, day: int = 7) -> datetime:
    """A local time on the test day."""
    return datetime(2026, 12, day, hour, minute, tzinfo=LA)


async def test_adds_at_the_right_time_with_icon_and_due(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    calendar: FakeCalendar,
    start_routines: Callable[..., Any],
) -> None:
    """Nothing before `add`; then each kid gets their items, in order, with icon and due."""
    calendar.events = [make_event()]
    added = async_capture_events(hass, "routines_items_added")

    freezer.move_to(at(7, 4))
    manager = await start_routines()
    assert await get_items(hass, OLIVER) == []
    assert await get_items(hass, ALEX) == []

    freezer.move_to(at(7, 5))
    await manager.async_tick()
    await hass.async_block_till_done()

    oliver = await get_items(hass, OLIVER)
    assert [i["summary"] for i in oliver] == ["Eat breakfast", "Brush teeth"]
    assert [i["description"] for i in oliver] == ["mdi:food", "mdi:toothbrush"]
    assert {i["due"] for i in oliver} == {"2026-12-07T09:05:00-08:00"}

    alex = await get_items(hass, ALEX)
    assert [i["summary"] for i in alex] == ["Eat breakfast", "Brush teeth", "Shoes & bag"]
    assert alex[2].get("description") is None
    assert {i["due"] for i in alex} == {"2026-12-07T08:55:00-08:00"}

    assert {(e.data["kid"], e.data["list"], e.data["summary"], e.data["count"]) for e in added} == {
        ("oliver", OLIVER, "School Bus", 2),
        ("alex", ALEX, "School Bus", 3),
    }

    # later ticks do not add again
    freezer.move_to(at(8, 0))
    await manager.async_tick()
    assert len(await get_items(hass, OLIVER)) == 2
    assert len(added) == 2


async def test_appends_to_existing_items(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    calendar: FakeCalendar,
    start_routines: Callable[..., Any],
) -> None:
    """Items already on the list stay; ours go after them."""
    await add_by_hand(hass, OLIVER, "Take vitamins")
    calendar.events = [make_event()]
    freezer.move_to(at(7, 30))
    await start_routines()
    summaries = [i["summary"] for i in await get_items(hass, OLIVER)]
    assert summaries[0] == "Take vitamins"
    assert summaries[1:] == ["Eat breakfast", "Brush teeth"]


async def test_clear_removes_only_its_own_items(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    calendar: FakeCalendar,
    start_routines: Callable[..., Any],
) -> None:
    """A hand-added item and another event's items survive; ticked items of ours go."""
    other_notes = (
        "todo:\n  clear: start+1h\n  oliver:\n    add: start\n    items:\n      - Piano | mdi:piano\n"
    )
    calendar.events = [
        make_event(),
        make_event(start=at(10, 0), description=other_notes, summary="Piano", uid="piano"),
    ]
    cleared = async_capture_events(hass, "routines_items_cleared")
    freezer.move_to(at(8, 0))
    manager = await start_routines()
    await add_by_hand(hass, OLIVER, "Hand-added")
    assert len(await get_items(hass, OLIVER)) == 3

    # tick one of our items
    await hass.services.async_call(
        "todo",
        "update_item",
        {"entity_id": OLIVER, "item": "Eat breakfast", "status": "completed"},
        blocking=True,
    )

    freezer.move_to(at(9, 20))  # bus clear time
    await manager.async_tick()
    await hass.async_block_till_done()
    assert [i["summary"] for i in await get_items(hass, OLIVER)] == ["Hand-added"]
    assert await get_items(hass, ALEX) == []
    assert {(e.data["kid"], e.data["count"]) for e in cleared} == {("oliver", 2), ("alex", 3)}

    freezer.move_to(at(10, 5))  # the other event adds its own item, which must survive the bus clear
    await manager.async_tick()
    assert [i["summary"] for i in await get_items(hass, OLIVER)] == ["Hand-added", "Piano"]
    freezer.move_to(at(11, 0))
    await manager.async_tick()
    assert [i["summary"] for i in await get_items(hass, OLIVER)] == ["Hand-added"]


async def test_catch_up_on_start(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    calendar: FakeCalendar,
    start_routines: Callable[..., Any],
) -> None:
    """Starting inside the add..clear window fills the lists."""
    calendar.events = [make_event()]
    freezer.move_to(at(9, 0))
    await start_routines()
    assert len(await get_items(hass, OLIVER)) == 2
    assert len(await get_items(hass, ALEX)) == 3


async def test_restart_does_not_add_twice_and_still_clears(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    calendar: FakeCalendar,
    start_routines: Callable[..., Any],
    hass_storage: dict[str, Any],
) -> None:
    """A new manager reading the stored records neither duplicates nor forgets its items."""
    calendar.events = [make_event()]
    freezer.move_to(at(8, 0))
    await start_routines()
    assert len(await get_items(hass, OLIVER)) == 2

    restarted = RoutinesManager(hass, KID_CONFIG["calendars"], {"oliver": OLIVER, "alex": ALEX}, None)
    await restarted.async_load()
    await restarted.async_tick()
    assert len(await get_items(hass, OLIVER)) == 2

    freezer.move_to(at(9, 30))
    again = RoutinesManager(hass, KID_CONFIG["calendars"], {"oliver": OLIVER, "alex": ALEX}, None)
    await again.async_load()
    await again.async_tick()
    assert await get_items(hass, OLIVER) == []
    assert await get_items(hass, ALEX) == []


async def test_clear_after_restart_when_event_is_gone(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    calendar: FakeCalendar,
    start_routines: Callable[..., Any],
) -> None:
    """Deleting today's occurrence in the calendar takes its items off the lists."""
    calendar.events = [make_event()]
    freezer.move_to(at(8, 0))
    manager = await start_routines()
    assert len(await get_items(hass, OLIVER)) == 2
    calendar.events = []
    await manager.async_tick()
    assert await get_items(hass, OLIVER) == []
    assert await get_items(hass, ALEX) == []


async def test_each_occurrence_acts_once(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    calendar: FakeCalendar,
    start_routines: Callable[..., Any],
) -> None:
    """A kid's finished-and-removed items are not put back; the next occurrence is separate."""
    calendar.events = [
        make_event(recurrence_id="20261207T090500"),
        make_event(start=BUS + timedelta(days=1), recurrence_id="20261208T090500"),
    ]
    freezer.move_to(at(8, 0))
    manager = await start_routines()
    for item in await get_items(hass, OLIVER):
        await hass.services.async_call(
            "todo", "remove_item", {"entity_id": OLIVER, "item": item["uid"]}, blocking=True
        )
    await manager.async_tick()
    await manager.async_tick()
    assert await get_items(hass, OLIVER) == []

    freezer.move_to(at(7, 30, day=8))  # Tuesday's occurrence
    await manager.async_tick()
    assert len(await get_items(hass, OLIVER)) == 2


async def test_repair_issue_raised_and_cleared(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    calendar: FakeCalendar,
    start_routines: Callable[..., Any],
) -> None:
    """A bad block raises an issue naming the event; fixing the notes clears it."""
    bad = "todo:\n  bob:\n    items:\n      - Teeth\n  oliver:\n    add: soonish\n    items:\n      - Shoes\n"
    calendar.events = [make_event(description=bad), make_event(description="Just a note", uid="x")]
    freezer.move_to(at(8, 0))
    manager = await start_routines()
    registry = ir.async_get(hass)
    issues = [i for i in registry.issues.values() if i.domain == "routines"]
    assert len(issues) == 1
    placeholders = issues[0].translation_placeholders
    assert placeholders is not None
    assert placeholders["summary"] == "School Bus"
    assert "bob" in placeholders["problem"]
    assert "soonish" in placeholders["problem"]
    assert issues[0].translation_key == "bad_todo_block"
    assert await get_items(hass, OLIVER) == []  # nothing is half-done

    calendar.events = [make_event()]
    await manager.async_tick()
    assert not [i for i in registry.issues.values() if i.domain == "routines"]
    assert len(await get_items(hass, OLIVER)) == 2


async def test_zero_length_event_without_clear_is_reported(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    calendar: FakeCalendar,
    start_routines: Callable[..., Any],
) -> None:
    """The default clear is the event's end, which for a zero-length event is not after `add`."""
    calendar.events = [make_event(description="todo:\n  oliver:\n    items:\n      - Teeth\n")]
    freezer.move_to(at(9, 0))
    await start_routines()
    issues = [i for i in ir.async_get(hass).issues.values() if i.domain == "routines"]
    assert len(issues) == 1
    assert "not after add" in (issues[0].translation_placeholders or {})["problem"]


async def test_tick_runs_every_minute(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    calendar: FakeCalendar,
    start_routines: Callable[..., Any],
) -> None:
    """The interval tick adds without anyone calling the manager."""
    calendar.events = [make_event()]
    freezer.move_to(at(7, 0))
    await start_routines()
    assert await get_items(hass, OLIVER) == []
    freezer.move_to(
        at(
            7,
            5,
        )
    )
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(await get_items(hass, OLIVER)) == 2


async def test_calendars_are_refreshed_on_an_interval(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    calendar: FakeCalendar,
    start_routines: Callable[..., Any],
) -> None:
    """Calendars are asked to refresh their source at most once per interval."""
    assert await async_setup_component(hass, "homeassistant", {})
    freezer.move_to(at(6, 0))
    manager = await start_routines(refresh_interval=15)
    assert calendar.updates == 0  # just set up
    freezer.move_to(at(6, 10))
    await manager.async_tick()
    assert calendar.updates == 0
    freezer.move_to(at(6, 16))
    await manager.async_tick()
    assert calendar.updates == 1
    freezer.move_to(at(6, 20))
    await manager.async_tick()
    assert calendar.updates == 1
    freezer.move_to(at(6, 31))
    await manager.async_tick()
    assert calendar.updates == 2


async def test_real_feed_through_remote_calendar(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    lists: None,
) -> None:
    """The School Bus event from the real feed, read through Remote Calendar."""
    from pathlib import Path

    ics = Path(__file__).parent.joinpath("fixtures/kids.ics").read_text()
    response = MagicMock(text=ics)
    freezer.move_to(at(7, 10))
    with patch(
        "homeassistant.components.remote_calendar.coordinator.get_calendar",
        AsyncMock(return_value=response),
    ):
        entry = MockConfigEntry(
            domain="remote_calendar",
            data={"calendar_name": "Kids Routine", "url": "https://example.invalid/kids.ics"},
        )
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert hass.states.get("calendar.kids_routine") is not None

        conf = {**KID_CONFIG, "calendars": ["calendar.kids_routine"]}
        assert await async_setup_component(hass, "routines", {"routines": conf})
        await hass.async_block_till_done()
        manager = hass.data["routines"]

        assert [i["summary"] for i in await get_items(hass, OLIVER)] == ["Eat breakfast", "Brush teeth"]
        alex = await get_items(hass, ALEX)
        assert [i["summary"] for i in alex] == ["Eat breakfast", "Brush teeth", "Shoes & bag"]
        assert alex[0]["description"] == "mdi:food"
        assert alex[0]["due"] == "2026-12-07T08:55:00-08:00"

        freezer.move_to(at(9, 21))
        await manager.async_tick()
        assert await get_items(hass, OLIVER) == []
        assert await get_items(hass, ALEX) == []
