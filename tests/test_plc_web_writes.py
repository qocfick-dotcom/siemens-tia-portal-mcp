"""Offline Siemens PlcProgram.Write contracts. No network or PLC software."""

import json
import time
import unittest
from datetime import datetime
from unittest.mock import MagicMock, patch

from src.plc_web_client import PlcWebClient
from src.plc_web_writes import WebWrites


def accepted():
    return {"state": "succeeded", "ok": True, "result": True}


class FakeClient:
    def __init__(self):
        self.requests = []
        self.writes = None
        self.reads = None
        self.types = []
        self.values = {}

    def write_batch(self, calls):
        self.requests.append(calls)
        if isinstance(self.writes, Exception):
            raise self.writes
        for method, params in calls:
            assert method == "PlcProgram.Write"
            self.values[params["var"]] = params["value"]
        return [accepted() for _ in calls] if self.writes is None else self.writes

    def batch(self, calls):
        self.requests.append(calls)
        if calls[0][0] == "PlcProgram.Browse":
            return [{"ok": True, "result": [{"datatype": t}]} for t in self.types]
        assert all(method == "PlcProgram.Read" for method, _ in calls)
        if isinstance(self.reads, Exception):
            raise self.reads
        if self.reads is not None:
            return self.reads
        return [{"ok": True, "result": self.values[p["var"]]} for _, p in calls]


