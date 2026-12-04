import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from cat_herder.domain.config import Config
from cat_herder.domain.sprint import SprintState
from cat_herder.domain.time_entry import TimeEntry, TimeEntryFlag
from cat_herder.services.sync_service import REFRESH_DAYS, SyncService
from cat_herder.store.sprint_repository import SprintRepository
from cat_herder.store.ticket_repository import TicketRepository
from cat_herder.store.ticket_space_sync_repository import TicketSpaceSyncRepository
from cat_herder.store.time_entry_repository import TimeEntryRepository
from cat_herder.store.time_source_sync_repository import TimeSourceSync, TimeSourceSyncRepository
from tests.helpers import (
    days_ago,
    new_project,
    new_sprint,
    new_ticket,
    new_time_entry,
    new_time_origin,
    october,
    parse,
)
from tests.jira_api import JIRA_CONFIG, JiraApi, jira_source
from tests.toggl_api import ADMIN_PROJECT, SAT_PROJECT, TOGGL_CONFIG, TogglApi, toggl_source


def test_sync_tickets_stores_the_tickets_of_the_projects_spaces(session: Session, jira_api: JiraApi) -> None:
    # GIVEN
    cut = _sync_service(session, jira_api)

    # WHEN
    cut.sync_tickets()

    # THEN
    sat_7 = TicketRepository(session).get('jira', 'SAT-7')
    sat_8 = TicketRepository(session).get('jira', 'SAT-8')
    assert sat_7 and sat_8
    assert [child.key for child in sat_7.ticket.children] == ['SAT-8', 'SAT-10']
    assert abs(sat_8.fetched_at - datetime.now(UTC)) < timedelta(seconds=1)


@pytest.mark.parametrize(('windows_ago', 'force_fetch', 'fetches'), [
    pytest.param(0.5, False, False, id='within-window'),
    pytest.param(2, False, True, id='after-window'),
    pytest.param(0.5, True, True, id='forced-within-window'),
])
def test_sync_tickets_fetches_a_space_only_after_the_window_or_when_forced(
    session: Session, jira_api: JiraApi, windows_ago: float, force_fetch: bool, fetches: bool
) -> None:
    # GIVEN
    TicketSpaceSyncRepository(session).save('jira', 'SAT', datetime.now(UTC) - _window() * windows_ago)
    cut = _sync_service(session, jira_api)

    # WHEN
    cut.sync_tickets(force_fetch=force_fetch)

    # THEN
    assert bool(jira_api.requests) is fetches


def test_sync_tickets_fetches_only_the_spaces_of_the_projects_given(session: Session, jira_api: JiraApi) -> None:
    # GIVEN
    cut = _sync_service(session, jira_api, config=Config(
        data_dir=Path(),
        sources=(JIRA_CONFIG, replace(JIRA_CONFIG, slug='other')),
        projects=(
            new_project('sat', ticket_space='SAT'),
            new_project('web', ticket_space='WEB'),
            new_project('sat2', ticket_space='SAT', ticket_source='other-jira'),
        )
    ))

    # WHEN
    cut.sync_tickets(project_slugs=['sat'])

    # THEN
    assert json.loads(jira_api.requests[0].content)['jql'].startswith('project = "SAT"')
    assert TicketSpaceSyncRepository(session).get_last_sync('jira', 'WEB') is None


def test_sync_tickets_warns_when_a_source_is_unreachable(
    session: Session, jira_api: JiraApi, caplog: pytest.LogCaptureFixture
) -> None:
    # GIVEN
    jira_api.reachable = False
    cut = _sync_service(session, jira_api)

    # WHEN
    cut.sync_tickets()

    # THEN
    assert caplog.messages == ['jira unreachable, SAT was never synced']


def test_sync_tickets_warns_and_keeps_the_local_copy_when_a_source_answers_with_an_error(
    session: Session, jira_api: JiraApi, caplog: pytest.LogCaptureFixture
) -> None:
    # GIVEN
    cut = _sync_service(session, jira_api)
    cut.sync_tickets()
    synced_at = TicketSpaceSyncRepository(session).get_last_sync('jira', 'SAT')
    jira_api.rejecting.add('POST search/jql')

    # WHEN
    cut.sync_tickets(force_fetch=True)

    # THEN
    assert _stored_keys(session) == {'SAT-7', 'SAT-8', 'SAT-10'}
    assert caplog.messages[0].startswith(f'jira failed, SAT is a local copy from {synced_at:%Y-%m-%dT%H:%M:%SZ}: POST ')


