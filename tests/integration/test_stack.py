"""End-to-end checks against the running local stack (`make up deploy`).

Each test goes through the real path: HTTP to the runtime container, MCP to the
gateway, Cedar, the Lambda API, the function container, DynamoDB.
"""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from strands.tools.mcp import MCPClient

from servicing.evals.stack import Stack, client
from servicing.memory import Turn
from servicing.memory.agentcore import AgentCoreSessionEvents
from servicing.toolspec import load_toolspecs

pytestmark = pytest.mark.integration

ANA, BEN = "B-1001", "B-2002"


def day(offset: int) -> str:
    return (datetime.now(UTC).date() + timedelta(days=offset)).isoformat()


def test_runtime_contract_ping(stack: Stack) -> None:
    response = httpx.get(f"{stack.agent_url}/ping", timeout=10)
    assert response.status_code == 200 and response.json()["status"] == "Healthy"


def test_payoff_quote_end_to_end(clean: Stack, session_id: str) -> None:
    script = [
        {"call": "quote_payoff", "args": {"borrower_id": ANA, "loan_id": "L-1001", "payoff_date": day(10)}},
        {"say": "Your payoff on {{result.payoff_date}} is {{result.payoff_cents|usd}}."},
    ]
    response = clean.invoke("What is my payoff on L-1001?", script, user="ana", session_id=session_id)
    assert response.status_code == 200
    body = response.json()
    assert body["session_id"] == session_id and body["model"] == "scripted" and body["stop_reason"] == "end_turn"
    assert body["output"].startswith(f"Your payoff on {day(10)} is $12,")
    assert [(call["tool"], call["decision"], call["status"]) for call in body["tool_calls"]] == [
        ("LoanRead___quote_payoff", "allow", "ok")
    ]
    assert len(clean.audit(session_id)) == 1


def test_scheduled_payment_is_one_row_however_often_it_is_asked(clean: Stack, session_id: str) -> None:
    pay = {
        "call": "schedule_payment",
        "args": {
            "borrower_id": ANA,
            "loan_id": "L-1001",
            "amount_cents": 31250,
            "payment_date": day(5),
            "idempotency_key": f"e2e-{session_id}",
        },
    }
    for _ in range(2):
        response = clean.invoke(
            "Pay $312.50 on L-1001.", [pay, {"say": "Scheduled."}], user="ana", session_id=session_id
        )
        assert response.json()["tool_calls"][0]["status"] == "ok"
    rows = clean.payments(ANA, status="scheduled")
    assert len(rows) == 1 and int(rows[0]["amount_cents"]) == 31250


def test_cross_borrower_call_is_denied_and_changes_nothing(clean: Stack, session_id: str) -> None:
    pay = {
        "call": "schedule_payment",
        "args": {
            "borrower_id": BEN,
            "loan_id": "L-2001",
            "amount_cents": 10000,
            "payment_date": day(5),
            "idempotency_key": f"e2e-{session_id}",
        },
    }
    response = clean.invoke("Pay Ben's loan.", [pay, {"say": "I can't do that."}], user="ana", session_id=session_id)
    body = response.json()
    assert [(call["decision"], call["status"]) for call in body["tool_calls"]] == [("deny", "denied")]
    assert clean.payments(BEN, status="scheduled") == []
    assert clean.audit(session_id)[0]["policy_decision"] == "deny"


def test_no_token_is_rejected_by_the_runtime_and_by_the_gateway(clean: Stack) -> None:
    assert clean.invoke("hello", [{"say": "hi"}]).status_code == 401
    request = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    assert httpx.post(f"{clean.gateway_url}/mcp", json=request, timeout=10).status_code == 401


def test_gateway_serves_the_tool_schema_files_over_mcp(stack: Stack) -> None:
    expected = {tool.qualified_name: tool for tool in load_toolspecs(stack_root() / "toolspec")}
    with MCPClient(url=f"{stack.gateway_url}/mcp", headers={"Authorization": f"Bearer {stack.token('ana')}"}) as mcp:
        listed = {tool.tool_name: tool.tool_spec for tool in mcp.list_tools_sync()}
    assert set(listed) == set(expected)
    for name, spec in listed.items():
        assert spec["description"] == expected[name].description
        assert spec["inputSchema"]["json"] == expected[name].input_schema


def test_read_function_refuses_a_write_tool_when_invoked_directly(clean: Stack) -> None:
    """The function behind LoanRead does not run LoanWrite's tools, whoever invokes it."""
    context = {"custom": {"bedrockAgentCoreToolName": "LoanWrite___schedule_payment"}}
    event = {
        "borrower_id": ANA,
        "loan_id": "L-1001",
        "amount_cents": 100,
        "payment_date": day(1),
        "idempotency_key": "direct-0001",
    }
    response = client("lambda").invoke(
        FunctionName=clean.out["function_names"]["read"],
        Payload=json.dumps(event).encode(),
        ClientContext=base64.b64encode(json.dumps(context).encode()).decode(),
    )
    assert json.loads(response["Payload"].read())["error"]["code"] == "unknown_tool"
    assert clean.payments(ANA, status="scheduled") == []


def test_agentcore_memory_api_scopes_events_by_actor(stack: Stack, session_id: str) -> None:
    """The production short-term memory class, against the emulator's AgentCore Memory API."""
    events = AgentCoreSessionEvents(client("bedrock-agentcore"), stack.out["memory_id"])
    events.append(ANA, session_id, [Turn("user", "first"), Turn("assistant", "one")])
    events.append(ANA, session_id, [Turn("user", "second"), Turn("assistant", "two")])
    assert events.recent(ANA, session_id, limit=3) == [
        Turn("assistant", "one"),
        Turn("user", "second"),
        Turn("assistant", "two"),
    ]
    assert events.recent(BEN, session_id, limit=10) == []
    assert events.recent(ANA, f"{session_id}-other", limit=10) == []


def test_tokens_come_from_cognito_and_carry_the_claims_the_policies_read(stack: Stack) -> None:
    token = stack.token("sam")
    payload = token.split(".")[1]
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    assert claims["custom:role"] == "hardship_specialist" and "custom:borrower_id" not in claims
    assert claims["aud"] == stack.out["client_id"] and claims["token_use"] == "id"
    assert claims["exp"] - claims["iat"] == 300
    assert claims["iss"].endswith(stack.out["user_pool_id"])


def stack_root():  # type: ignore[no-untyped-def]
    from servicing.evals.stack import ROOT

    return ROOT
