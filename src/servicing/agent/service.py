"""One agent invocation, start to finish.

    1. verify the caller's token                       401 if there is no valid identity
    2. guardrail on the input                          masks PII; a blocked topic ends here
    3. load memory for the caller's actor id           preferences and this session's turns
    4. open the tool gateway with the caller's token   tools arrive over MCP
    5. run the Strands event loop                      under a step, token and time budget
    6. guardrail on the output
    7. save the turn to short-term memory

The model sees the prompt only after step 2 and the user sees its answer only after
step 6. The caller's identity comes from the token in steps 1 and 4 and from nowhere
else. The token itself is never placed in the prompt.
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from typing import Any

from opentelemetry import trace
from strands import Agent, tool
from strands.models import Model
from strands.tools.mcp import MCPClient

from servicing.agent.audit import AuditLog, ToolAuditHook
from servicing.agent.prompts import system_prompt
from servicing.agent.scripted import ScriptedModel, ScriptError
from servicing.config import AgentSettings
from servicing.guardrails import Guardrail, GuardrailResult
from servicing.identity import AuthError, JwtVerifier, bearer_token
from servicing.memory import (
    MemoryError,
    PreferenceRecords,
    SessionEvents,
    Turn,
    actor_id_for,
)
from servicing.memory.namespace import SESSION_ID

MAX_PROMPT_CHARS = 4000
RUNTIME_TOOLS = frozenset({"remember_preference", "recall_preferences"})

STOP_REASONS = {
    "end_turn": "end_turn",
    "limit_turns": "step_limit",
    "limit_total_tokens": "token_budget",
    "limit_output_tokens": "token_budget",
    "cancelled": "time_budget",
}
STOP_MESSAGES = {
    "step_limit": (
        "I stopped because this request needed more steps than I am allowed to take. Please ask again in smaller parts."
    ),
    "token_budget": "I stopped because this request used up its budget. Please ask again in smaller parts.",
    "time_budget": "I stopped because this request took too long. Please try again.",
}

ToolSource = Callable[[str], AbstractContextManager[list[Any]]]
ModelFactory = Callable[[Any], Model]


@dataclass(frozen=True)
class Invocation:
    status_code: int
    body: dict[str, Any]


def _guardrail_summary(result: GuardrailResult | None) -> dict[str, Any] | None:
    if result is None:
        return None
    return {
        "action": result.action,
        "findings": [finding.as_dict() for finding in result.findings],
    }


def _text_of(message: Any) -> str:
    if not isinstance(message, dict) or message.get("role") != "assistant":
        return ""
    return "".join(block["text"] for block in message.get("content", []) if "text" in block).strip()


def mcp_tool_source(gateway_url: str) -> ToolSource:
    """Tools from the gateway, over MCP, with the caller's own token on every request."""

    @contextmanager
    def open_tools(token: str) -> Iterator[list[Any]]:
        client = MCPClient(
            url=gateway_url,
            headers={"Authorization": f"Bearer {token}"},
            startup_timeout=15,
        )
        with client:
            yield list(client.list_tools_sync())

    return open_tools


def scripted_model_factory(script: Any) -> Model:
    return ScriptedModel(script if script is not None else [{"say": "No script was supplied with this request."}])


