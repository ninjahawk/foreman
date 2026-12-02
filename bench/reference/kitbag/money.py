"""Money in integer cents."""


def split_evenly(total_cents, n):
    """Split into n integer parts that sum to the total. Earlier parts get the leftover cents."""
    if n <= 0:
        raise ValueError("n must be positive")
    base, extra = divmod(total_cents, n)
    return [base + (1 if i < extra else 0) for i in range(n)]


def apply_discount(cents, percent):
    """Price after a percentage discount, rounded half up to a whole cent."""
    if not 0 <= percent <= 100:
        raise ValueError("percent must be between 0 and 100")
    return (cents * (100 - percent) * 2 + 100) // 200


def format_cents(cents):
    """1234567 -> '$12,345.67'; negative amounts get a leading minus."""
    sign = "-" if cents < 0 else ""
    dollars, rest = divmod(abs(cents), 100)
    return f"{sign}${dollars:,}.{rest:02d}"
