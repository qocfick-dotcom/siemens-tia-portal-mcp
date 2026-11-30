---
name: superplc-hmi-mcp
description: SuperPLC MCP Classic HMI tools — connect, tags, screens, templates, text lists, compile, alarms. Use when syncing HMI tags/screens from PLC, importing patched Simatic ML, or troubleshooting HMI Openness via MCP.
---

# SuperPLC HMI MCP

Classic Panel（`HMI_RT_*`）工具。Unified Comfort 未覆盖。

## 前置

1. `superplc_status` → `superplc_connect`（attach 已开工程优先）。
2. `superplc_hmi_connect` — `device_name` 默认工程内 HMI 设备名（如 `HMI`）。
3. PLC 侧块/标签已存在且 **PLC 已编译**；否则 HMI 外部标签报 controller tag not found。

## 工具分组

### 状态 / 连接

| 工具 | 用途 |
|------|------|
| `superplc_hmi_list` | 列出工程内 HMI 设备 |
| `superplc_hmi_connect` | 绑定当前会话的 Classic HMI 目标 |
| `superplc_hmi_status` | HMI 软件名、连接、画面/标签概览 |
| `superplc_read_hmi` | 读 HMI 配置片段 |

### 标签

| 工具 | 用途 | 注意 |
|------|------|------|
| `superplc_hmi_list_tags` | 列外部标签 | |
| `superplc_hmi_ensure_tag` | 更新**已存在** tag 的 PLC 绑定 | **不能新建**；须 `tag_name` + `data_type`；新建用 Import |
| `superplc_hmi_delete_tags` | 按名删除 | 先确认画面无引用，或先 patch 画面 |
| `superplc_hmi_export_tag_table` / `import_tag_table` | 整表导出/导入 | 大批量慎用 Override |
| `superplc_hmi_import_tag_table` | | 中文路径用绝对路径 |

**类型**：`UInt` 对 `UInt`（勿 Word）。`tag_table_name` **省略**（默认变量表）；传中文易乱码。

**连接**：`connection_name` = 博图 HMI 连接名（如 `HMI_连接_1`）。

### 画面 / 模板

| 工具 | 用途 | 注意 |
|------|------|------|
| `superplc_hmi_list_screens` | 列画面 | |
| `superplc_hmi_export_screen` | 导出 Simatic ML | `input_path` 绝对路径 |
| `superplc_hmi_import_screen` | 导入画面 | **同名须先 Delete**；`override=true` 常报 not unique；先复用已验证替换工具，禁止按工位复制 |
| `superplc_hmi_list_screen_templates` | 列模板 | |
| `superplc_hmi_export_screen_template` | 导出模板 | |
| `superplc_hmi_import_screen_template` | 导入模板 | 同上 |
| `superplc_hmi_patch_artifacts` | 离线 patch 报告目录 | 配合项目 `05_build/reports/` |

画面替换先 Grep/Glob `<ProjectRoot>/05_build/tools` 与 `<PLC_TOOLS_DIR>`。现有 `_hmi_replace_one_screen_once.py` 仅作为待上收的已验证实现复用；不要创建工位副本。MCP 用于 export/list/验收。

### 文本表 / 工位屏

| 工具 | 用途 |
|------|------|
| `superplc_hmi_list_text_lists` / `read` / `write` / `export` / `import` | 文本列表 CRUD |
| `superplc_hmi_write_step_text_list` | 按工位写步序文本（绑 `OPxx_Seq_DB.StepNo`） |
| `superplc_hmi_setup_station_screen` | 工位画面 + 步序表（读 intake） |

步序提示在 HMI，不在 PLC `AlarmLV3`（项目 rule `tia-plc-hmi-boundaries.mdc`）。

IO monitor 文本固定分两步：

1. `py <PLC_TOOLS_DIR>/plc_tool.py hmi-text-build --project-root <ProjectRoot> --config <manifest>` 生成 entries/提案。
2. 检查报告后调用现有 `superplc_hmi_write_text_list`；先 `import_after_write=false`，确认后再导入。

不要创建 `opXX_hmi_build_iomonitor_texts.py` 或 `opXX_hmi_apply_iomonitor_texts.py`。

### 编译 / 报警

| 工具 | 用途 |
|------|------|
| `superplc_hmi_compile` | HMI 软件编译；**之后须 `project.Save()`**（Openness 脚本或 UI） |
| `superplc_hmi_sync_alarms_from_plc` | PLC 报警目录同步；也可按离散报警 ID 修补 zh-CN 文本 |

离散报警 ID 文本修补固定复用现有工具，不创建工位脚本：

```text
superplc_hmi_sync_alarms_from_plc(
  work_dir="<ProjectRoot>/05_build/reports/hmi_alarm_patch",
  discrete_alarm_texts={"100": "报警文本"},
  dry_run=true
)
```

先检查 dry-run 返回的 `changes`、`missing_ids` 和 `blocked`。实际应用必须再次获得用户明确确认，并同时传 `dry_run=false` 与 `confirmation="PATCH_HMI_DISCRETE_ALARM_TEXTS"`。报警 ID 与文本属于项目数据，应放在项目报告或 manifest 中，不得写入通用 skill。

## 推荐 MCP 工作流（轻量）

```
superplc_connect(project_name=DEMO00)
superplc_hmi_connect(device_name=HMI)
superplc_hmi_list_tags
superplc_hmi_ensure_tag(tag_name=OP10_Seq_DB_StepNo, data_type=Int, plc_tag=OP10_Seq_DB.StepNo)
superplc_hmi_compile
```

重画面/模板迁移 → **不要**全靠 MCP 循环 Import；见 DEMO00 `02_design/process/hmi_classic_frock1_migration_demo00.md`。

## 与 VCI / PLC MCP 配合

| PLC 操作 | 工具 |
|----------|------|
| 读块 | `superplc_read_block` |
| 读 PLC 标签表 | `superplc_read_tag_table` |
| 改 SCL | 项目 VCI push（**勿** `write_scl_block` 写中文） |
| Openness 导入 DB/FC | 先查现有 MCP/平台固定工具；确有缺口才复用已验证脚本 + **VCI Connect** |

## 参数习惯

- 路径：Windows **绝对路径**，UTF-8 XML 用正斜杠或双反斜杠均可。
- `dry_run`：部分 HMI 写工具支持；以 schema 为准。
- 失败重试：同工具 **不要** 立即 `force` 双开；先 `status` 再 attach。

## 项目侧真理源（DEMO00 示例）

| 层级 | 路径 |
|------|------|
| 硬闸门 | `DEMO00_TIA/.cursor/rules/tia-hmi-classic-debug-gate.mdc` |
| 映射与顺序 | `DEMO00_TIA/02_design/process/hmi_classic_frock1_migration_demo00.md` |
| 脚本 | `DEMO00_TIA/05_build/tools/README_hmi.md` |
| 报告 | `DEMO00_TIA/05_build/reports/hmi_station_cleanup/` |

其他项目：在自家 `02_design/process/` 写映射表，仍遵守本 skill 的工具边界。

## 新建脚本闸门

1. 先查现有 `superplc_hmi_*` schema。
2. 再 Grep/Glob `<ProjectRoot>/05_build/tools` 与 `<PLC_TOOLS_DIR>`。
3. HMI 文本生成固定使用 `plc_tool.py hmi-text-build`；写入固定使用 `superplc_hmi_write_text_list`。
4. 禁止新建 `opXX_hmi_*.py`、硬编码 PID/项目绝对路径，以及直接调用 `TiaManager` 私有成员。
