"""A token bucket with an injected clock (a callable returning seconds)."""


class TokenBucket:
    def __init__(self, capacity, refill_per_sec, clock):
        self.capacity = capacity
        self.rate = refill_per_sec
        self._clock = clock
        self._tokens = float(capacity)
        self._last = clock()

    def _refill(self):
        now = self._clock()
        self._tokens = min(self.capacity, self._tokens + (now - self._last) * self.rate)
        self._last = now

    @property
    def tokens(self):
        self._refill()
        return self._tokens

    def allow(self, cost=1):
        """Spend `cost` tokens if that many are available. Spending the last tokens is allowed."""
        self._refill()
        if cost <= self._tokens:
            self._tokens -= cost
            return True
        return False

    def wait_time(self, cost=1):
        """Seconds until `cost` tokens are available; 0 if they are available now."""
        if cost > self.capacity:
            raise ValueError("cost exceeds capacity")
        self._refill()
        return max(0.0, (cost - self._tokens) / self.rate)
