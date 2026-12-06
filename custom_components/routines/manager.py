"""Plans occurrences from calendar events and fills and clears the to-do lists."""

from __future__ import annotations

import asyncio
import hashlib
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from homeassistant.components.calendar import DATA_COMPONENT as CALENDAR_DATA
from homeassistant.components.calendar import CalendarEntity, CalendarEvent
from homeassistant.components.todo import DATA_COMPONENT as TODO_DATA
from homeassistant.components.todo import TodoListEntity
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import (
    DOMAIN,
    EVENT_ITEMS_ADDED,
    EVENT_ITEMS_CLEARED,
    LOOKAHEAD_DAYS,
    LOOKBACK_DAYS,
    RECORD_RETENTION_DAYS,
    STORAGE_KEY,
    STORAGE_VERSION,
)
from .parser import (
    Item,
    TodoParseError,
    has_todo_block,
    parse_todo_block,
    resolve_kid_times,
)

_LOGGER = logging.getLogger(__name__)

STATE_ADDED = "added"
STATE_CLEARED = "cleared"


@dataclass(frozen=True, slots=True)
class Plan:
    """What one occurrence of one event does to one kid's list."""

    key: str
    calendar: str
    summary: str
    start: datetime
    kid: str
    todo: str
    add_at: datetime
    due: datetime
    clear_at: datetime
    items: tuple[Item, ...]


def occurrence_key(calendar: str, event: CalendarEvent) -> str:
    """Identify one occurrence: calendar entity, event uid, recurrence id or start."""
    which = event.recurrence_id or event.start_datetime_local.isoformat()
    return f"{calendar}|{event.uid or event.summary}|{which}"


def _issue_id(calendar: str, event: CalendarEvent) -> str:
    digest = hashlib.sha1(f"{calendar}|{event.uid or event.summary}".encode()).hexdigest()
    return f"todo_block_{digest[:12]}"


