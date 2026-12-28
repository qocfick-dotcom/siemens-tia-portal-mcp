"""Local-only tests. Each broker gets an isolated Windows profile directory."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import pywintypes
import win32con
import win32file

from src.mcp.observability import EventRecorder, bind_event
from src.mcp.tools import SuperPLCMCPTools
from src.mcp_broker import Bridge, Endpoint
from src.mcp_handover import Handover, identity, matches_project
from src.mcp_session_guard import CLIENT, SharedSession, atomic_json
from src.mcp_stdio import MCPStdioLoop

ROOT = Path(__file__).resolve().parents[1]
CMD = [sys.executable, "-B", "-m", "src.mcp_main"]


def payload(reply):
    return json.loads(reply["result"]["content"][0]["text"])


class SessionTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.process = NS(Id=10, AttachedSessions=[])
        self.manager = NS(portal=NS(GetCurrentProcess=lambda: self.process),
                          project=NS(Path="example.ap20"), plc_display_name="PLC", hmi_device_name="",
                          _lifecycle_service=Mock())
        self.handler = Mock(return_value={"ok": True})
        self.services = NS(tools=SuperPLCMCPTools(None), call_tool=self.handler)
        self.session = SharedSession(self.manager, self.services, self.root)

    def call(self, name, client="A", **args):
        token = CLIENT.set(client)
        try:
            with bind_event("test-event"):
                return self.session.call("superplc_" + name, args)
        finally:
            CLIENT.reset(token)

    def test_clients_share_handle_and_invalidate_old_target(self):
        original = self.manager.portal
        self.assertTrue(self.call("status")["ok"])
        self.assertEqual(self.call("compile", "B")["error"]["code"], "SESSION.TARGET_CHANGED")
        self.assertTrue(self.call("status", "B")["ok"])
        self.assertTrue(self.call("compile", "B")["ok"])
        self.assertIs(self.manager.portal, original)
        self.manager.project.Path = "other.ap20"
        self.assertFalse(self.call("compile")["ok"])
        self.assertFalse(self.call("compile", "B")["ok"])
        self.assertEqual(self.handler.call_count, 3)

    def test_foreign_session_blocks_write(self):
        self.call("status")
        self.process.AttachedSessions = [NS(ProcessId=os.getpid()), NS(ProcessId=999999)]
        self.assertEqual(self.call("compile")["error"]["code"], "SESSION.OTHER_CLIENT")
        self.assertEqual(self.handler.call_count, 1)

    def test_missing_process_clears_stale_binding_without_dispatch(self):
        self.call("status")
        self.process = None
        with self.assertRaisesRegex(RuntimeError, "TIA.OBJECT_DISPOSED"):
            self.call("status")
        self.manager._lifecycle_service._dispose_portal.assert_called_once()
        self.assertIsNone(self.session.target)
        self.assertFalse(self.session.bound["tia"])
        self.assertIsNone(self.session.recovery)
        self.assertEqual(self.handler.call_count, 1)
        self.process = NS(Id=12, AttachedSessions=[])
        self.assertTrue(self.call("status")["ok"])
        self.assertEqual(self.session.target["pid"], 12)

    def test_exit_during_preflight_prevents_change(self):
        self.call("status")
        self.process = None
        with self.assertRaisesRegex(RuntimeError, "TIA.OBJECT_DISPOSED"):
            self.call("compile")
        self.assertEqual(self.handler.call_count, 1)
        self.assertFalse(self.session.journal.exists())

    def test_stale_handle_forgotten_once_no_replay(self):
        self.call("status")
        self.handler.side_effect = RuntimeError("Access to a disposed object of type 'PlcSoftware'")
        with self.assertRaises(RuntimeError):
            self.call("compile")
        self.manager._lifecycle_service._dispose_portal.assert_called_once()
        self.assertIsNone(self.session.target)
        self.assertEqual(self.session.recovery["event_id"], "test-event")
        self.assertEqual(self.handler.call_count, 2)

    def test_incomplete_operation_survives_restart(self):
        atomic_json(self.session.journal, dict(event_id="old", tool="superplc_compile", state="running"))
        self.session = SharedSession(self.manager, self.services, self.root)
        self.assertTrue(self.call("status")["ok"])
        self.assertEqual(self.call("compile")["error"]["code"], "SESSION.REVIEW_REQUIRED")
        self.assertTrue(self.call("change_transaction", dry_run=True)["ok"])
        self.assertFalse(self.session.resolve("other")["ok"])
        self.assertTrue(self.session.resolve("old")["ok"])
        self.assertTrue(self.call("compile")["ok"])
        self.assertEqual(json.loads(self.session.journal.read_text())["state"], "succeeded")

    def test_runtime_queries_use_verified_binding(self):
        for scope in ("s7", "opcua"):
            self.assertFalse(self.call(scope + "_read")["ok"])
            self.assertTrue(self.call(scope + "_status")["ok"])
            self.assertTrue(self.call(scope + "_read_many")["ok"])
            self.call(scope + "_connect", "B")
            self.assertFalse(self.call(scope + "_poll")["ok"])

    def test_runtime_control_requires_observed_target(self):
        self.call("s7_status")
        self.call("s7_connect", "B")
        self.assertFalse(self.call("s7_write_apply")["ok"])
        self.assertTrue(self.call("s7_status")["ok"])
        self.assertTrue(self.call("s7_write_preview")["ok"])

    def test_uncertain_tool_result_blocks_another_change(self):
        self.call("status")
        self.handler.return_value = {"ok": False, "error": {"outcome": "pending"}}
        self.call("download_apply")
        self.assertEqual(self.session.last_change["state"], "unknown")
        self.assertEqual(self.call("download_apply")["error"]["code"], "SESSION.REVIEW_REQUIRED")
        self.assertEqual(self.handler.call_count, 2)

    def test_known_precondition_failure_does_not_poison_future_requests(self):
        self.call("status")
        self.handler.return_value = {"ok": False, "error": {"outcome": "no_side_effect"}}
        self.call("compile")
        self.assertEqual(self.session.last_change["state"], "failed")
        self.assertIsNone(self.session.recovery)

    def test_download_receipts_distinguish_route_failure_from_native_exception(self):
        from src.tia_api import TiaApiFacade
        from src.tia_online_service import DownloadNotDispatched, DownloadUnverified

        self.call("status")
        apply = Mock(side_effect=[
            DownloadNotDispatched("Online status timed out"),
            DownloadUnverified("The operation is not permitted in online mode.", "DOWNLOAD.PROVIDER_ONLINE"),
        ])
        api = TiaApiFacade(NS(download_apply=apply))
        self.handler.side_effect = lambda name, args: api.api_download_apply(**args)
        first = self.call("download_apply")
        self.assertEqual(first["status"], "blocked")
        self.assertEqual(self.session.last_change["state"], "failed")
        self.assertEqual(self.session.last_change["dispatch"], "not_dispatched")
        self.assertIsNone(self.session.recovery)
        self.call("download_apply")
        self.assertEqual(self.session.recovery["state"], "unknown")
        self.assertEqual(self.session.recovery["dispatch"], "dispatched")
        self.assertEqual(self.session.recovery["error_code"], "DOWNLOAD.PROVIDER_ONLINE")
        self.session = SharedSession(self.manager, self.services, self.root)
        self.assertEqual(self.call("download_apply")["error"]["code"], "SESSION.REVIEW_REQUIRED")
        self.assertEqual(self.call("online_disconnect")["error"]["code"], "SESSION.REVIEW_REQUIRED")
        self.assertEqual(apply.call_count, 2)

    def test_pending_event_keeps_readonly_preview_and_blocks_apply_after_restart(self):
        old = dict(event_id="previous", tool="superplc_download_apply", state="unknown")
        atomic_json(self.session.journal, old)
        self.session = SharedSession(self.manager, self.services, self.root)
        self.call("status")
        for state in ("Offline", "Online"):
            blockers = ["PRECONDITION.PLC_NOT_OFFLINE"] if state == "Online" else []
            preview = dict(online_state=state, target="test", can_apply=not blockers, blockers=blockers)
            self.handler.return_value = dict(ok=True, data=dict(result=preview))
            actual = self.call("download_preview")["data"]["result"]
            self.assertEqual((actual["online_state"], actual["target"]), (state, "test"))
            self.assertIs(actual["can_apply"], False)
            self.assertEqual(actual["blockers"], blockers + ["SESSION.REVIEW_REQUIRED"])
            self.assertEqual(actual["recovery_event_id"], old["event_id"])
            self.assertEqual(self.call("download_apply")["error"]["code"], "SESSION.REVIEW_REQUIRED")
        self.assertEqual(json.loads(self.session.journal.read_text()), old)
        self.assertEqual(self.handler.call_count, 3)

    def test_lost_response_not_replayed(self):
        with patch("src.mcp_broker.Endpoint") as cls:
            bridge = Bridge()
            cls.return_value.exchange.side_effect = BrokenPipeError("broken")
            r = bridge.dispatch({"method": "tools/call", "id": 1})
            self.assertEqual(r["error"]["code"], -32001)
            cls.return_value.exchange.assert_called_once()

    def test_real_sta_keeps_exclusion_after_client_timeout(self):
        entered, release = threading.Event(), threading.Event()
        marker = []

        def slow(name, args):
            marker.append(CLIENT.get())
            entered.set()
            release.wait(5)
            return {"ok": True}

        loop = MCPStdioLoop(None, slow, event_recorder=EventRecorder(enabled=False))
        loop._timeout_for_tool = lambda name: 0.15

        def invoke(client):
            token = CLIENT.set(client)
            try:
                return payload(loop._handle_tool_call(1, {"name": "test"}))
            finally:
                CLIENT.reset(token)

        try:
            with ThreadPoolExecutor(2) as pool:
                first = pool.submit(invoke, "one")
                self.assertTrue(entered.wait(2))
                self.assertEqual(invoke("two")["status"], "busy")
                pending = first.result(timeout=3)
                self.assertEqual(pending["status"], "timeout_pending")
                busy = invoke("two")
                self.assertEqual(busy["active_event_id"], pending["event_id"])
                self.assertTrue(loop._health_snapshot()["active_operation"]["active"])
                self.assertEqual(marker, ["one"])
                release.set()
                loop._executor.submit(lambda: None).result(timeout=3)
                self.assertTrue(invoke("two")["ok"])
                self.assertEqual(marker, ["one", "two"])
        finally:
            release.set()
            loop._executor.shutdown()

    def plan(self):
        project = self.root / "example.ap20"
        project.touch()
        state = dict(target=identity(os.getpid()), wait_for=[], plc="PLC", project_file=str(project), state="waiting")
        atomic_json(self.root / "handover.json", state)
        return Handover(self.root)

    def test_wait_for_old_clients_then_exact_attachment_once(self):
        task = self.plan()
        task.state["wait_for"] = [identity(os.getpid())]
        self.assertFalse(task.ready())
        self.assertTrue(task.blocks("superplc_connect", {"target_pid": os.getpid()}))
        self.assertTrue(task.blocks("superplc_open_project", {"project_path": task.state["project_file"]}))
        task.state["wait_for"] = []
        self.manager.portal = None

        def attach(name, args):
            if name == "superplc_scan_processes":
                return {"ok": True, "data": {"processes": [{"pid": os.getpid()}]}}
            if name == "superplc_connect":
                self.assertEqual(args, {"target_pid": os.getpid(), "target_plc_name": "PLC"})
                self.process.Id = os.getpid()
                self.manager.portal = NS(GetCurrentProcess=lambda: self.process)
                self.manager.project.Path = task.state["project_file"]
            return {"ok": True}

        self.handler.side_effect = attach
        task.attach(self.session)
        self.assertEqual(task.state["state"], "attached")
        Handover(self.root).attach(self.session)
        self.assertEqual(self.handler.call_count, 3)

    def test_reused_pid_or_interrupted_attach_never_replayed(self):
        task = self.plan()
        task.state["target"]["birth_ms"] -= 1
        self.assertFalse(task.ready())
        self.assertEqual(task.state["state"], "expired")
        self.assertFalse(matches_project("other.ap20", task.state["project_file"]))
        self.plan().finish("attaching")
        self.assertEqual(Handover(self.root).state["state"], "interrupted")
        self.handler.assert_not_called()


class ProcessTests(unittest.TestCase):
    def test_concurrent_bridges_share_service_survive_eof_and_restart(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
            "LOCALAPPDATA": directory, "SUPERPLC_EVENT_LOG_DIR": str(Path(directory) / "logs"),
            "PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8",
        }):
            endpoint = Endpoint()

            def bridge(index):
                def rpc(method, **params):
                    return json.dumps(dict(jsonrpc="2.0", method=method, params=params, id=index)) + "\n"
                lines = rpc("initialize") + rpc("tools/list") + rpc("tools/call", name="superplc_service_health")
                r = subprocess.run(CMD + ["--stdio"], cwd=ROOT, input=lines, capture_output=True,
                                   encoding="utf-8", timeout=45, check=True)
                hello, tools, health = map(json.loads, r.stdout.splitlines())
                self.assertEqual(hello["id"], index)
                self.assertIn("superplc_status", {t["name"] for t in tools["result"]["tools"]})
                info = payload(health)
                self.assertEqual(info["sta_worker"]["apartment_state"], "STA")
                self.assertEqual(health["id"], index)
                return info["service"]

            def stop():
                for _ in range(50):
                    reply = endpoint.exchange({"control": "stop"}, start=False, timeout=3)
                    if reply["ok"]:
                        break
                    time.sleep(0.05)
                self.assertTrue(reply["ok"], reply)
                for _ in range(80):
                    handle = endpoint.lock("service")
                    if handle is not None:
                        handle.Close()
                        # The venv launcher can hold stderr briefly after the worker exits.
                        try:
                            log = win32file.CreateFile(str(endpoint.root / "service.log"),
                                                       win32con.GENERIC_READ, 0, None,
                                                       win32con.OPEN_EXISTING, 0, None)
                            log.Close()
                            return
                        except pywintypes.error as exc:
                            if exc.winerror != 32:
                                raise
                    time.sleep(0.05)
                self.fail("Test service did not stop")

            try:
                with ThreadPoolExecutor(5) as pool:
                    services = list(pool.map(bridge, range(5)))
                self.assertEqual(len({s["instance"] for s in services}), 1)
                self.assertEqual(bridge(1)["pid"], services[0]["pid"])
                self.assertIsNone(endpoint.lock("service"))
                stop()
                # Exit a throwaway worker inside a simulated write. The OS must
                # release its singleton lock and the next broker must fail closed.
                crash = """
