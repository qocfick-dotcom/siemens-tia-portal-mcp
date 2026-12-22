"""One-time, identity-pinned handover from pre-broker stdio processes."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pywintypes
import win32api
import win32process

from src.mcp_session_guard import atomic_json


def identity(pid):
    try:
        handle = win32api.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
    except pywintypes.error as exc:
        if exc.winerror == 87:  # PID does not exist
            return None
        raise
    try:
        started = win32process.GetProcessTimes(handle)["CreationTime"]
        return {"pid": int(pid), "birth_ms": round(started.timestamp() * 1000)}
    finally:
        handle.Close()


def matches_project(value, project_file):
    if not value:
        return False
    actual = os.path.normcase(os.path.normpath(str(value)))
    expected = os.path.normcase(os.path.normpath(str(project_file)))
    return actual in (expected, os.path.dirname(expected), os.path.splitext(expected)[0])


class Handover:
    def __init__(self, root):
        self.path = root / "handover.json"
        self.state = json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else None
        if self.state and self.state["state"] == "attaching":
            self.finish("interrupted", "Review TIA status. No automatic retry.")

    def pending(self):
        return self.state is not None and self.state["state"] == "waiting"

    def finish(self, state, detail=""):
        updated = dict(self.state, state=state, detail=detail, updated_at=time.time())
        atomic_json(self.path, updated)
        self.state = updated

    def ready(self):
        if not self.pending():
            return False
        target = self.state["target"]
        if identity(target["pid"]) != target:
            self.finish("expired", "Original TIA process closed or PID reused.")
            return False
        return not any(identity(item["pid"]) == item for item in self.state["wait_for"])

    def blocks(self, name, args):
        if not self.pending():
            return False
        if name == "superplc_connect":
            pid = args.get("target_pid")
            return not pid or int(pid) == self.state["target"]["pid"]
        return name == "superplc_open_project" and matches_project(args.get("project_path"), self.state["project_file"])

    def attach(self, session):
        # Called exclusively from the same STA and admission gate as regular requests.
        if not self.ready():
            return
        manager, invoke = session.manager, session.services.call_tool
        if manager.portal is not None or session.recovery:
            self.finish("skipped", "Session in use or interrupted write requires review.")
            return
        pid = self.state["target"]["pid"]
        plc = self.state["plc"]
        project = self.state["project_file"]
        self.finish("attaching")
        try:
            status = invoke("superplc_status", {})
            if not status.get("ok") or manager.portal is not None:
                self.finish("skipped", "Could not confirm an empty session.")
                return
            scan = invoke("superplc_scan_processes", {})
            processes = scan.get("data", {}).get("processes", [])
            if not scan.get("ok") or not any(int(p["pid"]) == pid for p in processes):
                self.finish("skipped", "Original TIA is not discoverable.")
                return
            if not Path(project).is_file() or identity(pid) != self.state["target"]:
                self.finish("expired", "Project file or TIA identity changed.")
                return
            manager.expected_handover = self.state
            result = invoke("superplc_connect", {"target_pid": pid, "target_plc_name": plc})
            session._refresh_target()
            target = session.target or {}
            if (not result.get("ok") or target.get("pid") != pid or
                    not matches_project(target.get("project"), project) or
                    target.get("plc", "").casefold() != plc.casefold()):
                if manager.portal is not None:
                    manager._lifecycle_service._dispose_portal()
                    session._refresh_target()
                self.finish("skipped", "Attachment refused or target mismatch. Check status before manual connection.")
                return
            self.finish("attached")
        except Exception as exc:
            self.finish("failed", type(exc).__name__)
            raise
        finally:
            manager.expected_handover = None
