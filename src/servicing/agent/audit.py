"""The audit record written for every tool call the model makes.

One record per tool call, written by a hook after the call returns, whatever the
outcome: who asked (from the verified token, never from the model), which tool, a
digest of the arguments, what the policy layer decided and how the call ended. The
arguments themselves are not stored; the digest is enough to match a record to a
gateway log line or a trace span without copying personal data into another table.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any, Protocol

from strands.hooks import AfterToolCallEvent, HookProvider, HookRegistry

from servicing.gateway.core import arguments_hash
from servicing.identity import Principal

# How a policy denial reads when it does not arrive as structured JSON.
DENIAL_TEXT = re.compile(r"policy_denied|denied\b.*\bpolic|not allowed\b.*\bpolic", re.IGNORECASE)
GATEWAY_REFUSALS = frozenset({"unknown_tool", "invalid_arguments"})


@dataclass(frozen=True)
class ToolCall:
    tool_use_id: str
    tool: str
    arguments_sha256: str
    decision: str  # allow, deny, not_evaluated, or runtime_scoped for tools inside the runtime
    status: str  # ok, denied, or error:<code>
    duration_ms: float


class AuditLog(Protocol):
    def record(self, entry: dict[str, Any]) -> None: ...


class DynamoAuditLog:
    """Append-only: a record is never overwritten. pk session_id, sk entry_id."""

    def __init__(self, table: Any) -> None:
        self._table = table

    def record(self, entry: dict[str, Any]) -> None:
        try:
            self._table.put_item(Item=entry, ConditionExpression="attribute_not_exists(entry_id)")
        except self._table.meta.client.exceptions.ConditionalCheckFailedException:
            return  # the same call recorded twice is one record


def classify(result: dict[str, Any], runtime_tool: bool) -> tuple[str, str]:
    """(policy decision, result status) for a tool result."""
    text = " ".join(item["text"] for item in result.get("content", []) if isinstance(item, dict) and "text" in item)
    failed = result.get("status") == "error"
    code: str | None = None
    try:
        parsed = json.loads(text)
        error = parsed.get("error") if isinstance(parsed, dict) else None
        if isinstance(error, dict) and isinstance(error.get("code"), str):
            code = error["code"]
    except json.JSONDecodeError:
        pass

    if runtime_tool:
        return (
            "runtime_scoped",
            f"error:{code or 'tool_failed'}" if failed or code else "ok",
        )
    if code == "policy_denied" or (code is None and failed and DENIAL_TEXT.search(text)):
        return "deny", "denied"
    if failed and (code in GATEWAY_REFUSALS or code is None):
        return "not_evaluated", f"error:{code or 'tool_failed'}"
    return "allow", f"error:{code}" if code else "ok"


class ToolAuditHook(HookProvider):
    def __init__(
        self,
        audit: AuditLog,
        principal: Principal,
        session_id: str,
        request_id: str,
        runtime_tools: frozenset[str],
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._audit = audit
        self._principal = principal
        self._session_id = session_id
        self._request_id = request_id
        self._runtime_tools = runtime_tools
        self._now = now
        self.calls: list[ToolCall] = []

    def register_hooks(self, registry: HookRegistry, **kwargs: Any) -> None:
        registry.add_callback(AfterToolCallEvent, self._after_tool_call)

    def _after_tool_call(self, event: AfterToolCallEvent) -> None:
        tool = str(event.tool_use.get("name", ""))
        decision, status = classify(dict(event.result), tool in self._runtime_tools)
        call = ToolCall(
            tool_use_id=str(event.tool_use.get("toolUseId", "")),
            tool=tool,
            arguments_sha256=arguments_hash(event.tool_use.get("input", {})),
            decision=decision,
            status=status,
            duration_ms=round((event.duration or 0.0) * 1000, 3),
        )
        self._audit.record(
            {
                "session_id": self._session_id,
                "entry_id": f"{self._request_id}#{call.tool_use_id}",
                "request_id": self._request_id,
                "recorded_at": self._now().isoformat(timespec="milliseconds"),
                "principal_subject": self._principal.subject,
                "principal_role": self._principal.role,
                "principal_borrower_id": self._principal.borrower_id or "-",
                "tool": call.tool,
                "arguments_sha256": call.arguments_sha256,
                "policy_decision": call.decision,
                "result_status": call.status,
                "duration_ms": str(call.duration_ms),
            }
        )
        self.calls.append(call)

    def summary(self) -> list[dict[str, Any]]:
        return [asdict(call) for call in self.calls]
