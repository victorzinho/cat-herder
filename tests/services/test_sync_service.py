import json
from collections.abc import Collection
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from sqlalchemy.orm import Session

from cat_herder.domain.config import Config, Project, TicketOrigin, TimeOrigin
from cat_herder.domain.time_entry import TimeEntry, TimeEntryFlag
from cat_herder.services.sync_service import REFRESH_DAYS, SyncService
from cat_herder.sources.time_source import TimeSource
from cat_herder.sources.toggl.client import TogglClient
from cat_herder.sources.toggl.source import TogglSource
from cat_herder.store.ticket_repository import TicketRepository
from cat_herder.store.ticket_space_sync_repository import TicketSpaceSyncRepository
from cat_herder.store.time_entry_repository import TimeEntryRepository
from cat_herder.store.time_source_sync_repository import TimeSourceSync, TimeSourceSyncRepository
from tests.helpers import new_sprint, new_ticket, new_time_entry
from tests.jira_api import JIRA_CONFIG, JiraApi, jira_source
from tests.toggl_api import ADMIN_PROJECT, SAT_PROJECT, TOGGL_CONFIG, TogglApi


@pytest.fixture
def jira_api() -> JiraApi:
    return JiraApi()


@pytest.fixture
def toggl_api() -> TogglApi:
    return TogglApi()


def test_sync_tickets_stores_the_tickets_of_the_projects_spaces(session: Session, jira_api: JiraApi) -> None:
    # GIVEN the sat project, on the SAT space
    cut = _tickets_service(session, jira_api)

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
    # GIVEN SAT synced windows_ago times jira's window ago
    TicketSpaceSyncRepository(session).save('jira', 'SAT', datetime.now(UTC) - _window() * windows_ago)
    cut = _tickets_service(session, jira_api)

    # WHEN
    cut.sync_tickets(force_fetch=force_fetch)

    # THEN
    assert bool(jira_api.requests) is fetches


@pytest.mark.parametrize(('force_fetch', 'asks_since_last_sync', 'sat_99_kept'), [
    pytest.param(False, True, True, id='changes-since-last-sync'),
    pytest.param(True, False, False, id='forced-rereads-everything'),
])
def test_sync_tickets_after_a_first_sync_fetches_what_changed_unless_forced(
    session: Session, jira_api: JiraApi, force_fetch: bool, asks_since_last_sync: bool, sat_99_kept: bool
) -> None:
    # GIVEN SAT synced long ago, with SAT-99 stored, which Jira no longer has
    long_ago = datetime.now(UTC) - _window() * 2
    TicketSpaceSyncRepository(session).save('jira', 'SAT', long_ago)
    TicketRepository(session).save(new_ticket(key='SAT-99', space='SAT'), long_ago)
    cut = _tickets_service(session, jira_api)

    # WHEN
    cut.sync_tickets(force_fetch=force_fetch)

    # THEN
    assert ('updated >=' in json.loads(jira_api.requests[0].content)['jql']) is asks_since_last_sync
    assert bool(TicketRepository(session).get('jira', 'SAT-99')) is sat_99_kept


def test_sync_tickets_fetches_only_the_spaces_of_the_projects_given(session: Session, jira_api: JiraApi) -> None:
    # GIVEN sat on jira's SAT, web on jira's WEB, and sat-meteo on other's SAT
    cut = _tickets_service(session, jira_api, _two_jiras_config())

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
    cut = _tickets_service(session, jira_api)

    # WHEN
    cut.sync_tickets()

    # THEN
    assert caplog.messages == ['jira unreachable, SAT was never synced']


def test_sync_tickets_warns_and_keeps_the_local_copy_when_unreachable_after_a_sync(
    session: Session, jira_api: JiraApi, caplog: pytest.LogCaptureFixture
) -> None:
    # GIVEN SAT synced once, and Jira unreachable since
    cut = _tickets_service(session, jira_api)
    cut.sync_tickets()
    synced_at = TicketSpaceSyncRepository(session).get_last_sync('jira', 'SAT')
    jira_api.reachable = False

    # WHEN
    cut.sync_tickets(force_fetch=True)

    # THEN
    assert _stored_keys(session) == {'SAT-7', 'SAT-8', 'SAT-10'}
    assert caplog.messages == [f'jira unreachable, SAT is a local copy from {synced_at:%Y-%m-%dT%H:%M:%SZ}']


