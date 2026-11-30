from __future__ import annotations

import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.mcp.schemas import DEFAULT_TOOL_SPECS
from src.mcp.tools import SuperPLCMCPTools
from src.tia_manager import TiaManager
from src.tia_vci_service import TiaVciService
from src.tia_vci_connect_blocks import vci_paths_equivalent, workspace_plc_prefix


class _Runtime:
    def __init__(self, manager):
        self.manager = manager

    def get_manager(self):
        return self.manager


class _OnlineManager:
    def __init__(self, state: str):
        self.state = state

    def online_status(self):
        return {"online_state": self.state}


class _DispatchManager:
    def __init__(self):
        self.calls = []

    def dispatch_api(self, action, payload):
        self.calls.append((action, payload))
        return {"ok": True, "action": action, "payload": payload}


class _RouteTools(SuperPLCMCPTools):
    def _ensure_connection_boundary(self, name, arguments):
        return None

    def _ensure_connected(self, name):
        return None

    def _require_vci_local_path(self, name, arguments):
        return None

    def _ensure_offline_for_mutation(self, name, arguments):
        return None


class McpRegressionTests(unittest.TestCase):
    def test_vci_rooted_mapping_path_is_made_relative(self):
        service = TiaVciService(manager=None)
        root = Path(r"C:\Work\PLC\projects\DEMO03\.workspace")
        rooted = r"\C:\Work\PLC\projects\DEMO03\.workspace\PLC\Blocks\Main.xml"
        self.assertEqual(
            service._mapping_path_relative_to_root(root, rooted),
            r"\PLC\Blocks\Main.xml",
        )
        self.assertEqual(
            service._mapping_local_file(root, rooted),
            root / "PLC" / "Blocks" / "Main.xml",
        )

    def test_vci_relative_mapping_path_is_preserved(self):
        service = TiaVciService(manager=None)
        root = Path(r"C:\Work\PLC\projects\DEMO03\.workspace")
        self.assertEqual(
            service._mapping_path_relative_to_root(root, r"\PLC\Blocks\Main.xml"),
            r"\PLC\Blocks\Main.xml",
        )

    def test_vci_absolute_path_outside_root_is_rejected(self):
        service = TiaVciService(manager=None)
        root = Path(r"C:\Work\PLC\projects\DEMO03\.workspace")
        with self.assertRaisesRegex(ValueError, "outside workspace root"):
            service._mapping_path_relative_to_root(root, r"C:\Temp\Main.xml")

    def test_program_writes_require_exact_offline_state(self):
        online_tools = SuperPLCMCPTools(_Runtime(_OnlineManager("Online")))
        blocked = online_tools._ensure_offline_for_mutation(
            "superplc_write_scl_block", {"dry_run": False}
        )
        self.assertIsNotNone(blocked)
        self.assertFalse(blocked["ok"])

        offline_tools = SuperPLCMCPTools(_Runtime(_OnlineManager("Offline")))
        self.assertIsNone(
            offline_tools._ensure_offline_for_mutation(
                "superplc_write_scl_block", {"dry_run": False}
            )
        )
        self.assertIsNone(
            online_tools._ensure_offline_for_mutation(
                "superplc_write_scl_block", {"dry_run": True}
            )
        )

    def test_scl_route_keeps_compile_false(self):
        manager = _DispatchManager()
        tools = _RouteTools(_Runtime(manager))
        tools.call(
            "superplc_write_scl_block",
            {"block_name": "Main", "source_path": r"D:\Main.scl", "dry_run": True, "compile": False},
        )
        self.assertEqual(manager.calls[-1][0], "write_scl_block")
        self.assertFalse(manager.calls[-1][1]["compile"])

    def test_tag_route_forwards_create_options(self):
        manager = _DispatchManager()
        tools = _RouteTools(_Runtime(manager))
        tools.call(
            "superplc_sync_tag_table",
            {
                "tag_table_name": "DEMO03_IO",
                "xml_path": r"D:\DEMO03_IO.xml",
                "create_if_missing": True,
                "target_group_path": "PLC 变量",
            },
        )
        payload = manager.calls[-1][1]
        self.assertTrue(payload["create_if_missing"])
        self.assertEqual(payload["target_group_path"], "PLC 变量")
        self.assertTrue(payload["dry_run"])
        self.assertFalse(payload["compile"])

    def test_delete_plc_objects_route_defaults_to_dry_run(self):
        manager = _DispatchManager()
        tools = _RouteTools(_Runtime(manager))
        tools.call("superplc_delete_plc_objects", {"objects": [{"kind": "block", "name": "Old_DB"}]})
        action, payload = manager.calls[-1]
        self.assertEqual(action, "delete_plc_objects")
        self.assertTrue(payload["dry_run"])
        self.assertFalse(payload["compile"])
        self.assertEqual(payload["confirmation"], "")

    def test_schema_defaults_are_safe(self):
        specs = {spec.name: spec for spec in DEFAULT_TOOL_SPECS}
        for name in (
            "superplc_write_scl_block",
            "superplc_create_db",
            "superplc_sync_tag_table",
            "superplc_delete_plc_objects",
            "superplc_vci_push",
        ):
            properties = specs[name].input_schema["properties"]
            self.assertTrue(properties["dry_run"]["default"])
            self.assertFalse(properties["compile"]["default"])

    def test_legacy_scl_wrapper_forwards_only_file_path(self):
        class _Api:
            def __init__(self):
                self.args = None

            def api_write_scl_block(self, block_name, source_path, *, dry_run, compile_after):
                self.args = (block_name, source_path, dry_run, compile_after)
                return {"ok": True}

        manager = TiaManager.__new__(TiaManager)
        manager._api = _Api()
        result = manager.api_write_scl_block("Main", source_path=r"D:\Main.scl")
        self.assertTrue(result["ok"])
        self.assertEqual(manager._api.args, ("Main", r"D:\Main.scl", True, False))

    def test_vci_workspace_prefix_detects_named_plc_tree(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "PLC_OP140_OP150" / "程序块" / "07_RFID").mkdir(parents=True)
            (root / "PLC_OP140_OP150" / "程序块" / "07_RFID" / "RFID.scl").write_text("x", encoding="utf-8")
            self.assertEqual(workspace_plc_prefix(root), "PLC_OP140_OP150")
            (root / "PLC" / "程序块").mkdir(parents=True)
            self.assertEqual(workspace_plc_prefix(root), "PLC")

    def test_vci_paths_equivalent_across_plc_prefix_and_absolute(self):
        root = Path(r"C:\Work\PLC\projects\DEMO02\Vci")
        rel_named = r"\PLC_OP140_OP150\程序块\130_Handshake\07_RFID\RFID.scl"
        rel_std = r"\PLC\程序块\130_Handshake\07_RFID\RFID.scl"
        rooted = r"\C:\Work\PLC\projects\DEMO02\Vci\PLC_OP140_OP150\程序块\130_Handshake\07_RFID\RFID.scl"
        self.assertTrue(vci_paths_equivalent(rel_named, rel_std, root))
        self.assertTrue(vci_paths_equivalent(rel_named, rooted, root))
        self.assertFalse(
            vci_paths_equivalent(rel_named, r"\PLC_OP140_OP150\程序块\other.scl", root)
        )

    def test_push_filter_accepts_absolute_workspace_path(self):
        service = TiaVciService(manager=None)
        root = Path(r"C:\Work\PLC\projects\DEMO02\Vci")
        rooted = r"\C:\Work\PLC\projects\DEMO02\Vci\PLC_OP140_OP150\程序块\RFID.scl"
        keys = service._build_rel_filter(root, [rooted])
        self.assertIn(r"\plc_op140_op150\程序块\rfid.scl", keys)


if __name__ == "__main__":
    unittest.main()
