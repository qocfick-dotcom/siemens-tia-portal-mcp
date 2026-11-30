# -*- coding: utf-8 -*-
"""Attach to running TIA V20 → Archive → isolated Retrieve.

  C:\\path\\to\\superplc-mcp\\env\\Scripts\\python.exe scripts/dev/test_archive_retrieve.py --pid 12992
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--pid", type=int, default=12992)
    parser.add_argument(
        "--archive-dir",
        default=r"C:\Work\PLC\DEMO00_TIA\05_build\archives",
    )
    parser.add_argument(
        "--retrieve-dir",
        default=r"C:\Work\PLC\DEMO00_TIA\05_build\retrieved_archive_test",
    )
    args = parser.parse_args()

    from src.tia_manager import TiaManager

    mgr = TiaManager()
    print(f"CONNECT pid={args.pid}")
    ok, msg = mgr.connect(target_pid=args.pid)
    print("CONNECT:", ok, msg)
    if not ok:
        return 2
    if mgr.project is None:
        print("ERROR: project not bound")
        return 3

    # Ensure version for Openness archive helpers
    if not getattr(mgr, "connected_version", None):
        mgr.connected_version = "20"

    project_name = str(getattr(mgr.project, "Name", "") or "Project")
    stamp = time.strftime("%Y%m%d_%H%M%S")
    target_name = f"{project_name}_mcp_test_{stamp}.zap20"
    archive_dir = Path(args.archive_dir)
    retrieve_dir = Path(args.retrieve_dir) / stamp
    archive_dir.mkdir(parents=True, exist_ok=True)
    retrieve_dir.mkdir(parents=True, exist_ok=True)

    print("ARCHIVE...", target_name)
    t0 = time.time()
    try:
        archive_result = mgr.archive_project(
            target_directory=str(archive_dir),
            target_name=target_name,
            archivation_mode="Compressed",
            save_before=True,
        )
    except Exception as exc:
        print("ARCHIVE_FAIL:", exc)
        return 4
    print("ARCHIVE_RESULT:", json.dumps(archive_result, ensure_ascii=False, default=str))
    print(f"ARCHIVE_ELAPSED_S={time.time() - t0:.1f}")

    archive_path = Path(str(archive_result.get("archive_path") or ""))
    if not archive_path.is_file():
        print("ERROR: archive file missing")
        return 5

    print("RETRIEVE isolate=true ...")
    t1 = time.time()
    try:
        retrieve_result = mgr.retrieve_project(
            archive_path=str(archive_path),
            target_directory=str(retrieve_dir),
            mode="retrieve_with_upgrade",
            isolate=True,
            with_ui=False,
            tia_version="20",
        )
    except Exception as exc:
        print("RETRIEVE_FAIL:", exc)
        return 6
    print("RETRIEVE_RESULT:", json.dumps(retrieve_result, ensure_ascii=False, default=str))
    print(f"RETRIEVE_ELAPSED_S={time.time() - t1:.1f}")

    project_file = Path(str(retrieve_result.get("project_file") or ""))
    still_open = mgr.project is not None
    summary = {
        "ok": project_file.is_file() and still_open,
        "archive_path": str(archive_path),
        "archive_size_bytes": archive_path.stat().st_size,
        "retrieved_project_file": str(project_file),
        "retrieved_exists": project_file.is_file(),
        "original_session_still_open": still_open,
        "original_project": project_name,
    }
    print("SUMMARY:", json.dumps(summary, ensure_ascii=False))
    return 0 if summary["ok"] else 7


if __name__ == "__main__":
    raise SystemExit(main())
