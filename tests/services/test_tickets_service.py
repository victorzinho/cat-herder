from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.orm import Session

from cat_herder.domain.config import Config, Person, Project, TicketOrigin
from cat_herder.embeddings.encoder import Encoder
from cat_herder.services.sync_service import SyncService
from cat_herder.services.tickets_service import KeyNotResolved, TicketsService
from cat_herder.sources.errors import SourceUnreachable, WriteIncomplete
from cat_herder.store.ticket_repository import TicketRepository
from tests.helpers import FakeEncoder, new_link, new_ticket, new_toggl_source_config, parse
from tests.jira_api import JIRA_CONFIG, JiraApi, jira_source

WINDOW = timedelta(seconds=JIRA_CONFIG.fetch_window_seconds)
STORED_SAT_7 = new_ticket(key='SAT-7', title='As stored')
SAT = Project(slug='sat', tickets=TicketOrigin(source='jira', space='SAT'), time=None, repositories=('sat',))
TOGGL_CONFIG = new_toggl_source_config()
CONFIG = Config(
    data_dir=Path(),
    sources=(JIRA_CONFIG, TOGGL_CONFIG),
    projects=(SAT,),
    people=(
        Person(slug='ana', identity_by_source={'jira': 'account-ana'}),
        Person(slug='bob', identity_by_source={'toggl': 7}),
    ),
)
# SAT is a space in both jira and other.
TWO_JIRAS = replace(
    CONFIG,
    sources=(JIRA_CONFIG, replace(JIRA_CONFIG, slug='other'), TOGGL_CONFIG),
    projects=(
        SAT,
        Project(slug='web', tickets=TicketOrigin(source='jira', space='WEB'), time=None),
        Project(
            slug='sat-meteo', tickets=TicketOrigin(source='other', space='SAT'), time=None, repositories=('sat-meteo',)
        ),
    ),
)


def test_show_fetches_and_stores_a_ticket_not_stored(session: Session, jira_api: JiraApi) -> None:
    # GIVEN
    cut = _service(session, jira_api)

    # WHEN
    ticket = cut.show('SAT-7')

    # THEN
    assert ticket
    assert ticket.title == 'Retry failed meteo imports'
    stored = TicketRepository(session).get('jira', 'SAT-7')
    assert stored
    assert stored.ticket == ticket
    assert abs(stored.fetched_at - datetime.now(UTC)) < timedelta(seconds=1)


@pytest.mark.parametrize(('fetched_ago', 'force_fetch', 'fetches'), [
    pytest.param(WINDOW / 2, False, False, id='within-window'),
    pytest.param(WINDOW * 2, False, True, id='after-window'),
    pytest.param(WINDOW / 2, True, True, id='forced-within-window'),
])
def test_show_fetches_a_stored_ticket_only_after_the_window_or_when_forced(
    session: Session, jira_api: JiraApi, fetched_ago: timedelta, force_fetch: bool, fetches: bool
) -> None:
    # GIVEN SAT-7 stored fetched_ago
    TicketRepository(session).save(STORED_SAT_7, datetime.now(UTC) - fetched_ago)
    cut = _service(session, jira_api)

    # WHEN
    ticket = cut.show('SAT-7', force_fetch=force_fetch)

    # THEN
    assert ticket
    assert (ticket != STORED_SAT_7) is fetches
    assert bool(jira_api.requests) is fetches


def test_show_fetches_a_ticket_known_only_through_another(session: Session, jira_api: JiraApi) -> None:
    # GIVEN SAT-7 just fetched, which mentions its parent SAT-2
    cut = _service(session, jira_api)
    cut.show('SAT-7')
    jira_api.requests.clear()

    # WHEN
    cut.show('SAT-2')

    # THEN
    assert [request.url.path for request in jira_api.requests] == ['/rest/api/3/issue/SAT-2']


def test_show_answers_from_the_local_copy_with_a_warning_when_unreachable(
    session: Session, jira_api: JiraApi, caplog: pytest.LogCaptureFixture
) -> None:
    # GIVEN SAT-7 stored on 2026-10-30, and Jira unreachable
    TicketRepository(session).save(STORED_SAT_7, parse('2026-10-30T09:00:00Z'))
    jira_api.reachable = False
    cut = _service(session, jira_api)

    # WHEN
    ticket = cut.show('SAT-7')

    # THEN
    assert ticket
    assert ticket == STORED_SAT_7
    assert caplog.messages == ['jira unreachable, SAT-7 is a local copy from 2026-10-30T09:00:00Z']


