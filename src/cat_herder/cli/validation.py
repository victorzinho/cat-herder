import argparse
from collections.abc import Iterable
from datetime import datetime

from cat_herder.domain.config import Config
from cat_herder.domain.sprint import Sprint
from cat_herder.services.sprints_service import SprintsService
from cat_herder.sources.errors import SeveralSprints, SprintNotFound


class SprintArgumentError(Exception):
    """The argument gives no stored sprint, or several. The message says which, and how to give each of several."""


def unknown_projects(config: Config, slugs: Iterable[str]) -> list[str]:
    """Those of the slugs no configured project has, in order."""
    known = {project.slug for project in config.projects}
    return [slug for slug in slugs if slug not in known]


def local_datetime(value: str) -> datetime:
    """An argument's ISO date or datetime, a date being its midnight, and one without an offset in the machine's time
    zone.

    Raises:
        argparse.ArgumentTypeError: if the value isn't an ISO date or datetime.
    """
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError(f'{value} is not an ISO date or datetime') from error
    return parsed if parsed.tzinfo else parsed.astimezone()


def stored_sprint(
    config: Config,
    sprints_service: SprintsService,
    given: str,
    by_id: bool,
    source: str | None = None,
    id_option: str = '--id',
    missing_hint: str | None = None,
) -> Sprint:
    """The one stored sprint the argument gives by name, or by ID if by_id, where a configured ticket source's
    `<slug>:` before it names its source.

    Args:
        config: the ticket sources a slug can name.
        sprints_service: where the sprints are stored.
        given: the argument.
        by_id: whether the argument is an ID.
        source: the slug of the source to look in when the argument names none. None looks in every source.
        id_option: the option that gives an ID, which the message for several sprints suggests.
        missing_hint: what to add to the message when no sprint has that name or ID.

    Raises:
        SprintArgumentError: if no stored sprint, or several, match.
    """
    named_source, separator, value = given.partition(':')
    if not separator or named_source not in config.ticket_sources():
        named_source, value = None, given
    in_source = named_source or source
    try:
        if by_id:
            return sprints_service.resolve(in_source, sprint_id=value)
        return sprints_service.resolve(in_source, name=value)
    except SprintNotFound as error:
        missing = f'no sprint has ID {given}' if by_id else f'no sprint is called {given}'
        missing = f'{missing} in {in_source}' if source else missing
        raise SprintArgumentError(f'{missing}; {missing_hint}' if missing_hint else missing) from error
    except SeveralSprints as error:
        options = ', '.join(f'{id_option} {sprint.source}:{sprint.id}' for sprint in error.sprints)
        raise SprintArgumentError(f'{given} is several sprints, use one of: {options}') from error
