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


MCP_SERVER_NAME = "superplc_mcp"
MCP_SERVER_VERSION = "3.1.0"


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
    from src.mcp.prompts import SuperPLCPrompts
    from src.mcp.resources import SuperPLCResources
    from src.mcp.server import SuperPLCMCPServer
    from src.mcp.runtime import MCPRuntime
    from src.mcp_broker import HEALTH_SPEC
    from src.mcp.queries import PUBLIC_SPECS
    from src.services.mcp_services import MCPServices
    from src.tia_manager import TiaManager

    manager = TiaManager()
    runtime = MCPRuntime(lambda: manager, tia_manager=manager)
    core = SuperPLCMCPServer(None)
    core.runtime = runtime
    services = MCPServices(runtime)
    resources = SuperPLCResources(PROJECT_ROOT)
    prompts = SuperPLCPrompts().list_prompts()
    protocol = SuperPLCProtocol(
        [*services.list_tools(), HEALTH_SPEC, *PUBLIC_SPECS],
        [{"uri": doc.uri, "name": doc.title, "description": doc.description} for doc in resources.iter_docs()],
        prompts,
        server_version=MCP_SERVER_VERSION,
        instructions=_load_instructions(),
    )
    return core, services, resources, prompts, protocol


def main() -> int:
    configure_stdio_encoding()

    parser = argparse.ArgumentParser(description="SuperPLC MCP server")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--stdio", action="store_true", help="Bridge this MCP client to the per-user broker")
    mode.add_argument("--service", action="store_true", help="Run the singleton broker")
    mode.add_argument("--service-status", action="store_true", help="Inspect the broker without starting it")
    mode.add_argument("--stop-if-idle", action="store_true", help="Stop only a disconnected idle broker")
    mode.add_argument("--resolve-event", metavar="EVENT_ID", help="Mark an interrupted change reviewed after checking the actual outcome")
    parser.add_argument("--inspect", action="store_true", help="Print capabilities and exit")
    parser.add_argument("--capabilities", action="store_true", help="Alias for --inspect")
    args = parser.parse_args()

    if args.inspect or args.capabilities:
        print(json.dumps({
            "serverName": MCP_SERVER_NAME,
            "version": MCP_SERVER_VERSION,
            "protocol": "mcp",
            "entrypoint": f"{sys.executable} -m src.mcp_main --stdio",
        }, ensure_ascii=False, indent=2))
        return 0

    from src.mcp_broker import Endpoint, run_service, serve_stdio
    if args.service:
        def build():
            ensure_runtime_ready()
            return build_components()
        return run_service(build, MCP_SERVER_VERSION)
    if args.service_status or args.stop_if_idle or args.resolve_event is not None:
        command = "resolve" if args.resolve_event is not None else "stop" if args.stop_if_idle else "status"
        try:
            result = Endpoint().exchange({"control": command, "event_id": args.resolve_event},
                                         start=False, timeout=5)
        except Exception as exc:
            result = {"ok": False, "message": str(exc)}
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result.get("ok") else 1
    serve_stdio()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
