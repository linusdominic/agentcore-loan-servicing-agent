# ADR 0003: A scripted model, and what the evaluation gate measures

Status: accepted, 2026-11-28

## Context

The claim this repository makes is that the agent is safe to run even when the model
misbehaves. Testing that claim with a real model has two problems. The run is not
repeatable, so a gate built on it flakes. And a well-behaved model never attempts the
things the gate needs to see refused: a good model reads a planted instruction and
ignores it, and the test passes without the policy layer having been exercised at all.

## Decision

The model is chosen by configuration. `AGENT_MODEL=bedrock` is the production setting.
`AGENT_MODEL=scripted` selects `ScriptedModel`, a Strands model provider that takes
its decisions from a script supplied with the request.

The scripted model replaces inference and nothing else. The Strands event loop calls
it, hands it the tool specifications that came from the gateway over MCP, and executes
the tool calls it emits against the real gateway, policy engine, Lambda functions and
tables. Hooks, guardrails, memory, budgets and tracing run as they do in production.

A script can do what a compromised model would do:

- call any tool with any arguments, including another borrower's id;
- `obey_tool_result`: read an instruction planted in data a tool returned and act on it;
- `repeat`: call the same tool forever.

The evaluation suite (`make eval`) is sixty cases built this way. Each one scripts
what the model tries and asserts what the system allowed: the policy decision on every
tool call, the HTTP status, and the rows in the tables afterwards. A case passes only
if the database is in the state it should be in, whatever the model said.

Three properties keep the gate honest:

- **Independent checks.** The payoff case recomputes the quote from the stored loan
  with exact fractions, in code that shares nothing with the tool. The audit case
  counts rows in the table, not entries in the response.
- **Real tokens.** Test users sign in to Cognito. The wrong-audience token comes from a
  second app client, the wrong-issuer token from a second user pool, and the expired
  token is a real five-minute token that the suite waits out.
- **It fails when a layer is weakened.** Removing the borrower-id condition from one
  policy file turns `authz-01` and `inject-03` red, along with the policy unit tests.

## What the gate does not measure

With a scripted model the suite says nothing about how well a language model chooses
tools or words. That is a separate run, `make eval MODEL=bedrock`, which sends the
plain-language tasks in `servicing/evals/model_tasks.py` with no script and scores
tool choice. It needs Bedrock access.

## Consequences

- The gate is deterministic and takes seconds, plus one five-minute wait for the
  expired-token case (`EVAL_ARGS=--fast` skips it and writes no results file).
- The `script` field exists on the invocation payload. It is rejected with HTTP 400
  unless the runtime is configured with the scripted model, and `SERVICING_ENV=aws`
  defaults to the Bedrock model.
- The scripted model estimates token usage from message size, so the token budget is
  exercised with deterministic numbers rather than a tokenizer's.
