"""One bounded cache for the module-level caches.

`records_api`, `functions_api` and `store_health` each kept a plain dict of
`key -> (expires_at, value)` and checked the expiry on read, so nothing ever
removed an entry. Two of them are keyed by request content (the request body,
a pagination cursor), so every distinct request added an entry for the life of
the process. This is the same mapping with a size: least recently used entries
go first, and an insert also sweeps whatever has already expired.

It is a drop-in for those dicts on purpose (`get`, `[]`, `[]=`, `clear`,
`len`), so the call sites keep reading the expiry themselves exactly as before.
"""

import time
from collections import OrderedDict
from collections.abc import Callable


class BoundedTTLCache[K, V]:
    """`key -> (expires_at, value)`, at most `maxsize` entries.

    `expires_at` is on `clock`'s scale (`time.monotonic` by default), as the
    callers already write it. `clock=None` turns the sweep off and leaves only
    the size bound, for a caller whose expiry is on a clock of its own."""

    def __init__(self, maxsize: int, *, clock: Callable[[], float] | None = time.monotonic) -> None:
        if maxsize < 1:
            raise ValueError("maxsize must be at least 1")
        self._maxsize = maxsize
        self._clock = clock
        self._data: OrderedDict[K, tuple[float, V]] = OrderedDict()

    def get(self, key: K) -> tuple[float, V] | None:
        entry = self._data.get(key)
        if entry is not None:
            self._data.move_to_end(key)
        return entry

    def __getitem__(self, key: K) -> tuple[float, V]:
        entry = self.get(key)
        if entry is None:
            raise KeyError(key)
        return entry

    def __setitem__(self, key: K, entry: tuple[float, V]) -> None:
        if self._clock is not None:
            now = self._clock()
            for stale in [k for k, (expires_at, _) in self._data.items() if expires_at <= now]:
                del self._data[stale]
        self._data[key] = entry
        self._data.move_to_end(key)
        while len(self._data) > self._maxsize:
            self._data.popitem(last=False)

    def __len__(self) -> int:
        return len(self._data)

    def __contains__(self, key: object) -> bool:
        return key in self._data

    def clear(self) -> None:
        self._data.clear()
