import argparse
import sys
from collections.abc import Mapping
from datetime import date, datetime, time, timedelta
from pathlib import Path

from cat_herder.cli.factory import (
    new_project_reports_service,
    new_sprint_reports_service,
    new_sprints_service,
    new_sync_service,
)
from cat_herder.cli.report_yaml import (
    ended_sprint_report_to_yaml,
    ongoing_sprint_report_to_yaml,
    planned_sprint_report_to_yaml,
    project_report_to_yaml,
)
from cat_herder.cli.validation import SprintArgumentError, stored_sprint
from cat_herder.domain.config import Config
from cat_herder.domain.sprint import SprintState
from cat_herder.store.database import database_session, open_database


def configure(parser: argparse.ArgumentParser) -> None:
    reports = parser.add_subparsers(title='reports', dest='report', required=True)
    project = reports.add_parser(
        'project',
        help='report on a project',
        description='Report on a project, over the days given or all of them.',
    )
    project.add_argument('project', help="the project's slug")
    project.add_argument('--from', dest='from_date', type=date.fromisoformat, help='the first day, an ISO date')
    project.add_argument('--to', dest='to_date', type=date.fromisoformat, help='the last day, an ISO date')
    project.add_argument('--force-fetch', action='store_true', help="fetch even within the source's window")
    project.set_defaults(run=run_project)

    sprint = reports.add_parser(
        'sprint',
        help='report on a sprint',
        description='Report on a sprint, per project and in total.',
    )
    which = sprint.add_mutually_exclusive_group(required=True)
    which.add_argument('sprint', nargs='?', help="the sprint's name, or jira:<name> to name its source")
    which.add_argument('--id', help="the sprint's ID in its source, or jira:<id> to name its source")
    sprint.add_argument('--force-fetch', action='store_true', help="fetch even within the source's window")
    sprint.set_defaults(run=run_sprint)


def run_project(args: argparse.Namespace, config: Config, environ: Mapping[str, str], cwd: Path) -> int:
    """Print the project report, after syncing the project's tickets and time entries.

    Returns:
        The exit code: 2 for a project the config doesn't have, or --from after --to, as for other usage errors.
    """
    if problem := _project_usage_problem(args, config):
        print(f'cat-herder report project: {problem}', file=sys.stderr)
        return 2
    with database_session(open_database(config.data_dir)) as session:
        new_sync_service(config, environ, session).sync(args.force_fetch, [args.project])
        report = new_project_reports_service(config, session).project_report(
            args.project,
            start=_midnight(args.from_date) if args.from_date else None,
            end=_midnight(args.to_date + timedelta(days=1)) if args.to_date else None,
        )
    print(project_report_to_yaml(report), end='')
    return 0


def run_sprint(args: argparse.Namespace, config: Config, environ: Mapping[str, str], cwd: Path) -> int:
    """Print the report on the sprint, after syncing every project.

    Returns:
        The exit code: 1 if no sprint, or several, have that name or ID.
    """
    with database_session(open_database(config.data_dir)) as session:
        sync_service = new_sync_service(config, environ, session)
        sprints_service = new_sprints_service(config, environ, session)
        reports_service = new_sprint_reports_service(config, session)

        sync_service.sync(args.force_fetch)
        try:
            sprint = stored_sprint(config, sprints_service, args.id or args.sprint, by_id=bool(args.id))
        except SprintArgumentError as error:
            print(f'cat-herder report sprint: {error}', file=sys.stderr)
            return 1
        match sprint.state:
            case SprintState.NOT_STARTED:
                output = planned_sprint_report_to_yaml(reports_service.planned_sprint_report(sprint))
            case SprintState.IN_PROGRESS:
                output = ongoing_sprint_report_to_yaml(reports_service.ongoing_sprint_report(sprint))
            case SprintState.ENDED:
                output = ended_sprint_report_to_yaml(reports_service.ended_sprint_report(sprint))
    print(output, end='')
    return 0


def _project_usage_problem(args: argparse.Namespace, config: Config) -> str | None:
    if args.project not in {project.slug for project in config.projects}:
        return f'not a configured project: {args.project}'
    if args.from_date and args.to_date and args.from_date > args.to_date:
        return f'--from {args.from_date} is after --to {args.to_date}'
    return None


def _midnight(day: date) -> datetime:
    # In the machine's time zone, as the dates people give are.
    return datetime.combine(day, time()).astimezone()
