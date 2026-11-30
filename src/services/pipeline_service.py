from __future__ import annotations

from typing import Any, Dict

from src.mcp.runtime import MCPRuntime


class PipelineService:
    def __init__(self, runtime: MCPRuntime):
        self.runtime = runtime

    @property
    def mgr(self):
        return self.runtime.get_manager()

    def pipeline(self, block_name: str, network_index: int, network_xml: str, intent=None) -> Dict[str, Any]:
        return self.mgr.api_read_analyze_patch_compile(block_name, network_index, network_xml, intent=intent)
