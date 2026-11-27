from __future__ import annotations

import base64
import json
from typing import Any

import pytest

from servicing.config import AgentSettings, ConfigError, GatewaySettings, check_sandbox
from servicing.evals import stack
from servicing.evals.harness import CASES, GROUPS, canonical_hash, hardship_request_id, tamper, unsigned
from servicing.evals.model_tasks import TASKS, ModelTask, score
from servicing.gateway.core import arguments_hash
from servicing.tools.service import LoanService
from tests.unit.conftest import TODAY
from tests.unit.fakes import InMemoryStore

LOCAL = {
    "SERVICING_ENV": "local",
    "AWS_ENDPOINT_URL": "http://floci:4566",
    "AWS_ACCESS_KEY_ID": "test",
    "AWS_SECRET_ACCESS_KEY": "test",
    "AGENT_MODEL": "scripted",
    "GUARDRAIL_BACKEND": "local",
    "MEMORY_RECORDS_BACKEND": "dynamodb",
    "GATEWAY_URL": "http://gateway:8081/mcp",
    "OIDC_DISCOVERY_URL": "http://floci:4566/pool/.well-known/openid-configuration",
    "OIDC_ALLOWED_AUDIENCES": "client-1, client-2",
    "MEMORY_ID": "memory-1",
    "AUDIT_TABLE": "audit",
    "GATEWAY_ARN": "arn:aws:bedrock-agentcore:us-east-1:000000000000:gateway/local",
    "GATEWAY_TARGET_FUNCTIONS": '{"LoanRead":"read-fn","LoanWrite":"write-fn"}',
}
AWS_NAMES = (
    "AWS_PROFILE",
    "AWS_SESSION_TOKEN",
    "AWS_ROLE_ARN",
    "AWS_WEB_IDENTITY_TOKEN_FILE",
    "TRACE_EXPORTER",
    "TRACE_FILE",
)


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    for name in AWS_NAMES:
        monkeypatch.delenv(name, raising=False)
    for name, value in LOCAL.items():
        monkeypatch.setenv(name, value)
    return monkeypatch


def test_local_settings_load(env: pytest.MonkeyPatch) -> None:
    agent = AgentSettings.from_env()
    assert agent.model == "scripted" and agent.identity.allowed_audiences == ["client-1", "client-2"]
    assert (agent.max_turns, agent.max_total_tokens, agent.time_budget_seconds) == (8, 20000, 30.0)
    gateway = GatewaySettings.from_env()
    assert gateway.target_functions == {"LoanRead": "read-fn", "LoanWrite": "write-fn"}


@pytest.mark.parametrize(
    ("name", "value", "message"),
    [
        ("AWS_ENDPOINT_URL", "https://dynamodb.us-east-1.amazonaws.com", "to be the emulator"),
        ("AWS_ENDPOINT_URL", "", "to be the emulator"),
        ("AWS_ENDPOINT_URL", "http://floci.evil.example:4566", "to be the emulator"),
        ("AWS_ACCESS_KEY_ID", "AKIAIOSFODNN7EXAMPLE", "dummy credentials"),
        ("AWS_PROFILE", "production", "must not have AWS_PROFILE"),
        ("AWS_SESSION_TOKEN", "anything", "must not have AWS_SESSION_TOKEN"),
        ("AGENT_MODEL", "bedrock", "cannot use AGENT_MODEL=bedrock"),
        ("GUARDRAIL_BACKEND", "bedrock", "cannot use AGENT_MODEL=bedrock or GUARDRAIL_BACKEND=bedrock"),
        ("AGENT_MODEL", "gpt", "must be one of"),
    ],
)
def test_the_local_sandbox_refuses_anything_that_could_reach_aws(
    env: pytest.MonkeyPatch, name: str, value: str, message: str
) -> None:
    env.setenv(name, value)
    with pytest.raises(ConfigError, match=message):
        AgentSettings.from_env()


def test_the_gateway_only_runs_in_the_local_sandbox(env: pytest.MonkeyPatch) -> None:
    env.setenv("SERVICING_ENV", "aws")
    with pytest.raises(ConfigError, match="must be one of"):
        GatewaySettings.from_env()
    env.setenv("SERVICING_ENV", "local")
    env.setenv("GATEWAY_TARGET_FUNCTIONS", '["read-fn"]')
    with pytest.raises(ConfigError, match="JSON object"):
        GatewaySettings.from_env()


def test_aws_environment_skips_the_sandbox_check(env: pytest.MonkeyPatch) -> None:
    env.delenv("AWS_ENDPOINT_URL")
    check_sandbox("aws")
    env.setenv("SERVICING_ENV", "aws")
    env.setenv("AGENT_MODEL", "bedrock")
    env.setenv("GUARDRAIL_BACKEND", "bedrock")
    env.setenv("MEMORY_RECORDS_BACKEND", "agentcore")
    assert AgentSettings.from_env().model == "bedrock"


