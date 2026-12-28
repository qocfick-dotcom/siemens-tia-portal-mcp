from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.mcp.schemas import DEFAULT_TOOL_SPECS, ToolSpec, artifact, base_response
from src.lad.local import SPECS as LAD_LOCAL, run as run_lad
from src.mcp.webapi import WEB_READS, WEB_SPECS


# Positive list only. Low danger does not imply read-only (save, disconnect, export).
READ_ONLY_TOOLS = frozenset({
    *WEB_READS, "superplc_webapi_certificate",
    "superplc_lad_read", "superplc_lad_compare", "superplc_lad_validate",
    "superplc_status", "superplc_project_tree", "superplc_read_block", "superplc_read_tag_table", "superplc_read_hmi", "superplc_xref", "superplc_unused_tags",
    "superplc_hw_read_device", "superplc_hw_read_module_addresses", "superplc_hw_list_profidrive_identifiers",
    "superplc_hmi_list", "superplc_hmi_status", "superplc_hmi_list_screens", "superplc_hmi_list_screen_templates", "superplc_hmi_list_tags",
    "superplc_hmi_list_connections", "superplc_hmi_list_text_lists", "superplc_hmi_transfer_status",
    "superplc_online_status", "superplc_online_configuration", "superplc_watch_table_list", "superplc_vci_status", "superplc_vci_dirty_files",
    "superplc_s7_status", "superplc_s7_catalog_status", "superplc_s7_read", "superplc_s7_read_many", "superplc_s7_poll",
    "superplc_opcua_status", "superplc_opcua_read", "superplc_opcua_read_many", "superplc_opcua_poll",
})

_OPERATION_NOTES = {
    "superplc_change_transaction": "普通同步只调一次。明确路径、dry_run=false 即执行，内置预检、编译、保存和回比。",
    "superplc_vci_prepare_edit": "会更新工作区文件。仅用于编辑准备，查询差异用 compare。conflict/blocked 时保护本地修改。",
    "superplc_download_apply": "核对 download_preview、设备身份和装载范围。仅 Offline、can_apply=true 且 blockers 为空时可提交本人确认。禁止自动断开联机。未授权不启停。未知回调停止。",
    "superplc_upload_apply": "先核对 upload_preview 与明确的上传授权。未知回调停止。",
    "superplc_hmi_transfer_apply": "限已支持的 V18 Classic KTP900 以太网软件传输。先核对能力、预览、IP 和阻断项，使用本次短效令牌。禁止 OS 更新及恢复出厂。",
    "superplc_s7_write_apply": "核对精确白名单和预览。禁止输入区，输出逐项授权。用单次令牌并回读。",
    "superplc_opcua_write_apply": "核对白名单和预览，使用单次令牌并回读，只有 Good 数据有效。",
    "superplc_s7_connect": "仅限隔离工程网，核实地址、机架和槽。禁止猜偏移或读优化 DB。输入区禁写，输出需逐项许可。",
    "superplc_opcua_connect": "默认安全端点。精确信任证书指纹，密码仅经 password_env。无安全策略仅限明确授权的隔离调试。",
}


