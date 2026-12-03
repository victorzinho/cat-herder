from collections.abc import Mapping
from functools import cache
from pathlib import Path

from sqlalchemy.orm import Session

from cat_herder.domain.config import Config, JiraSourceConfig, TicketSourceConfig, TimeSourceConfig, TogglSourceConfig
from cat_herder.services.project_report_service import ProjectReportsService
from cat_herder.services.sprint_report_service import SprintReportsService
from cat_herder.services.sprints_service import SprintsService
from cat_herder.services.sync_service import SyncService
from cat_herder.services.tickets_service import TicketsService
from cat_herder.services.time_entries_service import TimeEntriesService
from cat_herder.sources.credentials import read_credential
from cat_herder.sources.jira.client import SOFTWARE_API, JiraClient
from cat_herder.sources.jira.source import JiraSource
from cat_herder.sources.ticket_source import TicketSource
from cat_herder.sources.time_source import TimeSource
from cat_herder.sources.toggl.client import TogglClient
from cat_herder.sources.toggl.source import TogglSource
from cat_herder.store.git_repositories import current_git_repository


def _build_ticket_sources(config: Config, environ: Mapping[str, str]) -> list[TicketSource]:
    """The config's ticket sources. Each reads its credentials when it first contacts its source."""
    return [_ticket_source(source, environ) for source in config.sources if isinstance(source, TicketSourceConfig)]


def _build_time_sources(config: Config, environ: Mapping[str, str]) -> list[TimeSource]:
    """The config's time sources. Each reads its credentials when it first contacts its source."""
    return [_time_source(source, environ) for source in config.sources if isinstance(source, TimeSourceConfig)]


def new_sync_service(config: Config, environ: Mapping[str, str], session: Session) -> SyncService:
    ticket_sources = _build_ticket_sources(config, environ)
    time_sources = _build_time_sources(config, environ)
    return SyncService(config, session, ticket_sources, time_sources)


def new_tickets_service(config: Config, environ: Mapping[str, str], session: Session, cwd: Path) -> TicketsService:
    git_repo = current_git_repository(config, cwd)
    ticket_sources = _build_ticket_sources(config, environ)
    return TicketsService(config, session, ticket_sources, git_repo)


def new_sprints_service(config: Config, environ: Mapping[str, str], session: Session) -> SprintsService:
    return SprintsService(config, session, _build_ticket_sources(config, environ))


def new_time_entries_service(config: Config, session: Session) -> TimeEntriesService:
    return TimeEntriesService(config, session)


def new_sprint_reports_service(config: Config, session: Session) -> SprintReportsService:
    return SprintReportsService(config, session)


def new_project_reports_service(config: Config, session: Session) -> ProjectReportsService:
    return ProjectReportsService(config, session)


def _ticket_source(config: TicketSourceConfig, environ: Mapping[str, str]) -> TicketSource:
    match config:
        case JiraSourceConfig(slug=slug, email=email, token=token):
            credentials = cache(lambda: (read_credential(slug, email, environ), read_credential(slug, token, environ)))
            return JiraSource(
                config,
                JiraClient(config.url, credentials),
                JiraClient(config.url, credentials, api=SOFTWARE_API)
            )
        case _:
            raise TypeError(f'{config.slug} is a {type(config).__name__}, which has no ticket source')


def _time_source(config: TimeSourceConfig, environ: Mapping[str, str]) -> TimeSource:
    match config:
        case TogglSourceConfig(slug=slug, token=token):
            return TogglSource(config, TogglClient(lambda: read_credential(slug, token, environ)))
        case _:
            raise TypeError(f'{config.slug} is a {type(config).__name__}, which has no time source')
