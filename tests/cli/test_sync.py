from typing import Any

import pytest
import yaml
from time_machine import TimeMachineFixture

from cat_herder.cli import main
from tests.helpers import parse
from tests.jira_api import JiraApi
from tests.toggl_api import TogglApi


def test_syncs_the_tickets_and_time_entries_and_says_so(
    jira_api: JiraApi, toggl_api: TogglApi, capsys: pytest.CaptureFixture[str]
) -> None:
    # WHEN
    exit_code = main(['sync'])

    # THEN
    assert exit_code == 0
    assert capsys.readouterr().out == 'Sync done.\n'
    assert jira_api.requests
    assert toggl_api.searches()


def test_stores_a_board_sprint_that_holds_no_tickets_with_its_goal(
    capsys: pytest.CaptureFixture[str], time_machine: TimeMachineFixture
) -> None:
    # GIVEN All Sprint 4, on board 7, hasn't started and holds no tickets
    time_machine.move_to(parse('2026-12-20T10:00:00Z'), tick=False)

    # WHEN
    main(['sync'])
    report = _sprint_report('All Sprint 4', capsys)

    # THEN the report of a sprint that hasn't started
    assert _header(report) == {
        'sprint': 'All Sprint 4',
        'goal': 'Write sprints from the command line',
        'start': '2026-12-01T13:00:00Z',
        'end': '2026-12-15T12:00:00Z',
    }
    assert 'problems' in report and 'now' not in report


def test_stores_what_changed_in_a_board_sprint_whose_tickets_didnt_change(
    jira_api: JiraApi, capsys: pytest.CaptureFixture[str], time_machine: TimeMachineFixture
) -> None:
    # GIVEN synced, then All Sprint 3 renamed, given a goal and started in Jira, with SAT-8 in it unchanged
    time_machine.move_to(parse('2026-12-20T10:00:00Z'), tick=False)
    main(['sync'])
    jira_api.sprints[44] |= {
        'name': 'Import hardening',
        'goal': 'Harden the imports',
        'state': 'active',
        'startDate': '2026-12-20T09:00:00.000Z',
        'endDate': '2027-01-03T12:00:00.000Z',
    }
    time_machine.move_to(parse('2026-12-20T10:01:01Z'), tick=False)

    # WHEN
    main(['sync'])
    report = _sprint_report('Import hardening', capsys)

    # THEN the report of a sprint in progress
    assert _header(report) == {
        'sprint': 'Import hardening',
        'goal': 'Harden the imports',
        'start': '2026-12-20T09:00:00Z',
        'end': '2027-01-03T12:00:00Z',
    }
    assert 'now' in report


def test_stores_an_ended_sprint_of_another_board_from_its_tickets(
    capsys: pytest.CaptureFixture[str], time_machine: TimeMachineFixture
) -> None:
    # GIVEN All Sprint 1, ended, with no goal, on a board that isn't configured, holds SAT-7
    time_machine.move_to(parse('2026-12-20T10:00:00Z'), tick=False)

    # WHEN
    main(['sync'])
    report = _sprint_report('All Sprint 1', capsys)

    # THEN the report of an ended sprint
    assert _header(report) == {
        'sprint': 'All Sprint 1',
        'goal': None,
        'start': '2026-10-20T08:00:00Z',
        'end': '2026-11-03T15:00:00Z',
    }
    assert 'outcome' in report['total']


@pytest.mark.parametrize(('args', 'board_reads'), [
    pytest.param([], 0, id='within-window'),
    pytest.param(['--force-fetch'], 1, id='forced'),
])
def test_reads_the_boards_sprints_once_per_source_within_its_window_only_if_forced(
    jira_api: JiraApi, time_machine: TimeMachineFixture, args: list[str], board_reads: int
) -> None:
    # GIVEN the jira source, with SAT, OPS and WEB, synced less than its window ago
    time_machine.move_to(parse('2026-12-20T10:00:00Z'), tick=False)
    main(['sync'])
    time_machine.move_to(parse('2026-12-20T10:00:30Z'), tick=False)
    jira_api.requests.clear()

    # WHEN
    main(['sync', *args])

    # THEN
    assert jira_api.calls('GET board/7/sprint') == board_reads


def test_reads_the_boards_sprints_on_their_own_window(jira_api: JiraApi, time_machine: TimeMachineFixture) -> None:
    # GIVEN the sprints synced more than the window ago, and every space less than that, by list
    time_machine.move_to(parse('2026-12-20T10:00:00Z'), tick=False)
    main(['sync'])
    time_machine.move_to(parse('2026-12-20T10:01:01Z'), tick=False)
    main(['list', '--project', 'sat', '--project', 'ops', '--project', 'web'])
    jira_api.requests.clear()

    # WHEN
    main(['sync'])

    # THEN
    assert jira_api.calls('GET board/7/sprint') == 1
    assert jira_api.calls('POST search/jql') == 0


@pytest.mark.parametrize(('synced_before', 'warning'), [
    pytest.param(False, 'jira unreachable, its sprints were never synced\n', id='never-synced'),
    pytest.param(
        True, 'jira unreachable, its sprints are a local copy from 2026-12-20T09:58:00Z\n', id='synced-before'
    ),
])
def test_warns_when_the_boards_sprints_cant_be_read_and_reads_them_on_the_next_sync(
    jira_api: JiraApi,
    capsys: pytest.CaptureFixture[str],
    time_machine: TimeMachineFixture,
    synced_before: bool,
    warning: str,
) -> None:
    # GIVEN Jira unreachable for the board's sprints only
    if synced_before:
        time_machine.move_to(parse('2026-12-20T09:58:00Z'), tick=False)
        main(['sync'])
    time_machine.move_to(parse('2026-12-20T10:00:00Z'), tick=False)
    jira_api.unreachable_paths.add('GET board/7/sprint')
    jira_api.requests.clear()
    capsys.readouterr()

    # WHEN
    first_exit_code = main(['sync'])
    first = capsys.readouterr()
    space_reads = jira_api.calls('POST search/jql')
    main(['sync'])

    # THEN
    assert (first_exit_code, first.err) == (0, warning)
    assert space_reads > 0
    assert jira_api.calls('GET board/7/sprint') == 2


def _sprint_report(name: str, capsys: pytest.CaptureFixture[str]) -> dict[str, Any]:
    capsys.readouterr()
    assert main(['report', 'sprint', name]) == 0
    return yaml.safe_load(capsys.readouterr().out)


def _header(report: dict[str, Any]) -> dict[str, Any]:
    # The sprint's own fields, which come first, in this order.
    return dict(list(report.items())[:4])
