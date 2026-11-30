# SuperPLC OPC UA runtime tools

OPC UA remains the secure/symbolic runtime option. Classic S7 PUT/GET is now the
default for I/Q/M and standard DB commissioning; PLC Web API is not enabled.

OPC UA is independent of TIA Portal Openness: Openness continues to handle engineering
operations, while OPC UA supplies live process values and controlled writes.

## Tools

Connection and trust:

- `superplc_opcua_endpoints`
- `superplc_opcua_trust_preview`
- `superplc_opcua_trust_apply`
- `superplc_opcua_connect`
- `superplc_opcua_status`
- `superplc_opcua_disconnect`

Browse and read:

- `superplc_opcua_browse`
- `superplc_opcua_resolve`
- `superplc_opcua_read`
- `superplc_opcua_read_many`

Subscriptions:

- `superplc_opcua_subscribe`
- `superplc_opcua_poll`
- `superplc_opcua_unsubscribe`

Controlled writes:

- `superplc_opcua_write_preview`
- `superplc_opcua_write_apply`

## Recommended secure workflow

1. Discover endpoints with `superplc_opcua_endpoints`.
2. Preview and explicitly trust the exact server certificate fingerprint.
3. Connect with `Basic256Sha256` or an AES security policy and provide the client
   certificate/key paths.
4. Store a username password in an environment variable and pass only `password_env`.
5. Browse or resolve NodeIds, then read or subscribe.
6. Poll subscription events from the bounded local queue.
7. Disconnect when the runtime session is no longer needed.

Unknown server certificates are rejected. `SecurityPolicy=None` is rejected unless
`allow_insecure=true`; this exception is intended only for isolated commissioning tests.

## Controlled writes

Writes are disabled unless the NodeId was placed in `write_allowlist` at connect time.
Every write has two stages:

1. `superplc_opcua_write_preview` validates the NodeId, data type, value range, current
   value, and allowlist. It returns a short-lived, single-use token.
2. `superplc_opcua_write_apply` requires that token and
   `confirmation="WRITE_OPCUA_VALUE"`.

An expired or previously used token is rejected. The service never silently falls back
to Web API, S7 communication, or an insecure OPC UA endpoint. Select S7 explicitly
through the `superplc_s7_*` tools.

## Runtime behavior and limits

- The OPC UA client runs on its own background event loop and does not attach to a TIA
  Portal process.
- The persistent session uses automatic reconnection; subscriptions are restored by the
  OPC UA client after transport interruption.
- Read results include status/quality and source/server timestamps.
- A subscription supports at most 1,000 monitored nodes. Its event queue is bounded to
  prevent unbounded memory growth.
- `read_many` supports at most 500 NodeIds per call.
- Default minimum publishing interval is 50 ms and minimum sampling interval is 20 ms.
- A `Good` status is required before treating a value as valid process data.

This release does not implement force activation, breakpoints, single-step execution,
LAD/FBD power flow, or automatic tag exposure in the PLC OPC UA server configuration.
