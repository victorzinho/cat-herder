from collections.abc import Callable, Iterable, Sequence
from contextlib import suppress
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import TYPE_CHECKING

from sqlalchemy.orm import Session

from cat_herder.domain.config import Config, TicketOrigin
from cat_herder.domain.ticket import AllowedValues, Ticket, key_order
from cat_herder.services.sync_service import warn_local_copy
from cat_herder.sources.errors import SourceError, SourceUnreachable, TicketNotFound
from cat_herder.sources.ticket_source import TicketSource
from cat_herder.store.sprint_repository import SprintRepository
from cat_herder.store.ticket_repository import TicketRepository
from cat_herder.store.ticket_space_sync_repository import TicketSpaceSyncRepository

if TYPE_CHECKING:
    from cat_herder.embeddings.encoder import Encoder
    from cat_herder.services.search_service import SearchHit


class KeyNotResolved(Exception):
    """The key isn't a ticket key, names a source that isn't a ticket one, or is in several. The message says which."""


class TicketsService:
    def __init__(
        self,
        config: Config,
        session: Session,
        sources: Iterable[TicketSource],
        git_repository: str | None,
        load_encoder: Callable[[], 'Encoder'] | None = None,
    ) -> None:
        self._config = config
        self._session = session
        self._load_encoder = load_encoder
        self._ticket_repository = TicketRepository(session)
        self._sprint_repository = SprintRepository(session)
        self._ticket_space_sync_repository = TicketSpaceSyncRepository(session)
        self._source_by_slug = {source.slug: source for source in sources}
        self._git_repository = git_repository

    def show(self, key: str, force_fetch: bool = False) -> Ticket | None:
        """The ticket, or None if its source doesn't have it, which deletes the local copy.

        It answers from the local copy within the source's window, and fetches into it after. If the source can't be
        reached or answers with an error, it answers from the local copy, with a warning.

        A qualified key, as in jira:SAT-7, names a ticket source. Otherwise the key resolves from the config, with the
        current git repository's projects breaking ties between sources. force_fetch fetches even within the source's
        window.

        Raises:
            KeyNotResolved: if the key doesn't resolve to one source.
            SourceUnreachable: if the source can't be reached and the ticket isn't stored.
            SourceError: if the source answers with any other error and the ticket isn't stored.
        """
        source, source_key = self._resolve(key)
        return self._read(source, source_key, force_fetch)

    def list_tickets(
        self,
        project_slugs: Sequence[str] = (),
        statuses: Sequence[str] = (),
        sprint_name: str | None = None,
        assignee_slug: str | None = None,
        updated_since: datetime | None = None,
        labels: Sequence[str] = (),
    ) -> list[Ticket]:
        """The full tickets in the local copy matching every filter given, sorted by key.
        Labels match whole, ignoring case, and a ticket matches with any of them.
        """
        origins = self._config.ticket_origins(project_slugs)
        tickets = self._ticket_repository.find(
            origins,
            statuses=statuses,
            sprint_name=sprint_name,
            assignee_by_source=self._assignee_by_source(assignee_slug) if assignee_slug else None,
            updated_since=updated_since,
            labels=labels,
        )
        return sorted(tickets, key=lambda ticket: key_order(ticket.key))

    def search(
        self,
        query: str,
        project_slugs: Sequence[str] = (),
        statuses: Sequence[str] = (),
        labels: Sequence[str] = (),
        limit: int = 10,
    ) -> list['SearchHit']:
        """The full tickets in the local copy matching the query by any of its words or related to it in meaning, best
        first.

        The encoder loads with load_encoder, or from the data directory without it, and without the encoder, the
        tickets match by words alone, with a warning.

        Args:
            query: words to find, or a description of what the ticket is about.
            project_slugs: the projects to search. Empty searches every project.
            statuses: the statuses the tickets must have one of. Empty takes any.
            labels: the labels the tickets must have one of, matched whole, ignoring case. Empty takes any.
            limit: how many tickets to return at most.
        """
        # Imported here, as numpy and the tokenizers take longer to import than most commands take to run.
        from cat_herder.embeddings.encoder import load_encoder
        from cat_herder.services.search_service import SearchService

        origins = self._config.ticket_origins(project_slugs)
        tickets = self._ticket_repository.find(origins, statuses=statuses, labels=labels)
        search = SearchService(self._session, self._load_encoder or partial(load_encoder, self._config.data_dir))
        return search.search(query, tickets, limit)

    def source_of(self, key: str) -> str:
        """The slug of the ticket source the key resolves to, as for show.

        Raises:
            KeyNotResolved: if the key doesn't resolve to one source.
        """
        return self._resolve(key)[0]

    def creatable_values(self, origin: TicketOrigin, type_name: str | None) -> AllowedValues:
        """The values a new ticket of that type, or of any type, can take in the origin's space.

        Those its source takes, as TicketSource.creatable_values gives them, or, if the source can't be reached, those
        the local copy holds, with a warning. Either way, with the labels and the sprints not ended from the local
        copy, and the people with an identity in the source.

        Raises:
            SourceError: if the space has no type with that name, or the source answers with any other error.
        """
        local_copy_values = self._ticket_repository.values_in_space(origin.source, origin.space, type_name)
        try:
            allowed_values = self._source_by_slug[origin.source].creatable_values(origin.space, type_name)
        except SourceUnreachable:
            synced_at = self._ticket_space_sync_repository.get_last_sync(origin.source, origin.space)
            warn_local_copy(origin.source, 'unreachable', origin.space, synced_at)
            allowed_values = local_copy_values
        return self._fill_allowed_values(allowed_values, origin.source, local_copy_values.labels)

    def editable_values(self, ticket: Ticket) -> AllowedValues:
        """The values the ticket can take now, as creatable_values gives them, with only the statuses it can go to.

        Those the local copy holds are those of the tickets of its type in its space, statuses included.

        Raises:
            TicketNotFound: if the source doesn't have the ticket.
            SourceError: if the source answers with any other error.
        """
        local_copy_values = self._ticket_repository.values_in_space(ticket.source, ticket.space, ticket.type)
        try:
            allowed_values = self._source_by_slug[ticket.source].editable_values(ticket.key)
        except SourceUnreachable:
            synced_at = self._ticket_space_sync_repository.get_last_sync(ticket.source, ticket.space)
            warn_local_copy(ticket.source, 'unreachable', ticket.space, synced_at)
            allowed_values = local_copy_values
        return self._fill_allowed_values(allowed_values, ticket.source, local_copy_values.labels)

    def create(self, ticket: Ticket) -> str:
        """Create the ticket in its source, as TicketSource.create_ticket does, and return its key.

        The new ticket is then stored as the source has it, as far as the source can be reached.

        Raises:
            SourceUnreachable: if the source can't be reached before creating it.
            WriteIncomplete: if the source fails once it's created.
            SourceError: if the source doesn't take a value, or answers with any other error.
        """
        key = self._source_by_slug[ticket.source].create_ticket(ticket)
        with suppress(SourceError, SourceUnreachable):
            self._fetch(ticket.source, key)
        return key

    def edit(self, edited: Ticket) -> None:
        """Write the edited ticket to its source, which writes only what differs from what it has.

        The local copy is then refreshed, as far as the source can be reached, whether the write worked or not.

        Raises:
            SourceUnreachable: if the source can't be reached.
            TicketNotFound: if the source doesn't have the ticket.
            WriteIncomplete: if the source fails after writing part of the edit.
            SourceError: if the source doesn't take a value, or answers with any other error.
        """
        try:
            self._source_by_slug[edited.source].update_ticket(edited)
        finally:
            # best-effort refresh in any case, update_ticket might have written partially
            with suppress(SourceError, SourceUnreachable):
                self._fetch(edited.source, edited.key)

    def check_create(self, ticket: Ticket) -> None:
        """Find what create finds before creating the ticket, as TicketSource.check_create_ticket does.

        Raises:
            SourceUnreachable: if the source can't be reached.
            SourceError: if the source doesn't take a value, or answers with any other error.
        """
        self._source_by_slug[ticket.source].check_create_ticket(ticket)

    def check_edit(self, edited: Ticket) -> None:
        """Find what edit finds before writing, as TicketSource.check_update_ticket does.

        Raises:
            SourceUnreachable: if the source can't be reached.
            TicketNotFound: if the source doesn't have the ticket.
            SourceError: if the source doesn't take a value, or answers with any other error.
        """
        self._source_by_slug[edited.source].check_update_ticket(edited)

    def comment(self, key: str, body: str) -> None:
        """Add a comment, in markdown, to the ticket.

        The ticket is then stored as the source has it, as far as the source can be reached.

        Raises:
            KeyNotResolved: if the key doesn't resolve to one source, as for show.
            SourceUnreachable: if the source can't be reached.
            TicketNotFound: if the source doesn't have the ticket.
            SourceError: if the source answers with any other error.
        """
        source, source_key = self._resolve(key)
        self._source_by_slug[source].add_comment(source_key, body)
        with suppress(SourceError, SourceUnreachable):
            self._fetch(source, source_key)

    def _fill_allowed_values(
        self, allowed_values: AllowedValues, source: str, labels: tuple[str, ...]
    ) -> AllowedValues:
        # The allowed values with what no source gives, wherever the rest came from: the people with an identity in
        # the source, the source's sprints not ended in the local copy, as create and edit only take those, and the
        # labels.
        return replace(
            allowed_values,
            assignees=tuple(person.slug for person in self._config.people if source in person.identity_by_source),
            sprints=tuple(sprint.name for sprint in self._sprint_repository.find_not_ended(source)),
            labels=labels,
        )

    def _assignee_by_source(self, person_slug: str) -> dict[str, str]:
        person = self._config.person(person_slug)
        return {source: str(identity) for source, identity in person.identity_by_source.items()}

    def _resolve(self, key: str) -> tuple[str, str]:
        # returns the source and its own key
        source, separator, unqualified = key.rpartition(':')
        if separator:
            if source not in self._config.ticket_sources():
                raise KeyNotResolved(f'{source} is not a configured ticket source')
            return source, unqualified

        prefix, dash, number = key.rpartition('-')
        if not dash or not prefix or not number:
            raise KeyNotResolved(f'{key} is not a ticket key, such as SAT-7')
        candidates = self._config.ticket_sources_for_key_prefix(prefix)
        if len(candidates) == 1:
            return candidates[0], key

        preferred = {
            project.tickets.source
            for project in self._config.projects
            if project.tickets and project.tickets.space == prefix and self._git_repository in project.repositories
        }
        if len(preferred) == 1:
            return preferred.pop(), key
        options = ', '.join(f'{candidate}:{key}' for candidate in candidates)
        raise KeyNotResolved(f'{key} is in several sources, use one of: {options}')

    def _read(self, source: str, key: str, force_fetch: bool) -> Ticket | None:
        now = datetime.now(UTC)
        window = timedelta(seconds=self._config.source(source).fetch_window_seconds)
        stored = self._ticket_repository.get(source, key)
        if stored and not force_fetch and now - stored.fetched_at < window:
            return stored.ticket

        try:
            return self._fetch(source, key)
        except TicketNotFound:
            return None
        except SourceUnreachable:
            if not stored:
                raise SourceUnreachable(f'{source} unreachable, and {key} has no local copy') from None
            warn_local_copy(source, 'unreachable', key, stored.fetched_at)
            return stored.ticket
        except SourceError as error:
            if not stored:
                raise
            warn_local_copy(source, 'failed', key, stored.fetched_at, error)
            return stored.ticket

    def _fetch(self, source: str, key: str) -> Ticket:
        try:
            ticket = self._source_by_slug[source].fetch_ticket(key)
        except TicketNotFound:
            self._ticket_repository.delete(source, key)
            raise
        self._ticket_repository.save(ticket, datetime.now(UTC))
        return ticket
