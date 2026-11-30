from __future__ import annotations

from typing import Any, Dict

from src.mcp.runtime import MCPRuntime


class ReadService:
    def __init__(self, runtime: MCPRuntime):
        self.runtime = runtime

    @property
    def mgr(self):
        return self.runtime.get_manager()

    def read_block(self, target_blocks) -> Dict[str, Any]:
        return self.mgr.api_read_block(target_blocks)

    def read_hmi(self, element_type: str, element_name: str) -> Dict[str, Any]:
        return self.mgr.api_read_hmi(element_type, element_name)
