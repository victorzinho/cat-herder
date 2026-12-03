from sqlalchemy.orm import Session

from cat_herder.domain.config import Config
from cat_herder.domain.ticket import Ticket
from cat_herder.store.time_entry_repository import TimeEntryRepository
from cat_herder.store.time_source_sync_repository import TimeSourceSyncRepository


class TimeEntriesService:
    def __init__(self, config: Config, session: Session) -> None:
        self._config = config
        self._time_entry_repository = TimeEntryRepository(session)
        self._time_source_sync_repository = TimeSourceSyncRepository(session)

    def spent_hours(self, ticket: Ticket) -> float | None:
        """Hours of the entries on the ticket in the local copy.

        None if its project has no time source, or it was never synced.
        """
        project = self._config.project_of_ticket(ticket)
        if not project or not project.time:
            return None
        [origin] = self._config.time_origins([project.slug])
        if not self._time_source_sync_repository.get_last_sync(origin):
            return None
        entries = self._time_entry_repository.find(project.time, ticket_key=ticket.key)
        return sum(entry.hours for entry in entries)
