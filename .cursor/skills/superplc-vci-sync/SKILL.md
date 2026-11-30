---
name: superplc-vci-sync
description: Bind TIA VCI workspace to project folder and sync PLC code pull/push via SuperPLC MCP. Use when initializing VCI mapping, pulling TIA to local, pushing local edits back, or troubleshooting VCI sync.
---

# SuperPLC VCI Sync

## Prerequisites

1. TIA Portal open with target project.
2. SuperPLC connected (`superplc_status` → `superplc_connect` if needed).
3. `project/vci.yaml` configured with absolute `local_path`.

## vci.yaml Example

```yaml
workspace_name: WorkSpace_AIPLC
mapping_name: WorkSpace_AIPLC_Mapping
local_path: "C:/Users/.../DEMO01"   # absolute; Cursor workspace root
plc_name: ""                          # optional override
```

## Sync Sequence

### Initialize (first time or after project move)

```
superplc_ensure_vci_workspace
  local_path: <from vci.yaml>
  workspace_name: WorkSpace_AIPLC
  mapping_name: WorkSpace_AIPLC_Mapping
  create_if_missing: true
```

### Pull (TIA → local, before editing)

```
superplc_vci_pull
  local_path: <from vci.yaml>
```

Verify `PLC/` tree updated. Then edit offline with filesystem tools only.

### Push (local → TIA, after editing)

```
# Step 1: dry-run
superplc_vci_push
  local_path: <from vci.yaml>
  dry_run: true

# Step 2: apply (user confirmed)
superplc_vci_push
  local_path: <from vci.yaml>
  dry_run: false
  compile: true
```

For multiple known paths, reuse the existing workspace tool instead of creating a project script:

```
superplc_vci_push_workspace_all
  workspace_name: <from vci.yaml>
  local_path: <from vci.yaml>
  relative_paths: [<VCI relative paths>]
  dry_run: true
```

After explicit user confirmation, repeat with `dry_run: false`. Use project YAML/manifest for station-specific path lists; do not create `opXX_vci_push_*.py`.

### Status check

```
superplc_vci_status
  local_path: <from vci.yaml>
```

## Rules

- `local_path` must be **absolute** and **outside SuperPLC**.
- Default push is dry-run; never skip dry-run without user approval.
- If connection boundary (`project_name`, `plc_name`) does not match `vci.yaml` project, stop and report.
- Partial block sync: pass `target_object_name` and `relative_workspace_path` when needed.
- Before writing any new `.py`, Grep/Glob both `<ProjectRoot>/05_build/tools` and `<PLC_TOOLS_DIR>`, then check the existing MCP schemas.
- Do not import `TiaManager` from project scripts or call VCI private members when a public MCP tool covers the operation.
- On VCI unavailable: report structured error; do not fall back to removed export/mirror tools.

## Troubleshooting

| Symptom | Check |
|---------|-------|
| `local_path is required` | Set absolute path in `project/vci.yaml` |
| Mapping missing | Run `ensure_vci_workspace` with `create_if_missing=true` |
| Push rejected | TIA must be offline for structural changes; check connection via `superplc_status` |
| Stale local files | Run `vci_pull` before editing |
| Wrong project | Compare `superplc_status` project_name with workspace folder |
