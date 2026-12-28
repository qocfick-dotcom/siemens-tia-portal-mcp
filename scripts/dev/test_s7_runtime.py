import time
import unittest
from unittest.mock import patch

from src.device_guard import Blocked
from src.s7_runtime_service import S7RuntimeService


class FakeTransport:
    def __init__(self):
        self.up = False
        self.areas = {
            ("M", 0): bytearray(1024),
            ("I", 0): bytearray(1024),
            ("Q", 0): bytearray(1024),
            ("DB", 12): bytearray(1024),
        }
        self.read_calls = []
        self.write_calls = []

    def connect(self, address, rack, slot, tcp_port):
        self.up = True

    def disconnect(self):
        self.up = False

    def connected(self):
        return self.up

    def diagnostics(self):
        return {"pdu_length": "480"}

    def read(self, area, db_number, start, size):
        self.read_calls.append((area, db_number, start, size))
        return bytes(self.areas[(area, db_number)][start : start + size])

    def write(self, area, db_number, start, data):
        self.write_calls.append((area, db_number, start, bytes(data)))
        self.areas[(area, db_number)][start : start + len(data)] = data


class S7RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.fake = FakeTransport()
        self.service = S7RuntimeService(lambda: self.fake)
        self.service.catalog_build(
            [
                {"symbol": "DB_Auto.Step", "address": "DB12.DBW4", "data_type": "Int"},
                {"symbol": "DB_Auto.Run", "address": "DB12.DBX6.2"},
                {"symbol": "Debug.Enable", "address": "M100.0"},
            ]
        )

    def tearDown(self):
        self.service.close()

    def test_address_parsing_and_catalog(self):
        resolved = self.service.resolve("DB_Auto.Step")
        self.assertEqual((resolved.area, resolved.db_number, resolved.byte), ("DB", 12, 4))
        self.assertEqual(resolved.data_type, "INT")
        self.assertEqual(self.service.resolve("IW64").data_type, "WORD")
        self.assertEqual(self.service.resolve("Q12.3").data_type, "BOOL")

    def test_read_many_merges_contiguous_reads(self):
        self.fake.areas[("DB", 12)][4:6] = b"\x04\xd2"
        self.fake.areas[("DB", 12)][6] = 0b00000100
        self.service.connect("192.0.2.1")
        result = self.service.read_many(["DB_Auto.Step", "DB_Auto.Run"])
        self.assertEqual([item["value"] for item in result["items"]], [1234, True])
        self.assertEqual(result["request_chunks"], 1)
        self.assertEqual(self.fake.read_calls[-1], ("DB", 12, 4, 3))

    @patch("src.device_guard._backend")
    def test_write_preview_apply_and_replay_block(self, backend):
        self.service.connect(
            "192.0.2.1",
            write_allowlist=[
                {"symbol": "Debug.Enable", "address": "M100.0", "data_type": "Bool"}
            ],
        )
        preview = self.service.write_preview("Debug.Enable", True)
        owner = backend.return_value
        owner.require_owner.return_value = "memory-write"
        applied = self.service.write_apply(preview["token"], "WRITE_S7_VALUE")
        self.assertTrue(applied["verified"])
        self.assertEqual(applied["owner_event"], "memory-write")
        self.assertTrue(self.service.read("Debug.Enable")["value"])
        with self.assertRaisesRegex(Blocked, "already used"):
            self.service.write_apply(preview["token"], "WRITE_S7_VALUE")
        owner.require_owner.assert_called_once()
        owner.finish.assert_called_once_with("memory-write", "verified",
                                            {"tool": "superplc_s7_write_apply", "readback": True})
        self.assertEqual(len(self.fake.write_calls), 1)

    @patch("src.device_guard._backend")
    def test_write_denied_without_owner(self, backend):
        self.service.connect("192.0.2.1", write_allowlist=[{"address": "M100.0", "data_type": "Bool"}])
        preview = self.service.write_preview("Debug.Enable", True)
        owner = backend.return_value
        owner.require_owner.side_effect = PermissionError("owner denied")
        with self.assertRaisesRegex(Blocked, "owner denied"):
            self.service.write_apply(preview["token"], "WRITE_S7_VALUE")
        owner.finish.assert_not_called()
        self.assertEqual(self.fake.write_calls, [])
        self.assertFalse(self.service.read("Debug.Enable")["value"])

    @patch("src.device_guard._backend")
    def test_write_compare_and_set_rejects_changed_value(self, backend):
        self.service.connect(
            "192.0.2.1",
            write_allowlist=[
                {
                    "symbol": "DB_Auto.Step",
                    "address": "DB12.DBW4",
                    "data_type": "Int",
                    "min": 0,
                    "max": 3000,
                }
            ],
        )
        preview = self.service.write_preview("DB_Auto.Step", 20)
        self.fake.areas[("DB", 12)][4:6] = b"\x00\x05"
        with self.assertRaisesRegex(Blocked, "changed after preview"):
            self.service.write_apply(preview["token"], "WRITE_S7_VALUE")
        backend.assert_not_called()
        self.assertEqual(self.fake.write_calls, [])

    def test_input_and_output_write_are_blocked(self):
        self.service.connect(
            "192.0.2.1",
            write_allowlist=[
                {"address": "I0.0", "data_type": "Bool"},
                {"address": "Q0.0", "data_type": "Bool"},
            ],
        )
        with self.assertRaisesRegex(PermissionError, "input"):
            self.service.write_preview("I0.0", True)
        with self.assertRaisesRegex(PermissionError, "Output"):
            self.service.write_preview("Q0.0", True)

    def test_watch_emits_changes(self):
        self.service.connect("192.0.2.1")
        watched = self.service.watch(["Debug.Enable"], interval_ms=50)
        time.sleep(0.08)
        self.fake.areas[("M", 0)][100] = 1
        time.sleep(0.08)
        polled = self.service.poll(watched["watch_id"])
        self.assertGreaterEqual(polled["count"], 2)
        self.assertEqual(polled["events"][-1]["value"], True)
        self.assertTrue(self.service.unwatch(watched["watch_id"])["removed"])


if __name__ == "__main__":
    unittest.main()
