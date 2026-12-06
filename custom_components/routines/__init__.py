"""Routines: calendar-driven to-do lists."""

from __future__ import annotations

import homeassistant.helpers.config_validation as cv

DOMAIN = "routines"

CONFIG_SCHEMA = cv.empty_config_schema(DOMAIN)
