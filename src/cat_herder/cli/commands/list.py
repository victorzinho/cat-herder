import argparse
import sys
from collections.abc import Mapping
from pathlib import Path

from cat_herder.cli.factory import (
    new_sync_service,
    new_tickets_service,
)
from cat_herder.cli.ticket_yaml import tickets_to_yaml
from cat_herder.cli.validation import local_datetime, unknown_projects
from cat_herder.domain.config import Config
from cat_herder.store.database import database_session, open_database

FILTERS = ('project', 'sprint', 'status', 'label', 'assignee', 'updated_since')


def configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument('--project', action='append', default=[], help='a project slug; repeat for any of several')
    parser.add_argument('--sprint', help='a sprint name')
    parser.add_argument('--status', action='append', default=[], help="a status's name; repeat for any of several")
    parser.add_argument(
        '--label', action='append', default=[], help="a ticket's label, ignoring case; repeat for any of several"
    )
    parser.add_argument('--assignee', help="a person's slug")
    parser.add_argument('--updated-since', type=local_datetime, help='an ISO date or datetime, local if it has no zone')
    parser.add_argument('--force-fetch', action='store_true', help="fetch even within the source's window")
    parser.set_defaults(run=run)


def run(args: argparse.Namespace, config: Config, environ: Mapping[str, str], cwd: Path) -> int:
    """Print the tickets matching the filters, after syncing their projects.

    Returns:
        The exit code: 2 without any filter, or for a project or person the config doesn't have, as for other
        usage errors.
    """
    if problem := _usage_problem(args, config):
        print(f'cat-herder list: {problem}', file=sys.stderr)
        return 2
    with database_session(open_database(config.data_dir)) as session:
        tickets_service = new_tickets_service(config, environ, session, cwd)
        sync_service = new_sync_service(config, environ, session)

        sync_service.sync_tickets(args.force_fetch, args.project)
        tickets = tickets_service.list_tickets(
            project_slugs=args.project,
            statuses=args.status,
            sprint_name=args.sprint,
            assignee_slug=args.assignee,
            updated_since=args.updated_since,
            labels=args.label,
        )
    print(tickets_to_yaml(tickets, config), end='')
    return 0


def _usage_problem(args: argparse.Namespace, config: Config) -> str | None:
    if not any(getattr(args, name) for name in FILTERS):
        return 'give at least one filter'
    if unknown := unknown_projects(config, args.project):
        return f'not configured projects: {", ".join(unknown)}'
    if args.assignee and args.assignee not in {person.slug for person in config.people}:
        return f'not a configured person: {args.assignee}'
    return None
