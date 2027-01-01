"""Whether something is so: limits with a distance to come back, several together, and one that lasts."""

import pytest

from mycodo.control.conditions import ABOVE, BELOW, BETWEEN, OUTSIDE, Condition, beyond, together


@pytest.mark.parametrize(
    ("how", "limits", "begins", "goes_on", "over"),
    [
        (ABOVE, (30,), 30.1, 28.1, 28),
        (BELOW, (5,), 4.9, 6.9, 7),
        (BETWEEN, (10, 20), 10, 21.9, 22.1),
        (BETWEEN, (10, 20), 20, 8.1, 7.9),
        (OUTSIDE, (10, 20), 9.9, 11.9, 12),
        (OUTSIDE, (10, 20), 20.1, 18.1, 18),
    ],
)
def test_it_begins_at_the_limit_and_is_over_once_its_back_far_enough(how, limits, begins, goes_on, over):
    assert beyond(how, begins, limits, back=2)
    # The same value begins nothing, and doesn't end it either
    assert not beyond(how, goes_on, limits, back=2)
    assert beyond(how, goes_on, limits, back=2, was=True)
    assert not beyond(how, over, limits, back=2, was=True)


def test_at_the_limit_it_isnt_beyond_it():
    assert not beyond(ABOVE, 30, (30,)) and not beyond(ABOVE, 30, (30,), was=True)
    assert not beyond(BELOW, 5, (5,)) and not beyond(BELOW, 5, (5,), was=True)


@pytest.mark.parametrize(
    ("answers", "every", "any_"),
    [
        ([True, True], True, True),
        ([True, False], False, True),
        ([False, False], False, False),
        # What isn't known only matters where it decides
        ([None, False], False, None),
        ([None, True], None, True),
        ([None], None, None),
    ],
)
def test_several_together(answers, every, any_):
    assert together(answers, True) is every
    assert together(answers, False) is any_


def test_it_counts_once_it_has_been_so_for_long_enough():
    one = Condition(for_at_least=10)
    one.look(False, 0, 30)
    one.look(True, 5, 30)
    assert one.answer is False and one.counts_at == 15
    # A break begins it anew
    one.look(False, 14, 30)
    one.look(True, 15, 30)
    one.look(True, 24, 30)
    assert one.answer is False
    one.look(True, 25, 30)
    assert one.answer is True and one.counts_at is None


def test_that_it_isnt_so_for_long_enough_isnt_known_at_first():
    """So a pump stays off: whether the tank is empty for good is seen only then."""
    one = Condition(for_at_least=10)
    one.look(True, 0, 30)
    assert one.answer is None and one.known
    one.look(True, 10, 30)
    assert one.answer is True


def test_a_short_gap_doesnt_begin_it_anew_and_a_long_one_does():
    one = Condition(for_at_least=10)
    one.look(True, 0, 30)
    one.look(True, 10, 30)
    one.look(None, 20, 30)
    assert one.answer is None and not one.known
    one.look(True, 49, 30)
    assert one.answer is True
    one.look(None, 50, 30)
    one.look(None, 70, 30)
    one.look(True, 80, 30)
    assert one.answer is None and one.counts_at == 90
