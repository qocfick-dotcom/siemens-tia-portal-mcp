"""OPC UA batch and event tests. No network or external endpoint required."""

import asyncio
import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from asyncua import Server, ua

from src.opcua_runtime_service import OpcUaRuntimeService


STAMP = datetime(2026, 1, 1, tzinfo=timezone.utc)


def value(data, status=ua.StatusCodes.Good):
    return ua.DataValue(
        Value=ua.Variant(data), StatusCode=ua.StatusCode(status),
        SourceTimestamp=STAMP, ServerTimestamp=STAMP,
    )


class LocalClient:
    def __init__(self):
        self.uaclient = SimpleNamespace(protocol=object())
        self.read_attributes = AsyncMock(side_effect=self._attributes)
        self.disconnect = AsyncMock()
        self.values = []

    def get_node(self, key):
        return SimpleNamespace(nodeid=ua.NodeId.from_string(key))

    async def _attributes(self, nodes, attr):
        if attr == ua.AttributeIds.Value:
            return self.values
        if attr == ua.AttributeIds.BrowseName:
            return [value(ua.QualifiedName("Status", 3)) for _ in nodes]
        if attr == ua.AttributeIds.DisplayName:
            return [value(ua.LocalizedText("状态")) for _ in nodes]
        raise AssertionError(attr)


class OPCUABatchTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        with patch.dict(os.environ, LOCALAPPDATA=folder.name):
            self.service = OpcUaRuntimeService()
        self.addCleanup(self.service.close)
        self.client = self.service._client = LocalClient()
        self.service._connected = True

    def test_batch_uses_attribute_requests_and_only_caches_names(self):
        self.client.values = [value(0), value(False), value(ua.LocalizedText("报警"))]
        keys = ["i=11", "i=12", "i=13"]
        result = self.service.read_many(keys)
        self.assertEqual(self.client.read_attributes.await_count, 3)
        self.assertEqual(len(self.client.read_attributes.await_args_list[0].args[0]), 3)
        self.assertEqual(result["items"][0]["value"], 0)
        self.assertIs(result["items"][1]["value"], False)
        self.assertEqual(result["items"][2]["value"]["Text"], "报警")
        self.assertEqual(result["items"][0]["display_name"], "状态")
        self.assertEqual(result["items"][0]["source_timestamp"], STAMP.isoformat())
        self.assertEqual(result["items"][0]["server_timestamp"], STAMP.isoformat())
        json.dumps(result)
        self.client.values = [value(123)]
        self.assertEqual(self.service.read("i=12")["value"], 123)
        self.assertEqual(self.client.read_attributes.await_count, 4)
        self.client.uaclient.protocol = object()
        self.service.read("i=12")
        self.assertEqual(self.client.read_attributes.await_count, 7)

    def test_bad_values_filtered_without_losing_order_or_good_items(self):
        self.client.values = [value(81, ua.StatusCodes.BadUserAccessDenied),
                              value(82, ua.StatusCodes.Uncertain), value([1, 2])]
        result = self.service.read_many(["i=11", "invalid", "i=12", "i=13"])
        self.assertEqual(result["count"], 4)
        for item in result["items"][:3]:
            self.assertFalse(item["ok"])
            self.assertFalse(item["good"])
            self.assertNotIn("value", item)
        self.assertEqual(result["items"][0]["error"], "BadUserAccessDenied")
        self.assertEqual(result["items"][3]["value"], [1, 2])

    def test_rejects_short_or_cross_session_response(self):
        self.client.values = [value(123)]
        with self.assertRaisesRegex(RuntimeError, "length mismatch"):
            self.service.read_many(["i=11", "i=12"])

        async def stale_response(nodes, attr):
            self.client.uaclient.protocol = object()
            return [value(1)]

        self.client.read_attributes.side_effect = stale_response
        with self.assertRaisesRegex(RuntimeError, "session changed"):
            self.service.read_many(["i=11"])
        with self.assertRaises(ValueError):
            self.service.read_many(["i=11"] * 501)

    def test_rejected_event_subscription_is_removed(self):
        self.client.create_subscription = AsyncMock()
        sub = self.client.create_subscription.return_value
        sub.subscribe_alarms_and_conditions.side_effect = PermissionError("rejected")
        with self.assertRaises(PermissionError):
            self.service.subscribe_alarms()
        sub.delete.assert_awaited_once()
        self.assertEqual(self.service.status()["subscriptions"], 0)
        with self.assertRaises(ValueError):
            self.service.subscribe_alarms(queue_size=0)

    def test_in_memory_event_poll_and_unsubscribe(self):
        # The asyncua in-memory address space never starts a TCP listener.
        server = Server()
        call = self.service._loop.call
        call(server.init())
        try:
            generator = call(server.get_event_generator())
            self.client.get_node = server.get_node
            self.client.create_subscription = server.create_subscription
            result = self.service.subscribe_alarms(publishing_interval_ms=50)
            self.assertTrue(result["future_events_only"])
            key = result["subscription_id"]
            call(generator.trigger(message="Test alert"))

            async def received():
                for _ in range(60):
                    batch = self.service.poll(key)
                    if batch["count"]:
                        return batch["events"][0]
                    await asyncio.sleep(0.02)
                self.fail("No event received")

            event = call(received())
            self.assertEqual(event["event"], "opcua_event")
            self.assertEqual(event["fields"]["Message"]["Text"], "Test alert")
            self.assertEqual(self.service.poll(key, event["sequence"])["count"], 0)
            self.assertTrue(self.service.unsubscribe(key)["removed"])
            self.assertEqual(self.service.status()["subscriptions"], 0)
        finally:
            call(server.stop())
