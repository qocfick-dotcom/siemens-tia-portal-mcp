---
name: superplc-design
description: Design phase for SuperPLC generic template. Use when generating 02_design manifests from inputs, drafting design_manifest.yaml, or preparing the design approval gate.
---

# SuperPLC Design

Generate `02_design/manifests/*.yaml` from `01_inputs/` + DEMO01 template.

## Outputs

- `02_design/manifests/hardware.yaml` — from 硬件组态表
- `02_design/manifests/network.yaml` — Profinet/IP
- `02_design/manifests/tags.yaml` — from IO表 + 机电交互表
- `02_design/manifests/stations.yaml` — aligned with `project/stations.yaml`
- `02_design/design_manifest.yaml` — set `approval: review` when ready

## Gate

Construct phase requires `design_manifest.yaml` → `approval: approved` and `gates.design_approved: true`.

## Rules

- Generic template only; no customer-specific logic without explicit user input.
- Unresolved items go to `open_questions.md`.
