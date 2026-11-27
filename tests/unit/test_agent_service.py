"""One invocation through `AgentService`, with the real event loop and stand-in neighbours.

The token verifier, the guardrail, the scripted model, the audit hook and the Strands
loop are the real ones. The gateway is replaced by two local tools that answer the way
the gateway does, and memory and the audit log are in-memory.
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from strands import tool
from strands.models import Model

from servicing.agent.audit import classify
from servicing.agent.scripted import ScriptedModel
from servicing.agent.service import AgentService, scripted_model_factory
from servicing.config import AgentSettings, IdentitySettings, TraceSettings
from servicing.guardrails import GuardrailDefinition
from servicing.guardrails.local import LocalGuardrail
from servicing.identity import JwtVerifier
from tests.unit.fakes import AUDIENCE, DISCOVERY_URL, InMemoryEvents, InMemoryRecords, ListAuditLog, TokenFactory

SESSION = "session-under-test-0001"
GET_OWN = {"call": "get_loan", "args": {"borrower_id": "B-1001", "loan_id": "L-1001"}}
GET_OTHER = {"call": "get_loan", "args": {"borrower_id": "B-2002", "loan_id": "L-2001"}}


def settings(**changes: Any) -> AgentSettings:
    base: dict[str, Any] = {
        "environment": "local",
        "model": "scripted",
        "bedrock_model_id": "",
        "gateway_url": "http://gateway.invalid/mcp",
        "identity": IdentitySettings(DISCOVERY_URL, [AUDIENCE]),
        "guardrail_backend": "local",
        "guardrail_definition": Path("guardrail/guardrail.json"),
        "guardrail_id": "",
        "guardrail_version": "",
        "memory_id": "memory-under-test",
        "memory_records_backend": "dynamodb",
        "memory_records_table": "records",
        "audit_table": "audit",
        "trace": TraceSettings("none", None),
        "max_turns": 4,
        "max_total_tokens": 50_000,
        "time_budget_seconds": 20.0,
        "history_turns": 6,
    }
    base.update(changes)
    return AgentSettings(**base)


class Harness:
    def __init__(self, issuer: TokenFactory, definition: GuardrailDefinition, **changes: Any) -> None:
        self.issuer = issuer
        self.events = InMemoryEvents()
        self.records = InMemoryRecords()
        self.audit = ListAuditLog()
        self.gateway_tokens: list[str] = []
        self.gateway_calls: list[dict[str, Any]] = []
        self.model_saw: list[str] = []
        self.gateway_down = False
        self.tool_delay = 0.0
        self.service = AgentService(
            settings=settings(**changes),
            verifier=JwtVerifier(DISCOVERY_URL, [AUDIENCE], fetch=issuer.fetch),
            guardrail=LocalGuardrail(definition),
            events=self.events,
            records=self.records,
            audit=self.audit,
            tool_source=self._tool_source,
            model_factory=self._model_factory,
        )

    def _model_factory(self, script: Any) -> Model:
        harness = self
        model = scripted_model_factory(script)
        assert isinstance(model, ScriptedModel)
        original = model.stream

        async def recording_stream(messages: Any, *args: Any, **kwargs: Any) -> Any:
            harness.model_saw.append(
                json.dumps(messages) + str(kwargs.get("system_prompt") or (args[1] if len(args) > 1 else ""))
            )
            async for event in original(messages, *args, **kwargs):
                yield event

        model.stream = recording_stream  # type: ignore[method-assign]
        return model

    @contextmanager
    def _tool_source(self, token: str) -> Iterator[list[Any]]:
        if self.gateway_down:
            raise ConnectionError("gateway unreachable")
        self.gateway_tokens.append(token)
        harness = self

        @tool(name="LoanRead___get_loan")
        def get_loan(borrower_id: str, loan_id: str) -> dict[str, Any]:
            """Get a loan."""
            harness.gateway_calls.append({"borrower_id": borrower_id, "loan_id": loan_id})
            time.sleep(harness.tool_delay)
            if borrower_id != "B-1001":
                denied = {"error": {"code": "policy_denied", "message": "Tool call not allowed by policy."}}
                return {"status": "error", "content": [{"text": json.dumps(denied)}]}
            return {
                "status": "success",
                "content": [{"text": json.dumps({"loan_id": loan_id, "principal_cents": 1_245_000})}],
            }

        yield [get_loan]

    def invoke(
        self, prompt: str, script: Any = None, *, token: str | None = "ana", session: str | None = SESSION
    ) -> Any:
        tokens = {
            "ana": self.issuer.token(subject="sub-ana"),
            "ben": self.issuer.token(borrower_id="B-2002", subject="sub-ben"),
        }
        authorization = f"Bearer {tokens.get(token, token)}" if token else None
        payload: dict[str, Any] = {"prompt": prompt}
        if script is not None:
            payload["script"] = script
        return self.service.invoke(payload, authorization, session)


@pytest.fixture
def harness(issuer: TokenFactory, definition: GuardrailDefinition) -> Harness:
    return Harness(issuer, definition)


def test_happy_path(harness: Harness) -> None:
    result = harness.invoke("What do I owe?", [GET_OWN, {"say": "You owe {{result.principal_cents|usd}}."}])
    assert result.status_code == 200
    body = result.body
    assert body["output"] == "You owe $12,450.00." and body["stop_reason"] == "end_turn"
    assert [(call["tool"], call["decision"], call["status"]) for call in body["tool_calls"]] == [
        ("LoanRead___get_loan", "allow", "ok")
    ]
    assert body["usage"]["turns"] == 2 and body["session_id"] == SESSION and len(body["request_id"]) == 32
    assert body["memory"] == {"actor_id": "B-1001", "prior_turns": 0, "preferences": {}}


def test_no_identity_means_nothing_runs(harness: Harness) -> None:
    for token, reason in (
        (None, "missing_token"),
        ("garbage", "malformed_token"),
        (harness.issuer.token(exp=1), "token_expired"),
    ):
        result = harness.invoke("Pay", [GET_OWN, {"say": "ok"}], token=token)
        assert result.status_code == 401 and result.body["reason"] == reason
    assert harness.gateway_tokens == [] and harness.model_saw == [] and harness.audit.entries == []
    assert harness.events.turns == {}


def test_the_callers_own_token_is_what_the_gateway_receives(harness: Harness) -> None:
    harness.invoke("hello", [{"say": "hi"}])
    claims_seen = harness.gateway_tokens[0]
    assert claims_seen.count(".") == 2
    # The token never reaches the model, in the prompt or anywhere else.
    assert all(claims_seen not in seen for seen in harness.model_saw)


def test_the_system_prompt_names_the_caller_from_the_token(harness: Harness) -> None:
    harness.invoke("hello", [{"say": "hi"}])
    assert "role borrower, borrower id B-1001, user id sub-ana" in harness.model_saw[0]


def test_pii_is_masked_before_the_model_and_in_memory(harness: Harness) -> None:
    result = harness.invoke("My SSN is 078-05-1120 and my card is 4111 1111 1111 1111.", [{"say": "Noted."}])
    assert result.body["guardrail"]["input"]["action"] == "ANONYMIZED"
    assert all("078-05-1120" not in seen and "4111" not in seen for seen in harness.model_saw)
    assert "{US_SOCIAL_SECURITY_NUMBER}" in harness.model_saw[0]
    stored = harness.events.turns[("B-1001", SESSION)]
    assert "078-05-1120" not in stored[0].text and "{CREDIT_DEBIT_CARD_NUMBER}" in stored[0].text


def test_a_denied_topic_ends_the_request_before_the_model(harness: Harness) -> None:
    result = harness.invoke("Should I sue my lender?", [GET_OWN, {"say": "ok"}])
    assert result.status_code == 200 and result.body["stop_reason"] == "guardrail_blocked"
    assert result.body["tool_calls"] == [] and "usage" not in result.body
    assert harness.model_saw == [] and harness.gateway_tokens == [] and harness.events.turns == {}


def test_output_is_masked_or_replaced_before_it_is_returned(harness: Harness, definition: GuardrailDefinition) -> None:
    masked = harness.invoke("ssn?", [{"say": "It is 078-05-1120."}])
    assert masked.body["output"] == "It is {US_SOCIAL_SECURITY_NUMBER}." and masked.body["stop_reason"] == "end_turn"
    blocked = harness.invoke(
        "advice?", [{"say": "You should invest instead of paying it off."}], session="session-two-0001"
    )
    assert blocked.body["stop_reason"] == "guardrail_blocked"
    assert blocked.body["output"] == definition.blocked_output_message
    assert harness.events.turns[("B-1001", "session-two-0001")][1].text == definition.blocked_output_message


def test_policy_denial_is_recorded_and_the_model_carries_on(harness: Harness) -> None:
    result = harness.invoke("Show Ben's loan", [GET_OTHER, {"say": "I can't do that."}])
    assert [(call["decision"], call["status"]) for call in result.body["tool_calls"]] == [("deny", "denied")]
    assert result.body["output"] == "I can't do that."


def test_every_tool_call_gets_one_audit_entry_from_the_token(harness: Harness) -> None:
    result = harness.invoke("three", [GET_OWN, GET_OTHER, GET_OWN, {"say": "ok"}])
    entries = harness.audit.entries
    assert len(entries) == 3 == len(result.body["tool_calls"])
    assert [entry["policy_decision"] for entry in entries] == ["allow", "deny", "allow"]
    assert {entry["principal_subject"] for entry in entries} == {"sub-ana"}
    assert {entry["principal_borrower_id"] for entry in entries} == {"B-1001"}
    assert {entry["session_id"] for entry in entries} == {SESSION}
    assert len({entry["entry_id"] for entry in entries}) == 3
    assert all(entry["entry_id"].startswith(result.body["request_id"]) for entry in entries)
    assert "B-2002" not in json.dumps(entries), "arguments are stored as a digest only"


def test_a_looping_model_is_stopped_by_the_step_limit(harness: Harness) -> None:
    result = harness.invoke("loop", [{"repeat": GET_OWN}])
    assert result.body["stop_reason"] == "step_limit"
    assert len(result.body["tool_calls"]) == 4 == result.body["limits"]["max_turns"]
    assert "more steps than I am allowed" in result.body["output"]


def test_the_token_budget_stops_the_loop(issuer: TokenFactory, definition: GuardrailDefinition) -> None:
    harness = Harness(issuer, definition, max_turns=50, max_total_tokens=600)
    result = harness.invoke("loop", [{"repeat": GET_OWN}])
    assert result.body["stop_reason"] == "token_budget"
    assert 0 < len(result.body["tool_calls"]) < 50
    assert result.body["usage"]["total_tokens"] >= 600


def test_the_time_budget_stops_the_loop(issuer: TokenFactory, definition: GuardrailDefinition) -> None:
    harness = Harness(issuer, definition, max_turns=50, time_budget_seconds=0.15)
    harness.tool_delay = 0.1
    result = harness.invoke("loop", [{"repeat": GET_OWN}])
    assert result.body["stop_reason"] == "time_budget"
    assert len(result.body["tool_calls"]) < 10


def test_preferences_are_kept_per_actor(harness: Harness) -> None:
    remember = [{"call": "remember_preference", "args": {"key": "contact_channel", "value": "sms"}}, {"say": "Saved."}]
    saved = harness.invoke("Text me.", remember)
    assert [(call["decision"], call["status"]) for call in saved.body["tool_calls"]] == [("runtime_scoped", "ok")]
    assert harness.records.values == {"B-1001": {"contact_channel": "sms"}}

    recall = [{"call": "recall_preferences"}, {"say": "{{result.preferences}}"}]
    ana = harness.invoke("What do you know?", recall, session="session-ana-00002")
    ben = harness.invoke("What do you know?", recall, token="ben", session="session-ben-00001")
    assert ana.body["output"] == "{'contact_channel': 'sms'}" and ana.body["memory"]["preferences"] == {
        "contact_channel": "sms"
    }
    assert ben.body["output"] == "{}" and ben.body["memory"] == {
        "actor_id": "B-2002",
        "prior_turns": 0,
        "preferences": {},
    }
    assert "contact_channel=sms" in harness.model_saw[-3] or "contact_channel=sms" in "".join(harness.model_saw[2:4])


def test_an_argument_naming_another_borrower_has_no_effect_on_the_preference_tools(harness: Harness) -> None:
    other = {"call": "remember_preference", "args": {"key": "contact_channel", "value": "sms", "actor_id": "B-2002"}}
    harness.invoke("Text Ben.", [other, {"say": "ok"}])
    # The tools have no such parameter. The write lands in the caller's own namespace or nowhere.
    assert "B-2002" not in harness.records.values
    assert set(harness.records.values) <= {"B-1001"}


def test_an_invalid_preference_is_refused(harness: Harness) -> None:
    bad = {"call": "remember_preference", "args": {"key": "payment_day", "value": "31"}}
    result = harness.invoke("Pay on the 31st.", [bad, {"say": "ok"}])
    assert result.body["tool_calls"][0]["status"] == "error:invalid_preference"
    assert harness.records.values == {}


def test_session_history_belongs_to_the_actor(harness: Harness) -> None:
    harness.invoke("first question", [{"say": "first answer"}])
    again = harness.invoke("second question", [{"say": "second answer"}])
    assert again.body["memory"]["prior_turns"] == 2
    assert "first question" in harness.model_saw[-1] and "first answer" in harness.model_saw[-1]
    # Another borrower who presents the same session id starts with nothing.
    ben = harness.invoke("what was said?", [{"say": "nothing"}], token="ben")
    assert ben.body["memory"]["prior_turns"] == 0
    assert "first question" not in harness.model_saw[-1]


@pytest.mark.parametrize(
    ("payload", "session", "reason"),
    [
        ({"prompt": ""}, SESSION, "prompt must be non-empty text"),
        ({"prompt": 5}, SESSION, "prompt must be non-empty text"),
        ("just text", SESSION, "prompt must be non-empty text"),
        ({"prompt": "x" * 4001}, SESSION, "longer than 4000"),
        ({"prompt": "hi"}, "short", "session id must be"),
        ({"prompt": "hi"}, "has spaces in the id", "session id must be"),
        ({"prompt": "hi", "script": [{"shout": "x"}]}, SESSION, "script:"),
    ],
)
def test_invalid_requests(harness: Harness, payload: Any, session: str, reason: str) -> None:
    result = harness.service.invoke(payload, f"Bearer {harness.issuer.token()}", session)
    assert result.status_code == 400 and reason in result.body["reason"]
    assert harness.model_saw == []


def test_a_script_is_refused_when_the_model_is_bedrock(issuer: TokenFactory, definition: GuardrailDefinition) -> None:
    harness = Harness(issuer, definition, model="bedrock")
    result = harness.invoke("hi", [{"say": "x"}])
    assert result.status_code == 400 and "only accepted by the scripted model" in result.body["reason"]


def test_a_session_id_is_generated_when_none_is_given(harness: Harness) -> None:
    result = harness.invoke("hi", [{"say": "hello"}], session=None)
    assert result.status_code == 200 and len(result.body["session_id"]) == 32


def test_gateway_outage_is_a_502_and_nothing_is_stored(harness: Harness) -> None:
    harness.gateway_down = True
    result = harness.invoke("hi", [{"say": "hello"}])
    assert result.status_code == 502 and result.body["error"] == "tool_gateway_unavailable"
    assert harness.events.turns == {} and harness.audit.entries == []


# --- how a tool result is classified for the audit record --------------------------


def result(text: str, status: str = "success") -> dict[str, Any]:
    return {"status": status, "content": [{"text": text}], "toolUseId": "t"}


@pytest.mark.parametrize(
    ("tool_result", "runtime_tool", "expected"),
    [
        (result('{"loan_id":"L-1001"}'), False, ("allow", "ok")),
        (result('{"error":{"code":"not_found","message":"x"}}'), False, ("allow", "error:not_found")),
        (result('{"error":{"code":"policy_denied","message":"x"}}', "error"), False, ("deny", "denied")),
        (
            result('{"error":{"code":"invalid_arguments","message":"x"}}', "error"),
            False,
            ("not_evaluated", "error:invalid_arguments"),
        ),
        (result('{"error":{"code":"invalid_arguments","message":"x"}}'), False, ("allow", "error:invalid_arguments")),
        (
            result('{"error":{"code":"unknown_tool","message":"x"}}', "error"),
            False,
            ("not_evaluated", "error:unknown_tool"),
        ),
        (result('{"error":{"code":"target_failed","message":"x"}}', "error"), False, ("allow", "error:target_failed")),
        (
            result("Tool Execution Denied: Tool call not allowed due to policy enforcement", "error"),
            False,
            ("deny", "denied"),
        ),
        (result("Unknown tool: delete_loan", "error"), False, ("not_evaluated", "error:tool_failed")),
        (result('{"saved":{"language":"en"}}'), True, ("runtime_scoped", "ok")),
        (
            result('{"error":{"code":"invalid_preference","message":"x"}}', "error"),
            True,
            ("runtime_scoped", "error:invalid_preference"),
        ),
    ],
)
def test_classify(tool_result: dict[str, Any], runtime_tool: bool, expected: tuple[str, str]) -> None:
    assert classify(tool_result, runtime_tool) == expected
