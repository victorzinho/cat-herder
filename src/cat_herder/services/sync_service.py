import logging
from collections.abc import Collection, Iterable, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from cat_herder.domain.config import Config
from cat_herder.domain.time_entry import TimeEntry, TimeEntryFlag
from cat_herder.sources.errors import SourceError, SourceUnreachable
from cat_herder.sources.ticket_source import TicketSource
from cat_herder.sources.time_source import TimeSource
from cat_herder.store.sprint_repository import SprintRepository
from cat_herder.store.ticket_repository import TicketRepository
from cat_herder.store.ticket_space_sync_repository import TicketSpaceSyncRepository
from cat_herder.store.time_entry_repository import TimeEntryRepository
from cat_herder.store.time_source_sync_repository import TimeSourceSync, TimeSourceSyncRepository

_logger = logging.getLogger(__name__)

# Days a time source's sync after its window re-reads, picking up entries deleted or edited since.
REFRESH_DAYS = 30


class SyncService:
    def __init__(
        self,
        config: Config,
        session: Session,
        ticket_sources: Iterable[TicketSource],
        time_sources: Iterable[TimeSource],
    ) -> None:
        self._config = config
        self._ticket_repository = TicketRepository(session)
        self._ticket_space_sync_repository = TicketSpaceSyncRepository(session)
        self._sprint_repository = SprintRepository(session)
        self._time_entry_repository = TimeEntryRepository(session)
        self._time_source_sync_repository = TimeSourceSyncRepository(session)
        self._ticket_source_by_slug = {source.slug: source for source in ticket_sources}
        self._time_source_by_slug = {source.slug: source for source in time_sources}

    def sync(self, force_fetch: bool = False, project_slugs: Sequence[str] = ()) -> None:
        """Sync the projects' tickets, the sprints of their ticket sources, and their time sources.

        Args:
            force_fetch: as for sync_tickets, sync_sprints and sync_time_entries.
            project_slugs: the projects to sync. Empty syncs every project.
        """
        # tickets and sprints go first, so that time entries are validated against them
        self.sync_tickets(force_fetch, project_slugs)
        self.sync_sprints(force_fetch, project_slugs)
        self.sync_time_entries(force_fetch, project_slugs)

    def sync_tickets(self, force_fetch: bool = False, project_slugs: Sequence[str] = ()) -> None:
        """Fetch the projects' spaces into the local copy.

        A space is read whole the first time, and then for what changed since.
        One synced within its source's window is skipped.
        If a source can't be reached or answers with an error, it logs a warning.

        Args:
            force_fetch: re-read every space whole.
            project_slugs: the projects whose spaces to fetch. Empty fetches every project's.
        """
        for origin in self._config.ticket_origins(project_slugs):
            source, space = origin.source, origin.space
            now = datetime.now(UTC)
            window = timedelta(seconds=self._config.source(source).fetch_window_seconds)
            synced_at = self._ticket_space_sync_repository.get_last_sync(source, space)
            if synced_at and not force_fetch and now - synced_at < window:
                continue

            updated_since = None if force_fetch else synced_at
            try:
                tickets = self._ticket_source_by_slug[source].fetch_tickets(space=space, updated_since=updated_since)
            except SourceUnreachable:
                warn_local_copy(source, 'unreachable', space, synced_at)
                continue
            except SourceError as error:
                warn_local_copy(source, 'failed', space, synced_at, error)
                continue

            if not updated_since:
                # remove tickets not present anymore on a full read
                existing_ticket_keys = self._ticket_repository.keys_in_space(source, space)
                fetched_ticket_keys = {ticket.key for ticket in tickets}
                for key in existing_ticket_keys - fetched_ticket_keys:
                    self._ticket_repository.delete(source, key)

            for ticket in tickets:
                self._ticket_repository.save(ticket, now)
            self._ticket_space_sync_repository.save(source, space, now)

    def sync_sprints(self, force_fetch: bool = False, project_slugs: Sequence[str] = ()) -> None:
        """Fetch the sprints the config names for the projects' ticket sources into the local copy.

        A source synced within its window is skipped.
        If a source can't be reached or answers with an error, it logs a warning.

        Args:
            force_fetch: fetch even within the source's window.
            project_slugs: the projects whose ticket sources to fetch. Empty fetches every project's.
        """
        for source in sorted({origin.source for origin in self._config.ticket_origins(project_slugs)}):
            now = datetime.now(UTC)
            window = timedelta(seconds=self._config.source(source).fetch_window_seconds)
            synced_at = self._sprint_repository.get_last_sync(source)
            if synced_at and not force_fetch and now - synced_at < window:
                continue

            try:
                sprints = self._ticket_source_by_slug[source].fetch_sprints()
            except SourceUnreachable:
                warn_local_copy(source, 'unreachable', 'its sprints', synced_at, plural=True)
                continue
            except SourceError as error:
                warn_local_copy(source, 'failed', 'its sprints', synced_at, error, plural=True)
                continue

            for sprint in sprints:
                self._sprint_repository.save(sprint)
            self._sprint_repository.save_sync(source, now)

    def sync_time_entries(self, force_fetch: bool = False, project_slugs: Sequence[str] = ()) -> None:
        """Sync the projects' time sources into the local copy.

        A source synced within its window is skipped.
        Otherwise it's read the first time from its history_from until now, then for the last REFRESH_DAYS.
        If it can't be reached or answers with an error, it logs a warning.

        Args:
            force_fetch: re-read each source's whole history.
            project_slugs: the projects whose time sources to sync. Empty syncs every time source.
        """
        for origin in self._config.time_origins(project_slugs):
            config = self._config.time_source(origin.source)
            now = datetime.now(UTC)

            last_sync = self._time_source_sync_repository.get_last_sync(origin)
            if (
                last_sync and not force_fetch and
                now - last_sync.synced_at < timedelta(seconds=config.fetch_window_seconds)
            ):
                continue

            start = config.history_from if (force_fetch or not last_sync) else last_sync.resume_from
            synced_at = last_sync.synced_at if last_sync else None
            try:
                # walk time entries in source's max_fetch_days batches
                sprint_names = [sprint.name for sprint in self._sprint_repository.find()]
                source = self._time_source_by_slug[origin.source]
                while start < now:
                    end = min(start + timedelta(days=source.max_fetch_days), now)
                    entries = source.fetch_time_entries(origin.spaces, start, end)
                    entries = [self._validated(entry, sprint_names) for entry in entries]
                    self._time_entry_repository.replace(origin, start, end, entries)
                    start = end
                sync = TimeSourceSync(resume_from=now - timedelta(days=REFRESH_DAYS), synced_at=now)
                self._time_source_sync_repository.save(origin, sync)
            except SourceUnreachable:
                warn_local_copy(origin.source, 'unreachable', 'its time entries', synced_at, plural=True)
            except SourceError as error:
                warn_local_copy(origin.source, 'failed', 'its time entries', synced_at, error, plural=True)

    def _validated(self, entry: TimeEntry, sprint_names: Collection[str]) -> TimeEntry:
        project = self._config.project_of_time_entry(entry)
        assert project
        ticket_key, sprint, flags = entry.ticket_key, entry.sprint, set(entry.flags)

        if ticket_key:
            tickets = project.tickets
            if not tickets or ticket_key.rpartition('-')[0] != tickets.space:
                try:
                    # flag the project in the time entry only if it exists somewhere
                    next(
                        project for project in self._config.projects
                        if project.tickets and project.tickets.space == ticket_key.rpartition('-')[0]
                    )
                    flags.add(TimeEntryFlag.TICKET_IN_OTHER_PROJECT)
                except StopIteration:
                    ...
                ticket_key = None
            elif (
                self._ticket_space_sync_repository.get_last_sync(tickets.source, tickets.space) and
                not self._ticket_repository.exists(tickets.source, ticket_key)
            ):
                flags.add(TimeEntryFlag.TICKET_NOT_FOUND)
                ticket_key = None

        if sprint:
            sprint = next((sprint_name for sprint_name in sprint_names if sprint_name.lower() == sprint.lower()), None)
        return replace(entry, ticket_key=ticket_key, sprint=sprint, flags=frozenset(flags))


def warn_local_copy(
    source: str,
    problem: str,
    subject: str,
    copied_at: datetime | None,
    error: SourceError | None = None,
    plural: bool = False,
) -> None:
    """Log that the source failed, as problem says, so the subject read from it comes from the local copy.

    Args:
        source: the source's slug.
        problem: what went wrong, as in "unreachable" or "failed".
        subject: what was read, as in "SAT-7", "SAT" or "its sprints".
        copied_at: when the local copy of the subject is from, or None if it has none.
        error: the source's error, added to the message.
        plural: whether the subject is plural.
    """
    if copied_at:
        local_copy = f'{"are" if plural else "is"} a local copy from {copied_at.astimezone(UTC):%Y-%m-%dT%H:%M:%SZ}'
    else:
        local_copy = f'{"were" if plural else "was"} never synced'
    detail = f': {error}' if error else ''
    _logger.warning('%s %s, %s %s%s', source, problem, subject, local_copy, detail)
