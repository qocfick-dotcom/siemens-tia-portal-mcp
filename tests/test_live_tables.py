"""Offline tests. No CLR or engineering software is loaded."""

import unittest
from types import SimpleNamespace as Obj
from unittest.mock import patch

from src.mcp.live_tables import db_snapshot_compare, watch_table_live
from src.s7_runtime_service import S7RuntimeService


class WatchEntry:
    def __init__(self, name, address):
        self.Name = name
        self.Address = address

    @property
    def ModifyValue(self):
        raise AssertionError("ModifyValue is outside this read")


class Session:
    def __init__(self):
        self.calls = []
        self.rows = []
        self.s7 = S7RuntimeService()
        tables = Obj(Find=lambda name: Obj(Entries=self.rows) if name == "Watch" else None)
        soft = Obj(WatchAndForceTableGroup=Obj(WatchTables=tables))
        self.block = Obj(Name="DB")
        self.manager = Obj(
            plc_software=soft,
            s7_resolve=lambda target: self.s7.resolve(target).to_dict(),
            _project_service=Obj(_find_block=lambda name: self.block if name == "DB" else None))
        self.values = {}

    def call(self, name, args):
        self.calls.append((name, args["targets"]))
        items = []
        for target in args["targets"]:
            value = self.values.get(target, False)
            ok = value is not None
            items.append(dict(value=value, ok=ok, good=ok, quality="Good" if ok else "Bad",
                              timestamp="2026-06-03T02:05:30Z"))
        return {"ok": True, "data": {"result": {"items": items}}}


class LiveTables(unittest.TestCase):
    def setUp(self):
        self.s = Session()
        self.addCleanup(self.s.s7.close)
        self.changed = "2025-01-01T00:00:00.0000001Z"
        self.values = ('<Value Path="A" Type="Bool">FALSE</Value>'
                       '<Value Path="S.Axis[1]" Type="Int">13</Value>'
                       '<Value Path="D" Type="DTL">DTL#1973-01-01-00:00:00</Value>')
        self.s.values = {'"DB".A': False, '"DB".S.Axis[1]': 27, '"DB".D': {"Year": 1973}}

        def export(block, path):
            self.assertIs(block, self.s.block)
            self.output = path
            path.write_text(
                '<Document><SW.Blocks.InterfaceSnapshot><AttributeList><Name>DB</Name>'
                f'<Snapshot><SnapshotValues xmlns="urn:v1">{self.values}</SnapshotValues></Snapshot>'
                '<SnapshotDate>2025-01-01T00:00:00.0000002Z</SnapshotDate>'
                f'<StructureModified>{self.changed}</StructureModified>'
                '</AttributeList></SW.Blocks.InterfaceSnapshot></Document>', encoding="utf-8")

        fake = patch("src.mcp.live_tables._export_snapshot", side_effect=export)
        fake.start()
        self.addCleanup(fake.stop)

    def test_web_watch_preserves_order_and_errors(self):
        self.s.rows = [WatchEntry("Skip", ""), WatchEntry('"DB".A', ""),
                       WatchEntry("", "%M0.2"), WatchEntry("P", "%I1.6"), WatchEntry("Last", "")]
        self.s.values["P"] = None
        result = watch_table_live(self.s, "Watch", "webapi", offset=1, limit=3)
        self.assertFalse(result["ok"])
        self.assertEqual(self.s.calls, [("superplc_webapi_read_many", ['"DB".A', "P"])])
        self.assertEqual(result["data"]["invalid_indexes"], [2, 3])
        self.assertTrue(result["data"]["truncated"])
        self.assertIs(result["data"]["items"][0]["value"], False)
        self.assertNotIn("value", result["data"]["items"][2])

    def test_s7_watch_maps_explicit_addresses_and_catalog_only(self):
        self.s.s7.catalog_build([{"symbol": "Load", "address": "MW32", "data_type": "int"}])
        self.s.rows = [WatchEntry('"Load"', "%MW32"), WatchEntry("Unmapped", "%DB1.DBX5.3"),
                       WatchEntry("Unmapped", ""), WatchEntry("Load", "%MW34"),
                       WatchEntry("", "%I0.8")]
        data = watch_table_live(self.s, "Watch", "s7")["data"]
        self.assertEqual(data["invalid_indexes"], [2, 3, 4])
        self.assertEqual(self.s.calls, [("superplc_s7_read_many", ["Load", "%DB1.DBX5.3"])])
        self.assertEqual(data["items"][0]["observed_at"], "2026-06-03T02:05:30Z")

    def test_missing_table_or_unavailable_protocol(self):
        with self.assertRaises(ValueError):
            watch_table_live(self.s, "Force", "s7")
        with self.assertRaises(ValueError):
            watch_table_live(self.s, "Watch", "opcua")
        self.assertFalse(self.s.calls)

    def test_snapshot_compare_and_cleanup(self):
        result = db_snapshot_compare(self.s, "DB")
        self.assertTrue(result["ok"])
        data = result["data"]
        self.assertFalse(self.output.exists())
        self.assertEqual(data["StructureModified"], self.changed)
        self.assertFalse(data["structure_changed"])
        self.assertEqual([r["comparison"] for r in data["items"]], ["same", "different", "unknown"])
        self.assertEqual(self.s.calls, [("superplc_webapi_read_many", list(self.s.values))])

    def test_snapshot_changed_since_capture(self):
        self.changed = "2025-01-01T00:00:00.0000003Z"
        data = db_snapshot_compare(self.s, "DB", offset=1, limit=1)["data"]
        self.assertTrue(data["structure_changed"])
        self.assertTrue(data["truncated"])
        self.assertEqual(data["items"][0]["comparison"], "unknown")
        self.assertEqual(self.s.calls[0][1], ['"DB".S.Axis[1]'])

    def test_select_members_in_order_and_invalid_samples(self):
        self.s.values['"DB".A'] = None
        result = db_snapshot_compare(self.s, "DB", ["S.Axis[1]", "Other", "A"])
        self.assertFalse(result["ok"])
        rows = result["data"]["items"]
        self.assertEqual(rows[1]["reason"], "no_saved_value")
        self.assertEqual(rows[2]["reason"], "live_value_unavailable")
        self.assertNotIn("value", rows[2])

    def test_empty_snapshot_never_means_matches(self):
        self.values = ""
        result = db_snapshot_compare(self.s, "DB")
        self.assertFalse(result["data"]["has_snapshot"])
        self.assertFalse(self.s.calls)
        self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main()
