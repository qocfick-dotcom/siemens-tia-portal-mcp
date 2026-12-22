"""Folder paths must be explicit and creation plans must be non-mutating."""
import unittest
from types import SimpleNamespace as NS

from src.tia_hmi_classic_service import TiaHmiClassicService


class Folders(list):
    def Create(self, name):
        folder = NS(Name=name, Folders=Folders(), Screens=[], TagTables=[])
        self.append(folder)
        return folder


class HmiFolderTests(unittest.TestCase):
    def setUp(self):
        self.saved = []
        self.root = NS(Name="Root", Folders=Folders(), Screens=[], TagTables=[])
        self.service = TiaHmiClassicService(NS(project=NS(Save=lambda: self.saved.append(True))))
        self.service._require_classic_target = lambda: NS(ScreenFolder=self.root, TagFolder=self.root)

    def test_preview_and_idempotent_apply(self):
        paths = ["Diagnostics/IO", "Diagnostics/Alarms"]
        result = self.service.organize_folders(paths=paths)
        self.assertEqual(result["missing"], ["Diagnostics", "Diagnostics/Alarms", "Diagnostics/IO"])
        self.assertEqual(self.root.Folders, [])
        result = self.service.organize_folders(paths=paths, dry_run=False)
        self.assertEqual(len(result["created"]), 3)
        self.assertEqual(len(self.saved), 3)
        self.assertEqual(self.service.organize_folders(paths=paths, dry_run=False)["created"], [])
        self.assertEqual(self.service._exact_folder(self.root, "Diagnostics/IO").Name, "IO")

    def test_all_paths_validated_before_any_write(self):
        for bad in ["../IO", "/IO", "IO/", "IO//Sub", " IO", "C:/IO"]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.service.organize_folders(paths=["Good", bad], dry_run=False)
        self.assertEqual(self.root.Folders, [])
        self.assertEqual(self.saved, [])

    def test_duplicate_leaf_requires_full_path(self):
        self.service.organize_folders(paths=["A/IO", "B/IO"], dry_run=False)
        with self.assertRaisesRegex(RuntimeError, "missing or ambiguous"):
            self.service._exact_folder(self.root, "IO")

    def test_tag_inventory_includes_nested_tables(self):
        self.service.organize_folders(kind="tags", paths=["Manual"], dry_run=False)
        self.root.Folders[0].TagTables = [NS(Name="Cylinders", Tags=[1, 2])]
        result = self.service.organize_folders(kind="tags")
        self.assertEqual(result["folders"][1]["tables"], [{"name": "Cylinders", "tag_count": 2}])


if __name__ == "__main__":
    unittest.main()
