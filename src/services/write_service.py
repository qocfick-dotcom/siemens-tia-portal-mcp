from __future__ import annotations

from typing import Any, Dict

from src.mcp.runtime import MCPRuntime


class WriteService:
    def __init__(self, runtime: MCPRuntime):
        self.runtime = runtime

    @property
    def mgr(self):
        return self.runtime.get_manager()

    def patch_lad_network(self, block_name: str, network_index: int, network_xml: str, mode: str = "full_network_replace", intent=None) -> Dict[str, Any]:
        return self.mgr.api_patch_lad_network(block_name, network_index, network_xml, mode=mode, intent=intent)
