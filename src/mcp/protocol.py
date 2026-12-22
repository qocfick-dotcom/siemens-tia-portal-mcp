from __future__ import annotations

from typing import Any, Dict, List, Optional

MCP_SERVER_VERSION = "3.2.0"


class SuperPLCProtocol:
    def __init__(
        self,
        tools: List[Dict[str, Any]],
        resources: List[Dict[str, Any]],
        prompts: List[Dict[str, Any]],
        *,
        server_version: str = MCP_SERVER_VERSION,
        instructions: str = "",
    ):
        self._instructions = str(instructions or "")
        self._tools = tools
        self._resources = resources
        self._prompts = prompts
        self._server_version = str(server_version)
        self._subscribers: List[str] = []

    def handle(self, request: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        method = str(request.get("method") or "").strip()
        request_id = request.get("id")
        params = request.get("params") or {}

        if method in ("initialize", "capabilities"):
            client_protocol = str(params.get("protocolVersion") or "").strip()
            result = {
                "protocolVersion": client_protocol or "2024-11-05",
                "serverInfo": {"name": "superplc-mcp", "version": self._server_version},
                "capabilities": {
                    "tools": {"listChanged": False},
                    "resources": {"subscribe": True, "listChanged": False},
                    "prompts": {"listChanged": False},
                    "logging": {},
                },
            }
            if self._instructions:
                result["instructions"] = self._instructions
            return {"jsonrpc": "2.0", "id": request_id, "result": result}

        if method in ("tools/list", "list_tools"):
            return {"jsonrpc": "2.0", "id": request_id, "result": {"tools": self._tools}}

        if method in ("resources/list", "list_resources"):
            return {"jsonrpc": "2.0", "id": request_id, "result": {"resources": self._resources}}

        if method in ("prompts/list", "list_prompts"):
            return {"jsonrpc": "2.0", "id": request_id, "result": {"prompts": self._prompts}}

        if method in ("resources/subscribe", "subscribe"):
            uri = str(params.get("uri") or params.get("resource") or "").strip()
            if not uri:
                return {"jsonrpc": "2.0", "id": request_id, "error": {"code": -32602, "message": "Missing uri"}}
            if uri not in self._subscribers:
                self._subscribers.append(uri)
            return {"jsonrpc": "2.0", "id": request_id, "result": {"subscribed": True, "uri": uri}}

        if method in ("resources/unsubscribe", "unsubscribe"):
            uri = str(params.get("uri") or params.get("resource") or "").strip()
            if uri in self._subscribers:
                self._subscribers.remove(uri)
            return {"jsonrpc": "2.0", "id": request_id, "result": {"subscribed": False, "uri": uri}}

        return None
