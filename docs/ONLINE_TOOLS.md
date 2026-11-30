# SuperPLC Openness online engineering tools

The online tool set is split into read/preview and explicit apply operations.

## Phase 1 - online engineering

- `superplc_online_configuration`
- `superplc_online_status`
- `superplc_online_connect`
- `superplc_online_disconnect`
- `superplc_online_compare_software`
- `superplc_watch_table_list`
- `superplc_watch_table_export`
- `superplc_watch_table_import`

Watch/force table import defaults to `dry_run=true`.

## Phase 2 - controlled PLC changes

- Run `superplc_download_preview` before `superplc_download_apply`.
- Download execution requires `confirmation="DOWNLOAD_TO_PLC"`.
- Run `superplc_upload_preview` before `superplc_upload_apply`.
- Station upload execution requires `confirmation="UPLOAD_STATION_TO_PROJECT"`.

Download and upload callbacks fail closed when TIA Portal requests an unknown choice.
Passwords are intentionally not accepted through MCP payloads. PLC STOP/START is handled
only as part of an explicitly confirmed download callback; the public Openness API does not
provide a verified standalone operating-state command.

## Public API boundary

TIA Portal Openness supports online connection state, online software comparison,
download/upload, and offline SIMATIC ML import/export for watch and force tables. It does
not expose live watch values, modify actions, force activation, LAD/FBD power flow, or
breakpoints. These MCP tools do not claim or emulate those runtime-debug capabilities.

Reference: `docs/openness.pdf`, especially the sections for `OnlineProvider`,
`DownloadProvider`, `StationUploadProvider`, `CompareToOnline`, and watch/force table
SIMATIC ML import/export.

Live value reading and controlled runtime writes are provided separately. Classic S7
PUT/GET is the default for I/Q/M and standard DBs; OPC UA remains available for secure
and symbolic access. See `docs/S7_RUNTIME.md` and `docs/OPCUA_RUNTIME.md`. PLC Web API
is not enabled.
# Download callback threading

`DownloadProvider.Download` and other callback-based TIA Openness operations
must execute on the MCP's single CLR STA thread. Siemens documents that STA
execution ensures the pre/post download delegates are delivered on the main
execution thread. Running these calls in Python's normal `ThreadPoolExecutor`
(MTA) can block before the first callback and leave the TIA UI unresponsive.

The online sequence is:

1. Use `superplc_online_connect` only to verify reachability or compare online.
2. Call `superplc_online_disconnect`.
3. Preview the projected PN/IE target.
4. Call `superplc_download_apply`.

TIA V18 rejects `DownloadProvider.Download` while its `OnlineProvider` remains
Online. Explicit online IP creation is not attempted on a DeviceItem's read-only
address collection; use its projected subnet address.
