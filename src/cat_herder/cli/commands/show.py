import argparse
import sys
from collections.abc import Mapping
from pathlib import Path

from cat_herder.cli.factory import (
    new_sprints_service,
    new_sync_service,
    new_tickets_service,
    new_time_entries_service,
)
from cat_herder.cli.ticket_yaml import ticket_to_yaml
from cat_herder.domain.config import Config
from cat_herder.store.database import database_session, open_database


def configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument('key', help='the ticket key, such as SAT-7, or jira:SAT-7 to name its source')
    parser.add_argument('--brief', action='store_true', help='leave out comments and attachments')
    parser.add_argument('--changes', action='store_true', help="add the ticket's Changes")
    parser.add_argument('--force-fetch', action='store_true', help="fetch even within the source's window")
    parser.set_defaults(run=run)


def run(args: argparse.Namespace, config: Config, environ: Mapping[str, str], cwd: Path) -> int:
    """Print the ticket, or report that its source doesn't have it.

    Returns:
        The exit code: 2 for a key qualified with a source that isn't a configured ticket source, as for other usage
        errors.
    """
    source, separator, _ = args.key.rpartition(':')
    if separator and source not in config.ticket_sources():
        print(f'cat-herder show: not a configured ticket source: {source}', file=sys.stderr)
        return 2
    with database_session(open_database(config.data_dir)) as session:
        tickets_service = new_tickets_service(config, environ, session, cwd)
        time_entries_service = new_time_entries_service(config, session)
        sprints_service = new_sprints_service(config, environ, session)

        ticket = tickets_service.show(args.key, force_fetch=args.force_fetch)
        project = config.project_of_ticket(ticket) if ticket else None
        if project:
            new_sync_service(config, environ, session).sync_time_entries(project_slugs=[project.slug])
        spent_hours = time_entries_service.spent_hours(ticket) if ticket else None
        sprints = sprints_service.find(ticket.source) if ticket and args.changes else []
        sprint_name_by_id = {sprint.id: sprint.name for sprint in sprints}

    if not ticket:
        print(f'cat-herder: {args.key} is not in its source', file=sys.stderr)
        return 1

    output = ticket_to_yaml(
        ticket, config, spent_hours, brief=args.brief, changes=args.changes, sprint_name_by_id=sprint_name_by_id
    )
    print(output, end='')
    return 0