class SuperPLCMCPTools:
    ACTIVE_TOOLS = {
        *WEB_SPECS,
        *LAD_LOCAL,
        "superplc_import_blocks",
        'superplc_hmi_export_connection',
        'superplc_hmi_import_connection',
        'superplc_hmi_generate_layout',
        'superplc_hmi_save_project',
        'superplc_hmi_replace_screen',
        'superplc_hmi_organize_folders',

        "superplc_status",
        "superplc_scan_processes",
        "superplc_connect",
        "superplc_clone_project",
        "superplc_open_project",
        "superplc_close_project",
        "superplc_archive_project",
        "superplc_retrieve_project",
        "superplc_hw_list",
        "superplc_hw_read_device",
        "superplc_hw_catalog_search",
        "superplc_hw_create_device",
        "superplc_hw_set_attributes",
        "superplc_hw_delete_device",
        "superplc_hw_set_module_start_address",
        "superplc_hw_assign_io_system",
        "superplc_hw_plug_module",
        "superplc_hw_read_module_addresses",
        "superplc_hw_list_profidrive_identifiers",
        "superplc_hw_rename_gsd_dap",
        "superplc_project_tree",
        "superplc_vci_status",
        "superplc_ensure_vci_workspace",
        "superplc_vci_update_workspace",
        "superplc_vci_pull",
        "superplc_vci_push",
        "superplc_vci_push_workspace_all",
        "superplc_vci_compare_workspace",
        "superplc_vci_pull_workspace_changed",
        "superplc_vci_connect_blocks",
        "superplc_read_block",
        "superplc_set_block_numbers",
        "superplc_write_scl_block",
        "superplc_create_db",
        "superplc_read_tag_table",
        "superplc_sync_tag_table",
        "superplc_delete_plc_objects",
        "superplc_read_hmi",
        "superplc_hmi_list",
        "superplc_hmi_connect",
        "superplc_hmi_status",
        "superplc_hmi_list_screens",
        "superplc_hmi_export_screen",
        "superplc_hmi_import_screen",
        "superplc_hmi_list_screen_templates",
        "superplc_hmi_export_screen_template",
        "superplc_hmi_import_screen_template",
        "superplc_hmi_list_tags",
        "superplc_hmi_list_connections",
        "superplc_hmi_export_tag_table",
        "superplc_hmi_import_tag_table",
        "superplc_hmi_export_text_list",
        "superplc_hmi_compile",
        "superplc_hmi_transfer_capabilities",
        "superplc_hmi_transfer_preview",
        "superplc_hmi_transfer_apply",
        "superplc_hmi_transfer_status",
        "superplc_hmi_transfer_cancel",
        "superplc_hmi_ensure_tag",
        "superplc_hmi_delete_tags",
        "superplc_hmi_patch_artifacts",
        "superplc_hmi_setup_station_screen",
        "superplc_hmi_write_step_text_list",
        "superplc_hmi_import_text_list",
        "superplc_hmi_list_text_lists",
        "superplc_hmi_read_text_list",
        "superplc_hmi_write_text_list",
        "superplc_hmi_sync_alarms_from_plc",
        "superplc_online_configuration",
        "superplc_online_status",
        "superplc_online_connect",
        "superplc_online_disconnect",
        "superplc_online_compare_software",
        "superplc_watch_table_list",
        "superplc_watch_table_export",
        "superplc_watch_table_import",
        "superplc_download_preview",
        "superplc_download_apply",
        "superplc_upload_preview",
        "superplc_upload_apply",
        "superplc_opcua_endpoints",
        "superplc_opcua_trust_preview",
        "superplc_opcua_trust_apply",
        "superplc_opcua_connect",
        "superplc_opcua_status",
        "superplc_opcua_disconnect",
        "superplc_opcua_browse",
        "superplc_opcua_resolve",
        "superplc_opcua_read",
        "superplc_opcua_read_many",
        "superplc_opcua_subscribe",
        "superplc_opcua_subscribe_alarms",
        "superplc_opcua_poll",
        "superplc_opcua_unsubscribe",
        "superplc_opcua_write_preview",
        "superplc_opcua_write_apply",
        "superplc_s7_probe",
        "superplc_s7_connect",
        "superplc_s7_status",
        "superplc_s7_disconnect",
        "superplc_s7_catalog_build",
        "superplc_s7_catalog_build_project",
        "superplc_s7_catalog_status",
        "superplc_s7_resolve",
        "superplc_s7_read",
        "superplc_s7_read_many",
        "superplc_s7_watch",
        "superplc_s7_poll",
        "superplc_s7_unwatch",
        "superplc_s7_write_preview",
        "superplc_s7_write_apply",
        "superplc_compile",
        "superplc_xref",
        "superplc_unused_tags",
        "superplc_db_start_values",
        "superplc_hw_change_type",
        "superplc_vci_fix_mappings",
        "superplc_vci_initialize_status",
        "superplc_vci_rebuild_workspace",
        "superplc_change_transaction",
        "superplc_online_fingerprint",
        "superplc_vci_dirty_files",
        "superplc_vci_prepare_edit",
    }

    # MCP tool name -> TiaApiFacade action routed to TiaEngineeringExtService.
    EXTENSION_TOOL_ACTIONS = {
        "superplc_import_blocks": "ext_change_transaction",
        "superplc_xref": "ext_cross_references",
        "superplc_unused_tags": "ext_unused_tags",
        "superplc_db_start_values": "ext_db_start_values",
        "superplc_hw_change_type": "ext_hw_change_type",
        "superplc_vci_fix_mappings": "ext_vci_fix_mappings",
        "superplc_vci_initialize_status": "ext_vci_initialize_status",
        "superplc_vci_rebuild_workspace": "ext_vci_rebuild_workspace",
        "superplc_change_transaction": "ext_change_transaction",
        "superplc_online_fingerprint": "ext_fingerprint",
        "superplc_vci_dirty_files": "ext_vci_dirty_files",
        "superplc_vci_prepare_edit": "ext_vci_prepare_edit",
    }

    def __init__(self, runtime):
        self.runtime = runtime
        self.tool_specs: List[ToolSpec] = [spec for spec in DEFAULT_TOOL_SPECS if spec.name in self.ACTIVE_TOOLS]
        self._spec_map = {spec.name: spec for spec in self.tool_specs}

    @property
    def tia_manager(self):
        return self.runtime.get_manager() if self.runtime else None

    def list_tools(self) -> List[Dict[str, Any]]:
        return [
            {
                "name": spec.name,
                "description": (spec.description + " " + _OPERATION_NOTES.get(spec.name, "")).rstrip(),
                "annotations": {"readOnlyHint": spec.name in READ_ONLY_TOOLS},
                "inputSchema": spec.input_schema,
                "metadata": {
                    "danger_level": spec.danger_level,
                    "requires_connection": spec.requires_connection,
                    "category": spec.category,
                },
            }
            for spec in self.tool_specs
        ]

    def get_tool_spec(self, name: str) -> Optional[ToolSpec]:
        return self._spec_map.get(name)

    def _trace_boundary_guard(self, action: str, **data) -> None:
        try:
            log_dir = Path.cwd() / "logs"
            log_dir.mkdir(parents=True, exist_ok=True)
            payload = json.dumps(data, ensure_ascii=False, default=str)
            line = f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S.%f')[:-3]}] {action} | {payload}\n"
            with (log_dir / "connection_boundary_guard.log").open("a", encoding="utf-8") as handle:
                handle.write(line)
                handle.flush()
        except Exception:
            pass

    def _connection_snapshot(self) -> Dict[str, Any]:
        mgr = self.tia_manager
        if mgr is None:
            return {}
        try:
            return mgr._api.connection_snapshot()
        except Exception:
            return {}

    def _manager_has_live_plc(self) -> bool:
        mgr = self.tia_manager
        return bool(
            mgr is not None
            and getattr(mgr, "connected", False)
            and getattr(mgr, "project", None) is not None
            and getattr(mgr, "plc_software", None) is not None
        )

    def _manager_has_project(self) -> bool:
        mgr = self.tia_manager
        return bool(mgr is not None and getattr(mgr, "project", None) is not None)

    def _is_connected(self) -> bool:
        return self._manager_has_live_plc()

    def _connected_boundary_data(self) -> Dict[str, Any]:
        connection = self._connection_snapshot()
        return {
            "connected_boundary": {
                "tia_pid": connection.get("selected_pid"),
                "project_name": connection.get("project_name"),
                "plc_name": connection.get("plc_name"),
                "online": connection.get("plc_connected"),
            }
        }

    def _target_matches_connection(self, arguments: Dict[str, Any]) -> bool:
        connection = self._connection_snapshot()
        if not connection.get("plc_connected"):
            return True
        current_pid = str(connection.get("selected_pid") or "").strip()
        current_project = str(connection.get("project_name") or "").strip().lower()
        current_plc = str(connection.get("plc_name") or "").strip().lower()

        requested_pid = arguments.get("target_pid")
        if requested_pid not in (None, "") and str(requested_pid).strip() != current_pid:
            return False

        requested_project = str(arguments.get("project_name") or "").strip().lower()
        if requested_project and current_project and requested_project not in current_project and current_project not in requested_project:
            return False

        requested_plc = str(arguments.get("target_plc_name") or "").strip().lower()
        if requested_plc and current_plc and requested_plc != current_plc:
            return False

        return True

    def _ensure_connection_boundary(self, name: str, arguments: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        if name not in {"superplc_scan_processes", "superplc_connect"}:
            return None

        connected = self._is_connected()
        force = bool(arguments.get("force") or arguments.get("allow_when_connected") or arguments.get("allow_reconnect"))
        self._trace_boundary_guard(
            "boundary guard check",
            tool=name,
            arguments=arguments,
            connected=connected,
            force=force,
            **self._connected_boundary_data().get("connected_boundary", {}),
        )

        if not connected or force:
            return None

        if name == "superplc_scan_processes":
            return base_response(
                False,
                "scan_processes",
                data=self._connected_boundary_data(),
                error="已连接到 TIA 项目；为避免误切换上下文，默认禁止重复扫描。若确需切换目标，请显式传入 force=true。",
            )

        if self._target_matches_connection(arguments):
            if self._manager_has_live_plc():
                return base_response(
                    True,
                    "connect",
                    data={**self._connected_boundary_data(), "skipped": True},
                    error=None,
                )
            return None

        return base_response(
            False,
            "connect",
            data=self._connected_boundary_data(),
            error="已连接到另一个 TIA 项目；为避免误连错误项目，拒绝自动重连。若用户确认切换目标，请显式传入 force=true。",
        )

    def _ensure_connected(self, name: str) -> Optional[Dict[str, Any]]:
        no_connection_tools = {
            *WEB_SPECS,
            "superplc_hmi_generate_layout",
            "superplc_status",
            "superplc_vci_dirty_files",
            "superplc_scan_processes",
            "superplc_connect",
            "superplc_clone_project",
            "superplc_open_project",
            "superplc_retrieve_project",
            "superplc_opcua_endpoints",
            "superplc_opcua_trust_preview",
            "superplc_opcua_trust_apply",
            "superplc_opcua_connect",
            "superplc_opcua_status",
            "superplc_opcua_disconnect",
            "superplc_opcua_browse",
            "superplc_opcua_resolve",
            "superplc_opcua_read",
            "superplc_opcua_read_many",
            "superplc_opcua_subscribe",
            "superplc_opcua_subscribe_alarms",
            "superplc_opcua_poll",
            "superplc_opcua_unsubscribe",
            "superplc_opcua_write_preview",
            "superplc_opcua_write_apply",
            "superplc_s7_probe",
            "superplc_s7_connect",
            "superplc_s7_status",
            "superplc_s7_disconnect",
            "superplc_s7_catalog_build",
            "superplc_s7_catalog_status",
            "superplc_s7_resolve",
            "superplc_s7_read",
            "superplc_s7_read_many",
            "superplc_s7_watch",
            "superplc_s7_poll",
            "superplc_s7_unwatch",
            "superplc_s7_write_preview",
            "superplc_s7_write_apply",
        }
        project_only_tools = {
            "superplc_close_project",
            "superplc_archive_project",
            "superplc_hw_list",
            "superplc_hw_read_device",
            "superplc_hw_catalog_search",
            "superplc_hw_create_device",
            "superplc_hw_set_attributes",
            "superplc_hw_delete_device",
            "superplc_hw_set_module_start_address",
            "superplc_hw_assign_io_system",
            "superplc_hw_plug_module",
            "superplc_hw_read_module_addresses",
            "superplc_hw_list_profidrive_identifiers",
            "superplc_hw_rename_gsd_dap",
            "superplc_hw_change_type",
            "superplc_online_fingerprint",
            "superplc_hmi_list",
            "superplc_hmi_connect",
        }

        hmi_only_tools = {
            "superplc_hmi_organize_folders",
            "superplc_hmi_replace_screen",
            "superplc_hmi_export_connection",
            "superplc_hmi_import_connection",
            "superplc_hmi_save_project",
            "superplc_read_hmi",
            "superplc_hmi_status",
            "superplc_hmi_list_screens",
            "superplc_hmi_export_screen",
            "superplc_hmi_import_screen",
            "superplc_hmi_list_screen_templates",
            "superplc_hmi_export_screen_template",
            "superplc_hmi_import_screen_template",
            "superplc_hmi_list_tags",
            "superplc_hmi_list_text_lists",
            "superplc_hmi_list_connections",
            "superplc_hmi_export_tag_table",
            "superplc_hmi_import_tag_table",
            "superplc_hmi_export_text_list",
            "superplc_hmi_compile",
            "superplc_hmi_transfer_capabilities",
            "superplc_hmi_transfer_preview",
            "superplc_hmi_transfer_apply",
            "superplc_hmi_transfer_status",
            "superplc_hmi_transfer_cancel",
            "superplc_hmi_ensure_tag",
            "superplc_hmi_delete_tags",
            "superplc_hmi_patch_artifacts",
            "superplc_hmi_setup_station_screen",
            "superplc_hmi_write_step_text_list",
            "superplc_hmi_import_text_list",
        }

        if name in no_connection_tools:
            return None

        if name in project_only_tools:
            if self._manager_has_project():
                if name in hmi_only_tools:
                    return self._ensure_hmi_connected(name)
                return None
            return base_response(False, name, error="No TIA project is open. Run superplc_open_project or superplc_connect first.")

        if name in hmi_only_tools:
            if not self._manager_has_project():
                return base_response(False, name, error="No TIA project is open. Run superplc_open_project or superplc_connect first.")
            return self._ensure_hmi_connected(name)

        if self._manager_has_live_plc():
            return None
        if name in READ_ONLY_TOOLS:
            return base_response(False, name, error="No active PLC binding. Check superplc_status. Query did not reconnect.")
        connection = self._connection_snapshot()
        if connection.get("plc_connected"):
            mgr = self.tia_manager
            if mgr is None:
                return base_response(False, name, error="SuperPLC runtime is not initialized")
            target_pid = connection.get("selected_pid")
            target_plc_name = connection.get("plc_name")
            if target_pid in (None, ""):
                return base_response(False, name, error="连接快照缺少 TIA PID；请重新执行 superplc_connect。")
            try:
                result = mgr.dispatch_api("connect", {"target_pid": target_pid, "target_plc_name": target_plc_name})
            except Exception as exc:
                return base_response(False, name, data=self._connected_boundary_data(), error=f"无法恢复 TIA/PLC 连接: {exc}")
            if isinstance(result, dict) and result.get("ok") and self._manager_has_live_plc():
                return None
            error = "无法恢复 TIA/PLC 连接"
            if isinstance(result, dict):
                data = result.get("data") or {}
                error = data.get("error") or data.get("message") or error
            return base_response(False, name, data={"connect_result": result, **self._connected_boundary_data()}, error=error)
        return base_response(False, name, error="SuperPLC is not connected; run superplc_connect first.")

    def _ensure_offline_for_mutation(self, name: str, arguments: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Block offline-engineering writes unless OnlineProvider is exactly Offline."""
        always_check = {
            "superplc_hmi_compile",
            "superplc_hmi_import_screen",
            "superplc_hmi_import_tag_table",
            "superplc_hmi_import_text_list",
            "superplc_hmi_save_project",
            "superplc_compile",
            "superplc_ensure_vci_workspace",
            "superplc_vci_update_workspace",
            "superplc_vci_pull",
            "superplc_vci_connect_blocks",
        }
        dry_run_default_true = {
            "superplc_hmi_organize_folders",
            "superplc_hmi_replace_screen",
            "superplc_hmi_import_connection",
            "superplc_vci_push",
            "superplc_vci_push_workspace_all",
            "superplc_vci_pull_workspace_changed",
            "superplc_set_block_numbers",
            "superplc_write_scl_block",
            "superplc_create_db",
            "superplc_sync_tag_table",
            "superplc_delete_plc_objects",
            "superplc_watch_table_import",
            "superplc_db_start_values",
            "superplc_hw_change_type",
            "superplc_vci_fix_mappings",
            "superplc_vci_initialize_status",
            "superplc_vci_rebuild_workspace",
            "superplc_change_transaction",
            "superplc_import_blocks",
        }
        dry_run_default_false = {
            "superplc_hw_create_device",
            "superplc_hw_set_attributes",
            "superplc_hw_delete_device",
            "superplc_hw_set_module_start_address",
            "superplc_hw_assign_io_system",
            "superplc_hw_plug_module",
            "superplc_hw_rename_gsd_dap",
        }
        needs_check = name in always_check
        if name in dry_run_default_true:
            needs_check = not bool(arguments.get("dry_run", True))
        elif name in dry_run_default_false:
            needs_check = not bool(arguments.get("dry_run", False))
        if not needs_check:
            return None

        mgr = self.tia_manager
        if mgr is None:
            return base_response(False, name, error="SuperPLC runtime is not initialized")
        try:
            online = mgr.online_status()
        except Exception as exc:
            return base_response(
                False,
                name,
                error=f"Offline mutation blocked because PLC online status could not be verified: {exc}",
            )
        state = str((online or {}).get("online_state") or (online or {}).get("state") or "")
        if state != "Offline":
            return base_response(
                False,
                name,
                data={"online_status": online, "required_state": "Offline"},
                error=f"Offline mutation blocked: PLC state must be exactly Offline, got {state or 'unknown'}.",
            )
        return None

    def _ensure_hmi_connected(self, name: str) -> Optional[Dict[str, Any]]:
        mgr = self.tia_manager
        if mgr is None:
            return base_response(False, name, error="SuperPLC runtime is not initialized")
        if bool(getattr(mgr, "hmi_connected", False)) and getattr(mgr, "hmi_software", None) is not None:
            return None
        if name in READ_ONLY_TOOLS:
            return base_response(False, name, error="No active Classic HMI binding. Check superplc_hmi_list before an explicit hmi_connect.")
        try:
            devices = [
                d for d in mgr.hmi_list_devices().get("devices", [])
                if d.get("mcp_supported") or d.get("is_classic") or d.get("hmi_kind") == "classic"
            ]
        except Exception as exc:
            return base_response(False, name, error=f"Cannot enumerate HMI devices: {exc}")
        if not devices:
            return base_response(
                False,
                name,
                error="No Classic HMI (HmiTarget) found. Unified panels are excluded from MCP automation.",
            )
        if len(devices) == 1:
            target = devices[0].get("device_name") or devices[0].get("software_name")
            ok, msg = mgr.connect_hmi(target_hmi_name=target)
            if ok:
                return None
            return base_response(False, name, error=msg)
        names = sorted(
            {
                label
                for entry in devices
                for label in (entry.get("device_name", ""), entry.get("software_name", ""))
                if label
            }
        )
        return base_response(
            False,
            name,
            error=f"Multiple HMIs found ({', '.join(names)}). Run superplc_hmi_connect with target_hmi_name (e.g. HMI_2).",
            data={"available_hmis": names},
        )

    def _require_vci_local_path(self, name: str, arguments: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        vci_tools = {
            "superplc_vci_dirty_files",
            "superplc_vci_status",
            "superplc_ensure_vci_workspace",
            "superplc_vci_pull",
            "superplc_vci_push",
            "superplc_vci_push_workspace_all",
            "superplc_vci_compare_workspace",
            "superplc_vci_pull_workspace_changed",
            "superplc_vci_connect_blocks",
            "superplc_vci_initialize_status",
            "superplc_vci_rebuild_workspace",
            "superplc_change_transaction",
            "superplc_import_blocks",
            "superplc_vci_prepare_edit",
        }
        if name not in vci_tools:
            if name == "superplc_vci_update_workspace":
                local_path = str(arguments.get("local_path") or "").strip()
                new_workspace_name = str(arguments.get("new_workspace_name") or "").strip()
                workspace_name = str(arguments.get("workspace_name") or "").strip()
                if not workspace_name:
                    return base_response(False, name, error="workspace_name is required.")
                if not local_path and not new_workspace_name:
                    return base_response(
                        False,
                        name,
                        error="At least one of local_path or new_workspace_name is required.",
                    )
                if local_path and not Path(local_path).is_absolute():
                    return base_response(False, name, error="local_path must be an absolute path to the project VCI workspace root.")
            return None
        local_path = str(arguments.get("local_path") or "").strip()
        if not local_path:
            return base_response(
                False,
                name,
                error="local_path is required: absolute path to the TIA VCI workspace root (project-side, not under SuperPLC).",
            )
        if not Path(local_path).is_absolute():
            return base_response(False, name, error="local_path must be an absolute path to the project VCI workspace root.")
        return None

    def call(self, name: str, arguments: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        arguments = arguments or {}
        spec = self.get_tool_spec(name)
        if spec is None:
            return base_response(False, name, error=f"unknown tool: {name}")

        if name in READ_ONLY_TOOLS:
            unexpected = arguments.keys() - spec.input_schema.get("properties", {}).keys()
            if name == "superplc_read_block":
                unexpected -= {"block_name", "blocks"}
            elif name == "superplc_read_tag_table":
                unexpected -= {"tag_table_name", "tag_tables"}
            if unexpected:
                return base_response(False, name, error=f"Unexpected query arguments: {sorted(unexpected)}")

        if name in LAD_LOCAL or name == "superplc_import_blocks":
            props = spec.input_schema["properties"]
            types = {"string":str, "integer":int, "boolean":bool, "array":list, "object":dict}
            missing = set(spec.input_schema["required"]) - arguments.keys()
            bad = [k for k, v in arguments.items() if k not in props or type(v) is not types[props[k]["type"]]]
            if missing or bad:
                return base_response(False, name, error=f"Missing: {sorted(missing)}, invalid: {bad}")
            if name in LAD_LOCAL:
                try:
                    return base_response(True, name, data={"result": run_lad(name, arguments)})
                except Exception as exc:
                    return base_response(False, name, error=str(exc))
            arguments = dict(arguments, create_blocks=True)

        boundary_blocked = self._ensure_connection_boundary(name, arguments)
        if boundary_blocked is not None:
            return boundary_blocked

        if name in {"superplc_import_blocks", "superplc_change_transaction"} and arguments.get("create_blocks"):
            if not self._manager_has_live_plc():
                return base_response(False, name, error="Import requires an active PLC binding. Check superplc_status.")
        blocked = self._ensure_connected(name)
        if blocked is not None:
            return blocked

        vci_path_blocked = self._require_vci_local_path(name, arguments)
        if vci_path_blocked is not None:
            return vci_path_blocked

        offline_blocked = self._ensure_offline_for_mutation(name, arguments)
        if offline_blocked is not None:
            return offline_blocked

        if name == "superplc_status":
            if type(arguments.get("include_tree_preview", True)) is not bool:
                return base_response(False, name, error="include_tree_preview must be a boolean.")
            return self.tia_manager.dispatch_api("status", arguments)

        if name == "superplc_scan_processes":
            try:
                processes = self.tia_manager.get_running_processes()
            except Exception as e:
                return base_response(False, name, error=str(e))
            return base_response(True, "scan_processes", data={"processes": processes, "count": len(processes)})

        if name == "superplc_connect":
            return self.tia_manager.dispatch_api("connect", arguments)

        if name in WEB_SPECS:
            return self.tia_manager.dispatch_api(name, arguments)

        if name.startswith("superplc_opcua_"):
            return self.tia_manager.dispatch_api(name, arguments)

        if name.startswith("superplc_s7_"):
            return self.tia_manager.dispatch_api(name, arguments)

        if name in {
            "superplc_online_configuration",
            "superplc_online_status",
            "superplc_online_connect",
            "superplc_online_disconnect",
            "superplc_online_compare_software",
            "superplc_watch_table_list",
            "superplc_download_preview",
            "superplc_download_apply",
            "superplc_upload_preview",
            "superplc_upload_apply",
        }:
            return self.tia_manager.dispatch_api(name, arguments)

        if name == "superplc_watch_table_export":
            output_path = str(arguments.get("output_path") or "").strip()
            if not output_path or not Path(output_path).is_absolute():
                return base_response(False, name, error="output_path is required and must be absolute.")
            return self.tia_manager.dispatch_api(name, arguments)

        if name == "superplc_watch_table_import":
            input_path = str(arguments.get("input_path") or "").strip()
            if not input_path or not Path(input_path).is_absolute():
                return base_response(False, name, error="input_path is required and must be absolute.")
            return self.tia_manager.dispatch_api(name, arguments)

        if name == "superplc_clone_project":
            return self.tia_manager.dispatch_api("clone_project", arguments)

        if name == "superplc_open_project":
            return self.tia_manager.dispatch_api("open_project", arguments)

        if name == "superplc_close_project":
            return self.tia_manager.dispatch_api("close_project", arguments)

        if name == "superplc_archive_project":
            return self.tia_manager.dispatch_api("archive_project", arguments)

        if name == "superplc_retrieve_project":
            return self.tia_manager.dispatch_api("retrieve_project", arguments)

        if name == "superplc_hw_list":
            return self.tia_manager.dispatch_api("hw_list", {
                "include_device_items": arguments.get("include_device_items", True),
                "include_subnets": arguments.get("include_subnets", True),
                "export_aml": arguments.get("export_aml", True),
                "full": arguments.get("full", True),
                "output_path": arguments.get("output_path"),
            })

        if name == "superplc_hw_read_device":
            return self.tia_manager.dispatch_api("hw_read_device", arguments)

        if name == "superplc_hw_catalog_search":
            return self.tia_manager.dispatch_api("hw_catalog_search", arguments)

        if name == "superplc_hw_create_device":
            return self.tia_manager.dispatch_api("hw_create_device", arguments)

        if name == "superplc_hw_set_attributes":
            return self.tia_manager.dispatch_api("hw_set_attributes", arguments)

        if name == "superplc_hw_delete_device":
            return self.tia_manager.dispatch_api("hw_delete_device", arguments)

        if name == "superplc_hw_set_module_start_address":
            return self.tia_manager.dispatch_api("hw_set_module_start_address", arguments)

        if name == "superplc_hw_assign_io_system":
            return self.tia_manager.dispatch_api("hw_assign_io_system", arguments)

        if name == "superplc_hw_plug_module":
            return self.tia_manager.dispatch_api("hw_plug_module", arguments)

        if name == "superplc_hw_read_module_addresses":
            return self.tia_manager.dispatch_api("hw_read_module_addresses", arguments)

        if name == "superplc_hw_list_profidrive_identifiers":
            return self.tia_manager.dispatch_api("hw_list_profidrive_identifiers", arguments)

        if name == "superplc_hw_rename_gsd_dap":
            return self.tia_manager.dispatch_api("hw_rename_gsd_dap", arguments)

        if name == "superplc_project_tree":
            try:
                tree = self.tia_manager.get_project_tree()
                return base_response(True, "project_tree", data={"artifact": artifact("project_tree", tree), "preview": tree[:8000]})
            except Exception as e:
                return base_response(False, "project_tree", error=str(e))

        if name == "superplc_vci_status":
            return self.tia_manager.dispatch_api("vci_status", {
                "workspace_name": arguments.get("workspace_name"),
                "mapping_name": arguments.get("mapping_name"),
                "local_path": arguments.get("local_path"),
            })

        if name == "superplc_ensure_vci_workspace":
            return self.tia_manager.dispatch_api("ensure_vci_workspace", {
                "workspace_name": arguments.get("workspace_name"),
                "mapping_name": arguments.get("mapping_name"),
                "local_path": arguments.get("local_path"),
                "target_object_name": arguments.get("target_object_name"),
                "relative_workspace_path": arguments.get("relative_workspace_path"),
                "create_if_missing": arguments.get("create_if_missing", True),
                "update_existing_mapping": arguments.get("update_existing_mapping", False),
                "update_existing_workspace": arguments.get("update_existing_workspace", False),
                "new_workspace_name": arguments.get("new_workspace_name"),
            })

        if name == "superplc_vci_update_workspace":
            return self.tia_manager.dispatch_api("vci_update_workspace", {
                "workspace_name": arguments.get("workspace_name"),
                "local_path": arguments.get("local_path"),
                "new_workspace_name": arguments.get("new_workspace_name"),
            })

        if name == "superplc_vci_pull":
            return self.tia_manager.dispatch_api("vci_pull", {
                "workspace_name": arguments.get("workspace_name"),
                "mapping_name": arguments.get("mapping_name"),
                "local_path": arguments.get("local_path"),
                "target_object_name": arguments.get("target_object_name"),
                "relative_workspace_path": arguments.get("relative_workspace_path"),
                "force": arguments.get("force", False),
            })

        if name == "superplc_vci_push":
            return self.tia_manager.dispatch_api("vci_push", {
                "workspace_name": arguments.get("workspace_name"),
                "mapping_name": arguments.get("mapping_name"),
                "local_path": arguments.get("local_path"),
                "target_object_name": arguments.get("target_object_name"),
                "relative_workspace_path": arguments.get("relative_workspace_path"),
                "dry_run": arguments.get("dry_run", True),
                "compile": arguments.get("compile", False),
            })

        if name == "superplc_vci_push_workspace_all":
            return self.tia_manager.dispatch_api("vci_push_workspace_all", {
                "workspace_name": arguments.get("workspace_name"),
                "local_path": arguments.get("local_path"),
                "dry_run": arguments.get("dry_run", True),
                "force": arguments.get("force", False),
                "compile": arguments.get("compile", False),
                "relative_paths": arguments.get("relative_paths"),
                "auto_detect": arguments.get("auto_detect", False),
            })

        if name == "superplc_vci_compare_workspace":
            return self.tia_manager.dispatch_api("vci_compare_workspace", {
                "workspace_name": arguments.get("workspace_name"),
                "local_path": arguments.get("local_path"),
                "relative_paths": arguments.get("relative_paths"),
            })

        if name == "superplc_vci_pull_workspace_changed":
            return self.tia_manager.dispatch_api("vci_pull_workspace_changed", {
                "workspace_name": arguments.get("workspace_name"),
                "local_path": arguments.get("local_path"),
                "dry_run": arguments.get("dry_run", True),
                "force": arguments.get("force", False),
                "relative_paths": arguments.get("relative_paths"),
            })

        if name == "superplc_vci_connect_blocks":
            return self.tia_manager.dispatch_api("vci_connect_blocks", {
                "workspace_name": arguments.get("workspace_name"),
                "local_path": arguments.get("local_path"),
                "discover_unmapped": arguments.get("discover_unmapped", False),
                "block_names": arguments.get("block_names"),
                "relative_paths": arguments.get("relative_paths"),
                "pull": arguments.get("pull", False),
                "push": arguments.get("push", False),
                "require_local_file": arguments.get("require_local_file", True),
                "save_project": arguments.get("save_project", True),
            })

        if name == "superplc_read_block":
            target = arguments.get("target_blocks") or arguments.get("block_name") or arguments.get("blocks")
            return self.tia_manager.dispatch_api("read_block", {"target_blocks": target})

        if name == "superplc_set_block_numbers":
            return self.tia_manager.dispatch_api("set_block_numbers", {
                "assignments": arguments.get("assignments"),
                "dry_run": arguments.get("dry_run", True),
                "save": arguments.get("save", True),
            })

        if name == "superplc_write_scl_block":
            return self.tia_manager.dispatch_api("write_scl_block", {
                "block_name": arguments.get("block_name"),
                "source_path": arguments.get("source_path"),
                "dry_run": arguments.get("dry_run", True),
                "compile": arguments.get("compile", False),
            })

        if name == "superplc_create_db":
            payload = dict(arguments)
            payload.setdefault("dry_run", True)
            payload.setdefault("compile", False)
            return self.tia_manager.dispatch_api("create_db", payload)

        if name == "superplc_read_tag_table":
            target = arguments.get("target_tag_tables") or arguments.get("tag_table_name") or arguments.get("tag_tables")
            return self.tia_manager.dispatch_api("read_tag_table", {"target_tag_tables": target})

        if name == "superplc_sync_tag_table":
            return self.tia_manager.dispatch_api("sync_tag_table", {
                "tag_table_name": arguments.get("tag_table_name"),
                "source_path": arguments.get("source_path"),
                "xml_path": arguments.get("xml_path"),
                "dry_run": arguments.get("dry_run", True),
                "compile": arguments.get("compile", False),
                "create_if_missing": arguments.get("create_if_missing", False),
                "target_group_path": arguments.get("target_group_path", ""),
            })

        if name == "superplc_delete_plc_objects":
            return self.tia_manager.dispatch_api("delete_plc_objects", {
                "objects": arguments.get("objects") or [],
                "dry_run": arguments.get("dry_run", True),
                "confirmation": arguments.get("confirmation", ""),
                "compile": arguments.get("compile", False),
            })

        if name == "superplc_read_hmi":
            return self.tia_manager.dispatch_api("read_hmi", {
                "element_type": arguments.get("element_type"),
                "element_name": arguments.get("element_name"),
            })

        if name == "superplc_hmi_list":
            return self.tia_manager.dispatch_api("hmi_list", {})

        if name == "superplc_hmi_connect":
            return self.tia_manager.dispatch_api("hmi_connect", {
                "target_hmi_name": arguments.get("target_hmi_name"),
            })

        if name == "superplc_hmi_status":
            return self.tia_manager.dispatch_api("hmi_status", {})

        if name == "superplc_hmi_list_screens":
            return self.tia_manager.dispatch_api("hmi_list_screens", {
                "limit": arguments.get("limit", 200),
            })

        if name == "superplc_hmi_export_screen":
            return self.tia_manager.dispatch_api("hmi_export_screen", arguments)

        if name == "superplc_hmi_import_screen":
            return self.tia_manager.dispatch_api("hmi_import_screen", arguments)

        if name == "superplc_hmi_list_screen_templates":
            return self.tia_manager.dispatch_api("hmi_list_screen_templates", {
                "limit": arguments.get("limit", 200),
            })

        if name == "superplc_hmi_export_screen_template":
            output_path = str(arguments.get("output_path") or "").strip()
            if not output_path or not Path(output_path).is_absolute():
                return base_response(False, name, error="output_path is required and must be absolute.")
            return self.tia_manager.dispatch_api("hmi_export_screen_template", {
                "template_name": arguments.get("template_name"),
                "output_path": output_path,
            })

        if name == "superplc_hmi_import_screen_template":
            input_path = str(arguments.get("input_path") or "").strip()
            if not input_path or not Path(input_path).is_absolute():
                return base_response(False, name, error="input_path is required and must be absolute.")
            return self.tia_manager.dispatch_api("hmi_import_screen_template", {
                "input_path": input_path,
                "template_name": arguments.get("template_name"),
                "override": arguments.get("override", True),
            })

        if name == "superplc_hmi_list_tags":
            return self.tia_manager.dispatch_api("hmi_list_tags", {
                "tag_table_name": arguments.get("tag_table_name"),
                "limit": arguments.get("limit", 500),
            })

        if name in {'superplc_hmi_import_connection', 'superplc_hmi_save_project', 'superplc_hmi_generate_layout', 'superplc_hmi_export_connection', 'superplc_hmi_replace_screen', 'superplc_hmi_organize_folders'}:
            return self.tia_manager.dispatch_api(name[len("superplc_"):], dict(arguments))

        if name == "superplc_hmi_list_connections":
            return self.tia_manager.dispatch_api("hmi_list_connections", {})

        if name == "superplc_hmi_export_tag_table":
            output_path = str(arguments.get("output_path") or "").strip()
            if not output_path or not Path(output_path).is_absolute():
                return base_response(False, name, error="output_path is required and must be absolute.")
            return self.tia_manager.dispatch_api("hmi_export_tag_table", dict(arguments))

        if name == "superplc_hmi_import_tag_table":
            input_path = str(arguments.get("input_path") or "").strip()
            if input_path and not Path(input_path).is_absolute():
                return base_response(False, name, error="input_path must be an absolute path.")
            return self.tia_manager.dispatch_api("hmi_import_tag_table", dict(arguments))

        if name == "superplc_hmi_export_text_list":
            output_path = str(arguments.get("output_path") or "").strip()
            if not output_path or not Path(output_path).is_absolute():
                return base_response(False, name, error="output_path is required and must be absolute.")
            return self.tia_manager.dispatch_api("hmi_export_text_list", {
                "text_list_name": arguments.get("text_list_name"),
                "output_path": output_path,
            })

        if name == "superplc_hmi_compile":
            return self.tia_manager.dispatch_api("hmi_compile", {
                "max_messages": arguments.get("max_messages", 200),
            })

        if name.startswith("superplc_hmi_transfer_"):
            return self.tia_manager.dispatch_api(name, dict(arguments))

        if name == "superplc_hmi_ensure_tag":
            return self.tia_manager.dispatch_api("hmi_ensure_tag", arguments)

        if name == "superplc_hmi_delete_tags":
            return self.tia_manager.dispatch_api("hmi_delete_tags", arguments)

        if name == "superplc_hmi_patch_artifacts":
            return self.tia_manager.dispatch_api("hmi_patch_artifacts", arguments)

        if name == "superplc_hmi_setup_station_screen":
            return self.tia_manager.dispatch_api("hmi_setup_station_screen", arguments)

        if name == "superplc_hmi_write_step_text_list":
            return self.tia_manager.dispatch_api("hmi_write_step_text_list", arguments)

        if name == "superplc_hmi_import_text_list":
            return self.tia_manager.dispatch_api("hmi_import_text_list", arguments)

        if name == "superplc_hmi_list_text_lists":
            return self.tia_manager.dispatch_api("hmi_list_text_lists", {
                "limit": arguments.get("limit", 500),
            })

        if name == "superplc_hmi_read_text_list":
            return self.tia_manager.dispatch_api("hmi_read_text_list", arguments)

        if name == "superplc_hmi_write_text_list":
            work_dir = str(arguments.get("work_dir") or "").strip()
            if not work_dir or not Path(work_dir).is_absolute():
                return base_response(False, name, error="work_dir is required and must be absolute.")
            return self.tia_manager.dispatch_api("hmi_write_text_list", arguments)

        if name == "superplc_hmi_sync_alarms_from_plc":
            plc_root = str(arguments.get("plc_root") or "").strip()
            work_dir = str(arguments.get("work_dir") or "").strip()
            patches = arguments.get("discrete_alarm_texts")
            if not patches and (not plc_root or not Path(plc_root).is_absolute()):
                return base_response(False, name, error="plc_root is required and must be absolute.")
            if not work_dir or not Path(work_dir).is_absolute():
                return base_response(False, name, error="work_dir is required and must be absolute.")
            return self.tia_manager.dispatch_api("hmi_sync_alarm_text_lists_from_plc", arguments)

        if name == "superplc_compile":
            return self.tia_manager.dispatch_api("compile", arguments or {})

        if name in self.EXTENSION_TOOL_ACTIONS:
            for key in ("save_path", "compare_with"):
                value = str(arguments.get(key) or "").strip()
                if value and not Path(value).is_absolute():
                    return base_response(False, name, error=f"{key} must be an absolute path.")
            return self.tia_manager.dispatch_api(self.EXTENSION_TOOL_ACTIONS[name], dict(arguments))

        return base_response(False, name, error=f"tool not implemented: {name}")

    def call_with_meta(self, name: str, arguments: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        result = self.call(name, arguments)
        if isinstance(result, dict) and "data" in result and isinstance(result["data"], dict):
            spec = self.get_tool_spec(name)
            result["data"].setdefault("tool", name)
            result["data"].setdefault("tool_meta", {
                "danger_level": spec.danger_level if spec else "unknown",
                "category": spec.category if spec else "unknown",
            })
        return result
