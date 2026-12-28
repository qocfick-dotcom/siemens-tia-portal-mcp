from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.mcp.schemas import DEFAULT_TOOL_SPECS
from src.mcp.tools import SuperPLCMCPTools
from src.mcp.errors import classify_error
from src.tia_manager import TiaManager
from src.tia_vci_service import TiaVciService
from src.tia_vci_connect_blocks import vci_paths_equivalent, workspace_plc_prefix
from src.tia_online_service import TiaOnlineService


class _Runtime:
    def __init__(self, manager):
        self.manager = manager

    def get_manager(self):
        return self.manager


class _OnlineManager:
    def __init__(self, state: str):
        self.state = state

    def online_status(self):
        return {"online_state": self.state}


class _DispatchManager:
    def __init__(self):
        self.calls = []

    def dispatch_api(self, action, payload):
        self.calls.append((action, payload))
        return {"ok": True, "action": action, "payload": payload}


class _RouteTools(SuperPLCMCPTools):
    def _ensure_connection_boundary(self, name, arguments):
        return None

    def _ensure_connected(self, name):
        return None

    def _require_vci_local_path(self, name, arguments):
        return None

    def _ensure_offline_for_mutation(self, name, arguments):
        return None


class DownloadUserManagementTests(unittest.TestCase):
    KEEP = "KeepOnlineUserManagementData"
    UPDATE = "UpdateUserManagementDataButKeepOnlinePassword"
    RESET = "DownloadAllUserManagementDataResetToProject"

    def setUp(self):
        manager = SimpleNamespace(plc_display_name="PLC", project=SimpleNamespace(Name="OfflineTest"))
        # These cases isolate Siemens callback policies after an owner decision.
        approval = patch("src.device_guard._backend", return_value=Mock(require_owner=Mock(return_value="lab")))
        approval.start()
        self.addCleanup(approval.stop)
        self.service = TiaOnlineService(manager)
        self.provider = Mock()
        self.service._download_provider = lambda: self.provider
        self.service._select_configuration = lambda *a, **kw: "test target"
        self.service._configuration_snapshot = lambda config: {}
        self.service.status = Mock(return_value={"online_state": "Offline"})
        self.events = []
        self.service._record_download_event = lambda stage, msg, data: self.events.append((stage, data))
        self.options = {self.RESET: 2, self.UPDATE: 1, self.KEEP: 0}
        self.prop = Mock(PropertyType=self.options)
        self.prop.GetValue.return_value = 0
        self.config_type = Mock(Name="UserManagementDownload")
        self.config_type.GetProperty.return_value = self.prop
        self.config = SimpleNamespace(GetType=lambda: self.config_type)

        def download(target, pre, post, flags):
            pre(self.config)
            return SimpleNamespace(State="Success")

        self.provider.Download.side_effect = download
        # Use the real download_apply path without starting the CLR or connecting to TIA.
        modules = patch.dict(sys.modules, {
            "System": SimpleNamespace(Enum=SimpleNamespace(
                GetNames=lambda enum: list(enum), Parse=lambda enum, name: enum[name],
            )),
            "Siemens.Engineering.Download": SimpleNamespace(
                DownloadConfigurationDelegate=lambda fn: fn,
                DownloadOptions=SimpleNamespace(Hardware=1, Software=2, SoftwareOnlyChanges=4),
            ),
        })
        modules.start()
        self.addCleanup(modules.stop)

    def apply(self):
        return self.service.download_apply(
            download_scope="hardware_and_software_changes", confirmation="DOWNLOAD_TO_PLC"
        )

    def assert_blocked(self):
        with self.assertRaisesRegex(RuntimeError, self.KEEP):
            self.apply()
        self.assertEqual(self.events[-1][0], "exception")
        callback = self.events[-1][1]["callbacks"][-1]
        self.assertFalse(callback["handled"])
        self.assertIsNone(callback["chosen"])

    def test_preview_describes_policy_without_downloading(self):
        preview = self.service.download_preview()
        self.assertIs(preview["can_apply"], True)
        self.assertEqual(preview["blockers"], [])
        policy = preview["user_management_policy"]
        self.assertEqual(policy, {"when_requested": self.KEEP, "on_failure": "abort"})
        self.provider.Download.assert_not_called()

    def api_apply(self, scope="software_changes"):
        from src.tia_api import TiaApiFacade
        return TiaApiFacade(self.service).api_download_apply(
            download_scope=scope, confirmation="DOWNLOAD_TO_PLC")

    def test_actual_state_checked_at_preview_and_again_before_dispatch(self):
        for state in ("Online", "Connecting", "NotReachable", "", None):
            with self.subTest(state=state):
                self.service.status.return_value = {"online_state": state}
                preview = self.service.download_preview()
                self.assertIs(preview["can_apply"], False)
                self.assertEqual(preview["blockers"], ["PRECONDITION.PLC_NOT_OFFLINE"])
                reply = self.api_apply()
                self.assertFalse(reply["ok"])
                self.assertEqual(reply["status"], "blocked")
                self.assertEqual(reply["data"]["dispatch"], "not_dispatched")
                self.assertEqual(reply["error"]["code"], preview["blockers"][0])
                self.assertEqual(reply["error"]["outcome"], "no_side_effect")
                self.assertNotIn("result", reply["data"])
        self.service.status.side_effect = [{"online_state": "Offline"}, {"online_state": "Online"}]
        self.assertTrue(self.service.download_preview()["can_apply"])
        self.assertEqual(self.api_apply()["status"], "blocked")
        self.provider.Download.assert_not_called()
        self.assertEqual(self.events, [])

    def test_missing_or_unverified_preflight_never_dispatches(self):
        for changes in ({}, {"can_apply": 1}, {"can_apply": True, "blockers": ["stop"]}):
            plan = {"online_state": "Offline", "blockers": [], **changes}
            with patch.object(self.service, "_download_plan", return_value=(self.provider, "test target", plan)):
                self.assertEqual(self.api_apply()["data"]["dispatch"], "not_dispatched")
        self.service.status.side_effect = RuntimeError("Online status timed out")
        reply = self.api_apply()
        self.assertEqual(reply["error"]["code"], "DOWNLOAD.PREFLIGHT_FAILED")
        self.assertEqual(reply["error"]["outcome"], "no_side_effect")
        self.assertIn("timed out", reply["error"]["message"])
        self.provider.Download.assert_not_called()

    def test_native_rejection_after_dispatch_retains_diagnostics_and_review(self):
        for text, code in (("The operation is not permitted in online mode.", "DOWNLOAD.PROVIDER_ONLINE"),
                           ("busy", "DOWNLOAD.UNVERIFIED"), ("must be offline", "DOWNLOAD.UNVERIFIED")):
            self.provider.Download.side_effect = RuntimeError(text)
            reply = self.api_apply()
            self.assertEqual(reply["data"]["dispatch"], "dispatched")
            self.assertEqual(reply["error"]["code"], code)
            self.assertEqual(reply["error"]["outcome"], "unknown")
            self.assertEqual(reply["error"]["message"], text)
            self.assertFalse(reply["error"]["retryable"])
        self.assertEqual(self.provider.Download.call_count, 3)

    def test_consistent_download_verifies_choice_without_expanding_selected_scope(self):
        self.config_type.Name = "ConsistentBlocksDownload"
        self.prop.PropertyType = {"ConsistentDownload": 0}
        for scope, flags in (("software_changes", 4), ("software", 2)):
            reply = self.api_apply(scope)
            self.assertTrue(reply["ok"])
            self.assertEqual(reply["data"]["dispatch"], "dispatched")
            result = reply["data"]["result"]
            self.assertEqual(result["scope"], scope)
            self.assertEqual(result["callbacks"][0]["chosen"], "ConsistentDownload")
            self.assertEqual(self.provider.Download.call_args.args[3], flags)
            self.prop.SetValue.assert_called_with(self.config, 0, None)
            self.prop.GetValue.assert_called_with(self.config, None)

    def test_consistent_download_rejects_wrong_scope_unknown_prompt_or_unverified_choice(self):
        self.config_type.Name = "ConsistentBlocksDownload"
        self.prop.PropertyType = {"ConsistentDownload": 0}
        for scope in ("hardware", "hardware_and_software", "hardware_and_software_changes"):
            self.assertEqual(self.api_apply(scope)["error"]["code"], "DOWNLOAD.CALLBACK_BLOCKED")
        self.config_type.Name = "OtherBlockDownload"
        self.assertEqual(self.api_apply()["error"]["code"], "DOWNLOAD.CALLBACK_BLOCKED")
        self.config_type.Name = "ConsistentBlocksDownload"
        self.prop.PropertyType = {"Overwrite": 1}
        self.assertEqual(self.api_apply()["error"]["code"], "DOWNLOAD.CALLBACK_BLOCKED")
        self.prop.SetValue.assert_not_called()
        self.prop.PropertyType = {"ConsistentDownload": 0, "Overwrite": 1}
        self.prop.GetValue.return_value = 1
        reply = self.api_apply()
        self.assertEqual(reply["error"]["outcome"], "unknown")
        self.assertEqual(reply["error"]["code"], "DOWNLOAD.CALLBACK_BLOCKED")
        self.assertIn("readback mismatch", reply["error"]["message"])
        self.prop.SetValue.assert_called_once_with(self.config, 0, None)

    def test_keep_zero_valued_selection_and_verify_it(self):
        callback = self.apply()["callbacks"][0]
        self.prop.SetValue.assert_called_once_with(self.config, 0, None)
        self.prop.GetValue.assert_called_once_with(self.config, None)
        self.assertEqual(callback["chosen"], self.KEEP)
        self.assertTrue(callback["handled"])

    def test_no_fallback_when_only_update_reset_or_generic_choices_exist(self):
        del self.options[self.KEEP]
        self.options["Overwrite"] = 3
        self.assert_blocked()
        self.prop.SetValue.assert_not_called()

    def test_missing_property_aborts(self):
        self.config_type.GetProperty.return_value = None
        self.assert_blocked()
        self.prop.SetValue.assert_not_called()

    def test_rejected_keep_never_retries_with_another_choice(self):
        self.prop.SetValue.side_effect = ValueError("selection invalid for target")
        self.assert_blocked()
        self.prop.SetValue.assert_called_once_with(self.config, 0, None)

    def test_unverified_selection_aborts(self):
        self.prop.GetValue.return_value = 2
        self.assert_blocked()
        self.prop.SetValue.assert_called_once_with(self.config, 0, None)

    def test_unreadable_selection_aborts(self):
        self.prop.GetValue.side_effect = ValueError("readback unavailable")
        self.assert_blocked()

    def test_unknown_user_management_callback_cannot_use_generic_overwrite(self):
        self.config_type.Name = "UserManagementDownloadVNext"
        self.options["Overwrite"] = 3
        self.assert_blocked()
        self.prop.SetValue.assert_not_called()

    def test_delegate_wrapper_keeps_the_policy_error_visible(self):
        def wrapped(target, pre, post, flags):
            try:
                pre(self.config)
            except RuntimeError:
                raise RuntimeError("Error when executing delegate.") from None

        self.provider.Download.side_effect = wrapped
        self.prop.GetValue.return_value = 1
        self.assert_blocked()
        self.assertIn("readback mismatch", self.events[-1][1]["callbacks"][0]["policy_error"])

    def test_ignored_callback_error_cannot_start_modules_or_report_success(self):
        def ignored(target, pre, post, flags):
            with self.assertRaisesRegex(RuntimeError, self.KEEP):
                pre(self.config)
            self.config_type.Name = "StartModules"
            self.prop.PropertyType = {"StartModule": 1}
            with self.assertRaisesRegex(RuntimeError, self.KEEP):
                post(self.config)
            return SimpleNamespace(State="Success")

        self.provider.Download.side_effect = ignored
        del self.options[self.KEEP]
        self.assert_blocked()
        self.prop.SetValue.assert_not_called()

    def test_no_implicit_stop_or_start(self):
        def both(target, pre, post, flags):
            self.config_type.Name = "StopModules"
            self.prop.PropertyType = {"StopAll": 1, "NoAction": 0}
            pre(self.config)
            self.config_type.Name = "StartModules"
            self.prop.PropertyType = {"StartModule": 2, "NoAction": 0}
            post(self.config)
            return SimpleNamespace(State="Success")
        self.provider.Download.side_effect = both
        self.apply()
        self.assertEqual([v.args[1] for v in self.prop.SetValue.call_args_list], [0,0])
        self.prop.SetValue.reset_mock()
        for stop, start in ((True, True), (True, False), (False, True)):
            with self.assertRaisesRegex(RuntimeError, "separately"):
                self.service.download_apply(download_scope="software", confirmation="DOWNLOAD_TO_PLC",
                                            stop_before=stop, start_after=start)
        self.prop.SetValue.assert_not_called()
        self.provider.Download.assert_called_once()

    def test_unknown_callback_never_selects_generic_overwrite(self):
        self.config_type.Name = "UnknownPrompt"
        self.prop.PropertyType = {"Overwrite": 1, "NoAction": 0}
        with self.assertRaisesRegex(RuntimeError, "Unhandled"):
            self.apply()
        self.prop.SetValue.assert_not_called()

    def test_error_result_not_acknowledged(self):
        from src.tia_api import TiaApiFacade
        for state in ("Error", "Success", "", "Unexpected"):
            api = TiaApiFacade(SimpleNamespace(download_apply=lambda: dict(result_state=state)))
            result = api.api_download_apply()
            self.assertEqual(result["ok"], state=="Success")
            if not result["ok"]:
                self.assertEqual(result["error"]["outcome"], "unknown")

    def test_confirmation_still_required(self):
        with self.assertRaisesRegex(RuntimeError, "DOWNLOAD_TO_PLC"):
            self.service.download_apply(download_scope="hardware", confirmation="")
        self.provider.Download.assert_not_called()


