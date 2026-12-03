from datetime import datetime

from sqlalchemy import UniqueConstraint, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from cat_herder.domain.sprint import Sprint, SprintState
from cat_herder.store.base import Base


class SprintRow(Base):
    __tablename__ = 'sprints'
    __table_args__ = (UniqueConstraint('source', 'source_id'),)

    id: Mapped[int] = mapped_column(primary_key=True)
    source: Mapped[str]
    source_id: Mapped[str]
    name: Mapped[str]
    goal: Mapped[str | None]
    state: Mapped[str]
    start: Mapped[datetime | None]
    planned_end: Mapped[datetime | None]
    actual_end: Mapped[datetime | None]


class SprintSyncRow(Base):
    __tablename__ = 'sprint_syncs'

    source: Mapped[str] = mapped_column(primary_key=True)
    synced_at: Mapped[datetime]


class SprintRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def save(self, sprint: Sprint) -> SprintRow:
        """Insert or update the sprint, returning its row so a ticket row can refer to it."""
        row = self._session.scalars(
            select(SprintRow).where(SprintRow.source == sprint.source, SprintRow.source_id == sprint.id)
        ).first()
        if not row:
            row = SprintRow(source=sprint.source, source_id=sprint.id)
            self._session.add(row)
        _update_sprint_row(row, sprint)
        return row

    def find(
        self,
        source: str | None = None,
        name: str | None = None,
        sprint_id: str | None = None
    ) -> list[Sprint]:
        """The sprints matching every filter given, ordered by source, name and ID.

        Args:
            source: the slug of the only source to look in. None looks in every source.
            name: the sprint's name.
            sprint_id: the sprint's ID in its source.
        """
        query = select(SprintRow)
        if source:
            query = query.where(SprintRow.source == source)
        if name is not None:
            query = query.where(SprintRow.name == name)
        if sprint_id is not None:
            query = query.where(SprintRow.source_id == sprint_id)
        order = (SprintRow.source, SprintRow.name, SprintRow.source_id)
        return [sprint_to_domain(row) for row in self._session.scalars(query.order_by(*order))]

    def find_ended(self, source: str) -> list[Sprint]:
        """The source's ended sprints, the last to end first."""
        query = select(SprintRow).where(SprintRow.source == source, SprintRow.state == SprintState.ENDED.value)
        return [sprint_to_domain(row) for row in self._session.scalars(query.order_by(SprintRow.actual_end.desc()))]

    def find_not_ended(self, source: str) -> list[Sprint]:
        """The source's sprints that haven't ended, the one in progress first, then by start and name."""
        query = select(SprintRow).where(SprintRow.source == source, SprintRow.state != SprintState.ENDED.value)
        order = (
            SprintRow.state != SprintState.IN_PROGRESS.value,
            SprintRow.start.is_(None),
            SprintRow.start,
            SprintRow.name,
        )
        return [sprint_to_domain(row) for row in self._session.scalars(query.order_by(*order))]

    def exists(self, name: str) -> bool:
        """Whether a sprint with that name is stored, in any source."""
        return self._session.scalars(select(SprintRow.id).where(SprintRow.name == name)).first() is not None

    def get_last_sync(self, source: str) -> datetime | None:
        """When the source's sprints were last synced, or None if they never were."""
        row = self._session.get(SprintSyncRow, source)
        return row.synced_at if row else None

    def save_sync(self, source: str, synced_at: datetime) -> None:
        """Record when the source's sprints were last synced."""
        self._session.merge(SprintSyncRow(source=source, synced_at=synced_at))


def sprint_to_domain(row: SprintRow) -> Sprint:
    return Sprint(
        source=row.source,
        id=row.source_id,
        name=row.name,
        goal=row.goal,
        state=SprintState(row.state),
        start=row.start,
        planned_end=row.planned_end,
        actual_end=row.actual_end,
    )


def _update_sprint_row(row: SprintRow, sprint: Sprint) -> None:
    row.name = sprint.name
    row.goal = sprint.goal
    row.state = sprint.state.value
    row.start = sprint.start
    row.planned_end = sprint.planned_end
    row.actual_end = sprint.actual_end
