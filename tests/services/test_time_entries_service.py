from dataclasses import replace
from pathlib import Path

import httpx
import pytest
from sqlalchemy.orm import Session

from cat_herder.domain.config import Config, Project, TicketOrigin, TimeOrigin
from cat_herder.services.sync_service import SyncService
from cat_herder.services.time_entries_service import TimeEntriesService
from cat_herder.sources.time_source import TimeSource
from cat_herder.sources.toggl.client import TogglClient
from cat_herder.sources.toggl.source import TogglSource
from tests.helpers import new_ticket
from tests.jira_api import JIRA_CONFIG
from tests.toggl_api import ADMIN_PROJECT, SAT_PROJECT, TOGGL_CONFIG, TogglApi


@pytest.fixture
def toggl_api() -> TogglApi:
    return TogglApi()


def test_spent_hours_sums_the_entries_on_the_ticket(session: Session, toggl_api: TogglApi) -> None:
    # GIVEN the time source synced
    SyncService(_config(), session, (), [_toggl(toggl_api)]).sync_time_entries()
    cut = TimeEntriesService(_config(), session)

    # WHEN
    hours = cut.spent_hours(new_ticket(key='SAT-7', space='SAT'))

    # THEN 9001 and 9002 are on SAT-7, and 9004 names two tickets
    assert hours == 3.5


def test_spent_hours_is_none_without_a_time_source(session: Session) -> None:
    # GIVEN a project with no time source
    sat = Project(slug='sat', tickets=TicketOrigin(source='jira', space='SAT'), time=None)
    cut = TimeEntriesService(replace(_config(), projects=(sat,)), session)

    # WHEN
    hours = cut.spent_hours(new_ticket(key='SAT-7', space='SAT'))

    # THEN
    assert hours is None


def test_spent_hours_is_none_when_never_synced(session: Session) -> None:
    # GIVEN
    cut = TimeEntriesService(_config(), session)

    # WHEN
    hours = cut.spent_hours(new_ticket(key='SAT-7', space='SAT'))

    # THEN
    assert hours is None


def _config() -> Config:
    # sat, with tickets in Jira's SAT and time in Toggl's SAT, and admin, with time in Toggl's Admin.
    return Config(
        data_dir=Path(),
        sources=(JIRA_CONFIG, TOGGL_CONFIG),
        projects=(
            Project(slug='sat', tickets=TicketOrigin(source='jira', space='SAT'), time=_origin(SAT_PROJECT)),
            Project(slug='admin', tickets=None, time=_origin(ADMIN_PROJECT)),
        ),
    )


def _origin(*spaces: str) -> TimeOrigin:
    return TimeOrigin(source='toggl', spaces=spaces)


def _toggl(toggl_api: TogglApi) -> TimeSource:
    return TogglSource(TOGGL_CONFIG, TogglClient(lambda: 'token', transport=httpx.MockTransport(toggl_api)))
