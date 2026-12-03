from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from cat_herder.domain.config import Config
from cat_herder.domain.sprint import Sprint
from cat_herder.domain.sprint_snapshot import SprintPart, SprintProblems, SprintSnapshot, SprintTicket, TicketOutcome
from cat_herder.domain.time_entry import Hours
from cat_herder.domain.workload import Workload
from cat_herder.services.sprint_planning_service import SprintPlanningService


@dataclass(frozen=True, kw_only=True)
class TicketCount:
    tickets: int = 0
    points: float = 0

    @classmethod
    def of(cls, tickets: Iterable[SprintTicket]) -> 'TicketCount':
        points = [ticket.points or 0 for ticket in tickets]
        return cls(tickets=len(points), points=sum(points))


@dataclass(frozen=True, kw_only=True)
class ByCommitment[T]:
    """A figure for the committed tickets, and for the uncommitted ones if there are any."""

    committed: T
    uncommitted: T | None


@dataclass(frozen=True, kw_only=True)
class Estimate:
    estimate: float
    reestimated_by: float

    @classmethod
    def of(cls, tickets: Iterable[SprintTicket]) -> 'Estimate':
        tickets = list(tickets)
        return cls(
            estimate=sum(ticket.estimate or 0 for ticket in tickets),
            reestimated_by=sum(ticket.reestimated_by for ticket in tickets),
        )


@dataclass(frozen=True, kw_only=True)
class SprintOutcome:
    done: TicketCount
    discarded: TicketCount | None
    """ None if the source has no discarded statuses """
    open: TicketCount

    @classmethod
    def of(cls, tickets: Iterable[SprintTicket], has_discarded: bool) -> 'SprintOutcome':
        tickets = list(tickets)

        def count(outcome: TicketOutcome) -> TicketCount:
            return TicketCount.of(ticket for ticket in tickets if ticket.outcome == outcome)

        return cls(
            done=count(TicketOutcome.DONE),
            discarded=count(TicketOutcome.DISCARDED) if has_discarded else None,
            open=count(TicketOutcome.OPEN),
        )


@dataclass(frozen=True, kw_only=True)
class OpenTicketTotals:
    """How many tickets are open, their points, the hours left on them, and the part of those hours on unassigned
    ones.
    """

    num: int
    points: float
    estimated_hours: float
    unassigned_hours: float

    @classmethod
    def of(cls, tickets: Iterable[SprintTicket]) -> 'OpenTicketTotals':
        """The totals of the open ones among the tickets."""
        open_tickets = [ticket for ticket in tickets if ticket.outcome == TicketOutcome.OPEN]
        return cls(
            num=len(open_tickets),
            points=sum(ticket.points or 0 for ticket in open_tickets),
            estimated_hours=sum(ticket.hours_left or 0 for ticket in open_tickets),
            unassigned_hours=sum(ticket.hours_left or 0 for ticket in open_tickets if not ticket.assignee),
        )


@dataclass(frozen=True, kw_only=True)
class SprintFigures:
    project: str | None
    """ Totals when project is None. """
    everyone: Workload
    people: tuple[Workload, ...]
    hours: Hours | None
    planned: ByCommitment[Estimate]
    """The uncommitted tickets' only if the part holds any."""
    outcome: ByCommitment[SprintOutcome]
    """The uncommitted tickets' only if the part holds any."""
    ticket_totals: ByCommitment[OpenTicketTotals]
    """The uncommitted tickets' only if some are open."""
    tickets: tuple[SprintTicket, ...]

    @property
    def open_tickets(self) -> tuple[SprintTicket, ...]:
        return tuple(ticket for ticket in self.tickets if ticket.outcome == TicketOutcome.OPEN)

    @property
    def done_points(self) -> float:
        """Points done in the sprint, on committed tickets and uncommitted ones."""
        uncommitted = self.outcome.uncommitted.done.points if self.outcome.uncommitted else 0
        return self.outcome.committed.done.points + uncommitted

    @property
    def ticket_speed(self) -> float | None:
        """Done points per hour on tickets. None without a time source or hours on tickets."""
        return self.done_points / self.hours.tickets if self.hours and self.hours.tickets else None

    @property
    def total_speed(self) -> float | None:
        """Done points per hour, counting hours on no ticket too. None without a time source or hours."""
        return self.done_points / self.hours.total if self.hours and self.hours.total else None


@dataclass(frozen=True, kw_only=True)
class EndedSprintReport:
    sprint: Sprint
    projects: tuple[SprintFigures, ...]
    total: SprintFigures


@dataclass(frozen=True, kw_only=True)
class PlannedSprintReport:
    sprint: Sprint
    projects: tuple[SprintFigures, ...]
    total: SprintFigures
    problems: SprintProblems


@dataclass(frozen=True, kw_only=True)
class OngoingSprintReport:
    sprint: Sprint
    now: datetime
    time_left: timedelta
    projects: tuple[SprintFigures, ...]
    total: SprintFigures
    problems: SprintProblems


class SprintReportsService:
    def __init__(self, config: Config, session: Session) -> None:
        self._config = config
        self._planning_service = SprintPlanningService(config, session)

    def ended_sprint_report(self, sprint: Sprint) -> EndedSprintReport:
        snapshot = self._planning_service.snapshot(sprint)
        return EndedSprintReport(sprint=sprint, projects=self._projects(snapshot), total=self._total(snapshot))

    def planned_sprint_report(self, sprint: Sprint) -> PlannedSprintReport:
        snapshot = self._planning_service.snapshot(sprint)
        return PlannedSprintReport(
            sprint=sprint,
            projects=self._projects(snapshot),
            total=self._total(snapshot),
            problems=snapshot.problems(self._config.capacity_margin_hours),
        )

    def ongoing_sprint_report(self, sprint: Sprint) -> OngoingSprintReport:
        snapshot = self._planning_service.snapshot(sprint)
        assert snapshot.time_left is not None
        return OngoingSprintReport(
            sprint=sprint,
            now=snapshot.as_of,
            time_left=snapshot.time_left,
            projects=self._projects(snapshot),
            total=self._total(snapshot),
            problems=snapshot.problems(self._config.capacity_margin_hours),
        )

    def _projects(self, snapshot: SprintSnapshot) -> tuple[SprintFigures, ...]:
        return tuple(self._figures(snapshot.sprint, project) for project in snapshot.projects)

    def _total(self, snapshot: SprintSnapshot) -> SprintFigures:
        return self._figures(snapshot.sprint, snapshot.total)

    def _figures(self, sprint: Sprint, part: SprintPart) -> SprintFigures:
        has_discarded = bool(self._config.ticket_source(sprint.source).discarded_statuses)
        committed = [ticket for ticket in part.tickets if not ticket.uncommitted]
        uncommitted = [ticket for ticket in part.tickets if ticket.uncommitted]
        open_uncommitted = OpenTicketTotals.of(uncommitted)
        return SprintFigures(
            project=part.project,
            everyone=part.everyone,
            people=part.people,
            hours=part.hours,
            planned=ByCommitment(
                committed=Estimate.of(committed), uncommitted=Estimate.of(uncommitted) if uncommitted else None
            ),
            outcome=ByCommitment(
                committed=SprintOutcome.of(committed, has_discarded),
                uncommitted=SprintOutcome.of(uncommitted, has_discarded) if uncommitted else None,
            ),
            ticket_totals=ByCommitment(
                committed=OpenTicketTotals.of(committed), uncommitted=open_uncommitted if open_uncommitted.num else None
            ),
            tickets=part.tickets,
        )
