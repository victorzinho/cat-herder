from pathlib import Path

import pytest

from cat_herder.domain.config import (
    Access,
    CommandCredential,
    Config,
    EnvCredential,
    JiraSourceConfig,
    Person,
    Project,
    Repository,
    TicketOrigin,
    TimeOrigin,
    TogglSourceConfig,
    UncommittedCriteria,
)
from cat_herder.store.config_file import CONFIG_PATH_ENV, ConfigError, load_config
from tests.helpers import CONFIG_EXAMPLE, parse, resource


@pytest.mark.parametrize(('environ', 'expected_path'), [
        pytest.param({CONFIG_PATH_ENV: '~/elsewhere.yaml'}, '~/elsewhere.yaml', id='environment-variable'),
        pytest.param({}, '~/.config/cat-herder/config.yaml', id='default'),
])
def test_load_config_reads_the_config_path(
    environ: dict[str, str], expected_path: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # GIVEN an empty home, where no config exists
    monkeypatch.setenv('HOME', str(tmp_path))

    # WHEN
    with pytest.raises(ConfigError) as error_info:
        load_config(environ)

    # THEN
    assert str(error_info.value) == f'{Path(expected_path).expanduser()}: No such file or directory'


def test_load_config_reads_relative_paths_from_the_configs_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # GIVEN the sample workspace's config, run from elsewhere
    workspace = resource('cli/workspace')
    monkeypatch.chdir(tmp_path)

    # WHEN
    config = load_config({CONFIG_PATH_ENV: str(workspace / 'config.yaml')})

    # THEN
    assert config.data_dir.resolve() == workspace / 'data'
    assert {repository.slug: repository.path.resolve() for repository in config.repositories}['website'] == (
        workspace / 'music' / 'website'
    )


def test_load_config_builds_the_docs_example() -> None:
    # WHEN
    config = load_config({CONFIG_PATH_ENV: str(CONFIG_EXAMPLE)})

    # THEN
    assert config == Config(
        data_dir=Path.home() / '.local' / 'share' / 'cat-herder',
        default_non_ticket_percent=20,
        capacity_margin_hours=2,
        sources=(
            JiraSourceConfig(
                slug='jira',
                access=Access.FULL,
                fetch_window_seconds=60,
                done_statuses=('Done',),
                discarded_statuses=('Cancelled',),
                blocking_relation='blocks',
                url='https://example.atlassian.net',
                board_ids=(7,),
                points_field='customfield_10035',
                sprints_field='customfield_10020',
                custom_fields={'size': 'customfield_10043', 'commitment': 'customfield_10044'},
                uncommitted=UncommittedCriteria(
                    priorities=('Lowest',), labels=('stretch',), custom_fields={'commitment': ('Stretch',)}
                ),
                email=EnvCredential(name='JIRA_EMAIL'),
                token=CommandCredential(command='pass show jira/token'),
            ),
            TogglSourceConfig(
                slug='toggl',
                access=Access.READ_ONLY,
                fetch_window_seconds=900,
                workspace=123,
                history_from=parse('2026-01-01T00:00:00+01:00'),
                token=EnvCredential(name='TOGGL_TOKEN'),
                sprint_tag_pattern=r'All Sprint \d+',
            ),
        ),
        people=(
            Person(
                slug='ana',
                identity_by_source={'jira': 'identity', 'toggl': 456},
                weekly_hours=30,
                hours_by_project={'sat': 8},
            ),
        ),
        repositories=(
            Repository(slug='sat', path=Path('/code/sat')),
            Repository(slug='sat-meteo', path=Path('/code/sat-meteo')),
        ),
        projects=(
            Project(
                slug='sat',
                tickets=TicketOrigin(source='jira', space='SAT'),
                time=TimeOrigin(source='toggl', spaces=('SAT-2025', 'SAT-2026')),
                repositories=('sat', 'sat-meteo'),
            ),
            Project(
                slug='admin', tickets=None, time=TimeOrigin(source='toggl', spaces=('Admin',))
            ),
        ),
    )


@pytest.mark.parametrize(
    ('filename', 'problems'),
    [
        pytest.param('missing.yaml', ['No such file or directory'], id='missing file'),
        pytest.param(
            'schema-errors.yaml',
            ["$.projects.sat.tickets: 'space' is a required property", "$: 'data_dir' is a required property"],
            id='schema errors',
        ),
        pytest.param(
            'source-errors.yaml',
            [
                "$.sources.jira: Additional properties are not allowed ('fieldz' was unexpected)",
                "$.sources.toggl.credentials.token: {'env': 'TOGGL_TOKEN', 'command': 'pass show toggl/token'} is not "
                'valid under any of the given schemas',
                "$.sources.toggl.history_from: '2026-01-01' is not a 'date-time'",
                "$.sources.toggl.sprint_tag_pattern: 'All Sprint (' is not a 'regex'",
            ],
            id='errors inside sources',
        ),
        pytest.param(
            'undefined-references.yaml',
            [
                "$.people.ana.identities: 'gitlab' is not a defined source",
                "$.people.ana.weekly_capacity.projects: 'nope' is not a defined project",
                "$.projects.admin.time.spaces: 'Shared' is already in project 'web'",
                "$.projects.sat.repositories: 'sat-meteo' is not a defined repository",
                "$.projects.sat.tickets.source: 'toggl' is not a defined ticket source",
                "$.projects.sat.time.source: 'jira' is not a defined time source",
                "$.projects.web.tickets.source: 'jirra' is not a defined ticket source",
                "$.sources.jira.uncommitted.custom_fields: 'commitment' is not one of the source's custom_fields",
            ],
            id='undefined references',
        ),
    ],
)
def test_load_config_lists_every_problem(filename: str, problems: list[str]) -> None:
    # GIVEN
    path = resource(f'config/{filename}')

    # WHEN
    with pytest.raises(ConfigError) as error_info:
        load_config({CONFIG_PATH_ENV: str(path)})

    # THEN
    assert str(error_info.value).splitlines() == [f'{path}: {problem}' for problem in problems]
