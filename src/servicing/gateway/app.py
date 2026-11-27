"""MCP over streamable HTTP in front of `ToolGateway`.

Requests without a valid token are answered 401 by the ASGI middleware, before any MCP
handling, so an unauthenticated caller cannot list tools, let alone call one.

Run with `python -m servicing.gateway`.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any

import anyio.to_thread
import boto3
import mcp_types as types
from mcp.server.context import ServerRequestContext
from mcp.server.lowlevel import Server
from mcp.server.transport_security import TransportSecuritySettings
from opentelemetry import trace
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from servicing.config import GatewaySettings
from servicing.gateway.core import LambdaInvoker, TargetInvoker, ToolGateway
from servicing.identity import AuthError, JwtVerifier, Principal, bearer_token
from servicing.policy import PolicyEngine, load_policies
from servicing.telemetry import configure_tracing
from servicing.toolspec import load_toolspecs

MCP_PATH = "/mcp"
HEALTH_PATH = "/healthz"


def _log(record: dict[str, Any]) -> None:
    print(json.dumps({"ts": round(time.time(), 3), **record}), file=sys.stdout, flush=True)


class AuthMiddleware:
    """Verify the bearer token on every request except the health check."""

    def __init__(self, app: ASGIApp, verifier: JwtVerifier) -> None:
        self._app = app
        self._verifier = verifier
        self._tracer = trace.get_tracer("servicing.gateway")

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] == HEALTH_PATH:
            await self._app(scope, receive, send)
            return
        headers = {name.decode("latin-1").lower(): value.decode("latin-1") for name, value in scope["headers"]}
        with self._tracer.start_as_current_span("gateway.authenticate") as span:
            try:
                principal = await anyio.to_thread.run_sync(
                    self._verifier.verify, bearer_token(headers.get("authorization"))
                )
            except AuthError as refused:
                span.set_attribute("auth.outcome", refused.reason)
                _log({"event": "authentication_failed", "reason": refused.reason})
                response = JSONResponse(
                    {"error": "unauthenticated", "reason": refused.reason},
                    status_code=401,
                    headers={"WWW-Authenticate": 'Bearer error="invalid_token"'},
                )
                await response(scope, receive, send)
                return
            span.set_attribute("auth.outcome", "ok")
        scope.setdefault("state", {})["principal"] = principal
        await self._app(scope, receive, send)


def _principal(ctx: ServerRequestContext[Any, Any]) -> Principal:
    request: Request | None = ctx.request
    principal = getattr(request.state, "principal", None) if request is not None else None
    if not isinstance(principal, Principal):
        raise RuntimeError("request reached a tool handler without a verified principal")
    return principal


def build_app(gateway: ToolGateway, verifier: JwtVerifier) -> Starlette:
    tracer = trace.get_tracer("servicing.gateway")

    async def list_tools(
        ctx: ServerRequestContext[Any, Any], params: types.PaginatedRequestParams | None
    ) -> types.ListToolsResult:
        _principal(ctx)
        return types.ListToolsResult(
            tools=[
                types.Tool(
                    name=tool.qualified_name,
                    description=tool.description,
                    input_schema=tool.input_schema,
                )
                for tool in gateway.tools
            ]
        )

    async def call_tool(
        ctx: ServerRequestContext[Any, Any], params: types.CallToolRequestParams
    ) -> types.CallToolResult:
        principal = _principal(ctx)
        with tracer.start_as_current_span("gateway.tool_call") as span:
            span.set_attribute("tool.name", params.name)
            span.set_attribute("enduser.id", principal.subject)
            result = await anyio.to_thread.run_sync(gateway.call, principal, params.name, params.arguments)
            span.set_attribute("policy.decision", result.decision)
            span.set_attribute("policy.determining", list(result.policies))
            for stage, milliseconds in result.timings_ms.items():
                span.set_attribute(f"gateway.{stage}_ms", milliseconds)
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=result.text)],
            is_error=result.is_error,
        )

    async def health(_: Request) -> JSONResponse:
        return JSONResponse({"status": "ok", "tools": len(gateway.tools)})

    server: Server[Any] = Server(
        "loan-servicing-gateway",
        version="1",
        on_list_tools=list_tools,
        on_call_tool=call_tool,
    )
    app = server.streamable_http_app(
        streamable_http_path=MCP_PATH,
        json_response=True,
        stateless_http=True,
        host="0.0.0.0",  # noqa: S104 - inside a container; the compose file publishes it on loopback only
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
        custom_starlette_routes=[Route(HEALTH_PATH, health, methods=["GET"])],
    )
    app.add_middleware(AuthMiddleware, verifier=verifier)
    return app


def create_app(settings: GatewaySettings | None = None, invoker: TargetInvoker | None = None) -> Starlette:
    settings = settings or GatewaySettings.from_env()
    configure_tracing("loan-servicing-gateway", settings.trace.exporter, settings.trace.file)
    tools = load_toolspecs(settings.toolspec_dir)
    missing = {tool.target for tool in tools} - set(settings.target_functions)
    if missing:
        raise RuntimeError(f"no function configured for targets {sorted(missing)}")
    engine = PolicyEngine(
        load_policies(settings.policy_dir, settings.gateway_arn),
        tools,
        settings.gateway_arn,
    )
    invoker = invoker or LambdaInvoker(
        boto3.client("lambda"),
        settings.target_functions,
        gateway_id=settings.gateway_arn.rsplit("/", 1)[-1],
    )
    verifier = JwtVerifier(settings.identity.discovery_url, settings.identity.allowed_audiences)
    _log(
        {
            "event": "started",
            "tools": len(tools),
            "policies": engine.policy_names,
            "policy_dir": str(Path(settings.policy_dir)),
        }
    )
    return build_app(ToolGateway(tools, engine, invoker, log=_log), verifier)
