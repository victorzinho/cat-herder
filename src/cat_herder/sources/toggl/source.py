import re
from collections.abc import Collection, Iterator, Mapping
from datetime import UTC, datetime, timedelta

from cat_herder.domain.config import TogglSourceConfig
from cat_herder.domain.time_entry import TimeEntry, TimeEntryFlag
from cat_herder.sources.toggl import mapping
from cat_herder.sources.toggl.client import JsonObject, TogglClient

# Toggl's search covers at most 366 days, and reads them in the Toggl user's time zone, so a day is added on each side.
MAX_FETCH_DAYS = 364
SEARCH_PAGE_SIZE = 1000
PROJECTS_PAGE_SIZE = 200
TICKET_KEY = re.compile(r'\b[A-Z][A-Z0-9]*-\d+\b')
_DAY = timedelta(days=1)


class TogglSource:
    """A Toggl Track workspace, as a TimeSource. Spaces are projects, by name, ticket keys come from descriptions, and
    sprints from the tags that fully match the config's sprint_tag_pattern.

    Project IDs are looked up once, and again only when a name isn't among them.
    """

    def __init__(self, config: TogglSourceConfig, client: TogglClient) -> None:
        self._config = config
        self._client = client
        self._sprint_tag = re.compile(config.sprint_tag_pattern, re.IGNORECASE) if config.sprint_tag_pattern else None

    @property
    def slug(self) -> str:
        return self._config.slug

    @property
    def max_fetch_days(self) -> int:
        return MAX_FETCH_DAYS

    def fetch_time_entries(self, spaces: Collection[str], start: datetime, end: datetime) -> list[TimeEntry]:
        project_id_by_name = {project['name']: project['id'] for project in self._projects()}
        space_by_project_id = {project_id_by_name[space]: space for space in spaces}
        body: JsonObject = {
            'project_ids': list(space_by_project_id),
            'start_date': (start.astimezone(UTC).date() - _DAY).isoformat(),
            'end_date': (end.astimezone(UTC).date() + _DAY).isoformat(),
            'page_size': SEARCH_PAGE_SIZE,
        }
        rows = list(self._search(body))
        tagged = self._sprint_tag and any(row['tag_ids'] for row in rows)
        tag_name_by_id = {tag['id']: tag['name'] for tag in self._tags()} if tagged else {}
        return [
            self._time_entry(row, entry, space_by_project_id[row['project_id']], tag_name_by_id)
            for row in rows
            for entry in row['time_entries']
            if entry['stop'] and start <= datetime.fromisoformat(entry['start']) < end
        ]

    def _time_entry(
        self,
        row: JsonObject,
        entry: JsonObject,
        space: str,
        tag_name_by_id: Mapping[int, str],
    ) -> TimeEntry:
        keys = [key for key in dict.fromkeys(TICKET_KEY.findall(row['description'] or ''))]
        tags = [tag_name_by_id[tag_id] for tag_id in row['tag_ids'] or () if tag_id in tag_name_by_id]
        sprints = [tag for tag in tags if self._sprint_tag and self._sprint_tag.fullmatch(tag)]
        flags = set[TimeEntryFlag]()
        if len(keys) > 1:
            flags.add(TimeEntryFlag.SEVERAL_TICKETS)
        if len(sprints) > 1:
            flags.add(TimeEntryFlag.SEVERAL_SPRINTS)
        return mapping.time_entry(
            self._config,
            row,
            entry,
            space,
            ticket_key=keys[0] if len(keys) == 1 else None,
            sprint=sprints[0] if len(sprints) == 1 else None,
            flags=flags,
        )

    def _projects(self) -> Iterator[JsonObject]:
        page = 1
        while True:
            projects: list[JsonObject] = self._client.get(
                f'api/v9/workspaces/{self._config.workspace}/projects',
                {'active': 'both', 'per_page': PROJECTS_PAGE_SIZE, 'page': page},
            ).json()
            yield from projects
            if len(projects) < PROJECTS_PAGE_SIZE:
                return
            page += 1

    def _tags(self) -> list[JsonObject]:
        return self._client.get(f'api/v9/workspaces/{self._config.workspace}/tags').json() or []

    def _search(self, body: JsonObject) -> Iterator[JsonObject]:
        while True:
            response = self._client.post(f'reports/api/v3/workspace/{self._config.workspace}/search/time_entries', body)
            yield from response.json()
            if not (next_row := response.headers.get('X-Next-Row-Number')):
                return
            body = {**body, 'first_row_number': int(next_row)}