def test_sync_tickets_warns_and_keeps_the_local_copy_when_a_source_answers_with_an_error(
    session: Session, jira_api: JiraApi, caplog: pytest.LogCaptureFixture
) -> None:
    # GIVEN SAT synced once, and Jira rejecting searches since
    cut = _tickets_service(session, jira_api)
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
    cut = _time_service(session, toggl_api)

    # WHEN
    cut.sync_time_entries()

    # THEN the search starts a day before history_from's UTC date, and the next sync resumes REFRESH_DAYS before this
    # one
    assert toggl_api.searches()[0]['start_date'] == '2025-12-31'
    sync = TimeSourceSyncRepository(session).get_last_sync(_origin(SAT_PROJECT, ADMIN_PROJECT))
    assert sync and sync.synced_at - sync.resume_from == timedelta(days=REFRESH_DAYS)


def test_sync_time_entries_warns_when_a_source_is_unreachable(
    session: Session, toggl_api: TogglApi, caplog: pytest.LogCaptureFixture
) -> None:
    # GIVEN
    toggl_api.reachable = False
    cut = _time_service(session, toggl_api)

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
    # GIVEN fetched before the window, with stored entries 40 and 5 days ago that are gone from Toggl
    toggl_api.rows = []
    stored = [
        new_time_entry(id='old', space=SAT_PROJECT, start=_days_ago(40)),
        new_time_entry(id='recent', space=SAT_PROJECT, start=_days_ago(5)),
    ]
    TimeEntryRepository(session).replace(_origin(SAT_PROJECT), _days_ago(400), _days_ago(0), stored)
    window = timedelta(seconds=TOGGL_CONFIG.fetch_window_seconds)
    synced_at = datetime.now(UTC) - window * 2
    synced_before = TimeSourceSync(resume_from=synced_at - timedelta(days=REFRESH_DAYS), synced_at=synced_at)
    TimeSourceSyncRepository(session).save(_origin(SAT_PROJECT, ADMIN_PROJECT), synced_before)
    cut = _time_service(session, toggl_api)

    # WHEN
    cut.sync_time_entries(force_fetch=force_fetch)

    # THEN
    assert [entry.id for entry in TimeEntryRepository(session).find(_origin(SAT_PROJECT))] == kept


@pytest.mark.parametrize(('project_slugs', 'synced'), [
    pytest.param(['admin'], True, id='whole-source-of-a-project'),
    pytest.param(['web'], False, id='project-without-time'),
])
def test_sync_time_entries_syncs_the_time_sources_of_the_projects_given_whole(
    session: Session, toggl_api: TogglApi, project_slugs: list[str], synced: bool
) -> None:
    # GIVEN sat and admin on Toggl, and web with no time source
    cut = _time_service(session, toggl_api, _time_config(with_web=True))

    # WHEN
    cut.sync_time_entries(project_slugs=project_slugs)

    # THEN
    stored = TimeEntryRepository(session).find(_origin(SAT_PROJECT, ADMIN_PROJECT))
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
    # GIVEN the SAT space synced with only SAT-7, and a web project with tickets in WEB
    TicketRepository(session).save(new_ticket(key='SAT-7', space='SAT'), datetime.now(UTC))
    TicketSpaceSyncRepository(session).save('jira', 'SAT', datetime.now(UTC))
    cut = _time_service(session, toggl_api, _time_config(with_web=True))

    # WHEN
    cut.sync_time_entries()

    # THEN
    entry = _stored_entry(session, entry_id)
    assert (entry.ticket_key, entry.flags) == (ticket_key, flags)


def test_sync_time_entries_keeps_an_unvalidated_key_until_its_space_is_synced(
    session: Session, toggl_api: TogglApi
) -> None:
    # GIVEN
    cut = _time_service(session, toggl_api)

    # WHEN
    cut.sync_time_entries()

    # THEN
    entry = _stored_entry(session, '9006')
    assert (entry.ticket_key, entry.flags) == ('SAT-99', set())


