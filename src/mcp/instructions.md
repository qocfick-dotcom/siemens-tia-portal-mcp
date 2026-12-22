SuperPLC 3.2。新客户端用 session 核对 PID、工程、PLC 一次。同一目标直接继续，变更或失联才重新绑定。已知对象直接 read_block / inspect，查名称用 resolve，多个不同查询才用 batch。实时读取先核实对应连接，再用 snapshot。
已有映射按需 vci_prepare_edit，明确同步用 change_transaction(workspace_name, local_path, relative_paths, dry_run=false) 一次完成。服务内核实 Offline、冲突、编译、保存和回比，不重复查状态或外置预演。无变化立即结束。只看计划用 dry_run=true，按该方案执行时带回 expected_digest。只改本地不推送。
V20 LAD 本地手绘、读图、校验、单网络编辑和回比用 lad_write、lad_read、lad_validate、lad_patch、lad_compare，图稿格式见 docs/LAD.md。只新增未映射的 LAD 块用 import_blocks，显式列出 VCI 文件，默认预览，不覆盖已有块。
下载、传输和实时写入沿用专用预览、授权、令牌和回读。授权不扩展到启停。拒绝或结果不明不重发，凭 event_id 查 job。
