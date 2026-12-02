"""Descriptive statistics on lists of numbers."""
import math


def median(xs):
    if not xs:
        raise ValueError("median of empty data")
    s = sorted(xs)
    n = len(s)
    mid = n // 2
    return s[mid] if n % 2 else (s[mid - 1] + s[mid]) / 2


def percentile(xs, p):
    """Nearest-rank percentile: the smallest value with at least p percent of the data at or below it."""
    if not xs:
        raise ValueError("percentile of empty data")
    if not 0 <= p <= 100:
        raise ValueError("p must be between 0 and 100")
    s = sorted(xs)
    rank = max(1, math.ceil(p / 100 * len(s)))
    return s[rank - 1]


def moving_average(xs, window):
    """Averages of every full window; len(xs) - window + 1 values."""
    if window <= 0:
        raise ValueError("window must be positive")
    return [sum(xs[i:i + window]) / window for i in range(len(xs) - window + 1)]
