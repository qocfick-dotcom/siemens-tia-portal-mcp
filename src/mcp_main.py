from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.app_paths import bootstrap_user_data, get_app_root
from src.mcp.protocol import SuperPLCProtocol
from src.mcp.prompts import SuperPLCPrompts
from src.mcp.resources import SuperPLCResources
from src.mcp.server import SuperPLCMCPServer
from src.mcp.runtime import MCPRuntime
from src.mcp_stdio import MCPStdioLoop
from src.services.mcp_services import MCPServices
from src.tia_manager import TiaManager


MCP_SERVER_NAME = "superplc_mcp"
MCP_SERVER_VERSION = "2.0.0"


def configure_stdio_encoding() -> None:
    """Force UTF-8 stdio so Windows GBK does not break MCP input or output.

    stdin must be included: the env vars below only affect child processes, and a
    piped stdin otherwise decodes with the ANSI code page (GBK), turning UTF-8
    Chinese arguments such as "驱动对象_1" into mojibake ("椹卞姩瀵硅薄_1").
    """
    os.environ.setdefault("PYTHONUTF8", "1")
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")

    for stream_name in ("stdin", "stdout", "stderr"):
        stream = getattr(sys, stream_name, None)
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace", newline="\n")
            except Exception:
                pass


def ensure_runtime_ready() -> None:
    application_path = get_app_root()
    os.chdir(application_path)
    bootstrap_user_data()


def _load_instructions() -> str:
    """Safety-gate summary sent to MCP clients on initialize (from the .cursor rules)."""
    try:
        return (PROJECT_ROOT / "src" / "mcp" / "instructions.md").read_text(encoding="utf-8")
    except OSError:
        return ""


def build_components():
    manager = TiaManager()
    runtime = MCPRuntime(lambda: manager, tia_manager=manager)
    core = SuperPLCMCPServer(None)
    core.runtime = runtime
    services = MCPServices(runtime)
    resources = SuperPLCResources(PROJECT_ROOT)
    prompts = SuperPLCPrompts().list_prompts()
    protocol = SuperPLCProtocol(
        services.list_tools(),
        [{"uri": doc.uri, "name": doc.title, "description": doc.description} for doc in resources.iter_docs()],
        prompts,
        server_version=MCP_SERVER_VERSION,
        instructions=_load_instructions(),
    )
    return core, services, resources, prompts, protocol


def main() -> int:
    configure_stdio_encoding()

    parser = argparse.ArgumentParser(description="SuperPLC MCP server")
    parser.add_argument("--stdio", action="store_true", help="Run the MCP server over stdio")
    parser.add_argument("--inspect", action="store_true", help="Print capabilities and exit")
    parser.add_argument("--capabilities", action="store_true", help="Alias for --inspect")
    args = parser.parse_args()

    try:
        ensure_runtime_ready()
        core, services, resources, prompts, protocol = build_components()
    except Exception as exc:
        print(f"[superplc-mcp] startup failed: {exc}", file=sys.stderr)
        return 1

    if args.inspect or args.capabilities:
        print(json.dumps({
            "serverName": MCP_SERVER_NAME,
            "version": MCP_SERVER_VERSION,
            "protocol": "mcp",
            "entrypoint": f"{sys.executable} -m src.mcp_main --stdio",
        }, ensure_ascii=False, indent=2))
        return 0

    if args.stdio or not (args.inspect or args.capabilities):
        loop = MCPStdioLoop(
            protocol=protocol,
            tool_handler=services.call_tool,
            resource_handler=lambda uri: {"contents": [{"uri": uri, "text": resources.read(uri) or ""}]} if uri else None,
            prompt_handler=lambda name, params: {"description": name, "messages": [{"role": "assistant", "content": {"type": "text", "text": "请先读取 block，再执行分析。"}}]},
            server_version=MCP_SERVER_VERSION,
        )
        try:
            loop.serve()
        finally:
            try:
                core.runtime.get_manager().close_runtime()
            except Exception:
                pass
        return 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
