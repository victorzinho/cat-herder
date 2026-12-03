from collections.abc import Sequence
from datetime import datetime
from typing import Protocol

from cat_herder.domain.sprint import Sprint
from cat_herder.domain.ticket import AllowedValues, Ticket


class TicketSource(Protocol):
    """A ticket system, such as Jira. Everything is in domain terms; keys are the source's own, unqualified."""

    @property
    def slug(self) -> str:
        """The source's slug in the config."""
        ...

    def fetch_ticket(self, key: str) -> Ticket:
        """Fetch the ticket with all its comments, attachments, links, children and Changes.

        Raises:
            SourceUnreachable: if the source can't be reached.
            TicketNotFound: if the source has no ticket with that key.
            SourceError: if the source answers with any other error.
        """
        ...

    def fetch_tickets(
        self,
        space: str | None = None,
        sprint_id: str | None = None,
        updated_since: datetime | None = None
    ) -> list[Ticket]:
        """Fetch the tickets in the space, held by the sprint, or both, updated since then, or all of them, each as
        fetch_ticket would. A sprint's tickets can be from any space.

        Raises:
            ValueError: without a space or a sprint.
            SourceUnreachable: if the source can't be reached.
            SourceError: if the source answers with an error.
        """
        ...

    def create_ticket(self, ticket: Ticket) -> str:
        """Create the ticket in its space, and return its key.

        Its key only stands for it in its links. The source sets its key and dates, its status when empty, and any
        field left empty, and ignores the rest of what a ticket YAML can't write. Values the source doesn't take are
        found before creating it, except a status no transition leads to.

        Raises:
            SourceUnreachable: if the source can't be reached before creating it.
            WriteIncomplete: if a call fails once it's created.
            SourceError: if the source doesn't take a value, or answers with any other error.
        """
        ...

    def update_ticket(self, edited: Ticket) -> None:
        """Write what differs between the edited ticket and the ticket as the source has it now.

        Only the fields a ticket YAML can write count. Calls go in the least error-prone order, and values the source
        doesn't take are found before any write.

        Raises:
            SourceUnreachable: if the source can't be reached before writing anything.
            TicketNotFound: if the source has no ticket with that key.
            WriteIncomplete: if a call that writes fails.
            SourceError: if the source doesn't take a value, or answers with any other error.
        """
        ...

    def check_create_ticket(self, ticket: Ticket) -> None:
        """Find what create_ticket finds before creating the ticket, without creating it.

        Raises:
            SourceUnreachable: if the source can't be reached.
            SourceError: if the source doesn't take a value, or answers with any other error.
        """
        ...

    def check_update_ticket(self, edited: Ticket) -> None:
        """Find what update_ticket finds before writing, without writing.

        Raises:
            SourceUnreachable: if the source can't be reached.
            TicketNotFound: if the source has no ticket with that key.
            SourceError: if the source doesn't take a value, or answers with any other error.
        """
        ...

    def creatable_values(self, space: str, type_name: str | None) -> AllowedValues:
        """The values a new ticket of that type, or of any type, can take in the space.

        Raises:
            SourceUnreachable: if the source can't be reached.
            SourceError: if the space has no type with that name, or the source answers with any other error.
        """
        ...

    def editable_values(self, key: str) -> AllowedValues:
        """The values the ticket can take now, as creatable_values gives them, with only the statuses it can go to.

        Raises:
            SourceUnreachable: if the source can't be reached.
            TicketNotFound: if the source has no ticket with that key.
            SourceError: if the source answers with any other error.
        """
        ...

    def add_comment(self, key: str, body: str) -> None:
        """Add a comment, in markdown, to the ticket.

        Raises:
            SourceUnreachable: if the source can't be reached.
            TicketNotFound: if the source has no ticket with that key.
            SourceError: if the source answers with any other error.
        """
        ...

    def fetch_sprints(self) -> list[Sprint]:
        """Fetch the sprints the source's config names. None if it names none.

        Raises:
            SourceUnreachable: if the source can't be reached.
            SourceError: if the source answers with an error.
        """
        ...

    def fetch_sprint(self, sprint_id: str) -> Sprint:
        """Fetch the sprint as the source has it now.

        Raises:
            SourceUnreachable: if the source can't be reached.
            SourceError: if the source has no sprint with that ID, or answers with any other error.
        """
        ...

    def update_sprint(
        self,
        sprint_id: str,
        name: str | None = None,
        goal: str | None = None,
        start: datetime | None = None,
        planned_end: datetime | None = None,
    ) -> Sprint:
        """Write the fields given to the sprint, and return it as the source has it after.

        A field left as None stays as it is.

        Raises:
            SourceUnreachable: if the source can't be reached.
            SourceError: if the source has no sprint with that ID, doesn't take a value, or answers with any other
                error.
        """
        ...

    def start_sprint(self, sprint_id: str, start: datetime, planned_end: datetime) -> Sprint:
        """Start the sprint with those dates, and return it as the source has it after.

        Raises:
            SourceUnreachable: if the source can't be reached.
            SourceError: if the source has no sprint with that ID, doesn't start it, or answers with any other error.
        """
        ...

    def close_sprint(self, sprint_id: str) -> Sprint:
        """End the sprint, and return it as the source has it after. Where its tickets go is up to the source.

        Raises:
            SourceUnreachable: if the source can't be reached.
            SourceError: if the source has no sprint with that ID, doesn't end it, or answers with any other error.
        """
        ...

    def move_tickets(self, keys: Sequence[str], sprint_id: str | None) -> None:
        """Move the tickets into the given sprint, or the backlog if None.

        Raises:
            MoveIncomplete: if a call fails, with the keys moved before it and the keys not moved.
        """
        ...
