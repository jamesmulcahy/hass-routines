# Routines for Home Assistant

Fill and clear to-do lists from your calendar. Put a `todo:` block in a calendar event's notes, and
shortly before the event this integration adds the items to each child's to-do list, with a due time
and an icon; after the event it takes exactly those items off again.

It is built for kids' routines ("Eat breakfast", "Brush teeth", "Shoes & bag" before the school bus), but
nothing in it is specific to kids: a list per person, filled on a schedule you manage from your phone's
calendar app, so recurrence, one-off changes and skipped days are just calendar edits.

- Reads any calendar entity (Remote Calendar, CalDAV, Google, local, ...).
- Items go to any `todo` entity, in the order you wrote them, with the icon in the item's description
  and the deadline in `due`.
- Clears only what it added. Items you add by hand, or that other events added, stay.
- Catches up after a restart, and acts once per occurrence of an event.
- Mistakes in the notes raise a repair issue that names the event and the problem.

## Install

With [HACS](https://hacs.xyz): HACS > three-dot menu > Custom repositories > add
`https://github.com/jamesmulcahy/hass-routines` as type *Integration*, then download **Routines** and
restart Home Assistant.

Manually: copy `custom_components/routines` into your Home Assistant `custom_components` folder and restart.

Requires Home Assistant 2026.11 or newer.

## Configure

Routines is configured in `configuration.yaml` (it is a single, small block, and the names of your kids
and lists are not something a form makes easier):

```yaml
routines:
  calendars:
    - calendar.kids_routine          # one or more calendar entities
  kids:
    oliver: todo.oliver_routine      # name used in the notes -> to-do list
    alex: todo.alex_routine
  refresh_interval: 15               # minutes, default 15; 0 turns it off (see below)
```

Restart Home Assistant after changing it. A to-do list needs to support due dates with a time and
descriptions; the built-in Local To-do list does.

## The `todo:` block

Write it anywhere in an event's notes. Text before and after it is ignored.

```yaml
todo:
  clear: start+15m          # default: the event's end. Also "end+1h", or a clock time like "23:59" or "9:10am"
  oliver:
    add: start-2h           # default: the event's start
    items:
      - Eat breakfast | mdi:food
      - Brush teeth | mdi:toothbrush
  alex:
    add: start-2h
    due: start-10m          # default: the event's start
    items:
      - Eat breakfast | mdi:food
      - Brush teeth | mdi:toothbrush
      - Shoes & bag
```

- **`add`** is when the kid's items appear. **`due`** is the deadline set on every item (what a panel or
  card counts down to). **`clear`** is when the items this event added are removed. A kid's own `clear`
  overrides the one at the top.
- **Times** are `start` or `end` of the event with an optional offset (`start-2h`, `end+15m`,
  `start-1h30m`), or a clock time (`07:30`, or 12-hour: `7am`, `9:10pm`) on the event's date, in Home Assistant's time zone.
  Defaults: `add` = start, `due` = start, `clear` = end. An event with no duration therefore needs a
  `clear:`.
- **Items** are `Text | mdi:icon`. The icon is optional (the `mdi:` prefix is too); it is stored as the
  item's description. A kid's list can also be written directly under their name.
- Names are matched ignoring case, so `Oliver:` works. A name that is not under `kids:` in the
  configuration is an error.

### What the integration forgives

The notes are usually typed on a phone, so before parsing it strips HTML, turns tabs and non-breaking
spaces into spaces, straightens curly quotes, turns a typographic dash that starts a list item (`—`, `–`)
back into `-`, and accepts `Todo:` and `To-do:`. The block may be indented.

### When something is wrong

A block that cannot be used (bad YAML, an unknown kid, a bad time, a `clear` that is not after `add`)
raises a repair issue under Settings > Repairs, naming the calendar, the event, its date and every
problem found. Nothing from that event is added until it is fixed, and the issue disappears by itself
once the notes parse. Events without a `todo:` line are ignored silently.

## How it behaves

- Every minute, it reads each calendar from a day ago to two days ahead and works out, for each
  occurrence and kid, when to add and clear. `add` can therefore be at most two days before the event.
  Run Home Assistant with debug logging for `custom_components.routines` to see the plan.
- Each occurrence acts once, keyed by calendar, event uid and the occurrence's recurrence id (or start).
  Items you remove by hand are not put back. The ids of the items it added are saved (in
  `.storage/routines.state`) so that clearing works after a restart.
- If Home Assistant starts between an occurrence's `add` and `clear`, the items are added then. Past
  `clear`, anything it added and left behind is removed.
- If you delete an occurrence from the calendar after its items were added, they are removed on the
  next tick. Editing the notes after the items were added changes nothing for that occurrence.
- Events fired, for automations: `routines_items_added` and `routines_items_cleared`, each with `kid`,
  `list` (the to-do entity), `summary` (the event title), `count` and `calendar`.

### How quickly calendar edits arrive

An edit made on your phone has to reach Home Assistant before the `add` time. That depends on the
calendar integration:

| Integration | Refreshes its data |
|---|---|
| Remote Calendar (an `.ics` URL) | once every 24 hours |
| CalDAV | every event query goes to the server, so changes are seen immediately; its "next event" state refreshes every 15 minutes |

Remote Calendar's daily refresh is too slow for same-morning edits, so Routines asks each configured
calendar to refresh (the `homeassistant.update_entity` action) every `refresh_interval` minutes, 15 by
default. For an `.ics` feed that is one small download per quarter hour. Set it to `0` to leave refreshing
to the calendar integration.

## Not yet

- `skip: no_school` (skip a day by a school-calendar rule). For now delete or move that day's occurrence
  in the calendar.
- Prompts, goals, rewards and unlocking tasks in order.

## Development

```sh
uv venv --python 3.14 && uv pip install -r requirements_test.txt
.venv/bin/pytest
.venv/bin/ruff check . && .venv/bin/ruff format --check .
```

Tests use `pytest-homeassistant` (the testing package published from Home Assistant core, released in step
with each Home Assistant version) and include a fixture copy of a real calendar feed.
