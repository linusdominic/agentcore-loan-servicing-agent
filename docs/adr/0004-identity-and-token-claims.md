# ADR 0004: Cognito ID tokens, and identity that the model never handles

Status: accepted, 2026-11-28

## Context

Every decision the policy layer makes starts from who is calling. Three questions had
to be settled: which token callers present, how the gateway learns the caller's
identity when the request comes through an agent, and where memory and audit get the
identity from.

## Decision

**Callers present a Cognito ID token.** The user pool has two custom attributes,
`custom:role` and `custom:borrower_id`, set by an administrator when the user is
created. They appear as claims in the ID token. The app client lists them as readable
and not writable, so a signed-in user cannot change their own role or borrower id.
The runtime's and the gateway's JWT authorizers take the pool's discovery URL and
accept the app client id as the audience.

The alternative is an access token with the same two claims added by a pre token
generation trigger. That is the better fit when the API is shared with other clients
or needs OAuth scopes. It adds a Lambda function to the sign-in path and a feature
tier to the user pool. With one client and no scopes, the ID token carries the same
facts with fewer moving parts.

**The caller's token travels with the request, unchanged.** The Runtime validates it
and forwards the Authorization header to the container (the runtime's request header
allowlist names it). The agent opens its MCP session to the gateway with that same
token. The gateway validates it again and builds the Cedar principal from its claims.
The agent has no token of its own that could act for a user, so there is nothing for a
prompt injection to borrow.

**The model never sees the token and is never the source of identity.** The system
prompt tells the model the caller's role and borrower id so that it can fill in tool
arguments, but nothing downstream trusts what it fills in: policy compares the
arguments to the token (ADR 0001).

**Memory and audit take identity from the verified token.** The memory actor id is
derived from the principal in `servicing/memory/namespace.py`. The preference tools
inside the runtime take a key and a value and nothing that names a borrower. The audit
hook records the token's subject, role and borrower id.

**The token is verified in the container as well as in front of it.** The code is the
same either way, the JWKS is cached, and the container gives the same answer when it
is run without the Runtime in front of it, which is how the local stack runs it.

## Verification rules

`servicing/identity/verifier.py` accepts a token only if all of these hold: RS256,
signed by a key the issuer publishes, issuer equal to the discovery document's,
audience in the allowed list, not expired, `token_use` is `id`, a subject, a known
role, and a borrower id if the role is borrower. Anything else is HTTP 401 with a
reason code and no further detail. An unknown key id triggers one refresh of the key
set and no more than one every ten seconds.

## Consequences

- Role changes take effect at the next sign-in, not immediately. ID tokens live for
  an hour in `envs/aws`.
- A servicing representative's memory namespace is their own (`staff-<subject>`), not
  the borrower's they are helping.
- The local stack signs test users in with a password (`ALLOW_USER_PASSWORD_AUTH`),
  which `envs/aws` leaves disabled.
