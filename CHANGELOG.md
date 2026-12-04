# Changelog

## Unreleased

- New command `config show`: the config, or the part of it for a path or a project.
- New command `template`: a ticket YAML to fill in for `create`, or to change for `edit`, with each field's description
  and the values the source takes.
- New `docs/config.example.yaml`: every config option, commented.
- New `--dry-run` on `create` and `edit`: everything they check before writing, Jira's checks included, without writing.
- New command `search`: the tickets whose title, description or comments best match a query, by its words and by its
  meaning.
- New `board_ids` in a Jira source: their sprints are synced, empty ones included, and kept up to date even when none of
  their tickets changes.
- Sprint reports show the sprint's goal.
- New commands `sprint edit`, `sprint start` and `sprint close`: change a sprint's name, goal and dates, start it, and
  close it, moving its open tickets to a sprint that hasn't ended or to the backlog.
- `list --sprint` takes only a sprint's name: `current` no longer stands for the sprint in progress.
- New `uncommitted` in a Jira source: tickets outside the sprint goal, by priority, label or custom field. Sprint
  reports show them apart, and fill spare capacity with them, but never list them as work that won't fit.
- Toggl entries name their sprint with a tag equal to its name, ignoring case.
- New `--label` on `list` and `search`: the tickets with any of the labels given, ignoring case.

## 0.1.0

- New commands `show`, `list` and `sync`: Jira tickets through a local copy, which answers when Jira is unreachable.
- New commands `create`, `edit` and `comment`: write tickets, from YAML in the shape `show` prints.
- New command `report sprint`: a sprint's plan, progress and outcome against each person's capacity.
- New command `report project`: a project's points, hours and speed.
- Hours per ticket from Toggl.
