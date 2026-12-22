"""No network, project attachment or TIA API is required."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock
from src.tia_vci_service import TiaVciService


class Collection(list):
    @property
    def Count(self):
        return len(self)

    def Find(self, block):
        return self[0]


class Scope(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.local = Path(tmp.name).resolve()
        for sub in ("reports", ".vci", "PLC"):
            (self.local/sub).mkdir()
        self.block = NS(Name="Move")
        self.item = NS(EngineeringObject=self.block, RelativeWorkspacePath=r"\PLC\Move.scl")
        self.items = Collection([self.item, NS(RelativeWorkspacePath=r"\PLC\Other.scl")])
        self.ws = NS(Name="W", RootPath=str(self.local), MappedObjects=self.items)
        self.v = TiaVciService(NS(_project_service=NS(_blocks_at=lambda names: {"Move": self.block})))
        self.v._vci_root_candidates = lambda: [dict(object=NS(Workspaces=[self.ws]), source="test")]
        self.v._project_name = lambda: "project"
        self.paths = [r"\PLC\Move.scl"]
        (self.local/"PLC/Move.scl").write_text("example")

    def select(self):
        return self.v._select_live(self.items, self.local, self.paths, self.v._build_rel_filter(self.local, self.paths))

    def test_exact_status_rechecked(self):
        self.v._mapping_preflight = Mock(return_value=dict(path=self.paths[0], classification="equal", ok=True))
        self.v._pull_preflight = Mock(return_value=dict(path=self.paths[0], classification="equal", ok=True))
        self.v.ensure_workspace = Mock(side_effect=AssertionError("full discovery"))
        self.v._update_dirty_baseline = Mock(return_value={})
        self.v._sync_workspace_mapping = Mock(side_effect=AssertionError("no write during preview"))
        for op in (self.v.compare_workspace, self.v.push_workspace_all, self.v.push_workspace_all):
            info=op("W", str(self.local), relative_paths=self.paths)
            self.assertEqual((info["selection"],info["skipped_filtered"]), ("indexed_find",1))
        self.assertEqual(self.v._mapping_preflight.call_count,2)
        self.assertEqual(self.v._pull_preflight.call_count,1)

    def test_no_change_does_not_enter_write_path(self):
        from test_engineering_ext import _ExtMgr, TiaEngineeringExtService
        manager = _ExtMgr(self.v)
        self.v._mapping_preflight = Mock(return_value=dict(path=self.paths[0],classification="equal",ok=True))
        self.v._sync_workspace_mapping = Mock(side_effect=AssertionError("no sync"))
        self.v._save_project = Mock(side_effect=AssertionError("no save"))
        self.v.compare_workspace = Mock(side_effect=AssertionError("no extra compare"))
        result = TiaEngineeringExtService(manager).change_transaction("W",str(self.local),self.paths,dry_run=False)
        self.assertEqual((result["status"],result["changed"]),("nothing_to_push",0))
        self.assertEqual(self.v._mapping_preflight.call_count,1)
        self.assertFalse(manager.portal.log)
        self.assertEqual(manager.compiled,0)
        self.assertFalse(list((self.local/"reports").iterdir()))
        self.v.push_workspace_all("W", str(self.local), relative_paths=self.paths, dry_run=False, compile_after=True)
        self.v._save_project.assert_not_called()

    def test_transaction_uses_binding_without_initializing_workspace(self):
        from test_engineering_ext import _ExtMgr, TiaEngineeringExtService
        (self.local/"reports").rmdir()
        (self.local/".vci").rmdir()
        self.v.ensure_workspace = Mock(side_effect=AssertionError("unrequested workspace setup"))
        self.v._mapping_preflight = Mock(return_value=dict(path=self.paths[0], classification="equal", ok=True))
        ext = TiaEngineeringExtService(_ExtMgr(self.v))
        for workspace, status in (("W", "nothing_to_push"), ("missing", "preflight_failed")):
            result = ext.change_transaction(workspace, str(self.local), self.paths, dry_run=False)
            self.assertEqual(result["status"], status)
        self.assertEqual(list(self.local.iterdir()), [self.local/"PLC"])
        self.assertFalse(ext.manager.portal.log)

    def test_mcp_apply_one_call_one_sync_one_save(self):
        from test_engineering_ext import _ExtMgr, _Runtime, TiaEngineeringExtService
        from src.mcp.tools import SuperPLCMCPTools
        from src.tia_api import TiaApiFacade
        manager = _ExtMgr(self.v)
        manager._engineering_ext = TiaEngineeringExtService(manager)
        self.v._mapping_preflight = Mock(return_value=dict(path=self.paths[0],classification="changed",ok=True))
        self.v._sync_workspace_mapping = Mock(return_value=(True,{}, "mock"))
        self.v._save_project = Mock(return_value=dict(ok=True))
        self.v._pull_preflight = Mock(return_value=dict(path=self.paths[0],classification="equal",ok=True))
        manager.connected, manager.plc_software = True, object()
        manager.online_status = Mock(return_value={"online_state": "Offline"})
        manager.dispatch_api = Mock(wraps=TiaApiFacade(manager).dispatch_api)
        tools = SuperPLCMCPTools(_Runtime(manager))
        args = dict(workspace_name="W", local_path=str(self.local), relative_paths=self.paths, dry_run=False)
        result = tools.call("superplc_change_transaction", args)
        manager.online_status.assert_called_once()
        manager.dispatch_api.assert_called_once_with("ext_change_transaction", args)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["data"]["result"]["changed"],1)
        # A scoped plan and a fresh check under exclusive access, no external dry run.
        self.assertEqual(self.v._mapping_preflight.call_count,2)
        self.v._sync_workspace_mapping.assert_called_once()
        self.v._save_project.assert_called_once()
        self.v._pull_preflight.assert_called_once()
        self.assertEqual(manager.compiled,1)

    def test_fieldlink_reviewed_sync_receipt(self):
        """Legacy clients echo required_confirmation and verify the full result."""
        from test_engineering_ext import _ExtMgr, _Runtime, TiaEngineeringExtService
        from src.services.mcp_services import MCPServices
        from src.tia_api import TiaApiFacade
        manager = _ExtMgr(self.v)
        manager.connected, manager.plc_software = True, object()
        manager.online_status = Mock(return_value={"online_state": "Offline"})
        manager._engineering_ext = TiaEngineeringExtService(manager)
        manager.dispatch_api = TiaApiFacade(manager).dispatch_api
        tools = MCPServices(_Runtime(manager))
        self.v._mapping_preflight = Mock(return_value=dict(path=self.paths[0], classification="changed", ok=True))
        self.v._sync_workspace_mapping = Mock(return_value=(True, {}, "mock"))
        self.v._save_project = Mock(return_value=dict(ok=True))
        self.v._pull_preflight = Mock(return_value=dict(path=self.paths[0], classification="equal", ok=True))
        name = "superplc_change_transaction"
        request = dict(workspace_name="W", local_path=str(self.local), relative_paths=self.paths,
                       dry_run=True, compile=True, backup=True, use_transaction=True, force=False, auto_detect=False)
        reply = tools.call_tool(name, request)
        self.assertEqual(reply["data"]["tool"], name)
        plan = reply["data"]["result"]
        self.assertEqual(plan["status"], "dry_run_ok")
        self.assertEqual(plan["required_confirmation"], "APPLY_CHANGE_TRANSACTION")
        self.assertEqual(plan["plan_items"][0]["path"], self.paths[0])
        self.assertEqual(plan["plan_items"][0]["status"], "would_push")
        self.v._sync_workspace_mapping.assert_not_called()
        request.update(dry_run=False, confirmation=plan["required_confirmation"])
        result = tools.call_tool(name, request)["data"]["result"]
        self.assertEqual((result["status"], result["relative_paths"]), ("applied", self.paths))
        self.assertTrue(result["post_compare"]["verified"])
        self.assertEqual(result["post_compare"]["checked"], 1)
        self.assertEqual(result["post_compare"]["not_equal"], [])
        self.assertEqual(result["compile"]["error_count"], 0)
        self.assertTrue(result["save"]["ok"])
        self.v._sync_workspace_mapping.assert_called_once()
        self.v._save_project.assert_called_once()

    def test_legacy_compile_only_saves_once(self):
        self.v.manager.compile_plc = Mock(return_value=dict(state="Success",error_count=0))
        self.v._save_project = Mock(return_value={"ok":True})
        self.assertEqual(self.v._finish_push(True)[0], "pushed")
        self.v.manager.compile_plc.assert_called_once_with(save_project=False)
        self.v._save_project.assert_called_once()
        self.v.manager.compile_plc.return_value = dict(state="Error",error_count=1)
        self.assertEqual(self.v._finish_push(True)[0], "pushed_compile_failed")
        self.v._save_project.assert_called_once()

    def test_changed_root(self):
        self.ws.RootPath = str(self.local.parent)
        with self.assertRaises(ValueError):
            self.v.push_workspace_all("W",str(self.local),relative_paths=self.paths)

    def test_changed_mapping(self):
        self.assertEqual(self.select()[2],"indexed_find")
        self.item.RelativeWorkspacePath=r"\PLC\Different\Move.scl"
        self.assertEqual(self.select(),([],2,"enumerated"))

    def test_disposed_stops(self):
        self.items.Find=Mock(side_effect=RuntimeError("TIA.OBJECT_DISPOSED"))
        with self.assertRaises(RuntimeError): self.select()

    def test_legacy_and_mixed(self):
        self.items.Find=None
        self.assertEqual(self.select(),([self.item],1,"enumerated"))
        self.paths.append(r"\PLC\Other.scl")
        self.assertEqual(self.select(),(self.items,0,"enumerated"))

    def test_adjacent_paths(self):
        self.items=Collection([NS(DirectoryPath="PLC",FileNameWithoutExtension="Other",FileFormat="SCL"),
                               NS(DirectoryPath="PLC",FileNameWithoutExtension="Move",FileFormat="SCL")])
        self.assertEqual(self.select(),([self.items[1]],1,"enumerated"))

    def test_alias_root(self):
        self.item.RelativeWorkspacePath=r"\PLC_TEST\Move.scl"
        self.assertEqual(self.select(),([self.item],1,"enumerated"))
