"""Replacement must preserve identity and keep a recoverable baseline."""
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from src.tia_hmi_classic_service import TiaHmiClassicService


class ScreenReplacementTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.source = self.root / "new.xml"
        self.backup = self.root / "before.xml"
        self.source.write_text('<Document><Hmi.Screen.Screen><AttributeList>'
                               '<Name>Manual</Name><Number>10</Number>'
                               '</AttributeList></Hmi.Screen.Screen></Document>')
        self.calls = []
        self.present = True
        self.fail_import = False
        self.current = SimpleNamespace(Number=10, Export=self.export, Delete=self.delete)
        self.folder = SimpleNamespace(Name="Screens", Screens=SimpleNamespace(Import=self.import_screen))
        self.target = SimpleNamespace(ScreenFolder=self.folder)
        self.service = TiaHmiClassicService(SimpleNamespace(project=SimpleNamespace(Save=self.save)))
        self.service._require_classic_target = lambda: self.target
        self.service._find_screen = lambda *_: (self.current, self.folder)
        self.service._walk_screen_folders = lambda *_: [("Manual", self.current, self.folder)] if self.present else []
        modules = {"System": SimpleNamespace(IO=SimpleNamespace(FileInfo=str)),
                   "Siemens.Engineering": SimpleNamespace(ExportOptions=SimpleNamespace(WithDefaults=1),
                                                           ImportOptions=SimpleNamespace(**{"None": 0}))}
        self.patcher = patch.dict(sys.modules, modules)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)

    def export(self, path, *_):
        self.calls.append("export")
        Path(path).write_text(self.source.read_text().replace("<Number>10</Number>",
                                                           f"<Number>{self.current.Number}</Number>"))

    def delete(self):
        self.calls.append("delete")
        self.present = False

    def save(self):
        self.calls.append("save")

    def import_screen(self, path, *_):
        self.calls.append("import_backup" if path == str(self.backup) else "import_new")
        if self.fail_import and path == str(self.source):
            raise RuntimeError("import rejected")
        self.present = True

    def run_replace(self, **kw):
        return self.service.replace_screen("Manual", str(self.source), str(self.backup), **kw)

    def test_preview_has_no_mutations(self):
        self.assertEqual(self.run_replace()["status"], "preview")
        self.assertEqual(self.calls, ["export"])

    def test_identity_change_rejected_before_delete(self):
        self.current.Number = 11
        with self.assertRaisesRegex(ValueError, "number must be preserved"):
            self.run_replace(dry_run=False)
        self.assertEqual(self.calls, ["export"])

    def test_success_backs_up_and_saves_before_delete(self):
        self.assertTrue(self.run_replace(dry_run=False)["saved"])
        self.assertEqual(self.calls, ["export", "export", "save", "delete", "import_new", "export", "save"])
        self.assertTrue(self.backup.is_file())

    def test_failed_import_restores_backup(self):
        self.fail_import = True
        with self.assertRaisesRegex(RuntimeError, "restored=True"):
            self.run_replace(dry_run=False)
        self.assertEqual(self.calls, ["export", "export", "save", "delete", "import_new", "import_backup", "save"])
        self.assertTrue(self.present)

    def test_missing_destination_rejected_before_delete(self):
        with self.assertRaisesRegex(RuntimeError, "missing or ambiguous"):
            self.run_replace(dry_run=False, target_folder_path="Manual/Axes")
        self.assertNotIn("delete", self.calls)

    def test_explicit_destination_is_used_and_verified(self):
        destination = SimpleNamespace(Name="Manual", Folders=[], Screens=SimpleNamespace())
        def move_import(path, options):
            self.calls.append("destination_import")
            self.present = True
            self.service._find_screen = lambda *_: (self.current, destination)
        destination.Screens.Import = move_import
        self.folder.Folders = [destination]
        result = self.run_replace(dry_run=False, target_folder_path="Manual")
        self.assertEqual(result["target_folder_path"], "Manual")
        self.assertIn("destination_import", self.calls)
        self.assertNotIn("import_new", self.calls)


if __name__ == "__main__":
    unittest.main()
