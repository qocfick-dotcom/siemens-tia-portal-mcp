from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Optional, TYPE_CHECKING

if TYPE_CHECKING:
    from src.tia_manager import TiaManager


@dataclass
class MCPRuntime:
    manager_factory: Callable[[], Any]
    tia_manager: Optional[Any] = field(default=None)

    def get_manager(self) -> Any:
        if self.tia_manager is None:
            self.tia_manager = self.manager_factory()
        return self.tia_manager

    def snapshot(self) -> Dict[str, Any]:
        mgr = self.tia_manager
        connection = {}
        if mgr and hasattr(mgr, "api_status"):
            try:
                status = mgr.api_status()
                if isinstance(status, dict):
                    connection = status.get("data", {}).get("connection", {}) or {}
            except Exception:
                connection = {}
        return {
            "connected": getattr(mgr, "connected", False) if mgr else False,
            "hmi_connected": getattr(mgr, "hmi_connected", False) if mgr else False,
            "version": getattr(mgr, "connected_version", None) if mgr else None,
            "connection": connection,
        }
