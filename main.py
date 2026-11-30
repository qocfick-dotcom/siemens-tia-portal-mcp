"""SuperPLC MCP-only entry. Use: python -m src.mcp_main --stdio"""

from src.mcp_main import main

if __name__ == "__main__":
    raise SystemExit(main())