def test_show_answers_from_the_local_copy_with_a_warning_when_jira_answers_with_an_error(
    session: Session, jira_api: JiraApi, caplog: pytest.LogCaptureFixture
) -> None:
    # GIVEN SAT-7 stored on 2026-10-30, and Jira rejecting it
    TicketRepository(session).save(STORED_SAT_7, parse('2026-10-30T09:00:00Z'))
    jira_api.rejecting.add('GET issue/SAT-7')
    cut = _service(session, jira_api)

    # WHEN
    ticket = cut.show('SAT-7')

    # THEN
    assert ticket == STORED_SAT_7
    assert caplog.messages[0].startswith('jira failed, SAT-7 is a local copy from 2026-10-30T09:00:00Z: GET ')
    assert caplog.messages[0].endswith('HTTP 400 Rejected')


def test_show_raises_when_unreachable_and_not_stored(session: Session, jira_api: JiraApi) -> None:
    # GIVEN
    jira_api.reachable = False
    cut = _service(session, jira_api)

    # WHEN / THEN
    with pytest.raises(SourceUnreachable, match='jira unreachable, and SAT-7 has no local copy'):
        cut.show('SAT-7')


def test_show_deletes_the_local_copy_of_a_ticket_gone_from_the_source(session: Session, jira_api: JiraApi) -> None:
    # GIVEN SAT-9 stored long ago, and gone from Jira since
    TicketRepository(session).save(new_ticket(key='SAT-9'), datetime.now(UTC) - WINDOW * 2)
    cut = _service(session, jira_api)

    # WHEN
    ticket = cut.show('SAT-9')

    # THEN
    assert ticket is None
    assert TicketRepository(session).get('jira', 'SAT-9') is None


@pytest.mark.parametrize(('key', 'git_repository', 'source'), [
    pytest.param('other:SAT-7', None, 'other', id='qualified'),
    pytest.param('WEB-7', None, 'jira', id='prefix-in-one-source'),
    pytest.param('SAT-7', 'sat-meteo', 'other', id='tie-broken-by-git-repository'),
    pytest.param('SAT-7', 'sat', 'jira', id='tie-broken-by-another-git-repository'),
])
def test_show_resolves_the_key_to_its_source(
    session: Session, key: str, git_repository: str | None, source: str
) -> None:
    # GIVEN every source stored with a ticket of every space, so nothing is fetched
    for slug in ('jira', 'other'):
        for ticket_key in ('SAT-7', 'WEB-7'):
            stored = new_ticket(source=slug, key=ticket_key, space=ticket_key[:3])
            TicketRepository(session).save(stored, datetime.now(UTC))
    cut = TicketsService(TWO_JIRAS, session, (), git_repository)

    # WHEN
    ticket = cut.show(key)

    # THEN
    assert ticket
    assert ticket.source == source


@pytest.mark.parametrize(('key', 'message'), [
    pytest.param('SAT-7', 'SAT-7 is in several sources, use one of: jira:SAT-7, other:SAT-7', id='ambiguous'),
    pytest.param('OPS-1', 'OPS-1 is in several sources, use one of: jira:OPS-1, other:OPS-1', id='prefix-no-project'),
    pytest.param('SAT', 'SAT is not a ticket key, such as SAT-7', id='not-a-key'),
])
def test_show_raises_for_a_key_that_doesnt_resolve(session: Session, key: str, message: str) -> None:
    # GIVEN no current git repository to break ties
    cut = TicketsService(TWO_JIRAS, session, (), None)

    # WHEN / THEN
    with pytest.raises(KeyNotResolved, match=f'^{message}$'):
        cut.show(key)


def test_show_gives_a_prefix_in_no_project_to_the_only_ticket_source(session: Session) -> None:
    # GIVEN jira as the only ticket source, with OPS-1 stored
    TicketRepository(session).save(new_ticket(key='OPS-1', space='OPS'), datetime.now(UTC))
    cut = TicketsService(CONFIG, session, (), None)

    # WHEN
    ticket = cut.show('OPS-1')

    # THEN
    assert ticket == new_ticket(key='OPS-1', space='OPS')


