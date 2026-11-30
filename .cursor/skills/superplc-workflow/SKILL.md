---
name: superplc-workflow
description: SuperPLC four-phase project workflow for production-line generic template. Use when connecting TIA, running intake/design/build/program phases, reading project manifests, or coordinating VCI sync with the slim MCP tool set.
---

# SuperPLC Project Workflow

Generic template pilot: **DEMO01** whole rotor line. Project-specific experience skills come later after standard template docs are finalized.

## Project Folder Contract

Each project (Cursor workspace) follows:

```
<ProjectRoot>/                 # Cursor workspace = VCI workspace root
├── PLC/                       # TIA VCI export (offline edit target)
├── project/
│   ├── stations.yaml          # station index (template reference)
│   └── vci.yaml               # VCI binding (local_path, names)
├── 01_inputs/                 # Excel: IO表, 机电交互, 动作逻辑, 硬件组态
├── 02_design/                 # Agent design artifacts
│   ├── design_manifest.yaml   # approval gate
│   ├── open_questions.md
│   └── manifests/             # hardware, network, tags, stations
├── 03_tia/                    # .ap20 TIA project file
├── 05_build/                  # AML, Openness logs, build reports
└── 06_verify/                 # checklist, gap reports
```

**No `04_plc_workspace/`** — the VCI workspace root *is* `<ProjectRoot>/`.

## Four Phases + Two Gates

| Phase | Agent work | Human gate |
|-------|-----------|------------|
| **Intake** | Read/validate `01_inputs/` Excel | inputs complete |
| **Design** | Generate `02_design/` manifests + Q&A | `design_manifest.yaml` approved |
| **Construct** | MCP: HW/tags from manifests (future tools) | approve before bulk programming |
| **Program + Verify** | Edit `PLC/` offline, VCI push, checklist | `06_verify/` pass |

## Phase Details

### Intake

- Expected inputs in `01_inputs/`:
  - `IO表.xlsx`
  - `机电交互表.xlsx`
  - `动作逻辑.xlsx`
  - `硬件组态表.xlsx`
- Validate column headers and cross-references; report gaps in `02_design/open_questions.md`.

### Design

- Output `02_design/manifests/*.yaml` from inputs + DEMO01 template (`project/stations.yaml`).
- `design_manifest.yaml` must list: project code, PLC name, station list, approval status.
- **Do not proceed to Construct** until `approval: approved`.

### Construct (MCP-assisted)

1. `superplc_clone_project` — copy template `.apXX` folder to project `03_tia/`
2. `superplc_open_project` — Openness open (no pre-opened UI required)
3. `superplc_hw_list` — baseline hardware JSON → `02_design/manifests/hardware.yaml`
4. `superplc_hw_catalog_search` / `superplc_hw_create_device` / `superplc_hw_set_attributes` — apply diffs
5. `superplc_compile` — log to `05_build/`

### Program + Verify

1. Read `project/vci.yaml` for `local_path`.
2. `superplc_ensure_vci_workspace` → `superplc_vci_pull`.
3. Edit `PLC/` using `tia-plc-offline-editor` skill.
4. `superplc_vci_push` (dry-run → apply) → `superplc_compile`.
5. Run `06_verify/checklist.yaml` items; record in `06_verify/gap_report.md`.

## DEMO01 Template Conventions

- 16 stations OP170–OP320; standard vision OP290.
- Step convention: start=1, complete=2010, wait_restart=2021.
- Program folders: `0_System`, `10_IO`, `80_Init`, `110_Auto`, `50_Alarm`, `200_StdLib`.

## Tool Reuse Gate

Keep the existing SuperPLC MCP tool surface compatible. Optimizing project scripts must not remove, rename, or duplicate MCP tools.

Before creating any `.py`:

1. Grep/Glob `<ProjectRoot>/05_build/tools` and `<PLC_TOOLS_DIR>`.
2. Check the existing MCP schemas for the requested operation.
3. Prefer existing MCP, then platform shared tools, then parameterize a near-match.
4. Put station differences in project YAML/manifest; do not create `opXX_*.py`.

Fixed routes: scoped VCI push → `superplc_vci_push_workspace_all(relative_paths=...)`; HMI IO text build → `<PLC_TOOLS_DIR>/plc_tool.py hmi-text-build`; HMI text apply → `superplc_hmi_write_text_list`; HMI discrete-alarm ID text → `superplc_hmi_sync_alarms_from_plc(discrete_alarm_texts=..., dry_run=true)`; IO XML patch → `plc_tool.py io-xml-patch`; schematic dump/scan → `plc_tool.py schematic-scan`; schematic IO extract/crosswalk → `plc_tool.py schematic-io`; project script gate → `plc_tool.py tool-audit --strict`; VCI preflight → `<PLC_TOOLS_DIR>/verify_vci_ready.py`.

After adding or changing project Python, run the strict audit. Allow only time-bounded entries from `project/tool_exceptions.yaml`; do not use a permanent wildcard exception.

## Core MCP Tool Routes

- Status: `superplc_status`
- Connection: `superplc_scan_processes`, `superplc_connect`
- Project: `superplc_clone_project`, `superplc_open_project`, `superplc_close_project`, `superplc_archive_project`, `superplc_retrieve_project`
- Hardware: `superplc_hw_list`, `superplc_hw_read_device`, `superplc_hw_catalog_search`, `superplc_hw_create_device`, `superplc_hw_set_attributes`
- Inspect: `superplc_project_tree`, `superplc_read_block`, `superplc_read_tag_table`
- VCI: `superplc_vci_status`, `superplc_ensure_vci_workspace`, `superplc_vci_pull`, `superplc_vci_push`
- Build: `superplc_compile`

All VCI calls need `local_path` from `project/vci.yaml`.

## What Not To Do

- Do not use `_workspace/`, `mirror/`, or SuperPLC-side `vci_workspace/`.
- Do not use removed tools or UI/debug-panel APIs.
- Do not invent project-specific behavior in this generic template phase.
