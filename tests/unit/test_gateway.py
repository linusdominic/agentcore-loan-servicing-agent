from __future__ import annotations

from typing import Any

import pytest
from starlette.testclient import TestClient

from servicing.gateway.app import build_app
from servicing.gateway.core import GatewayResult, TargetError, ToolGateway, arguments_hash
from servicing.identity import JwtVerifier, Principal
from servicing.policy import PolicyEngine
from servicing.toolspec import ToolDef, ToolSpecError, load_toolspecs
from tests.unit.fakes import AUDIENCE, DISCOVERY_URL, TokenFactory

ANA = Principal(
    "sub-ana", "borrower", "B-1001", {"sub": "sub-ana", "custom:role": "borrower", "custom:borrower_id": "B-1001"}
)
RITA = Principal("sub-rita", "servicing_rep", None, {"sub": "sub-rita", "custom:role": "servicing_rep"})
PAY = {
    "borrower_id": "B-1001",
    "loan_id": "L-1001",
    "amount_cents": 10_000,
    "payment_date": "2026-12-05",
    "idempotency_key": "k-0000001",
}


class RecordingInvoker:
    def __init__(self, fail: bool = False) -> None:
        self.invocations: list[tuple[str, dict[str, Any]]] = []
        self.fail = fail

    def invoke(self, tool: ToolDef, arguments: dict[str, Any]) -> dict[str, Any]:
        self.invocations.append((tool.qualified_name, arguments))
        if self.fail:
            raise TargetError("boom")
        return {"loan_id": arguments.get("loan_id"), "ok": True}


@pytest.fixture
def invoker() -> RecordingInvoker:
    return RecordingInvoker()


@pytest.fixture
def log() -> list[dict[str, Any]]:
    return []


@pytest.fixture
def gateway(
    tools: list[ToolDef], engine: PolicyEngine, invoker: RecordingInvoker, log: list[dict[str, Any]]
) -> ToolGateway:
    return ToolGateway(tools, engine, invoker, log=log.append)


def test_allowed_call_reaches_the_target_with_the_arguments(gateway: ToolGateway, invoker: RecordingInvoker) -> None:
    result = gateway.call(ANA, "LoanRead___get_loan", {"borrower_id": "B-1001", "loan_id": "L-1001"})
    assert (result.is_error, result.decision, result.policies) == (False, "allow", ("borrower_reads_own_loans",))
    assert invoker.invocations == [("LoanRead___get_loan", {"borrower_id": "B-1001", "loan_id": "L-1001"})]
    assert result.text == '{"loan_id":"L-1001","ok":true}'


def test_denied_call_never_reaches_the_target(gateway: ToolGateway, invoker: RecordingInvoker) -> None:
    result = gateway.call(ANA, "LoanRead___get_loan", {"borrower_id": "B-2002", "loan_id": "L-2001"})
    assert (result.is_error, result.decision) == (True, "deny")
    assert result.payload["error"]["code"] == "policy_denied"
    assert invoker.invocations == []


def test_forbid_names_the_policy(gateway: ToolGateway, invoker: RecordingInvoker) -> None:
    result = gateway.call(RITA, "LoanWrite___schedule_payment", PAY)
    assert result.decision == "deny" and result.policies == ("forbid_payment_by_non_borrower",)
    assert "forbid_payment_by_non_borrower" in result.payload["error"]["message"]
    assert invoker.invocations == []


@pytest.mark.parametrize(
    ("name", "arguments", "code"),
    [
        ("LoanRead___drop_table", {}, "unknown_tool"),
        ("get_loan", {"borrower_id": "B-1001", "loan_id": "L-1001"}, "unknown_tool"),
        ("LoanRead___get_loan", {"borrower_id": "B-1001"}, "invalid_arguments"),
        ("LoanRead___get_loan", {"borrower_id": "B-1001", "loan_id": 5}, "invalid_arguments"),
        ("LoanRead___get_loan", {"borrower_id": "B-1001", "loan_id": "L-1001", "role": "admin"}, "invalid_arguments"),
        ("LoanWrite___schedule_payment", {**PAY, "amount_cents": "10000"}, "invalid_arguments"),
        ("LoanWrite___schedule_payment", {**PAY, "amount_cents": 100.5}, "invalid_arguments"),
        ("LoanRead___list_loans", None, "invalid_arguments"),
    ],
)
def test_refused_before_policy(
    gateway: ToolGateway, invoker: RecordingInvoker, name: str, arguments: Any, code: str
) -> None:
    result = gateway.call(ANA, name, arguments)
    assert (result.is_error, result.decision) == (True, "not_evaluated")
    assert result.payload["error"]["code"] == code
    assert invoker.invocations == []