def test_sync_time_entries_drops_a_sprint_that_doesnt_exist_with_a_flag(session: Session) -> None:
    # GIVEN entries in a stored sprint and in a missing one
    sat_7 = new_ticket(key='SAT-7', space='SAT', sprints=(new_sprint(name='Sprint 1'),))
    TicketRepository(session).save(sat_7, datetime.now(UTC))
    start = _days_ago(1)
    source = _ReportedEntries([
        new_time_entry(id='1', space=ADMIN_PROJECT, start=start, end=start + timedelta(hours=1), sprint='Sprint 1'),
        new_time_entry(id='2', space=ADMIN_PROJECT, start=start, end=start + timedelta(hours=1), sprint='Sprint 9'),
    ])
    cut = SyncService(_time_config(), session, [], [source])

    # WHEN
    cut.sync_time_entries()

    # THEN
    entries = TimeEntryRepository(session).find(_origin(ADMIN_PROJECT))
    assert [(entry.sprint, entry.flags) for entry in entries] == [
        ('Sprint 1', set()), (None, {TimeEntryFlag.SPRINT_NOT_FOUND})
    ]


@dataclass
class _ReportedEntries:
    """A time source reporting these entries, as sources other than Toggl can report sprints."""

    entries: list[TimeEntry]
    slug: str = 'toggl'
    max_fetch_days: int = 364

    def fetch_time_entries(
        self, spaces: Collection[str], start: datetime, end: datetime, ticket_spaces: Collection[str]
    ) -> list[TimeEntry]:
        return [entry for entry in self.entries if entry.space in spaces and start <= entry.start < end]


def _tickets_service(session: Session, jira_api: JiraApi, config: Config | None = None) -> SyncService:
    return SyncService(config or _tickets_config(), session, [jira_source(jira_api)], [])


def _time_service(session: Session, toggl_api: TogglApi, config: Config | None = None) -> SyncService:
    return SyncService(config or _time_config(), session, [], [_toggl(toggl_api)])


def _tickets_config() -> Config:
    # sat, with tickets in jira's SAT.
    return Config(data_dir=Path(), sources=(JIRA_CONFIG,), projects=(_sat(),))


def _two_jiras_config() -> Config:
    # sat on jira's SAT, web on jira's WEB, and sat-meteo on other's SAT.
    return Config(
        data_dir=Path(),
        sources=(JIRA_CONFIG, replace(JIRA_CONFIG, slug='other')),
        projects=(
            _sat(),
            _web(),
            Project(slug='sat-meteo', tickets=TicketOrigin(source='other', space='SAT'), time=None),
        ),
    )


def _time_config(with_web: bool = False) -> Config:
    # sat, with tickets in Jira's SAT and time in Toggl's SAT, admin, with time in Toggl's Admin, and with_web, web
    # with tickets in Jira's WEB and no time.
    projects = (
        replace(_sat(), time=TimeOrigin(source='toggl', spaces=(SAT_PROJECT,))),
        Project(slug='admin', tickets=None, time=TimeOrigin(source='toggl', spaces=(ADMIN_PROJECT,))),
    )
    return Config(
        data_dir=Path(), sources=(JIRA_CONFIG, TOGGL_CONFIG), projects=(*projects, _web()) if with_web else projects
    )


def _sat() -> Project:
    return Project(slug='sat', tickets=TicketOrigin(source='jira', space='SAT'), time=None)


def _web() -> Project:
    return Project(slug='web', tickets=TicketOrigin(source='jira', space='WEB'), time=None)


def _window() -> timedelta:
    return timedelta(seconds=JIRA_CONFIG.fetch_window_seconds)


def _toggl(toggl_api: TogglApi) -> TimeSource:
    return TogglSource(TOGGL_CONFIG, TogglClient(lambda: 'token', transport=httpx.MockTransport(toggl_api)))


def _origin(*spaces: str) -> TimeOrigin:
    return TimeOrigin(source='toggl', spaces=spaces)


def _stored_keys(session: Session) -> set[str]:
    return {ticket.key for ticket in TicketRepository(session).find(_tickets_config().ticket_origins())}


def _stored_entry(session: Session, entry_id: str) -> TimeEntry:
    return next(entry for entry in TimeEntryRepository(session).find(_origin(SAT_PROJECT)) if entry.id == entry_id)


def _days_ago(days: int) -> datetime:
    return datetime.now(UTC).replace(hour=12, minute=0, second=0, microsecond=0) - timedelta(days=days)
