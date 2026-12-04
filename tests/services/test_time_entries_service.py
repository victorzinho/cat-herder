from dataclasses import replace
from pathlib import Path

from sqlalchemy.orm import Session

from cat_herder.domain.config import Config
from cat_herder.services.sync_service import SyncService
from cat_herder.services.time_entries_service import TimeEntriesService
from tests.helpers import new_project, new_ticket
from tests.jira_api import JIRA_CONFIG
from tests.toggl_api import ADMIN_PROJECT, SAT_PROJECT, TOGGL_CONFIG, TogglApi, toggl_source


def test_spent_hours_sums_the_entries_on_the_ticket(session: Session, toggl_api: TogglApi) -> None:
    # GIVEN the time source synced
    SyncService(_config(), session, (), [toggl_source(toggl_api)]).sync_time_entries()
    cut = TimeEntriesService(_config(), session)

    # WHEN
    hours = cut.spent_hours(new_ticket(key='SAT-7', space='SAT'))

    # THEN 9001 and 9002 are on SAT-7, and 9004 names two tickets
    assert hours == 3.5


def test_spent_hours_is_none_without_a_time_source(session: Session) -> None:
    # GIVEN a project with no time source
    sat = new_project('sat', ticket_space='SAT')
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
    return Config(
        data_dir=Path(),
        sources=(JIRA_CONFIG, TOGGL_CONFIG),
        projects=(
            new_project('sat', ticket_space='SAT', time_spaces=(SAT_PROJECT,)),
            new_project('admin', ticket_space=None, time_spaces=(ADMIN_PROJECT,)),
        ),
    )
