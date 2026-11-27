from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import boto3
import pytest
from botocore.stub import ANY, Stubber

from servicing.identity import Principal
from servicing.memory import MemoryError, Turn, actor_id_for, preferences_namespace
from servicing.memory.agentcore import AgentCorePreferenceRecords, AgentCoreSessionEvents
from servicing.memory.base import check_preference
from servicing.memory.dynamo import DynamoPreferenceRecords

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
MEMORY_ID = "memory_under_test-a1b2c3d4e5"


def principal(role: str, borrower_id: str | None, subject: str = "sub-1") -> Principal:
    return Principal(subject=subject, role=role, borrower_id=borrower_id, claims={})


# --- namespacing --------------------------------------------------------------------


def test_actor_id_comes_from_the_token_only() -> None:
    assert actor_id_for(principal("borrower", "B-1001")) == "B-1001"
    assert actor_id_for(principal("servicing_rep", None, "9f3c-11")) == "staff-9f3c-11"
    # A staff member is never placed in a borrower's namespace, whatever their claims say.
    assert actor_id_for(principal("hardship_specialist", "B-1001", "9f3c-12")) == "staff-9f3c-12"


@pytest.mark.parametrize("borrower_id", ["B-1001/../B-2002", "../x", "B 1001", "", "a" * 200, "/borrowers/B-2002"])
def test_actor_ids_that_could_escape_a_namespace_are_refused(borrower_id: str) -> None:
    with pytest.raises(MemoryError):
        actor_id_for(principal("borrower", borrower_id))
    with pytest.raises(MemoryError):
        preferences_namespace(borrower_id)


def test_namespaces_do_not_overlap() -> None:
    assert preferences_namespace("B-1001") == "/borrowers/B-1001/preferences"
    assert preferences_namespace("B-1001") != preferences_namespace("B-10010")
    assert not preferences_namespace("B-10010").startswith(preferences_namespace("B-1001"))


@pytest.mark.parametrize(
    ("key", "value", "valid"),
    [
        ("contact_channel", "sms", True),
        ("contact_channel", "carrier pigeon", False),
        ("payment_day", "15", True),
        ("payment_day", "31", False),
        ("payment_day", "0", False),
        ("language", "es-US", True),
        ("language", "<script>", False),
        ("ssn", "078-05-1120", False),
    ],
)
def test_only_known_preferences_with_valid_values(key: str, value: str, valid: bool) -> None:
    if valid:
        check_preference(key, value)
    else:
        with pytest.raises(MemoryError):
            check_preference(key, value)


# --- DynamoDB records ---------------------------------------------------------------


class FakeTable:
    def __init__(self) -> None:
        self.items: dict[tuple[str, str], dict[str, Any]] = {}

    def put_item(self, Item: dict[str, Any]) -> None:
        self.items[(Item["namespace"], Item["record_key"])] = Item

    def query(self, ExpressionAttributeValues: dict[str, Any], **_: Any) -> dict[str, Any]:
        namespace = ExpressionAttributeValues[":ns"]
        return {"Items": [item for (ns, _key), item in self.items.items() if ns == namespace]}


def test_dynamo_records_are_scoped_by_namespace() -> None:
    table = FakeTable()
    records = DynamoPreferenceRecords(table, now=lambda: NOW)
    records.put("B-1001", "contact_channel", "sms")
    records.put("B-1001", "contact_channel", "email")
    records.put("B-2002", "payment_day", "15")
    assert records.all("B-1001") == {"contact_channel": "email"}
    assert records.all("B-2002") == {"payment_day": "15"}
    assert records.all("B-3003") == {}
    assert {namespace for namespace, _ in table.items} == {
        "/borrowers/B-1001/preferences",
        "/borrowers/B-2002/preferences",
    }
    with pytest.raises(MemoryError):
        records.put("B-1001", "payment_day", "40")


# --- AgentCore Memory, against the service's API model -----------------------------


@pytest.fixture
def agentcore() -> Any:
    return boto3.client("bedrock-agentcore", region_name="us-east-1", aws_access_key_id="x", aws_secret_access_key="x")


