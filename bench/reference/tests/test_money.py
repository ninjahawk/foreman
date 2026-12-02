import pytest

from kitbag.money import apply_discount, format_cents, split_evenly


def test_split_exact():
    assert split_evenly(900, 3) == [300, 300, 300]


def test_split_with_remainder():
    assert split_evenly(1000, 3) == [334, 333, 333]


def test_split_rejects_zero():
    with pytest.raises(ValueError):
        split_evenly(100, 0)


def test_discount_whole():
    assert apply_discount(1000, 25) == 750


def test_discount_rounds_half_up():
    assert apply_discount(999, 50) == 500


def test_format_basic():
    assert format_cents(1234567) == "$12,345.67"


def test_format_small_cents():
    assert format_cents(1205) == "$12.05"
