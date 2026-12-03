import argparse
import sys
from collections.abc import Mapping
from pathlib import Path

from cat_herder.cli.factory import new_sprints_service
from cat_herder.cli.validation import local_datetime, stored_sprint
from cat_herder.domain.config import Config
from cat_herder.domain.sprint import Sprint
from cat_herder.services.sprints_service import SprintsService
from cat_herder.sources.errors import WriteIncomplete
from cat_herder.store.database import database_session, open_database

_EDITED_FIELDS = ('name', 'goal', 'start', 'end')
# The sprint commands read sprints from the local copy alone.
_NOT_SYNCED = 'sync brings in the sprints new in the source'


def configure(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(title='actions', dest='action', required=True)
    edit = actions.add_parser(
        'edit',
        help="edit a sprint's name, goal and dates",
        description='Write the fields given to a sprint, and only those.',
    )
    _add_sprint_argument(edit)
    edit.add_argument('--name', help='its new name')
    edit.add_argument('--goal', help="its new goal; '' clears it")
    edit.add_argument(
        '--start', type=local_datetime, help='its new start: an ISO date or datetime, local if it has no zone'
    )
    edit.add_argument('--end', type=local_datetime, help='its new planned end, as --start')
    edit.set_defaults(run=run_edit)

    start = actions.add_parser(
        'start',
        help='start a sprint',
        description="Start a sprint that hasn't started, now and until its planned end.",
    )
    _add_sprint_argument(start)
    start.set_defaults(run=run_start)

    close = actions.add_parser(
        'close',
        help='close a sprint, moving its open tickets',
        description=(
            "Move the open tickets of a sprint in progress, from any space, to a sprint that hasn't ended or to the "
            'backlog, then close it, and print the keys moved. Its done and discarded tickets stay in it.'
        ),
    )
    _add_sprint_argument(close)
    destination = close.add_mutually_exclusive_group(required=True)
    destination.add_argument('--to', help="the name of the sprint the open tickets go to, in the sprint's source")
    destination.add_argument('--to-id', help="the ID of the sprint the open tickets go to, in the sprint's source")
    destination.add_argument('--to-backlog', action='store_true', help='move the open tickets to no sprint')
    close.add_argument(
        '--dry-run',
        action='store_true',
        help='check everything close checks, and print what it would move, without writing',
    )
    close.set_defaults(run=run_close)


def run_edit(args: argparse.Namespace, config: Config, environ: Mapping[str, str], cwd: Path) -> int:
    """Write the fields given to the sprint.

    Returns:
        The exit code: 2 without any field, as for other usage errors.
    """
    if not any(getattr(args, name) is not None for name in _EDITED_FIELDS):
        options = ', '.join(f'--{name}' for name in _EDITED_FIELDS)
        print(f'cat-herder sprint edit: give at least one of {options}', file=sys.stderr)
        return 2
    with database_session(open_database(config.data_dir)) as session:
        sprints_service = new_sprints_service(config, environ, session)
        sprint = _writable_sprint(args, config, sprints_service)
        sprints_service.edit(sprint, name=args.name, goal=args.goal, start=args.start, planned_end=args.end)
    return 0


def run_start(args: argparse.Namespace, config: Config, environ: Mapping[str, str], cwd: Path) -> int:
    """Start the sprint now.

    Returns:
        The exit code.
    """
    with database_session(open_database(config.data_dir)) as session:
        sprints_service = new_sprints_service(config, environ, session)
        sprints_service.start(_writable_sprint(args, config, sprints_service))
    return 0


def run_close(args: argparse.Namespace, config: Config, environ: Mapping[str, str], cwd: Path) -> int:
    """Move the sprint's open tickets and close it, printing the keys moved, one per line, sorted, or with --dry-run,
    print the keys it would move, without writing.

    Returns:
        The exit code.
    """
    incomplete: WriteIncomplete | None = None
    keys: list[str] = []
    with database_session(open_database(config.data_dir)) as session:
        sprints_service = new_sprints_service(config, environ, session)
        sprint = _writable_sprint(args, config, sprints_service)
        destination: Sprint | None = None
        if not args.to_backlog:
            destination = stored_sprint(
                config,
                sprints_service,
                args.to_id or args.to,
                by_id=bool(args.to_id),
                source=sprint.source,
                id_option='--to-id',
                missing_hint=_NOT_SYNCED,
            )
        if args.dry_run:
            tickets = sprints_service.check_close(sprint, destination)
            print('\n'.join(['Dry run: close would move', *(ticket.key for ticket in tickets)]))
            return 0
        try:
            keys = sprints_service.close(sprint, destination)
        except WriteIncomplete as error:
            # Raised once the session commits, which keeps the tickets as the service refreshed them.
            incomplete = error
    if incomplete:
        raise incomplete
    if keys:
        print('\n'.join(keys))
    return 0


def _add_sprint_argument(parser: argparse.ArgumentParser) -> None:
    which = parser.add_mutually_exclusive_group(required=True)
    which.add_argument('sprint', nargs='?', help="the sprint's name, or jira:<name> to name its source")
    which.add_argument('--id', help="the sprint's ID in its source, or jira:<id> to name its source")


def _writable_sprint(args: argparse.Namespace, config: Config, sprints_service: SprintsService) -> Sprint:
    # The sprint the arguments give, from the local copy, once its source is found writable.
    sprint = stored_sprint(
        config, sprints_service, args.id or args.sprint, by_id=bool(args.id), missing_hint=_NOT_SYNCED
    )
    config.check_writable(sprint.source)
    return sprint
