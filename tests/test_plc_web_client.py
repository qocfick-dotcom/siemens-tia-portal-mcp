"""TLS loopback fixtures only. No PLC, running TIA or shared service is used."""

import hashlib
import ipaddress
import json
import os
import ssl
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from src.plc_web_client import PlcWebClient, PlcWebError, READ_METHODS, web_certificate


def _loopback_cert(folder):
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "Test only")])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().issuer_name(name).subject_name(name)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(hours=1)).not_valid_after(now + timedelta(hours=1))
            .add_extension(x509.SubjectAlternativeName(
                [x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), critical=False)
            .sign(key, hashes.SHA256()))
    key_file, cert_file = Path(folder) / "key.pem", Path(folder) / "cert.pem"
    key_file.write_bytes(key.private_bytes(serialization.Encoding.PEM,
                                        serialization.PrivateFormat.PKCS8,
                                        serialization.NoEncryption()))
    cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert_file, key_file)
    return ctx, hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest(), str(cert_file)


class _Handler(BaseHTTPRequestHandler):
    # HTTP/1.0 deliberately closes each socket so the pin is checked on every call.
    def log_message(self, *args):
        pass

    def handle(self):
        try:
            super().handle()
        except ConnectionResetError:
            # A TLS-only preview or a rejected certificate may close before POST.
            pass

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        msg = json.loads(body)
        self.server.calls.append((self.path, self.headers.get("X-Auth-Token"), msg, len(body)))
        status, result = self.server.reply(msg)
        data = json.dumps(result).encode()
        self.send_response(status)
        if status == 302:
            self.send_header("Location", "/not-a-plc")
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def _reply(msg):
    if isinstance(msg, list):
        return 200, [_reply(m)[1] for m in reversed(msg)]
    row = {"id": msg["id"], "jsonrpc": "2.0"}
    method = msg["method"]
    if method == "Api.Login":
        row["result"] = {"token": "session-secret="}
    elif method == "Api.Browse":
        row["result"] = [{"name": s} for s in (
            "Api.Browse", "Api.GetPermissions", "PlcProgram.Read", "PlcProgram.Write",
            "Plc.ReadOperatingMode", "Alarms.Acknowledge", "Syslog.Browse",
            "Api.Login", "Api.Logout", "Api.GetSessionInfo", "Api.ChangePassword",
            "Plc.RestoreBackup", "Firmware.NewOperation")]
    elif method == "Api.GetPermissions":
        row["result"] = [{"name": "read_value"}, {"name": "read_diagnostics"}]
    elif method == "Api.GetSessionInfo":
        row["result"] = {"username": "USER", "token": "session-secret=",
                         "nested": [{"echo": "data: session-secret=", "password": "hidden"}]}
    elif method == "Plc.RestoreBackup":
        row["result"] = "ticket"
    elif method in ("Api.Logout", "Api.ChangePassword", "Firmware.NewOperation"):
        row["result"] = True
    elif method == "Plc.ReadOperatingMode":
        row["result"] = "stop"
    elif method == "Syslog.Browse":
        row["error"] = {"code": 2, "message": "Access denied"}
    elif msg["params"]["var"] == "missing":
        row["error"] = {"code": 201, "message": "echoed session-secret="}
    elif method == "PlcProgram.Write":
        row["result"] = True
    else:
        row["result"] = {"value": msg["id"]}
    return 200, row


