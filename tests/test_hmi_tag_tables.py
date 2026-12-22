"""Whole-table imports create purpose groups without moving referenced tags."""
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

from src.tia_hmi_classic_service import TiaHmiClassicService


class TagTableImportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.source = Path(self.tmp.name) / "table.xml"
        self.source.write_text('<Document><Hmi.Tag.TagTable><AttributeList><Name>30_Cylinder</Name>'
                               '</AttributeList><ObjectList><Hmi.Tag.Tag CompositionName="Tags">'
                               '<AttributeList><Name>Request</Name></AttributeList></Hmi.Tag.Tag>'
                               '</ObjectList></Hmi.Tag.TagTable></Document>')
        self.calls = []
        self.table = NS(Name="30_Cylinder", Tags=[NS(Name="Request")])
        self.tables = NS(Find=lambda name: self.table, Import=self.do_import)
        self.target = NS(TagFolder=NS(TagTables=self.tables))
        self.service = TiaHmiClassicService(NS())
        self.service._require_classic_target = lambda: self.target
        self.service._find_hmi_tag = lambda *a: (None, "")
        self.modules = patch.dict(sys.modules, {
            "System": NS(IO=NS(FileInfo=str)),
            "Siemens.Engineering": NS(ImportOptions=NS(Override=1, **{"None": 0}))})
        self.modules.start()
        self.addCleanup(self.modules.stop)

    def do_import(self, path, options):
        self.calls.append((path, options))
        return [self.table]

    def test_complete_table_import_and_readback(self):
        result = self.service.import_tag_table("30_Cylinder", str(self.source), override=False)
        self.assertEqual(result["import_scope"], "table")
        self.assertEqual(result["imported_tag_count"], 1)
        self.assertTrue(result["readback_verified"])
        self.assertEqual(self.calls, [(str(self.source), 0)])

    def test_mismatched_table_is_rejected_before_write(self):
        with self.assertRaisesRegex(ValueError, "must match"):
            self.service.import_tag_table("Wrong", str(self.source))
        self.assertEqual(self.calls, [])

    def test_existing_tag_in_other_table_requires_migration(self):
        self.service._find_hmi_tag = lambda *a: (NS(Name="Request"), "Default")
        with self.assertRaisesRegex(ValueError, "Explicit migration"):
            self.service.import_tag_table("30_Cylinder", str(self.source))
        self.assertEqual(self.calls, [])

    def test_readback_detects_partial_import(self):
        self.table.Tags = []
        with self.assertRaisesRegex(RuntimeError, "incomplete"):
            self.service.import_tag_table("30_Cylinder", str(self.source))


if __name__ == "__main__":
    unittest.main()
