"""Tests for the Openness-manual extensions (no TIA Portal required: fakes stand in for Openness objects)."""
from __future__ import annotations

import io
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.mcp.schemas import DEFAULT_TOOL_SPECS, EXTENSION_TOOL_SPECS
from src.mcp.tools import SuperPLCMCPTools
from src.tia_api import TiaApiFacade
from src.tia_engineering_ext import (
    CONFIRM_CHANGE_TRANSACTION,
    TiaEngineeringExtService,
    classify_access,
    decode_source_bytes,
    fingerprint_diff,
)
from src.tia_project_service import TiaProjectService


# ---------------------------------------------------------------- fakes
class _Collection(list):
    def Find(self, name, *_):
        for item in self:
            if getattr(item, "Name", None) == name:
                return item
        return None


class _Obj:
    def __init__(self, Name, **kw):
        self.Name = Name
        self.deleted = False
        for k, v in kw.items():
            setattr(self, k, v)

    def Delete(self):
        self.deleted = True


def _group(name, blocks=(), groups=()):
    return _Obj(name, Blocks=_Collection(blocks), Groups=_Collection(groups))


class _Plc:
    def __init__(self, block_root, type_root=None, to_root=None):
        self.BlockGroup = block_root
        self.TypeGroup = type_root or _Obj("PLC data types", Types=_Collection(), Groups=_Collection())
        self.TechnologicalObjectGroup = to_root or _Obj("Technology objects", TechnologicalObjects=_Collection(), Groups=_Collection())
        self.TagTableGroup = _Obj("PLC tags", TagTables=_Collection(), Groups=_Collection())


class _ProjectStub:
    def __init__(self):
        self.saved = 0

    def Save(self):
        self.saved += 1


class _Mgr:
    def __init__(self, plc):
        self.plc_software = plc
        self.project = _ProjectStub()


class _Exclusive:
    def __init__(self, log):
        self.log = log

    def Transaction(self, project, text):
        self.log.append(("transaction", text))
        return _Transaction(self.log)

    def Dispose(self):
        self.log.append(("exclusive_dispose",))


class _Transaction:
    def __init__(self, log):
        self.log = log

    def CommitOnDispose(self):
        self.log.append(("commit",))

    def Dispose(self):
        self.log.append(("transaction_dispose",))


class _Portal:
    def __init__(self):
        self.log = []

    def ExclusiveAccess(self, text):
        self.log.append(("exclusive", text))
        return _Exclusive(self.log)


class _FakeVci:
    def __init__(self, push_failed=0):
        self.push_failed = push_failed
        self.push_calls = []
        self.saved = 0

    def push_workspace_all(self, **kw):
        self.push_calls.append(kw)
        if kw.get("dry_run"):
            return {"status": "dry_run", "planned": 1, "items": [{"relative_path": "\\PLC\\A.scl", "status": "would_push"}]}
        return {"status": "pushed", "pushed": 1, "failed": self.push_failed, "items": [{"relative_path": "\\PLC\\A.scl", "status": "pushed"}]}

    def compare_workspace(self, **kw):
        return {"items": [{"relative_path": "\\PLC\\A.scl", "classification": "equal"}]}

    def _save_project(self):
        self.saved += 1
        return {"ok": True}


class _ExtMgr:
    def __init__(self, vci):
        self.portal = _Portal()
        self.project = _ProjectStub()
        self._vci_service = vci
        self.compiled = 0

    def compile_plc(self):
        self.compiled += 1
        return {"state": "Success", "error_count": 0, "warning_count": 0, "messages": []}


class _Runtime:
    def __init__(self, manager):
        self.manager = manager

    def get_manager(self):
        return self.manager


class _DispatchManager:
    def __init__(self):
        self.calls = []

    def dispatch_api(self, action, payload):
        self.calls.append((action, payload))
        return {"ok": True}


class _RouteTools(SuperPLCMCPTools):
    def _ensure_connection_boundary(self, name, arguments):
        return None

    def _ensure_connected(self, name):
        return None

    def _require_vci_local_path(self, name, arguments):
        return None

    def _ensure_offline_for_mutation(self, name, arguments):
        return None


