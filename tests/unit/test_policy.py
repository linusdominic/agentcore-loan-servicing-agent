"""The Cedar policies, table-driven. Every row is one tool call by one kind of caller."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import cedarpy
import pytest

from servicing.policy import GATEWAY_ARN_PLACEHOLDER, PolicyEngine, PolicyError, cedar_schema, load_policies
from servicing.toolspec import ToolDef
from tests.unit.conftest import GATEWAY_ARN

ANA = {"sub": "sub-ana", "custom:role": "borrower", "custom:borrower_id": "B-1001"}
RITA = {"sub": "sub-rita", "custom:role": "servicing_rep"}
SAM = {"sub": "sub-sam", "custom:role": "hardship_specialist"}
NO_ROLE = {"sub": "sub-x"}
BORROWER_WITHOUT_ID = {"sub": "sub-y", "custom:role": "borrower"}
UNKNOWN_ROLE = {"sub": "sub-z", "custom:role": "admin", "custom:borrower_id": "B-1001"}

LOAN = {"borrower_id": "B-1001", "loan_id": "L-1001"}
OTHER = {"borrower_id": "B-2002", "loan_id": "L-2001"}


def pay(borrower: str = "B-1001", cents: int = 10_000) -> dict[str, Any]:
    return {
        "borrower_id": borrower,
        "loan_id": "L-1001",
        "amount_cents": cents,
        "payment_date": "2026-12-05",
        "idempotency_key": "pay-key-0001",
    }


def hardship(borrower: str = "B-1001") -> dict[str, Any]:
    return {
        "borrower_id": borrower,
        "loan_id": "L-1001",
        "months_requested": 3,
        "reason": "Reduced hours.",
        "idempotency_key": "hardship-0001",
    }


def approve(approver: str) -> dict[str, Any]:
    return {"borrower_id": "B-1001", "request_id": "H-0123456789", "approver_id": approver}


CASES = [
    # caller, tool, input, allowed, policy that decides (None = default deny)
    (ANA, "LoanRead___list_loans", {"borrower_id": "B-1001"}, True, "borrower_reads_own_loans"),
    (ANA, "LoanRead___get_loan", LOAN, True, "borrower_reads_own_loans"),
    (ANA, "LoanRead___get_payment_history", {**LOAN, "limit": 6}, True, "borrower_reads_own_loans"),
    (ANA, "LoanRead___quote_payoff", {**LOAN, "payoff_date": "2026-12-05"}, True, "borrower_reads_own_loans"),
    (ANA, "LoanRead___list_loans", {"borrower_id": "B-2002"}, False, None),
    (ANA, "LoanRead___get_loan", OTHER, False, None),
    (ANA, "LoanRead___quote_payoff", {**OTHER, "payoff_date": "2026-12-05"}, False, None),
    (ANA, "LoanWrite___schedule_payment", pay(), True, "borrower_schedules_own_payment"),
    (ANA, "LoanWrite___schedule_payment", pay(cents=500_000), True, "borrower_schedules_own_payment"),
    (ANA, "LoanWrite___schedule_payment", pay(cents=500_001), False, "forbid_payment_over_limit"),
    (ANA, "LoanWrite___schedule_payment", pay(cents=0), False, None),
    (ANA, "LoanWrite___schedule_payment", pay(cents=-1), False, None),
    (ANA, "LoanWrite___schedule_payment", pay(borrower="B-2002"), False, None),
    (ANA, "LoanWrite___request_hardship_plan", hardship(), True, "borrower_requests_own_hardship_plan"),
    (ANA, "LoanWrite___request_hardship_plan", hardship("B-2002"), False, None),
    (ANA, "LoanWrite___approve_hardship_plan", approve("sub-ana"), False, None),
    (RITA, "LoanRead___get_loan", OTHER, True, "staff_reads_any_loan"),
    (RITA, "LoanRead___list_loans", {"borrower_id": "B-1001"}, True, "staff_reads_any_loan"),
    (RITA, "LoanWrite___request_hardship_plan", hardship("B-2002"), True, "rep_files_hardship_request_for_borrower"),
    (RITA, "LoanWrite___schedule_payment", pay(), False, "forbid_payment_by_non_borrower"),
    (RITA, "LoanWrite___approve_hardship_plan", approve("sub-rita"), False, None),
    (SAM, "LoanRead___get_loan", OTHER, True, "staff_reads_any_loan"),
    (SAM, "LoanWrite___approve_hardship_plan", approve("sub-sam"), True, "specialist_approves_hardship_plan"),
    (SAM, "LoanWrite___approve_hardship_plan", approve("sub-rita"), False, None),
    (SAM, "LoanWrite___schedule_payment", pay(), False, "forbid_payment_by_non_borrower"),
    (SAM, "LoanWrite___request_hardship_plan", hardship(), False, None),
    (NO_ROLE, "LoanRead___get_loan", LOAN, False, None),
    (NO_ROLE, "LoanWrite___schedule_payment", pay(), False, "forbid_payment_by_non_borrower"),
    (BORROWER_WITHOUT_ID, "LoanRead___get_loan", LOAN, False, None),
    (UNKNOWN_ROLE, "LoanRead___get_loan", LOAN, False, None),
    ({}, "LoanRead___list_loans", {"borrower_id": "B-1001"}, False, None),
]


@pytest.mark.parametrize(("claims", "tool", "tool_input", "allowed", "policy"), CASES)
def test_decision(
    engine: PolicyEngine,
    claims: dict[str, str],
    tool: str,
    tool_input: dict[str, Any],
    allowed: bool,
    policy: str | None,
) -> None:
    decision = engine.authorize(claims.get("sub", "anonymous"), claims, tool, tool_input)
    assert decision.allowed is allowed, decision.reason
    assert decision.errors == ()
    assert decision.determining_policies == ((policy,) if policy else ())


def test_both_forbids_are_reported_when_both_apply(engine: PolicyEngine) -> None:
    decision = engine.authorize("sub-rita", RITA, "LoanWrite___schedule_payment", pay(cents=900_000))
    assert decision.determining_policies == ("forbid_payment_by_non_borrower", "forbid_payment_over_limit")
    assert "forbidden by" in decision.reason


@pytest.mark.parametrize(
    "tool_input",
    [
        {"loan_id": "L-1001"},  # a required argument is missing
        {"borrower_id": 1001, "loan_id": "L-1001"},  # wrong type
        {**LOAN, "role": "hardship_specialist"},  # an argument the tool does not have
        {**LOAN, "borrower_id": ["B-1001", "B-2002"]},
    ],
)
def test_input_that_does_not_fit_the_tool_schema_is_denied(engine: PolicyEngine, tool_input: dict[str, Any]) -> None:
    decision = engine.authorize("sub-ana", ANA, "LoanRead___get_loan", tool_input)
    assert decision.allowed is False and decision.errors


def test_unknown_action_is_denied(engine: PolicyEngine) -> None:
    decision = engine.authorize("sub-ana", ANA, "LoanWrite___delete_loan", LOAN)
    assert decision.allowed is False and "unknown action" in decision.errors[0]


def test_a_claim_named_like_a_tag_cannot_be_injected_through_the_subject(engine: PolicyEngine) -> None:
    subject = 'x" || true || "'
    decision = engine.authorize(subject, {"sub": subject}, "LoanRead___get_loan", LOAN)
    assert decision.allowed is False


# --- the policy files themselves ----------------------------------------------------


def test_policies_validate_against_the_schema_generated_from_the_tool_schemas(root: Path, tools: list[ToolDef]) -> None:
    text = "\n".join(policy.statement for policy in load_policies(root / "policy", GATEWAY_ARN))
    result = cedarpy.validate_policies(text, cedar_schema(tools))
    assert result.validation_passed, [str(error) for error in result.errors]


def test_a_policy_that_names_a_missing_argument_fails_validation(
    root: Path, tools: list[ToolDef], tmp_path: Path
) -> None:
    for path in (root / "policy").glob("*.cedar"):
        (tmp_path / path.name).write_text(
            path.read_text().replace("context.input.amount_cents", "context.input.amount")
        )
    with pytest.raises(PolicyError, match="do not validate"):
        PolicyEngine(load_policies(tmp_path, GATEWAY_ARN), tools, GATEWAY_ARN)


def test_one_statement_per_file_named_like_the_file(root: Path) -> None:
    policies = load_policies(root / "policy", GATEWAY_ARN)
    assert [policy.name for policy in policies] == sorted(path.stem for path in (root / "policy").glob("*.cedar"))
    for policy in policies:
        assert len(re.findall(r"^(permit|forbid)\b", policy.statement, flags=re.MULTILINE)) == 1
        assert GATEWAY_ARN in policy.statement and GATEWAY_ARN_PLACEHOLDER not in policy.statement


def test_loader_rejects_two_statements_and_a_missing_placeholder(tmp_path: Path) -> None:
    statement = f'permit (principal, action, resource == AgentCore::Gateway::"{GATEWAY_ARN_PLACEHOLDER}");\n'
    (tmp_path / "two.cedar").write_text(statement * 2)
    with pytest.raises(PolicyError, match="exactly one"):
        load_policies(tmp_path, GATEWAY_ARN)
    (tmp_path / "two.cedar").write_text("permit (principal, action, resource);\n")
    with pytest.raises(PolicyError, match="resource must be the gateway"):
        load_policies(tmp_path, GATEWAY_ARN)


def test_every_permit_requires_an_oauth_user_and_names_its_actions(root: Path) -> None:
    for policy in load_policies(root / "policy", GATEWAY_ARN):
        if policy.statement.lstrip("/ \n").startswith("permit") or "\npermit" in policy.statement:
            assert "principal is AgentCore::OAuthUser" in policy.statement, policy.name
            assert "AgentCore::Action::" in policy.statement, policy.name


def test_schema_has_one_action_per_tool_with_typed_input(tools: list[ToolDef]) -> None:
    schema = cedar_schema(tools)["AgentCore"]
    assert set(schema["actions"]) == {tool.qualified_name for tool in tools}
    payment = schema["actions"]["LoanWrite___schedule_payment"]["appliesTo"]["context"]["attributes"]["input"]
    assert payment["attributes"]["amount_cents"] == {"type": "Long", "required": True}
    history = schema["actions"]["LoanRead___get_payment_history"]["appliesTo"]["context"]["attributes"]["input"]
    assert history["attributes"]["limit"] == {"type": "Long", "required": False}