class RoutinesManager:
    """Reads the calendars and acts on `todo:` blocks."""

    def __init__(
        self,
        hass: HomeAssistant,
        calendars: list[str],
        kids: dict[str, str],
        refresh_interval: timedelta | None,
    ) -> None:
        """Set up. `kids` maps lower-case kid names to to-do entity ids."""
        self.hass = hass
        self.calendars = calendars
        self.kids = kids
        self.refresh_interval = refresh_interval
        self._store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, STORAGE_KEY)
        self._records: dict[str, dict[str, Any]] = {}
        self._lock = asyncio.Lock()
        self._issues: dict[str, set[str]] = {}  # calendar -> issue ids it raised
        self._last_refresh: datetime | None = None
        self._warned: set[str] = set()
        self.plans: list[Plan] = []

    async def async_load(self) -> None:
        """Load the persisted records."""
        data = await self._store.async_load()
        self._records = dict((data or {}).get("records", {}))
        self._last_refresh = dt_util.utcnow()  # the calendars were just set up

    async def _async_save(self) -> None:
        await self._store.async_save({"records": self._records})

    # ---------------------------------------------------------------- tick

    async def async_tick(self) -> None:
        """Refresh calendars if due, then add and clear whatever is due now."""
        async with self._lock:
            try:
                await self._async_tick()
            except Exception:  # noqa: BLE001 - never let one bad tick kill the schedule
                _LOGGER.exception("Routines tick failed")

    async def _async_tick(self) -> None:
        now = dt_util.utcnow()
        await self._async_refresh_calendars(now)

        plans: list[Plan] = []
        # occurrence keys returned by each calendar that was read successfully
        seen: dict[str, set[str]] = {}
        for calendar in self.calendars:
            events = await self._async_events(calendar, now)
            if events is None:
                continue
            seen[calendar] = {occurrence_key(calendar, e) for e in events}
            plans.extend(self._plan_calendar(calendar, events))
        self.plans = plans

        changed = False
        by_record = {f"{p.key}|{p.kid}": p for p in plans}
        for plan in plans:
            _LOGGER.debug(
                "Plan %s '%s' (%s) %s -> %s: add %s, due %s, clear %s [%s]",
                plan.calendar,
                plan.summary,
                plan.start.isoformat(),
                plan.kid,
                plan.todo,
                plan.add_at.isoformat(),
                plan.due.isoformat(),
                plan.clear_at.isoformat(),
                self._records.get(f"{plan.key}|{plan.kid}", {}).get("state", "pending"),
            )
            changed |= await self._async_act(plan, now)

        # Records with items on the list whose event is no longer planned.
        for rec_key, rec in list(self._records.items()):
            if rec["state"] != STATE_ADDED or rec_key in by_record:
                continue
            calendar = rec["calendar"]
            gone = calendar in seen and rec["occurrence"] not in seen[calendar]
            due_to_clear = dt_util.parse_datetime(rec["clear_at"]) <= now
            if gone or due_to_clear:
                _LOGGER.debug("Clearing %s: %s", rec_key, "event removed from calendar" if gone else "due")
                changed |= await self._async_clear_record(rec)

        cutoff = now - timedelta(days=RECORD_RETENTION_DAYS)
        for rec_key, rec in list(self._records.items()):
            if rec["state"] == STATE_CLEARED and dt_util.parse_datetime(rec["clear_at"]) < cutoff:
                del self._records[rec_key]
                changed = True
        if changed:
            await self._async_save()

    # ------------------------------------------------------------ calendars

    async def _async_refresh_calendars(self, now: datetime) -> None:
        """Ask the calendar entities to refresh their source, at most every interval.

        `homeassistant.update_entity` makes a Remote Calendar re-download its feed
        (otherwise once a day) and costs nothing for calendars that poll anyway.
        """
        if self.refresh_interval is None:
            return
        if self._last_refresh and now - self._last_refresh < self.refresh_interval:
            return
        self._last_refresh = now
        try:
            async with asyncio.timeout(60):
                await self.hass.services.async_call(
                    "homeassistant",
                    "update_entity",
                    {"entity_id": self.calendars},
                    blocking=True,
                )
        except (HomeAssistantError, TimeoutError) as err:
            _LOGGER.warning("Could not refresh calendars %s: %s", self.calendars, err)

    async def _async_events(self, calendar: str, now: datetime) -> list[CalendarEvent] | None:
        entity: CalendarEntity | None = self.hass.data[CALENDAR_DATA].get_entity(calendar)
        if entity is None:
            self._warn_once(f"cal:{calendar}", "Calendar %s does not exist (yet)", calendar)
            return None
        try:
            return await entity.async_get_events(
                self.hass,
                now - timedelta(days=LOOKBACK_DAYS),
                now + timedelta(days=LOOKAHEAD_DAYS),
            )
        except Exception as err:  # noqa: BLE001 - one broken calendar must not stop the rest
            _LOGGER.warning("Could not read events from %s: %s", calendar, err)
            return None

    def _warn_once(self, key: str, msg: str, *args: object) -> None:
        if key not in self._warned:
            self._warned.add(key)
            _LOGGER.warning(msg, *args)

    # -------------------------------------------------------------- planning

    def _plan_calendar(self, calendar: str, events: list[CalendarEvent]) -> list[Plan]:
        plans: list[Plan] = []
        raised: set[str] = set()
        for event in events:
            if not has_todo_block(event.description):
                continue
            issue_id = _issue_id(calendar, event)
            try:
                spec = parse_todo_block(event.description, self.kids)
                assert spec is not None  # has_todo_block checked
                start, end = event.start_datetime_local, event.end_datetime_local
                event_plans = []
                for kid in spec.kids:
                    times = resolve_kid_times(spec, kid, start, end)
                    event_plans.append(
                        Plan(
                            key=occurrence_key(calendar, event),
                            calendar=calendar,
                            summary=event.summary,
                            start=start,
                            kid=kid.kid,
                            todo=self.kids[kid.kid],
                            add_at=times.add_at,
                            due=times.due,
                            clear_at=times.clear_at,
                            items=kid.items,
                        )
                    )
            except (TodoParseError, ValueError) as err:
                problems = err.problems if isinstance(err, TodoParseError) else [str(err)]
                _LOGGER.debug("Bad todo block in %s '%s': %s", calendar, event.summary, problems)
                raised.add(issue_id)
                ir.async_create_issue(
                    self.hass,
                    DOMAIN,
                    issue_id,
                    is_fixable=False,
                    severity=ir.IssueSeverity.WARNING,
                    translation_key="bad_todo_block",
                    translation_placeholders={
                        "calendar": self._calendar_name(calendar),
                        "summary": event.summary,
                        "when": dt_util.as_local(event.start_datetime_local).strftime("%a %d %b %H:%M"),
                        "problem": "; ".join(problems),
                    },
                )
                continue
            plans.extend(event_plans)

        for stale in self._issues.get(calendar, set()) - raised:
            ir.async_delete_issue(self.hass, DOMAIN, stale)
        self._issues[calendar] = raised
        return plans

    def _calendar_name(self, calendar: str) -> str:
        state = self.hass.states.get(calendar)
        return state.name if state else calendar

    # ---------------------------------------------------------------- acting

    def _todo_entity(self, entity_id: str) -> TodoListEntity | None:
        entity = self.hass.data[TODO_DATA].get_entity(entity_id)
        if entity is None:
            self._warn_once(f"todo:{entity_id}", "To-do list %s does not exist (yet)", entity_id)
        return entity

    async def _async_act(self, plan: Plan, now: datetime) -> bool:
        rec_key = f"{plan.key}|{plan.kid}"
        rec = self._records.get(rec_key)
        if rec is not None:
            if rec["state"] == STATE_ADDED and now >= plan.clear_at:
                rec["clear_at"] = plan.clear_at.isoformat()
                return await self._async_clear_record(rec)
            return False
        if not plan.add_at <= now < plan.clear_at:
            return False
        entity = self._todo_entity(plan.todo)
        if entity is None:
            return False

        uids: list[str] = []
        # Record first, so a failure half way never leads to a second fill.
        rec = {
            "calendar": plan.calendar,
            "occurrence": plan.key,
            "summary": plan.summary,
            "kid": plan.kid,
            "todo": plan.todo,
            "clear_at": plan.clear_at.isoformat(),
            "state": STATE_ADDED,
            "uids": uids,
        }
        self._records[rec_key] = rec
        for item in plan.items:
            before = {i.uid for i in entity.todo_items or ()}
            data: dict[str, Any] = {
                "entity_id": plan.todo,
                "item": item.text,
                "due_datetime": plan.due,
            }
            if item.icon:
                data["description"] = item.icon
            try:
                await self.hass.services.async_call("todo", "add_item", data, blocking=True)
            except HomeAssistantError as err:
                _LOGGER.error("Could not add '%s' to %s: %s", item.text, plan.todo, err)
                continue
            new = [i.uid for i in entity.todo_items or () if i.uid and i.uid not in before]
            if len(new) == 1:
                uids.append(new[0])
            else:
                _LOGGER.warning(
                    "Added '%s' to %s but could not tell which item it is (found %d new)."
                    " It will not be cleared automatically",
                    item.text,
                    plan.todo,
                    len(new),
                )
        await self._async_save()  # before anything else can interrupt
        if uids:
            self.hass.bus.async_fire(
                EVENT_ITEMS_ADDED,
                {
                    "kid": plan.kid,
                    "list": plan.todo,
                    "summary": plan.summary,
                    "count": len(uids),
                    "calendar": plan.calendar,
                },
            )
        _LOGGER.info("Added %d items for %s to %s (%s)", len(uids), plan.kid, plan.todo, plan.summary)
        return True

    async def _async_clear_record(self, rec: dict[str, Any]) -> bool:
        """Remove the items this occurrence added, and nothing else."""
        rec["state"] = STATE_CLEARED
        entity = self._todo_entity(rec["todo"])
        removed = 0
        if entity is not None:
            present = {i.uid for i in entity.todo_items or ()}
            uids = [u for u in rec["uids"] if u in present]
            if uids:
                try:
                    await self.hass.services.async_call(
                        "todo",
                        "remove_item",
                        {"entity_id": rec["todo"], "item": uids},
                        blocking=True,
                    )
                    removed = len(uids)
                except HomeAssistantError as err:
                    _LOGGER.error("Could not clear items from %s: %s", rec["todo"], err)
        if removed:
            self.hass.bus.async_fire(
                EVENT_ITEMS_CLEARED,
                {
                    "kid": rec["kid"],
                    "list": rec["todo"],
                    "summary": rec["summary"],
                    "count": removed,
                    "calendar": rec["calendar"],
                },
            )
        _LOGGER.info("Cleared %d items for %s from %s (%s)", removed, rec["kid"], rec["todo"], rec["summary"])
        return True
