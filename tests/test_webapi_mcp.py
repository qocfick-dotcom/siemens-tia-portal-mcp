"""Wire the real local MCP dispatcher to a disposable HTTPS PLC simulator."""

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import threading
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4
from http.server import ThreadingHTTPServer

from src.mcp.protocol import MCP_SERVER_VERSION
from src.mcp.scheduler import ASYNC_READ
from src.mcp.webapi import WEB_CHANGES, WEB_READS, WEB_SPECS
from src.mcp_broker import Broker
from src.mcp_main import build_components
from src.plc_web_client import READ_METHODS
from tests.test_plc_web_client import _Handler, _loopback_cert, _reply


def simulate(msg):
    if isinstance(msg, list):
        return 200, [simulate(item)[1] for item in reversed(msg)]
    method = msg["method"]
    params = msg.get("params", {})
    if method == "Api.Browse":
        data = [{"name": m} for m in sorted(READ_METHODS | {
            "PlcProgram.Write", "Alarms.Acknowledge", "Plc.RequestChangeOperatingMode",
            "Plc.SetSystemTime", "Firmware.NewOperation", "Api.ChangePassword"})]
    elif method == "PlcProgram.Browse":
        data = [{"name": "Step", "datatype": "int"}, {"name": "Ready", "datatype": "bool"}]
    elif method == "PlcProgram.Read" and params["var"] != "missing":
        data = {'"工位".Step': 20, '"工位".Ready': False}.get(params["var"])
    elif method == "Project.ReadLanguages":
        data = {"languages": [{"language": "en-US"}, {"language": "zh-CN", "active": True}]}
    elif method == "DiagnosticBuffer.Browse":
        data = {"count_current": 1, "language": params["language"],
                "entries": [{"short_text": "诊断记录", "timestamp": "2026-01-01T00:00:00Z"}]}
    elif method.startswith(("Plc.Read", "Project.Read")) and method != "Plc.ReadOperatingMode":
        data = "Example"
    else:
        return _reply(msg)
    return 200, {"id": msg["id"], "jsonrpc": "2.0", "result": data}


class _TicketHandler(_Handler):
    def do_POST(self):
        if not self.path.startswith("/api/ticket?"):
            return super().do_POST()
        data = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.transfers.append((self.path, self.headers.get("X-Auth-Token"), data))
        result = b"" if data else self.server.content
        self.send_response(204 if data else 200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(result)))
        self.end_headers()
        self.wfile.write(result)


