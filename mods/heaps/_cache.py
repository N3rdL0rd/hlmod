"""Bounded byte cache and size policy for the resource overlay.

Pure Python (no `hlmod`), so the policy is unit-testable on its own. The
overlay computes a rewritten or overridden resource's full bytes once and
serves every access path - `getBytes`, the entry's `open`/`read` stream,
`readBytes` - from that one copy; this cache is where the copy lives."""

from collections import OrderedDict
from collections.abc import Hashable

DEFAULT_MAX_TRANSFORM_SIZE = 32 * 1024 * 1024
DEFAULT_CACHE_SIZE = 128 * 1024 * 1024


class ByteCache:
    """LRU cache bounded by total bytes. A value larger than the bound is
    never stored (the caller decides how to serve it instead)."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.size = 0
        self._items: OrderedDict[Hashable, bytes] = OrderedDict()

    def get(self, key: Hashable) -> bytes | None:
        data = self._items.get(key)
        if data is not None:
            self._items.move_to_end(key)
        return data

    def put(self, key: Hashable, data: bytes) -> None:
        if len(data) > self.limit:
            return
        previous = self._items.pop(key, None)
        if previous is not None:
            self.size -= len(previous)
        self._items[key] = data
        self.size += len(data)
        self._trim()

    def set_limit(self, limit: int) -> None:
        self.limit = limit
        self._trim()

    def clear(self) -> None:
        self._items.clear()
        self.size = 0

    def _trim(self) -> None:
        while self.size > self.limit and self._items:
            _, evicted = self._items.popitem(last=False)
            self.size -= len(evicted)

    def __len__(self) -> int:
        return len(self._items)