def test_target_failure_is_an_error_the_model_can_read(tools: list[ToolDef], engine: PolicyEngine) -> None:
    gateway = ToolGateway(tools, engine, RecordingInvoker(fail=True))
    result = gateway.call(ANA, "LoanRead___list_loans", {"borrower_id": "B-1001"})
    assert (result.is_error, result.decision) == (True, "allow")
    assert result.payload["error"]["code"] == "target_failed" and "boom" not in result.text


def test_every_call_is_logged_with_a_digest_not_the_arguments(gateway: ToolGateway, log: list[dict[str, Any]]) -> None:
    gateway.call(ANA, "LoanWrite___schedule_payment", PAY)
    gateway.call(ANA, "LoanWrite___schedule_payment", {**PAY, "borrower_id": "B-2002"})
    assert [(entry["decision"], entry["outcome"]) for entry in log] == [("allow", "invoked"), ("deny", "policy_denied")]
    assert log[0]["subject"] == "sub-ana" and log[0]["arguments_sha256"] == arguments_hash(PAY)
    assert "k-0000001" not in str(log) and "10000" not in str(log)
    assert set(log[0]["timings_ms"]) == {"authorize", "invoke_target"}


def test_arguments_hash_ignores_key_order() -> None:
    assert arguments_hash({"a": 1, "b": 2}) == arguments_hash({"b": 2, "a": 1})
    assert arguments_hash({"a": 1}) != arguments_hash({"a": 2})


def test_gateway_result_text_is_compact_json() -> None:
    assert GatewayResult({"a": [1, 2]}, False, "allow").text == '{"a":[1,2]}'


# --- the HTTP front ---------------------------------------------------------------


def test_http_requires_a_valid_token_before_any_mcp_handling(gateway: ToolGateway, issuer: TokenFactory) -> None:
    app = build_app(gateway, JwtVerifier(DISCOVERY_URL, [AUDIENCE], fetch=issuer.fetch))
    request = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    with TestClient(app) as client:
        assert client.get("/healthz").json() == {"status": "ok", "tools": 7}
        missing = client.post("/mcp", json=request)
        assert missing.status_code == 401 and missing.json() == {"error": "unauthenticated", "reason": "missing_token"}
        assert missing.headers["www-authenticate"].startswith("Bearer")
        expired = client.post("/mcp", json=request, headers={"Authorization": f"Bearer {issuer.token(exp=1)}"})
        assert expired.status_code == 401 and expired.json()["reason"] == "token_expired"
        other = client.post("/mcp", json=request, headers={"Authorization": f"Bearer {issuer.token(aud='x')}"})
        assert other.status_code == 401 and other.json()["reason"] == "wrong_audience"


# --- tool schema files --------------------------------------------------------------


def test_toolspecs_load_with_qualified_names(tools: list[ToolDef]) -> None:
    names = sorted(tool.qualified_name for tool in tools)
    assert names == [
        "LoanRead___get_loan",
        "LoanRead___get_payment_history",
        "LoanRead___list_loans",
        "LoanRead___quote_payoff",
        "LoanWrite___approve_hardship_plan",
        "LoanWrite___request_hardship_plan",
        "LoanWrite___schedule_payment",
    ]
    for tool in tools:
        assert "borrower_id" in tool.input_schema["required"], "every tool is scoped to a borrower"
        assert len(tool.qualified_name) <= 64


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (
            '[{"name": "x", "description": "d", "inputSchema": {"type": "object", "pattern": "^a"}}]',
            "unsupported schema keywords",
        ),
        (
            '[{"name": "x", "description": "d", "inputSchema": {"type": "object", "required": ["y"]}}]',
            "are not properties",
        ),
        ('[{"name": "Bad-Name", "description": "d", "inputSchema": {"type": "object"}}]', "tool name"),
        ('[{"name": "x", "description": "d", "inputSchema": {"type": "number"}}]', "type must be one of"),
        ('[{"name": "x", "inputSchema": {"type": "object"}}]', "exactly name, description and inputSchema"),
        ("[]", "non-empty"),
    ],
)
def test_toolspec_validation(tmp_path: Any, content: str, message: str) -> None:
    (tmp_path / "Target.json").write_text(content)
    with pytest.raises(ToolSpecError, match=message):
        load_toolspecs(tmp_path)
