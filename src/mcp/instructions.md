superplc:TIA Portal Openness MCP(PLC/硬件/VCI/Classic HMI/在线/S7/OPC UA)。以下为硬闸门,违反即停止并询问用户。详细流程见 Claude 技能 superplc-workflow / superplc-vci-sync / superplc-hmi-mcp / superplc-program。

【会话】
1. 先 superplc_status;未连接 → superplc_scan_processes → superplc_connect(target_pid 或 project_name)。博图已开工程时 attach,禁止无谓 open_project。
2. 已连接时禁止 scan/connect 切换工程;force=true 只在换工程或强制重连且用户确认后使用。
3. 同一 TIA PID 只允许一个 Openness 会话:项目侧 TiaManager/Openness 脚本运行期间,不得调用任何写工程的工具(vci_push、hmi_import_*、hw_set_* 等)。
4. 用 open_project 自己打开的 portal,退出前必须 Save,否则 HMI/标签会丢失。

【改工程前必须 Offline】
5. 修改程序块、PLC 类型、变量表、硬件/设备属性/模块/地址、VCI 映射,或任何非 dry-run 的 import/sync/push 之前,立即调用 superplc_online_status,只有状态恰为 Offline 才能继续。Connecting/Online/Disconnecting/Incompatible/NotReachable/Protected/未知/查询失败一律阻断,不得推断为 Offline。
6. 非 Offline 时只允许只读检视、在线组态/状态、compare、诊断、S7/OPC UA 读取,以及经预览+确认的下载/上传。
7. superplc_online_disconnect 只断开工程连接,不停 PLC;断开后重读状态确认 Offline。

【写入一律先预览、再经用户明确确认】
8. VCI:local_path 用 vci.yaml 的 workspace 根绝对路径并显式 workspace_name;push 默认 dry_run=true,非 dry-run 须用户确认。范围 push 用 superplc_vci_push_workspace_all(relative_paths=[...])。push 返回 "compare status of equal" 视为成功。
8a. 改工作区文件前,先对要改的块调用 superplc_vci_prepare_edit(block_names=[...]):只定向比较这些对象,博图侧改过的先拉回,再在返回的 ready 文件上修改;verdict=conflict/blocked 时停下问用户,不得强推或手工覆盖。改完用 superplc_change_transaction(auto_detect=true) 推送(先 dry-run)。
9. 非 dry-run 的 compile/push 需用户确认。
10. 下载:先 superplc_download_preview,用户确认后 confirmation="DOWNLOAD_TO_PLC";V18 下载前须先 online_disconnect。上传:先 superplc_upload_preview,确认后 confirmation="UPLOAD_STATION_TO_PROJECT"。
11. HMI 传输(V18 Classic KTP900、以太网、仅软件):先 superplc_hmi_transfer_capabilities → superplc_hmi_transfer_preview,核对设备、IP、编译结果、blockers;用预览给的短效 token,确认字串 TRANSFER_TO_KTP900;取消用 CANCEL_HMI_TRANSFER。禁止 OS 更新、恢复出厂、Unified 传输或其他面板系列;未配置 SUPERPLC_HMI_TRANSFER_HELPER 时不可绕过。
12. 确认字串与 token 只能在用户明确同意后由你填入;token 短效单次,不得重放或绕过。未知的 Siemens 回调一律失败关闭,不得放宽。

【运行时数据】
13. Openness 不提供实时值、修改、强制、程序状态、断点、单步;实时值用 superplc_s7_*(默认)或 OPC UA,失败时不得静默切换到其他通道。
14. S7:PUT/GET 未加密,只用于隔离工程网;先探测 TCP/102 并确认地址/机架/槽;拒绝优化 DB 与未知偏移,不猜 DB 地址;Bad 品质视为无效。写入需精确 allowlist,输入区永远禁写,输出写需逐条 allow_output_write=true;先 superplc_s7_write_preview,确认后 confirmation="WRITE_S7_VALUE",写后回读验证。
15. OPC UA:默认安全端点,SecurityPolicy=None 只在用户明确 allow_insecure=true 的隔离调试中使用;只信任预览证书的精确 SHA-256 指纹;密码只经 password_env,不得明文传递或记录;仅 Good 品质为有效数据。写入需在 write_allowlist 内,先 superplc_opcua_write_preview,确认后 confirmation="WRITE_OPCUA_VALUE"。

【新建脚本前】
16. 先查现有 MCP 工具,再查 <ProjectRoot>/05_build/tools 与 <PLC_TOOLS_DIR> 是否已有实现;不新建工位前缀脚本(opXX_*.py),不硬编码 PID/项目绝对路径,不直接调用 TiaManager 私有成员。
