# The agent runtime image. AgentCore Runtime runs this container (linux/arm64) and
# calls POST /invocations and GET /ping on port 8080. The local stack runs the same
# image for the agent and, with a different command, for the tool gateway.

FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.13.6 /uv /usr/local/bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/app/.venv \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

# Dependencies first, from the lock file, so they are cached apart from the source.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY README.md ./
COPY src ./src
COPY policy ./policy
COPY toolspec ./toolspec
COPY guardrail ./guardrail
RUN uv sync --frozen --no-dev

RUN useradd --system --uid 10001 --no-create-home agent \
    && mkdir -p /traces \
    && chown agent /traces
USER agent

ENV PATH="/app/.venv/bin:$PATH" \
    GUARDRAIL_DEFINITION=/app/guardrail/guardrail.json \
    POLICY_DIR=/app/policy \
    TOOLSPEC_DIR=/app/toolspec

EXPOSE 8080
CMD ["python", "-m", "servicing.agent"]
