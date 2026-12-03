import argparse
import sys
from collections.abc import Mapping
from pathlib import Path

from cat_herder.cli.factory import new_sprints_service, new_tickets_service
from cat_herder.cli.ticket_yaml import edited_ticket, read_ticket_yaml
from cat_herder.domain.config import Config
from cat_herder.sources.errors import WriteIncomplete
from cat_herder.store.database import database_session, open_database


def configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument('key', help='the ticket key, such as SAT-7, or jira:SAT-7 to name its source')
    parser.add_argument('file', nargs='?', type=Path, help='the ticket YAML; stdin if left out')
    parser.add_argument(
        '--dry-run', action='store_true', help='check everything edit checks before writing, without writing'
    )
    parser.set_defaults(run=run)


def run(args: argparse.Namespace, config: Config, environ: Mapping[str, str], cwd: Path) -> int:
    """Write the fields in the ticket YAML that differ from the ticket's, or with --dry-run, only check they can be.

    Returns:
        The exit code: 1 if the source doesn't have the ticket.
    """
    document = read_ticket_yaml(args.file.read_text() if args.file else sys.stdin.read())
    incomplete: WriteIncomplete | None = None
    with database_session(open_database(config.data_dir)) as session:
        tickets_service = new_tickets_service(config, environ, session, cwd)
        sprints_service = new_sprints_service(config, environ, session)
        config.check_writable(tickets_service.source_of(args.key))

        ticket = tickets_service.show(args.key, force_fetch=True)
        if not ticket:
            print(f'cat-herder: {args.key} is not in its source', file=sys.stderr)
            return 1

        sprints = sprints_service.find(ticket.source)
        sprint_by_name = {sprint.name: sprint for sprint in (*sprints, *ticket.sprints)}
        sprint_name_by_id = {sprint.id: sprint.name for sprint in sprints}
        edited = edited_ticket(document, ticket, config, sprint_by_name, sprint_name_by_id)
        if args.dry_run:
            tickets_service.check_edit(edited)
            print(f'Dry run: edit would work on {args.key}')
            return 0
        try:
            tickets_service.edit(edited)
        except WriteIncomplete as error:
            # Raised once the session commits, which keeps the ticket as the service refreshed it.
            incomplete = error
    if incomplete:
        raise incomplete
    return 0
