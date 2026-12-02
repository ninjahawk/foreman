from kitbag.intervals import intersect, merge_intervals, total_covered


def test_merge_overlapping():
    assert merge_intervals([(5, 8), (1, 3), (2, 4)]) == [(1, 4), (5, 8)]


def test_merge_touching():
    assert merge_intervals([(1, 3), (3, 5)]) == [(1, 5)]


def test_total_covered():
    assert total_covered([(0, 4), (10, 12)]) == 6


def test_intersect_overlap():
    assert intersect((1, 5), (3, 9)) == (3, 5)


def test_intersect_shared_endpoint():
    assert intersect((1, 3), (3, 6)) == (3, 3)


def test_intersect_disjoint():
    assert intersect((1, 2), (5, 6)) is None
