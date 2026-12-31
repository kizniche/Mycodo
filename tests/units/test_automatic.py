"""Lengths of time and amounts of data as people say them."""

import pytest

from mycodo.units.automatic import MEGABYTE, SECOND, automatic, round_number, said, written, written_of


@pytest.mark.parametrize(
    ("seconds", "text"),
    [
        (0, "0 s"),
        (0.0000125, "12.5 µs"),
        (0.0015, "1.5 ms"),
        (0.9999999, "1 s"),
        (12.34, "12.34 s"),
        (59.99, "59.99 s"),
        (59.999, "1 min"),
        (90, "1 min 30 s"),
        (3599.7, "1 h"),
        (3661, "1 h 1 min"),
        (86399, "1 d"),
        (92159.35, "1 d 1 h 36 min"),
        (86400 + 60, "1 d 1 min"),
        (12 * 86400 + 3 * 3600 + 1500, "12 d 3 h"),
        (1234.4 * 86400, "1,234 d"),
        (-5400, "-1 h 30 min"),
    ],
)
def test_lengths_of_time(seconds, text):
    assert said(seconds, SECOND) == text


@pytest.mark.parametrize(
    ("megabytes", "text"),
    [(0, "0 MB"), (0.25, "250 kB"), (102.4, "102.4 MB"), (999.9999, "1 GB"), (4342, "4.34 GB"), (2.5e6, "2.5 TB")],
)
def test_amounts_of_data(megabytes, text):
    assert said(megabytes, MEGABYTE) == text


def test_a_value_and_its_unit_are_apart_and_can_have_so_many_decimals():
    assert written(4342, MEGABYTE) == ("4.34", "GB") and written(4342, MEGABYTE, 1) == ("4.3", "GB")
    assert written(20, SECOND) == ("20.00", "s") and written(20, SECOND, 0) == ("20", "s")
    # Several units have no decimals
    assert written(5400, SECOND, 2) == ("1 h 30 min", "")


def test_a_part_is_in_the_unit_of_the_whole():
    assert written_of(853.9, 3974.8, MEGABYTE) == ("0.854", "of 3.97 GB")
    assert written_of(24453, 28795, MEGABYTE, 0) == ("24", "of 28.8 GB")
    assert written_of(1800, 86400, SECOND) == ("30 min", "of 1 d")


def test_a_unit_that_was_chosen_is_kept():
    assert automatic("second", None) == "second" and automatic("megabyte", "") == "megabyte"
    assert automatic("second", "hour") == "" == automatic("second", "second") == automatic("celsius", None)


def test_the_end_of_a_scale_has_no_needless_noughts():
    assert [round_number(one) for one in (200, 1250, 3.5, 0.04, 0)] == ["200", "1,250", "3.5", "0.04", "0"]
