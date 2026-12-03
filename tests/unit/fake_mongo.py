"""mongomock database whose operations are atomic, like MongoDB's per-document operations.

mongomock is not thread-safe: two threads updating the same document can corrupt its
internal state (seen as "invalid literal for int(): 'status'" in a positional `$` update).
MongoDB makes every single-document operation atomic, which is the guarantee the storage
helpers rely on. This wrapper takes one lock per operation, so concurrency tests still
interleave threads *between* operations (the races the helpers must survive) but never
inside one, which real MongoDB never does either.
"""

from __future__ import annotations

import threading
from typing import Any

import mongomock

_LOCK = threading.RLock()


class _Cursor:
    def __init__(self, cursor: Any) -> None:
        self._cursor = cursor

    def __getattr__(self, name: str) -> Any:
        attr = getattr(self._cursor, name)
        if not callable(attr):
            return attr

        def call(*args: Any, **kwargs: Any) -> Any:
            with _LOCK:
                result = attr(*args, **kwargs)
            return _Cursor(result) if isinstance(result, mongomock.collection.Cursor) else result

        return call

    def __iter__(self):
        with _LOCK:
            items = list(self._cursor)
        return iter(items)


class _Collection:
    def __init__(self, collection: Any) -> None:
        self._collection = collection

    def __getattr__(self, name: str) -> Any:
        attr = getattr(self._collection, name)
        if not callable(attr):
            return attr

        def call(*args: Any, **kwargs: Any) -> Any:
            with _LOCK:
                result = attr(*args, **kwargs)
            return _Cursor(result) if isinstance(result, mongomock.collection.Cursor) else result

        return call


class AtomicDatabase:
    def __init__(self) -> None:
        self._db = mongomock.MongoClient(tz_aware=True)["sentinel"]

    def __getitem__(self, name: str) -> _Collection:
        return _Collection(self._db[name])

    def __getattr__(self, name: str) -> Any:
        return getattr(self._db, name)
