"""Only synthetic providers and callbacks. Never opens a portal or a device connection."""
from types import SimpleNamespace as NS
import sys
import unittest
from unittest.mock import Mock, patch

from src import download_policy as policy
from src.tia_api import TiaApiFacade
from src.tia_online_service import TiaOnlineService


def prompt(name, values=None, field="CurrentSelection"):
    enum = {v: n for n, v in enumerate(values or ())}
    prop = Mock(CanRead=True, CanWrite=True,
                PropertyType=enum if field == "CurrentSelection" else NS(FullName="System.Boolean"))
    prop.SetValue.side_effect = lambda obj, value, index: setattr(obj, "value", value)
    prop.GetValue.side_effect = lambda obj, index: obj.value
    kind = NS(Name=name, Namespace="Siemens.Engineering.Download.Configurations",
              GetProperty=lambda key: prop if key == field else None)
    return NS(GetType=lambda: kind, prop=prop, value=None)


class DownloadMatrix(unittest.TestCase):
    def setUp(self):
        self.provider = Mock()
        self.gate = Mock(require_owner=Mock(return_value="test"))
        self.events = []
        self.service = TiaOnlineService(NS(project=NS(Name="offline"), plc_display_name="fixture"))
        self.service._download_plan = lambda *_: (self.provider, "test-only",
            dict(can_apply=True, blockers=[], online_state="Offline", target="test-only"))
        self.service._record_download_event = lambda stage, msg, data: self.events.append((stage, data))
        self.options = NS(Hardware=1, Software=2, SoftwareOnlyChanges=4)
        self.enterContext(patch.dict(sys.modules, {
            "System": NS(Enum=NS(GetNames=lambda obj: list(obj), Parse=lambda e, k: e[k])),
            "Siemens.Engineering.Download": NS(DownloadConfigurationDelegate=lambda f: f, DownloadOptions=self.options),
        }))
        self.enterContext(patch("src.device_guard._backend", return_value=self.gate))

    def execute(self, *configs, scope="software_changes", post=()):
        def run(target, before, after, options):
            for item in configs:
                before(item)
            for item in post:
                after(item)
            return NS(State="Success")
        self.provider.Download.side_effect = run
        return TiaApiFacade(self.service).api_download_apply(download_scope=scope, confirmation="DOWNLOAD_TO_PLC")

    def assert_blocked(self, result, word):
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["outcome"], "unknown")
        self.assertEqual(result["data"]["dispatch"], "dispatched")
        self.assertEqual(result["error"]["code"], "DOWNLOAD.CALLBACK_BLOCKED")
        self.assertFalse(result["error"]["retryable"])
        self.assertIn(word, result["error"]["message"])

    def test_real_software_changes_sequence_and_readback(self):
        blocks = prompt("ConsistentBlocksDownload", ["ConsistentDownload"])
        alarm = prompt("AlarmTextLibrariesDownload", ["ConsistentDownload","NoAction"])
        start = prompt("StartModules", ["StartModule","NoAction"])
        response = self.execute(blocks, alarm, post=[start])
        self.assertTrue(response["ok"], response)
        self.assertEqual(self.provider.Download.call_args.args[3], 4)
        self.provider.Download.assert_called_once()
        self.gate.require_owner.assert_called_once()
        self.gate.finish.assert_called_once()
        rows = response["data"]["result"]["callbacks"]
        self.assertEqual([r["chosen"] for r in rows], ["ConsistentDownload","ConsistentDownload","NoAction"])
        self.assertEqual([r["phase"] for r in rows], ["pre","pre","post"])
        for c in [blocks, alarm, start]:
            c.prop.SetValue.assert_called_once()
            c.prop.GetValue.assert_called_once()
        self.assertEqual(alarm.value, 0)

    def test_every_explicit_refusal_is_inert(self):
        for name, (field, choice, reason) in policy.CALLBACKS.items():
            if choice is not None:
                continue
            with self.subTest(name=name):
                item = prompt(name, ["Overwrite","AcceptAll","NoAction"], field)
                reply = self.execute(item)
                self.assert_blocked(reply, name)
                item.prop.SetValue.assert_not_called()
                self.assertIn(reason, reply["error"]["message"])

    def test_all_allowed_callbacks_are_scoped_and_verified(self):
        for name, (field, choice, _) in policy.CALLBACKS.items():
            if choice is None:
                continue
            for scope in sorted(policy.SCOPES):
                with self.subTest(name=name, scope=scope):
                    item = prompt(name, ["Other", choice], field)
                    is_post = name in {"StartModules","StartBackupModules","SwitchBackupToPrimary"}
                    result = self.execute(scope=scope, post=[item]) if is_post else self.execute(item,scope=scope)
                    permitted = {
                        "ConsistentBlocksDownload": {"software", "software_changes"},
                        "AlarmTextLibrariesDownload": policy.SCOPES - {"hardware"},
                        "AllBlocksDownload": {"software","hardware_and_software"},
                        "OverwriteSystemData": {"hardware","hardware_and_software","hardware_and_software_changes"},
                    }.get(name, policy.SCOPES)
                    if scope in permitted:
                        self.assertTrue(result["ok"], result)
                        self.assertEqual(result["data"]["result"]["callbacks"][0]["chosen"], choice)
                        item.prop.GetValue.assert_called_once()
                        item.prop.SetValue.assert_called_once()
                    else:
                        self.assert_blocked(result, name)
                        item.prop.SetValue.assert_not_called()

    def test_no_guesses_or_fallbacks(self):
        for defect in ["missing", "only-noaction", "readonly", "write", "read", "wrong", "foreign", "post"]:
            with self.subTest(case=defect):
                item = prompt("AlarmTextLibrariesDownload", ["ConsistentDownload","NoAction"])
                if defect == "missing":
                    item.GetType().GetProperty = lambda key: None
                elif defect == "only-noaction":
                    item.prop.PropertyType = {"NoAction": 1}
                elif defect == "readonly":
                    item.prop.CanWrite = False
                elif defect in ("write", "read"):
                    op = item.prop.SetValue if defect == "write" else item.prop.GetValue
                    op.side_effect = ValueError("private detail")
                elif defect == "wrong":
                    item.prop.GetValue.side_effect = lambda *_: 1
                elif defect == "foreign":
                    item.GetType().Namespace = "Foreign"
                reply = self.execute(post=[item]) if defect == "post" else self.execute(item)
                self.assert_blocked(reply, "AlarmTextLibrariesDownload")
                self.assertNotIn("private detail", reply["error"]["message"])
                self.assertEqual(item.prop.SetValue.call_count, int(defect in ("read","write","wrong")))
                self.assertIsNone(self.events[-1][1]["callbacks"][-1]["chosen"])

    def test_bool_and_post_errors_are_not_success(self):
        checked = prompt("CheckBeforeDownload", field="Checked")
        checked.prop.GetValue.side_effect = lambda *_: False
        self.assert_blocked(self.execute(checked), "readback mismatch")
        self.assert_blocked(self.execute(post=[prompt("StartModules", ["StartModule"])]), "NoAction")
        self.assert_blocked(self.execute(post=[prompt("UnknownPost")]), "UnknownPost")
        self.assert_blocked(self.execute(prompt("StartModules", ["NoAction"])), "phase")

    def test_older_options_preserve_requested_scope(self):
        del self.options.SoftwareOnlyChanges
        for scope in ("software_changes", "hardware_and_software_changes"):
            result = self.execute(scope=scope)
            self.assertEqual(result["data"]["dispatch"], "not_dispatched")
            self.assertIn("SoftwareOnlyChanges", result["error"]["message"])
        self.gate.require_owner.assert_not_called()
        self.provider.Download.assert_not_called()
        for scope, mask in (("hardware",1), ("software",2), ("hardware_and_software",3)):
            self.assertTrue(self.execute(scope=scope)["ok"])
            self.assertEqual(self.provider.Download.call_args.args[3],mask)
