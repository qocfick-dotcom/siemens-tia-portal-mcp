"""Transaction accounting, immutable preflight, VCI compare reuse."""
import unittest
import tempfile
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock
from src.tia_engineering_ext import CONFIRM_CHANGE_TRANSACTION, TiaEngineeringExtService
from src.tia_vci_service import TiaVciService
from test_engineering_ext import _ExtMgr, _FakeVci


class WriteLatency(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.path=self.root/"PLC"/"A.scl"
        self.path.parent.mkdir()
        self.path.write_text('FUNCTION "A" : Void\nEND_FUNCTION\n',encoding='utf8')
        self.vci=_FakeVci()
        self.ext=TiaEngineeringExtService(_ExtMgr(self.vci))

    def execute(self):
        return self.ext.change_transaction("WS",str(self.root),[r"\PLC\A.scl"],dry_run=False,
                                           backup=True, confirmation=CONFIRM_CHANGE_TRANSACTION)

    def test_phase_accounting(self):
        result=self.execute()
        self.assertEqual(result["status"],"applied")
        for field in ("preflight","compare_plan","access","backup","push","dispose","compile","verify","save"):
            self.assertGreaterEqual(result["phase_ms"][field],0)

    def test_conflict_inside_plan(self):
        push=self.vci.push_workspace_all
        def drift(**kwargs):
            self.path.write_text('changed',encoding='utf8')
            return push(**kwargs)
        self.vci.push_workspace_all=drift
        self.assertEqual(self.execute()["status"],"preflight_failed")
        self.assertEqual(len(self.vci.push_calls),1)
        self.assertEqual(self.vci.saved,0)

    def mapped_object(self):
        service = TiaVciService(NS())
        mode = NS(WorkspaceToProject=object())
        service._load_vci_types = lambda: (True, dict(SynchronizationMode=mode), None)
        (self.path.parent / "A.xml").write_text("<A/>", encoding="utf8")
        changed = NS(CompareState="Unequal", IndividualObjectCompareDetails="WorkspaceFileChanged")
        mapping = NS(RelativeWorkspacePath=r"\PLC\A.xml", Synchronize=Mock(return_value=True),
                     GetStatus=Mock(return_value=changed))
        return service, mapping

    def test_v20_uses_get_status_before_and_after_only(self):
        service, mapping = self.mapped_object()
        check = service._mapping_preflight(mapping, self.root)
        self.assertNotIn("status_update_warning", check)
        self.assertTrue(check["would_push"])
        mapping.GetStatus.return_value = NS(CompareState="Equal", IndividualObjectCompareDetails="None")
        ok, detail, _ = service._sync_workspace_mapping(mapping, self.root, "push", current_check=(mapping, check))
        self.assertTrue(ok)
        self.assertEqual(detail["after_status"]["compare_state"], "Equal")
        self.assertEqual(mapping.GetStatus.call_count, 2)
        mapping.Synchronize.assert_called_once()

    def test_refresh_failure_still_rechecks_conflict(self):
        service, mapping = self.mapped_object()
        mapping.UpdateStatus = Mock(side_effect=RuntimeError("refresh failed"))
        check = service._mapping_preflight(mapping, self.root)
        self.assertEqual(check["status_update_warning"], "refresh failed")
        mapping.GetStatus.return_value = NS(CompareState="Unequal", IndividualObjectCompareDetails="ProjectObjectChanged")
        result = service._sync_workspace_mapping(mapping, self.root, "push", current_check=(mapping, check))
        self.assertFalse(result[0])
        self.assertEqual(mapping.GetStatus.call_count, 2)
        mapping.Synchronize.assert_not_called()

    def test_only_same_mapping_may_reuse_current_check(self):
        service=TiaVciService(NS())
        mode=NS(WorkspaceToProject=object())
        service._load_vci_types=lambda:(True,dict(SynchronizationMode=mode),None)
        ready=dict(ok=True,compare_state="Different",compare_details="WorkspaceFileChanged")
        unsafe=dict(ok=True,compare_state="Different",compare_details="ProjectObjectChanged")
        m=NS(Synchronize=Mock(return_value=True),GetStatus=Mock())
        service._refresh_compare_status=Mock(return_value=unsafe)
        check=dict(ok=True,compare=ready)
        denied=service._sync_workspace_mapping(m,self.root,"push",current_check=(object(),check))
        self.assertFalse(denied[0])
        m.Synchronize.assert_not_called()
        service._refresh_compare_status.reset_mock()
        service._refresh_compare_status.return_value=dict(ok=True,compare_state="Equal")
        result=service._sync_workspace_mapping(m,self.root,"push",current_check=(m,check))
        self.assertTrue(result[0])
        self.assertIn("synchronize_ms",result[1])
        self.assertIn("readback_ms",result[1])
        m.Synchronize.assert_called_once()
        service._refresh_compare_status.assert_called_once()
