from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from src.tia_vci_service import TiaVciService
from src.mcp.schemas import DEFAULT_TOOL_SPECS
from src.mcp.tools import SuperPLCMCPTools


class _Project:
    Name = "TestProject"

    def __init__(self):
        self.save_count = 0

    def Save(self):
        self.save_count += 1


class _Manager:
    def __init__(self):
        self.project = _Project()
        self.plc_display_name = "PLC_1"
        self.connected_version = "V20"

    def compile_plc(self):
        return {"status": "passed", "error_count": 0}


class _Mapping:
    def __init__(self, name, relative_path, compare_state, compare_details=""):
        self.Name = name
        self.RelativeWorkspacePath = relative_path
        self.compare_state = compare_state
        self.compare_details = compare_details
        self.sync_calls = []


class _StatusService:
    def __init__(self, mapping):
        self.mapping = mapping

    def UpdateStatus(self):
        return None

    def GetStatus(self):
        return SimpleNamespace(
            CompareState=self.mapping.compare_state,
            IndividualObjectCompareDetails=self.mapping.compare_details,
        )

    def Synchronize(self, mode):
        self.mapping.sync_calls.append(mode)
        self.mapping.compare_state = "Equal"
        self.mapping.compare_details = "None"


class _Workspace:
    Name = "WorkSpace_AIPLC"

    def __init__(self, mappings):
        self.mappings = mappings


class _MappedObject:
    def __init__(self, name, relative_dir, file_name, file_format, compare_state, compare_details=""):
        self.EngineeringObject = SimpleNamespace(Name=name)
        self.DirectoryPath = relative_dir
        self.FileNameWithoutExtension = file_name
        self.FileFormat = file_format
        self.compare_state = compare_state
        self.compare_details = compare_details
        self.sync_calls = []

    def GetStatus(self):
        return SimpleNamespace(
            CompareState=self.compare_state,
            IndividualObjectCompareDetails=self.compare_details,
        )

    def Synchronize(self, mode):
        self.sync_calls.append(mode)
        self.compare_state = "Equal"
        self.compare_details = "None"


class _V20Workspace:
    Name = "WorkSpace_AIPLC"

    def __init__(self, root, mapped_objects):
        self.RootPath = str(root)
        self.MappedObjects = mapped_objects


class _TestVciService(TiaVciService):
    def __init__(self, manager, workspace):
        super().__init__(manager)
        self.workspace = workspace
        self.synced = []

    def ensure_workspace(self, *args, **kwargs):
        return {"status": "ok"}

    def _vci_root_candidates(self):
        return [{"object": self.workspace}]

    def _workspace_collection(self, root):
        return [self.workspace]

    def _workspace_mapping_collection(self, workspace):
        return workspace.mappings

    def _get_individual_status_service(self, mapping):
        return True, _StatusService(mapping), ""

    def _sync_workspace_mapping(self, mapping, local_path, direction, force=False, *, current_check=None):
        self.synced.append(mapping.RelativeWorkspacePath)
        return True, {"before_status": mapping.compare_state}, "fake_sync"


class _TestV20VciService(TiaVciService):
    def __init__(self, manager, workspace):
        super().__init__(manager)
        self.workspace = workspace

    def ensure_workspace(self, *args, **kwargs):
        return {"status": "ok"}

    def _vci_root_candidates(self):
        return [{"object": self.workspace, "source": "test_v20"}]

    def _workspace_collection(self, root):
        return [self.workspace]

    def _load_vci_types(self):
        modes = SimpleNamespace(ProjectToWorkspace="ProjectToWorkspace", WorkspaceToProject="WorkspaceToProject")
        return True, {"SynchronizationMode": modes}, ""


class VciIncrementalPushTests(unittest.TestCase):
    def _make_service(self, root: Path):
        (root / "PLC").mkdir(parents=True)
        (root / "PLC" / "equal.xml").write_text("<Document />", encoding="utf-8")
        (root / "PLC" / "changed.xml").write_text("<Document />", encoding="utf-8")
        mappings = [
            _Mapping("Equal", r"\PLC\equal.xml", "Equal"),
            _Mapping("Changed", r"\PLC\changed.xml", "Different"),
        ]
        manager = _Manager()
        return _TestVciService(manager, _Workspace(mappings)), manager

    def test_dry_run_performs_compare_and_does_not_sync_or_save(self):
        with tempfile.TemporaryDirectory() as temp:
            service, manager = self._make_service(Path(temp))
            result = service.push_workspace_all(local_path=temp, dry_run=True)

            self.assertEqual(result["status"], "dry_run")
            self.assertEqual(result["planned"], 1)
            self.assertEqual(result["skipped_equal"], 1)
            self.assertEqual(result["failed"], 0)
            self.assertEqual(service.synced, [])
            self.assertEqual(manager.project.save_count, 0)
            self.assertTrue(Path(result["report_path"]).is_file())

    def test_actual_push_skips_equal_mapping_and_saves_project(self):
        with tempfile.TemporaryDirectory() as temp:
            service, manager = self._make_service(Path(temp))
            result = service.push_workspace_all(local_path=temp, dry_run=False)

            self.assertEqual(result["status"], "pushed")
            self.assertEqual(result["pushed"], 1)
            self.assertEqual(result["skipped_equal"], 1)
            self.assertEqual(service.synced, [r"\PLC\changed.xml"])
            self.assertEqual(manager.project.save_count, 1)
            self.assertTrue(result["save_result"]["ok"])


