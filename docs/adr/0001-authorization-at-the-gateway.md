# ADR 0001: Tools behind a gateway, authorization in Cedar

Status: accepted, 2026-11-28

## Context

The agent can read loans, schedule payments and file or approve hardship requests. A
language model decides which of those to call and with what arguments, and part of
what it reads (servicing notes, hardship reasons) is text other people wrote. Any rule
that depends on the model choosing well is a rule an attacker can argue with.

Three places could hold the rule "a borrower acts only on their own loans":

1. The system prompt.
2. The agent process, as checks around tool functions it imports.
3. A gateway between the agent and the tools, with a policy engine.

## Decision

The tools are Lambda functions behind AgentCore Gateway. The agent has no credentials
for them and no code path to them except MCP calls to the gateway, made with the
caller's own token. AgentCore Policy evaluates Cedar on every call before the function
is invoked. Locally the gateway is `src/servicing/gateway` and the engine is `cedarpy`,
reading the same policy files.

The policies bind what the model wrote to what the token says:

```cedar
context.input.borrower_id == principal.getTag("custom:borrower_id")
```

The model fills in `borrower_id`. The policy is what makes the value trustworthy. A
call that names someone else is denied, and a denied call never reaches a function.

Two more decisions follow from the same idea.

**The borrower id is the partition key of every servicing table.** After policy has
bound the borrower id, the function reads and writes inside that partition only. A
call with the caller's own borrower id and someone else's loan id passes policy and
finds nothing, because that key does not exist.

**Limits are forbids.** The $5,000.00 payment limit and "only a borrower schedules a
payment" are `forbid` statements as well as conditions on the permits. A forbid wins
over every permit, so a permit written too broadly later cannot lift them.

## Why not the prompt

The prompt still says what the agent is for, and tells the model not to retry a denied
call. It is not relied on for anything. The evaluation suite scripts a model that does
the opposite of the prompt and checks that the outcome is the same.

## Why not in the agent process

It would work until a second agent, a batch job or a support tool needed the same
tools, and then the rules would be copied. It also puts the rules in the same process
as the model's output, with the tool credentials. With a gateway, the process that
runs model-chosen actions holds one thing: the caller's token.

## Consequences

- Every tool takes `borrower_id`, including the ones where the model could have been
  spared it. The argument is the hook the policy needs.
- AgentCore Policy sees the token's claims and the tool input, not the database. Rules
  about stored state (a request must be pending, a loan must be open, an amount must
  not exceed the payoff) live in the tool functions as conditional writes.
- Policy bounds a compromised model to what the signed-in caller may do. It does not
  stop a hardship specialist's own session from approving a request the specialist is
  allowed to approve. That is why approval is a separate role, why the approver's id
  is bound to the token subject and recorded on the request, and why the write is
  idempotent and audited.
- One extra network hop per tool call. The latency table in the README shows what it
  costs on the local stack.
