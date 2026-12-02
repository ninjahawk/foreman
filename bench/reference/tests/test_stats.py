import pytest

from kitbag.stats import median, moving_average, percentile


def test_median_sorted_input():
    assert median([1, 2, 3, 4]) == 2.5


def test_median_unsorted_input():
    assert median([5, 1, 3]) == 3


def test_median_empty():
    with pytest.raises(ValueError):
        median([])


def test_percentile_middle():
    assert percentile([10, 20, 30, 40], 50) == 20


def test_percentile_low():
    assert percentile([10, 20, 30, 40], 25) == 10


def test_moving_average_window_two():
    assert moving_average([1, 2, 3, 4], 2) == [1.5, 2.5, 3.5]