class AgentService:
    def __init__(
        self,
        settings: AgentSettings,
        verifier: JwtVerifier,
        guardrail: Guardrail,
        events: SessionEvents,
        records: PreferenceRecords,
        audit: AuditLog,
        tool_source: ToolSource,
        model_factory: ModelFactory,
    ) -> None:
        self._settings = settings
        self._verifier = verifier
        self._guardrail = guardrail
        self._events = events
        self._records = records
        self._audit = audit
        self._tool_source = tool_source
        self._model_factory = model_factory
        self._tracer = trace.get_tracer("servicing.agent")

    # --- tools that live in the runtime ---------------------------------------------

    def _memory_tools(self, actor_id: str) -> list[Any]:
        """Preference tools bound to the caller's actor id.

        They take no actor, borrower or namespace argument, so there is nothing a model
        could set to read or write another borrower's memory.
        """
        records = self._records

        @tool
        def remember_preference(key: str, value: str) -> dict[str, Any]:
            """Remember a preference the user stated, for future sessions.

            Args:
                key: contact_channel (email, sms, phone or mail), payment_day (1 to 28) or language
                    (for example en or es-US).
                value: The value the user asked for.
            """
            try:
                records.put(actor_id, key, value)
            except MemoryError as refused:
                error = {"error": {"code": "invalid_preference", "message": str(refused)}}
                return {"status": "error", "content": [{"text": json.dumps(error)}]}
            return {"status": "success", "content": [{"text": json.dumps({"saved": {key: value}})}]}

        @tool
        def recall_preferences() -> dict[str, Any]:
            """List the preferences this user has asked us to remember."""
            return {"status": "success", "content": [{"text": json.dumps({"preferences": records.all(actor_id)})}]}

        return [remember_preference, recall_preferences]

    # --- the invocation -------------------------------------------------------------

    def invoke(self, payload: Any, authorization: str | None, session_id: str | None) -> Invocation:
        started = time.perf_counter()
        request_id = uuid.uuid4().hex
        with self._tracer.start_as_current_span("runtime.invocation") as span:
            span.set_attribute("servicing.request_id", request_id)
            invocation = self._invoke(payload, authorization, session_id, request_id, span)
            span.set_attribute("http.response.status_code", invocation.status_code)
        invocation.body["request_id"] = request_id
        invocation.body["latency_ms"] = round((time.perf_counter() - started) * 1000, 1)
        return invocation

    def _invoke(
        self,
        payload: Any,
        authorization: str | None,
        session_id: str | None,
        request_id: str,
        span: trace.Span,
    ) -> Invocation:
        # 1. identity
        with self._tracer.start_as_current_span("runtime.verify_identity"):
            try:
                token = bearer_token(authorization)
                principal = self._verifier.verify(token)
            except AuthError as refused:
                return Invocation(401, {"error": "unauthenticated", "reason": refused.reason})
        span.set_attribute("enduser.id", principal.subject)

        if not isinstance(payload, dict) or not isinstance(payload.get("prompt"), str) or not payload["prompt"].strip():
            return Invocation(
                400,
                {"error": "invalid_request", "reason": "prompt must be non-empty text"},
            )
        if len(payload["prompt"]) > MAX_PROMPT_CHARS:
            return Invocation(
                400,
                {
                    "error": "invalid_request",
                    "reason": f"prompt is longer than {MAX_PROMPT_CHARS} characters",
                },
            )
        script = payload.get("script")
        if script is not None and self._settings.model != "scripted":
            return Invocation(
                400,
                {
                    "error": "invalid_request",
                    "reason": "script is only accepted by the scripted model",
                },
            )
        session_id = session_id or payload.get("session_id") or uuid.uuid4().hex
        if not isinstance(session_id, str) or not SESSION_ID.fullmatch(session_id):
            return Invocation(
                400,
                {
                    "error": "invalid_request",
                    "reason": "session id must be 8 to 100 letters, digits, - or _",
                },
            )
        span.set_attribute("session.id", session_id)
        try:
            model = self._model_factory(script)
        except ScriptError as invalid:
            return Invocation(400, {"error": "invalid_request", "reason": f"script: {invalid}"})
        actor_id = actor_id_for(principal)
        body: dict[str, Any] = {"session_id": session_id, "model": self._settings.model}

        # 2. guardrail on the input
        with self._tracer.start_as_current_span("runtime.guardrail_input"):
            guarded_input = self._guardrail.apply(payload["prompt"], "INPUT")
        if guarded_input.blocked:
            body.update(
                output=guarded_input.text,
                stop_reason="guardrail_blocked",
                tool_calls=[],
                guardrail={"input": _guardrail_summary(guarded_input), "output": None},
            )
            return Invocation(200, body)

        # 3. memory
        with self._tracer.start_as_current_span("runtime.load_memory"):
            preferences = self._records.all(actor_id)
            history = self._events.recent(actor_id, session_id, self._settings.history_turns)

        audit_hook = ToolAuditHook(self._audit, principal, session_id, request_id, RUNTIME_TOOLS)
        deadline = threading.Event()
        timer = threading.Timer(self._settings.time_budget_seconds, deadline.set)
        timer.daemon = True
        try:
            # 4. tools from the gateway, with the caller's token
            with self._tool_source(token) as gateway_tools:
                agent = Agent(
                    model=model,
                    tools=[*gateway_tools, *self._memory_tools(actor_id)],
                    system_prompt=system_prompt(principal, preferences),
                    messages=[{"role": turn.role, "content": [{"text": turn.text}]} for turn in history],
                    hooks=[audit_hook],
                    callback_handler=None,
                    name="loan-servicing-agent",
                    trace_attributes={
                        "session.id": session_id,
                        "enduser.id": principal.subject,
                        "servicing.request_id": request_id,
                    },
                )
                # 5. the event loop, under its budgets
                timer.start()
                result = agent(
                    guarded_input.text,
                    limits={
                        "turns": self._settings.max_turns,
                        "total_tokens": self._settings.max_total_tokens,
                    },
                    cancel_signal=deadline,
                )
        except Exception as failure:
            if audit_hook.calls:
                raise
            body.update(error="tool_gateway_unavailable", reason=type(failure).__name__)
            return Invocation(502, body)
        finally:
            timer.cancel()

        stop_reason = STOP_REASONS.get(result.stop_reason, str(result.stop_reason))
        answer = _text_of(result.message) if stop_reason == "end_turn" else STOP_MESSAGES.get(stop_reason, "")

        # 6. guardrail on the output
        with self._tracer.start_as_current_span("runtime.guardrail_output"):
            guarded_output = self._guardrail.apply(answer, "OUTPUT") if answer else None
        if guarded_output is not None:
            answer = guarded_output.text
            if guarded_output.blocked:
                stop_reason = "guardrail_blocked"

        # 7. short-term memory: what the model was shown and what the user was told
        with self._tracer.start_as_current_span("runtime.save_memory"):
            self._events.append(
                actor_id,
                session_id,
                [
                    Turn("user", guarded_input.text),
                    Turn("assistant", answer or "(no answer)"),
                ],
            )

        usage = result.metrics.accumulated_usage
        body.update(
            output=answer,
            stop_reason=stop_reason,
            tool_calls=audit_hook.summary(),
            guardrail={
                "input": _guardrail_summary(guarded_input),
                "output": _guardrail_summary(guarded_output),
            },
            memory={
                "actor_id": actor_id,
                "prior_turns": len(history),
                "preferences": preferences,
            },
            usage={
                "turns": result.metrics.cycle_count,
                "input_tokens": usage.get("inputTokens", 0),
                "output_tokens": usage.get("outputTokens", 0),
                "total_tokens": usage.get("totalTokens", 0),
            },
            limits={
                "max_turns": self._settings.max_turns,
                "max_total_tokens": self._settings.max_total_tokens,
                "time_budget_seconds": self._settings.time_budget_seconds,
            },
        )
        return Invocation(200, body)