def event(event_id: str, at: datetime, *items: tuple[str, str]) -> dict[str, Any]:
    return {
        "memoryId": MEMORY_ID,
        "actorId": "B-1001",
        "sessionId": "session-0001",
        "eventId": event_id,
        "eventTimestamp": at,
        "payload": [{"conversational": {"content": {"text": text}, "role": role}} for role, text in items],
        "branch": {"name": "main"},
    }


def test_session_events_are_written_with_actor_and_session(agentcore: Any) -> None:
    stubber = Stubber(agentcore)
    stubber.add_response(
        "create_event",
        {"event": event("0001#a", NOW, ("USER", "hello"), ("ASSISTANT", "hi"))},
        {
            "memoryId": MEMORY_ID,
            "actorId": "B-1001",
            "sessionId": "session-0001",
            "eventTimestamp": NOW,
            "payload": [
                {"conversational": {"content": {"text": "hello"}, "role": "USER"}},
                {"conversational": {"content": {"text": "hi"}, "role": "ASSISTANT"}},
            ],
            "clientToken": ANY,
        },
    )
    with stubber:
        events = AgentCoreSessionEvents(agentcore, MEMORY_ID, now=lambda: NOW)
        events.append("B-1001", "session-0001", [Turn("user", "hello"), Turn("assistant", "hi")])
        events.append("B-1001", "session-0001", [])  # nothing to write, no call
        stubber.assert_no_pending_responses()


def test_recent_turns_are_ordered_and_limited(agentcore: Any) -> None:
    later = NOW.replace(minute=5)
    expected = {
        "memoryId": MEMORY_ID,
        "actorId": "B-1001",
        "sessionId": "session-0001",
        "includePayloads": True,
        "maxResults": 100,
    }
    stubber = Stubber(agentcore)
    stubber.add_response(
        "list_events",
        {"events": [event("0002#b", later, ("USER", "second"), ("ASSISTANT", "two"))], "nextToken": "t"},
        expected,
    )
    stubber.add_response(
        "list_events",
        {"events": [event("0001#a", NOW, ("USER", "first"), ("ASSISTANT", "one"))]},
        {**expected, "nextToken": "t"},
    )
    with stubber:
        turns = AgentCoreSessionEvents(agentcore, MEMORY_ID).recent("B-1001", "session-0001", limit=3)
    assert turns == [Turn("assistant", "one"), Turn("user", "second"), Turn("assistant", "two")]


def test_preference_records_use_the_actors_namespace(agentcore: Any) -> None:
    stubber = Stubber(agentcore)
    stubber.add_response(
        "batch_create_memory_records",
        {"successfulRecords": [{"memoryRecordId": "mem-" + "r" * 40, "status": "SUCCEEDED"}], "failedRecords": []},
        {
            "memoryId": MEMORY_ID,
            "records": [
                {
                    "requestIdentifier": ANY,
                    "namespaces": ["/borrowers/B-1001/preferences"],
                    "content": {"text": "contact_channel=sms"},
                    "timestamp": NOW,
                }
            ],
        },
    )
    summary = {"memoryStrategyId": "strategy-0000001", "namespaces": ["/borrowers/B-1001/preferences"]}
    stubber.add_response(
        "list_memory_records",
        {
            "memoryRecordSummaries": [
                {
                    **summary,
                    "memoryRecordId": "mem-" + "a" * 40,
                    "content": {"text": "contact_channel=sms"},
                    "createdAt": NOW,
                },
                {
                    **summary,
                    "memoryRecordId": "mem-" + "b" * 40,
                    "content": {"text": "contact_channel=email"},
                    "createdAt": NOW.replace(minute=9),
                },
                {
                    **summary,
                    "memoryRecordId": "mem-" + "c" * 40,
                    "content": {"text": "The user likes hiking."},
                    "createdAt": NOW,
                },
            ]
        },
        {"memoryId": MEMORY_ID, "namespace": "/borrowers/B-1001/preferences"},
    )
    with stubber:
        records = AgentCorePreferenceRecords(agentcore, MEMORY_ID, now=lambda: NOW)
        records.put("B-1001", "contact_channel", "sms")
        assert records.all("B-1001") == {"contact_channel": "email"}