class TestIntegratedWebApi(unittest.TestCase):
    def setUp(self):
        approval = patch("src.device_guard._backend", return_value=Mock(require_owner=Mock(return_value="lab")))
        approval.start()
        self.addCleanup(approval.stop)
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        env = patch.dict(os.environ, {"SUPERPLC_EVENT_LOG_DIR": str(root), "LOCALAPPDATA": str(root)})
        env.start()
        self.addCleanup(env.stop)
        context, pin, _ = _loopback_cert(tmp.name)
        self.remote = ThreadingHTTPServer(("127.0.0.1", 0), _TicketHandler)
        self.remote.socket = context.wrap_socket(self.remote.socket, server_side=True)
        self.remote.calls = []
        self.remote.reply = simulate
        worker = threading.Thread(target=self.remote.serve_forever, args=(0.05,), daemon=True)
        worker.start()
        self.addCleanup(self.remote.server_close)
        self.addCleanup(worker.join, 2)
        self.addCleanup(self.remote.shutdown)
        self.args = dict(host="127.0.0.1", port=self.remote.server_port, certificate_sha256=pin)
        self.client = uuid4().hex
        self.broker = Broker(SimpleNamespace(root=root), build_components(), MCP_SERVER_VERSION)
        self.addCleanup(self.broker.loop._executor.shutdown)
        self.addCleanup(self.broker.loop.scheduler.close)
        self.addCleanup(self.broker.manager.close_runtime)

    def rpc(self, method, **params):
        req = dict(jsonrpc="2.0", method=method, id=1, params=params)
        return self.broker.route({"client": self.client, "request": req})["result"]

    def call(self, op, success=True, **args):
        reply = self.rpc("tools/call", name="superplc_" + op, arguments=args)
        body = reply["content"][0]["text"]
        self.assertNotIn("session-secret", body)
        row = json.loads(body)
        self.assertIs(row["ok"], success, body[:800])
        return row["data"]

    def test_tls_session_quality_and_scope(self):
        tools = {item["name"]: item for item in self.rpc("tools/list")["tools"]}
        self.assertTrue(WEB_SPECS.keys() <= tools.keys())
        self.assertTrue(WEB_READS <= ASYNC_READ)
        for key in WEB_SPECS:
            self.assertEqual(tools[key]["annotations"]["readOnlyHint"],
                             key in WEB_READS or key.endswith("_certificate"))
        self.assertIn("superplc_webapi_write", tools)
        self.assertFalse(WEB_CHANGES & ASYNC_READ)
        self.call("webapi_connect", False, **self.args, password="never-send")
        self.assertEqual(self.remote.calls, [])
        login = self.call("webapi_connect", **self.args)["result"]
        self.assertIn("PlcProgram.Write", login["methods"])
        self.assertNotIn("PlcProgram.Write", login["read_methods"])
        self.assertNotIn("Syslog.Browse", login["authorized_methods"])
        self.assertIn("webapi", self.broker.session.runtime_active)
        self.call("webapi_connect", False, **self.args)
        self.assertEqual(self.call("webapi_cpu_status", details=True)["result"]["operating_mode"], "STOP")
        data = self.call("webapi_db_live", var="工位")["result"]
        self.assertEqual([r["value"] for r in data["items"]], [20, False])
        sample = self.call("snapshot", False, protocol="webapi", targets=["工位.Step", "missing"])
        self.assertEqual(sample["invalid_indexes"], [1])
        self.assertNotIn("value", sample["result"]["items"][1])
        self.assertEqual(self.call("webapi_read", target="工位.Ready")["result"]["value"], False)
        self.call("webapi_read", False, target="missing")
        self.call("webapi_read_many", False, targets=["工位.Step"], method="PlcProgram.Write")
        self.call("webapi_syslog", False)
        self.client = uuid4().hex
        before = len(self.remote.calls)
        self.call("webapi_cpu_status", False)
        self.call("webapi_disconnect", False)
        self.assertEqual(len(self.remote.calls), before)
        self.assertEqual(self.call("webapi_status")["result"]["port"], self.remote.server_port)
        diag = self.call("webapi_diagnostic_buffer", count=1, detailed=True)["result"]
        self.assertEqual(diag["requested_language"], "zh-CN")
        self.assertEqual(diag["entries"][0]["short_text"], "诊断记录")
        self.assertEqual(self.call("webapi_disconnect")["result"]["logout"], "confirmed")
        self.assertFalse(self.broker.session.runtime_active)
        self.call("webapi_cpu_status", False)
        for _, _, msg, _ in self.remote.calls:
            for row in msg if isinstance(msg, list) else [msg]:
                self.assertIn(row["method"], READ_METHODS | {"Api.Login", "Api.Logout"})

    def test_public_metadata_does_not_assume_or_replace_a_session(self):
        data = self.call("webapi_discover", **self.args)["result"]
        self.assertEqual(data["certificate_sha256"], self.args["certificate_sha256"])
        self.assertIn({"name": "PlcProgram.Write"}, data["result"])
        self.call("webapi_discover", False, method="PlcProgram.Write", **self.args)
        self.assertEqual(len(self.remote.calls), 1)
        self.assertFalse(self.broker.session.runtime_active)
        self.call("webapi_connect", **self.args)
        self.call("webapi_discover", **self.args)
        self.assertTrue(self.call("webapi_status")["result"]["connected"])
        self.call("webapi_disconnect")

    def test_write_verification_and_partial_results(self):
        stored = {}
        def endpoint(msg):
            if isinstance(msg, list):
                return 200, [endpoint(row)[1] for row in reversed(msg)]
            if msg["method"] in ("PlcProgram.Write", "PlcProgram.Read"):
                params = msg["params"]
                sym = params["var"]
                row = {"jsonrpc": "2.0", "id": msg["id"]}
                if sym.endswith(".Locked") and msg["method"] == "PlcProgram.Write":
                    row["error"] = {"code": 2, "message": "Access denied"}
                elif msg["method"] == "PlcProgram.Write":
                    stored[sym] = params["value"]
                    row["result"] = True
                else:
                    row["result"] = 21 if sym.endswith(".Step") else stored.get(sym, [0] if params.get("mode")=="raw" else 0)
                return 200, row
            return simulate(msg)
        self.remote.reply = endpoint
        login = self.call("webapi_connect", **self.args)["result"]
        self.assertNotIn("write_value", login["permissions"])
        self.assertEqual(login["variable_access"], {"write_method":True, "read_value":True, "write_value":False})
        row = self.call("webapi_db_write", var="工位", members={"Ready": False, "Axis[2].Speed": 12.5})["result"]
        self.assertEqual(row["outcome"], "verified")
        self.assertEqual(stored, {'"工位".Ready': False, '"工位".Axis[2].Speed': 12.5})
        event = self.broker.session.last_change
        self.assertEqual(event["target"]["port"], self.remote.server_port)
        self.assertEqual(event["outcome"], "verified")
        self.assertNotIn("Speed", str(event))
        row = self.call("webapi_write_many", False, items=[
            {"target":"工位.Binary", "mode":"raw", "value":[0, 255]},
            {"target":"工位.Locked", "value": True},
            {"target":"工位.Step", "value": 20}])["result"]
        self.assertEqual(row["outcome"], "partial")
        self.assertEqual([r["outcome"] for r in row["items"]], ["verified", "rejected", "changed"])
        self.assertEqual(row["items"][2]["readback"], 21)
        self.assertTrue(self.call("webapi_write", target="工位.X", value=0)["result"]["verified"])
        row = self.call("webapi_call", method="PlcProgram.Write",
                        params={"var": "工位.Counter", "value": "9007199254740993"})["result"]
        self.assertEqual(row["readback"], "9007199254740993")
        self.assertTrue(row["verified"])
        self.call("webapi_disconnect")

    def test_native_methods_and_mode_acknowledgement(self):
        def endpoint(msg):
            if msg["method"] in ("Plc.RequestChangeOperatingMode", "Alarms.Acknowledge", "Plc.SetSystemTime"):
                return 200, {"id": msg["id"], "jsonrpc": "2.0", "result": True}
            return simulate(msg)
        self.remote.reply = endpoint
        self.call("webapi_connect", **self.args)
        n = len(self.remote.calls)
        self.call("webapi_query", False, method="PlcProgram.Write", params={"var": "A", "value": 1})
        self.call("webapi_call", False, method="Files.Download", params={"resource":"X"})
        self.call("submit", False, tool="superplc_webapi_write", arguments={"target":"A","value": 1})
        self.assertEqual(n, len(self.remote.calls))
        self.assertEqual(self.call("webapi_query", method="Plc.ReadOperatingMode")["result"]["result"], "stop")
        row = self.call("webapi_set_mode", False, mode="run")["result"]
        self.assertEqual(row["outcome"], "changed")
        self.assertFalse(row["mode_matches"])
        self.assertEqual(row["readback"], "stop")
        self.call("webapi_set_time", timestamp="2026-12-01T12:00:00.000000000Z")
        self.call("webapi_acknowledge", id="alarm-1")
        self.call("webapi_call", method="Firmware.NewOperation", params={"x": 5})
        self.call("webapi_disconnect")

    def test_authenticated_ticket_round_trip(self):
        self.remote.transfers = []
        self.remote.content = b"mock file\x00" * 15000
        def endpoint(msg):
            method = msg["method"]
            if method == "Api.Browse":
                data = simulate(msg)[1]["result"] + [{"name": n} for n in (
                    "Files.Create", "Files.Download", "Api.CloseTicket")]
            elif method in ("Files.Create", "Files.Download"):
                self.remote.provider = method
                data = "private-ticket"
            elif method == "Api.BrowseTickets":
                data = {"tickets": [{"id": msg["params"]["id"], "state": "completed",
                                     "provider": self.remote.provider,
                                     "data": {"bytes_processed": len(self.remote.content)}}]}
            elif method == "Api.CloseTicket":
                data = msg["params"] == {"id": "private-ticket"}
            else:
                return simulate(msg)
            return 200, {"id": msg["id"], "jsonrpc": "2.0", "result": data}
        self.remote.reply = endpoint
        self.call("webapi_connect", **self.args)
        with TemporaryDirectory() as folder:
            file = Path(folder) / "roundtrip.bin"
            for method in ("Files.Download", "Files.Create"):
                row = self.call("webapi_transfer", method=method, params={"resource": "/UserFiles/example.bin"},
                                local_path=str(file))["result"]
                self.assertTrue(row["ticket_closed"])
                self.assertNotIn("private-ticket", str(row))
                self.assertEqual(row["bytes"], len(self.remote.content))
                self.assertEqual(file.read_bytes(), self.remote.content)
            self.assertEqual(self.remote.transfers, [
                ("/api/ticket?id=private-ticket", "session-secret=", content)
                for content in (b"", self.remote.content)])
        self.call("webapi_disconnect")

    def test_missing_reply_preserves_unknown_event_without_replay(self):
        def endpoint(msg):
            if isinstance(msg, list) and msg[0]["method"] == "PlcProgram.Write":
                return 200, []
            if isinstance(msg, list) and msg[0]["method"] == "PlcProgram.Read":
                return 200, [dict(id=entry["id"], jsonrpc="2.0", result=True) for entry in msg]
            return simulate(msg)
        self.remote.reply = endpoint
        self.call("webapi_connect", **self.args)
        row = self.call("webapi_write", False, target="工位.X", value=False)["result"]
        self.assertEqual(row["outcome"], "unknown")
        self.assertEqual(self.broker.session.recovery["protocol"], "webapi")
        self.call("webapi_disconnect")
        self.assertEqual(self.broker.session.recovery["outcome"], "unknown")
        batches = [m for _, _, m, _ in self.remote.calls if isinstance(m, list)]
        self.assertEqual([b[0]["method"] for b in batches], ["PlcProgram.Read", "PlcProgram.Write"])

    def test_unbound_table_and_bad_input(self):
        self.call("watch_table_live", False, protocol="webapi", table_name="Test")
        self.call("db_snapshot_compare", False, block_name="Test")
        self.call("webapi_connect", False, username="A", password_env="PATH", **self.args)
        self.call("webapi_connect", False, **self.args, allow_insecure=True)
        self.assertFalse(self.remote.calls)

    def test_bad_mode_is_not_a_success_and_no_guessed_fallback(self):
        def limited(msg):
            if msg["method"] == "Plc.ReadOperatingMode":
                return 200, {"id": msg["id"], "jsonrpc": "2.0", "result": "unexpected-mode"}
            return simulate(msg)
        self.remote.reply = limited
        self.call("webapi_connect", username="Everybody", **self.args)
        row = self.call("webapi_cpu_status", False)["result"]
        self.assertEqual(row["operating_mode"], "UNKNOWN")
        self.assertFalse(row["good"])
        self.assertEqual(self.remote.calls[-1][2]["method"], "Plc.ReadOperatingMode")
        self.call("webapi_disconnect")

    def test_verified_table_uses_the_same_webapi_binding(self):
        manager = self.broker.manager
        session = self.broker.session
        entry = SimpleNamespace(Name='"工位".Step', Address="")
        table = SimpleNamespace(Find=lambda name: SimpleNamespace(Entries=[entry]))
        plc = SimpleNamespace(WatchAndForceTableGroup=SimpleNamespace(WatchTables=table))
        with patch.object(manager, "portal", SimpleNamespace(GetCurrentProcess=lambda: SimpleNamespace(Id=10))), \
                patch.object(manager, "project", SimpleNamespace(Path="test.ap20")), \
                patch.object(manager, "plc_software", plc), patch.object(manager, "plc_display_name", "PLC_Test"):
            session._refresh_target()
            session.bound["tia"].add(self.client)
            self.call("watch_table_live", False, table_name="Table", protocol="webapi")
            self.call("webapi_connect", **self.args)
            data = self.call("watch_table_live", table_name="Table", protocol="webapi")
            self.assertEqual(data["items"][0]["value"], 20)
            self.assertEqual(data["target"]["plc"], "PLC_Test")
            self.assertEqual(data["live_target"]["port"], self.remote.server_port)
            self.call("webapi_disconnect")
