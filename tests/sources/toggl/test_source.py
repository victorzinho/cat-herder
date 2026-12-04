
import pytest

from cat_herder.domain.time_entry import TimeEntry, TimeEntryFlag
from cat_herder.sources.errors import SourceError, SourceUnreachable
from cat_herder.sources.toggl import source
from tests.helpers import november, october, parse
from tests.toggl_api import ADMIN_PROJECT, SAT_PROJECT, TogglApi, toggl_source


def test_fetch_time_entries_maps_the_finished_entries_of_those_spaces_from_every_page(
    toggl_api: TogglApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    # GIVEN
    monkeypatch.setattr(source, 'SEARCH_PAGE_SIZE', 2)
    cut = toggl_source(toggl_api)

    # WHEN
    entries = cut.fetch_time_entries([SAT_PROJECT, ADMIN_PROJECT, 'Holidays'], october(1), november(1))

    # THEN
    assert [entry.id for entry in entries] == ['9001', '9002', '9003', '9004', '9005', '9006', '9007', '9008']
    assert entries[0] == TimeEntry(
        source='toggl',
        id='9001',
        space=SAT_PROJECT,
        person='456',
        description='SAT-7 Retry failed meteo imports',
        start=parse('2026-10-20T09:00:00+02:00'),
        end=parse('2026-10-20T11:00:00+02:00'),
        ticket_key='SAT-7',
    )
    assert (entries[3].ticket_key, entries[3].flags) == (None, {TimeEntryFlag.SEVERAL_TICKETS})
    # the source just returns whatever looks like a ticket (even UTF-8); callers figure it out with project context
    assert (entries[2].ticket_key, entries[2].flags) == ('UTF-8', set())


@pytest.mark.parametrize(('tag_ids', 'sprint', 'flags'), [
    pytest.param([203, 201], 'all SPRINT 5', set[TimeEntryFlag](), id='one-matching-tag'),
    pytest.param([201], None, set[TimeEntryFlag](), id='no-matching-tag'),
    pytest.param([202, 203], None, {TimeEntryFlag.SEVERAL_SPRINTS}, id='two-matching-tags'),
])
def test_fetch_time_entries_names_the_sprint_by_tag(
    toggl_api: TogglApi, tag_ids: list[int], sprint: str | None, flags: set[TimeEntryFlag]
) -> None:
    # GIVEN
    toggl_api.rows[6]['tag_ids'] = tag_ids  # time entry for admin project
    cut = toggl_source(toggl_api)

    # WHEN
    [entry] = cut.fetch_time_entries([ADMIN_PROJECT], october(1), november(1))

    # THEN
    assert (entry.sprint, entry.flags) == (sprint, flags)


def test_fetch_time_entries_raises_source_unreachable_when_toggl_cant_be_reached(toggl_api: TogglApi) -> None:
    # GIVEN
    toggl_api.reachable = False
    cut = toggl_source(toggl_api)

    # WHEN / THEN
    with pytest.raises(SourceUnreachable):
        cut.fetch_time_entries([SAT_PROJECT], october(1), november(1))


def test_fetch_time_entries_raises_source_error_when_toggl_answers_with_an_error(toggl_api: TogglApi) -> None:
    # GIVEN no quota left
    toggl_api.searches_left = 0
    cut = toggl_source(toggl_api)

    # WHEN / THEN
    with pytest.raises(SourceError, match='HTTP 402 You have hit your hourly limit'):
        cut.fetch_time_entries([SAT_PROJECT], october(1), november(1))
