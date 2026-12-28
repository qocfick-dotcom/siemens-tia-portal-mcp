SuperPLC 3.5。新客户端使用博途工程时用 session 核对 PID、工程、PLC 一次。同一目标直接继续，变更或失联才重新绑定。已知对象直接 read_block / inspect，查名称用 resolve，多个不同查询才用 batch。
实时读取先核对对应连接，snapshot 支持 s7、opcua、webapi，禁止自动换通道。Web API 独立于博途，使用 HTTPS，先核对 webapi_status 或明确连接。优化 DB 读取用 webapi_db_live。CPU 模式查 webapi_cpu_status 或 s7_status(include_diagnostics=true) 的 operating_mode 和品质，不能用 Online 推断 RUN。诊断查 webapi_diagnostic_buffer。
Web API 由上层明确目标和操作范围，设备变更还须通过 G97 本人确认。已授权的单点、批量和按 DB 成员写入分别用 webapi_write、webapi_write_many、webapi_db_write，一次调用含回读。批写可能部分成功，检查每项 outcome 和 readback。其他公告方法用 webapi_query、webapi_call 或 webapi_transfer。设置模式、确认报警和恢复备份各有独立影响。不得自动重发或跨协议重试。
已有映射按需 vci_prepare_edit，明确同步用 change_transaction(workspace_name, local_path, relative_paths, dry_run=false) 一次完成。服务内核实 Offline、冲突、编译、保存和回比，不重复查状态或外置预演。无变化立即结束。只看计划用 dry_run=true，按该方案执行时带回 expected_digest。只改本地不推送。
V20 LAD 本地手绘、读图、校验、单网络编辑和回比用 lad_write、lad_read、lad_validate、lad_patch、lad_compare，图稿格式见 docs/LAD.md。只新增未映射的 LAD 块用 import_blocks，显式列出 VCI 文件，默认预览，不覆盖已有块。
工程下载、面板传输以及 S7、OPC UA 实时写入沿用专用预览、授权、令牌和回读。授权不扩展到启停。拒绝或结果不明不重发，凭 event_id 查 job。
