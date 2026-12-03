from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum


class SprintState(StrEnum):
    NOT_STARTED = 'not started'
    IN_PROGRESS = 'in progress'
    ENDED = 'ended'


@dataclass(frozen=True, kw_only=True)
class Sprint:
    """Identified by source and ID."""

    source: str
    id: str
    name: str
    state: SprintState
    goal: str | None = None
    start: datetime | None = None
    planned_end: datetime | None = None
    actual_end: datetime | None = None

    @property
    def duration(self) -> timedelta | None:
        """From its start to its end (actual or planned). None without a start or an end."""
        end = self.actual_end or self.planned_end
        return end - self.start if self.start and end else None

    def covers(self, moment: datetime) -> bool:
        """Whether the moment is between its start and actual end, both included.

        A sprint that hasn't ended runs from its start, and one that hasn't started covers nothing.
        """
        if not self.start or moment < self.start:
            return False
        return not self.actual_end or moment <= self.actual_end

    def time_left(self, moment: datetime) -> timedelta | None:
        """The time left to work in it at that moment.

        All of it before it starts, up to its planned end while in progress, never below 0, and none once it has ended.
        None without its dates.
        """
        if not self.duration:
            return None
        match self.state:
            case SprintState.NOT_STARTED:
                return self.duration
            case SprintState.IN_PROGRESS:
                assert self.planned_end
                return max(self.planned_end - moment, timedelta())
            case SprintState.ENDED:
                return timedelta()
