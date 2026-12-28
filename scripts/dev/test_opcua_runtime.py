from __future__ import annotations

import asyncio
import os
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from asyncua import Server, ua

from src.device_guard import Blocked
from src.opcua_runtime_service import OpcUaRuntimeService


class _LocalOpcUaServer:
    def __init__(self) -> None:
        self.endpoint = "opc.tcp://127.0.0.1:0/superplc/test/"
        self.loop = asyncio.new_event_loop()
        self.ready = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.server = None
        self.variable = None
        self.namespace_index = None

    def _run(self) -> None:
        asyncio.set_event_loop(self.loop)
        self.loop.run_until_complete(self._start())
        self.ready.set()
        self.loop.run_forever()

    async def _start(self) -> None:
        self.server = Server()
        await self.server.init()
        self.server.set_endpoint(self.endpoint)
        self.namespace_index = await self.server.register_namespace("urn:superplc:test")
        device = await self.server.nodes.objects.add_object(
            self.namespace_index, "TestDevice"
        )
        self.variable = await device.add_variable(
            ua.NodeId("Counter", self.namespace_index), "Counter", 1
        )
        await self.variable.set_writable()
        await self.server.start()
        self.endpoint = f"opc.tcp://127.0.0.1:{self.server.bserver.port}/superplc/test/"

    def start(self) -> None:
        self.thread.start()
        if not self.ready.wait(10):
            raise TimeoutError("Local OPC UA server did not start.")

    def write(self, value: int) -> None:
        asyncio.run_coroutine_threadsafe(
            self.variable.write_value(value), self.loop
        ).result(5)

    def close(self) -> None:
        if self.server is not None:
            asyncio.run_coroutine_threadsafe(self.server.stop(), self.loop).result(5)
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(5)
        if not self.thread.is_alive():
            self.loop.close()


class OpcUaRuntimeIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server = _LocalOpcUaServer()
        cls.server.start()
        cls.node_id = f"ns={cls.server.namespace_index};s=Counter"

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.close()

    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        with patch.dict(os.environ, {"LOCALAPPDATA": temp.name}):
            self.service = OpcUaRuntimeService()

    def tearDown(self) -> None:
        self.service.close()

    @patch("src.device_guard._backend")
    def test_end_to_end_read_subscribe_and_controlled_write(self, backend):
        endpoints = self.service.endpoints(self.server.endpoint)
        self.assertGreaterEqual(len(endpoints["endpoints"]), 1)

        status = self.service.connect(
            endpoint_url=self.server.endpoint,
            allow_insecure=True,
            write_allowlist=[
                {
                    "node_id": self.node_id,
                    "data_type": "int",
                    "min": 0,
                    "max": 100,
                }
            ],
        )
        self.assertTrue(status["connected"])
        self.assertFalse(status["connecting"])
        self.assertEqual(self.service.read(self.node_id)["value"], 1)

        subscription = self.service.subscribe(
            node_ids=[self.node_id],
            publishing_interval_ms=100,
            sampling_interval_ms=50,
            max_events=100,
        )
        self.server.write(2)
        time.sleep(0.4)
        events = self.service.poll(subscription["subscription_id"])["events"]
        self.assertTrue(any(event.get("value") == 2 for event in events))

        owner = backend.return_value
        denied = self.service.write_preview(node_id=self.node_id, value=3)
        owner.require_owner.side_effect = PermissionError("owner denied")
        with self.assertRaisesRegex(Blocked, "owner denied"):
            self.service.write_apply(write_token=denied["write_token"], confirmation="WRITE_OPCUA_VALUE")
        owner.finish.assert_not_called()
        self.assertEqual(self.service.read(self.node_id)["value"], 2)

        owner.require_owner.side_effect = None
        owner.require_owner.return_value = "local-opcua"
        preview = self.service.write_preview(node_id=self.node_id, value=3)
        result = self.service.write_apply(
            write_token=preview["write_token"],
            confirmation="WRITE_OPCUA_VALUE",
        )
        self.assertEqual(result["result"]["value"], 3)
        self.assertEqual(result["owner_event"], "local-opcua")
        with self.assertRaises(Blocked):
            self.service.write_apply(
                write_token=preview["write_token"],
                confirmation="WRITE_OPCUA_VALUE",
            )
        self.assertEqual(owner.require_owner.call_count, 2)
        owner.finish.assert_called_once_with("local-opcua", "verified",
                                            {"tool": "superplc_opcua_write_apply", "readback": 3})

        self.service.unsubscribe(subscription["subscription_id"])
        self.assertFalse(self.service.disconnect()["connected"])

    def test_insecure_connection_requires_explicit_opt_in(self):
        with self.assertRaisesRegex(RuntimeError, "allow_insecure"):
            self.service.connect(endpoint_url=self.server.endpoint)

    def test_write_requires_allowlist_and_confirmation(self):
        self.service.connect(endpoint_url=self.server.endpoint, allow_insecure=True)
        with self.assertRaises(PermissionError):
            self.service.write_preview(node_id=self.node_id, value=5)


if __name__ == "__main__":
    unittest.main()
