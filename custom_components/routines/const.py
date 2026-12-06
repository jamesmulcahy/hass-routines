"""Constants for the Routines integration."""

DOMAIN = "routines"

CONF_CALENDARS = "calendars"
CONF_KIDS = "kids"
CONF_REFRESH_INTERVAL = "refresh_interval"

DEFAULT_REFRESH_INTERVAL = 15  # minutes

EVENT_ITEMS_ADDED = "routines_items_added"
EVENT_ITEMS_CLEARED = "routines_items_cleared"

# How far around "now" calendar events are read. An occurrence is only acted on
# while it is inside this window, so `add` may be up to LOOKAHEAD before the
# event starts.
LOOKBACK_DAYS = 1
LOOKAHEAD_DAYS = 2

# Occurrence records are kept this long after their clear time, so an event that
# is still returned by the calendar is never acted on twice.
RECORD_RETENTION_DAYS = 3

STORAGE_KEY = "routines.state"
STORAGE_VERSION = 1
