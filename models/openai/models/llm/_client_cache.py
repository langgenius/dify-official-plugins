from __future__ import annotations

import os
from collections import OrderedDict
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from threading import Lock

from openai import OpenAI


@dataclass
class _Entry:
    client: OpenAI
    users: int = 0
    retained: bool = True


class ClientCache:
    def __init__(self, capacity: int = 64) -> None:
        self._capacity = capacity
        self._entries: OrderedDict[tuple, _Entry] = OrderedDict()
        self._lock = Lock()

    @contextmanager
    def acquire(self, factory: Callable[..., OpenAI], kwargs: dict) -> Iterator[OpenAI]:
        # Resolve SDK environment defaults before choosing the credential boundary.
        kwargs = dict(kwargs)
        for name, variable in (
            ("base_url", "OPENAI_BASE_URL"),
            ("organization", "OPENAI_ORG_ID"),
            ("project", "OPENAI_PROJECT_ID"),
        ):
            if name not in kwargs and (value := os.getenv(variable)):
                kwargs[name] = value
        key = tuple(sorted(kwargs.items()))
        retired = None
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                entry = _Entry(factory(**kwargs))
                self._entries[key] = entry
            self._entries.move_to_end(key)
            entry.users += 1
            if len(self._entries) > self._capacity:
                _, retired = self._entries.popitem(last=False)
                retired.retained = False
                if retired.users:
                    retired = None
        try:
            if retired is not None:
                retired.client.close()
            yield entry.client
        finally:
            with self._lock:
                entry.users -= 1
                close = not entry.retained and entry.users == 0
            if close:
                entry.client.close()
