from dataclasses import replace
from datetime import datetime, timedelta

from sqlalchemy.orm import Session
from time_machine import TimeMachineFixture

from cat_herder.domain.config import Project, TicketOrigin, UncommittedCriteria
from cat_herder.domain.sprint import SprintState
from cat_herder.domain.sprint_snapshot import Blocked
from cat_herder.services.sprint_planning_service import SprintPlanningService
from cat_herder.store.sprint_repository import SprintRepository
from cat_herder.store.ticket_repository import TicketRepository
from cat_herder.store.time_entry_repository import TimeEntryRepository
from tests.helpers import (
    august,
    new_config,
    new_jira_source_config,
    new_link,
    new_person,
    new_sprint,
    new_ticket,
    new_ticket_summary,
    new_time_entry,
    new_time_origin,
    new_toggl_source_config,
    november,
    october,
    september,
)


def test_snapshot_lists_whoever_holds_its_tickets_until_it_ends(
    session: Session, time_machine: TimeMachineFixture
) -> None:
    # GIVEN on November 1st, Bob holds SAT-1, with no capacity or hours in sat, where Ana has capacity
    time_machine.move_to(november(1), tick=False)
    config = new_config(
        projects=(Project(slug='sat', tickets=TicketOrigin(source='jira', space='SAT'), time=None),),
        people=(
            new_person(slug='ana', hours_by_project={'sat': 10}),
            new_person(slug='bob', identity_by_source={'jira': 'account-bob'}),
        ),
    )
    sprint = new_sprint(state=SprintState.NOT_STARTED, start=november(2), planned_end=november(16))
    TicketRepository(session).save(new_ticket(key='SAT-1', assignee='account-bob', sprints=(sprint,)), november(1))
    cut = SprintPlanningService(config, session)

    # WHEN
    planned = cut.snapshot(sprint)
    ended = cut.snapshot(replace(sprint, state=SprintState.ENDED, actual_end=november(16)))

    # THEN
    assert [person.person for person in planned.projects[0].people] == ['ana', 'bob']
    assert [person.person for person in ended.projects[0].people] == ['ana']


def test_snapshot_sets_aside_the_non_ticket_share_of_the_last_3_ended_sprints(
    session: Session, time_machine: TimeMachineFixture
) -> None:
    # GIVEN
    def save_sprint(name: str, start: datetime):
        SprintRepository(session).save(new_sprint(
            id=name, name=name, state=SprintState.ENDED, start=start, actual_end=start + timedelta(days=5),
        ))

    save_sprint('Sprint A', start=september(1))
    save_sprint('Sprint B', start=september(8))
    save_sprint('Sprint C', start=september(15))
    save_sprint('Old sprint', start=august(1))
    save_sprint('Web sprint', start=september(22))
    TimeEntryRepository(session).replace(new_time_origin(), august(1), october(31), [
        new_time_entry(id='0-0', start=september(1), hours=3, ticket_key='SAT-9', sprint='Sprint A'),
        new_time_entry(id='0-1', start=september(1), hours=1, ticket_key=None, sprint='Sprint A'),
        new_time_entry(id='1-0', start=september(8), hours=2, ticket_key='SAT-9', sprint='Sprint B'),
        new_time_entry(id='1-1', start=september(8), hours=2, ticket_key=None, sprint='Sprint B'),
        new_time_entry(id='2-0', start=september(15), hours=4, ticket_key='SAT-9', sprint='Sprint C'),
        new_time_entry(id='3-0', start=august(1), hours=10, ticket_key=None, sprint='Old sprint'),
    ])

    time_machine.move_to(november(1), tick=False)
    sprint = new_sprint(id='2', state=SprintState.NOT_STARTED, start=november(2), planned_end=november(16))
    TicketRepository(session).save(new_ticket(key='SAT-1', sprints=(sprint,)), fetched_at=november(1))
    TicketRepository(session).save(new_ticket(key='WEB-1', space='WEB', sprints=(sprint,)), fetched_at=november(1))

    config = new_config(
        projects=(
            Project(slug='sat', tickets=TicketOrigin(source='jira', space='SAT'), time=new_time_origin()),
            Project(slug='web', tickets=TicketOrigin(source='jira', space='WEB'), time=None),
        ),
        people=(new_person(slug='ana', hours_by_project={'sat': 10, 'web': 10}),),
        default_non_ticket_percent=20,
    )
    cut = SprintPlanningService(config, session)

    # WHEN
    snapshot = cut.snapshot(sprint)

    # THEN sat sets aside 3 h of 12, web the default, and Ana half of each
    [sat, web] = snapshot.projects
    assert (sat.everyone.non_ticket_percent, web.everyone.non_ticket_percent) == (25, 20)
    assert snapshot.total.people[0].non_ticket_percent == 22.5


