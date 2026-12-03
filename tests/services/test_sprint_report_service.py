from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime

from sqlalchemy.orm import Session

from cat_herder.domain.config import UncommittedCriteria
from cat_herder.domain.sprint import Sprint, SprintState
from cat_herder.domain.ticket import Change, Ticket
from cat_herder.domain.time_entry import TimeEntry
from cat_herder.services.sprint_report_service import (
    ByCommitment,
    Estimate,
    OpenTicketTotals,
    SprintOutcome,
    SprintReportsService,
    TicketCount,
)
from cat_herder.store.ticket_repository import TicketRepository
from cat_herder.store.time_entry_repository import TimeEntryRepository
from tests.helpers import (
    new_change,
    new_config,
    new_jira_source_config,
    new_sprint,
    new_ticket,
    new_time_entry,
    new_time_origin,
    new_toggl_source_config,
    october,
    september,
)


def test_ticket_totals_count_the_open_tickets_and_the_hours_left_on_them(session: Session) -> None:
    # GIVEN
    sprint = _sprint(session, [
        new_ticket(key='SAT-1', assignee='account-ana', points=5, estimated_hours=8),
        new_ticket(key='SAT-2', points=3, estimated_hours=4),
        new_ticket(key='SAT-3', status='Done', points=8, estimated_hours=1, changes=(_done(october(2)),)),
    ], [new_time_entry(start=october(2), hours=6, ticket_key='SAT-1')])

    # WHEN
    report = SprintReportsService(new_config(), session).ended_sprint_report(sprint)

    # THEN
    [sat] = report.projects
    assert sat.ticket_totals.committed == OpenTicketTotals(num=2, points=8, estimated_hours=6, unassigned_hours=4)


def test_outcome_counts_the_tickets_done_discarded_or_left_open_during_the_sprint(session: Session) -> None:
    # GIVEN
    config = new_config(sources=(new_jira_source_config(discarded_statuses=('Cancelled',)), new_toggl_source_config()))
    sprint = _sprint(session, [
        new_ticket(key='SAT-1', status='Done', points=1, changes=(_done(october(2)),)),
        new_ticket(key='SAT-2', status='Cancelled', points=2),
        new_ticket(key='SAT-3', points=3),
        new_ticket(key='SAT-4', status='Done', points=5, changes=(_done(september(30)),)),
    ])

    # WHEN
    report = SprintReportsService(config, session).ended_sprint_report(sprint)

    # THEN
    [sat] = report.projects
    assert sat.outcome.committed == SprintOutcome(
        done=TicketCount(tickets=1, points=1),
        discarded=TicketCount(tickets=1, points=2),
        open=TicketCount(tickets=1, points=3),
    )


def test_planned_adds_up_the_estimates_and_how_much_they_changed_after_planning(session: Session) -> None:
    # GIVEN
    sprint = _sprint(session, [
        new_ticket(key='SAT-1', estimated_hours=2),
        new_ticket(key='SAT-2', estimated_hours=4, changes=(
            new_change(field='sprints', before=None, after='1', date=october(5)),
        )),
    ])

    # WHEN
    report = SprintReportsService(new_config(), session).ended_sprint_report(sprint)

    # THEN
    [sat] = report.projects
    assert sat.planned.committed == Estimate(estimate=6, reestimated_by=4)


def test_speeds_are_the_points_done_per_hour_committed_or_not(session: Session) -> None:
    # GIVEN
    config = new_config(sources=(
        new_jira_source_config(uncommitted=UncommittedCriteria(priorities=('Lowest',))), new_toggl_source_config()
    ))
    sprint = _sprint(session, [
        new_ticket(key='SAT-1', status='Done', points=3, changes=(_done(october(2)),)),
        new_ticket(key='SAT-2', status='Done', priority='Lowest', points=1, changes=(_done(october(2)),)),
    ], [
        new_time_entry(id='1', start=october(2), hours=2, ticket_key='SAT-1'),
        new_time_entry(id='2', start=october(2), hours=2),
    ])

    # WHEN
    report = SprintReportsService(config, session).ended_sprint_report(sprint)

    # THEN
    [sat] = report.projects
    assert (sat.ticket_speed, sat.total_speed) == (2, 1)


def test_figures_show_the_uncommitted_tickets_apart(session: Session) -> None:
    # GIVEN
    config = new_config(sources=(
        new_jira_source_config(uncommitted=UncommittedCriteria(priorities=('Lowest',))), new_toggl_source_config()
    ))
    sprint = _sprint(session, [
        new_ticket(key='SAT-1', assignee='account-ana', points=3, estimated_hours=2),
        new_ticket(key='SAT-2', assignee='account-ana', priority='Lowest', points=1, estimated_hours=1),
    ])

    # WHEN
    report = SprintReportsService(config, session).ended_sprint_report(sprint)

    # THEN
    [sat] = report.projects
    assert sat.planned == ByCommitment(
        committed=Estimate(estimate=2, reestimated_by=0), uncommitted=Estimate(estimate=1, reestimated_by=0)
    )
    assert sat.outcome == ByCommitment(
        committed=SprintOutcome(done=TicketCount(), discarded=None, open=TicketCount(tickets=1, points=3)),
        uncommitted=SprintOutcome(done=TicketCount(), discarded=None, open=TicketCount(tickets=1, points=1)),
    )
    assert sat.ticket_totals == ByCommitment(
        committed=OpenTicketTotals(num=1, points=3, estimated_hours=2, unassigned_hours=0),
        uncommitted=OpenTicketTotals(num=1, points=1, estimated_hours=1, unassigned_hours=0),
    )


def _sprint(session: Session, tickets: Sequence[Ticket], entries: Sequence[TimeEntry] = ()) -> Sprint:
    sprint = new_sprint(state=SprintState.ENDED, start=october(1), planned_end=october(15), actual_end=october(15))
    for ticket in tickets:
        TicketRepository(session).save(replace(ticket, sprints=(sprint,)), october(15))
    TimeEntryRepository(session).replace(new_time_origin(), october(1), october(15), entries)
    return sprint


def _done(day: datetime) -> Change:
    return new_change(field='status', before='In progress', after='Done', date=day)
