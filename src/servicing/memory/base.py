"""The memory interfaces the agent uses.

Neither interface takes a namespace or a table name from its caller. Both take an
actor id, and the agent derives the actor id from the verified token and from nothing
else (see `namespace.py`), so there is no argument a model could set to reach another
borrower's memory.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal, Protocol

Role = Literal["user", "assistant"]

# The preferences the agent keeps, and what each may hold.
PREFERENCE_KEYS: dict[str, re.Pattern[str]] = {
    "contact_channel": re.compile(r"^(email|sms|phone|mail)$"),
    "payment_day": re.compile(r"^([1-9]|1\d|2[0-8])$"),
    "language": re.compile(r"^[a-z]{2}(-[A-Z]{2})?$"),
}


class MemoryError(ValueError):
    pass


@dataclass(frozen=True)
class Turn:
    role: Role
    text: str


class SessionEvents(Protocol):
    """Short-term memory: the turns of one actor's session, in order."""

    def append(self, actor_id: str, session_id: str, turns: list[Turn]) -> None: ...

    def recent(self, actor_id: str, session_id: str, limit: int) -> list[Turn]: ...


class PreferenceRecords(Protocol):
    """Long-term memory: a small set of named preferences per actor."""

    def put(self, actor_id: str, key: str, value: str) -> None: ...

    def all(self, actor_id: str) -> dict[str, str]: ...


def check_preference(key: str, value: str) -> None:
    pattern = PREFERENCE_KEYS.get(key)
    if pattern is None:
        raise MemoryError(f"unknown preference {key!r}; known preferences are {', '.join(sorted(PREFERENCE_KEYS))}")
    if not pattern.fullmatch(value):
        raise MemoryError(f"{value!r} is not a valid value for {key}")
