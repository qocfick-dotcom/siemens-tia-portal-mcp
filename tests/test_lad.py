"""Offline LAD regression cases. No Portal, project, workstation or PLC required."""
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace as Obj
from unittest.mock import Mock, patch
import tempfile
import unittest

from src.lad.drawing import draw
from src.lad.graph import encode, inspect, parse
from src.lad.local import compare
from src.mcp.tools import SuperPLCMCPTools
from src.mcp_session_guard import SharedSession
from src.tia_engineering_ext import TiaEngineeringExtService

SOURCE = """Demo 500 示例
% Bool permit
@ T=Delay
> 许可
// 中文 & <示例>
Ready ( Auto | Manual /Fault ) : =#permit
#permit : TON,T,T#5s
> 请求
#permit Delay.Q Step=1 : +Request Step<2
"""


class LocalTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "Demo.xml"
        self.tools = SuperPLCMCPTools(None)

    def call(self, op, **args):
        response = self.tools.call("superplc_lad_" + op, args)
        self.assertTrue(response["ok"], response)
        return response["data"]["result"]

    def test_session_never_touches_portal_for_local_lad(self):
        services = Obj(tools=self.tools, call_tool=self.tools.call)
        session = SharedSession(Obj(portal=object()), services, self.path.parent)
        session.target = {"plc":"Another"}
        result = session.call("superplc_lad_write", dict(drawing=SOURCE, output_path=str(self.path), dry_run=False))
        self.assertTrue(result["ok"], result)
        self.assertTrue(session.call("superplc_lad_read", dict(source_path=str(self.path)))["ok"])
        self.assertFalse(session.journal.exists())

    def test_preview_write_read_validate(self):
        source = self.path.with_suffix(".lad")
        source.write_text(SOURCE, encoding="utf-8-sig")
        args = dict(source_path=str(source), output_path=str(self.path))
        plan = self.call("write", **args)
        self.assertFalse(self.path.exists())
        self.assertEqual("written", self.call("write", **args, dry_run=False, expected_digest=plan["digest"])["status"])
        self.assertFalse(self.tools.call("superplc_lad_write", dict(args, dry_run=False))["ok"])
        source = str(self.path)
        result = self.call("read", source_path=source, limit=1)
        self.assertEqual(result["source_digest"], plan["digest"])
        self.assertEqual(result["next_index"], 2)
        net, = result["networks"]
        self.assertEqual(net["texts"]["Comment"]["zh-CN"], "中文 & <示例>")
        self.assertIn("/Fault", net["actions"][0]["when"])
        self.assertEqual(net["actions"][1]["inputs"]["PT"], "T#5s")
        self.assertEqual(net["actions"][1]["instance"], "Delay")
        validation = self.call("validate", source_path=source)
        self.assertEqual(validation["network_count"], 2)
        strict = self.tools.call("superplc_lad_validate", dict(source_path=source, require_xsd=True))
        self.assertEqual(strict["ok"], validation["xsd"] == "passed")

    def test_insert_replace_delete_and_compare(self):
        self.path.write_bytes(encode(draw(SOURCE)))
        path = str(self.path)
        out = str(self.path.with_name("Edit.xml"))
        self.call("patch", source_path=path, output_path=out, network_index=3, operation="insert",
                  drawing="> 新增\nReset : -Request", dry_run=False)
        self.assertEqual(self.call("compare", source_path=path, compare_with=out)["changes"],
                         [dict(network_index=3, fields=["added"])])
        args = dict(source_path=out, output_path=out, network_index=3, operation="delete")
        plan = self.call("patch", **args)
        self.assertFalse(self.tools.call("superplc_lad_patch", dict(args, dry_run=False))["ok"])
        self.call("patch", **args, source_digest=plan["source_digest"], dry_run=False)
        self.assertTrue(self.call("compare", source_path=path, compare_with=out)["equal"])
        args.update(network_index=2, operation="replace", drawing="> 请求\n/Ready : +Request")
        self.assertFalse(self.tools.call("superplc_lad_patch", dict(args, source_digest=plan["source_digest"],
                                                                   dry_run=False))["ok"])
        self.call("patch", **args, source_digest=self.call("patch", **args)["source_digest"], dry_run=False)
        self.assertEqual(self.call("compare", source_path=path, compare_with=out)["changes"],
                         [dict(network_index=2, fields=["actions"])])

    def test_bad_inputs_cannot_write(self):
        args = dict(output_path=str(self.path), drawing=SOURCE, dry_run=False)
        for change in (dict(dry_run="false"), dict(extra=True), dict(expected_digest="stale"),
                       dict(source_path="relative.lad"), dict(drawing="Demo 5\n> test\nX : =#unknown")):
            self.assertFalse(self.tools.call("superplc_lad_write", args | change)["ok"])
        self.assertFalse(self.path.exists())

    def test_bad_graph_detected(self):
        for path, key, value in (("NameCon", "Name", "missing"), ("Access", "UId", "21"),
                                 ("IdentCon", "UId", "99999"), ("Part", "Name", "Mystery")):
            doc = draw(SOURCE)
            doc.find(".//" + path).set(key, value)
            with self.assertRaisesRegex(ValueError, "network 1"):
                inspect(doc)
        for bad in ("A | : =B", "A ( B : =X", "A : ~end", "A : =5", "A : +", "A : ~end =Z"):
            with self.assertRaises(ValueError, msg=bad):
                inspect(draw("Demo 1\n> Bad\n" + bad))
        with self.assertRaises(ValueError):
            parse(b"<!DOCTYPE Document><Document/>")
        doc = draw(SOURCE)
        doc.append(doc.find("SW.Blocks.FC"))
        with self.assertRaises(ValueError):
            inspect(doc)

    def test_semantics_and_text_comparison(self):
        left = inspect(draw(SOURCE))
        for change in (SOURCE.replace("/Fault", "Fault"), SOURCE.replace("1 :", "2 :"),
                       SOURCE.replace("+Request Step<2", "Step<2 +Request"), SOURCE.replace("中文", "改")):
            self.assertFalse(compare(left, inspect(draw(change)))["equal"])
        xml = encode(draw(SOURCE)).replace(b'UId="21"', b'UId="521"')
        self.assertTrue(compare(left, inspect(parse(xml)))["equal"])

    def test_strings_arithmetic_labels_and_call(self):
        doc = draw("""Demo 1
% Int n
> 计算
[start]
: LEN,Code,#n ADD,i,#n,1,#n SUB,i,#n,2,#n
#n>0 : CHARS,Bytes[0],#n,Code
: $Copy<Code !Update
Repeat : ~start""")
        ops = [a["op"] for a in inspect(parse(encode(doc)))["networks"][0]["actions"]]
        self.assertEqual(ops, ["LEN", "Add", "Sub", "Chars_TO_Strg", "S_Move", "Call", "Jump"])


