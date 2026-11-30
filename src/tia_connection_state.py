from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Dict, Optional


@dataclass
class ConnectionState:
    plc_connected: bool = False
    hmi_connected: bool = False
    version: Optional[str] = None
    project_name: str = ""
    project_path: str = ""
    plc_name: str = ""
    hmi_name: str = ""
    selected_pid: Optional[int] = None
    selected_plc_name: str = ""
    selected_hmi_name: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)
