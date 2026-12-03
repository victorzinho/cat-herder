from collections.abc import Iterable, Sequence
from contextlib import suppress
from datetime import UTC, datetime

from sqlalchemy.orm import Session

from cat_herder.domain.config import Config
from cat_herder.domain.sprint import Sprint, SprintState
from cat_herder.domain.ticket import Ticket, TicketState, key_order
from cat_herder.sources.errors import (
    MoveIncomplete,
    SeveralSprints,
    SourceError,
    SourceUnreachable,
    SprintNotFound,
    SprintWriteRefused,
    WriteIncomplete,
)
from cat_herder.sources.ticket_source import TicketSource
from cat_herder.store.sprint_repository import SprintRepository
from cat_herder.store.ticket_repository import TicketRepository


class SprintsService:
    def __init__(self, config: Config, session: Session, sources: Iterable[TicketSource]) -> None:
        self._config = config
        self._sprint_repository = SprintRepository(session)
        self._ticket_repository = TicketRepository(session)
        self._source_by_slug = {source.slug: source for source in sources}

    def find(
        self,
        source: str | None = None,
        name: str | None = None,
        sprint_id: str | None = None
    ) -> list[Sprint]:
        """The stored sprints matching every filter given, ordered by source, name and ID.

        Args:
            source: the slug of the only source to look in. None looks in every source.
            name: the sprint's name.
            sprint_id: the sprint's ID in its source.
        """
        return self._sprint_repository.find(source, name, sprint_id)

    def resolve(self, source: str | None = None, name: str | None = None, sprint_id: str | None = None) -> Sprint:
        """The one stored sprint matching every filter given, as for find.

        Raises:
            ValueError: without a name or an ID.
            SprintNotFound: if no stored sprint matches.
            SeveralSprints: if several do.
        """
        if name is None and sprint_id is None:
            raise ValueError('resolve needs a name or an ID')
        sprints = self.find(source, name, sprint_id)
        if not sprints:
            raise SprintNotFound()
        if len(sprints) > 1:
            raise SeveralSprints(tuple(sprints))
        return sprints[0]

    def edit(
        self,
        sprint: Sprint,
        name: str | None = None,
        goal: str | None = None,
        start: datetime | None = None,
        planned_end: datetime | None = None,
    ) -> None:
        """Write the fields given to the sprint in its source. An empty goal clears it.

        Raises:
            SourceUnreachable: if the source can't be reached.
            SourceError: if the source doesn't have the sprint, doesn't take a value, or answers with any other error.
        """
        source = self._source_by_slug[sprint.source]
        source.fetch_sprint(sprint.id)
        updated = source.update_sprint(sprint.id, name, goal, start, planned_end)
        self._sprint_repository.save(updated)

    def start(self, sprint: Sprint) -> None:
        """Start the sprint now, until its planned end, and store it as the source has it after.

        Raises:
            SprintWriteRefused: if the source has the sprint in progress or ended, or with no planned end.
            SourceUnreachable: if the source can't be reached.
            SourceError: if the source doesn't have the sprint, doesn't start it, or answers with any other error.
        """
        source = self._source_by_slug[sprint.source]
        current = source.fetch_sprint(sprint.id)
        if current.state is not SprintState.NOT_STARTED:
            raise SprintWriteRefused(f'{_named(current)} cannot be started, either closed or in progress')
        if not current.planned_end:
            raise SprintWriteRefused(f'{_named(current)} has no planned end in {sprint.source}, which starting needs')
        started = source.start_sprint(sprint.id, datetime.now(UTC), current.planned_end)
        self._sprint_repository.save(started)

    def check_close(self, sprint: Sprint, destination: Sprint | None) -> list[Ticket]:
        """Find what close finds before writing, without writing.

        Returns:
            The tickets close would move, sorted by key.

        Raises:
            SprintWriteRefused: if the source doesn't have the sprint in progress, or has the destination ended, or the
                destination is the sprint or in another source.
            SourceUnreachable: if the source can't be reached.
            SourceError: if the source doesn't have either sprint, or answers with any other error.
        """
        source = self._source_by_slug[sprint.source]
        current = source.fetch_sprint(sprint.id)
        if current.state is not SprintState.IN_PROGRESS:
            raise SprintWriteRefused(f'{_named(current)} cannot be closed, either not started or closed')
        if destination:
            if destination.source != sprint.source:
                raise SprintWriteRefused(f'{_named(destination)} cannot take tickets from another source')
            if destination.id == sprint.id:
                raise SprintWriteRefused(f"{_named(current)} can't take its own tickets")
            destination = source.fetch_sprint(destination.id)
            if destination.state is SprintState.ENDED:
                raise SprintWriteRefused(
                    f'{_named(destination)} has ended in {sprint.source}, '
                    "and only a sprint that hasn't ended can take tickets"
                )

        source_config = self._config.ticket_source(sprint.source)
        open_tickets = [
            ticket
            for ticket in source.fetch_tickets(sprint_id=sprint.id)
            if source_config.state(ticket.status) is TicketState.OPEN
        ]
        return sorted(open_tickets, key=lambda ticket: key_order(ticket.key))

    def close(self, sprint: Sprint, destination: Sprint | None) -> list[str]:
        """Move the sprint's open tickets, from any space, to the destination, or to no sprint, and then end it.

        The done and discarded tickets stay in it. The moved tickets in configured spaces are then stored as the source
        has them, as far as it can be reached, whether the close worked or not, and so is the sprint once ended.

        Returns:
            The keys of the tickets moved, sorted.

        Raises:
            SprintWriteRefused: as check_close.
            SourceUnreachable: if the source can't be reached before writing.
            WriteIncomplete: if a write fails. The sprint isn't ended, and the message says which tickets moved.
            SourceError: as check_close.
        """
        tickets = self.check_close(sprint, destination)
        keys = [ticket.key for ticket in tickets]
        source = self._source_by_slug[sprint.source]
        moving_since = datetime.now(UTC)
        try:
            source.move_tickets(keys, destination.id if destination else None)
        except MoveIncomplete as error:
            moved = [ticket for ticket in tickets if ticket.key in error.moved]
            self._refresh_tickets(sprint.source, moved, moving_since)
            raise WriteIncomplete(_not_closed(sprint, error.moved, error.not_moved, error)) from error

        try:
            closed = source.close_sprint(sprint.id)
        except (SourceError, SourceUnreachable) as error:
            self._refresh_tickets(sprint.source, tickets, moving_since)
            raise WriteIncomplete(_not_closed(sprint, tuple(keys), (), error)) from error

        self._sprint_repository.save(closed)
        self._refresh_tickets(sprint.source, tickets, moving_since)
        return keys

    def _refresh_tickets(self, source: str, tickets: Iterable[Ticket], updated_since: datetime) -> None:
        moved_spaces = {ticket.space for ticket in tickets}
        spaces = [
            origin.space
            for origin in self._config.ticket_origins()
            if origin.source == source and origin.space in moved_spaces
        ]
        now = datetime.now(UTC)
        with suppress(SourceError, SourceUnreachable):
            for space in spaces:
                for ticket in self._source_by_slug[source].fetch_tickets(space=space, updated_since=updated_since):
                    self._ticket_repository.save(ticket, now)


def _named(sprint: Sprint) -> str:
    return f'{sprint.name} ({sprint.source}:{sprint.id})'


def _not_closed(sprint: Sprint, moved: Sequence[str], not_moved: Sequence[str], error: Exception) -> str:
    lines = [f"{_named(sprint)} wasn't closed: {error}", f'Moved: {", ".join(moved) or "nothing"}']
    if not_moved:
        lines.append(f'Not moved: {", ".join(not_moved)}')
    return '\n'.join(lines)