def test_sync_time_entries_reads_from_history_from_the_first_time(session: Session, toggl_api: TogglApi) -> None:
    # GIVEN
    cut = _sync_service(session, toggl_api=toggl_api)

    # WHEN
    cut.sync_time_entries()

    # THEN
    assert toggl_api.searches()[0]['start_date'] == '2025-12-31'
    sync = TimeSourceSyncRepository(session).get_last_sync(new_time_origin(spaces=(SAT_PROJECT, ADMIN_PROJECT)))
    assert sync and sync.synced_at - sync.resume_from == timedelta(days=REFRESH_DAYS)


def test_sync_time_entries_warns_when_a_source_is_unreachable(
    session: Session, toggl_api: TogglApi, caplog: pytest.LogCaptureFixture
) -> None:
    # GIVEN
    toggl_api.reachable = False
    cut = _sync_service(session, toggl_api=toggl_api)

    # WHEN
    cut.sync_time_entries()

    # THEN
    assert caplog.messages == ['toggl unreachable, its time entries were never synced']


@pytest.mark.parametrize(('force_fetch', 'kept'), [
    pytest.param(False, ['old'], id='after-window'),
    pytest.param(True, [], id='forced'),
])
def test_sync_time_entries_replaces_the_last_30_days_or_everything_when_forced(
    session: Session, toggl_api: TogglApi, force_fetch: bool, kept: list[str]
) -> None:
    # GIVEN
    toggl_api.rows = []
    stored = [
        new_time_entry(id='old', space=SAT_PROJECT, start=days_ago(40)),
        new_time_entry(id='recent', space=SAT_PROJECT, start=days_ago(5)),
    ]
    TimeEntryRepository(session).replace(new_time_origin(spaces=(SAT_PROJECT,)), days_ago(400), days_ago(0), stored)
    window = timedelta(seconds=TOGGL_CONFIG.fetch_window_seconds)
    synced_at = datetime.now(UTC) - window * 2
    synced_before = TimeSourceSync(resume_from=synced_at - timedelta(days=REFRESH_DAYS), synced_at=synced_at)
    TimeSourceSyncRepository(session).save(new_time_origin(spaces=(SAT_PROJECT, ADMIN_PROJECT)), synced_before)
    cut = _sync_service(session, toggl_api=toggl_api)

    # WHEN
    cut.sync_time_entries(force_fetch=force_fetch)

    # THEN
    assert [entry.id for entry in TimeEntryRepository(session).find(new_time_origin(spaces=(SAT_PROJECT,)))] == kept


@pytest.mark.parametrize(('project_slugs', 'synced'), [
    pytest.param(['admin'], True, id='whole-source-of-a-project'),
    pytest.param(['web'], False, id='project-without-time'),
])
def test_sync_time_entries_syncs_the_time_sources_of_the_projects_given_whole(
    session: Session, toggl_api: TogglApi, project_slugs: list[str], synced: bool
) -> None:
    # GIVEN
    cut = _sync_service(session, toggl_api=toggl_api, config=_time_config(with_web=True))

    # WHEN
    cut.sync_time_entries(project_slugs=project_slugs)

    # THEN
    stored = TimeEntryRepository(session).find(new_time_origin(spaces=(SAT_PROJECT, ADMIN_PROJECT)))
    assert bool(stored) is synced


@pytest.mark.parametrize(('entry_id', 'ticket_key', 'flags'), [
    pytest.param('9001', 'SAT-7', set[TimeEntryFlag](), id='in-project'),
    pytest.param('9003', None, set[TimeEntryFlag](), id='key-like-word'),
    pytest.param('9004', None, {TimeEntryFlag.SEVERAL_TICKETS}, id='several-keys'),
    pytest.param('9005', None, {TimeEntryFlag.TICKET_IN_OTHER_PROJECT}, id='in-another-project'),
    pytest.param('9006', None, {TimeEntryFlag.TICKET_NOT_FOUND}, id='missing-ticket'),
])
def test_sync_time_entries_validates_the_ticket_each_entry_refers_to(
    session: Session, toggl_api: TogglApi, entry_id: str, ticket_key: str | None, flags: set[TimeEntryFlag]
) -> None:
    # GIVEN
    TicketRepository(session).save(new_ticket(key='SAT-7', space='SAT'), datetime.now(UTC))
    TicketSpaceSyncRepository(session).save('jira', 'SAT', datetime.now(UTC))
    cut = _sync_service(session, toggl_api=toggl_api, config=_time_config(with_web=True))

    # WHEN
    cut.sync_time_entries()

    # THEN
    entry = _stored_entry(session, SAT_PROJECT, entry_id)
    assert (entry.ticket_key, entry.flags) == (ticket_key, flags)


