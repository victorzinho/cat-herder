from pathlib import Path
from typing import Any

import pytest
import yaml
from time_machine import TimeMachineFixture

from cat_herder.cli import main
from cat_herder.store.database import database_session, open_database
from cat_herder.store.sprint_repository import SprintRepository
from tests.helpers import new_sprint, parse
from tests.jira_api import JiraApi


@pytest.fixture(autouse=True)
def synced(jira_api: JiraApi, time_machine: TimeMachineFixture, capsys: pytest.CaptureFixture[str]) -> None:
    """Every test starts at 2026-11-20T10:00:00Z, with the workspace synced and nothing captured or requested yet."""
    time_machine.move_to(parse('2026-11-20T10:00:00Z'), tick=False)
    main(['sync'])
    capsys.readouterr()
    jira_api.requests.clear()


@pytest.fixture
def open_keys() -> list[str]:
    """The open tickets All Sprint 2 holds, sorted."""
    return [*(f'OUT-{number}' for number in range(1, 56)), 'SAT-7']


@pytest.mark.parametrize('command', [
    pytest.param(['sprint', 'edit', 'All Sprint 3', '--goal', 'Harden the imports'], id='edit'),
    pytest.param(['sprint', 'start', 'All Sprint 3'], id='start'),
    pytest.param(['sprint', 'close', 'All Sprint 3', '--to-backlog'], id='close'),
])
def test_refuses_a_name_several_sprints_have_without_contacting_the_source(
    jira_api: JiraApi, tmp_path: Path, capsys: pytest.CaptureFixture[str], command: list[str]
) -> None:
    # GIVEN another All Sprint 3, in another source
    with database_session(open_database(tmp_path / 'data')) as session:
        SprintRepository(session).save(new_sprint(source='other', id='44', name='All Sprint 3'))

    # WHEN
    exit_code = main(command)

    # THEN
    assert (exit_code, capsys.readouterr().err) == (
        1, 'cat-herder: All Sprint 3 is several sprints, use one of: --id jira:44, --id other:44\n',
    )
    assert jira_api.requests == []


@pytest.mark.parametrize('command', [
    pytest.param(['sprint', 'edit', 'All Sprint 3', '--goal', 'Harden the imports'], id='edit'),
    pytest.param(['sprint', 'start', 'All Sprint 3'], id='start'),
    pytest.param(['sprint', 'close', 'All Sprint 3', '--to-backlog'], id='close'),
])
def test_refuses_a_sprint_of_a_read_only_source_without_contacting_it(
    jira_api: JiraApi, tmp_path: Path, capsys: pytest.CaptureFixture[str], command: list[str]
) -> None:
    # GIVEN
    config = tmp_path / 'config.yaml'
    config.write_text(config.read_text().replace('access: full', 'access: read-only'))

    # WHEN
    exit_code = main(command)

    # THEN
    assert (exit_code, capsys.readouterr().err) == (1, 'cat-herder: jira is read-only in the config\n')
    assert jira_api.requests == []


def test_edit_writes_only_the_name(jira_api: JiraApi, capsys: pytest.CaptureFixture[str]) -> None:
    # GIVEN All Sprint 4, which hasn't started, with a goal

    # WHEN
    exit_code = main(['sprint', 'edit', 'All Sprint 4', '--name', 'Sprint writes'])
    report = _sprint_report('Sprint writes', capsys)

    # THEN
    assert exit_code == 0
    assert jira_api.writes() == [('POST', 'sprint/45', {'name': 'Sprint writes'})]
    assert _header(report) == {
        'sprint': 'Sprint writes',
        'goal': 'Write sprints from the command line',
        'start': '2026-12-01T13:00:00Z',
        'end': '2026-12-15T12:00:00Z',
    }


def test_edit_clears_only_the_goal(jira_api: JiraApi, capsys: pytest.CaptureFixture[str]) -> None:
    # GIVEN All Sprint 4, which hasn't started, with a goal

    # WHEN
    exit_code = main(['sprint', 'edit', 'All Sprint 4', '--goal', ''])
    report = _sprint_report('All Sprint 4', capsys)

    # THEN
    assert exit_code == 0
    assert jira_api.writes() == [('POST', 'sprint/45', {'goal': ''})]
    assert _header(report) == {
        'sprint': 'All Sprint 4',
        'goal': None,
        'start': '2026-12-01T13:00:00Z',
        'end': '2026-12-15T12:00:00Z',
    }


def test_start_starts_a_sprint_that_hasnt_started_now_until_its_planned_end(
    jira_api: JiraApi, capsys: pytest.CaptureFixture[str]
) -> None:
    # GIVEN All Sprint 3 hasn't started, and ends on December 1st

    # WHEN
    exit_code = main(['sprint', 'start', 'All Sprint 3'])
    report = _sprint_report('All Sprint 3', capsys)

    # THEN the report of a sprint in progress
    assert exit_code == 0
    assert _header(report) == {
        'sprint': 'All Sprint 3',
        'goal': None,
        'start': '2026-11-20T10:00:00Z',
        'end': '2026-12-01T12:00:00Z',
    }
    assert report['now'] == '2026-11-20T10:00:00Z'