class TestPlcWebClient(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        files = tempfile.TemporaryDirectory()
        cls.addClassCleanup(files.cleanup)
        ctx, cls.pin, cls.cert_file = _loopback_cert(files.name)
        server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        cls.server = server
        server.socket = ctx.wrap_socket(server.socket, server_side=True)
        thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        cls.addClassCleanup(server.server_close)
        cls.addClassCleanup(thread.join, 2)
        cls.addClassCleanup(server.shutdown)

    def setUp(self):
        # Isolate the raw transport contract. The owner-bound transport path has
        # separate positive/negative tests in test_device_guard without this mock.
        grant = patch("src.web_device_guard.check_command")
        grant.start()
        self.addCleanup(grant.stop)
        self.server.calls = []
        self.server.reply = _reply
        self.address = self.server.server_address

    def client(self, **kwargs):
        if "ca_file" not in kwargs:
            kwargs.setdefault("certificate_sha256", self.pin)
        client = PlcWebClient(*self.address, timeout=2, **kwargs)
        self.addCleanup(client.close)
        return client

    def test_untrusted_preview_then_exact_pin_and_named_login(self):
        preview = web_certificate(*self.address)
        self.assertFalse(preview["trusted"])
        self.assertEqual(preview["certificate_sha256"], self.pin)
        for bad in ("", "ab" * 32):
            with self.assertRaises(PlcWebError):
                self.client(certificate_sha256=bad).connect()
        self.assertEqual(self.server.calls, [])
        with patch.dict(os.environ, {"SUPERPLC_WEBAPI_RO": "pw-秘密"}):
            client = self.client(username="monitor", password_env="SUPERPLC_WEBAPI_RO")
            status = client.connect()
        self.assertTrue(status["connected"])
        self.assertEqual(self.server.calls[0][2]["params"], {"user": "monitor", "password": "pw-秘密"})
        self.assertNotIn("session-secret=", str(status))
        self.assertNotIn("pw-秘密", str(status))
        self.assertIn("PlcProgram.Write", status["methods"])
        self.assertNotIn("PlcProgram.Write", status["read_methods"])
        self.assertIn("Firmware.NewOperation", status["potential_changes"])
        self.assertIn("Syslog.Browse", status["methods"])
        self.assertNotIn("Syslog.Browse", status["authorized_methods"])
        self.assertEqual(client.call("Plc.ReadOperatingMode"), "stop")
        self.assertEqual(client.close()["logout"], "confirmed")
        self.assertIsNone(self.server.calls[0][1])
        self.assertTrue(all(row[0] == "/api/jsonrpc" for row in self.server.calls))
        self.assertTrue(all(row[1] == "session-secret=" for row in self.server.calls[1:]))
        self.assertEqual([row[2]["method"] for row in self.server.calls], [
            "Api.Login", "Api.Browse", "Api.GetPermissions", "Plc.ReadOperatingMode", "Api.Logout"])

    def test_explicit_ca_anonymous_and_bad_methods_do_not_send_requests(self):
        client = self.client(ca_file=self.cert_file)
        self.assertTrue(client.connect()["connected"])
        self.assertEqual(self.server.calls[0][2]["params"], {"user": "Anonymous", "password": ""})
        for method in ["Api.Login", "Api.Logout", "PlcProgram.Write", "Alarms.Acknowledge",
                       "Plc.RequestChangeOperatingMode", "PlcProgram.Read\n"]:
            self.assertNotIn(method, READ_METHODS)
            with self.assertRaises(PlcWebError) as err:
                client.batch([("Plc.ReadOperatingMode", {}), (method, {})])
            self.assertEqual(err.exception.code, "READ_ONLY")
        for method, code in [("Syslog.Browse", 2), ("Modules.ReadLeds", -32601)]:
            with self.assertRaises(PlcWebError) as err:
                client.call(method)
            self.assertEqual(err.exception.code, code)
        self.assertTrue(client.status()["connected"])
        self.assertEqual(len(self.server.calls), 4)
        self.assertEqual(self.server.calls[-1][2]["method"], "Syslog.Browse")

    def test_bulk_correlation_permission_partial_failure_and_chunking(self):
        client = self.client()
        client.connect()
        results = client.batch([
            ("PlcProgram.Read", {"var": '"DB".Axis[2].Run'}),
            ("PlcProgram.Read", {"var": "missing"}),
            ("Syslog.Browse", {}), ("Modules.ReadStatus", {}), ("Plc.ReadOperatingMode", {}),
        ])
        self.assertEqual(results[0]["result"], {"value": 1})
        self.assertEqual([item["error"]["code"] for item in results[1:4]], [201, 2, -32601])
        self.assertEqual(results[-1]["result"], "stop")
        self.assertNotIn("session-secret", str(results))
        self.assertEqual([r["id"] for r in self.server.calls[-1][2]], [1, 2, 3, 5])
        n = len(self.server.calls)
        items = client.batch([("PlcProgram.Read", {"var": "变量" * 200})] * 120)
        self.assertEqual([r["result"]["value"] for r in items], list(range(1, 121)))
        self.assertGreater(len(self.server.calls) - n, 1)
        self.assertTrue(all(row[3] < 65536 for row in self.server.calls))
        with self.assertRaises(ValueError):
            client.batch([("Plc.ReadOperatingMode", {})] * 501)
        with self.assertRaises(ValueError):
            client.batch([("PlcProgram.Read", {"var": "A" * 65536})])

    def test_no_unvalidated_targets_secrets_or_remote_ca(self):
        for host in ["http://host", "user@host", "foo:88", "foo\r\nHost: x", "192.0.2.256"]:
            with self.assertRaises(ValueError):
                PlcWebClient(host)
        for options in [
            {"username": "worker"}, {"password_env": "SUPERPLC_WEBAPI_BAD"},
            {"username": "worker", "password_env": "OTHER_SECRET"},
            {"ca_file": "relative.pem"}, {"ca_file": "//remote/path/test.pem"},
            {"certificate_sha256": "00"}, {"timeout": float("nan")},
        ]:
            with self.assertRaises(ValueError):
                PlcWebClient(*self.address, **options)
        with patch.dict(os.environ, {"SUPERPLC_WEBAPI_EMPTY": ""}):
            with self.assertRaises(ValueError):
                self.client(username="read", password_env="SUPERPLC_WEBAPI_EMPTY").connect()
        self.assertFalse(self.server.calls)

    def test_login_error_and_discovery_failure(self):
        client = self.client()
        self.server.reply = lambda msg: (200, {"jsonrpc": "2.0", "id": 1,
                                             "error": {"code": 100, "message": "secret"}})
        with self.assertRaises(PlcWebError) as err:
            client.connect()
        self.assertNotIn("secret", str(err.exception))
        self.assertNotIn("secret", str(client.status()))
        self.assertFalse(client.status()["connected"])
        self.server.reply = lambda msg: ((200, {"jsonrpc": "2.0", "id": 1, "result": {}})
                                         if msg["method"] == "Api.GetPermissions" else _reply(msg))
        with self.assertRaises(PlcWebError):
            client.connect()
        self.assertFalse(client.status()["connected"])
        self.assertEqual(self.server.calls[-1][2]["method"], "Api.Logout")

    def test_http_errors_are_not_replayed_or_followed(self):
        for code in (401, 302, 500):
            client = self.client()
            client.connect()
            n = len(self.server.calls)
            self.server.reply = lambda msg: (code, {"sensitive": "session-secret="})
            with self.assertRaises(PlcWebError) as err:
                client.call("Plc.ReadOperatingMode")
            self.assertEqual(err.exception.code, code)
            self.assertNotIn("session-secret", str(client.status()))
            self.assertFalse(client.status()["connected"])
            self.assertEqual(n + 1, len(self.server.calls))
            self.server.reply = _reply

    def test_expiry_drops_session_but_rpc_denial_preserves_it(self):
        client = self.client()
        client.connect()
        client._last_ok -= 121
        self.assertFalse(client.status()["connected"])
        with self.assertRaises(PlcWebError):
            client.call("Plc.ReadOperatingMode")
        self.assertEqual(len(self.server.calls), 3)
        client.connect()
        self.server.reply = lambda msg: (200, {"jsonrpc": "2.0", "id": 1, "error": {"code": 2}})
        with self.assertRaises(PlcWebError) as error:
            client.call("Plc.ReadOperatingMode")
        self.assertEqual(error.exception.state, "failed")
        self.assertTrue(client.status()["connected"])
        self.server.reply = _reply
        self.assertEqual(client.call("Plc.ReadOperatingMode"), "stop")

    def test_timeout_does_not_retry_or_keep_token(self):
        client = self.client()
        client.connect()
        with patch.object(client._http, "request", side_effect=TimeoutError("secret")) as request:
            with self.assertRaises(PlcWebError) as error:
                client.call("Plc.ReadOperatingMode")
            self.assertEqual(error.exception.code, "TIMEOUT")
            self.assertNotIn("secret", str(client.status()))
            self.assertFalse(client.status()["connected"])
            self.assertEqual(request.call_count, 1)

    def test_reconnect_fingerprint_mismatch_blocks_token_before_http(self):
        client = self.client()
        client.connect()
        self.assertEqual(client._http.fingerprint, self.pin)
        client._http.fingerprint = "00" * 32
        with self.assertRaises(PlcWebError) as error:
            client.call("Plc.ReadOperatingMode")
        self.assertEqual(error.exception.code, "TLS_PIN")
        self.assertEqual(len(self.server.calls), 3)
        self.assertFalse(client.status()["connected"])

    def test_duplicate_missing_wrong_ids_and_invalid_numbers_fail_closed(self):
        row = {"id": 1, "jsonrpc": "2.0", "result": "run"}
        for result in [[row, row], [row], [row, dict(row, id=3)], [row, dict(row, id=2, result=float("nan"))]]:
            client = self.client()
            client.connect()
            self.server.reply = lambda msg: (200, result)
            with self.assertRaises(PlcWebError):
                client.batch([("Plc.ReadOperatingMode", {})] * 2)
            self.assertFalse(client.status()["connected"])
            self.server.reply = _reply

    def test_cpu_announced_extension_and_session_boundaries(self):
        client = self.client()
        status = client.connect()
        self.assertIn("Api.Login", status["session_methods"])
        self.assertIn("Firmware.NewOperation", status["potential_changes"])
        self.assertTrue(client.call("Firmware.NewOperation", {"foo": 1}))
        self.assertEqual(self.server.calls[-1][2]["params"], {"foo": 1})
        info = client.call("Api.GetSessionInfo")
        self.assertNotIn("session-secret=", str(info))
        self.assertNotIn("hidden", str(info))
        self.assertEqual(info["username"], "USER")
        with client.ticket_connection() as (http, token):
            self.assertEqual(http.fingerprint, self.pin)
            self.assertEqual(token, "session-secret=")
            client._last_ok -= 121
        self.assertTrue(client.status()["connected"])
        n = len(self.server.calls)
        for name in ("Api.Login", "Api.Logout", "Firmware.Unknown"):
            with self.assertRaises(PlcWebError) as exc:
                client.call(name)
            self.assertEqual(exc.exception.state, "not_sent")
        self.assertEqual(n, len(self.server.calls))

    def test_password_operations_never_take_plaintext(self):
        client = self.client(username="monitor", password_env="SUPERPLC_WEBAPI_OLD", mode="local")
        with patch.dict(os.environ, {"SUPERPLC_WEBAPI_OLD": "old-test", "SUPERPLC_WEBAPI_NEW": "new-test"}):
            client.connect()
            self.assertEqual(self.server.calls[0][2]["params"]["mode"], "local")
            for method in ("Plc.RestoreBackup", "Api.ChangePassword"):
                with self.assertRaises(PlcWebError):
                    client.call(method, {"password": "plaintext"})
            self.assertEqual(client.call("Plc.RestoreBackup"), "ticket")
            self.assertEqual(self.server.calls[-1][2]["params"], {"password": "old-test"})
            self.assertTrue(client.call("Api.ChangePassword", {"new_password_env": "SUPERPLC_WEBAPI_NEW"}))
            self.assertEqual(self.server.calls[-2][2]["params"], {
                "username": "monitor", "password": "old-test", "new_password": "new-test", "mode": "local"})
            self.assertEqual(self.server.calls[-1][2]["method"], "Api.Logout")
            self.assertNotIn("new-test", str(client.status()))
            self.assertFalse(client.status()["connected"])

    def test_write_validates_all_and_disambiguates_per_item(self):
        client = self.client()
        client.connect()
        entries = [("PlcProgram.Write", dict(var='"DB".Name', value="机台")),
                   ("PlcProgram.Write", dict(var="missing", value=True)),
                   ("PlcProgram.Write", dict(var="Stop", value=False))]
        for invalid in [("PlcProgram.Write", dict(var="TooLong", value="水" * 26000)),
                        ("PlcProgram.Write", dict(var="Invalid", value=float("nan"))),
                        ("Api.Logout", {})]:
            response = client.write_batch(entries + [invalid])
            self.assertEqual([r["state"] for r in response], ["not_sent"] * 4)
            self.assertEqual(len(self.server.calls), 3)
        response = client.write_batch(entries)
        self.assertEqual([r["state"] for r in response], ["succeeded", "failed", "succeeded"])
        self.assertEqual(response[1]["error"]["code"], 201)
        self.assertNotIn("session-secret=", str(response))
        self.assertEqual(len(self.server.calls), 4)
        self.assertTrue(client.status()["connected"])
        self.assertTrue(client.call("PlcProgram.Write", entries[0][1]))

    def test_write_does_not_assume_success_on_bad_reply_or_missing_id(self):
        client = self.client()
        client.connect()
        one = {"id": 1, "jsonrpc": "2.0", "result": True}
        self.server.reply = lambda msg: (200, [one, dict(one, id=2), dict(one, id=2),
                                              dict(one, id=3, result=1), dict(one, id=5, result=False)])
        response = client.write_batch([("PlcProgram.Write", dict(var=f"v{i}", value=i)) for i in range(5)])
        self.assertEqual([r["state"] for r in response], ["succeeded"] + ["unknown"] * 4)
        self.assertEqual(len(self.server.calls), 4)
        self.server.reply = _reply

    def test_write_lost_response_stops_without_resending(self):
        client = self.client()
        client.connect()
        writes = [("PlcProgram.Write", {"var": f"var{i}", "value": "水" * 12000}) for i in range(3)]
        original = client._http.getresponse
        count = 0

        def getresponse():
            nonlocal count
            count += 1
            response = original()
            if count == 2:
                response.close()
                raise TimeoutError("simulated")
            return response

        with patch.object(client._http, "getresponse", side_effect=getresponse):
            results = client.write_batch(writes)
        self.assertEqual([r["state"] for r in results], ["succeeded", "unknown", "not_sent"])
        self.assertFalse(client.status()["connected"])
        self.assertEqual(len(self.server.calls), 5)
        self.assertEqual([r[2][0]["id"] for r in self.server.calls[3:]], [1, 2])

    def test_explicit_write_denial_stops_subsequent_chunks_without_losing_session(self):
        client = self.client()
        client.connect()
        for http_status in (200, 403):
            n = len(self.server.calls)
            self.server.reply = lambda msg: (http_status, [{"id": 1, "jsonrpc": "2.0", "error": {"code": 2}}])
            res = client.write_batch([("PlcProgram.Write", {"var": f"v{i}", "value": "a" * 35000})
                                      for i in (1, 2)])
            self.assertEqual([r["state"] for r in res], ["failed", "not_sent"])
            self.assertTrue(client.status()["connected"])
            self.assertEqual(len(self.server.calls), n + 1)
            self.server.reply = _reply
