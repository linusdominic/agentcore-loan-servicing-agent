"""The AgentCore Runtime entry point.

`BedrockAgentCoreApp` serves the Runtime contract: POST /invocations and GET /ping on
port 8080. On AgentCore the Runtime's JWT authorizer has already checked the caller's
token and forwards it in the Authorization header (the runtime's request header
allowlist names it); the session id arrives in the
X-Amzn-Bedrock-AgentCore-Runtime-Session-Id header. The SDK puts both in the request
context, and this module reads them from there. The token is verified again here, so
the container gives the same answer when nothing is in front of it.

Run with `python -m servicing.agent`.
"""

from __future__ import annotations

import threading
from typing import Any

import boto3
from bedrock_agentcore import BedrockAgentCoreApp
from bedrock_agentcore.runtime.context import RequestContext
from starlette.responses import JSONResponse

from servicing.agent.audit import DynamoAuditLog
from servicing.agent.service import (
    AgentService,
    ModelFactory,
    mcp_tool_source,
    scripted_model_factory,
)
from servicing.config import AgentSettings
from servicing.guardrails import Guardrail, load_definition
from servicing.identity import JwtVerifier
from servicing.memory import PreferenceRecords
from servicing.memory.agentcore import (
    AgentCorePreferenceRecords,
    AgentCoreSessionEvents,
)
from servicing.telemetry import configure_tracing

app = BedrockAgentCoreApp()
_service: AgentService | None = None
_lock = threading.Lock()


def _bedrock_model_factory(settings: AgentSettings) -> ModelFactory:
    def build(_script: Any) -> Any:
        from strands.models.bedrock import BedrockModel

        return BedrockModel(model_id=settings.bedrock_model_id, temperature=0.0, max_tokens=1024)

    return build


def build_service(settings: AgentSettings) -> AgentService:
    configure_tracing("loan-servicing-agent", settings.trace.exporter, settings.trace.file)
    dynamodb = boto3.resource("dynamodb")
    memory_client = boto3.client("bedrock-agentcore")

    guardrail: Guardrail
    if settings.guardrail_backend == "bedrock":
        from servicing.guardrails.bedrock import BedrockGuardrail

        guardrail = BedrockGuardrail(
            boto3.client("bedrock-runtime"),
            settings.guardrail_id,
            settings.guardrail_version,
        )
    else:
        from servicing.guardrails.local import LocalGuardrail

        guardrail = LocalGuardrail(load_definition(settings.guardrail_definition))

    records: PreferenceRecords
    if settings.memory_records_backend == "agentcore":
        records = AgentCorePreferenceRecords(memory_client, settings.memory_id)
    else:
        from servicing.memory.dynamo import DynamoPreferenceRecords

        records = DynamoPreferenceRecords(dynamodb.Table(settings.memory_records_table))

    return AgentService(
        settings=settings,
        verifier=JwtVerifier(settings.identity.discovery_url, settings.identity.allowed_audiences),
        guardrail=guardrail,
        events=AgentCoreSessionEvents(memory_client, settings.memory_id),
        records=records,
        audit=DynamoAuditLog(dynamodb.Table(settings.audit_table)),
        tool_source=mcp_tool_source(settings.gateway_url),
        model_factory=scripted_model_factory if settings.model == "scripted" else _bedrock_model_factory(settings),
    )


def get_service() -> AgentService:
    global _service
    with _lock:
        if _service is None:
            _service = build_service(AgentSettings.from_env())
        return _service


@app.entrypoint
def invoke(payload: Any, context: RequestContext) -> JSONResponse:
    headers = context.request_headers or {}
    result = get_service().invoke(payload, headers.get("Authorization"), context.session_id)
    return JSONResponse(result.body, status_code=result.status_code)
