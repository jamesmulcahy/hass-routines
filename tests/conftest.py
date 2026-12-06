"""Shared fixtures: a fake calendar, local to-do lists and a way to start the integration."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from homeassistant.components.calendar import CalendarEntity, CalendarEvent
from homeassistant.config_entries import ConfigEntry, ConfigFlow
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.setup import async_setup_component
from pytest_homeassistant.common import (
    MockConfigEntry,
    MockModule,
    MockPlatform,
    mock_config_flow,
    mock_integration,
    mock_platform,
)

LA = ZoneInfo("America/Los_Angeles")

# Monday 2026-12-07; the School Bus leaves at 09:05
BUS = datetime(2026, 12, 7, 9, 5, tzinfo=LA)

NOTES = """todo:
  clear: start+15m
  oliver:
    add: start-2h
    items:
      - Eat breakfast | mdi:food
      - Brush teeth | mdi:toothbrush
  alex:
    add: start-2h
    due: start-10m
    items:
      - Eat breakfast | mdi:food
      - Brush teeth | mdi:toothbrush
      - Shoes & bag
"""


def make_event(
    start: datetime = BUS,
    description: str | None = NOTES,
    summary: str = "School Bus",
    uid: str = "bus-1",
    recurrence_id: str | None = None,
    duration: timedelta = timedelta(0),
) -> CalendarEvent:
    """Build a calendar event (zero duration by default, like the real one)."""
    return CalendarEvent(
        start=start,
        end=start + duration,
        summary=summary,
        description=description,
        uid=uid,
        recurrence_id=recurrence_id,
    )


class FakeFlow(ConfigFlow):
    """Lets the fake integration have a config entry."""

    VERSION = 1


class FakeCalendar(CalendarEntity):
    """A calendar whose events a test can change at will."""

    _attr_name = "Fake"
    _attr_should_poll = False

    def __init__(self) -> None:
        """Start empty."""
        self.events: list[CalendarEvent] = []
        self.updates = 0

    @property
    def event(self) -> CalendarEvent | None:
        """No next-event state needed."""
        return None

    async def async_get_events(
        self, hass: HomeAssistant, start_date: datetime, end_date: datetime
    ) -> list[CalendarEvent]:
        """Return the events overlapping the range (a zero-length event counts at its start)."""
        return [
            e
            for e in self.events
            if e.start_datetime_local < end_date
            and max(e.end_datetime_local, e.start_datetime_local) >= start_date
        ]

    async def async_update(self) -> None:
        """Count refresh requests."""
        self.updates += 1


@pytest.fixture(autouse=True)
async def _la_timezone(hass: HomeAssistant) -> None:
    await hass.config.async_set_time_zone("America/Los_Angeles")


@pytest.fixture
async def calendar(hass: HomeAssistant) -> AsyncIterator[FakeCalendar]:
    """A fake `calendar.fake` entity."""
    entity = FakeCalendar()

    async def _setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
        await hass.config_entries.async_forward_entry_setups(entry, [Platform.CALENDAR])

    async def _platform(hass: HomeAssistant, entry: ConfigEntry, add: AddConfigEntryEntitiesCallback) -> None:
        add([entity])

    mock_integration(hass, MockModule("fake_calendar", async_setup_entry=_setup_entry))
    mock_platform(hass, "fake_calendar.config_flow")
    cf = mock_config_flow("fake_calendar", FakeFlow)
    cf.__enter__()
    mock_platform(hass, "fake_calendar.calendar", MockPlatform(async_setup_entry=_platform))
    entry = MockConfigEntry(domain="fake_calendar")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    yield entity
    cf.__exit__(None, None, None)


@pytest.fixture
async def lists(hass: HomeAssistant, calendar: FakeCalendar) -> None:
    """Local to-do lists `todo.oliver_routine` and `todo.alex_routine`."""
    storage = Path(hass.config.path(".storage"))
    storage.mkdir(parents=True, exist_ok=True)
    for stale in storage.glob("local_todo.*.ics"):
        stale.unlink()
    for key, name in (("oliver", "Oliver Routine"), ("alex", "Alex Routine")):
        entry = MockConfigEntry(
            domain="local_todo",
            data={"storage_key": f"{key}_routine", "todo_list_name": name},
        )
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def get_items(hass: HomeAssistant, entity_id: str) -> list[dict[str, Any]]:
    """Return the items of a to-do list."""
    result = await hass.services.async_call(
        "todo", "get_items", {"entity_id": entity_id}, blocking=True, return_response=True
    )
    return result[entity_id]["items"]


async def add_by_hand(hass: HomeAssistant, entity_id: str, summary: str) -> None:
    """Add an item the way a parent would."""
    await hass.services.async_call(
        "todo", "add_item", {"entity_id": entity_id, "item": summary}, blocking=True
    )


KID_CONFIG = {
    "calendars": ["calendar.fake"],
    "kids": {"oliver": "todo.oliver_routine", "alex": "todo.alex_routine"},
    "refresh_interval": 0,
}


@pytest.fixture
def start_routines(hass: HomeAssistant, lists: None) -> Callable[..., Any]:
    """Start the integration with the fake calendar and both lists."""

    async def _start(**overrides: Any) -> Any:
        conf = {**KID_CONFIG, **overrides}
        assert await async_setup_component(hass, "routines", {"routines": conf})
        await hass.async_block_till_done()
        return hass.data["routines"]

    return _start
