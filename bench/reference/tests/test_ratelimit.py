from kitbag.ratelimit import TokenBucket


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def test_starts_full_and_spends():
    clock = Clock()
    bucket = TokenBucket(5, 1, clock)
    assert bucket.allow(2) and bucket.tokens == 3


def test_refill_is_capped():
    clock = Clock()
    bucket = TokenBucket(5, 1, clock)
    clock.now = 100
    assert bucket.tokens == 5


def test_can_spend_exact_balance():
    bucket = TokenBucket(3, 1, Clock())
    assert bucket.allow(3)


def test_denies_when_short():
    bucket = TokenBucket(3, 1, Clock())
    assert bucket.allow(2) and not bucket.allow(2)


def test_wait_time():
    bucket = TokenBucket(10, 2, Clock())
    assert bucket.allow(8)
    assert bucket.wait_time(5) == 1.5
