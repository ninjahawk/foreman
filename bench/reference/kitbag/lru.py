"""A least-recently-used cache."""
from collections import OrderedDict


class LRUCache:
    """Reading or writing a key makes it the most recently used. The least recently used is evicted."""

    def __init__(self, capacity):
        if capacity <= 0:
            raise ValueError("capacity must be positive")
        self.capacity = capacity
        self._items = OrderedDict()

    def get(self, key, default=None):
        if key not in self._items:
            return default
        self._items.move_to_end(key)
        return self._items[key]

    def put(self, key, value):
        if key in self._items:
            self._items.move_to_end(key)
        self._items[key] = value
        if len(self._items) > self.capacity:
            self._items.popitem(last=False)

    def keys(self):
        """Keys from least to most recently used."""
        return list(self._items)

    def __len__(self):
        return len(self._items)
