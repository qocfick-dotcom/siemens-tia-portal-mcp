"""Ticket lifecycle over an in-memory HTTPS double. No device or real network."""

import hashlib
import io
import json
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path

from src.plc_web_client import PlcWebError
from src.plc_web_files import TRANSFER_METHODS, WebFiles


class TicketClient:
    ticket = "sensitive-ticket+/="
    token = "sensitive-credential"
    data = bytes(range(256)) * 1100
    mode = "stop"
    state = "completed"
    phase = ""
    close = True
    reject = None
    post_failure = False
    short = False

    def __init__(self):
        self.calls = []
        self.posts = []

    def status(self):
        return {"methods": list(TRANSFER_METHODS) + ["Api.BrowseTickets", "Api.CloseTicket"],
                "authorized_methods": ["Plc.ReadOperatingMode"]}

    def call(self, method, params):
        self.calls.append(method)
        if method == "Plc.ReadOperatingMode":
            return self.mode
        if method in TRANSFER_METHODS:
            if self.reject:
                raise self.reject
            self.provider = method
            return self.ticket
        assert params == {"id": self.ticket}
        if method == "Api.CloseTicket":
            return self.close
        assert method == "Api.BrowseTickets"
        return {"tickets": [dict(provider=self.provider, id=self.ticket, state=self.state,
                                 data=dict(bytes_processed=len(self.data), phase=self.phase))]}

    @contextmanager
    def ticket_connection(self):
        yield self, self.token

    def request(self, method, path, body, headers):
        self.posts.append(method)
        assert method == "POST" and path == "/api/ticket?id=sensitive-ticket%2B%2F%3D"
        assert headers["X-Auth-Token"] == self.token
        assert headers["Content-Type"] == "application/octet-stream"
        if self.post_failure:
            raise TimeoutError(self.ticket + self.token)
        self.uploaded = b"".join(body)
        assert int(headers["Content-Length"]) == len(self.uploaded)

    def getresponse(self):
        payload = b"" if self.uploaded else self.data
        response = io.BytesIO(payload)
        response.status = 204 if self.uploaded else 200
        response.length = len(payload) + int(self.short)
        return response


class TicketTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "transfer.bin"
        self.client = TicketClient()
        self.transfer = WebFiles(self.client).transfer
        self.digest = hashlib.sha256(self.client.data).hexdigest()

    def check_private(self, result):
        self.assertNotIn(self.client.ticket, json.dumps(result))
        self.assertNotIn(self.client.token, json.dumps(result))

    def test_binary_download_methods(self):
        for method, params in (
            ("Files.Download", {"resource": "/UserFiles/Log.txt"}),
            ("WebApp.DownloadResource", {"app_name": "app", "name": "home.html"}),
            ("PlcProgram.DownloadProfilingData", {}),
            ("Modules.DownloadServiceData", {"hwid": 49}),
            ("Plc.CreateBackup", {}),
            ("DataLogs.DownloadAndClear", {"resource": "test.csv"}),
        ):
            with self.subTest(method=method):
                result = self.transfer(method, params, self.path, expected_sha256=self.digest)
                self.assertTrue(result["ok"], result)
                self.assertTrue(result["ticket_closed"])
                self.assertEqual(self.path.read_bytes(), self.client.data)
                self.assertEqual(result["sha256"], self.digest)
                self.check_private(result)
                self.path.unlink()

    def test_uploads_stream_checked_bytes(self):
        self.path.write_bytes(self.client.data)
        for method, params in (
            ("Files.Create", {"resource": "/UserFiles/data.bin"}),
            ("WebApp.CreateResource", dict(app_name="my-app", name="dir/index.html",
                 media_type="text/html", last_modified="2026-01-01T00:00:00Z", visibility="protected")),
        ):
            result = self.transfer(method, params, self.path, expected_sha256=self.digest.upper())
            self.assertTrue(result["ok"], result)
            self.assertEqual(self.client.uploaded, self.client.data)
            self.check_private(result)

    def test_restore_does_not_claim_success_or_repeat_after_reboot(self):
        self.path.write_bytes(self.client.data)
        self.client.phase = "rebooting_format"
        result = self.transfer("Plc.RestoreBackup", {}, self.path)
        self.assertEqual(result["outcome"], "unknown")
        self.assertTrue(result["requires_verification"])
        self.assertEqual(result["restore_phase"], "rebooting_format")
        self.assertEqual(self.client.posts, ["POST"])
        self.assertEqual(self.client.calls, ["Plc.ReadOperatingMode", "Plc.RestoreBackup",
                                            "Api.BrowseTickets", "Api.CloseTicket"])

    def test_refuses_unsafe_inputs_before_ticket(self):
        self.path.write_bytes(b"old")
        for method, params, path, opts in (
            ("Files.Download", {"resource": "/file"}, self.path, {}),
            ("Files.Download", {"resource": "/file"}, "relative.bin", {}),
            ("Files.Create", {"resource": "/file"}, self.path, {"expected_sha256": self.digest}),
            ("Files.Delete", {"resource": "/file"}, self.path, {}),
            ("Plc.RestoreBackup", {"password": "unwanted"}, self.path, {}),
            ("Modules.DownloadServiceData", {"hwid": True}, self.path, {}),
        ):
            with self.assertRaises(ValueError):
                self.transfer(method, params, path, **opts)
        self.assertFalse(self.client.calls)
        self.client.mode = "run"
        with self.assertRaises(ValueError):
            self.transfer("Plc.RestoreBackup", {}, self.path)
        self.assertEqual(self.client.calls, ["Plc.ReadOperatingMode"])

    def test_lost_restore_response_inspects_ticket_without_resending(self):
        self.client.post_failure = True
        self.client.phase = "rebooting_format"
        self.path.write_bytes(self.client.data)
        result = self.transfer("Plc.RestoreBackup", {}, self.path)
        self.assertEqual(result["outcome"], "unknown")
        self.assertEqual(result["restore_phase"], "rebooting_format")
        self.assertEqual(self.client.posts, ["POST"])
        self.assertTrue(result["ticket_closed"])
        self.check_private(result)

    def test_partial_log_keeps_recoverable_bytes_and_existing_file(self):
        self.path.write_bytes(b"old")
        self.client.short = True
        result = self.transfer("DataLogs.DownloadAndClear", {"resource": "x.csv"},
                               self.path, overwrite=True)
        self.assertEqual(result["outcome"], "unknown")
        self.assertEqual(self.path.read_bytes(), b"old")
        self.assertEqual(Path(result["recovery_path"]).read_bytes(), self.client.data)
        self.assertTrue(result["ticket_closed"])
        self.assertTrue(result["do_not_replay"])

    def test_rejected_and_unknown_creation_are_distinct(self):
        for error, outcome in ((PlcWebError(2, "denied"), "rejected"),
                               (PlcWebError(500, "unknown", "unknown"), "unknown")):
            self.client.reject = error
            result = self.transfer("PlcProgram.DownloadProfilingData", {}, self.path)
            self.assertEqual(result["outcome"], outcome)
            self.assertFalse(self.client.posts)
            self.assertFalse(self.path.exists())

    def test_timeout_no_replay_no_ticket_in_errors(self):
        self.client.post_failure = True
        result = self.transfer("Files.Download", {"resource": "/file"}, self.path)
        self.assertEqual(result["outcome"], "unknown")
        self.assertEqual(self.client.posts, ["POST"])
        self.assertTrue(result["ticket_closed"])
        self.assertFalse(self.path.exists())
        self.check_private(result)

    def test_close_failure_never_reports_success(self):
        self.client.close = False
        result = self.transfer("Plc.CreateBackup", {}, self.path)
        self.assertFalse(result["ok"])
        self.assertEqual(result["outcome"], "unknown")
        self.assertFalse(result["ticket_closed"])
        self.assertEqual(self.path.read_bytes(), self.client.data)

    def test_failed_ticket_not_published(self):
        self.client.state = "failed"
        result = self.transfer("Files.Download", {"resource": "/file"}, self.path)
        self.assertEqual(result["outcome"], "failed")
        self.assertFalse(self.path.exists())
        self.assertTrue(result["ticket_closed"])
