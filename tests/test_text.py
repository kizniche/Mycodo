"""Text that can be sent and shown."""

import pytest

from mycodo.text import lasts


@pytest.mark.parametrize(
    ("seconds", "said"),
    [
        (0, "0 s"),
        (90.5, "1 min 30.5 s"),
        (90061, "1 day 1 h 1 min"),
        # A negative length is said with its sign, not as days and hours that add back up
        (-1, "-1 s"),
        (-90, "-1 min 30 s"),
        # Seconds that would be read as 60 are carried into the next minute
        (59.999, "1 min"),
        (3599.999, "1 h"),
        (86399.999, "1 day"),
    ],
)
def test_a_length_of_time_in_words(seconds, said):
    assert lasts(seconds) == said