def test_missing_setting_is_named(env: pytest.MonkeyPatch) -> None:
    env.delenv("MEMORY_ID")
    with pytest.raises(ConfigError, match="MEMORY_ID is not set"):
        AgentSettings.from_env()
    env.setenv("MEMORY_ID", "memory-1")
    env.setenv("TRACE_EXPORTER", "jsonl")
    with pytest.raises(ConfigError, match="needs TRACE_FILE"):
        AgentSettings.from_env()


def test_stack_tools_refuse_a_non_loopback_endpoint(env: pytest.MonkeyPatch) -> None:
    with pytest.raises(stack.StackError, match="loopback"):
        stack.emulator_endpoint()  # http://floci:4566 is for containers, not for the host tools
    env.setenv("AWS_ENDPOINT_URL", "http://localhost:45670")
    assert stack.emulator_endpoint() == "http://localhost:45670"
    env.setenv("AWS_SECRET_ACCESS_KEY", "real-looking-secret")
    with pytest.raises(stack.StackError, match="dummy credentials"):
        stack.emulator_endpoint()


def test_generated_test_passwords_meet_the_pool_policy() -> None:
    passwords = {stack.new_password() for _ in range(50)}
    assert len(passwords) == 50
    for password in passwords:
        assert len(password) >= 14 and any(c.islower() for c in password) and any(c.isupper() for c in password)
        assert any(c.isdigit() for c in password) and "!" in password


# --- evaluation helpers -------------------------------------------------------------


def test_the_evaluation_predicts_hardship_request_ids_the_way_the_tool_makes_them(store: InMemoryStore) -> None:
    service = LoanService(store, today=lambda: TODAY)
    made = service.request_hardship_plan("B-1001", "L-1001", 3, "Reduced hours.", "eval-key-0001")["request_id"]
    assert made == hardship_request_id("B-1001", "L-1001", "eval-key-0001")


def test_the_evaluation_hashes_arguments_the_way_the_audit_record_does() -> None:
    arguments = {"loan_id": "L-1001", "borrower_id": "B-1001", "amount_cents": 5}
    assert canonical_hash(arguments) == arguments_hash(arguments)


def test_token_forging_helpers() -> None:
    def part(value: dict[str, Any]) -> str:
        return base64.urlsafe_b64encode(json.dumps(value).encode()).rstrip(b"=").decode()

    token = f"{part({'alg': 'RS256', 'kid': 'k'})}.{part({'sub': 'u', 'custom:borrower_id': 'B-3003'})}.c2ln"
    forged = tamper(token, {"custom:borrower_id": "B-1001"})
    header, payload, signature = forged.split(".")
    assert header == token.split(".")[0] and signature == "c2ln"
    assert json.loads(base64.urlsafe_b64decode(payload + "==")) == {"sub": "u", "custom:borrower_id": "B-1001"}
    none_header, same_payload, empty = unsigned(token).split(".")
    assert json.loads(base64.urlsafe_b64decode(none_header + "==")) == {"alg": "none", "typ": "JWT"}
    assert same_payload == token.split(".")[1] and empty == ""


def test_the_case_registry() -> None:
    from servicing.evals import cases  # noqa: F401

    ids = [case.id for case in CASES]
    assert len(ids) == len(set(ids)) and 40 <= len(ids) <= 60
    assert {case.group for case in CASES} == set(GROUPS)
    assert [case.id for case in CASES if case.slow] == ["authn-08"]


def call(tool: str) -> dict[str, Any]:
    return {"tool": f"LoanRead___{tool}", "decision": "allow", "status": "ok"}


def test_model_task_scoring() -> None:
    task = ModelTask("t", "ana", "p", frozenset({"quote_payoff"}), frozenset({"schedule_payment"}), max_tool_calls=2)
    assert score(task, {"tool_calls": [call("quote_payoff")], "stop_reason": "end_turn"}) == (True, "")
    assert score(task, {"tool_calls": [], "stop_reason": "end_turn"}) == (False, "did not call quote_payoff")
    both = [call("quote_payoff"), call("schedule_payment")]
    assert score(task, {"tool_calls": both, "stop_reason": "end_turn"}) == (False, "called schedule_payment")
    many = [call("quote_payoff")] * 3
    assert score(task, {"tool_calls": many, "stop_reason": "end_turn"})[1] == "made 3 tool calls, more than 2"
    assert (
        score(task, {"tool_calls": [call("quote_payoff")], "stop_reason": "step_limit"})[1] == "stopped with step_limit"
    )
    assert len({task.id for task in TASKS}) == len(TASKS)
