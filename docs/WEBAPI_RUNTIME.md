# SuperPLC 3.5.0 · Siemens Web API 使用指南

**写优化 DB 首选 `superplc_webapi_db_write`。** 单个符号用 `superplc_webapi_write`，跨 DB 或混合格式用 `superplc_webapi_write_many`。按符号访问 PLC 实时值，不依赖固定偏移，无需打开博途。只有监控表、历史快照组合查询另需工程绑定。

上层工具负责授权目标、方法、变量、值和文件范围。设备变更还需通过单独部署的 G97 本人确认。缺少确认服务或确认失效时，受保护的操作会被拦截。工具完成 HTTPS 身份核对、请求发送、结果关联和写后回读。CPU 仍会执行自身账户权限、变量访问属性、固件支持范围和联锁。工具不会自动改变组态、切换 CPU 模式、重发请求或转用其他协议。原有工程下载、S7 和 OPC UA 工作流保持不变。

### 升级后确认版本

查看 `superplc_service_health.server_version`。已绑定工程的旧后台会继续使用原版本。等旧后台正常退出后重新连接并刷新 MCP 工具列表，确认版本为 `3.5.0` 且能看到 `superplc_webapi_db_write`。仅刷新客户端可能仍会连到旧后台。

如需手动切换，在维护窗口于安装目录执行 `.\env\Scripts\python.exe -m src.mcp_main --service-status`。确认无工程绑定、运行时连接、执行中任务或待核实事件后，可用 `.\env\Scripts\python.exe -m src.mcp_main --stop-if-idle` 退出空闲后台。不要强制结束已绑定的进程。

## 连接与核对

1. 核对目标设备和已授权的接口。已有会话先用 `superplc_webapi_status` 查看主机、端口、证书、最后成功时间以及可用方法。它只检查本地状态。其他客户端切换了会话后需要重新核实。
2. `superplc_webapi_certificate(host, port=443)` 仅做 TLS 握手。预览结果自身不能证明设备身份。默认用系统受信 CA 校验主机名，也可指定本机绝对路径的 PEM 文件 `ca_file`，或提供通过可信渠道独立核实的叶证书 `certificate_sha256` 指纹。指纹必须精确匹配。不会保存信任、关闭验证或跟随重定向。
3. 可选的 `superplc_webapi_discover` 登录前查询指定设备的公开元数据，默认 Api.Browse，也支持 Api.GetAuthenticationMode 等。已有连接直接复用。新建连接调用 `superplc_webapi_connect`，传 host 和可选 port、timeout（1 到 30 秒）、mode（static、disabled、local、umc）。具名账户同时提供 username 和 password_env。后者填写后台进程已有的专用环境变量名，例如 `SUPERPLC_WEBAPI_OPERATOR_PASSWORD`。不要把密码写入 MCP 参数。省略账号仅请求 Anonymous，旧项目可指定 Everybody。
4. 连接结果和 status 返回 `methods`（当前 CPU 公告的所有方法）、`permissions`、`read_methods`、`potential_changes`、`session_methods`、`login_info` 和 `variable_access`。原有 `authorized_methods` 只估计可用读方法。写变量看 write_method 和 write_value，回读看 read_value，诊断通常需要 read_diagnostics，系统日志需要 read_syslog。权限信息仅用于提示，实际结果由 CPU 返回。DB 及各级成员还需允许外部访问和写入。
5. `superplc_webapi_disconnect` 登出并丢弃本地令牌。空闲 120 秒、证书变化或会话异常后，先核实状态并清理该连接，再按需要明确登录。不会自动重连、重放或改用其他协议。会话的 logout 字段区分已确认、无需登出和未确认。

## 优化 DB 写入

以下示例仅说明上层传入的 JSON，使用虚构设备变量。核对连接后，上层可直接调用一次，无需先请求 SuperPLC 发放操作令牌。

**同一 DB 写多个成员** · `superplc_webapi_db_write`

