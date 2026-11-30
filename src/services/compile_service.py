from __future__ import annotations

from typing import Any, Dict

from src.mcp.runtime import MCPRuntime


class CompileService:
    def __init__(self, runtime: MCPRuntime):
        self.runtime = runtime

    @property
    def mgr(self):
        return self.runtime.get_manager()

    def compile(self) -> Dict[str, Any]:
        return self.mgr.api_compile()
