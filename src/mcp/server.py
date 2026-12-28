from __future__ import annotations
from src.mcp.webapi import WEB_SPECS

from typing import Any, Dict

from src.mcp.runtime import MCPRuntime
from src.mcp.protocol import MCP_SERVER_VERSION
from src.mcp.safety import MCPSafetyGate
from src.mcp.tools import SuperPLCMCPTools


class SuperPLCMCPServer:
    """Business-level MCP composition: tools, safety, and runtime snapshotting."""

    def __init__(self, manager_factory=None):
        if manager_factory is None:
            manager_factory = lambda: None
        self.runtime = MCPRuntime(manager_factory)
        self.tools = SuperPLCMCPTools(self.runtime)
        self.safety = MCPSafetyGate()

    def capabilities(self) -> Dict[str, Any]:
        return {
            "serverName": "superplc-mcp",
            "version": MCP_SERVER_VERSION,
            "protocol": "mcp",
            "tools": self.tools.list_tools(),
            "runtime": self.runtime.snapshot(),
            "groups": {
                "connection": ["superplc_scan_processes", "superplc_connect", "superplc_status"],
                "project": ["superplc_project_tree"],
                "read": ["superplc_read_block", "superplc_read_hmi", "superplc_lad_read", "superplc_lad_compare", "superplc_lad_validate"],
                "write": ["superplc_write_scl_block", "superplc_lad_write", "superplc_lad_patch", "superplc_import_blocks"],
                "compile": ["superplc_compile"],
                "online": [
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
                ],
                "opcua": [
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
                ],
                "hmi_transfer": [
                    "superplc_hmi_transfer_capabilities",
                    "superplc_hmi_transfer_preview",
                    "superplc_hmi_transfer_apply",
                    "superplc_hmi_transfer_status",
                    "superplc_hmi_transfer_cancel",
                ],
                "webapi": list(WEB_SPECS),
                "s7": [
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
                ],
                "workflow": ["superplc_pipeline"],
            },
            "entrypoints": {
                "stdio": "venv\\Scripts\\python.exe -m src.mcp_main --stdio",
                "inspect": "venv\\Scripts\\python.exe -m src.mcp_main --inspect",
            },
        }