@pytest.mark.parametrize(('filters', 'keys'), [
    pytest.param({'project_slugs': ['sat']}, ['SAT-7', 'SAT-8', 'SAT-10'], id='project'),
    pytest.param({'statuses': ['To do', 'Done']}, ['SAT-8', 'SAT-10'], id='any-of-several-statuses'),
    pytest.param({'sprint_name': 'All Sprint 1'}, ['SAT-7'], id='sprint-by-name'),
    pytest.param({'assignee_slug': 'ana'}, ['SAT-7'], id='assignee'),
    pytest.param({'assignee_slug': 'bob'}, [], id='assignee-with-no-identity-in-the-source'),
    pytest.param({'updated_since': parse('2026-10-29T00:00:00Z')}, ['SAT-8', 'SAT-10'], id='updated-since'),
    pytest.param({'statuses': ['Done'], 'assignee_slug': 'ana'}, [], id='every-filter-must-match'),
])
def test_list_tickets_lists_the_full_tickets_matching_every_filter(
    session: Session, jira_api: JiraApi, filters: dict[str, Any], keys: list[str]
) -> None:
    # GIVEN the SAT space synced, where SAT-7 is Ana's, and SAT-2 only known as its parent
    _sync(session, jira_api)
    cut = _service(session, jira_api)

    # WHEN
    tickets = cut.list_tickets(**filters)

    # THEN
    assert [ticket.key for ticket in tickets] == keys


def test_search_searches_the_full_tickets_of_those_projects_and_statuses(session: Session, jira_api: JiraApi) -> None:
    # GIVEN the SAT space synced, where SAT-7 is in progress, and every ticket mentions imports
    _sync(session, jira_api)
    cut = _service(session, jira_api, load_encoder=FakeEncoder)

    # WHEN
    hits = cut.search('imports', project_slugs=['sat'], statuses=['To do', 'Done'])

    # THEN
    assert {hit.ticket.key for hit in hits} == {'SAT-8', 'SAT-10'}


def test_list_tickets_lists_the_tickets_with_any_of_the_labels_matching_every_other_filter(session: Session) -> None:
    # GIVEN
    repository = TicketRepository(session)
    repository.save(new_ticket(key='SAT-1', labels=('needs-refinement', 'backend')), datetime.now(UTC))
    repository.save(new_ticket(key='SAT-2', labels=('Needs-Refinement',)), datetime.now(UTC))
    repository.save(new_ticket(key='SAT-3', labels=('needs-refinement-later',)), datetime.now(UTC))
    repository.save(new_ticket(key='SAT-4', status='Done', labels=('needs-refinement',)), datetime.now(UTC))
    repository.save(new_ticket(key='SAT-5'), datetime.now(UTC))
    repository.save(new_ticket(key='WEB-1', space='WEB', labels=('frontend',)), datetime.now(UTC))
    cut = TicketsService(TWO_JIRAS, session, (), None)

    # WHEN
    tickets = cut.list_tickets(statuses=['To do'], labels=['needs-refinement', 'frontend'])

    # THEN
    assert [ticket.key for ticket in tickets] == ['SAT-1', 'SAT-2', 'WEB-1']


def test_search_limits_the_tickets_with_any_of_the_labels_matching_every_other_filter(session: Session) -> None:
    # GIVEN
    repository = TicketRepository(session)
    repository.save(
        new_ticket(key='SAT-1', title='Rename the login button', labels=('Needs-Refinement',)), datetime.now(UTC)
    )
    repository.save(new_ticket(key='SAT-2', title='Move the login link', labels=('maintenance',)), datetime.now(UTC))
    repository.save(
        new_ticket(key='SAT-3', title='Login', description='Login fails.', status='Done', labels=('maintenance',)),
        datetime.now(UTC),
    )
    repository.save(
        new_ticket(key='SAT-4', title='Login', description='Login fails.', labels=('needs-refinement-later',)),
        datetime.now(UTC),
    )
    repository.save(new_ticket(key='SAT-5', title='Login', description='Login fails.'), datetime.now(UTC))
    cut = TicketsService(CONFIG, session, (), None, FakeEncoder)

    # WHEN
    hits = cut.search('login', statuses=['To do'], labels=['needs-refinement', 'maintenance'], limit=2)

    # THEN
    assert {hit.ticket.key for hit in hits} == {'SAT-1', 'SAT-2'}


