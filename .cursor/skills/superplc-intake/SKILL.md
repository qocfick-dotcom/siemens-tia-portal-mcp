---
name: superplc-intake
description: Intake phase for SuperPLC generic template projects. Use when reading or validating 01_inputs Excel files (IO表, 机电交互表, 动作逻辑, 硬件组态表) against DEMO01 station index.
---

# SuperPLC Intake

Read and validate `01_inputs/` against `project/stations.yaml` and `02_design/design_manifest.yaml`.

## Checklist

1. All four Excel files present with expected sheet/column headers.
2. Station IDs OP170–OP320 referenced consistently.
3. IO addresses do not collide across sheets.
4. Hardware table entries have GSD/type, Profinet name, I/Q start where applicable.
5. Log gaps in `02_design/open_questions.md`.

## Output

- Update `02_design/open_questions.md` with findings.
- Do not modify `02_design/manifests/` until Design phase unless user requests.