def test_a_planned_sprint_shows_where_the_work_wont_fit_and_where_capacity_is_spare(
    session: Session, time_machine: TimeMachineFixture
) -> None:
    # GIVEN
    time_machine.move_to(november(1), tick=False)
    config = new_config(
        projects=(
            Project(slug='sat', tickets=TicketOrigin(source='jira', space='SAT'), time=None),
            Project(slug='web', tickets=TicketOrigin(source='jira', space='WEB'), time=None),
        ),
        people=(
            new_person(slug='ana', weekly_hours=20, hours_by_project={'sat': 10}),
            new_person(slug='bob', identity_by_source={'jira': 'account-bob'}, weekly_hours=10, hours_by_project={
                'web': 5
            }),
        ),
        default_non_ticket_percent=20,
    )
    sprint = new_sprint(state=SprintState.NOT_STARTED, start=november(2), planned_end=november(16))
    repository = TicketRepository(session)
    repository.save(new_ticket(key='SAT-1', assignee='account-ana', estimated_hours=6, sprints=(sprint,)), november(1))
    repository.save(new_ticket(key='SAT-2', estimated_hours=4, sprints=(sprint,)), november(1))
    repository.save(new_ticket(
        key='WEB-1', space='WEB', assignee='account-bob', estimated_hours=15, sprints=(sprint,),
    ), november(1))
    cut = SprintPlanningService(config, session)

    # WHEN
    snapshot = cut.snapshot(sprint)

    # THEN
    overloaded, spare = snapshot.wont_fit(margin_hours=1), snapshot.spare_capacity(margin_hours=1)
    assert [(workload.person, workload.project, workload.wont_fit_by) for workload in overloaded] == [
        (None, 'web', 7),
        ('bob', 'web', 7),  # 10h total, 80% (8h) for tickets, 15h assigned
    ]
    assert [(workload.person, workload.project, workload.spare_capacity_by) for workload in spare] == [
        (None, None, 23),  # 60h total Bob + Ana, 80% (48h) for tickets, 25h in the sprint
        (None, 'sat', 6),  # 20h total Ana, 80% (16h) for tickets, 10 in the sprint (SAT-1, SAT-2)
        ('ana', None, 26),  # 40h total Ana, 80% (32h) for tickets, 6 assigned (SAT-1)
        ('ana', 'sat', 10),  # 20h total Ana, 80% (16h) for tickets, 6 assigned (SAT-1)
    ]


def test_a_sprint_splits_the_work_left_into_committed_and_uncommitted(
    session: Session, time_machine: TimeMachineFixture
) -> None:
    # GIVEN
    time_machine.move_to(november(1), tick=False)
    config = new_config(
        sources=(new_jira_source_config(uncommitted=UncommittedCriteria(priorities=('Lowest',))),),
        projects=(Project(slug='sat', tickets=TicketOrigin(source='jira', space='SAT'), time=None),),
        people=(new_person(slug='ana'), new_person(slug='bob', identity_by_source={'jira': 'account-bob'})),
    )
    sprint = new_sprint(state=SprintState.NOT_STARTED, start=november(2), planned_end=november(16))

    def save_ticket(key: str, assignee: str | None, priority: str, estimated_hours: float):
        TicketRepository(session).save(new_ticket(
            key=key, assignee=f'account-{assignee}' if assignee else None,
            priority=priority, estimated_hours=estimated_hours, sprints=(sprint,)
        ), fetched_at=november(1))

    save_ticket('SAT-1', 'ana', priority='Medium', estimated_hours=2)
    save_ticket('SAT-2', 'ana', priority='Lowest', estimated_hours=1)
    save_ticket('SAT-3', 'bob', priority='Medium', estimated_hours=3)
    save_ticket('SAT-4', None, priority='Lowest', estimated_hours=0.5)
    cut = SprintPlanningService(config, session)

    # WHEN
    snapshot = cut.snapshot(sprint)

    # THEN
    assert {
        (workload.person, workload.committed_work_left, workload.uncommitted_work_left)
        for workload in snapshot.workloads
    } == {
        (None, 5, 1.5),  # committed SAT-1, SAT-3; uncommitted SAT-2, SAT-4
        ('ana', 2, 1),  # committed SAT-1; uncommitted SAT-2
        ('bob', 3, None),  # committed SAT-3
    }


