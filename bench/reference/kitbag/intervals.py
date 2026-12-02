"""Closed integer intervals, written as (start, end) with start <= end."""


def merge_intervals(intervals):
    """Merge overlapping or touching intervals. Returns a sorted list of tuples."""
    out = []
    for a, b in sorted(intervals):
        if a > b:
            raise ValueError(f"bad interval: ({a}, {b})")
        if out and a <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


def total_covered(intervals):
    """Total length covered by the intervals, counting overlaps once."""
    return sum(b - a for a, b in merge_intervals(intervals))


def intersect(x, y):
    """Intersection of two intervals, or None if they do not meet. A shared end point counts."""
    lo, hi = max(x[0], y[0]), min(x[1], y[1])
    return (lo, hi) if lo <= hi else None
