---
name: superplc-program
description: Program and verify phase for SuperPLC VCI workflows. Use when editing PLC artifacts offline, synchronizing changes, compiling, or completing 06_verify checks.
---

# SuperPLC Program + Verify

Use the target project's approved design and VCI binding. For a bounded edit, identify the owning block, direct callers, readers and writers affected. Check indexed and whole-word writes for shared alarms. For sequences identify the step variable and start/completion transitions first. Keep position, holding, timeout and recovery conditions.

- Prepare the target with `superplc-vci-sync` before editing the export with `tia-plc-offline-editor`. Reuse existing tag tables, DBs and manual controls. Generate active tags from approved real points (normally `AssignStatus=Used`), keeping explicitly specified spare channels separate from live assignments.
- For an authorized sync use one scoped 3.1 change_transaction with dry_run=false after the project checks. Its inline preflight and readback suffice. A DB layout change requires checking the affected HMI addresses, types and offsets. Track source edit, TIA save, PLC download and HMI refresh separately.
- Check the requested result and direct dependencies. For project acceptance run `06_verify/checklist.yaml` and record gaps in `06_verify/gap_report.md`. Keep station numbers and conventions in the project.
