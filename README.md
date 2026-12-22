# SuperPLC 3.1 · Siemens TIA Portal MCP

通过 MCP 查询博途程序、定位变量写入者、同步 VCI 文件、编译保存工程，并通过 S7 或 OPC UA 核对运行值。适用于 Windows 上的 Codex、Cursor 等 MCP 客户端。

**3.1 的重点是减少一次工程修改需要的往返。** 已绑定工程、已有映射、已明确同步范围时，客户端只发一次事务请求。文件已一致时，直接返回 `nothing_to_push`。

[3.1 优化](#本次更新) · [安装](#安装与升级) · [同步示例](#一次同步) · [Skydive FieldLink 读写测试](docs/FIELDLINK.md) · [运行与恢复](#后台与恢复)

## 本次更新

| 场景 | 3.1 的处理方式 |
|---|---|
| 在同一个工程连续查块 | `superplc_session` 首次绑定 PID、工程路径和 PLC。同客户端复用绑定，目标变化再核对。 |
| 找到某个信号由谁写入 | `superplc_resolve` 查名称和目录，`superplc_inspect` 一次读多块。`superplc_xref` 递归查子级写入者，截断或枚举失败会标明。 |
| 同步一组已有映射的文件 | `superplc_change_transaction` 在服务内完成离线检查、文件与冲突检查、提交、编译、保存和回比。普通定向同步无需额外确认串。 |
| 文件已一致 | 跳过备份、工程事务、推送、编译、保存及后续回比。单独要求编译仍可调用 `superplc_compile`。 |
| 等待长查询或处理超时 | 只读长任务可用 `superplc_submit` 提交，通过 `superplc_job` 查原事件，`superplc_events` 增量读取进度。 |
| 工程调试与看值同时进行 | Openness 由单个 STA 线程串行访问。已核实的 S7、OPC UA 只读任务按调度规则独立执行。`superplc_snapshot` 批量返回数值、质量和时间。 |
| Classic HMI 工程 | 支持[原生控件生成、画面替换与回读](docs/CLASSIC_HMI_LAYOUT.md)，可按[相对目录](docs/CLASSIC_HMI_LAYOUT_AND_FOLDERS.md)组织画面和标签。 |

在[模拟单文件测试](tests/test_bound_scope.py)中，一次有变化的 MCP 请求触发一次离线查询、一次同步、一次编译、一次保存和一次定向回比。服务在事务内再次检查映射与文件，阻止计划后出现的冲突。这里统计的是调用次数，实际耗时取决于工程和博途编译器。

## 一次同步

例如，工程师已修改 `Move.scl` 的一行注释，要求同步到已打开的离线工程。先按项目要求校验文件，使用实际的工作区名称、绝对根目录和映射路径。以下是传给 `superplc_change_transaction` 的示例参数。

```json
{
  "workspace_name": "DemoWorkspace",
  "local_path": "C:\\Work\\Demo\\.workspace",
  "relative_paths": ["\\PLC\\Blocks\\Move.scl"],
  "dry_run": false
}
```

| 返回状态 | 含义和下一步 |
|---|---|
| `applied` | 检查 `changed`、`compile`、`save.ok` 和 `post_compare.verified`。同步到此结束。 |
| `nothing_to_push` | 已一致，实际写入 0 个文件。 |
| `preflight_failed` | 先查看路径、编码或冲突明细，修正相关文件。 |
| `applied_compile_failed` | 已导入打开的工程，编译失败，未保存。先看编译诊断。 |
| `applied_save_failed` / `changed_unverified` | 查原事件和实际工程状态，避免重复提交。 |

省略 `dry_run` 仍然只预演。需要人工审阅文件时可传 `dry_run=true`，将返回的 `digest` 作为 `expected_digest` 带回正式请求。预演保留旧客户端使用的 `required_confirmation`。自动选取文件、强制恢复、关闭事务或跳过编译仍沿用专用确认。

`backup` 默认关闭。传 `backup=true` 会复制本次本地输入文件，不能代替完整的博途工程归档。仅改本地文件无需调用同步。工程同步不包含 PLC 下载、运行值写入或 CPU 启停。下载的 `stop_before`、`start_after` 默认均为 `false`，详见[在线工程说明](docs/ONLINE_TOOLS.md)。

## 与 Skydive FieldLink 联调

[Skydive FieldLink](https://github.com/qocfick-dotcom/skydive-fieldlink) 把现场请求带到工程工作站。SuperPLC 负责工程查询、同步和读写回执。两者可分别安装，使用 SuperPLC 无需绑定 QQ。

| 现场请求举例 | 工作站怎样验证 |
|---|---|
| “这个信号在哪些位置被写入？” | 核实工程和 PLC，查询交叉引用，返回具体块和位置。需要当前值时再从运行时读取。 |
| “只改这行注释，同步到博途，不下载。” | 支持工程写回的客户端核对授权和文件范围，读取编译、保存和回比结果。保留独立审阅的客户端仍可走预演与执行两步。 |
| “测试一次写入，确认读回值是否一致。” | 离线测试用内存 S7 区和本机 OPC UA 测试节点。分别核实旧值、预演、授权路径、写后读回和重复提交结果。 |

本次通过 **170 项核心测试、6 项模拟 S7 测试、3 项本机 OPC UA 测试和 2 项公开版 FieldLink 兼容测试**。FieldLink 用例覆盖工程审阅与模拟 S7 读写。OPC UA 用例独立运行。未向实体 PLC 写值、下载程序或经真实手机发送指令。

**[查看读写样例、复现命令与测试范围 →](docs/FIELDLINK.md)**

## 安装与升级

在 Windows x64 的仓库根目录运行。以下命令使用本次验证过的 Python 3.14。旧版安装应先更新依赖，3.1 的本机后台使用 `pywin32`。

```powershell
py -3.14 -m venv env
.\env\Scripts\python.exe -m pip install -r requirements.txt
.\env\Scripts\python.exe -m src.mcp_main --inspect
```

自检应显示 `superplc_mcp` 和 `3.1.0`。MCP 握手提供 **137 个工具**。仓库原名 `superplc-mcp`，已有客户端可继续使用 `superplc` 和原 Python 入口。

访问工程需要已授权的 TIA Portal、Openness 和相应的 Windows 用户组权限。Siemens DLL、手册与 PublicAPI XSD 不随仓库分发。需要 LAD/FBD/GRAPH 分析时，从自己的 TIA 安装获取对应版本并放到 `schema/PublicAPI/`。`.cursor/` 中的技能与规则为可选示例，`<PLC_TOOLS_DIR>` 指项目方已有的工具目录。

### MCP 客户端配置

将以下示例中的路径改为本机仓库路径。首次请求按需启动同一 Windows 用户共享的后台。

```json
{
  "mcpServers": {
    "superplc": {
      "command": "C:\\path\\to\\siemens-tia-portal-mcp\\env\\Scripts\\python.exe",
      "args": ["-m", "src.mcp_main", "--stdio"],
      "cwd": "C:\\path\\to\\siemens-tia-portal-mcp",
      "env": {
        "PYTHONPATH": "C:\\path\\to\\siemens-tia-portal-mcp",
        "SUPERPLC_APP_ROOT": "C:\\path\\to\\siemens-tia-portal-mcp"
      }
    }
  }
}
```

## 后台与恢复

- 新客户端先调用 `superplc_session`。名称明确的对象直接读。`superplc_batch` 最多合并 16 个只读步骤，首个失败即停。
- `accepted` 只表示已受理。`timeout_pending` 表示操作可能仍在执行。使用原 `event_id` 查终态，避免重发修改。
- `superplc_service_health` 不访问博途，返回当前操作、最近事件和恢复状态。更换后台前确认没有在途任务和连接。`--stop-if-idle` 仅停止空闲且无工程或运行时连接的后台。下次请求自动启动，刷新 MCP 客户端即可获取新说明。
- 中断后如 `service.recovery_required` 存在，核对事件和实际工程结果后才可用 `--resolve-event <event_id>` 记录已核实。此命令不会执行写入或回滚。

```powershell
.\env\Scripts\python.exe -m src.mcp_main --service-status
.\env\Scripts\python.exe -m src.mcp_main --stop-if-idle
```

## VCI 增量 Pull

项目到工作区的批量更新默认使用状态驱动的增量流程：

1. `superplc_vci_compare_workspace` 比较全部或 `relative_paths` 指定的映射，不调用同步。
2. `superplc_vci_pull_workspace_changed` 默认 `dry_run=true`；确认计划后再传 `dry_run=false`。
3. `Equal` 对象跳过；仅 TIA 侧变化或工作区文件缺失的对象执行 Pull。
4. 工作区单边变化、双边冲突和未知状态不会自动覆盖；结果写入工作区 `reports/`。

TIA V20 优先使用 `Workspace.MappedObjects`、`MappedObject.GetStatus()` 和
`MappedObject.Synchronize()`；V18/V19 自动回退到旧的
`IndividualObjectSynchronizationStatus` 服务。`force=true` 会绕过冲突保护，仅用于明确的强制恢复。

## 专项说明

[经典 S7](docs/S7_RUNTIME.md) · [OPC UA](docs/OPCUA_RUNTIME.md) · [HMI 传输](docs/HMI_TRANSFER_V18_KTP900.md) · [事件与诊断](docs/MCP_HEALTH_AND_EXPERIENCE.md)

## 许可证

MIT，见 [LICENSE](LICENSE)。Siemens、TIA Portal、SIMATIC 是 Siemens AG 的商标。本项目与 Siemens 无关联。

## 相关工程工具

- [SuperEBPro — Weintek EasyBuilder Pro MCP](https://github.com/qocfick-dotcom/weintek-easybuilder-mcp)：威纶通 HMI 工程生成、界面改版、JS 接入与离线验证。
- [QElectroTech MCP](https://github.com/qocfick-dotcom/qelectrotech-mcp)：电气原理图建模、布局审查、跨页关联与 PDF 导出。
