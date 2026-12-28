"""Offline contracts based on SIMATIC Web server API request and reply examples."""

import unittest
from datetime import datetime

from src.plc_web_reads import WebReads
from src.plc_web_client import PlcWebError, READ_METHODS


class FakePLC:
    def __init__(self):
        self.calls = []
        self.responses = {}
        self.metadata = {}
        self.tags = {}

    def status(self):
        return {"methods": list(self.responses)}

    def call(self, method, params):
        assert method in READ_METHODS
        self.calls.append((method, params))
        if method == "PlcProgram.Browse":
            return self.metadata[params.get("var", "")]
        if method in ("PlcProgram.Read", "Technology.Read"):
            return self.tags.get(params["var"], False)
        return self.responses[method]

    def batch(self, calls):
        rows = []
        for method, params in calls:
            result = self.call(method, params)
            if result == "DENIED":
                rows.append({"ok": False, "error": {"code": 2, "message": "Permission denied"}})
            else:
                rows.append({"ok": True, "result": result})
        return rows


class TestReads(unittest.TestCase):
    def setUp(self):
        self.plc = FakePLC()
        self.read = WebReads(self.plc)

    def test_browse_root_page_and_metadata(self):
        self.plc.metadata[""] = [{"name": n, "block_number": i} for i, n in enumerate("ABC")]
        result = self.read.browse(types=["data_blocks"], limit=1, offset=1)
        self.assertEqual(result["items"][0]["name"], "B")
        self.assertTrue(result["truncated"])
        self.assertEqual(self.plc.calls[0][1], {"mode": "children", "type": ["data_blocks"]})
        self.plc.metadata['"DB".Temp'] = [{"name": "Temp", "datatype": "real"}]
        self.read.browse("DB.Temp", mode="var")
        self.assertEqual(self.plc.calls[1][1], {"var": '"DB".Temp', "mode": "var"})
        with self.assertRaises(ValueError):
            self.read.browse(mode="var")
        with self.assertRaises(ValueError):
            self.read.browse(types=["write"])

    def test_quality_data_and_order(self):
        self.plc.tags = {'"Mix".N': 0, "A": "DENIED", "B": None, "C": {"0": None},
                         "D": float("nan"), "F": "", "G": "18446744073709551615"}
        targets = ["Mix.N", "A", "B", "C", "D", "F", "G", "Mix.N"]
        data = self.read.read_many(targets)
        self.assertFalse(data["complete"])
        self.assertEqual([r["target"] for r in data["items"]], targets)
        self.assertEqual([data["items"][i]["value"] for i in (0, 5, 6, 7)],
                         [0, "", "18446744073709551615", 0])
        for row in data["items"][1:5]:
            self.assertFalse(row["ok"])
            self.assertFalse(row["good"])
            self.assertNotIn("value", row)
            self.assertIsNotNone(datetime.fromisoformat(row["observed_at"]).tzinfo)
        self.assertEqual(data["items"][1]["error"]["code"], 2)

    def test_raw_bytes_and_invalid_batches(self):
        self.plc.tags = {"A": [0, 127, 255], "B": [256], "C": [False]}
        data = self.read.read_many(["A", "B", "C"], mode="raw")
        self.assertEqual([r["good"] for r in data["items"]], [True, False, False])
        for targets in ([], [""], ["A"] * 501, ["abc\n"], ["A" * 1025]):
            with self.assertRaises(ValueError):
                self.read.read_many(targets)
        self.plc.batch = lambda calls: []
        with self.assertRaises(ValueError):
            self.read.read_many(["A"])

    def test_unavailable_branch_does_not_hide_valid_values(self):
        self.plc.metadata['"D"'] = [{"name": "S", "has_children": True}, {"name": "N", "datatype": "int"}]
        self.plc.tags['"D".N'] = 11
        original = self.plc.call
        def call(method, params):
            if params.get("var") == '"D".S':
                raise PlcWebError(code, "Unavailable")
            return original(method, params)
        self.plc.call = call
        code = 200
        data = self.read.db_live("D")
        self.assertFalse(data["complete"])
        self.assertEqual(data["issues"][0]["target"], '"D".S')
        self.assertEqual(data["items"][0]["value"], 11)
        code = 2
        with self.assertRaises(PlcWebError):
            self.read.db_live("D")

    def test_selected_members_never_walk(self):
        r = self.read.db_live('"DB_A".Axis', ["[2].Pos", "[2].Ready"])
        self.assertTrue(r["complete"])
        self.assertEqual([p["var"] for _, p in self.plc.calls],
                         ['"DB_A".Axis[2].Pos', '"DB_A".Axis[2].Ready'])
        for members in ([], ["A", "B"]):
            with self.assertRaises(ValueError):
                self.read.db_live("DB", members, limit=1)
        self.assertEqual(len(self.plc.calls), 2)

    def test_optimized_db_nested_members_and_array_bounds(self):
        self.plc.metadata = {
            '"工位"': [
                {"name": "Step", "datatype": "int"},
                {"name": "Matrix", "datatype": "real",
                 "array_dimensions": [{"start_index": -1, "count": 2}, {"start_index": 3, "count": 2}]},
                {"name": "Axis", "datatype": "struct", "has_children": True,
                 "array_dimensions": [{"start_index": 2, "count": 2}]},
            ],
            '"工位".Axis[2]': [{"name": "Ready", "datatype": "bool"}],
            '"工位".Axis[3]': [{"name": "Ready", "datatype": "bool"}],
        }
        data = self.read.db_live("工位")
        self.assertTrue(data["complete"])
        self.assertFalse(data["truncated"])
        self.assertEqual(data["browse_requests"], 3)
        self.assertEqual([r["target"] for r in data["items"]], [
            '"工位".Step', '"工位".Matrix[-1,3]', '"工位".Matrix[-1,4]', '"工位".Matrix[0,3]',
            '"工位".Matrix[0,4]', '"工位".Axis[2].Ready', '"工位".Axis[3].Ready'])
        self.assertTrue(all("datatype" in r for r in data["items"]))
        self.assertIs(data["items"][-1]["value"], False)
        cut = self.read.db_live("工位", max_depth=1)
        self.assertTrue(cut["truncated"])
        self.assertEqual(cut["issues"][0]["reason"], "depth_limit")

    def test_db_expansion_is_bounded(self):
        self.plc.metadata['"DB".A'] = [{"name": "A", "datatype": "int",
                                        "array_dimensions": [{"start_index": 1, "count": 10**9}]}]
        r = self.read.db_live("DB.A", limit=2)
        self.assertTrue(r["truncated"])
        self.assertFalse(r["complete"])
        self.assertEqual([v["target"] for v in r["items"]], ['"DB".A[1]', '"DB".A[2]'])
        self.assertEqual(self.plc.calls[0][1]["mode"], "var")
        self.plc.metadata['"DB".A'][0]["array_dimensions"][0]["count"] = 0
        with self.assertRaises(ValueError):
            self.read.db_live("DB.A")
        self.plc.metadata['"DB"'] = [{"name": "A", "datatype": "unsupported"}]
        data = self.read.db_live("DB")
        self.assertFalse(data["complete"])
        self.assertEqual(data["count"], 0)
        self.assertEqual(data["issues"][0]["reason"], "unsupported")

    def test_actual_cpu_modes_and_partial_capabilities(self):
        method = "Plc.ReadOperatingMode"
        for raw, state, good in (("run", "RUN", True), ("stop", "STOP", True),
                                 ("hold", "HOLD", True), ("startup", "STARTUP", True),
                                 ("remote_unknown", "REMOTE_UNKNOWN", False),
                                 ("online", "UNKNOWN", False), (None, "UNKNOWN", False)):
            self.plc.responses[method] = raw
            data = self.read.cpu_status()
            self.assertEqual(data["operating_mode"], state)
            self.assertIs(data["good"], good)
            self.assertEqual(self.plc.calls[-1][1], {})
        self.plc.responses = {method: "DENIED", "Plc.ReadSystemTime": {"timestamp": "T"},
                              "Plc.ReadModeSelectorState": {"mode_selector": "run"}}
        self.plc.calls.clear()
        data = self.read.cpu_status(details=True, redundancy_id=2)
        self.assertFalse(data["good"])
        self.assertEqual(data["operating_mode"], "UNKNOWN")
        self.assertEqual(data["errors"][method]["code"], 2)
        self.assertEqual(data["errors"]["Plc.ReadCpuType"]["code"], -32601)
        self.assertEqual(self.plc.calls, [(method, {"redundancy_id": 2}),
                                        ("Plc.ReadModeSelectorState", {"redundancy_id": 2}),
                                        ("Plc.ReadSystemTime", {})])

    def test_diagnostic_events_language_and_count(self):
        self.plc.responses = {
            "Project.ReadLanguages": {"languages": [{"language": "en-US"}, {"language": "zh-CN"}]},
            "DiagnosticBuffer.Browse": {"entries": [
                {"status": "incoming", "timestamp": "2025-01-25T15:14:10Z",
                 "short_text": "断线", "event": {"textlist_id": 2, "text_id": 3}}],
                "count_current": 30, "count_max": 3200, "language": "zh-CN"}
        }
        data = self.read.diagnostic_buffer(detailed=True)
        self.assertEqual(self.plc.calls[-1][1], {"language": "zh-CN", "count": 20,
                         "filters": {"mode": "include", "attributes": ["short_text", "long_text", "help_text"]}})
        self.assertEqual(data["entries"][0]["event"]["text_id"], 3)
        self.assertEqual(data["count_current"], 30)
        self.assertEqual(data["returned"], 1)
        self.plc.responses["DiagnosticBuffer.Browse"] = {"count_current": 35}
        data = self.read.diagnostic_buffer(language="zh-CN", count=0)
        self.assertEqual(data["entries"], [])
        self.assertEqual(data["count_current"], 35)
        self.assertNotIn("warning", data)
        self.plc.responses["DiagnosticBuffer.Browse"] = {"count_current": 1, "language": "invalid",
                                                        "entries": [{"short_text": "#123, 100"}]}
        self.assertIn("warning", self.read.diagnostic_buffer())
        self.plc.responses["DiagnosticBuffer.Browse"] = {}
        with self.assertRaises(ValueError):
            self.read.diagnostic_buffer()

    def test_alarm_and_syslog_contract(self):
        self.plc.responses = {"Alarms.Browse": {"count_current": 9, "entries": [{"id": "12"}]},
                              "Syslog.Browse": {"count_total": 12, "count_lost": 1, "entries": []}}
        self.read.alarms(alarm_id="12", language="zh-CN")
        self.assertEqual(self.plc.calls[-1], ("Alarms.Browse", {"alarm_id": "12", "language": "zh-CN"}))
        self.read.alarms()
        self.assertEqual(self.plc.calls[-1][1], {"count": 20, "language": "en-US"})
        self.read.syslog(first=3, count=0, redundancy_id=1)
        self.assertEqual(self.plc.calls[-1][1], {"first": 3, "count": 0, "redundancy_id": 1})
        with self.assertRaises(ValueError):
            self.read.syslog(count=21)

    def test_extra_methods_and_fixed_allowlist(self):
        self.plc.responses = dict.fromkeys(READ_METHODS, {"data": []})
        for section in ("performance", "identity", "time", "project", "communication", "safety", "redundancy"):
            self.assertTrue(self.read.cpu_info(section)["complete"])
        self.read.modules()
        self.assertEqual(self.plc.calls[-1][1], {"mode": "children"})
        self.read.modules("identification", 49)
        self.assertEqual(self.plc.calls[-1][1], {"hwid": 49, "number": 0, "type": "actual"})
        self.read.modules("status", 123, language="zh-CN")
        self.assertEqual(self.plc.calls[-1][1], {"hwid": 123, "language": "zh-CN"})
        for view in ("safety", "parameters", "leds"):
            self.read.modules(view, 49)
        self.read.technology()
        self.read.technology(["Axis.StatusWord"])
        self.assertEqual(self.plc.calls[-1], ("Technology.Read", {"var": '"Axis".StatusWord', "mode": "simple"}))
        for view in ("flash", "Modules.FlashLeds"):
            with self.assertRaises(ValueError):
                self.read.modules(view, 49)
        with self.assertRaises(ValueError):
            self.read.cpu_info("Plc.RequestChangeOperatingMode")


if __name__ == "__main__":
    unittest.main()
