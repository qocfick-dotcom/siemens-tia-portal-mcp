# MCP Health and Experience Governance

SuperPLC records bounded, structured runtime evidence so failures from different
agents can be compared without allowing an agent to rewrite MCP behavior directly.

## Runtime event log

Tool calls emit correlated JSONL events to `logs/mcp_events.jsonl`. Each call has an
MCP-generated `event_id`; the same ID is returned in the tool result and is propagated
to internal download callback events.

Sensitive values such as passwords, secrets, confirmations, and write/transfer tokens
are redacted. Large values and collections are bounded. Logs rotate by size.

Environment settings:

- `SUPERPLC_EVENT_LOG_ENABLED`: default `1`; set `0` to disable event logging.
- `SUPERPLC_EVENT_LOG_DIR`: default `<application-root>/logs`.
- `SUPERPLC_EVENT_LOG_MAX_BYTES`: default `10485760` (10 MiB per file).
- `SUPERPLC_EVENT_LOG_BACKUPS`: default `5`.

## Error envelope

Failed tools retain the legacy `data.error` text and also return a stable top-level
`error` object with:

- `code`: stable classification such as `TIA.OBJECT_DISPOSED`.
- `category`: validation, precondition, stale session, timeout, concurrency, or unknown.
- `retryable`: whether retry can be considered after satisfying the stated condition.
- `outcome`: `no_side_effect`, `pending`, or `unknown`.
- `next_actions`: bounded machine-readable recovery hints when known.

`pending` and `unknown` outcomes must never be retried automatically for mutating tools.
Inspect health and project state first.

## Health

The MCP `health`/`ping` response now includes:

- STA worker liveness and apartment state.
- active tool and active duration.
- process uptime.
- event-log health, size, retention configuration, and last logging error.

`superplc_status` also includes this snapshot as `mcp_health`.

## Review-only experience resources

- `resource://superplc/experience-candidates` aggregates bounded failure signatures
  from current and rotated event logs. One-off signatures remain `quarantined`; repeated
  independent event IDs become `review_ready`. Neither state permits automatic promotion.
- `resource://superplc/experience-policy` exposes this policy document.

Candidate output is bounded by event and candidate limits and contains normalized failure
metadata rather than complete prompts or tool payloads.

## Experience promotion policy

Runtime events are evidence, not executable knowledge. Promotion should follow:

1. Group by normalized error code, tool, TIA version, and relevant state.
2. Keep one-off incidents quarantined unless they justify a temporary safety guard.
3. Reproduce the issue or obtain evidence from independent sessions.
4. Add a regression test before promotion.
5. Promote deterministic lessons to code/schema checks; keep project-specific lessons
   in project manifests; use short runbook guidance only for judgment-heavy recovery.
6. Give advisories a scope, owner, version range, and expiry date. Supersede or archive
   stale entries instead of accumulating global prompt text.

Recommended operational metrics are repeat preventable-error rate, first-call success,
mean recovery calls, unclassified-error rate, false guard blocks, active advisory count,
and injected advisory bytes.