def test_create_creates_the_ticket_and_stores_it_as_the_source_has_it(session: Session, jira_api: JiraApi) -> None:
    # GIVEN
    cut = _service(session, jira_api)

    # WHEN
    key = cut.create(new_ticket(key='', title='Alert on retries'))

    # THEN
    assert key == 'SAT-11'
    stored = TicketRepository(session).get('jira', 'SAT-11')
    assert stored
    assert stored.ticket.title == 'Alert on retries'


def test_edit_writes_the_edit_and_stores_the_ticket_as_the_source_has_it(session: Session, jira_api: JiraApi) -> None:
    # GIVEN SAT-7 as Jira has it, and stored as it was long ago
    cut = _service(session, jira_api)
    sat_7 = cut.show('SAT-7')
    assert sat_7
    TicketRepository(session).save(STORED_SAT_7, datetime.now(UTC) - WINDOW * 2)

    # WHEN
    cut.edit(replace(sat_7, title='Retry meteo imports'))

    # THEN
    assert jira_api.writes() == [('PUT', 'issue/SAT-7', {'fields': {'summary': 'Retry meteo imports'}, 'update': {}})]
    stored = TicketRepository(session).get('jira', 'SAT-7')
    assert stored
    assert stored.ticket.title == 'Retry failed meteo imports'
    assert abs(stored.fetched_at - datetime.now(UTC)) < timedelta(seconds=1)


def test_edit_refreshes_the_local_copy_when_the_write_fails_partway(session: Session, jira_api: JiraApi) -> None:
    # GIVEN SAT-7 stored long ago, and Jira rejecting new links
    cut = _service(session, jira_api)
    sat_7 = cut.show('SAT-7')
    assert sat_7
    TicketRepository(session).save(sat_7, datetime.now(UTC) - WINDOW * 2)
    jira_api.rejecting.add('POST issueLink')
    edited = replace(sat_7, title='Retry meteo imports', links=(new_link(from_key='SAT-7', to_key='SAT-10'),))

    # WHEN
    with pytest.raises(WriteIncomplete):
        cut.edit(edited)

    # THEN
    stored = TicketRepository(session).get('jira', 'SAT-7')
    assert stored
    assert abs(stored.fetched_at - datetime.now(UTC)) < timedelta(seconds=1)


def test_comment_adds_it_and_stores_the_ticket_as_the_source_has_it(session: Session, jira_api: JiraApi) -> None:
    # GIVEN
    cut = _service(session, jira_api)

    # WHEN
    cut.comment('SAT-7', 'Done')

    # THEN
    assert [write[:2] for write in jira_api.writes()] == [('POST', 'issue/SAT-7/comment')]
    assert TicketRepository(session).get('jira', 'SAT-7')


def test_comment_succeeds_when_storing_the_ticket_after_fails(session: Session, jira_api: JiraApi) -> None:
    # GIVEN Jira failing to read SAT-7 back
    cut = _service(session, jira_api)
    jira_api.rejecting.add('GET issue/SAT-7')

    # WHEN
    cut.comment('SAT-7', 'Done')

    # THEN
    assert [write[:2] for write in jira_api.writes()] == [('POST', 'issue/SAT-7/comment')]
    assert not TicketRepository(session).get('jira', 'SAT-7')


def test_source_of_resolves_the_key_to_its_source(session: Session) -> None:
    # GIVEN SAT in jira and other, with the git repository breaking the tie
    cut = TicketsService(TWO_JIRAS, session, (), 'sat-meteo')

    # WHEN / THEN
    assert cut.source_of('SAT-7') == 'other'
    assert cut.source_of('jira:SAT-7') == 'jira'


def _service(
    session: Session, jira_api: JiraApi, config: Config = CONFIG, load_encoder: Callable[[], Encoder] | None = None
) -> TicketsService:
    return TicketsService(config, session, (jira_source(jira_api),), None, load_encoder)


def _sync(session: Session, jira_api: JiraApi) -> None:
    SyncService(CONFIG, session, (jira_source(jira_api),), ()).sync_tickets()