# ---------------------------------------------------------------- tests
class PureHelperTests(unittest.TestCase):
    def test_classify_access(self):
        self.assertEqual(classify_access("Write"), "write")
        self.assertEqual(classify_access("ReadWriteAndSymbol"), "write")
        self.assertEqual(classify_access("Read"), "read")
        self.assertEqual(classify_access("Call"), "call")
        self.assertEqual(classify_access("Declaration"), "other")

    def test_decode_source_bytes(self):
        self.assertEqual(decode_source_bytes("步序".encode("utf-8"))["encoding"], "utf-8")
        self.assertEqual(decode_source_bytes(b"\xef\xbb\xbf" + "步序".encode("utf-8"))["encoding"], "utf-8-sig")
        gb = decode_source_bytes("步序".encode("gb18030"))
        self.assertEqual(gb["encoding"], "gb18030")
        self.assertEqual(gb["text"], "步序")

    def test_fingerprint_diff(self):
        self.assertTrue(fingerprint_diff({"a": "1"}, {"a": "1"})["equal"])
        diff = fingerprint_diff({"a": "1", "b": "2"}, {"a": "9", "c": "3"})
        self.assertEqual(diff["changed"], ["a"])
        self.assertEqual(diff["added"], ["c"])
        self.assertEqual(diff["removed"], ["b"])


class DeleteKindsTests(unittest.TestCase):
    def _service(self):
        empty = _group("10_Press_BIW")
        full = _group("0_SystemPiece", blocks=[_Obj("Main")])
        root = _group("Program blocks", groups=[empty, full])
        udt = _Obj("PressNH_udt")
        type_root = _Obj("PLC data types", Types=_Collection([udt]), Groups=_Collection())
        to = _Obj("SV_OP100_X")
        to_root = _Obj("Technology objects", TechnologicalObjects=_Collection([to]), Groups=_Collection())
        svc = TiaProjectService(_Mgr(_Plc(root, type_root, to_root)))
        svc._xref_use_count = lambda obj: {"UsedBy": 0}
        return svc, empty, udt, to

    def test_empty_group_udt_and_technology_object_delete(self):
        svc, empty, udt, to = self._service()
        objects = [
            {"kind": "block_group", "name": "10_Press_BIW"},
            {"kind": "plc_type", "name": "PressNH_udt"},
            {"kind": "technology_object", "name": "SV_OP100_X"},
        ]
        preview = svc.delete_plc_objects(objects, dry_run=True)
        self.assertEqual(preview["status"], "dry_run_ok")
        self.assertFalse(empty.deleted)
        applied = svc.delete_plc_objects(objects, dry_run=False, confirmation="DELETE_PLC_OBJECTS")
        self.assertEqual(applied["status"], "deleted")
        self.assertTrue(empty.deleted and udt.deleted and to.deleted)

    def test_non_empty_group_is_refused(self):
        svc, *_ = self._service()
        result = svc.delete_plc_objects([{"kind": "block_group", "name": "0_SystemPiece"}], dry_run=False, confirmation="DELETE_PLC_OBJECTS")
        self.assertEqual(result["status"], "validation_failed")
        self.assertIn("not empty", result["error"])

    def test_used_by_warning(self):
        svc, *_ = self._service()
        svc._xref_use_count = lambda obj: {"UsedBy": 3, "Uses": 5}
        result = svc.delete_plc_objects([{"kind": "plc_type", "name": "PressNH_udt"}], dry_run=True)
        self.assertIn("still referenced", result.get("warning", ""))

    def test_uses_only_is_not_a_warning(self):
        svc, *_ = self._service()
        svc._xref_use_count = lambda obj: {"Uses": 5}
        result = svc.delete_plc_objects([{"kind": "plc_type", "name": "PressNH_udt"}], dry_run=True)
        self.assertNotIn("warning", result)

    def test_unknown_kind_rejected(self):
        svc, *_ = self._service()
        with self.assertRaisesRegex(RuntimeError, "unsupported object kind"):
            svc.delete_plc_objects([{"kind": "device", "name": "x"}])


class TransactionTests(unittest.TestCase):
    def test_commit_and_rollback(self):
        ext = TiaEngineeringExtService(_ExtMgr(_FakeVci()))
        with ext.exclusive_transaction("ok") as tx:
            tx["commit"] = True
        self.assertIn(("commit",), ext.manager.portal.log)
        ext.manager.portal.log.clear()
        with ext.exclusive_transaction("no commit"):
            pass
        self.assertNotIn(("commit",), ext.manager.portal.log)
        self.assertIn(("transaction_dispose",), ext.manager.portal.log)
        self.assertIn(("exclusive_dispose",), ext.manager.portal.log)

    def test_exception_rolls_back(self):
        ext = TiaEngineeringExtService(_ExtMgr(_FakeVci()))
        with self.assertRaises(ValueError):
            with ext.exclusive_transaction("boom") as tx:
                tx["commit"] = True
                raise ValueError("boom")
        self.assertNotIn(("commit",), ext.manager.portal.log)
        self.assertIn(("exclusive_dispose",), ext.manager.portal.log)


class ChangeTransactionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "PLC").mkdir()
        (self.root / "PLC" / "A.scl").write_bytes('FUNCTION "A" : Void\n// 步序\nEND_FUNCTION\n'.encode("utf-8"))

    def tearDown(self):
        self.tmp.cleanup()

    def _ext(self, push_failed=0):
        return TiaEngineeringExtService(_ExtMgr(_FakeVci(push_failed)))

    def test_missing_file_fails_preflight(self):
        result = self._ext().change_transaction("WS", str(self.root), ["\\PLC\\Missing.scl"])
        self.assertEqual(result["status"], "preflight_failed")

    def test_dry_run_then_confirmation(self):
        ext = self._ext()
        dry = ext.change_transaction("WS", str(self.root), ["\\PLC\\A.scl"])
        self.assertEqual(dry["status"], "dry_run_ok")
        self.assertEqual(len(ext.manager._vci_service.push_calls), 1)
        refused = ext.change_transaction("WS", str(self.root), ["\\PLC\\A.scl"], dry_run=False)
        self.assertEqual(refused["status"], "confirmation_required")

    def test_apply_commits_compiles_and_saves(self):
        ext = self._ext()
        result = ext.change_transaction("WS", str(self.root), ["\\PLC\\A.scl"], dry_run=False, confirmation=CONFIRM_CHANGE_TRANSACTION)
        self.assertEqual(result["status"], "applied")
        real_push = ext.manager._vci_service.push_calls[-1]
        self.assertFalse(real_push["save_project"])
        self.assertIn(("commit",), ext.manager.portal.log)
        self.assertEqual(ext.manager.compiled, 1)
        self.assertEqual(ext.manager._vci_service.saved, 1)
        self.assertTrue(Path(result["backup_dir"], "PLC", "A.scl").is_file())

    def test_failed_push_rolls_back_without_compile_or_save(self):
        ext = self._ext(push_failed=1)
        result = ext.change_transaction("WS", str(self.root), ["\\PLC\\A.scl"], dry_run=False, confirmation=CONFIRM_CHANGE_TRANSACTION)
        self.assertEqual(result["status"], "rolled_back")
        self.assertNotIn(("commit",), ext.manager.portal.log)
        self.assertEqual(ext.manager.compiled, 0)
        self.assertEqual(ext.manager._vci_service.saved, 0)


class _Mapping:
    def __init__(self, name, rel):
        self.LinkedProjectObject = _Obj(name)
        self.RelativeWorkspacePath = rel


class _MappingVci:
    def __init__(self, mappings):
        self.ws = _Obj("Workspace_1", Mappings=_Collection(mappings))

    def _find_workspace_by_name(self, name):
        return self.ws if name == "Workspace_1" else None

    def _vci_root_candidates(self):
        return [{"object": _Obj("root", Workspaces=_Collection([self.ws]))}]

    def _workspace_collection(self, root):
        return root.Workspaces

    def _workspace_mapping_collection(self, ws):
        return ws.Mappings

    def _iter_collection(self, c):
        return list(c or [])

    def _object_name(self, o):
        return o.Name

    def _relative_workspace_path(self, m):
        return m.RelativeWorkspacePath

    def _workspace_root_path(self, ws):
        return r"D:\Proj\Vci"

    def _normalize_relative_workspace_path(self, v):
        return "\\" + str(v).replace("/", "\\").lstrip("\\")