class FC:
    ProgrammingLanguage = "LAD"

    def __init__(self, name, number):
        self.Name, self.Number = name, number


class ImportTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.file = self.root / "PLC" / "Blocks" / "Demo.xml"
        self.file.parent.mkdir(parents=True)
        self.file.write_bytes(encode(draw(SOURCE)))
        self.rel = r"\PLC\Blocks\Demo.xml"
        self.group = Obj(Blocks=[], Groups=[])
        self.plc = Obj(Name="Test", BlockGroup=self.group)
        self.offline = dict(online_state="Offline", plc_name="Test")
        self.vci = vci = Mock()
        vci._existing_scope.return_value = ({}, "ws", {})
        vci._workspace_sync_collection.return_value = []
        vci._relative_workspace_path.side_effect = lambda m: m.rel
        vci._normalize_relative_workspace_path.side_effect = lambda p: p
        vci._workspace_mapping_collection.return_value.Create.side_effect = lambda rel, b: Obj(rel=rel)
        self.status = Mock()
        vci._get_individual_status_service.return_value = (True, self.status, "")
        vci._compare_status_payload.side_effect = [dict(ok=True, compare_state=s, compare_details="None")
                                                   for s in ("Unknown", "Equal")]
        vci._compare_is_equal.side_effect = lambda s: s["compare_state"] == "Equal"
        vci._save_project.return_value = {"ok": True}
        vci.compare_workspace.return_value = dict(status="dry_run", items=[dict(path=self.rel, classification="equal")])
        self.manager = Obj(project=Obj(Path=Obj(FullName="Test.ap20")), plc_software=self.plc,
                           connected=True, connected_version="20", online_status=lambda: self.offline,
                           _project_service=Obj(_ensure_plc=lambda: self.plc), _vci_service=vci,
                           compile_plc=Mock(return_value=dict(state="Success", error_count=0)), dispatch_api=Mock())
        self.ext = TiaEngineeringExtService(self.manager)
        self.ext.exclusive_transaction = self.transaction
        self.options = dict(local_path=str(self.root), workspace_name="Test", relative_paths=[self.rel])
        self.commits = []
        for name, result in (("xsd_check", "passed"), ("_import_one", FC("Demo", 500)),
                             ("_export", self.file.read_bytes())):
            p = patch("src.lad.import_blocks." + name, return_value=result)
            setattr(self, name, p.start())
            self.addCleanup(p.stop)

    @contextmanager
    def transaction(self, description, use_transaction=True):
        tx = dict(commit=False)
        yield tx
        if use_transaction:
            self.commits.append(tx["commit"])

    def invoke(self, **options):
        return self.ext.change_transaction(**(self.options | dict(create_blocks=True, dry_run=False) | options))

    def test_import_preview_and_apply(self):
        plan = self.invoke(dry_run=True)
        self.assertEqual(plan["status"], "dry_run_ok", plan)
        self._import_one.assert_not_called()
        result = self.invoke(expected_digest=plan["digest"])
        self.assertEqual(result["status"], "applied", result)
        self.assertTrue(result["post_compare"]["verified"])
        self.assertEqual(self.commits, [True])
        self.status.InitializeStatus.assert_called_once()
        self.vci._save_project.assert_called_once()
        self.vci.push_workspace_all.assert_not_called()
        self.manager.compile_plc.assert_called_once()

    def test_reject_existing_name_number_or_mapping(self):
        for block in [FC("demo", 99), FC("Other", 500)]:
            self.group.Blocks = [block]
            self.assertEqual(self.invoke()["status"], "preflight_failed")
        self.group.Blocks = []
        self.vci._workspace_sync_collection.return_value = [Obj(rel=self.rel)]
        self.assertEqual(self.invoke()["status"], "preflight_failed")
        self._import_one.assert_not_called()

    def test_bound_scope_and_options(self):
        for change in (dict(force=True), dict(auto_detect=True), dict(compile=False), dict(use_transaction=False),
                       dict(relative_paths=[]), dict(relative_paths=[self.rel, self.rel])):
            self.assertEqual(self.invoke(**change)["status"], "validation_failed")
        for name in ("Other/Blocks/Demo.xml", "PLC/Blocks/../Blocks/Demo.xml", "PLC/Blocks/Demo.scl"):
            self.assertEqual(self.invoke(relative_paths=[name])["status"], "preflight_failed")
        digest = self.invoke(dry_run=True)["digest"]
        self.file.write_bytes(encode(draw(SOURCE.replace("Ready", "Broken"))))
        self.assertEqual(self.invoke(expected_digest=digest)["status"], "preflight_failed")
        self.offline["online_state"] = "Online"
        self.assertEqual(self.invoke()["status"], "preflight_failed")
        self._import_one.assert_not_called()

    def test_rollback_on_late_import_failure(self):
        self.file.with_name("Second.xml").write_bytes(encode(draw("Second 501\n> Test\nX : =Y")))
        self._import_one.side_effect = [FC("Demo", 500), RuntimeError("failed second import")]
        result = self.invoke(relative_paths=[self.rel, r"\PLC\Blocks\Second.xml"])
        self.assertEqual(result["status"], "rolled_back", result)
        self.assertEqual(self.commits, [False])
        self.manager.compile_plc.assert_not_called()
        self.vci._save_project.assert_not_called()

    def test_compile_failure_not_saved(self):
        self.manager.compile_plc.return_value = dict(state="Error", error_count=1)
        self.assertEqual(self.invoke()["status"], "applied_compile_failed")
        self._export.assert_not_called()
        self.vci._save_project.assert_not_called()

    def test_incomplete_compiler_result_never_saved(self):
        self.manager.compile_plc.return_value = {}
        self.assertEqual(self.invoke()["status"], "applied_compile_failed")
        self.vci._save_project.assert_not_called()

    def test_disposal_failure_is_uncertain(self):
        @contextmanager
        def dispose_error(*args):
            yield {"commit":False}
            raise RuntimeError("dispose failed")
        self.ext.exclusive_transaction = dispose_error
        result = self.invoke()
        self.assertEqual(result["status"], "changed_unverified")
        self.assertIsNone(result["transaction"]["committed"])
        self.manager.compile_plc.assert_not_called()

    def test_target_changes_during_import(self):
        def switch(*args):
            self.offline["plc_name"] = "Changed"
            return FC("Demo", 500)
        self._import_one.side_effect = switch
        self.assertEqual(self.invoke()["status"], "rolled_back")
        self.assertEqual(self.commits, [False])

    def test_readback_mismatch_cannot_initialize_or_save(self):
        self._export.return_value = encode(draw(SOURCE.replace("/Fault", "Fault")))
        result = self.invoke()
        self.assertEqual(result["status"], "changed_unverified")
        self.assertFalse(result["readback"][0]["equal"])
        self.status.InitializeStatus.assert_not_called()
        self.vci._save_project.assert_not_called()

    def test_mapping_conflict_never_initialized(self):
        self.vci._compare_status_payload.side_effect = [dict(ok=True, compare_state="Conflict")]
        self.assertEqual(self.invoke()["status"], "changed_unverified")
        self.status.InitializeStatus.assert_not_called()
        self.vci._save_project.assert_not_called()

    def test_wrong_path_after_save_not_verified(self):
        self.vci.compare_workspace.return_value["items"][0]["path"] = r"\Other\Blocks\Demo.xml"
        self.assertEqual(self.invoke()["status"], "changed_unverified")

    def test_alias_has_same_guards(self):
        tools = SuperPLCMCPTools(Obj(get_manager=lambda: self.manager))
        name = "superplc_import_blocks"
        request = self.options | dict(dry_run=False)
        for change in (dict(force=True), dict(dry_run=0), dict(local_path="relative")):
            self.assertFalse(tools.call(name, request | change)["ok"])
        self.offline["online_state"] = "Online"
        self.assertFalse(tools.call(name, request)["ok"])
        self.manager.dispatch_api.assert_not_called()
        self.offline["online_state"] = "Offline"
        tools.call(name, request)
        self.manager.dispatch_api.assert_called_once_with("ext_change_transaction", request | dict(create_blocks=True))
