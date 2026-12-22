import time
import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock, PropertyMock
from src.tia_code_transform_service import TiaCodeTransformService
from src.tia_api import TiaApiFacade
from src.mcp_session_guard import SharedSession


class CompileTests(unittest.TestCase):
    def setUp(self):
        self.plc = NS(project=Mock(), shared_broker=True, online_status=Mock(
            return_value={"online_state":"Offline", "plc_name":"P"}))
        self.service = TiaCodeTransformService(self.plc)
        self.compiler = Mock()
        self.clean = NS(ErrorCount=0, WarningCount=0, State="Success", Messages=[])
        self.compiler.Compile.return_value = self.clean

    def invoke(self, transaction=True):
        return self.service._run_compiler(self.compiler, time.perf_counter(), 500, not transaction, transaction)

    def test_native_always_runs_even_when_clean(self):
        class Clean:
            ErrorCount = WarningCount = 0
            State = "Success"
            Messages = property(lambda self: (_ for _ in ()).throw(AssertionError()))
        self.compiler.Compile.return_value = Clean()
        for _ in range(2):
            result = self.invoke()
            self.assertTrue(result["clean_messages_skipped"])
            self.assertFalse(result["project_saved"])
            self.assertEqual(set(result["compiler_ms"]), {"resolve","native","diagnostics","save"})
        self.assertEqual(self.compiler.Compile.call_count, 2)
        self.plc.project.Save.assert_not_called()

    def test_default_api_preserves_messages_and_save(self):
        self.clean.Messages = [NS(State="Info",Description="ok")]
        result = self.invoke(False)
        self.assertTrue(result["project_saved"])
        self.assertEqual(result["messages"][0]["description"], "ok")
        self.plc.project.Save.assert_called_once()

    def test_transaction_preserves_diagnostics(self):
        self.clean.WarningCount = 1
        self.clean.Messages = [NS(State="Warning",Description="diagnostic")]
        self.assertEqual(self.invoke()["message_count"], 1)
        self.clean.ErrorCount = 1
        self.assertEqual(self.invoke()["status"], "failed")
        self.compiler.Compile.return_value = None
        with self.assertRaises(RuntimeError):
            self.invoke()

    def test_warmup_checks_key_and_offline_state(self):
        s = SharedSession.__new__(SharedSession)
        s.manager, s.instance, s.epoch = self.plc, "test", 13
        s.runtime_active, s.target = set(), dict(pid=30,project="project",plc="P")
        scope = dict(s.target,instance=s.instance,generation=s.epoch)
        self.assertIsNone(s._check_warmup(scope))
        for key in scope:
            self.assertFalse(s._check_warmup(dict(scope,**{key:None}))["ok"])
        s.runtime_active.add("s7")
        self.assertFalse(s._check_warmup(scope)["ok"])
        s.runtime_active.clear()
        self.plc.online_status.return_value["online_state"]="Online"
        self.assertFalse(s._check_warmup(scope)["ok"])

    def test_warmup_never_saves(self):
        self.plc.compile_plc = Mock(return_value={"status":"passed","error_count":0})
        result = TiaApiFacade(self.plc).api_compile(warmup_for={"pid":30})
        self.assertTrue(result["data"]["result"]["warmup"])
        self.plc.compile_plc.assert_called_once_with(max_messages=500,save_project=False,diagnostics_only=True)