class VciMappingTests(unittest.TestCase):
    def test_restore_repoints_moved_mapping(self):
        mapping = _Mapping("Main", "\\PLC\\程序块\\Main.scl")
        vci = _MappingVci([mapping])

        class _PS:
            def _find_block(self, name):
                return _Obj(name)

        mgr = type("M", (), {})()
        mgr._vci_service, mgr._project_service = vci, _PS()
        ext = TiaEngineeringExtService(mgr)
        captured = ext.capture_block_vci_mappings("Main")
        self.assertEqual(captured, [{"workspace": "Workspace_1", "relative_path": "\\PLC\\程序块\\Main.scl"}])
        mapping.RelativeWorkspacePath = "\\PLC\\Objects\\Main.xml"   # what GenerateBlocksFromSource caused
        outcome = ext.restore_block_vci_mappings("Main", captured)
        self.assertEqual(outcome[0]["status"], "repointed")
        self.assertEqual(mapping.RelativeWorkspacePath, "\\PLC\\程序块\\Main.scl")

    def test_fix_mappings_dry_run_and_apply(self):
        mapping = _Mapping("Main", "\\PLC\\Objects\\Main.xml")
        mgr = type("M", (), {})()
        mgr._vci_service, mgr.project = _MappingVci([mapping]), _ProjectStub()
        ext = TiaEngineeringExtService(mgr)
        items = [{"object_name": "Main", "relative_path": "\\PLC_OP20\\程序块\\0_SystemPiece\\Main.scl"}]
        dry = ext.vci_fix_mappings("Workspace_1", items)
        self.assertEqual(dry["plan"][0]["status"], "repoint")
        self.assertEqual(mapping.RelativeWorkspacePath, "\\PLC\\Objects\\Main.xml")
        applied = ext.vci_fix_mappings("Workspace_1", items, dry_run=False, confirmation="FIX_VCI_MAPPINGS")
        self.assertEqual(applied["status"], "fixed")
        self.assertEqual(mapping.RelativeWorkspacePath, "\\PLC_OP20\\程序块\\0_SystemPiece\\Main.scl")


class _MappedObject:
    """V20 MappedObject: EngineeringObject, read-only path, deletable."""

    def __init__(self, name, rel, owner):
        self.EngineeringObject = _Obj(name)
        self._rel = rel
        self._owner = owner

    @property
    def RelativeWorkspacePath(self):
        return self._rel

    def Delete(self):
        self._owner.remove(self)


class _CreatingMappings(_Collection):
    def __init__(self, mapped):
        super().__init__()
        self.mapped = mapped

    def Create(self, rel, obj):
        self.mapped.append(_MappedObject(obj.Name, rel, self.mapped))


class V20MappedObjectTests(unittest.TestCase):
    def test_fix_finds_mapped_object_and_recreates(self):
        vci = _MappingVci([])
        mapped = _Collection()
        mapped.append(_MappedObject("Main", "\\PLC\\Objects\\Main.xml", mapped))
        vci.ws.MappedObjects = mapped
        vci.ws.Mappings = _CreatingMappings(mapped)

        class _PS:
            def _find_block(self, name):
                return _Obj(name)

        mgr = type("M", (), {})()
        mgr._vci_service, mgr._project_service, mgr.project = vci, _PS(), _ProjectStub()
        ext = TiaEngineeringExtService(mgr)
        items = [{"object_name": "Main", "relative_path": "\\PLC_OP20\\程序块\\0_SystemPiece\\Main.scl"}]
        dry = ext.vci_fix_mappings("Workspace_1", items)
        self.assertEqual(dry["plan"][0]["status"], "repoint")
        self.assertEqual(dry["plan"][0]["sources"], ["mapped_object"])
        applied = ext.vci_fix_mappings("Workspace_1", items, dry_run=False, confirmation="FIX_VCI_MAPPINGS")
        self.assertEqual(applied["plan"][0]["result"], "recreated")
        self.assertEqual([m.RelativeWorkspacePath for m in mapped], ["\\PLC_OP20\\程序块\\0_SystemPiece\\Main.scl"])


class LinkedObjectTests(unittest.TestCase):
    def test_name_via_get_attribute_and_rooted_path(self):
        class _IEngObj:  # like pythonnet's IEngineeringObject view: no .Name
            def GetAttribute(self, key):
                return "Main" if key == "Name" else None

        mgr = type("M", (), {})()
        mgr._vci_service = _MappingVci([])
        ext = TiaEngineeringExtService(mgr)
        mapping = type("Mo", (), {"EngineeringObject": _IEngObj()})()
        self.assertEqual(ext._linked_name(mapping), "Main")
        rooted = "\\D:\\Proj\\Vci\\PLC_OP30\\程序块\\Main.scl"
        self.assertEqual(ext._workspace_relative(mgr._vci_service.ws, rooted), "\\PLC_OP30\\程序块\\Main.scl")