def test_a_planned_sprint_shows_its_tickets_unassigned_unestimated_or_blocked(
    session: Session, time_machine: TimeMachineFixture
) -> None:
    # GIVEN
    time_machine.move_to(november(1), tick=False)
    config = new_config(
        sources=(new_jira_source_config(blocking_relation='blocks'), new_toggl_source_config()),
        projects=(Project(slug='sat', tickets=TicketOrigin(source='jira', space='SAT'), time=None),),
    )
    sprint = new_sprint(state=SprintState.NOT_STARTED, start=november(2), planned_end=november(16))
    for ticket in (
        new_ticket(key='SAT-1', assignee='account-ana', estimated_hours=1),
        new_ticket(key='SAT-2', estimated_hours=1),
        new_ticket(key='SAT-3', assignee='account-ana'),
        new_ticket(
            key='SAT-4',
            assignee='account-ana',
            estimated_hours=1,
            links=(
                new_link(from_key='SAT-1', relation='blocks', to_key='SAT-4'),
                new_link(from_key='SAT-9', relation='blocks', to_key='SAT-4'),
                new_link(from_key='SAT-10', relation='blocks', to_key='SAT-4'),
            ),
            related_summaries=(
                new_ticket_summary(key='SAT-1', status='To do'),
                new_ticket_summary(key='SAT-9', status='To do'),
                new_ticket_summary(key='SAT-10', status='Done'),
            ),
        ),
    ):
        TicketRepository(session).save(replace(ticket, sprints=(sprint,)), november(1))
    cut = SprintPlanningService(config, session)

    # WHEN
    snapshot = cut.snapshot(sprint)

    # THEN
    assert [ticket.key for ticket in snapshot.unassigned] == ['SAT-2']
    assert [ticket.key for ticket in snapshot.no_estimate] == ['SAT-3']
    assert snapshot.blocked_in_sprint == (Blocked(key='SAT-4', by=('SAT-1',)),)
    assert snapshot.blocked_outside == (Blocked(key='SAT-4', by=('SAT-9',)),)


def test_a_sprint_in_progress_shows_hours_above_the_capacity_or_the_estimate(
    session: Session, time_machine: TimeMachineFixture
) -> None:
    # GIVEN
    time_machine.move_to(november(9), tick=False)
    config = new_config(
        projects=(Project(slug='sat', tickets=TicketOrigin(source='jira', space='SAT'), time=new_time_origin()),),
        people=(new_person(slug='ana', weekly_hours=20, hours_by_project={'sat': 10}),),
    )
    sprint = new_sprint(name='Sprint 3', state=SprintState.IN_PROGRESS, start=november(2), planned_end=november(16))
    ticket = new_ticket(key='SAT-1', status='In progress', assignee='account-ana', estimated_hours=2, sprints=(sprint,))
    TicketRepository(session).save(ticket, november(9))
    TimeEntryRepository(session).replace(new_time_origin(), november(2), november(9), [
        new_time_entry(id='1', start=november(3), hours=3, ticket_key='SAT-1'),
        new_time_entry(id='2', start=november(4), hours=22),
    ])
    cut = SprintPlanningService(config, session)

    # WHEN
    snapshot = cut.snapshot(sprint)

    # THEN
    exceeded = snapshot.capacity_exceeded
    assert [(workload.person, workload.project, workload.hours_done, workload.capacity) for workload in exceeded] == [
        (None, 'sat', 25, 20),
        ('ana', 'sat', 25, 20),
    ]
    assert [(ticket.key, ticket.hours, ticket.estimate) for ticket in snapshot.estimate_exceeded] == [('SAT-1', 3, 2)]
