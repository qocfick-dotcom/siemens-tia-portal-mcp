from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from typing import Any, Dict, Optional

from src.app_paths import user_join

MCP_SESSION_FILENAME = "mcp_session.json"


def get_mcp_session_path() -> str:
    return user_join("config", MCP_SESSION_FILENAME)


def load_mcp_session() -> Dict[str, Any]:
    path = Path(get_mcp_session_path())
    if not path.exists():
        legacy = Path(user_join("config", "debug_session.json"))
        if legacy.exists():
            try:
                legacy_data = json.loads(legacy.read_text(encoding="utf-8"))
                connection = legacy_data.get("connection")
                if isinstance(connection, dict):
                    return {"connection": connection}
            except Exception:
                pass
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_mcp_session(session: Dict[str, Any]) -> None:
    path = Path(get_mcp_session_path())
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = deepcopy(session or {})
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def merge_connection(default_connection: Dict[str, Any], stored: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    connection = deepcopy(default_connection)
    if isinstance(stored, dict):
        connection.update({k: stored[k] for k in stored if k in connection})
    return connection