class PrepareEditTests(unittest.TestCase):
    def test_names_resolve_and_verdicts(self):
        lamp = _Mapping("Lamp", "\\PLC_OP30\\程序块\\Lamp.scl")
        seq = _Mapping("ST2_Seq", "\\PLC_OP30\\程序块\\ST2_Seq.scl")
        vci = _MappingVci([lamp, seq])
        calls = {}

        def pull(**kw):
            calls.update(kw)
            return {"duration_seconds": 0.6, "pulled": 1, "items": [
                {"path": "\\PLC_OP30\\程序块\\Lamp.scl", "status": "pulled", "local_file": "D:\\x\\Lamp.scl"},
                {"path": "\\PLC_OP30\\程序块\\ST2_Seq.scl", "status": "conflict", "reason": "both changed"},
            ]}

        vci.pull_workspace_changed = pull
        vci._mapping_path_relative_to_root = lambda root, p: p
        mgr = type("M", (), {})()
        mgr._vci_service = vci
        ext = TiaEngineeringExtService(mgr)
        r = ext.vci_prepare_edit("Workspace_1", r"D:\Proj\Vci", block_names=["Lamp", "ST2_Seq", "Nope"])
        self.assertEqual(sorted(calls["relative_paths"]), sorted([lamp.RelativeWorkspacePath, seq.RelativeWorkspacePath]))
        self.assertFalse(calls["force"])
        verdicts = {f["relative_path"].split("\\")[-1]: f["verdict"] for f in r["files"]}
        self.assertEqual(verdicts, {"Lamp.scl": "ready", "ST2_Seq.scl": "conflict"})
        self.assertEqual(r["unmapped_block_names"], ["Nope"])
        self.assertEqual(r["status"], "attention")


class WiringTests(unittest.TestCase):
    def test_extension_tools_registered_and_safe_by_default(self):
        names = {spec.name for spec in DEFAULT_TOOL_SPECS}
        for spec in EXTENSION_TOOL_SPECS:
            self.assertIn(spec.name, names)
            self.assertIn(spec.name, SuperPLCMCPTools.ACTIVE_TOOLS)
            self.assertIn(spec.name, SuperPLCMCPTools.EXTENSION_TOOL_ACTIONS)
            props = spec.input_schema.get("properties", {})
            # prepare_edit only refreshes workspace files from TIA (guarded pull), never the project.
            if "dry_run" in props and spec.name != "superplc_vci_prepare_edit":
                self.assertTrue(props["dry_run"]["default"], spec.name)

    def test_extension_route(self):
        manager = _DispatchManager()
        tools = _RouteTools(_Runtime(manager))
        tools.call("superplc_xref", {"object_names": ["oOP30_StartLamp"], "access_filter": "write"})
        self.assertEqual(manager.calls[-1][0], "ext_cross_references")
        rejected = tools.call("superplc_online_fingerprint", {"address": "192.168.0.100", "save_path": "relative.json"})
        self.assertFalse(rejected["ok"])

    def test_change_transaction_requires_offline_when_applying(self):
        class _Online:
            def online_status(self):
                return {"online_state": "Online"}

        tools = SuperPLCMCPTools(_Runtime(_Online()))
        self.assertIsNotNone(tools._ensure_offline_for_mutation("superplc_change_transaction", {"dry_run": False}))
        self.assertIsNone(tools._ensure_offline_for_mutation("superplc_change_transaction", {"dry_run": True}))

    def test_api_extension_filters_payload_and_maps_failures(self):
        received = {}

        class _Ext:
            def hw_change_type(self, **kw):
                received.update(kw)
                return {"status": "confirmation_required", "error": "confirmation must equal CHANGE_DEVICE_TYPE"}

        mgr = type("M", (), {})()
        mgr._engineering_ext = _Ext()
        api = TiaApiFacade(mgr)
        resp = api.dispatch_api("ext_hw_change_type", {"device_name": "PLC_OP30", "type_identifier": "X", "junk": 1})
        self.assertNotIn("junk", received)
        self.assertFalse(resp["ok"])

    def test_stdin_is_reconfigured_to_utf8(self):
        from src import mcp_main

        class _Stream(io.StringIO):
            def reconfigure(self, **kw):
                self.kw = kw

        saved = sys.stdin, sys.stdout, sys.stderr
        try:
            sys.stdin, sys.stdout, sys.stderr = _Stream(), _Stream(), _Stream()
            stdin = sys.stdin
            mcp_main.configure_stdio_encoding()
            self.assertEqual(stdin.kw["encoding"], "utf-8")
        finally:
            sys.stdin, sys.stdout, sys.stderr = saved


if __name__ == "__main__":
    unittest.main()