def test_sync_time_entries_keeps_an_unvalidated_key_until_its_space_is_synced(
    session: Session, toggl_api: TogglApi
) -> None:
    # GIVEN
    cut = _sync_service(session, toggl_api=toggl_api)

    # WHEN
    cut.sync_time_entries()

    # THEN
    entry = _stored_entry(session, SAT_PROJECT, '9006')
    assert (entry.ticket_key, entry.flags) == ('SAT-99', set())


def test_sync_time_entries_drops_a_sprint_that_doesnt_exist(session: Session, toggl_api: TogglApi) -> None:
    # GIVEN
    SprintRepository(session).save(new_sprint(id='4', name='ALL SPRINT 4'))
    toggl_api.rows[1]['tag_ids'] = [202]  # time entry for SAT-7, tag "All Sprint 4"
    toggl_api.rows[6]['tag_ids'] = [204]  # time entry for admin project, tag "All Sprint 6" (not existing)
    cut = _sync_service(session, toggl_api=toggl_api)

    # WHEN
    cut.sync_time_entries()

    # THEN
    sat = _stored_entry(session, SAT_PROJECT, '9002')
    admin = _stored_entry(session, ADMIN_PROJECT, '9007')
    assert (sat.sprint, sat.flags) == ('ALL SPRINT 4', set())  # store entries with the sprint name, ignoring case
    assert (admin.sprint, admin.flags) == (None, set())


@pytest.mark.parametrize(['previous_sprint_end'], [
    pytest.param(parse('2026-10-28T17:00:00Z'), id='before-the-previous-ends'),
    pytest.param(parse('2026-10-28T16:00:00Z'), id='between-sprints'),
])
def test_sync_time_entries_counts_a_tagged_entry_only_in_its_sprint(
    session: Session, toggl_api: TogglApi, previous_sprint_end: datetime,
) -> None:
    # GIVEN
    previous = new_sprint(
        id='3', name='All Sprint 3', state=SprintState.ENDED, start=october(14), actual_end=previous_sprint_end,
    )
    current = new_sprint(id='4', name='All Sprint 4', start=parse('2026-10-28T17:00:00Z'))
    SprintRepository(session).save(previous)
    SprintRepository(session).save(current)

    toggl_api.rows[6]['tag_ids'] = [202]  # time entry, at 15:00 UTC for admin project, tag "All Sprint 4" (current)
    cut = _sync_service(session, toggl_api=toggl_api)

    # WHEN
    cut.sync_time_entries()

    # THEN
    entry = _stored_entry(session, ADMIN_PROJECT, '9007')
    assert entry.counts_in_sprint(previous, {'SAT-7'}) is False
    assert entry.counts_in_sprint(current, {'SAT-7'}) is True


def _sync_service(
    session: Session,
    jira_api: JiraApi | None = None,
    toggl_api: TogglApi | None = None,
    config: Config | None = None,
) -> SyncService:
    return SyncService(
        config or _time_config(),
        session,
        [jira_source(jira_api)] if jira_api else [],
        [toggl_source(toggl_api)] if toggl_api else [],
    )


def _time_config(with_web: bool = False) -> Config:
    projects = [
        new_project('sat', ticket_space='SAT', time_spaces=(SAT_PROJECT,)),
        new_project('admin', ticket_space=None, time_spaces=(ADMIN_PROJECT,)),
    ]
    if with_web:
        projects.append(new_project('web', ticket_space='WEB'))
    return Config(data_dir=Path(), sources=(JIRA_CONFIG, TOGGL_CONFIG), projects=tuple(projects))


def _window() -> timedelta:
    return timedelta(seconds=JIRA_CONFIG.fetch_window_seconds)


def _stored_keys(session: Session) -> set[str]:
    return {ticket.key for ticket in TicketRepository(session).find(_time_config().ticket_origins())}


def _stored_entry(session: Session, space: str, entry_id: str) -> TimeEntry:
    origin = new_time_origin(spaces=(space,))
    return next(entry for entry in TimeEntryRepository(session).find(origin) if entry.id == entry_id)
