# -*- coding: utf-8 -*-
"""Smoke test for hardened TIA discovery."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
from src.tia_connection_discovery import TiaConnectionDiscovery


def main() -> int:
    d = TiaConnectionDiscovery()
    procs = d.get_running_processes()
    print("count", len(procs))
    for p in procs:
        print(p)
    if not procs:
        print("FAIL: no processes")
        return 2
    pid = int(procs[0]["pid"])
    resolved = d.resolve_process(pid)
    print("resolve", resolved)
    # Keep callback alive regression: call twice
    procs2 = d.get_running_processes()
    assert len(procs2) >= 1
    print("PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
