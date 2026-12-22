"""Status contract. No TIA connection or service startup."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from src.mcp.tools import SuperPLCMCPTools
from src.tia_api import TiaApiFacade


class StatusPreviewTests(unittest.TestCase):
    def setUp(self):
        self.manager = SimpleNamespace(connected=True, project=SimpleNamespace(Name="P", Path="P.ap20"),
                                       plc_display_name="Unit", _current_connect_pid=444,
                                       get_project_tree=Mock(return_value="x"*4010))
        self.api = TiaApiFacade(self.manager)
        self.manager.dispatch_api = self.api.dispatch_api
        self.tools = SuperPLCMCPTools(SimpleNamespace(get_manager=lambda: self.manager))

    def test_optional_status(self):
        spec, = [s for s in self.tools.list_tools() if s["name"]=="superplc_status"]
        self.assertIs(spec["inputSchema"]["properties"]["include_tree_preview"]["default"], True)
        self.assertTrue(spec["annotations"]["readOnlyHint"])
        old = self.tools.call("superplc_status", {})["data"]
        self.assertEqual(len(old["project_tree_preview"]), 4000)
        self.assertNotIn("tree_preview_included",old)
        self.manager.get_project_tree.reset_mock()
        data = self.tools.call("superplc_status", {"include_tree_preview": False})["data"]
        self.assertEqual(old["connection"], data["connection"])
        self.assertEqual(data["project_tree_preview"], "")
        self.assertFalse(data["tree_preview_included"])
        self.manager._current_connect_pid = 888
        self.assertEqual(self.api.dispatch_api("status", {"include_tree_preview": False})["data"]["connection"]["selected_pid"], 888)
        self.manager.get_project_tree.assert_not_called()

    def test_reject_invalid(self):
        for value in ("false", 0, None, []):
            self.assertFalse(self.tools.call("superplc_status", {"include_tree_preview": value})["ok"])
        self.assertFalse(self.tools.call("superplc_status", {"switch": True})["ok"])
        self.manager.get_project_tree.assert_not_called()

    def test_disconnected(self):
        self.manager.connected = False
        for args in ({}, {"include_tree_preview": False}, {"include_tree_preview": True}):
            data = self.tools.call("superplc_status", args)["data"]
            self.assertFalse(data["connection"]["plc_connected"])
            self.assertEqual(data["project_tree_preview"], "")
        self.manager.get_project_tree.assert_not_called()


if __name__ == "__main__":
    unittest.main()
