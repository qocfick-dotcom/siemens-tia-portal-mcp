from __future__ import annotations

from typing import Any, Dict

from src.mcp.runtime import MCPRuntime


class AnalyzeService:
    def __init__(self, runtime: MCPRuntime):
        self.runtime = runtime

    @property
    def mgr(self):
        return self.runtime.get_manager()

    def analyze_block(self, block_name: str, network_index=None) -> Dict[str, Any]:
        return self.mgr.api_analyze_block(block_name, network_index=network_index)
