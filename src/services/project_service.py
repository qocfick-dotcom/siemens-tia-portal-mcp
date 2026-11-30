from __future__ import annotations

from typing import Any, Dict

from src.mcp.runtime import MCPRuntime


class ProjectService:
    def __init__(self, runtime: MCPRuntime):
        self.runtime = runtime

    @property
    def mgr(self):
        return self.runtime.get_manager()

    def project_tree(self) -> Dict[str, Any]:
        tree = self.mgr.get_project_tree()
        return {"ok": True, "action": "project_tree", "data": {"artifact": {"kind": "project_tree", "preview": tree[:12000], "length": len(tree), "lines": len(tree.splitlines())}, "preview": tree[:8000]}}