class McpRegressionTests(unittest.TestCase):
    def test_watch_table_property_matches_tia_v17_to_v20(self):
        group = SimpleNamespace(
            WatchTables=[SimpleNamespace(Name="Status", IsConsistent=True)],
            ForceTables=[SimpleNamespace(Name="Force", IsConsistent=False)],
        )
        software = SimpleNamespace(WatchAndForceTableGroup=group)
        service = TiaOnlineService(SimpleNamespace(plc_software=software))
        self.assertEqual(service.watch_table_list(), {
            "watch_tables": [{"name": "Status", "consistent": True}],
            "force_tables": [{"name": "Force", "consistent": False}],
        })

    def test_failed_hmi_replacement_is_not_reported_side_effect_free(self):
        result = classify_error("TIA object disposed after replacement", tool_name="superplc_hmi_replace_screen")
        self.assertEqual(result.outcome, "unknown")

    def test_hmi_folder_tools_schema_and_route(self):
        specs = {spec.name: spec for spec in DEFAULT_TOOL_SPECS}
        self.assertIn("superplc_hmi_organize_folders", SuperPLCMCPTools.ACTIVE_TOOLS)
        self.assertTrue(specs["superplc_hmi_organize_folders"].input_schema["properties"]["dry_run"]["default"])
        self.assertIn("target_folder_path", specs["superplc_hmi_replace_screen"].input_schema["properties"])
        result = classify_error("TIA object disposed after folder creation", tool_name="superplc_hmi_organize_folders")
        self.assertEqual(result.outcome, "unknown")

    def test_online_guard_reads_state_without_initializing_configuration(self):
        class Provider:
            State = "Offline"

            @property
            def Configuration(self):
                raise AssertionError("State checks must not initialize communication configuration")

        service = TiaOnlineService(SimpleNamespace(plc_display_name="PLC"))
        service._online_provider = lambda: Provider()
        self.assertEqual(service.status()["online_state"], "Offline")

    def test_hmi_mutations_require_exact_offline_state(self):
        mutations = ["superplc_hmi_import_screen", "superplc_hmi_import_tag_table",
                     "superplc_hmi_compile", "superplc_hmi_save_project",
                     "superplc_hmi_import_connection", "superplc_hmi_replace_screen",
                     "superplc_hmi_organize_folders"]
        for name in mutations:
            for state in ["Online", "Connecting", "NotReachable", "", "Offline"]:
                with self.subTest(tool=name, state=state):
                    tools = SuperPLCMCPTools(_Runtime(_OnlineManager(state)))
                    blocked = tools._ensure_offline_for_mutation(name, {"dry_run": False})
                    self.assertEqual(blocked is None, state == "Offline")

    def test_connection_preview_does_not_require_offline(self):
        tools = SuperPLCMCPTools(_Runtime(_OnlineManager("Online")))
        self.assertIsNone(tools._ensure_offline_for_mutation("superplc_hmi_import_connection", {}))
        self.assertIsNone(tools._ensure_offline_for_mutation("superplc_hmi_replace_screen", {}))

    def test_vci_rooted_mapping_path_is_made_relative(self):
        service = TiaVciService(manager=None)
        root = Path(r"C:\Work\PLC\projects\DEMO03\.workspace")
        rooted = r"\C:\Work\PLC\projects\DEMO03\.workspace\PLC\Blocks\Main.xml"
        self.assertEqual(
            service._mapping_path_relative_to_root(root, rooted),
            r"\PLC\Blocks\Main.xml",
        )
        self.assertEqual(
            service._mapping_local_file(root, rooted),
            root / "PLC" / "Blocks" / "Main.xml",
        )

    def test_vci_relative_mapping_path_is_preserved(self):
        service = TiaVciService(manager=None)
        root = Path(r"C:\Work\PLC\projects\DEMO03\.workspace")
        self.assertEqual(
            service._mapping_path_relative_to_root(root, r"\PLC\Blocks\Main.xml"),
            r"\PLC\Blocks\Main.xml",
        )

    def test_vci_absolute_path_outside_root_is_rejected(self):
        service = TiaVciService(manager=None)
        root = Path(r"C:\Work\PLC\projects\DEMO03\.workspace")
        with self.assertRaisesRegex(ValueError, "outside workspace root"):
            service._mapping_path_relative_to_root(root, r"C:\Temp\Main.xml")

    def test_program_writes_require_exact_offline_state(self):
        online_tools = SuperPLCMCPTools(_Runtime(_OnlineManager("Online")))
        blocked = online_tools._ensure_offline_for_mutation(
            "superplc_write_scl_block", {"dry_run": False}
        )
        self.assertIsNotNone(blocked)
        self.assertFalse(blocked["ok"])

        offline_tools = SuperPLCMCPTools(_Runtime(_OnlineManager("Offline")))
        self.assertIsNone(
            offline_tools._ensure_offline_for_mutation(
                "superplc_write_scl_block", {"dry_run": False}
            )
        )
        self.assertIsNone(
            online_tools._ensure_offline_for_mutation(
                "superplc_write_scl_block", {"dry_run": True}
            )
        )

    def test_scl_route_keeps_compile_false(self):
        manager = _DispatchManager()
        tools = _RouteTools(_Runtime(manager))
        tools.call(
            "superplc_write_scl_block",
            {"block_name": "Main", "source_path": r"D:\Main.scl", "dry_run": True, "compile": False},
        )
        self.assertEqual(manager.calls[-1][0], "write_scl_block")
        self.assertFalse(manager.calls[-1][1]["compile"])

    def test_tag_route_forwards_create_options(self):
        manager = _DispatchManager()
        tools = _RouteTools(_Runtime(manager))
        tools.call(
            "superplc_sync_tag_table",
            {
                "tag_table_name": "DEMO03_IO",
                "xml_path": r"D:\DEMO03_IO.xml",
                "create_if_missing": True,
                "target_group_path": "PLC 变量",
            },
        )
        payload = manager.calls[-1][1]
        self.assertTrue(payload["create_if_missing"])
        self.assertEqual(payload["target_group_path"], "PLC 变量")
        self.assertTrue(payload["dry_run"])
        self.assertFalse(payload["compile"])

    def test_delete_plc_objects_route_defaults_to_dry_run(self):
        manager = _DispatchManager()
        tools = _RouteTools(_Runtime(manager))
        tools.call("superplc_delete_plc_objects", {"objects": [{"kind": "block", "name": "Old_DB"}]})
        action, payload = manager.calls[-1]
        self.assertEqual(action, "delete_plc_objects")
        self.assertTrue(payload["dry_run"])
        self.assertFalse(payload["compile"])
        self.assertEqual(payload["confirmation"], "")

    def test_schema_defaults_are_safe(self):
        specs = {spec.name: spec for spec in DEFAULT_TOOL_SPECS}
        for name in (
            "superplc_write_scl_block",
            "superplc_create_db",
            "superplc_sync_tag_table",
            "superplc_delete_plc_objects",
            "superplc_vci_push",
        ):
            properties = specs[name].input_schema["properties"]
            self.assertTrue(properties["dry_run"]["default"])
            self.assertFalse(properties["compile"]["default"])

    def test_legacy_scl_wrapper_forwards_only_file_path(self):
        class _Api:
            def __init__(self):
                self.args = None

            def api_write_scl_block(self, block_name, source_path, *, dry_run, compile_after):
                self.args = (block_name, source_path, dry_run, compile_after)
                return {"ok": True}

        manager = TiaManager.__new__(TiaManager)
        manager._api = _Api()
        result = manager.api_write_scl_block("Main", source_path=r"D:\Main.scl")
        self.assertTrue(result["ok"])
        self.assertEqual(manager._api.args, ("Main", r"D:\Main.scl", True, False))

    def test_vci_workspace_prefix_detects_named_plc_tree(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "PLC_OP140_OP150" / "程序块" / "07_RFID").mkdir(parents=True)
            (root / "PLC_OP140_OP150" / "程序块" / "07_RFID" / "RFID.scl").write_text("x", encoding="utf-8")
            self.assertEqual(workspace_plc_prefix(root), "PLC_OP140_OP150")
            (root / "PLC" / "程序块").mkdir(parents=True)
            self.assertEqual(workspace_plc_prefix(root), "PLC")

    def test_vci_paths_equivalent_across_plc_prefix_and_absolute(self):
        root = Path(r"C:\Work\PLC\projects\DEMO02\Vci")
        rel_named = r"\PLC_OP140_OP150\程序块\130_Handshake\07_RFID\RFID.scl"
        rel_std = r"\PLC\程序块\130_Handshake\07_RFID\RFID.scl"
        rooted = r"\C:\Work\PLC\projects\DEMO02\Vci\PLC_OP140_OP150\程序块\130_Handshake\07_RFID\RFID.scl"
        self.assertTrue(vci_paths_equivalent(rel_named, rel_std, root))
        self.assertTrue(vci_paths_equivalent(rel_named, rooted, root))
        self.assertFalse(
            vci_paths_equivalent(rel_named, r"\PLC_OP140_OP150\程序块\other.scl", root)
        )

    def test_push_filter_accepts_absolute_workspace_path(self):
        service = TiaVciService(manager=None)
        root = Path(r"C:\Work\PLC\projects\DEMO02\Vci")
        rooted = r"\C:\Work\PLC\projects\DEMO02\Vci\PLC_OP140_OP150\程序块\RFID.scl"
        keys = service._build_rel_filter(root, [rooted])
        self.assertIn(r"\plc_op140_op150\程序块\rfid.scl", keys)


if __name__ == "__main__":
    unittest.main()
