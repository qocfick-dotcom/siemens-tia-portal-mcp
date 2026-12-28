"""Offline transport regression tests. Only a loopback simulator is contacted."""

import json
import struct
import unittest
from datetime import datetime
from unittest.mock import Mock

import snap7
from snap7.type import S7SZL, SrvArea

from src.s7_runtime_service import S7RuntimeService, Snap7Transport


def mode_record(code):
    record = S7SZL()
    record.Header.LengthDR = 24
    record.Header.NDR = 1
    record.Data[:8] = struct.pack(">HHHBB", 20, 1, 0x4302, 0xFF, code)
    return record


class S7DiagnosticTests(unittest.TestCase):
    def setUp(self):
        self.transport = Snap7Transport()
        self.transport.client = Mock()
        self.client = self.transport.client

    def assert_unknown(self, diag):
        self.assertEqual(diag["operating_mode"], "UNKNOWN")
        self.assertEqual(diag["cpu_state"], "S7CpuStatusUnknown")
        self.assertEqual(diag["cpu_state_quality"], "Bad")
        self.assertTrue(diag["cpu_state_error"])

    def test_legacy_constant_run_is_never_called(self):
        self.client.get_cpu_state.return_value = "S7CpuStatusRun"
        for version in ("3.0.0", "unknown", "3.9.0rc1"):
            with self.subTest(version=version):
                self.transport.driver_version = version
                diag = self.transport.diagnostics()
                self.assert_unknown(diag)
                self.assertIsNone(diag["cpu_state_observed_at"])
                self.assertFalse(self.client.mock_calls)

    def test_detailed_mode_including_previous_state(self):
        for code, mode in ((0x48, "RUN"), (0x84, "STOP"), (0x45, "STARTUP"),
                           (7, "STARTUP"), (10, "HOLD"), (13, "DEFECT")):
            with self.subTest(code=code):
                self.client.read_szl.return_value = mode_record(code)
                diag = self.transport.diagnostics()
                self.client.read_szl.assert_called_with(0x0424, 0)
                self.assertEqual(diag["operating_mode"], mode)
                self.assertEqual(diag["cpu_state_quality"], "Good")
                self.assertEqual(diag["cpu_state_collapsed"], mode not in {"RUN", "STOP"})
                self.assertTrue(datetime.fromisoformat(diag["cpu_state_observed_at"]).tzinfo)

    def test_rejected_malformed_or_unknown_never_reuses_run(self):
        short = mode_record(8)
        short.Header.LengthDR = 8
        wrong_count = mode_record(8)
        wrong_count.Data[3] = 0
        self.client.read_szl.side_effect = [
            mode_record(8), short, wrong_count, mode_record(0), mode_record(0x8F),
            PermissionError("SZL denied"), TimeoutError("No response"),
        ]
        self.assertEqual(self.transport.diagnostics()["operating_mode"], "RUN")
        for _ in range(6):
            self.assert_unknown(self.transport.diagnostics())

    def test_local_server_and_read_only_database(self):
        server = snap7.Server()
        server.register_area(SrvArea.DB, 22, bytearray.fromhex("000A0000"), read_only=True)
        server.start_to("127.0.0.1", 0)
        self.addCleanup(server.stop)
        port = server.server_socket.getsockname()[1]
        runtime = S7RuntimeService()
        self.addCleanup(runtime.disconnect)
        status = runtime.connect("127.0.0.1", tcp_port=port)
        self.assertTrue(status["connected"])
        self.assertEqual(status["write_allowlist_entries"], 0)
        self.assertNotIn("diagnostics", runtime.status())
        diag = status["diagnostics"]
        self.assertEqual(diag["cpu_state"], "S7CpuStatusRun")
        self.assertTrue(diag["identity"]["serial_number"])
        self.assertTrue(diag["identity"]["firmware_version"])
        self.assertTrue(diag["identity"]["order_code"])
        self.assertIsNone(datetime.fromisoformat(diag["plc_datetime"]).tzinfo)
        json.dumps(diag)
        reads = runtime.read_many(["DB22.DBW0", "DB22.DBX1.1"])
        self.assertEqual(reads["request_chunks"], 1)
        self.assertEqual([item["value"] for item in reads["items"]], [10, True])
        for code, mode in ((4, "STOP"), (0, "UNKNOWN"), (8, "RUN")):
            server.set_cpu_status(code)  # Simulator only, no PLC command.
            diag = runtime.status(include_diagnostics=True)["diagnostics"]
            self.assertEqual(diag["operating_mode"], mode)
        self.assertFalse(runtime.disconnect()["connected"])
        self.assertNotIn("diagnostics", runtime.status(include_diagnostics=True))


if __name__ == "__main__":
    unittest.main()
