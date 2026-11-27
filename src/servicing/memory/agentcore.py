"""AgentCore Memory, through the `bedrock-agentcore` data plane API.

Short-term memory is `CreateEvent` and `ListEvents`, which AgentCore scopes by actor id
and session id. Long-term preferences are memory records in the actor's namespace.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from servicing.memory.base import Role, Turn, check_preference
from servicing.memory.namespace import preferences_namespace

_ROLES: dict[Role, str] = {"user": "USER", "assistant": "ASSISTANT"}
_ROLES_BACK: dict[str, Role] = {value: key for key, value in _ROLES.items()}
MAX_EVENT_TEXT = 9000


class AgentCoreSessionEvents:
    def __init__(
        self,
        client: Any,
        memory_id: str,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._client = client
        self._memory_id = memory_id
        self._now = now

    def append(self, actor_id: str, session_id: str, turns: list[Turn]) -> None:
        if not turns:
            return
        self._client.create_event(
            memoryId=self._memory_id,
            actorId=actor_id,
            sessionId=session_id,
            eventTimestamp=self._now(),
            payload=[
                {
                    "conversational": {
                        "content": {"text": turn.text[:MAX_EVENT_TEXT]},
                        "role": _ROLES[turn.role],
                    }
                }
                for turn in turns
            ],
            clientToken=str(uuid.uuid4()),
        )

    def recent(self, actor_id: str, session_id: str, limit: int) -> list[Turn]:
        events: list[dict[str, Any]] = []
        kwargs: dict[str, Any] = {
            "memoryId": self._memory_id,
            "actorId": actor_id,
            "sessionId": session_id,
            "includePayloads": True,
            "maxResults": 100,
        }
        while True:
            page = self._client.list_events(**kwargs)
            events.extend(page.get("events", []))
            if not page.get("nextToken"):
                break
            kwargs["nextToken"] = page["nextToken"]
        events.sort(key=lambda event: (event["eventTimestamp"], event["eventId"]))
        turns = [
            Turn(
                _ROLES_BACK[item["conversational"]["role"]],
                item["conversational"]["content"]["text"],
            )
            for event in events
            for item in event.get("payload", [])
            if "conversational" in item and item["conversational"]["role"] in _ROLES_BACK
        ]
        return turns[-limit:] if limit > 0 else []


class AgentCorePreferenceRecords:
    """Preferences as memory records, one record per preference, newest wins."""

    def __init__(
        self,
        client: Any,
        memory_id: str,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._client = client
        self._memory_id = memory_id
        self._now = now

    def put(self, actor_id: str, key: str, value: str) -> None:
        check_preference(key, value)
        self._client.batch_create_memory_records(
            memoryId=self._memory_id,
            records=[
                {
                    "requestIdentifier": uuid.uuid4().hex,
                    "namespaces": [preferences_namespace(actor_id)],
                    "content": {"text": f"{key}={value}"},
                    "timestamp": self._now(),
                }
            ],
        )

    def all(self, actor_id: str) -> dict[str, str]:
        records: list[dict[str, Any]] = []
        kwargs: dict[str, Any] = {
            "memoryId": self._memory_id,
            "namespace": preferences_namespace(actor_id),
        }
        while True:
            page = self._client.list_memory_records(**kwargs)
            records.extend(page.get("memoryRecordSummaries", []))
            if not page.get("nextToken"):
                break
            kwargs["nextToken"] = page["nextToken"]
        preferences: dict[str, str] = {}
        for record in sorted(records, key=lambda record: record["createdAt"]):
            key, separator, value = record.get("content", {}).get("text", "").partition("=")
            if separator:
                try:
                    check_preference(key, value)
                except ValueError:
                    continue  # a record written by an extraction strategy, not by this class
                preferences[key] = value
        return preferences
