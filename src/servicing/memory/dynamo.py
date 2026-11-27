"""Long-term preference records in a DynamoDB table, keyed by the actor's namespace.

Used where AgentCore Memory's record API is not available. Same interface, same
namespace string, same validation.

    pk namespace ("/borrowers/<actor id>/preferences"), sk record_key
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from servicing.memory.base import check_preference
from servicing.memory.namespace import preferences_namespace


class DynamoPreferenceRecords:
    def __init__(self, table: Any, now: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self._table = table
        self._now = now

    def put(self, actor_id: str, key: str, value: str) -> None:
        check_preference(key, value)
        self._table.put_item(
            Item={
                "namespace": preferences_namespace(actor_id),
                "record_key": key,
                "value": value,
                "updated_at": self._now().isoformat(timespec="seconds"),
            }
        )

    def all(self, actor_id: str) -> dict[str, str]:
        page = self._table.query(
            KeyConditionExpression="#ns = :ns",
            ExpressionAttributeNames={"#ns": "namespace"},
            ExpressionAttributeValues={":ns": preferences_namespace(actor_id)},
            ConsistentRead=True,
        )
        return {str(item["record_key"]): str(item["value"]) for item in page.get("Items", [])}
