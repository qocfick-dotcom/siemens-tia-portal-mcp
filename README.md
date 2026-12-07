# SuperPLC — Siemens TIA Portal MCP

**西门子博图 PLC、硬件与 HMI 工程自动化工具**

MCP server for Siemens TIA Portal: PLC programming, hardware configuration, VCI synchronization and HMI engineering via Openness.

TIA Portal Openness MCP 工具，供支持 MCP 的客户端通过 stdio 调用。

仓库：[siemens-tia-portal-mcp](https://github.com/qocfick-dotcom/siemens-tia-portal-mcp)（原名 `superplc-mcp`）。工具品牌为 SuperPLC；`superplc` MCP 配置、工具前缀和 Python 入口沿用原名称，已有安装无需因仓库改名而重新配置。

## 目录说明（MCP 运行必需 vs 可选）

| 路径 | 必需 | 说明 |
|------|------|------|
| `src/` | **是** | Python 源码：MCP 协议、Openness 封装、VCI/HMI/硬件工具 |
| `main.py` | **是** | 入口别名，等价 `python -m src.mcp_main` |
| `requirements.txt` | **是** | 依赖清单；重建 venv 时用 |
| `env/` | **是** | Python 虚拟环境（含 `mcp`、`pythonnet` 等） |
| `schema/PublicAPI/` | **是** | 博图 PublicAPI XSD；LAD/FBD/GRAPH 分析与 patch 工具依赖 |
| `.cursor/skills/` | 推荐 | Agent 调用 MCP 时的技能说明（HMI/VCI/工作流） |
| `.cursor/rules/` | 推荐 | MCP 会话与核心流程规则 |

**不必放在本目录（运行时按需生成或属于具体 PLC 项目）：**

| 路径 | 原因 |
|------|------|
| `workspace/`、`mirror/`、`_workspace/` | 开发/镜像用 PLC 导出，非 MCP 服务本体 |
| `docs/` | 参考文档（体积大），与 MCP 启动无关 |
| `vci_workspace/` | 示例 VCI 工作区，应在各 TIA 项目 `.workspace` 维护 |
| `05_build/`、`logs/`、`tests/` | 构建报告、日志、单元测试 |
| `SuperPLC.pyproj`、`.vs/` | Visual Studio 工程文件 |

## 外部依赖（不在本目录）

- 已安装 **TIA Portal**（Openness DLL 由 `src/tia_bootstrap.py` 自动搜索）
- 博图进程：连接/编译/VCI 等工具需 TIA 已打开或可 attach
- 用户数据：`%LOCALAPPDATA%\SuperPLC\`（配置、日志，首次启动自动创建）

## VCI 增量 Pull

项目到工作区的批量更新默认使用状态驱动的增量流程：

1. `superplc_vci_compare_workspace` 比较全部或 `relative_paths` 指定的映射，不调用同步。
2. `superplc_vci_pull_workspace_changed` 默认 `dry_run=true`；确认计划后再传 `dry_run=false`。
3. `Equal` 对象跳过；仅 TIA 侧变化或工作区文件缺失的对象执行 Pull。
4. 工作区单边变化、双边冲突和未知状态不会自动覆盖；结果写入工作区 `reports/`。

TIA V20 优先使用 `Workspace.MappedObjects`、`MappedObject.GetStatus()` 和
`MappedObject.Synchronize()`；V18/V19 自动回退到旧的
`IndividualObjectSynchronizationStatus` 服务。`force=true` 会绕过冲突保护，仅用于明确的强制恢复。

## Cursor MCP 配置

全局配置：`%USERPROFILE%\.cursor\mcp.json`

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

## 自检

```powershell
cd C:\path\to\siemens-tia-portal-mcp
$env:PYTHONPATH = (Get-Location).Path
$env:SUPERPLC_APP_ROOT = (Get-Location).Path
.\env\Scripts\python.exe -m src.mcp_main --inspect
```

应输出 `serverName: superplc_mcp`、`version: 2.0.0`。

## 重建虚拟环境（可选）

```powershell
cd C:\path\to\siemens-tia-portal-mcp
py -3.14 -m venv env
.\env\Scripts\pip install -r requirements.txt
```

## 源位置

自 `C:\Antigravity_Workspace\SuperPLC` 精简复制（2026-06-29）。

## 未随仓库发布的文件

以下文件受 Siemens 版权保护，未包含在本仓库中，请从自己的 TIA Portal 安装中获取：

- `schema/PublicAPI/`：从 `<TIA 安装目录>\PublicAPI\` 复制（LAD/FBD/GRAPH 分析需要）。
- Openness 系统手册：从 Siemens 官网下载《TIA Portal Openness：用于工程组态工作流自动化的 API》。

需要已授权的 TIA Portal 与 Openness 用户组权限才能运行。

## 许可证

MIT，见 [LICENSE](LICENSE)。Siemens、TIA Portal、SIMATIC 是 Siemens AG 的商标；本项目与 Siemens 无关联。

## 相关工程工具

- [SuperEBPro — Weintek EasyBuilder Pro MCP](https://github.com/qocfick-dotcom/weintek-easybuilder-mcp)：威纶通 HMI 工程生成、界面改版、JS 接入与离线验证。
- [QElectroTech MCP](https://github.com/qocfick-dotcom/qelectrotech-mcp)：电气原理图建模、布局审查、跨页关联与 PDF 导出。
