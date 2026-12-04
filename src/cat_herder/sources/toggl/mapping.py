from collections.abc import Collection
from datetime import datetime

from cat_herder.domain.config import TogglSourceConfig
from cat_herder.domain.time_entry import TimeEntry, TimeEntryFlag
from cat_herder.sources.toggl.client import JsonObject


def time_entry(
    config: TogglSourceConfig,
    row: JsonObject,
    entry: JsonObject,
    space: str,
    ticket_key: str | None,
    sprint: str | None,
    flags: Collection[TimeEntryFlag],
) -> TimeEntry:
    """One of a report row's entries."""
    return TimeEntry(
        source=config.slug,
        id=str(entry['id']),
        space=space,
        person=str(row['user_id']),
        description=row['description'] or '',
        start=datetime.fromisoformat(entry['start']),
        end=datetime.fromisoformat(entry['stop']),
        ticket_key=ticket_key,
        sprint=sprint,
        flags=frozenset(flags),
    )
