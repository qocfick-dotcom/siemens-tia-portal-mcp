from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from src.mcp.schemas import DEFAULT_TOOL_SPECS
from src.mcp.tools import SuperPLCMCPTools
from src.tia_online_service import TiaOnlineService


class _Runtime:
    def __init__(self, manager):
        self.manager = manager

    def get_manager(self):
        return self.manager


class _Api:
    def connection_snapshot(self):
        return {
            "plc_connected": True,
            "selected_pid": 123,
            "project_name": "TestProject",
            "plc_name": "PLC_1",
        }


class _Manager:
    connected = True
    project = object()
    plc_software = object()
    hmi_connected = False
    hmi_software = None
    _api = _Api()

    def dispatch_api(self, action, payload):
        return {"ok": True, "action": action, "payload": payload}


class OnlineToolsOfflineTests(unittest.TestCase):
    def test_tool_names_are_unique(self):
        names = [spec.name for spec in DEFAULT_TOOL_SPECS]
        self.assertEqual(len(names), len(set(names)))

    def test_new_tools_are_active(self):
        tools = SuperPLCMCPTools(_Runtime(_Manager()))
        names = {entry["name"] for entry in tools.list_tools()}
        self.assertIn("superplc_online_status", names)
        self.assertIn("superplc_download_preview", names)
        self.assertIn("superplc_download_apply", names)
        self.assertIn("superplc_upload_apply", names)

    def test_absolute_paths_are_required(self):
        tools = SuperPLCMCPTools(_Runtime(_Manager()))
        result = tools.call(
            "superplc_watch_table_export",
            {"table_kind": "watch", "output_path": "relative.xml"},
        )
        self.assertFalse(result["ok"])

    def test_download_requires_exact_confirmation(self):
        service = TiaOnlineService(_Manager())
        with self.assertRaisesRegex(RuntimeError, "DOWNLOAD_TO_PLC"):
            service.download_apply(
                download_scope="software_changes",
                confirmation="yes",
            )

    def test_upload_requires_exact_confirmation(self):
        service = TiaOnlineService(_Manager())
        with self.assertRaisesRegex(RuntimeError, "UPLOAD_STATION_TO_PROJECT"):
            service.upload_apply(
                pc_interface_name="Ethernet",
                address="192.168.0.1",
                confirmation="yes",
            )

    def test_watch_import_defaults_to_dry_run(self):
        service = TiaOnlineService(_Manager())
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "watch.xml"
            source.write_text("<Document />", encoding="utf-8")
            result = service.watch_table_import(
                table_kind="watch",
                input_path=str(source),
            )
        self.assertTrue(result["dry_run"])


if __name__ == "__main__":
    unittest.main()
