from __future__ import annotations

import json
import time
import unittest

from src.mcp.observability import EventRecorder
from src.mcp_stdio import MCPStdioLoop


class _Protocol:
    def handle(self, request):
        return None


class MCPStdioResilienceTests(unittest.TestCase):
    def test_repairs_raw_windows_and_chinese_vci_paths_without_control_characters(self):
        loop = MCPStdioLoop(
            _Protocol(), lambda name, arguments: {"ok": True}, event_recorder=EventRecorder(enabled=False)
        )
        raw = (
            r'{"jsonrpc":"2.0","id":1,"params":{"arguments":{'
            r'"local_path":"C:\Work\PLC\projects\DEMO02",'
            r'"relative_workspace_path":"\PLC\程序块\10_IO Phy\I_Phy_DB.xml"}}}'
        )

        repaired = loop._repair_invalid_json_escapes(raw)
        payload = json.loads(repaired)
        arguments = payload["params"]["arguments"]

        self.assertEqual(arguments["local_path"], r"C:\Work\PLC\projects\DEMO02")
        self.assertEqual(arguments["relative_workspace_path"], r"\PLC\程序块\10_IO Phy\I_Phy_DB.xml")
        self.assertNotIn("\f", arguments["local_path"])
        self.assertNotIn("\t", arguments["local_path"])
        loop._executor.shutdown()

    def test_tia_tool_executor_is_sta_for_openness_callbacks(self):
        loop = MCPStdioLoop(
            _Protocol(), lambda name, arguments: {"ok": True}, event_recorder=EventRecorder(enabled=False)
        )
        try:
            self.assertEqual("STA", loop._executor.apartment_state)
            future = loop._executor.submit(
                lambda: __import__("System").Threading.Thread.CurrentThread.GetApartmentState().ToString()
            )
            self.assertEqual("STA", future.result(timeout=2))
        finally:
            loop._executor.shutdown()

    def test_timeout_keeps_active_operation_busy_until_worker_finishes(self):
        calls = []

        def handler(name, arguments):
            calls.append(name)
            if name == "slow":
                time.sleep(0.15)
            return {"ok": True, "name": name}

        loop = MCPStdioLoop(
            _Protocol(), handler, tool_timeout_seconds=0.03, event_recorder=EventRecorder(enabled=False)
        )
        first = loop._handle_tool_call(1, {"name": "slow", "arguments": {}})
        second = loop._handle_tool_call(2, {"name": "next", "arguments": {}})

        self.assertTrue(first["result"]["isError"])
        busy = json.loads(second["result"]["content"][0]["text"])
        self.assertEqual(busy["status"], "busy")
        self.assertEqual(busy["active_tool"], "slow")
        self.assertEqual(calls, ["slow"])

        time.sleep(0.18)
        third = loop._handle_tool_call(3, {"name": "next", "arguments": {}})
        self.assertFalse(third["result"]["isError"])
        self.assertEqual(calls, ["slow", "next"])
        loop._executor.shutdown()

    def test_health_reports_worker_and_active_operation(self):
        loop = MCPStdioLoop(
            _Protocol(), lambda name, arguments: {"ok": True}, event_recorder=EventRecorder(enabled=False)
        )
        try:
            response = loop._dispatch({"jsonrpc": "2.0", "id": 1, "method": "health"})
            health = response["result"]
            self.assertTrue(health["ok"])
            self.assertTrue(health["sta_worker"]["alive"])
            self.assertEqual("STA", health["sta_worker"]["apartment_state"])
            self.assertFalse(health["active_operation"]["active"])
        finally:
            loop._executor.shutdown()


if __name__ == "__main__":
    unittest.main()
