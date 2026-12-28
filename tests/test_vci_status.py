"""Offline status contract between TiaVciService and the MCP summary."""
import unittest

from src.tia_api import TiaApiFacade


class VciStatusSummaryTests(unittest.TestCase):
    def test_service_and_legacy_keys(self):
        for prefix in ("tia_", ""):
            with self.subTest(prefix=prefix):
                source = "project.GetService<VersionControlInterface>().WorkspaceGroup"
                result = {prefix + "workspace_found": True, prefix + "workspace_source": source}
                summary = TiaApiFacade(None)._summarize_vci_status(result, "status.json")
                self.assertIs(summary["workspace_found"], True)
                self.assertEqual(summary["workspace_source"], source)

    def test_explicit_false_is_authoritative(self):
        result = dict(tia_workspace_found=False, workspace_found=True,
                      tia_workspace_source="", workspace_source="stale")
        summary = TiaApiFacade(None)._summarize_vci_status(result, "status.json")
        self.assertIs(summary["workspace_found"], False)
        self.assertEqual(summary["workspace_source"], "")

    def test_missing_or_negative_result(self):
        for result in ({}, {"workspace_found": False}, {"tia_workspace_found": False}):
            with self.subTest(result=result):
                summary = TiaApiFacade(None)._summarize_vci_status(result, "status.json")
                self.assertIs(summary["workspace_found"], False)
                self.assertEqual(summary["workspace_source"], "")
