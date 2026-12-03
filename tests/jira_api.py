import json
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from cat_herder.domain.config import JiraSourceConfig
from cat_herder.sources.jira.client import SOFTWARE_API, JiraClient
from cat_herder.sources.jira.source import JiraSource
from tests.helpers import new_jira_source_config

RESOURCES = Path(__file__).parent / 'resources' / 'sources' / 'jira'
PLATFORM_PREFIX = '/rest/api/3/'
SOFTWARE_PREFIX = '/rest/agile/1.0/'
SPRINTS_FIELD = 'customfield_10020'
# The source the resources come from.
JIRA_CONFIG = new_jira_source_config(
    points_field='customfield_10035',
    sprints_field=SPRINTS_FIELD,
    board_ids=(7,),
    custom_fields={'size': 'customfield_10043', 'team': 'customfield_10044'},
)


class JiraApi:
    """Jira's REST API, platform and Jira Software, with SAT-7, its comments and children in two pages each, and its
    changelog, keeping every request it gets. Paths are relative to their API, as in "issue/SAT-7" or "sprint/43".

    Searching the SAT space finds SAT-7, with one of its two comments, and its child SAT-8; searching any other space
    finds nothing. SAT-7 takes every write: its size is an option and its team a text, and it can only go to Done.
    Creating a ticket makes SAT-11, a Task like SAT-7, with nothing but its title. SAT's Tasks and Bugs take different
    priorities, components, sizes and statuses.

    Board 7 has the sprints in sprints, by ID: All Sprint 2 in progress, All Sprint 3 not started, and All Sprint 4 not
    started, with a goal and no tickets. All Sprint 1 has ended, on another board. Tickets hold the sprints as sprints
    has them, and writing to a sprint changes it there. All Sprint 2 holds SAT-7, open, SAT-10, done, SAT-12,
    discarded where Cancelled is a discarded status, and OUT-1 to OUT-55, open, from a space no project has. A ticket
    moved leaves the sprints that haven't ended for the one it's moved to, or none, and counts as updated then.
    Searching for what was updated in the last minutes finds only those updated since.

    It fails to connect while unreachable, or for a request whose method and path, as in "PUT issue/SAT-7", is in
    unreachable_paths. A request whose method and path is in rejecting gets a 400, and so does one in rejecting_after
    once that many such requests got through.
    """

    def __init__(self) -> None:
        self.reachable = True
        self.unreachable_paths: set[str] = set()
        self.rejecting: set[str] = set()
        self.rejecting_after: dict[str, int] = {}
        self.requests: list[httpx.Request] = []
        board: dict[str, Any] = json.loads((RESOURCES / 'board-7-sprints.json').read_text())
        self.sprints: dict[int, dict[str, Any]] = {sprint['id']: sprint for sprint in board['values']}
        # The sprint each moved ticket went to, or None, and the sprints that hadn't ended when it left them.
        self.moves: dict[str, tuple[int | None, set[int]]] = {}
        self.updated_by_key: dict[str, str] = {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        call = f'{request.method} {_path(request)}'
        self.requests.append(request)
        if not self.reachable or call in self.unreachable_paths:
            raise httpx.ConnectError('Failed', request=request)
        if call in self.rejecting or self._rejected_after(call):
            return httpx.Response(400, json={'errorMessages': ['Rejected'], 'errors': {}})
        if request.url.path.startswith(SOFTWARE_PREFIX):
            return self._respond_software(request)
        return self._respond(request)

    def calls(self, call: str) -> int:
        """How many requests it got with that method and path, as in "GET board/7/sprint"."""
        return sum(f'{request.method} {_path(request)}' == call for request in self.requests)

    def writes(self) -> list[tuple[str, str, object]]:
        """The method, path and JSON body of every request it got that writes."""
        return [
            (request.method, _path(request), json.loads(request.content or 'null'))
            for request in self.requests
            if request.method != 'GET' and _path(request) != 'search/jql'
        ]

    def _rejected_after(self, call: str) -> bool:
        return call in self.rejecting_after and self.calls(call) > self.rejecting_after[call]

    def _respond_software(self, request: httpx.Request) -> httpx.Response:
        match request.method, _path(request).split('/'):
            case 'GET', ['board', '7', 'sprint']:
                return httpx.Response(200, json={'startAt': 0, 'isLast': True, 'values': list(self.sprints.values())})
            case 'GET', ['sprint', sprint_id] if int(sprint_id) in self.sprints:
                return httpx.Response(200, json=self.sprints[int(sprint_id)])
            case 'POST', ['sprint', sprint_id] if int(sprint_id) in self.sprints:
                sprint = self.sprints[int(sprint_id)]
                sprint.update(json.loads(request.content))
                if sprint['state'] == 'closed':
                    sprint['completeDate'] = datetime.now(UTC).isoformat()
                return httpx.Response(200, json=sprint)
            case 'POST', ['sprint', sprint_id, 'issue'] if int(sprint_id) in self.sprints:
                self._move(json.loads(request.content)['issues'], int(sprint_id))
                return httpx.Response(204)
            case 'POST', ['backlog', 'issue']:
                self._move(json.loads(request.content)['issues'], None)
                return httpx.Response(204)
            case _:
                return httpx.Response(404, json={'errorMessages': ['Not found'], 'errors': {}})

    def _move(self, keys: list[str], sprint_id: int | None) -> None:
        not_ended = {each for each, sprint in self.sprints.items() if sprint['state'] != 'closed'}
        self.moves |= {key: (sprint_id, not_ended) for key in keys}
        self.updated_by_key |= dict.fromkeys(keys, datetime.now(UTC).isoformat())

    def _with_current_sprints(self, issue: dict[str, Any]) -> dict[str, Any]:
        fields: dict[str, Any] = issue['fields']
        fields['updated'] = self.updated_by_key.get(issue['key'], fields['updated'])
        held: list[dict[str, Any]] = fields.get(SPRINTS_FIELD) or []
        sprints = [self.sprints.get(sprint['id'], sprint) for sprint in held]
        if issue['key'] in self.moves:
            sprint_id, left = self.moves[issue['key']]
            sprints = [sprint for sprint in sprints if sprint['id'] not in left]
            if sprint_id is not None:
                sprints.append(self.sprints[sprint_id])
        if SPRINTS_FIELD in fields:
            fields[SPRINTS_FIELD] = sprints or None
        return issue

    def _respond(self, request: httpx.Request) -> httpx.Response:
        match request.method, _path(request):
            case 'GET', 'issue/SAT-7/editmeta':
                resource = 'editmeta.json'
            case 'GET', 'issueLinkType':
                resource = 'issue-link-types.json'
            case 'GET', 'issue/SAT-7/transitions' | 'issue/SAT-11/transitions':
                resource = 'transitions.json'
            case ('PUT', 'issue/SAT-7') | ('POST', 'issue/SAT-7/transitions') | ('POST', 'issue/SAT-11/transitions'):
                return httpx.Response(204)
            case 'GET', 'issue/createmeta/SAT/issuetypes':
                resource = 'createmeta-issuetypes.json'
            case 'GET', 'issue/createmeta/SAT/issuetypes/10006':
                resource = 'createmeta-task.json'
            case 'GET', 'issue/createmeta/SAT/issuetypes/10008':
                resource = 'createmeta-bug.json'
            case 'GET', 'project/SAT/statuses':
                resource = 'project-sat-statuses.json'
            case 'POST', 'issue':
                return httpx.Response(201, json={'id': '10011', 'key': 'SAT-11'})
            case 'GET', 'issue/SAT-11':
                resource = 'issue-sat-11.json'
            case 'GET', 'issue/SAT-11/comment':
                resource = 'no-comments.json'
            case 'GET', 'issue/SAT-11/changelog':
                resource = 'no-changes.json'
            case ('POST', 'issueLink') | ('POST', 'issue/SAT-7/comment'):
                return httpx.Response(201, json={})
            case 'DELETE', path if path.startswith('issueLink/'):
                return httpx.Response(204)
            case 'GET', 'issue/SAT-7':
                issue = json.loads((RESOURCES / 'issue.json').read_text())
                return httpx.Response(200, json=self._with_current_sprints(issue))
            case 'GET', 'issue/SAT-7/comment':
                resource = f'comments-page-{int(request.url.params["startAt"]) + 1}.json'
            case 'GET', 'issue/SAT-7/changelog':
                resource = 'changelog.json'
            case 'POST', 'search/jql':
                body = json.loads(request.content)
                if body['jql'].startswith('project = "SAT"'):
                    page = json.loads((RESOURCES / 'space-sat.json').read_text())
                    issues = [self._with_current_sprints(issue) for issue in page['issues']]
                    if minutes := re.search(r'updated >= -(\d+)m', body['jql']):
                        since = datetime.now(UTC) - timedelta(minutes=int(minutes[1]))
                        issues = [
                            issue for issue in issues if datetime.fromisoformat(issue['fields']['updated']) >= since
                        ]
                    return httpx.Response(200, json=page | {'issues': issues})
                elif body['jql'].startswith('sprint = 43 '):
                    resource = 'sprint-43-issues.json'
                elif body['jql'].startswith('sprint = '):
                    resource = 'no-issues.json'
                elif body['jql'].startswith('project = '):
                    resource = 'no-issues.json'
                elif body['jql'].startswith('parent in ('):
                    resource = 'space-sat-children.json'
                elif body['jql'].startswith('parent = "SAT-11"'):
                    resource = 'no-issues.json'
                else:
                    resource = f'children-page-{2 if "nextPageToken" in body else 1}.json'
            case _:
                return httpx.Response(404, json={'errorMessages': ['Issue does not exist'], 'errors': {}})
        return httpx.Response(200, json=json.loads((RESOURCES / resource).read_text()))


def jira_source(
    jira_api: Callable[[httpx.Request], httpx.Response], config: JiraSourceConfig = JIRA_CONFIG
) -> JiraSource:
    """A JiraSource answered by jira_api."""
    transport = httpx.MockTransport(jira_api)

    def credentials() -> tuple[str, str]:
        return 'ana@example.com', 'token'

    return JiraSource(
        config,
        JiraClient(config.url, credentials, transport=transport),
        JiraClient(config.url, credentials, transport=transport, api=SOFTWARE_API),
    )


def _path(request: httpx.Request) -> str:
    return request.url.path.removeprefix(PLATFORM_PREFIX).removeprefix(SOFTWARE_PREFIX)
