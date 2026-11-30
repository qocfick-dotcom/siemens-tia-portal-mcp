from __future__ import annotations

from typing import Any, Dict, Optional

from src.mcp.runtime import MCPRuntime


class ConnectionService:
    def __init__(self, runtime: MCPRuntime):
        self.runtime = runtime

    @property
    def mgr(self):
        return self.runtime.get_manager()

    def status(self) -> Dict[str, Any]:
        return self.mgr.api_status()

    def scan_processes(self) -> Dict[str, Any]:
        processes = self.mgr.get_running_processes()
        return {"ok": True, "action": "scan_processes", "data": {"processes": processes, "count": len(processes)}}

    def connect(self, target_pid=None, target_plc_name=None, target_hmi_name=None) -> Dict[str, Any]:
        return self.mgr.api_connect(target_pid=target_pid, target_plc_name=target_plc_name, target_hmi_name=target_hmi_name)
