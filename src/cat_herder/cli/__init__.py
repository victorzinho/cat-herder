import argparse
import logging
import os
import sys
from importlib.metadata import version
from pathlib import Path

from cat_herder.cli.commands import comment, create, edit, report, search, show, sprint, sync, template
from cat_herder.cli.commands import config as config_command
from cat_herder.cli.commands import list as list_command
from cat_herder.cli.ticket_yaml import TicketYamlError
from cat_herder.cli.validation import SprintArgumentError
from cat_herder.domain.config import WriteNotAllowed
from cat_herder.services.tickets_service import KeyNotResolved
from cat_herder.sources.errors import CredentialsMissing, SourceError, SourceUnreachable, SprintWriteRefused
from cat_herder.store.config_file import ConfigError, load_config

# Errors in what the tool was given or met, reported as a message. Any other is a bug, and shows its traceback.
_REPORTED_ERRORS = (
    ConfigError,
    CredentialsMissing,
    KeyNotResolved,
    OSError,
    SourceError,
    SourceUnreachable,
    SprintArgumentError,
    SprintWriteRefused,
    TicketYamlError,
    WriteNotAllowed,
)


def main(argv: list[str] | None = None) -> int:
    """Run the cat-herder command line; argv defaults to sys.argv. Warnings and errors go to stderr.

    Errors in _REPORTED_ERRORS print their message and return 1; any other propagates.

    Returns:
        The exit code.
    """
    parser = argparse.ArgumentParser(
        prog='cat-herder', description='Tickets and hours from separate tools, such as Jira and Toggl, in one place.'
    )
    parser.add_argument('--version', action='version', version=f'%(prog)s {version("cat-herder")}')
    commands = parser.add_subparsers(title='commands', dest='command')
    comment.configure(commands.add_parser(
        'comment', help='add a comment to a ticket', description='Add a comment, in markdown, to a ticket.'
    ))
    config_command.configure(commands.add_parser(
        'config', help='show the config', description='Show the config, or the part of it for a path or a project.'
    ))
    create.configure(commands.add_parser(
        'create',
        help='create a ticket from YAML',
        description=(
            'Create a ticket from YAML in the shape show prints, and print its key. '
            'template --project prints one to fill in.'
        ),
    ))
    edit.configure(commands.add_parser(
        'edit',
        help='edit a ticket from YAML',
        description=(
            'Edit a ticket from YAML in the shape show prints, writing only the fields that differ. '
            'template <key> prints one to change.'
        ),
    ))
    list_command.configure(commands.add_parser(
        'list',
        help='list tickets matching filters',
        description='List the tickets matching every filter, sorted by key, after syncing their projects.',
    ))
    report.configure(commands.add_parser(
        'report', help='report on a project or a sprint', description='Report on a project or a sprint, as YAML.'
    ))
    search.configure(commands.add_parser(
        'search',
        help='find tickets by exact words or meaning (semantic)',
        description=(
            'Find the tickets whose title, description or comments best match the query, by its words and by its '
            'meaning, after syncing their projects. It downloads a 22 MB model the first time.'
        ),
    ))
    show.configure(commands.add_parser('show', help='show one ticket', description='Show one ticket as YAML.'))
    sprint.configure(commands.add_parser(
        'sprint',
        help='edit, start or close a sprint',
        description=(
            "Edit, start or close a sprint, found by name or ID in the local copy."
        ),
    ))
    sync.configure(commands.add_parser(
        'sync',
        help='bring the configured spaces into the local copy',
        description='Bring the configured spaces into the local copy, fetching what changed since the last sync.',
    ))
    template.configure(commands.add_parser(
        'template',
        help='print a ticket YAML to create or edit a ticket from',
        description=(
            'Print a ticket YAML to create a ticket in a project from, or to edit a ticket from, with comments '
            "giving each field's description and values. Values come from the source, or from the local copy if "
            "it can't be reached."
        ),
    ))
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        return 0

    warnings = logging.StreamHandler(sys.stderr)
    warnings.setFormatter(logging.Formatter('%(message)s'))
    logging.getLogger('cat_herder').addHandler(warnings)
    try:
        config = load_config(os.environ)
        return args.run(args, config, os.environ, Path.cwd())
    except _REPORTED_ERRORS as error:
        print(f'cat-herder: {error}', file=sys.stderr)
        return 1
    finally:
        logging.getLogger('cat_herder').removeHandler(warnings)