class VciIncrementalPullTests(unittest.TestCase):
    def _make_service(self, root: Path):
        (root / "PLC").mkdir(parents=True)
        for name in ("equal.scl", "project.scl", "local.scl", "conflict.scl", "unknown.scl"):
            (root / "PLC" / name).write_text("FUNCTION X : Void\nEND_FUNCTION", encoding="utf-8")
        objects = [
            _MappedObject("Equal", r"\PLC", "equal", "Scl", "Equal", "None"),
            _MappedObject("ProjectChanged", r"\PLC", "project", "Scl", "Unequal", "ProjectObjectChanged"),
            _MappedObject("LocalChanged", r"\PLC", "local", "Scl", "Unequal", "WorkspaceFileChanged"),
            _MappedObject("Conflict", r"\PLC", "conflict", "Scl", "Unequal", "ProjectObjectChanged, WorkspaceFileChanged"),
            _MappedObject("Missing", r"\PLC", "missing", "Scl", "WorkspaceFileMissing", "None"),
            _MappedObject("Unknown", r"\PLC", "unknown", "Scl", "Unknown", "None"),
        ]
        manager = _Manager()
        return _TestV20VciService(manager, _V20Workspace(root, objects)), objects

    def test_compare_workspace_classifies_without_synchronizing(self):
        with tempfile.TemporaryDirectory() as temp:
            service, objects = self._make_service(Path(temp))
            result = service.compare_workspace(local_path=temp)

            self.assertEqual(result["status"], "dry_run")
            self.assertEqual(result["compared"], 6)
            self.assertEqual(result["planned"], 2)
            self.assertEqual(result["skipped_equal"], 1)
            self.assertEqual(result["skipped_local_changed"], 1)
            self.assertEqual(result["blocked_conflicts"], 1)
            self.assertEqual(result["blocked_unknown"], 1)
            self.assertTrue(all(not item.sync_calls for item in objects))

    def test_incremental_pull_only_synchronizes_project_changed_and_missing(self):
        with tempfile.TemporaryDirectory() as temp:
            service, objects = self._make_service(Path(temp))
            result = service.pull_workspace_changed(local_path=temp, dry_run=False)

            self.assertEqual(result["status"], "partial")
            self.assertEqual(result["pulled"], 2)
            self.assertEqual(objects[0].sync_calls, [])
            self.assertEqual(objects[1].sync_calls, ["ProjectToWorkspace"])
            self.assertEqual(objects[2].sync_calls, [])
            self.assertEqual(objects[3].sync_calls, [])
            self.assertEqual(objects[4].sync_calls, ["ProjectToWorkspace"])
            self.assertEqual(objects[5].sync_calls, [])

    def test_single_pull_skips_equal_mapping(self):
        with tempfile.TemporaryDirectory() as temp:
            service, objects = self._make_service(Path(temp))
            ok, detail, method = service._sync_workspace_mapping(
                objects[0], Path(temp), direction="pull", force=False,
            )

            self.assertTrue(ok)
            self.assertEqual(method, "compare_equal_skip")
            self.assertTrue(detail["up_to_date"])
            self.assertEqual(objects[0].sync_calls, [])

    def test_relative_path_filter_limits_compare_and_pull(self):
        with tempfile.TemporaryDirectory() as temp:
            service, objects = self._make_service(Path(temp))
            result = service.pull_workspace_changed(
                local_path=temp,
                dry_run=False,
                relative_paths=[r"\PLC\project.scl"],
            )

            self.assertEqual(result["status"], "pulled")
            self.assertEqual(result["compared"], 1)
            self.assertEqual(result["pulled"], 1)
            self.assertEqual(objects[1].sync_calls, ["ProjectToWorkspace"])
            self.assertTrue(all(not item.sync_calls for i, item in enumerate(objects) if i != 1))

    def test_targeted_pull_rejects_another_workspace_root(self):
        with tempfile.TemporaryDirectory() as temp:
            service, objects = self._make_service(Path(temp))
            service.workspace.RootPath = str(Path(temp) / "other")
            with self.assertRaisesRegex(ValueError, "RootPath"):
                service.pull_workspace_changed(local_path=temp, dry_run=False,
                                               relative_paths=[r"\PLC\project.scl"])
            self.assertTrue(all(not item.sync_calls for item in objects))

    def test_legacy_status_service_is_used_for_incremental_pull(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "PLC").mkdir(parents=True)
            (root / "PLC" / "legacy.scl").write_text("FUNCTION X : Void\nEND_FUNCTION", encoding="utf-8")
            mapping = _Mapping(
                "Legacy",
                r"\PLC\legacy.scl",
                "Unequal",
                "ProjectObjectChanged",
            )
            service = _TestVciService(_Manager(), _Workspace([mapping]))
            service._load_vci_types = lambda: (
                True,
                {
                    "IndividualObjectSynchronizationStatus": object,
                    "SynchronizationMode": SimpleNamespace(
                        ProjectToWorkspace="ProjectToWorkspace",
                        WorkspaceToProject="WorkspaceToProject",
                    ),
                },
                "",
            )
            ok, detail, method = TiaVciService._sync_workspace_mapping(
                service,
                mapping, root, direction="pull", force=False,
            )

            self.assertTrue(ok)
            self.assertEqual(method, "IndividualObjectSynchronizationStatus.Synchronize(pull)")
            self.assertEqual(mapping.sync_calls, ["ProjectToWorkspace"])
            self.assertEqual(detail["after_status"]["compare_state"], "Equal")

    def test_incremental_pull_tools_are_registered(self):
        schema_names = {spec.name for spec in DEFAULT_TOOL_SPECS}
        for name in (
            "superplc_vci_compare_workspace",
            "superplc_vci_pull_workspace_changed",
        ):
            self.assertIn(name, schema_names)
            self.assertIn(name, SuperPLCMCPTools.ACTIVE_TOOLS)


if __name__ == "__main__":
    unittest.main()
