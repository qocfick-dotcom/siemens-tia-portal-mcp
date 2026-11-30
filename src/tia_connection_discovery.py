from __future__ import annotations

import ctypes
import logging
import re
import subprocess
from ctypes import wintypes
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

_PORTAL_EXE = "Siemens.Automation.Portal.exe"
_VERSION_RE = re.compile(r"V(\d{2}(?:[._]\d)?)", re.IGNORECASE)


class TiaConnectionDiscovery:
    def get_running_processes(self) -> List[Dict[str, Any]]:
        """Return visible TIA Portal UI processes with pid/project/version.

        Robustness notes:
        - Prefer CIM/PowerShell over legacy WMIC.
        - Keep the EnumWindows callback alive (ctypes GC bug).
        - Do not drop processes solely because the window title lacks
          \"TIA Portal\"/\"Siemens\" (modern titles are often the .apxx path).
        - Still return pid+version when the main window title is empty, so
          ``connect(target_pid=...)`` can proceed.
        """
        try:
            pids_and_paths = self._list_portal_processes()
            if not pids_and_paths:
                return []

            result: List[Dict[str, Any]] = []
            for process_info in pids_and_paths:
                pid = int(process_info["pid"])
                path = str(process_info.get("path") or "")
                version = self._version_from_path(path)
                if not version:
                    continue
                raw_title = self._get_window_title(pid)
                if raw_title:
                    proj_name = raw_title.split(" - ")[-1] if " - " in raw_title else raw_title
                else:
                    # Untitled / background Portal shell — still attachable via Openness.
                    proj_name = path or f"Siemens.Automation.Portal (PID {pid})"
                result.append(
                    {
                        "pid": pid,
                        "project": proj_name,
                        "version": version,
                        "path": path,
                        "has_window_title": bool(raw_title),
                    }
                )
            return result
        except Exception as e:
            logger.error("获取博途进程发生严重异常: %s", e)
            return []

    def resolve_process(self, target_pid: int) -> Optional[Dict[str, Any]]:
        """Resolve a single Portal PID even when scan filters would hide it."""
        target_pid = int(target_pid)
        for proc in self.get_running_processes():
            if int(proc["pid"]) == target_pid:
                return proc
        # Fallback: inspect process list without title filtering.
        for process_info in self._list_portal_processes():
            if int(process_info["pid"]) != target_pid:
                continue
            path = str(process_info.get("path") or "")
            version = self._version_from_path(path)
            if not version:
                return None
            title = self._get_window_title(target_pid)
            return {
                "pid": target_pid,
                "project": title or path or f"Siemens.Automation.Portal (PID {target_pid})",
                "version": version,
                "path": path,
                "has_window_title": bool(title),
            }
        return None

    def _version_from_path(self, path: str) -> Optional[str]:
        match = _VERSION_RE.search(path or "")
        if not match:
            return None
        return match.group(1).replace("_", ".")

    def _list_portal_processes(self) -> List[Dict[str, Any]]:
        procs = self._list_portal_processes_cim()
        if procs:
            return procs
        return self._list_portal_processes_wmic()

    def _list_portal_processes_cim(self) -> List[Dict[str, Any]]:
        ps = (
            "Get-CimInstance Win32_Process -Filter "
            "\"Name='Siemens.Automation.Portal.exe'\" | "
            "Select-Object ProcessId,ExecutablePath | ConvertTo-Csv -NoTypeInformation"
        )
        try:
            output = subprocess.check_output(
                ["powershell", "-NoProfile", "-Command", ps],
                creationflags=subprocess.CREATE_NO_WINDOW,
                stderr=subprocess.STDOUT,
            )
        except Exception as exc:
            logger.debug("CIM portal process query failed: %s", exc)
            return []
        text = self._decode_subprocess_output(output)
        result: List[Dict[str, Any]] = []
        for line in text.splitlines():
            line = line.strip().strip('"')
            if not line or line.lower().startswith("processid"):
                continue
            # CSV: "1234","C:\...\Siemens.Automation.Portal.exe"
            parts = [p.strip().strip('"') for p in line.split(",")]
            if len(parts) < 2:
                continue
            pid_str, path = parts[0], parts[1]
            if pid_str.isdigit() and path and _PORTAL_EXE.lower() in path.lower():
                result.append({"pid": int(pid_str), "path": path})
        return result

    def _list_portal_processes_wmic(self) -> List[Dict[str, Any]]:
        cmd = (
            'wmic process where "name=\'Siemens.Automation.Portal.exe\'" '
            "get ProcessId, ExecutablePath /format:csv"
        )
        try:
            output = subprocess.check_output(
                cmd,
                shell=True,
                creationflags=subprocess.CREATE_NO_WINDOW,
                stderr=subprocess.STDOUT,
            )
        except Exception as exc:
            logger.debug("WMIC portal process query failed: %s", exc)
            return []
        text = self._decode_subprocess_output(output)
        result: List[Dict[str, Any]] = []
        for line in text.splitlines():
            line = line.strip()
            if not line or _PORTAL_EXE not in line:
                continue
            parts = line.split(",")
            if len(parts) < 3:
                continue
            path = parts[-2].strip()
            pid_str = parts[-1].strip()
            if pid_str.isdigit() and path:
                result.append({"pid": int(pid_str), "path": path})
        return result

    def _decode_subprocess_output(self, output: bytes) -> str:
        for enc in ("utf-8", "gbk", "cp936", "utf-16-le"):
            try:
                return output.decode(enc)
            except UnicodeDecodeError:
                continue
        return output.decode("utf-8", errors="ignore")

    def _get_window_title(self, target_pid: int) -> str:
        titles: List[str] = []
        # Keep a strong reference to the callback — ctypes may GC the temporary
        # WINFUNCTYPE wrapper mid-EnumWindows in long-running MCP processes.
        WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def foreach_window(hwnd, lParam):  # noqa: N803 - Win32 callback signature
            if ctypes.windll.user32.IsWindowVisible(hwnd):
                pid = wintypes.DWORD()
                ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if pid.value == target_pid:
                    length = ctypes.windll.user32.GetWindowTextLengthW(hwnd)
                    if length > 0:
                        buff = ctypes.create_unicode_buffer(length + 1)
                        ctypes.windll.user32.GetWindowTextW(hwnd, buff, length + 1)
                        titles.append(buff.value)
            return True

        callback = WNDENUMPROC(foreach_window)
        ctypes.windll.user32.EnumWindows(callback, 0)
        for title in titles:
            if "TIA Portal" in title or "Siemens" in title or ".ap" in title.lower():
                return title
        return titles[0] if titles else ""
