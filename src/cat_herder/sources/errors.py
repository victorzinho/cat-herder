from cat_herder.domain.sprint import Sprint


class SourceUnreachable(Exception):
    """The source couldn't be reached, or stopped answering: a DNS, connection, TLS or proxy failure, or a timeout."""


class SourceError(Exception):
    """The source answered, with an error. This includes running out of quota."""


class TicketNotFound(SourceError):
    """The source has no ticket with that key, so it's gone."""


class CredentialsMissing(Exception):
    """An environment variable the config names for a source's credentials isn't set."""


class WriteIncomplete(SourceError):
    """A write failed before applying all its changes. The message says which were applied and which weren't."""


class MoveIncomplete(WriteIncomplete):
    """Moving tickets failed partway. The message is the failure, and moved and not_moved hold the keys."""

    def __init__(self, message: str, moved: tuple[str, ...], not_moved: tuple[str, ...]) -> None:
        super().__init__(message)
        self.moved = moved
        self.not_moved = not_moved


class SprintNotFound(Exception):
    """No stored sprint matches what was asked."""


class SeveralSprints(Exception):
    """Several stored sprints match what was asked. sprints holds them."""

    def __init__(self, sprints: tuple[Sprint, ...]) -> None:
        super().__init__()
        self.sprints = sprints


class SprintWriteRefused(Exception):
    """The source has the sprint, or where its tickets go, in a state the write doesn't take. The message says why."""
