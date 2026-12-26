# MCP tenancy: single-household, enforced

## Decision

The MCP sidecar operates on **one household's data**: the household of the
identity it uses for every REST call (`backend/mcp_server.py`). That is the
single `MYMEAL_MCP_API_TOKEN` when one is set, or the REST API's shared local
user when it is not (the add-on, `disable_auth: true`).

## What is enforced

The guard accepts an API key only if the key belongs to **that same household**.
A key minted by any other household gets `401`, the same response as an unknown
key, so a refusal can't be used to probe which household a key belongs to. The
sidecar logs one line per refusal, with the key's hint and never the key.

- **How the sidecar learns its own household.** It asks the REST API
  (`GET /users/self` → `item.groupId`) with its own outbound credential, so the
  answer is exactly the identity REST assigns to its calls. Only a success is
  cached. A failure (REST down or slow, credential rejected, or a response with
  no group) is retried after a few seconds, with a short timeout, and refuses
  every key in the meantime: unknown means closed.
- **Where it applies.** The check sits in `_key_ok` (authentication) and
  `_key_access` (read/write class).
- **Debug keys are deliberately exempt.** `_key_scope` only answers "is this a
  debug key?". Debug keys are minted by the instance admin alone, and the debug
  tools read this instance's logs rather than household data through the
  outbound identity.

None of this needs the caller's identity carried through the SSE transport. The
guard doesn't switch which household a tool touches. It refuses callers who
don't belong to the one household the sidecar acts as. (An earlier version of
this note said a fix *would* require that binding. That is only true for the
option below.)

## Why this matches the supported deployment

myMeal ships as a Home Assistant add-on for **one household**. Behind ingress
there is a single shared group, so the sidecar's group and the caller's group
are the same and every key minted in the UI is accepted. On a standalone
instance where several households register, only keys from the household of
`MYMEAL_MCP_API_TOKEN` reach MCP. The others are refused rather than silently
acting on that household's data.

## Long-term option: per-key outbound identity

To let *each* household use MCP on one instance, each request would need to
reach REST as the caller's own household. The sidecar would derive the group
from the presented key and make it ride every REST call. That needs a trusted
on-behalf-of mechanism at REST, because `mcp`-scoped keys are rejected there by
design, and it needs the caller identity threaded from the authenticated POST
to the task that runs the tool. It is a real project, not a patch. Until then,
the invariant is enforced as **one MCP server, one household**.

Related: `api-token-auth-model` (scope × access), and the guard's
authentication-vs-authorization split (the read/write check applies on every
path, not only when externally exposed).