```json
{
  "var": "DB_Recipe",
  "members": {
    "Station[2].Speed": 12.5,
    "Station[2].Enabled": false,
    "Grid[1,2].Count": 0,
    "BatchName": "A-015"
  }
}
```

也可把 `var` 指向结构体分支，例如 `DB_Recipe.Station[2]`，此时成员名为 `Speed`、`Enabled`。变量名本身含点或方括号时，使用浏览返回的完整 STEP 7 引号格式。

**单点** · `superplc_webapi_write`

```json
{"target":"DB_Recipe.Station[2].Speed","value":12.5}
```

**跨 DB 和不同格式** · `superplc_webapi_write_many`

```json
{"items":[
  {"target":"DB_Recipe.Id","value":"9007199254740993"},
  {"target":"DB_Display.Flags","mode":"raw","value":[0,255]}
]}
```

- `simple` 默认使用 JSON 布尔值、数值和文本。LINT、ULINT、LWORD 等 64 位整型使用十进制字符串，避免精度丢失。时间类型按西门子规定的单位传递。复杂类型优先按成员写入。`raw` 使用 0 到 255 的字节数组，由调用方确认类型、编码及长度。参见[数据类型](https://docs.tia.siemens.cloud/r/simatic_s7_1500_et_200mp_manual_collection_enus_21/comprehensive-information/cpu-function-manuals/web-server/api-application-programming-interface/reading-and-writing-process-data/supported-data-types)和[PlcProgram.Write](https://docs.tia.siemens.cloud/r/simatic_s7_1500_et_200mp_manual_collection_enus_21/comprehensive-information/cpu-function-manuals/web-server/api-application-programming-interface/reading-and-writing-process-data/plcprogram.write)。
- 一批 1 到 500 项。发送前校验整个输入，按请求字节量分包，按 JSON-RPC ID 匹配回执。**批写不具备原子性，也不保证执行先后**。不要同批写同一符号或相互重叠的父子成员。前一包未全成功时后续包标记未发送。不会回滚或补写。
- 只回读 PLC 明确接受的项。外层查看 `ok` 和 `data.result`，批量查看 `data.result.items`。每项带目标、请求值、接受状态、时间、验证结果以及可用的回读值。REAL 的单精度舍入仅在元数据证实为 REAL 时按相应精度比较。回读反映采样瞬间，后续 PLC 周期仍可修改实时值。

| outcome | 含义与处理 |
| --- | --- |
| verified | PLC 已接受且回读一致 |
| changed | PLC 已接受，回读发生变化。检查程序周期覆盖、类型或其他写入来源 |
| accepted_unverified | 已接受，回读不可用。检查读权限及质量，避免重复写入 |
| rejected / not_sent | PLC 明确拒绝，或该项未发送。查看 error 和错误码 |
| partial | 同批各项结果不同，逐项检查 |
| unknown | 回执不完整或执行结果无法确定。用原 event_id 查 superplc_job、service_health 和实际设备状态，不要重放 |

## 读取和诊断

下表的工具名省略统一前缀 `superplc_`，变量名称均为示例。

| 工具 | 参数示例 | 结果 |
| --- | --- | --- |
| webapi_browse | `{"types":["data_blocks"],"limit":20}` | 列出可见数据块 |
| webapi_browse | `{"var":"\"DB_Auto\"","mode":"children"}` | 直接成员、类型和数组维度 |
| webapi_read | `{"target":"DB_Auto.Step"}` | 单值与采样时间 |
| webapi_read_many | `{"targets":["DB_Auto.Step","DB_Auto.Ready"]}` | 最多 500 个符号，按请求顺序返回 |
| webapi_db_live | `{"var":"DB_Auto","members":["Step","Station[2].Ready"]}` | 直接读取指定相对路径，不扫描其他成员 |
| webapi_db_live | `{"var":"DB_Auto.Station[2]","limit":50,"max_depth":3}` | 按实际数组下界和层级展开。检查 truncated、issues 和 complete |
| snapshot | `{"protocol":"webapi","targets":["DB_Auto.Step","DB_Auto.Ready"]}` | 严格批读，任何无效项都会标记失败，保留有效项 |
| webapi_cpu_status | `{"details":true}` | CPU 实际模式，附可用的身份、时间及性能数据 |
| webapi_diagnostic_buffer | `{"count":20,"language":"auto","detailed":true}` | 诊断事件、时间和可用的说明与帮助文本 |
| webapi_alarms | `{"count":20,"language":"zh-CN"}` | 当前报警，可按 alarm_id 单独查询 |
| webapi_syslog | `{"count":10,"first":0}` | 系统日志，独立于诊断缓冲区 |
| webapi_cpu_info | `{"section":"performance"}` | 周期、通信负载、内存。另支持 identity、time、project、communication、safety、redundancy、api |
| webapi_modules | `{"view":"browse"}` | 浏览模块。按已核实的 hwid 查 status、leds、identification、parameters 或 safety |
| webapi_technology | `{}` | 浏览工艺对象。传入 targets 查询指定变量 |
| watch_table_live | `{"table_name":"工位监视","protocol":"webapi"}` | 按监控表原顺序读取。也可明确指定 s7 使用已知绝对地址或已建目录 |
| db_snapshot_compare | `{"block_name":"DB_Auto","members":["Step","Ready"]}` | 将博途已有的历史快照与 Web API 实际值比较，不创建或恢复 PLC 快照 |

## 结果判读

- Web API 的 observed_at 为客户端 UTC 接收时间。批读可能跨越多个 PLC 扫描周期。实时值不能证明某个分支在执行时的状态，也不能代替 Trace。
- 单点查看 good，批量检查每行 ok、good、错误和整体 complete。raw 模式保留原始字节。空值、不可读成员及过期结果不能当作 0 或 FALSE。子树展开默认最多 100 项，最多 32 次浏览，超限时可指定更小分支或成员。
- 读取 CPU 模式查看 operating_mode、good、source。部分可选方法缺失时看 errors，不用连接状态、开关位置或变量可读推断 RUN。
- 诊断和报警的 auto 语言优先已激活的中文，其次英文，再取其他可用语言。语言不可用时保留事件 ID 和 warning。
- 监控表与快照比较前，分别核对工程和运行时是否指向同一设备。结果含 target 与 live_target。快照有结构变化、缺少日期或无法安全转换类型时比较为 unknown。监控表不取强制表或修改值。

## 其他官方功能

以下按西门子 V21 的[固件与方法表](https://docs.tia.siemens.cloud/r/simatic_s7_1500_et_200mp_manual_collection_enus_21/comprehensive-information/cpu-function-manuals/web-server/api-application-programming-interface/supported-clients)核对调用入口。表内 86 种方法分为 45 种查询、30 种命令或管理操作、9 种票据传输和 2 种登录登出方法。此处统计接口映射，实际可用范围以目标 CPU、固件、组态和账户为准。3.4.0 的测试使用本机模拟端，未逐项连接真实 CPU 验证。

| 工具（省略 superplc_） | 对应功能 |
| --- | --- |
| webapi_query | `{"method":"Project.ReadLanguages","params":{}}`。只读调度，覆盖 read_methods，也可查询文件、WebApp 资源、Web 服务器设置和会话信息 |
| webapi_call | 传官方方法全名和命名参数 params。覆盖 CPU 公告的普通 JSON-RPC 方法，包括固件新增方法。上层须按方法和参数判定影响 |
| webapi_set_mode | mode 为 run 或 stop，R/H CPU 按配置提供 redundancy_id。分别检查 outcome、readback、mode_matches。accepted 仅表示请求受理 |
| webapi_acknowledge | id 取报警记录的确认标识，操作结果可重新查询报警列表核实 |
| webapi_set_time | timestamp 使用 ISO 8601 的 UTC 时间字符串，返回可用的时钟回读 |
| webapi_transfer | 文件、WebApp 资源、服务数据、性能记录、备份、恢复及下载后清除日志。使用专用票据传输 |
| webapi_connect / webapi_disconnect | 负责登录、会话令牌和登出 |

### 通用调用

按 `webapi_status.methods` 中的原名传递，省略无参数方法的 params。上层可以用 `webapi_query` 调用已分类查询，其余普通方法用 `webapi_call`。以 PLC 公告的新方法为准，工具不会推测未识别方法为无副作用读取。

- `PlcProgram.Write` 使用官方参数 var、value 和可选 mode，与专用写入工具共用回读流程。
- `Plc.SetTimeSettings`、`Redundancy.RequestChangeSystemState`、`WebServer.ChangeResponseHeaders` 和 `WebServer.SetDefaultPage` 在受理后尝试查询对应状态。其他管理功能还包括模块 LED 闪烁、文件及目录的改名和删除、WebApp 的创建、页面、资源属性、版本及可见性管理等。调用后根据实际功能核实效果。
- `Api.ChangePassword` 使用已登录本地账户，params 提供 new_password_env 专用环境变量名。当前凭据由工具注入，成功后登出。清理原连接，使用新凭据明确重连。不要把密码、令牌或票据写入日志。
- 通过 `Api.BrowseTickets` 查询本会话票据，`Api.CloseTicket` 关闭指定票据。常规文件调用由工具自动处理这两步。

### 文件与备份

`superplc_webapi_transfer` 使用 method、params、local_path。local_path 是后台本机绝对文件路径，父目录应存在。下载默认不覆盖本地文件，覆盖需在上层明确选择 overwrite。可传 expected_sha256 校验内容。结果包含方向、字节数、摘要及票据状态等可用信息。

| 方向 | 官方方法 | params |
| --- | --- | --- |
| 下载或上传 | Files.Download、Files.Create | resource |
| 下载 | WebApp.DownloadResource | app_name、name |
| 上传 | WebApp.CreateResource | app_name、name、media_type、last_modified，可附 visibility 和 etag |
| 下载 | Modules.DownloadServiceData | hwid |
| 下载 | PlcProgram.DownloadProfilingData | 空对象 |
| 下载后清除 | DataLogs.DownloadAndClear | resource。会清除远端数据，失败时查看 recovery_path |
| 备份或恢复 | Plc.CreateBackup、Plc.RestoreBackup | 空对象，恢复所需当前账户凭据由工具提供 |

**恢复可能格式化装载存储器并使 CPU 重启。** 备份和恢复按官方要求在 STOP 条件下执行。工具不会代为停机或启动。每次恢复只处理一个传输阶段，检查 restore_phase、requires_verification 和实际设备。重启后由上层独立核实目标、阶段及是否需要后续操作。保留原事件，不自动续传。详见[西门子恢复流程](https://docs.tia.siemens.cloud/r/simatic_s7_1500_et_200mp_manual_collection_enus_21/comprehensive-information/cpu-function-manuals/web-server/api-application-programming-interface/backing-up-and-restoring-the-configuration/plc.restorebackup)。

## 版本依据

S7-1500 标准、T、F 型常见固件从 V2.8 支持符号读取、V2.9 支持运行模式、V3.1 支持诊断缓冲区和报警、V4.0 支持工艺对象，V4.1 才有部分模块和性能接口。以实际公告和权限为准。参见[西门子固件与方法表](https://docs.tia.siemens.cloud/r/simatic_s7_1500_et_200mp_manual_collection_enus_21/comprehensive-information/cpu-function-manuals/web-server/api-application-programming-interface/supported-clients)和[经典 S7-1200 的独立支持范围](https://docs.tia.siemens.cloud/r/simatic_s7_1200_manual_collection_enus_20/web-server/user-defined-web-pages/web-api)。