class TestWebWrites(unittest.TestCase):
    def setUp(self):
        self.client = FakeClient()
        self.service = WebWrites(self.client)

    def test_global_bool_verified_with_no_preview(self):
        row = self.service.write('"Enable"', False)
        self.assertEqual(self.client.requests, [
            [("PlcProgram.Write", {"var": '"Enable"', "mode": "simple", "value": False})],
            [("PlcProgram.Read", {"var": '"Enable"', "mode": "simple"})]])
        self.assertTrue(row["ok"])
        self.assertTrue(row["accepted"])
        self.assertTrue(row["verified"])
        self.assertEqual(row["outcome"], "verified")
        self.assertIs(row["readback"], False)
        for field in ("started_at", "observed_at", "readback_at"):
            self.assertIsNotNone(datetime.fromisoformat(row[field]).tzinfo)

    def test_client_dispatch_reorders_jsonrpc_ids_and_skips_rejected(self):
        client = PlcWebClient("localhost", certificate_sha256="ab" * 32)
        client._http = MagicMock()  # No socket, including on test failures.
        client._token = "simulated"
        client._last_ok = time.monotonic()
        client._methods = {"PlcProgram.Write", "PlcProgram.Read"}
        replies = [
            [{"jsonrpc": "2.0", "id": 2, "error": {"code": 2, "message": "Denied"}},
             {"jsonrpc": "2.0", "id": 1, "result": True}],
            [{"jsonrpc": "2.0", "id": 1, "result": False}],
        ]
        response = client._http.getresponse.return_value.__enter__.return_value
        response.status = 200
        response.length = None
        response.read.side_effect = [json.dumps(rows).encode() for rows in replies]
        with patch("src.web_device_guard.check_command"):  # isolate JSON-RPC ordering
            result = WebWrites(client).db_write("DB", {"Go": False, "Setpoint": 3})
        self.assertEqual(result["outcome"], "partial")
        self.assertEqual([r["outcome"] for r in result["items"]], ["verified", "rejected"])
        calls = [json.loads(c.kwargs["body"]) for c in client._http.request.call_args_list]
        self.assertEqual([len(c) for c in calls], [2, 1])
        self.assertEqual(calls[1][0]["params"]["var"], '"DB".Go')

    def test_nested_optimized_db_and_decimal_64(self):
        members = {
            "[-1,2].Position": -123,
            "[1,2].Value": 2**32 - 1,
            "[1,2].Counter": str(2**64 - 1),
            "[1,2].Time": str(-(2**63)),
            "[1,2].Label": "参数测试",
            "[1,2].Name": "",
            "[1,2].Ready": True,
            "[1,2].Delay": {"basis": 10, "value": 12},
        }
        result = self.service.db_write("DB_A.Axis", members)
        self.assertTrue(result["complete"])
        self.assertEqual(result["var"], '"DB_A".Axis')
        self.assertEqual(result["count"], len(members))
        self.assertEqual(self.client.values, {'"DB_A".Axis' + k: v for k, v in members.items()})
        self.assertEqual(result["items"][2]["readback"], "18446744073709551615")

    def test_mixed_modes_and_raw_wstring(self):
        raw = [0, 6, 0, 5, 0, 72, 0, 101, 0, 108, 0, 108, 0, 111, 0, 0]
        result = self.service.write_many([
            {"target": '"DB A".X', "value": 123.25},
            {"target": "DB_B.S", "value": raw, "mode": "raw"}])
        self.assertTrue(result["complete"])
        self.assertEqual(self.client.requests[1][1], ("PlcProgram.Read", {"var": '"DB_B".S', "mode": "raw"}))
        self.assertEqual(result["items"][1]["readback"], raw)
        self.assertTrue(self.service.db_write("DB_B", {"S": raw}, mode="raw")["ok"])

    def test_invalid_item_blocks_entire_batch_before_network(self):
        for item in (
            {"target": "X", "value": True, "method": "any"},
            {"target": "Y", "value": [True], "mode": "raw"},
            {"target": "Y", "value": [256], "mode": "raw"},
            {"target": "Y", "value": [-1], "mode": "raw"},
            {"target": "Y", "value": [], "mode": "raw"},
            {"target": "Y", "value": [0, 1]},
            {"target": "Y", "value": 123, "mode": "something_else"},
            {"target": "Y", "value": None},
            {"target": "Y", "value": "X" * 255},
            {"target": "Y", "value": 2**32},
            {"target": "Y", "value": -(2**31) - 1},
            {"target": "Y", "value": float("nan")},
            {"target": "Y", "value": {"x": float("inf")}},
            {"target": "DB.X", "value": 1},
            {"target": " "},
        ):
            with self.subTest(item=item), self.assertRaises(ValueError):
                self.service.write_many([{"target": '"DB".X', "value": True}, item])
        with self.assertRaises(ValueError):
            self.service.db_write("DB", {})
        with self.assertRaises(ValueError):
            self.service.write_many([{"target": "Tag", "value": 1}, {"target": '"Tag"', "value": 2}])
        with self.assertRaises(ValueError):
            self.service.write_many([{"target": str(i), "value": 0} for i in range(501)])
        self.assertFalse(self.client.requests)

    def test_partial_receipts_not_replayed_only_accepted_read_back(self):
        self.client.writes = [accepted(),
                              {"ok": False, "state": "failed", "error": {"code": 2, "message": "Denied"}},
                              {"ok": False, "state": "unknown"}, {"ok": False, "state": "not_sent"}]
        result = self.service.db_write("DB", {"A": 1, "B": 2, "C": 3, "D": 4})
        self.assertEqual(result["outcome"], "unknown")
        self.assertFalse(result["ok"])
        self.assertEqual([row["outcome"] for row in result["items"]],
                         ["verified", "rejected", "unknown", "not_sent"])
        self.assertEqual([row["accepted"] for row in result["items"]], [True, False, None, False])
        self.assertEqual(result["items"][1]["error"]["code"], 2)
        self.assertEqual(len(self.client.requests), 2)
        self.assertEqual(self.client.requests[-1], [("PlcProgram.Read", {"var": '"DB".A', "mode": "simple"})])

    def test_ambiguous_receipts_never_verified_or_retried(self):
        for reply in (TimeoutError("lost"), [], [{"state": "succeeded", "ok": True, "result": 1}],
                      [{"state": "succeeded", "ok": True, "result": False}]):
            self.client.writes = reply
            self.client.requests.clear()
            row = self.service.write("Tag", True)
            self.assertEqual(row["outcome"], "unknown")
            self.assertFalse(row["retryable"])
            self.assertEqual(len(self.client.requests), 1)

    def test_readback_error_distinct_from_rejection(self):
        for response in (TimeoutError("lost"), [], [{"ok": True, "result": None}],
                         [{"ok": False, "error": {"code": 2, "message": "Denied"}}]):
            self.client.reads = response
            self.client.requests.clear()
            row = self.service.write("DB_A.W", 8)
            self.assertEqual(row["outcome"], "accepted_unverified")
            self.assertIs(row["accepted"], True)
            self.assertFalse(row["verified"])
            self.assertNotIn("readback", row)
            self.assertEqual(len(self.client.requests), 2)

    def test_changed_and_type_strict_comparison(self):
        self.client.reads = [{"ok": True, "result": v} for v in (0, True, {"a": 1}, "001", 27)]
        result = self.service.db_write("DB", {"A": False, "B": 1, "C": {"a": True}, "D": "1", "E": 27})
        self.assertEqual(result["outcome"], "partial")
        for item in result["items"][:-1]:
            self.assertEqual(item["outcome"], "changed")
            self.assertTrue(item["accepted"])
            self.assertFalse(item["retryable"])
            self.assertIn("readback", item)
            self.assertIn("Do not resend", item["warning"])

    def test_float_rounding_requires_positive_real_metadata(self):
        rounded = 0.10000000149011612
        self.client.reads = [{"ok": True, "result": rounded}] * 2
        self.client.types = ["real", "lreal"]
        result = self.service.db_write("DB", {"F": 0.1, "D": 0.1})
        self.assertEqual([r["outcome"] for r in result["items"]], ["verified", "changed"])
        self.assertEqual(result["items"][0]["comparison"], "REAL_binary32")
        self.assertEqual([calls[0][0] for calls in self.client.requests],
                         ["PlcProgram.Write", "PlcProgram.Read", "PlcProgram.Browse"])


if __name__ == "__main__":
    unittest.main()
