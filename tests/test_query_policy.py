"""No TIA, project, broker or device is opened."""
import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock
from src.mcp.tools import READ_ONLY_TOOLS, SuperPLCMCPTools


class QueryTests(unittest.TestCase):
    def setUp(self):
        self.mgr = NS(connected=False, project=object(), plc_software=None, hmi_connected=False,
                      dispatch_api=Mock(return_value={"ok": True}), connect_hmi=Mock())
        self.tools = SuperPLCMCPTools(NS(get_manager=lambda: self.mgr))

    def test_classification(self):
        rows = self.tools.list_tools()
        self.assertEqual(READ_ONLY_TOOLS, {t["name"] for t in rows if t["annotations"]["readOnlyHint"]})
        for row in rows:
            if row["name"] in READ_ONLY_TOOLS:
                props = row["inputSchema"].get("properties", {})
                self.assertFalse({"export_path", "output_path", "save_path", "dry_run", "force",
                                  "work_dir", "write_allowlist", "confirmation"} & props.keys())
        for n in ("hmi_save_project", "s7_disconnect", "hw_list", "s7_watch", "download_apply",
                  "s7_write_apply", "vci_prepare_edit", "change_transaction", "compile"):
            self.assertNotIn("superplc_" + n, READ_ONLY_TOOLS)

    def test_no_reconnect_or_hmi_attach(self):
        self.tools._connection_snapshot = Mock(return_value={"plc_connected": True, "selected_pid": 10})
        for name in ("read_block", "hmi_list_screens", "hmi_list_text_lists", "online_status"):
            self.assertFalse(self.tools.call("superplc_" + name, {})["ok"])
        self.mgr.dispatch_api.assert_not_called()
        self.mgr.connect_hmi.assert_not_called()

    def test_existing_project_read(self):
        self.mgr.connected = True
        self.mgr.plc_software = object()
        self.assertFalse(self.tools.call("superplc_read_block", {"force": True})["ok"])
        self.assertTrue(self.tools.call("superplc_read_block", {"target_blocks": ["A"]})["ok"])
        self.mgr.dispatch_api.assert_called_once_with("read_block", {"target_blocks": ["A"]})
