import pytest

from cat_herder.domain.workload import Workload, weighted_non_ticket_percent
from tests.helpers import new_workload


def test_ticket_capacity_left_sets_aside_the_non_ticket_percent_of_the_capacity_left() -> None:
    # GIVEN
    cut = new_workload(capacity=40, fraction_left=0.5, non_ticket_percent=25)

    # WHEN / THEN
    assert (cut.capacity_left, cut.ticket_capacity_left) == (20, 15)


def test_capacities_are_none_without_the_sprints_dates() -> None:
    # GIVEN
    cut = new_workload(capacity=None, fraction_left=None, non_ticket_percent=25)

    # WHEN / THEN
    assert (cut.capacity_left, cut.ticket_capacity_left, cut.wont_fit_by) == (None, None, None)
    assert not cut.wont_fit(0)


def test_of_everyone_adds_up_the_capacities_and_weights_the_percents_by_them() -> None:
    # GIVEN
    people = [
        new_workload(capacity=30, non_ticket_percent=20),
        new_workload(capacity=10, non_ticket_percent=60)
    ]

    # WHEN
    cut = Workload.of_everyone(people, project=None, fraction_left=1, hours_done=None, committed_work_left=0)

    # THEN
    assert (cut.capacity, cut.non_ticket_percent, cut.ticket_capacity_left) == (40, 30, 28)


def test_of_everyone_keeps_a_percent_they_share() -> None:
    # GIVEN no one with capacity in the project
    people = [new_workload(capacity=0, non_ticket_percent=20)]

    # WHEN
    cut = Workload.of_everyone(
        people, project='sat', fraction_left=1, non_ticket_percent=20, hours_done=None, committed_work_left=0
    )

    # THEN
    assert (cut.capacity, cut.non_ticket_percent) == (0, 20)


def test_weighted_non_ticket_percent_is_none_without_capacity() -> None:
    # GIVEN
    workloads = [new_workload(capacity=0, non_ticket_percent=20)]

    # WHEN / THEN
    assert weighted_non_ticket_percent(workloads) is None


@pytest.mark.parametrize(('committed_work_left', 'wont_fit', 'has_spare_capacity'), [
    pytest.param(13, True, False, id='over-beyond-the-margin'),
    pytest.param(12, False, False, id='over-within-the-margin'),
    pytest.param(8, False, False, id='under-within-the-margin'),
    pytest.param(7, False, True, id='under-beyond-the-margin'),
])
def test_capacity_problems_leave_out_what_is_within_the_margin(
    committed_work_left: float, wont_fit: bool, has_spare_capacity: bool
) -> None:
    # GIVEN 10 h for tickets, and a margin of 2 h
    cut = new_workload(capacity=10, non_ticket_percent=0, committed_work_left=committed_work_left)

    # WHEN / THEN
    assert (cut.wont_fit(2), cut.has_spare_capacity(2)) == (wont_fit, has_spare_capacity)


@pytest.mark.parametrize(
    ('fraction_left', 'committed_work_left', 'uncommitted_work_left', 'spare', 'spare_capacity_by'),
    [
        pytest.param(1, 9, 4, False, -3, id='not-started-over-only-with-uncommitted'),
        pytest.param(0.5, 4.5, 3, False, -2.5, id='in-progress-over-only-with-uncommitted'),
        pytest.param(1, 6, 3.5, False, 0.5, id='not-started-filled-by-uncommitted'),
        pytest.param(1, 6, 1, True, 3, id='not-started-spare-after-uncommitted'),
        pytest.param(0.5, 3, 1.5, False, 0.5, id='in-progress-filled-by-uncommitted'),
        pytest.param(0.5, 3, 0.5, True, 1.5, id='in-progress-spare-after-uncommitted'),
    ],
)
def test_uncommitted_work_never_makes_work_not_fit_but_fills_spare_capacity(
    fraction_left: float,
    committed_work_left: float,
    uncommitted_work_left: float,
    spare: bool,
    spare_capacity_by: float,
) -> None:
    # GIVEN 10 h for tickets in the whole sprint, as much of them left as the sprint has, committed work that fits
    # them, and a margin of 1 h
    cut = new_workload(
        capacity=10,
        fraction_left=fraction_left,
        non_ticket_percent=0,
        committed_work_left=committed_work_left,
        uncommitted_work_left=uncommitted_work_left,
    )

    # WHEN / THEN
    assert (cut.wont_fit(1), cut.has_spare_capacity(1), cut.spare_capacity_by) == (False, spare, spare_capacity_by)
