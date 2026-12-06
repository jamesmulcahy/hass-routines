"""Routines: fill and clear kids' to-do lists from `todo:` blocks in calendar notes."""

from __future__ import annotations

import logging
from datetime import timedelta

import probatio
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED, EVENT_HOMEASSISTANT_STOP
from homeassistant.core import CoreState, Event, HomeAssistant, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.typing import ConfigType

from .const import (
    CONF_CALENDARS,
    CONF_KIDS,
    CONF_REFRESH_INTERVAL,
    DEFAULT_REFRESH_INTERVAL,
    DOMAIN,
)
from .manager import RoutinesManager

_LOGGER = logging.getLogger(__name__)

TICK_INTERVAL = timedelta(minutes=1)

CONFIG_SCHEMA = probatio.Schema(
    {
        DOMAIN: probatio.Schema(
            {
                probatio.Required(CONF_CALENDARS): probatio.All(
                    cv.ensure_list, [cv.entity_domain("calendar")]
                ),
                probatio.Required(CONF_KIDS): probatio.All(
                    {cv.string: cv.entity_domain("todo")},
                    probatio.Length(min=1),
                ),
                probatio.Optional(CONF_REFRESH_INTERVAL, default=DEFAULT_REFRESH_INTERVAL): probatio.All(
                    probatio.Coerce(int), probatio.Range(min=0)
                ),
            }
        )
    },
    extra=probatio.ALLOW_EXTRA,
)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up from the `routines:` block in configuration.yaml."""
    if DOMAIN not in config:
        return True
    conf = config[DOMAIN]
    refresh = conf[CONF_REFRESH_INTERVAL]
    manager = RoutinesManager(
        hass,
        conf[CONF_CALENDARS],
        {name.lower(): entity_id for name, entity_id in conf[CONF_KIDS].items()},
        timedelta(minutes=refresh) if refresh else None,
    )
    await manager.async_load()
    hass.data[DOMAIN] = manager

    async def _tick(_: object = None) -> None:
        await manager.async_tick()

    unsub = async_track_time_interval(hass, _tick, TICK_INTERVAL, name="routines tick")

    @callback
    def _stop(_: Event) -> None:
        unsub()

    hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _stop)

    async def _started(_: Event) -> None:
        await manager.async_tick()

    if hass.state is CoreState.running:
        hass.async_create_task(_tick(), name="routines first tick")
    else:
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, _started)
    return True
