# cat-herder

cat-herder helps a team keep track of its work when tickets and hours live in separate tools, such as Jira and Toggl.

With it, you can:

- Read a ticket along with its links, comments and the hours spent on it
- Create and edit tickets
- Review how a finished sprint went, from where each ticket ended up to the hours each person spent against their capacity
- Check whether a planned sprint fits each person's capacity, and what's unassigned, unestimated or blocked
- Follow a sprint in progress, from the hours done so far to whether the work left still fits
- Edit, start and close sprints, moving their unfinished tickets to the next sprint or the backlog
- Find tickets by what they're about, even when they don't use the words you search for

## Quick setup

Install it with `uv tool install git+https://github.com/victorzinho/cat-herder`.

Then save this as `~/.config/cat-herder/config.yaml`, changing the values to match your own setup. It covers one Jira space, one Toggl project and one repository.

```yaml
data_dir: ~/.local/share/cat-herder

sources:
  jira:
    type: jira
    url: https://example.atlassian.net
    access: full
    fetch_window_seconds: 60
    done_statuses: [Done]
    blocking_relation: blocks
    fields: {points: customfield_10035, sprints: customfield_10020}
    credentials: {email: {env: JIRA_EMAIL}, token: {command: pass show jira/token}}
  toggl:
    type: toggl
    workspace: 123
    access: read-only
    fetch_window_seconds: 900
    history_from: 2026-01-01T00:00:00+01:00
    sprint_tag_pattern: 'Sprint \d+'
    credentials: {token: {env: TOGGL_TOKEN}}

repositories:
  web: /code/web

projects:
  web:
    tickets: {source: jira, space: WEB}
    time: {source: toggl, spaces: [Website]}
    repositories: [web]
```

- `data_dir`: where the tool keeps its local copy of what it reads, any attachments you download,
   and the model `search` downloads from Hugging Face the first time it runs (22 MB).
- `fetch_window_seconds`: how long the tool trusts that copy before asking the source again.
   Toggl's is longer because its API quota is small.
- `done_statuses`: which of your Jira's statuses count as done.
- `blocking_relation`: your Jira's wording for "A blocks B". Sprint reports use it to show blocked tickets.
- `fields`: where your Jira keeps points and sprints. These IDs are different in every Jira.
- `history_from`: how far back to read Toggl entries.
- `sprint_tag_pattern`: which Toggl tags name a sprint, as a regular expression the whole tag matches (ignoring case).
   An entry tagged with a sprint's name, counts in that sprint whatever its dates.
   **Never delete a sprint's tag, and rename it along with its sprint**: an entry whose tag is gone or no longer
   matches stops counting in that sprint.
- `credentials`: where to read each credential: `{env: NAME}` for an environment variable, or `{command: ...}`
  for a command that prints it, such as your secret store's. They're read only when the tool contacts the source.

The tool won't run without a config. To keep it somewhere else, point `CAT_HERDER_CONFIG` at it. [config.example.yaml](docs/config.example.yaml) shows every option.

Then run `cat-herder --help` to see everything it can do.

## Development

Clone [bosun](https://github.com/victorzinho/bosun) as `~/.config/bosun`; the justfile imports its recipes.
`just --list` shows the tasks. `just verify` runs what CI runs.

- Every meaningful commit adds to `## Unreleased` in `CHANGELOG.md`.
- Every breaking change also adds what to do to `MIGRATIONS.md`.
- Every breaking change from 1.0.0 bumps the major version manually (unless it's already bumped): `uv version 2.0.0.dev0`.

## Learn more

- [Model](docs/model.md): how the concepts fit together
- [Config example](docs/config.example.yaml): every config option
- [Ticket schema](src/cat_herder/cli/schemas/ticket.schema.yaml): the format for reading, creating and editing tickets
