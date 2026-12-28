"""Classic S7 standard-layout types. The only transport used is local memory."""

import struct
import unittest
from unittest.mock import Mock

from src.s7_runtime_service import S7RuntimeService


class TestS7ReadTypes(unittest.TestCase):
    def setUp(self):
        self.transport = Mock()
        self.transport.diagnostics.return_value = {}
        self.transport.connected.return_value = True
        self.s7 = S7RuntimeService(transport_factory=lambda: self.transport)
        self.s7.connect("test-memory")
        self.addCleanup(self.s7.close)

    def check(self, dtype, raw, expected):
        self.transport.read.return_value = raw
        result = self.s7.read("DB1.DBB0", dtype)
        self.transport.read.assert_called_with("DB", 1, 0, len(raw))
        if expected is None:
            self.assertFalse(result["ok"], result)
            self.assertEqual(result["quality"], "Bad")
            self.assertNotIn("value", result)
        else:
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["quality"], "Good")
            self.assertEqual(result["value"], expected)

    def test_precise_integer_and_duration(self):
        for dtype in ("LINT", "LTIME"):
            self.check(dtype, bytes.fromhex("8000000000000000"), "-9223372036854775808")
        for dtype in ("LWORD", "ULINT"):
            self.check(dtype, b"\xff" * 8, "18446744073709551615")
        self.check("Time", struct.pack(">i", -100), -100)

    def test_wide_types_utf16_with_exact_header(self):
        self.check("WChar", "轴".encode("utf-16-be"), "轴")
        self.check("WString[4]", bytes.fromhex("000400020051004200000000"), "QB")
        self.check("WString[3]", struct.pack(">HH", 3, 2) + "工位3".encode("utf-16-be"), "工位")
        self.check("WString[1]", bytes.fromhex("00010000ffff"), "")
        self.check("WString[2]", bytes.fromhex("0001000100410000"), None)
        self.check("WString[2]", bytes.fromhex("0002000300410000"), None)
        self.check("WCHAR", bytes.fromhex("d800"), None)
        self.assertEqual(self.s7.resolve("DB1.DBB0", "WSTRING").size, 512)
        self.assertEqual(self.s7.resolve("DB1.DBB0", "WSTRING[16382]").size, 32768)
        for dtype in ("WSTRING[0]", "WSTRING[16383]", "WSTRING[2]foo"):
            with self.assertRaises(ValueError):
                self.s7.resolve("DB1.DBB0", dtype)

    def test_date_time_aliases_and_nanoseconds(self):
        self.check("DATE", bytes.fromhex("0000"), "1990-01-01")
        self.check("DATE", bytes.fromhex("ffff"), None)
        self.check("TIME_OF_DAY", struct.pack(">I", 86_399_999), "23:59:59.999")
        self.check("TOD", struct.pack(">I", 86_400_000), None)
        self.check("LTIME_OF_DAY", struct.pack(">Q", 123456789), "00:00:00.123456789")
        self.check("LTOD", struct.pack(">Q", 86_400_000_000_000), None)
        self.check("DATE_AND_TIME", bytes.fromhex("0810250812345677"), "2008-10-25T08:12:34.567")
        self.check("DT", bytes.fromhex("9001010000000002"), "1990-01-01T00:00:00.000")
        self.check("DT", bytes.fromhex("8912312359599997"), "2089-12-31T23:59:59.999")
        self.check("DT", bytes.fromhex("00010100000000f2"), None)
        self.check("DT", bytes.fromhex("2302291200000004"), None)
        self.check("DTL", struct.pack(">H6BI", 2024, 2, 29, 5, 0, 1, 2, 7),
                   "2024-02-29T00:01:02.000000007")
        self.check("DTL", struct.pack(">H6BI", 2262, 4, 11, 6, 23, 47, 16, 854775808), None)
        self.check("LDT", bytes.fromhex("7fffffffffffffff"), "2262-04-11T23:47:16.854775807")
        self.check("DATE_AND_LTIME", bytes(8), "1970-01-01T00:00:00.000000000")

    def test_invalid_field_in_one_chunk_does_not_poison_siblings(self):
        catalog = [
            dict(symbol="First", address="DB42.DBW0", data_type="INT"),
            dict(symbol="BadDate", address="DB42.DBB2", data_type="DTL"),
            dict(symbol="Last", address="DB42.DBB14", data_type="WCHAR"),
        ]
        self.assertEqual(self.s7.catalog_build(catalog)["accepted"], 3)
        self.transport.read.return_value = bytes.fromhex("ffff") + bytes(12) + bytes.fromhex("0043")
        result = self.s7.read_many(["Last", "BadDate", "First"])
        self.transport.read.assert_called_once_with("DB", 42, 0, 16)
        self.assertEqual(result["request_chunks"], 1)
        self.assertEqual([r.get("value") for r in result["items"]], ["C", None, -1])
        self.assertEqual([r["quality"] for r in result["items"]], ["Good", "Bad", "Good"])
        self.transport.read.side_effect = TimeoutError()
        rows = self.s7.read_many(["First", "BadDate", "Last"])["items"]
        self.assertTrue(all(not r["ok"] for r in rows))

    def test_extended_types_can_never_authorize_a_write(self):
        for dtype in ("ULINT", "LTIME", "WSTRING[20]", "DATE", "DTL"):
            spec = self.s7.resolve("DB1.DBB2", dtype)
            with self.assertRaises(PermissionError):
                self.s7.connect("never", write_allowlist=[dict(address="DB1.DBB2", data_type=dtype)])
            with self.assertRaises(PermissionError):
                self.s7.write_preview(spec.to_dict(), 0)
            with self.assertRaises(PermissionError):
                self.s7._encode(spec, 0)
        self.transport.connect.assert_called_once()
        self.transport.write.assert_not_called()
        self.transport.read.assert_not_called()
        with self.assertRaises(ValueError):
            self.s7.resolve(dict(area="DB", db_number=1, byte=2, data_type="LINT", size=1))
        with self.assertRaises(ValueError):
            self.s7.resolve("DB1.DBX2.1", "LINT")
