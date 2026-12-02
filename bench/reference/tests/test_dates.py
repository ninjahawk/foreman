from kitbag.dates import add_months, days_in_month, is_leap


def test_leap_every_fourth():
    assert is_leap(2024) and not is_leap(2023)


def test_leap_century():
    assert not is_leap(1900)


def test_leap_four_hundred():
    assert is_leap(2000)


def test_days_in_month_long_and_short():
    assert days_in_month(2023, 1) == 31 and days_in_month(2023, 4) == 30


def test_days_in_november():
    assert days_in_month(2023, 11) == 30


def test_add_months_simple():
    assert add_months(2023, 1, 15, 2) == (2023, 3, 15)


def test_add_months_over_year_end():
    assert add_months(2023, 12, 5, 2) == (2024, 2, 5)


def test_add_months_clamps_day():
    assert add_months(2023, 1, 31, 3) == (2023, 4, 30)
