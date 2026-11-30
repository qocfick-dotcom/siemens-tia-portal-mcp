from __future__ import annotations

from typing import Any, Dict, Optional

from src.mcp.runtime import MCPRuntime
from src.mcp.tools import SuperPLCMCPTools


class MCPServices:
    def __init__(self, runtime: MCPRuntime):
        self.runtime = runtime
        self.tools = SuperPLCMCPTools(runtime)

    def call_tool(self, name: str, arguments: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        return self.tools.call_with_meta(name, arguments or {})

    def list_tools(self):
        return self.tools.list_tools()
