import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock
import test_bound_scope as scope
from test_engineering_ext import _ExtMgr,TiaEngineeringExtService
from src.mcp_session_guard import SharedSession

class Batch(unittest.TestCase):
    def setUp(self):
        scope.Scope.setUp(self)
        self.items.Contains=lambda x:x in self.items
        self.v._mapping_preflight=Mock(return_value=dict(path=self.paths[0],classification="changed",ok=True))
        self.v._sync_workspace_mapping=Mock(return_value=(True,{"synchronize_ms":103,"readback_ms":17},"test"))
        self.v._save_project=Mock(return_value=dict(ok=True))
        self.v._pull_preflight=Mock(return_value=dict(path=self.paths[0],classification="equal",ok=True))
        self.service=TiaEngineeringExtService(_ExtMgr(self.v))
    def submit(self,**args):
        return self.service.change_transaction("W",str(self.local),self.paths,dry_run=False,**args)
    def test_strict_apply(self):
        preview=self.service.change_transaction("W",str(self.local),self.paths,dry_run=True)
        result=self.submit(expected_digest=preview["digest"],require_all_changed=True)
        self.assertEqual(result["status"],"applied")
        self.assertTrue(result["mapping_reused"])
        self.assertEqual(result["phase_ms"]["synchronize"],103)
        self.assertEqual(result["phase_ms"]["readback"],17)
        self.assertEqual(self.v._mapping_preflight.call_count,3)
        self.v._sync_workspace_mapping.assert_called_once()
    def test_changed_inputs(self):
        result=self.submit(expected_digest="different")
        self.assertEqual(result["status"],"preflight_failed")
        self.v._sync_workspace_mapping.assert_not_called()
    def test_relinked_mapping_blocks_commit(self):
        self.items.Contains=lambda m:False
        result=self.submit()
        self.assertNotEqual(result["status"],"applied")
        self.v._sync_workspace_mapping.assert_not_called()
    def test_changed_generation_or_runtime(self):
        from src.mcp_session_guard import CLIENT
        session=SharedSession(NS(portal=None),NS(tools=NS(get_tool_spec=Mock())),self.local)
        session.handover.blocks=lambda *a:False
        session._changing=lambda *a:True
        session.target=dict(pid=37,project="P",plc="PLC")
        session.bound["tia"].add(CLIENT.get())
        args=dict(expected_target=dict(session.target,instance=session.instance,generation=0),
                  expected_digest="h",relative_paths=self.paths,dry_run=False)
        session.runtime_active.add("s7")
        self.assertFalse(session.call("superplc_change_transaction",args)["ok"])
        session.runtime_active.clear()
        session.epoch=2
        self.assertFalse(session.call("superplc_change_transaction",args)["ok"])
        self.assertFalse(session.journal.exists())