def test_start_refuses_a_sprint_jira_has_in_progress_without_writing(
    jira_api: JiraApi, capsys: pytest.CaptureFixture[str]
) -> None:
    # GIVEN Jira has All Sprint 3 in progress, while the local copy has it as not started
    jira_api.sprints[44]['state'] = 'active'

    # WHEN
    exit_code = main(['sprint', 'start', 'All Sprint 3'])

    # THEN
    assert (exit_code, capsys.readouterr().err) == (
        1,
        'cat-herder: All Sprint 3 (jira:44) cannot be started, either closed or in progress\n',
    )
    assert jira_api.writes() == []


def test_close_moves_the_open_tickets_to_the_destination_then_closes_the_sprint(
    jira_api: JiraApi, open_keys: list[str]
) -> None:
    # GIVEN All Sprint 2 in progress, with 56 open tickets, from SAT and OUT, which no project has, a done and a
    # discarded one; All Sprint 3 hasn't started

    # WHEN
    exit_code = main(['sprint', 'close', 'All Sprint 2', '--to', 'All Sprint 3'])

    # THEN
    assert exit_code == 0
    assert jira_api.writes() == [
        ('POST', 'sprint/44/issue', {'issues': open_keys[:50]}),
        ('POST', 'sprint/44/issue', {'issues': open_keys[50:]}),
        ('POST', 'sprint/43', {'state': 'closed'}),
    ]


def test_close_to_the_backlog_leaves_the_open_tickets_in_no_sprint_that_hasnt_ended(
    jira_api: JiraApi, open_keys: list[str]
) -> None:
    # WHEN
    exit_code = main(['sprint', 'close', 'All Sprint 2', '--to-backlog'])

    # THEN
    assert exit_code == 0
    assert jira_api.writes() == [
        ('POST', 'backlog/issue', {'issues': open_keys[:50]}),
        ('POST', 'backlog/issue', {'issues': open_keys[50:]}),
        ('POST', 'sprint/43', {'state': 'closed'}),
    ]


def test_close_refuses_without_a_destination(jira_api: JiraApi) -> None:
    # WHEN
    with pytest.raises(SystemExit) as exit_info:
        main(['sprint', 'close', 'All Sprint 2'])

    # THEN
    assert exit_info.value.code == 2
    assert jira_api.requests == []


@pytest.mark.parametrize(('ended_id', 'destination', 'error'), [
    pytest.param(
        43,
        ['--to-backlog'],
        'All Sprint 2 (jira:43) cannot be closed, either not started or closed',
        id='sprint-ended-in-jira',
    ),
    pytest.param(
        44,
        ['--to', 'All Sprint 3'],
        "All Sprint 3 (jira:44) has ended in jira, and only a sprint that hasn't ended can take tickets",
        id='destination-ended-in-jira',
    ),
])
def test_close_refuses_a_sprint_or_destination_jira_has_ended_without_writing(
    jira_api: JiraApi, capsys: pytest.CaptureFixture[str], ended_id: int, destination: list[str], error: str
) -> None:
    # GIVEN Jira has ended a sprint the local copy has as not ended
    jira_api.sprints[ended_id]['state'] = 'closed'

    # WHEN
    exit_code = main(['sprint', 'close', 'All Sprint 2', *destination])

    # THEN
    assert (exit_code, capsys.readouterr().err) == (1, f'cat-herder: {error}\n')
    assert jira_api.writes() == []


def test_close_dry_run_lists_what_would_move_without_writing(
    jira_api: JiraApi, capsys: pytest.CaptureFixture[str], open_keys: list[str]
) -> None:
    # WHEN
    exit_code = main(['sprint', 'close', 'All Sprint 2', '--to', 'All Sprint 3', '--dry-run'])

    # THEN
    assert (exit_code, capsys.readouterr().out) == (0, '\n'.join(['Dry run: close would move', *open_keys]) + '\n')
    assert jira_api.writes() == []


@pytest.mark.parametrize(('rejecting_after', 'failed_call', 'moved_count'), [
    pytest.param({'POST sprint/44/issue': 1}, 'sprint/44/issue', 50, id='second-move'),
    pytest.param({'POST sprint/43': 0}, 'sprint/43', 56, id='close'),
])
def test_close_that_fails_partway_says_what_moved_and_that_the_sprint_is_still_open(
    jira_api: JiraApi,
    capsys: pytest.CaptureFixture[str],
    rejecting_after: dict[str, int],
    failed_call: str,
    moved_count: int,
    open_keys: list[str],
) -> None:
    # GIVEN
    jira_api.rejecting_after = rejecting_after

    # WHEN
    exit_code = main(['sprint', 'close', 'All Sprint 2', '--to', 'All Sprint 3'])

    # THEN
    moved, not_moved = open_keys[:moved_count], open_keys[moved_count:]
    expected = [
        "cat-herder: All Sprint 2 (jira:43) wasn't closed: "
        f'POST https://example.atlassian.net/rest/agile/1.0/{failed_call}: HTTP 400 Rejected',
        f'Moved: {", ".join(moved)}',
        *([f'Not moved: {", ".join(not_moved)}'] if not_moved else []),
    ]
    assert (exit_code, capsys.readouterr().err) == (1, '\n'.join(expected) + '\n')


def _sprint_report(name: str, capsys: pytest.CaptureFixture[str]) -> dict[str, Any]:
    capsys.readouterr()
    assert main(['report', 'sprint', name]) == 0
    return yaml.safe_load(capsys.readouterr().out)


def _header(report: dict[str, Any]) -> dict[str, Any]:
    return dict(list(report.items())[:4])
