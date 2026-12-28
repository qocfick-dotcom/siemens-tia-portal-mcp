# SuperPLC 3.5.0 · Siemens TIA Portal MCP

在 Windows 上将 TIA Portal 接入 Codex、Cursor 等 MCP 客户端。支持工程查询、交叉引用、LAD 编辑、定向 VCI 同步、编译、保存及回比。可通过经典 S7、OPC UA 或 Siemens Web API 查询运行数据。

[下载 3.5.0](https://github.com/qocfick-dotcom/siemens-tia-portal-mcp/releases/tag/v3.5.0) · [安装与升级](#安装与升级) · [一次同步](#一次同步) · [在线工程](docs/ONLINE_TOOLS.md) · [后台与恢复](#后台与恢复)

## 3.5.0 更新

- **博途下载配置**　[下载策略](src/download_policy.py) 覆盖 44 种配置类型。预览列出候选决策，实际执行时按阶段、选项和授权范围逐项核实并回读。支持软件程序块和报警文本库的一致性下载。无法核实的选择会中止，不自动扩大范围、重置数据或启停 CPU。
- **工程与运行数据**　[Siemens Web API](docs/WEBAPI_RUNTIME.md) 增加优化 DB 符号读写、诊断、报警和批量回读。[经典 S7](docs/S7_RUNTIME.md) 提供 CPU 模式和质量信息，[OPC UA](docs/OPCUA_RUNTIME.md) 支持批量读取和报警事件订阅。
- **原事件核对**　下载尚未下发、接口已返回及设备回读是不同状态。遇到中断或结果未知时，请先结合原始事件与实际状态核对。不要重复提交。
- **设备授权**　实际 PLC 下载、面板程序传输、实时值写入等受保护操作还需要单独部署的 G97 本人确认服务。源码包不含该服务。缺少服务时这些操作会被拦截，普通离线工程工作不受此依赖限制。

## V20 LAD 工具

可以在本地手写梯形图，生成原生 LAD FC XML，按网络查看接线、修改一段、校验和比较博途回读结果。需要导入新块时，`superplc_import_blocks` 在已绑定的离线工程中检查冲突、导入、编译、回读、建立 VCI 映射、保存并回比。已有映射仍用 `superplc_change_transaction`。

参阅 [LAD 图稿示例、6 个工具和导入边界](docs/LAD.md)。

## 历史实测 · 一次修改三个程序块

> 给三个工位的自动程序各追加一行测试注释。只改这三行，一次写回博途并编译、保存、回比，不下载。告诉我总用时。

在真实的 Windows 工程站和 TIA Portal V20 离线工程上，手机 QQ 把要求交给 [Skydive FieldLink](https://github.com/qocfick-dotcom/skydive-fieldlink)。FieldLink 核对目标和修改范围，SuperPLC 在同一工程会话里完成整批提交。**三块回比全部通过，从机器人收件到 QQ 接口回执用时 39.07 秒。**

| 同一组三块，每块追加一行注释 | FieldLink 9.1.2 + SuperPLC 3.1.0 | FieldLink 9.2.1 + SuperPLC 3.1.1 |
|---|---:|---:|
| 整个任务，含理解与 QQ 回传 | 77.37 秒 | **39.07 秒** |
| 本地校验完成至写回核验结束 | 69.92 秒 | **31.43 秒** |
| 其中，博途原生同步 | 47.70 秒 | **12.57 秒** |
| 其中，博途编译 | 8.30 秒 | 11.77 秒 |

这次主要省在同步。编译反而多用了 3.47 秒。两端软件和工程冷热状态都有变化，每个组合各测一次，不能把差值全部归给某一个版本。[看第二组任务和恢复记录](docs/FIELDLINK.md#两组真机写回)

## 工程同步与核验

- **目标一致。** 已核实目标的客户端可带回 `expected_target` 和 `expected_digest`。共享服务在提交前检查实例、会话代次、进程、工程路径、PLC 及文件内容。目标换了，旧计划不能继续。
- **范围一致。** 受保护的整批请求要求每个文件都待写入。若只有一部分已一致，停止并返回明细。普通同步保留原有的增量语义，整批一致仍返回 `nothing_to_push`。
- **耗时可查。** 同一事务内复用已验证的 VCI 映射，回执给出 `mapping_reused` 和 `phase_ms`。可单看同步、回读、编译和保存，定位哪一步慢。

### 常用能力

| 场景 | 工作方式 |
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

以上计时和联测结果对应表中列出的历史版本。当前版本的本地验证可在仓库根目录执行 `.\env\Scripts\python.exe -B -X utf8 -m unittest discover -s tests`。部分集成测试需要本机 G97 代码或已安装的 Siemens PublicAPI 与 PowerShell 7。缺少前置条件时会跳过对应测试。

**[查看读写样例、复现命令与测试范围 →](docs/FIELDLINK.md)**

## 安装与升级

在 Windows x64 的仓库根目录运行。以下命令使用本次验证过的 Python 3.14。旧版安装应先更新依赖，3.1 的本机后台使用 `pywin32`。

```powershell
py -3.14 -m venv env
.\env\Scripts\python.exe -m pip install -r requirements.txt
.\env\Scripts\python.exe -m src.mcp_main --inspect
```

自检应显示 `superplc_mcp` 和 `3.5.0`。MCP 握手提供 **171 个工具**。仓库原名 `superplc-mcp`，已有客户端可继续使用 `superplc` 和原 Python 入口。

访问工程需要已授权的 TIA Portal、Openness 和相应的 Windows 用户组权限。Siemens DLL、手册与 PublicAPI XSD 不随仓库分发。需要 LAD/FBD/GRAPH 分析时，从自己的 TIA 安装获取对应版本并放到 `schema/PublicAPI/`。`.cursor/` 中的技能与规则为可选示例，`<PLC_TOOLS_DIR>` 指项目方已有的工具目录。

### 设备操作依赖

公开版从运行 MCP 的 Python 环境读取受信的 G97 后端。使用上面的虚拟环境时，入口是 `env\fieldlink-g97\g97.py`。部署方需单独提供与 `require_owner` 和 `finish` 接口兼容的本人确认服务，并保护其文件权限。不要从工程文件、聊天消息或不受信任的目录加载授权代码。工具的预览令牌和确认参数不能代替本人确认。

[KTP900 面板传输](docs/HMI_TRANSFER_V18_KTP900.md) 还需另行配置已验证的辅助程序。下载的 `stop_before` 和 `start_after` 必须保持 `false`，启停须独立授权。更新代码后，请在维护窗口检查实际运行的后台版本。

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

[Siemens Web API](docs/WEBAPI_RUNTIME.md) · [经典 S7](docs/S7_RUNTIME.md) · [OPC UA](docs/OPCUA_RUNTIME.md) · [HMI 传输](docs/HMI_TRANSFER_V18_KTP900.md) · [事件与诊断](docs/MCP_HEALTH_AND_EXPERIENCE.md)

## 许可证

MIT，见 [LICENSE](LICENSE)。Siemens、TIA Portal、SIMATIC 是 Siemens AG 的商标。本项目与 Siemens 无关联。

## 相关工程工具

- [SuperEBPro — Weintek EasyBuilder Pro MCP](https://github.com/qocfick-dotcom/weintek-easybuilder-mcp)：威纶通 HMI 工程生成、界面改版、JS 接入与离线验证。
- [QElectroTech MCP](https://github.com/qocfick-dotcom/qelectrotech-mcp)：电气原理图建模、布局审查、跨页关联与 PDF 导出。
