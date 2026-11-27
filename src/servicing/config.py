"""Settings, read once from the environment.

`SERVICING_ENV=local` is a sandbox. In that mode the process refuses to start unless
the AWS endpoint is the emulator and the credentials are the dummy pair, and it refuses
the two settings that need real AWS (the Bedrock model and Bedrock Guardrails). A
misconfigured local stack fails at start-up instead of reaching an AWS account.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

LOCAL_ENDPOINT = re.compile(r"^http://(localhost|127\.0\.0\.1|floci):\d{2,5}$")


class ConfigError(RuntimeError):
    pass


def _env(name: str, default: str | None = None) -> str:
    value = os.environ.get(name, default)
    if value is None or value == "":
        raise ConfigError(f"{name} is not set")
    return value


def _choice(name: str, default: str, allowed: set[str]) -> str:
    value = os.environ.get(name, default)
    if value not in allowed:
        raise ConfigError(f"{name} must be one of {sorted(allowed)}, got {value!r}")
    return value


def check_sandbox(environment: str) -> None:
    """Refuse to run a local process that could reach real AWS."""
    if environment != "local":
        return
    endpoint = os.environ.get("AWS_ENDPOINT_URL", "")
    if not LOCAL_ENDPOINT.fullmatch(endpoint):
        raise ConfigError(f"SERVICING_ENV=local needs AWS_ENDPOINT_URL to be the emulator, got {endpoint!r}")
    if os.environ.get("AWS_ACCESS_KEY_ID") != "test" or os.environ.get("AWS_SECRET_ACCESS_KEY") != "test":
        raise ConfigError("SERVICING_ENV=local needs the dummy credentials test/test")
    for name in (
        "AWS_PROFILE",
        "AWS_SESSION_TOKEN",
        "AWS_ROLE_ARN",
        "AWS_WEB_IDENTITY_TOKEN_FILE",
    ):
        if os.environ.get(name):
            raise ConfigError(f"SERVICING_ENV=local must not have {name} set")


@dataclass(frozen=True)
class IdentitySettings:
    discovery_url: str
    allowed_audiences: list[str]

    @classmethod
    def from_env(cls) -> IdentitySettings:
        audiences = [item.strip() for item in _env("OIDC_ALLOWED_AUDIENCES").split(",") if item.strip()]
        return cls(discovery_url=_env("OIDC_DISCOVERY_URL"), allowed_audiences=audiences)


@dataclass(frozen=True)
class TraceSettings:
    exporter: str
    file: Path | None

    @classmethod
    def from_env(cls) -> TraceSettings:
        exporter = _choice("TRACE_EXPORTER", "none", {"jsonl", "otlp", "none"})
        file = os.environ.get("TRACE_FILE")
        if exporter == "jsonl" and not file:
            raise ConfigError("TRACE_EXPORTER=jsonl needs TRACE_FILE")
        return cls(exporter=exporter, file=Path(file) if file else None)


@dataclass(frozen=True)
class AgentSettings:
    environment: str
    model: str
    bedrock_model_id: str
    gateway_url: str
    identity: IdentitySettings
    guardrail_backend: str
    guardrail_definition: Path
    guardrail_id: str
    guardrail_version: str
    memory_id: str
    memory_records_backend: str
    memory_records_table: str
    audit_table: str
    trace: TraceSettings
    max_turns: int
    max_total_tokens: int
    time_budget_seconds: float
    history_turns: int

    @classmethod
    def from_env(cls) -> AgentSettings:
        environment = _choice("SERVICING_ENV", "aws", {"local", "aws"})
        check_sandbox(environment)
        model = _choice("AGENT_MODEL", "bedrock", {"bedrock", "scripted"})
        guardrail_backend = _choice("GUARDRAIL_BACKEND", "bedrock", {"bedrock", "local"})
        records_backend = _choice("MEMORY_RECORDS_BACKEND", "agentcore", {"agentcore", "dynamodb"})
        if environment == "local" and (model == "bedrock" or guardrail_backend == "bedrock"):
            raise ConfigError("SERVICING_ENV=local cannot use AGENT_MODEL=bedrock or GUARDRAIL_BACKEND=bedrock")
        return cls(
            environment=environment,
            model=model,
            bedrock_model_id=os.environ.get("BEDROCK_MODEL_ID", ""),
            gateway_url=_env("GATEWAY_URL"),
            identity=IdentitySettings.from_env(),
            guardrail_backend=guardrail_backend,
            guardrail_definition=Path(_env("GUARDRAIL_DEFINITION", "guardrail/guardrail.json")),
            guardrail_id=os.environ.get("GUARDRAIL_ID", ""),
            guardrail_version=os.environ.get("GUARDRAIL_VERSION", ""),
            memory_id=_env("MEMORY_ID"),
            memory_records_backend=records_backend,
            memory_records_table=os.environ.get("MEMORY_RECORDS_TABLE", ""),
            audit_table=_env("AUDIT_TABLE"),
            trace=TraceSettings.from_env(),
            max_turns=int(_env("AGENT_MAX_TURNS", "8")),
            max_total_tokens=int(_env("AGENT_MAX_TOTAL_TOKENS", "20000")),
            time_budget_seconds=float(_env("AGENT_TIME_BUDGET_SECONDS", "30")),
            history_turns=int(_env("AGENT_HISTORY_TURNS", "6")),
        )


@dataclass(frozen=True)
class GatewaySettings:
    environment: str
    gateway_arn: str
    policy_dir: Path
    toolspec_dir: Path
    target_functions: dict[str, str]
    identity: IdentitySettings
    trace: TraceSettings

    @classmethod
    def from_env(cls) -> GatewaySettings:
        environment = _choice("SERVICING_ENV", "local", {"local"})
        check_sandbox(environment)
        targets = json.loads(_env("GATEWAY_TARGET_FUNCTIONS"))
        if not isinstance(targets, dict) or not all(isinstance(value, str) for value in targets.values()):
            raise ConfigError("GATEWAY_TARGET_FUNCTIONS must be a JSON object of target name to function name")
        return cls(
            environment=environment,
            gateway_arn=_env("GATEWAY_ARN"),
            policy_dir=Path(_env("POLICY_DIR", "policy")),
            toolspec_dir=Path(_env("TOOLSPEC_DIR", "toolspec")),
            target_functions=targets,
            identity=IdentitySettings.from_env(),
            trace=TraceSettings.from_env(),
        )
