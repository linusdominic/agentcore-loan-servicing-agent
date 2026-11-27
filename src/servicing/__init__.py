"""Loan-servicing agent for Wren Street Lending (a fictional lender).

Subpackages:
    tools      Lambda handlers behind the gateway. Standard library and boto3 only.
    policy     Cedar policy loading, schema generation and evaluation.
    identity   JWT verification against an OIDC issuer.
    guardrails Guardrail definition and its two engines.
    memory     Short-term events and long-term preference records.
    telemetry  OpenTelemetry setup and the JSON-lines exporter.
    gateway    The MCP tool gateway used on the local stack.
    agent      The agent runtime (Strands agent behind BedrockAgentCoreApp).
    evals      Seed data, the demo and the evaluation gate.
"""
