# SuperPLC S7 runtime tools

S7 write requests require a separate G97 owner decision, in addition to the preview token and confirmation parameter. See [deployment requirements](../README.md#设备操作依赖).

Classic S7 PUT/GET is the default SuperPLC runtime-debug transport. OPC UA remains
available as an optional secure/symbolic transport; it is not removed or used as a
silent fallback.

## Preconditions

- TCP port 102 is reachable on the engineering network.
- The CPU permits PUT/GET access from a remote partner.
- DB variables use standard (non-optimized) block access and have stable absolute
  offsets.
- Optimized DBs are not guessed or read through classic S7. Use OPC UA for those
  variables or use the [Siemens Web API](WEBAPI_RUNTIME.md) when already enabled.

## CPU status in 3.3.0

`superplc_s7_status(include_diagnostics=true)` returns a current SZL 0x0424 sample
under `diagnostics`. Check `operating_mode`, `cpu_state_quality`, `cpu_state_source`,
`driver_version` and `cpu_state_observed_at`. Invalid, unavailable or unrecognized
records return UNKNOWN with Bad quality. No fallback to a cached RUN value.
Use `operating_mode` for STARTUP, HOLD and DEFECT. The deprecated `cpu_state`
field folds these modes to STOP for compatibility. Session connectivity alone
does not establish CPU mode. Identity, communication data and PLC clock may
fail independently. The PLC clock value has no assumed time zone.

The old 3.0.0 decoder always returned RUN when invoked. The upstream
[3.5.0 change](https://github.com/gijzelaerr/python-snap7/releases/tag/3.5.0)
introduced real SZL reads. This install pins 3.9.0 with newer diagnostic decoders.

Classic S7 PUT/GET is not encrypted. Never expose it to the Internet or an untrusted
network.

## Tools

Connection:

- `superplc_s7_probe`
- `superplc_s7_connect`
- `superplc_s7_status`
- `superplc_s7_disconnect`

Address catalog:

- `superplc_s7_catalog_build_project`: automatically collect I/Q/M and absolute DB
  tags from current TIA PLC tag tables through Openness.
- `superplc_s7_catalog_build`: add explicit symbol/address entries, including known
  nested DB member offsets.
- `superplc_s7_catalog_status`
- `superplc_s7_resolve`

Runtime:

- `superplc_s7_read`
- `superplc_s7_read_many`
- `superplc_s7_watch`
- `superplc_s7_poll`
- `superplc_s7_unwatch`

Controlled writes:

- `superplc_s7_write_preview`
- `superplc_s7_write_apply`

## Address forms

Examples:

- `I0.0`, `IB0`, `IW64`, `ID64`
- `Q0.0`, `QB0`, `QW32`, `QD32`
- `M100.0`, `MB100`, `MW100`, `MD100`
- `DB12.DBX6.2`, `DB12.DBB4`, `DB12.DBW4`, `DB12.DBD8`

A target may also be a catalog symbol such as `DB_Auto.Step`.

Supported first-release data types include Bool, Byte/SInt/USInt, Word/Int/UInt,
DWord/DInt/UDInt, Real/LReal, Char, Time, and `String[n]`.

3.3 adds read-only LINT, ULINT, LWORD and LTIME (decimal strings, LTIME in ns),
WCHAR, WSTRING[n], DATE, TOD, DT, DTL, LTOD and LDT. Date/time values use
ISO text. Prefer explicit types for absolute addresses. These types are
excluded from write allowlists. Malformed values are reported per field.

## Batch reading and watches

`read_many` groups targets by area and DB number, merges nearby ranges, and decodes
values locally. This avoids one request per variable. A watch is bounded polling rather
than a native PLC subscription; it only queues value or quality changes.

Recommended polling:

- 50-100 ms: a small set of critical commissioning states.
- 200-500 ms: normal steps and actions.
- 1000 ms or slower: diagnostics and statistics.

## Controlled writes

The connection is read-only unless a target is present in `write_allowlist`.

1. `write_preview` checks the allowlist and range and reads the current value.
2. It returns a short-lived single-use compare-and-set token.
3. `write_apply` requires `confirmation="WRITE_S7_VALUE"`.
4. Apply rejects the operation if the value changed after preview.
5. The written value is read back and verified.

Input writes are always blocked. Output writes are blocked unless the exact allowlist
entry contains `allow_output_write=true`. M and standard DB writes remain allowlist-only.

## Default selection

Use S7 first for I/Q/M and standard DB addresses. Use OPC UA when security, optimized
DB access, standardized information models, or third-party interoperability is required.
The two runtimes have independent sessions and explicit tool names.

