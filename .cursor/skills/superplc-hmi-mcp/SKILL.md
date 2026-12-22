---
name: superplc-hmi-mcp
description: SuperPLC MCP Classic HMI tools — connect, tags, screens, templates, text lists, compile, alarms. Use when syncing HMI tags/screens from PLC, importing patched Simatic ML, or troubleshooting HMI Openness via MCP.
---

# SuperPLC HMI MCP

Classic Panel（`HMI_RT_*`）工具。Unified Comfort 未覆盖。

## 前置

- 复用匹配的工程和 HMI 绑定。仅新客户端或目标变化才核对 superplc_session。尚未绑定时先列出设备，按授权绑定唯一目标。查询画面、变量或文本无需编译或下载。
- 写入外部标签时核实 PLC 侧块、标签和编译结果，避免 controller tag not found。工程修改、下载分别遵循全局授权与专用预检。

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
| `superplc_hmi_export_screen` | 导出 Simatic ML | `output_path` 绝对路径 |
| `superplc_hmi_import_screen` | 导入画面 | 同名替换按下方操作边界；先复用已验证替换工具，禁止按工位复制 |
| `superplc_hmi_list_screen_templates` | 列模板 | |
| `superplc_hmi_export_screen_template` | 导出模板 | |
| `superplc_hmi_import_screen_template` | 导入模板 | 同上 |
| `superplc_hmi_patch_artifacts` | 离线 patch 报告目录 | 配合项目 `05_build/reports/` |

同名画面用 `superplc_hmi_replace_screen`。明确授权后按预览范围替换，保留备份，核对画面标识、内容与导航。复用当前会话。

### 文本表 / 工位屏

| 工具 | 用途 |
|------|------|
| `superplc_hmi_list_text_lists` / `read` / `write` / `export` / `import` | 文本列表 CRUD |
| `superplc_hmi_write_step_text_list` | 按工位写步序文本（绑 `OPxx_Seq_DB.StepNo`） |
| `superplc_hmi_setup_station_screen` | 工位画面 + 步序表（读 intake） |

步序提示在 HMI，不在 PLC `AlarmLV3`（项目 rule `tia-plc-hmi-boundaries.mdc`）。

IO monitor 文本固定分两步：

1. `py <PLC_TOOLS_DIR>/plc_tool.py hmi-text-build --project-root <ProjectRoot> --config <manifest>` 生成 entries/提案。
2. 检查报告后调用现有 `superplc_hmi_write_text_list`；先 `import_after_write=false`，核对结果后按授权导入。

不要创建 `opXX_hmi_build_iomonitor_texts.py` 或 `opXX_hmi_apply_iomonitor_texts.py`。

### 编译 / 报警

| 工具 | 用途 |
|------|------|
| `superplc_hmi_compile` | 编译并检查错误。已授权保存且尚未保存时调用 `superplc_hmi_save_project` 一次 |
| `superplc_hmi_sync_alarms_from_plc` | PLC 报警目录同步；也可按离散报警 ID 修补 zh-CN 文本 |

离散报警 ID 文本修补固定复用现有工具，不创建工位脚本：

```text
superplc_hmi_sync_alarms_from_plc(
  work_dir="<ProjectRoot>/05_build/reports/hmi_alarm_patch",
  discrete_alarm_texts={"100": "报警文本"},
  dry_run=true
)
```

先检查 dry-run 返回的 `changes`、`missing_ids` 和 `blocked`。已明确要求应用且预演一致时不重复询问，同时传 `dry_run=false` 与 `confirmation="PATCH_HMI_DISCRETE_ALARM_TEXTS"`。报警 ID 与文本属于项目数据，应放在项目报告或 manifest 中，不得写入通用 skill。

## 操作边界与核对

- 同一 TIA 进程禁止 MCP 和本地 Openness 脚本并行。先核实设备和导出，替换同名画面先备份，删除或替换须按规则预览确认，禁止 Import Override。批量替换用已验证的单屏工具。
- 文本写后以 `superplc_hmi_read_text_list` 回读关键值，注意空条目 `<p/>`。仅在采用相应模板时按 `(FunNo-1)*336+(PageNo-1)*16+slot` 与 `FC_IOMonitor` 核对。气缸长标题用 `plc_tool.py hmi-cylinder-text-build` 和配置中的 `hmi_title_wrap`。
- 通过 Openness 导入的 PLC 块在同会话执行 `superplc_vci_connect_blocks`。核对映射、离线编译与保存结果，简报方法、编译错误前后数量、是否有未连接块和回读情况。
- 画面依赖与顺序按当前项目 `02_design/process/`。查看 `tia-hmi-classic-debug-gate.mdc` 和 `tia-vci-twin-path-gate.mdc`。

## 与 VCI / PLC MCP 配合

| PLC 操作 | 工具 |
|----------|------|
| 读块 | `superplc_read_block` |
| 读 PLC 标签表 | `superplc_read_tag_table` |
| 改 SCL | 按 superplc-vci-sync 定向同步 |
| Openness 导入 DB/FC | 先查现有 MCP/平台固定工具；确有缺口才复用已验证脚本 + **VCI Connect** |

## 参数习惯

- 路径：Windows **绝对路径**，UTF-8 XML 用正斜杠或双反斜杠均可。
- `dry_run`：部分 HMI 写工具支持；以 schema 为准。
- 中断查原事件和已完成项，连接失效才重绑，禁止强制双开。

## 新建脚本闸门

1. 先查现有 `superplc_hmi_*` schema。
2. 再 Grep/Glob `<ProjectRoot>/05_build/tools` 与 `<PLC_TOOLS_DIR>`。
3. HMI 文本生成固定使用 `plc_tool.py hmi-text-build`；写入固定使用 `superplc_hmi_write_text_list`。
4. 禁止新建 `opXX_hmi_*.py`、硬编码 PID/项目绝对路径，以及直接调用 `TiaManager` 私有成员。
