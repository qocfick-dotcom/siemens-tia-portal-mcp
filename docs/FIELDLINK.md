# 用 Skydive FieldLink 验证 SuperPLC 3.1 的读写

现场说“这个信号为什么没变”，可能需要查三个不同的结果。程序里谁写它，运行时读到什么值，以及一次授权修改有没有真正生效。FieldLink 把请求和工作站上下文关联起来，SuperPLC 提供程序、数值和工程变更的结果。

[FieldLink 仓库](https://github.com/qocfick-dotcom/skydive-fieldlink) · [本次验证的 FieldLink 版本](https://github.com/qocfick-dotcom/skydive-fieldlink/tree/0ce8f75ed641e59df0f2a1aed641a9b18163ebf5) · [SuperPLC 安装](../README.md#安装与升级)

## 先看一组读写结果

| 测试 | 观察到的结果 | 用到的环境 |
|---|---|---|
| 查谁写了一个变量 | 子级引用中的写入位置可以返回。引用枚举失败时标为部分结果，避免误列为未使用标签。 | 模拟 Openness 引用树 |
| 连续读两个 S7 点 | 同一模拟 DB 的整型值 `1234` 和布尔值 `true` 经一次底层读取返回。 | SuperPLC 内存传输层 |
| 从 FieldLink 核对工程写回范围 | 缺少 Offline 证据时无法匹配。预演后改动文件时原计划失效。恢复审阅的内容后，模拟提交、编译、保存和回比通过。 | 公开版 FieldLink `Review` 与 SuperPLC 事务服务 |
| 写一个模拟布尔点 | 读到 `false`，预演后写调用数为 0。FieldLink 将正式请求分到确认流程。测试模拟同意后读回 `true`，同一令牌再次提交被拒，底层写调用总数为 1。 | 公开版 FieldLink 审批策略与 SuperPLC 模拟 S7 |
| 订阅并修改 OPC UA 计数器 | 初读 `1`，订阅收到 `2`，授权测试写入后返回 `3`。重复令牌被拒。 | SuperPLC 与 `127.0.0.1` 测试服务，独立于 FieldLink |

测试中的值均来自样例。公开版 FieldLink 的测试直接调用其策略代码，未连接 QQ 或实体 PLC。正式请求进入确认流程只说明路由正确。测试在内存中模拟批准，没有验证手机投递或现场执行。

## 两条常用路径

### 查询一次异常

1. 先确认已绑定的工程路径、PID 和 PLC。可以按名称用 `superplc_inspect` 读取程序。要定位写入者，对 `superplc_xref` 传入如下参数。

```json
{"object_names":["DemoReady"],"object_kind":"tag","access_filter":"write"}
```

2. 查看每个对象的 `write_locations`、`ok` 和 `truncated`。遇到截断或间接寻址，继续查相关块和调用者。工程引用只说明潜在写入位置。
3. 需要实测值时，使用已核实的 S7 或 OPC UA 连接。`superplc_snapshot` 批读多个点，保存采样时间和质量。以下示例仅适用于已配置对应符号的测试目录。

```json
{"protocol":"s7","targets":["DB_Auto.Step","DB_Auto.Run"]}
```

4. 若现象只持续一瞬间，使用 S7 watch 或 OPC UA subscribe 记录变化。结合现场画面时，要分别标明数值和画面的采集时间。

### 修改一行注释并核实写回

例如“把 Demo 块里的等待注释改为等待到位，其他逻辑保持原样，同步到博途，不下载”。

- **直接调用 SuperPLC** 时，对已有映射传明确的 `relative_paths` 和 `dry_run=false`。无变化时结束，有变化时检查 `changed`、`compile.error_count`、`save.ok` 和 `post_compare.verified`。
- **由 FieldLink 审阅** 时，按客户端流程保留预演。3.1 在 `dry_run_ok` 中继续返回 `required_confirmation`，供老客户端原样带回。支持版本校验的客户端还可将 `digest` 作为 `expected_digest` 传回。文件或工程发生变化后重新核对。
- **本机扩展版联测** 使用临时 SCL 文件，将注释从 `// before` 改为 `// after`。实际 FieldLink 修改流程调用 SuperPLC 的准备、预演和正式提交接口，依次收到 `ready`、`dry_run_ok`、`applied`。模拟博途侧记录了 1 次同步、1 次编译和 1 次保存，最终回比通过。该流程使用本机扩展版，公开版可复现下方两项策略测试。

工程保存、CPU 下载和运行值写入分别核实。需要处理结果不明的任务时，先查原 `event_id`。客户端收到请求或发送回执都不能单独证明设备已执行。

## 在 Windows 离线复现

先按 [README](../README.md#安装与升级) 在 SuperPLC 仓库根目录建立环境。以下命令无需打开博途或连接 PLC。OPC UA 测试会临时监听本机回环地址的 48661 端口。

```powershell
$python = ".\env\Scripts\python.exe"
& $python -B -X utf8 -m unittest discover -s tests
& $python -B -X utf8 -m unittest scripts.dev.test_s7_runtime scripts.dev.test_opcua_runtime
```

本次在 Windows x64、Python 3.14.4 下完成 170 项核心测试和 9 项运行时测试。示例测试中使用明文的 OPC UA 回环端点仅供本机测试。实际接入见 [S7 运行时](S7_RUNTIME.md) 和 [OPC UA 运行时](OPCUA_RUNTIME.md)。

### 另测公开版 FieldLink

只需要 FieldLink 源码和导入审批模块所需的 SDK。以下命令将指定版本放入一个新的相邻目录。已有对应版本时直接使用其路径。无需填写账号、令牌或项目地址。

```powershell
git clone https://github.com/qocfick-dotcom/skydive-fieldlink.git ..\fieldlink-compat
git -C ..\fieldlink-compat switch --detach 0ce8f75ed641e59df0f2a1aed641a9b18163ebf5
.\env\Scripts\python.exe -m pip install qqbot-agent-sdk==1.2.2
.\env\Scripts\python.exe -I -B -X utf8 scripts\dev\test_fieldlink_compat.py ..\fieldlink-compat
```

预期 `test_reviewed_vci_sync` 和 `test_s7_read_and_reviewed_write` 均为 `ok`。可直接检查[兼容测试](../scripts/dev/test_fieldlink_compat.py)、[MCP 写回回执测试](../tests/test_bound_scope.py)、[S7 模拟传输](../scripts/dev/test_s7_runtime.py)和 [OPC UA 本机测试](../scripts/dev/test_opcua_runtime.py)。
