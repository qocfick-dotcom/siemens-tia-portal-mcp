"""Offline contracts for the singleton broker. No connection to an engineering target."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace as NS
from unittest.mock import Mock
import unittest

from src.mcp.scheduler import Scheduler, ASYNC_READ
from src.mcp.queries import SCHEMAS, validate, handle_query, snapshot
from src.mcp.tools import READ_ONLY_TOOLS
from src.mcp.jobs import Jobs
from src.mcp_session_guard import CLIENT
from src.tia_project_service import TiaProjectService


class SchedulerTests(unittest.TestCase):
    def setUp(self):
        self.ready = Event()
        self.release = Event()
        self.ran = []
        self.gen = 1
        self.pool = ThreadPoolExecutor(1)
        self.s = Scheduler(self.pool, self.invoke, lambda: self.gen)
        self.addCleanup(self.pool.shutdown)
        self.addCleanup(self.s.close)
        self.addCleanup(self.release.set)
        token = CLIENT.set("a")
        self.addCleanup(CLIENT.reset, token)

    def invoke(self, key, tool, args):
        self.ran.append(key)
        if key == "first":
            self.ready.set()
            self.release.wait(4)
        if key == "crash":
            raise ValueError("invalid")
        return dict(ok=True, sample=key)

    def start(self, name="read_block"):
        first, busy = self.s.submit("first", "superplc_" + name, {})
        self.assertIsNone(busy)
        self.assertTrue(self.ready.wait(2))
        return first

    def test_read_lanes_and_write_exclusion(self):
        first = self.start("compile")
        for protocol in ("s7", "opcua"):
            f, _ = self.s.submit(protocol, "superplc_" + protocol + "_read_many", {})
            self.assertTrue(f.result(1)["ok"])
        for name in (
            "s7_connect",
            "s7_catalog_build_project",
            "s7_write_apply",
            "opcua_disconnect",
            "download_apply",
        ):
            f, busy = self.s.submit(name, "superplc_" + name, {})
            self.assertIsNone(f)
            self.assertEqual(busy["active_event_id"], "first")
        self.release.set()
        first.result(2)
        self.assertFalse(self.s.snapshot()["active"])

    def test_no_work_queued_behind_change(self):
        self.start("change_transaction")
        for name in ("s7_read", "opcua_status", "read_block"):
            f, busy = self.s.submit(name, "superplc_" + name, {}, deferred=True)
            self.assertIsNone(f)
        self.assertFalse(self.s.pending)
        with self.assertRaises(ValueError):
            self.s.submit("write", "superplc_open_project", {}, deferred=True)

    def test_priority_and_receipt_ownership(self):
        self.start()
        low, _ = self.s.submit("low", "superplc_resolve", {}, deferred=True, background=True)
        high, _ = self.s.submit("high", "superplc_online_status", {}, deferred=True)
        self.assertEqual(self.s.snapshot()["queued"], 2)
        self.release.set()
        self.assertTrue(low.result(2)["ok"])
        self.assertTrue(high.result(2)["ok"])
        self.assertEqual(self.ran, ["first", "high", "low"])
        self.assertEqual(self.s.jobs.query("low", "a")["result"]["sample"], "low")
        self.assertNotIn("result", self.s.jobs.query("low", "b"))
        self.assertNotIn("payload", str(self.s.jobs.events(0, 0)))

    def test_stale_queue_rejected_once(self):
        self.start()
        f, _ = self.s.submit("old", "superplc_resolve", {}, deferred=True)
        self.gen += 1
        self.release.set()
        self.assertEqual(f.result(2)["error"]["code"], "SESSION.STALE_REQUEST")
        self.assertEqual(self.ran, ["first"])

    def test_error_releases_lane(self):
        f, _ = self.s.submit("crash", "superplc_read_block", {})
        with self.assertRaises(ValueError):
            f.result(2)
        self.assertFalse(self.s.snapshot()["active"])
        self.assertEqual(self.s.jobs.query("crash", "a")["state"], "failed")

    def test_retention_bounded(self):
        jobs = Jobs()
        for i in range(300):
            jobs.begin(i, "query", "owner", "tia")
            jobs.finish(i, {"ok": True})
        self.assertIsNone(jobs.query(0, "owner"))
        self.assertTrue(jobs.events(0, 0)["reset"])
        self.assertLessEqual(len(jobs.entries), 256)


class QueryContracts(unittest.TestCase):
    def test_allowlists(self):
        self.assertFalse(ASYNC_READ - set(SCHEMAS) - READ_ONLY_TOOLS)
        for name in (
            "compile",
            "change_transaction",
            "s7_write_apply",
            "close_project",
            "download_apply",
            "hmi_save_project",
        ):
            step = dict(tool="superplc_" + name)
            with self.assertRaises(ValueError):
                validate(step, SCHEMAS["superplc_submit"])
            with self.assertRaises(ValueError):
                validate(dict(steps=[step]), SCHEMAS["superplc_batch"])
        with self.assertRaises(ValueError):
            validate(dict(steps=[dict(tool="superplc_batch")]), SCHEMAS["superplc_batch"])
        with self.assertRaises(ValueError):
            validate(dict(wait_ms=True, event_id="a"), SCHEMAS["superplc_job"])

    def test_request_scoped_lookup_and_invalidation(self):
        class Collection(list):
            def Find(self, name):
                return next((item for item in self if item.Name == name), None)

        x, y = NS(Name="X"), NS(Name="Y")
        a = NS(Name="A", Groups=Collection(), Blocks=Collection([x, y]))
        b = NS(Name="B", Groups=Collection(), Blocks=Collection())
        root = NS(Name="Root", Groups=Collection([a, b]), Blocks=Collection())
        service = TiaProjectService(NS(connected=True, plc_software=NS(BlockGroup=root)))
        self.assertIs(service._blocks_at(["X", "Y"])["Y"], y)
        self.assertEqual(service._block_paths["X"], ("A",))
        a.Blocks.clear()
        changed = NS(Name="X")
        b.Blocks.append(changed)
        self.assertIs(service._blocks_at(["X"])["X"], changed)
        service.invalidate_index()
        self.assertFalse(service._block_paths)
        with self.assertRaises(RuntimeError):
            service._blocks_at(["Y"])

    def test_tree_preview_stops_early(self):
        service = TiaProjectService(NS(connected=True, plc_software=NS(Name="P")))

        def iterator():
            yield NS(Name="A" * 200, Number=1, ProgrammingLanguage="LAD"), "test"
            raise AssertionError("enumerated beyond preview")

        service._iter_blocks = iterator
        self.assertEqual(len(service.get_project_tree(50)), 50)

    def test_batch_stops_on_failure(self):
        session = NS(
            handover=NS(blocks=lambda *_: False),
            manager=NS(portal=1),
            target={"pid": 1},
            _refresh_target=lambda: None,
            bound={"tia": {CLIENT.get()}},
            generation=lambda: ("a", 1),
            call=Mock(return_value=dict(ok=False, error="not found")),
        )
        step = dict(tool="superplc_online_status")
        reply = handle_query(session, "superplc_batch", dict(steps=[step, step]))
        self.assertFalse(reply["ok"])
        self.assertEqual(session.call.call_count, 1)

    def test_bad_quality_values_not_promoted(self):
        for protocol, row in (("s7", dict(quality="Bad")), ("opcua", dict(good=False))):
            row.update(ok=True, value=123)
            stub = NS(call=Mock(return_value=dict(ok=True, data=dict(result=dict(items=[row])))))
            result = snapshot(stub, protocol, ["a"])
            self.assertFalse(result["ok"])
            self.assertNotIn("value", result["data"]["result"]["items"][0])
            self.assertEqual(result["error"]["code"], "RUNTIME.BAD_QUALITY")
        stub = NS(call=Mock(return_value=dict(ok=True, data=dict(result=dict(items=[])))))
        self.assertFalse(snapshot(stub, "s7", ["missing"])["ok"])

    def test_close_save_failure_does_not_dispose(self):
        from src.tia_project_lifecycle_service import TiaProjectLifecycleService

        project = NS(Name="copy", Save=Mock(side_effect=RuntimeError("save failed")), Close=Mock())
        service = TiaProjectLifecycleService(NS(project=project, _owned_portal=True))
        service._dispose_portal = Mock()
        with self.assertLogs(level="ERROR"), self.assertRaises(RuntimeError):
            service.close_project(save=True)
        service._dispose_portal.assert_not_called()
        project.Close.assert_not_called()

    def test_events_can_be_drained_across_pages(self):
        jobs = Jobs()
        for i in range(130):
            jobs.begin(i, "query", "owner", "tia")
            jobs.finish(i, {"ok": True})
        cursor = 0
        events = []
        while True:
            data = jobs.events(cursor, 0)
            events.extend(data["events"])
            cursor = data["cursor"]
            if not data["has_more"]:
                break
        self.assertEqual(cursor, data["head"])
        self.assertEqual([e["sequence"] for e in events], list(range(1, 261)))

    def test_vci_index_preserves_exact_and_alias_selection(self):
        from pathlib import Path
        from src.tia_vci_service import TiaVciService

        service = TiaVciService.__new__(TiaVciService)
        service._relative_workspace_path = lambda p: p
        root = Path.cwd()
        keys = service._build_rel_filter(root, ["PLC/A/One.scl", "PLC/B/Two.xml"])
        for path in (
            "PLC/A/One.scl",
            "PLC_OP30/a/one.SCL",
            "PLC_OP30/B/Two.xml",
            "PLC/B/One.scl",
            "PLC/A/Other.scl",
        ):
            self.assertEqual(
                service._mapping_in_rel_filter(root, path, keys),
                service._mapping_in_rel_filter(root, path, set(keys)),
            )