import os
from types import SimpleNamespace as NS
from src.mcp.observability import bind_event
from src.mcp.tools import SuperPLCMCPTools
from src.mcp_broker import Endpoint
from src.mcp_session_guard import SharedSession
endpoint = Endpoint()
hold = endpoint.lock('service')
assert hold is not None
services = NS(tools=SuperPLCMCPTools(None), call_tool=lambda *args: os._exit(47))
session = SharedSession(NS(portal=None), services, endpoint.root)
with bind_event('offline-crash-test'):
    session.call('superplc_change_transaction', {'dry_run': False})
"""
                interrupted = subprocess.run([sys.executable, "-B", "-c", crash], cwd=ROOT,
                                             capture_output=True, timeout=12)
                self.assertEqual(interrupted.returncode, 47, interrupted.stderr)
                next_service = bridge(2)
                self.assertNotEqual(next_service["instance"], services[0]["instance"])
                self.assertEqual(next_service["recovery_required"]["event_id"], "offline-crash-test")
                self.assertFalse(endpoint.exchange({"control": "resolve", "event_id": "wrong"}, start=False)["ok"])
                self.assertTrue(endpoint.exchange({"control": "resolve", "event_id": "offline-crash-test"},
                                                  start=False)["ok"])
                self.assertIsNone(bridge(3)["recovery_required"])
            finally:
                probe = endpoint.lock("service")
                if probe is None:
                    stop()
                else:
                    probe.Close()
