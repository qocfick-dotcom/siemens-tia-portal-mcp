---
name: superplc-vci-sync
description: 博途 VCI 工作区准备、增量同步、映射检查与冲突处理。
---

# 已有工程同步

1. 复用已核实的工程、PID、PLC 和项目配置中的 workspace_name、绝对 local_path。新客户端先用 superplc_session 核对一次。已有映射按实际 relative_paths 选取。初建或缺映射才创建工作区、建壳、Connect。
2. 编辑前按需一次 superplc_vci_prepare_edit，复用就绪文件。保留本地编辑，冲突只处理相关项。已编辑好且明确同步的文件直接进入校验，不重复准备。仅改本地到此为止。
3. 按项目已有规则校验本次文件，确认实际扫描目标。SuperPLC 3.1 同一工作区一次 superplc_change_transaction(workspace_name, local_path, relative_paths, dry_run=false)。普通同步无需固定确认串。目标、Offline、预演、串行推送、编译、保存和回比由服务完成。不再前后插入状态、比较、编译或保存调用。
4. applied 查看 changed、编译、保存及 post_compare。nothing_to_push 表示已一致。applied_compile_failed 表示已导入但未保存，按诊断修正。未知结果查原 event_id 和实际状态，不盲重发。用户只要预演时用 dry_run=true，要求按该预演执行时带回 expected_digest。仅在明确需要副本时传 backup=true。

已有批准不重问。不要扩大路径、强推或删除对象。旧版服务按实际 schema 执行。下载、传输与运行值写入独立授权。
