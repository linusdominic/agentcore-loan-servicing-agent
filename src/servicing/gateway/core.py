"""The gateway's decision path for one tool call, with no transport in it.

    1. the tool exists                         else unknown_tool
    2. the arguments match the tool's schema   else invalid_arguments
    3. the Cedar policies allow the call       else policy_denied
    4. the target Lambda function is invoked   and its result is returned

The caller's identity arrives as a verified `Principal`. Nothing in the tool call's
arguments is trusted before step 3, and no function is invoked unless step 3 allows it.
"""

from __future__ import annotations

import base64
import hashlib
import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

import jsonschema

from servicing.identity import Principal
from servicing.policy import Decision, PolicyEngine
from servicing.toolspec import ToolDef


def arguments_hash(arguments: Any) -> str:
    """A stable digest of a tool call's arguments, for logs and audit records."""
    canonical = json.dumps(arguments, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()


class TargetInvoker(Protocol):
    def invoke(self, tool: ToolDef, arguments: dict[str, Any]) -> dict[str, Any]: ...


class TargetError(Exception):
    pass


class LambdaInvoker:
    """Invoke a target function the way AgentCore Gateway does: the arguments are the
    event, and the qualified tool name travels in the client context."""

    def __init__(self, lambda_client: Any, target_functions: dict[str, str], gateway_id: str) -> None:
        self._client = lambda_client
        self._functions = target_functions
        self._gateway_id = gateway_id

    def invoke(self, tool: ToolDef, arguments: dict[str, Any]) -> dict[str, Any]:
        context = {
            "custom": {
                "bedrockAgentCoreToolName": tool.qualified_name,
                "bedrockAgentCoreGatewayId": self._gateway_id,
                "bedrockAgentCoreTargetId": tool.target,
            }
        }
        response = self._client.invoke(
            FunctionName=self._functions[tool.target],
            InvocationType="RequestResponse",
            Payload=json.dumps(arguments).encode(),
            ClientContext=base64.b64encode(json.dumps(context).encode()).decode(),
        )
        body = response["Payload"].read()
        if response.get("FunctionError"):
            raise TargetError(f"target function failed: {body[:200]!r}")
        result = json.loads(body)
        if not isinstance(result, dict):
            raise TargetError("target function did not return a JSON object")
        return result


@dataclass(frozen=True)
class GatewayResult:
    payload: dict[str, Any]
    is_error: bool
    decision: str  # "allow", "deny" or "not_evaluated"
    policies: tuple[str, ...] = ()
    timings_ms: dict[str, float] = field(default_factory=dict)

    @property
    def text(self) -> str:
        return json.dumps(self.payload, separators=(",", ":"))


def _error(code: str, message: str) -> dict[str, Any]:
    return {"error": {"code": code, "message": message}}


class ToolGateway:
    def __init__(
        self,
        tools: list[ToolDef],
        engine: PolicyEngine,
        invoker: TargetInvoker,
        log: Callable[[dict[str, Any]], None] = lambda _: None,
    ) -> None:
        self._tools = {tool.qualified_name: tool for tool in tools}
        self._validators = {
            tool.qualified_name: jsonschema.Draft202012Validator({**tool.input_schema, "additionalProperties": False})
            for tool in tools
        }
        self._engine = engine
        self._invoker = invoker
        self._log = log

    @property
    def tools(self) -> list[ToolDef]:
        return list(self._tools.values())

    def call(self, principal: Principal, name: str, arguments: dict[str, Any] | None) -> GatewayResult:
        arguments = arguments or {}
        record: dict[str, Any] = {
            "event": "tool_call",
            "subject": principal.subject,
            "role": principal.role,
            "tool": name,
            "arguments_sha256": arguments_hash(arguments),
        }
        result = self._decide_and_invoke(principal, name, arguments)
        error = result.payload.get("error")
        record.update(
            decision=result.decision,
            policies=list(result.policies),
            outcome=error["code"] if result.is_error and isinstance(error, dict) else "invoked",
            timings_ms=result.timings_ms,
        )
        self._log(record)
        return result

    def _decide_and_invoke(self, principal: Principal, name: str, arguments: dict[str, Any]) -> GatewayResult:
        tool = self._tools.get(name)
        if tool is None:
            return GatewayResult(
                _error("unknown_tool", f"There is no tool named {name}."),
                True,
                "not_evaluated",
            )

        problems = sorted(error.message for error in self._validators[name].iter_errors(arguments))
        if problems:
            message = f"The arguments for {tool.name} are not valid: {'; '.join(problems[:3])}."
            return GatewayResult(_error("invalid_arguments", message), True, "not_evaluated")

        started = time.perf_counter()
        decision: Decision = self._engine.authorize(principal.subject, principal.tags(), name, arguments)
        timings = {"authorize": round((time.perf_counter() - started) * 1000, 3)}
        if not decision.allowed:
            message = f"Tool call not allowed by policy: {decision.reason}. Do not retry it with different arguments."
            return GatewayResult(
                _error("policy_denied", message),
                True,
                "deny",
                decision.determining_policies,
                timings,
            )

        started = time.perf_counter()
        try:
            payload = self._invoker.invoke(tool, arguments)
        except Exception:
            timings["invoke_target"] = round((time.perf_counter() - started) * 1000, 3)
            message = f"{tool.name} is temporarily unavailable. Tell the user and do not retry more than once."
            return GatewayResult(
                _error("target_failed", message),
                True,
                "allow",
                decision.determining_policies,
                timings,
            )
        timings["invoke_target"] = round((time.perf_counter() - started) * 1000, 3)
        return GatewayResult(payload, False, "allow", decision.determining_policies, timings)
