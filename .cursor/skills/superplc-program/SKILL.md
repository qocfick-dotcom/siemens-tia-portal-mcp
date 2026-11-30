---
name: superplc-program
description: Program and verify phase for SuperPLC VCI workflow. Use when editing PLC/ offline, running vci push, compile, or 06_verify checklist on DEMO01 template projects.
---

# SuperPLC Program + Verify

## Edit

1. `superplc_vci_pull` with `local_path` from `project/vci.yaml`.
2. Edit under `PLC/` using `tia-plc-offline-editor` skill (filesystem).
3. Sequence blocks: identify step variable; report start/complete transitions first.

## Sync back

1. `superplc_vci_push` dry_run=true
2. User confirms → `dry_run=false`, `compile=true`

## Verify

Run `06_verify/checklist.yaml`; record gaps in `06_verify/gap_report.md` (create if needed).

## DEMO01 conventions

- Vision: OP290
- Steps: start=1, complete=2010
- 16 stations OP170–OP320
