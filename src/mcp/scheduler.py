"""A single STA plus isolated read-only transports. No automatic retry or write queue."""

from __future__ import annotations
import contextvars
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from threading import RLock
import time

from src.mcp.errors import classify_error
from src.mcp.jobs import Jobs
from src.mcp_session_guard import CLIENT, failure
from src.mcp.webapi import WEB_READS

# Protocol reads never access Openness. All transport changes remain exclusive.
RUNTIME = {
    "superplc_" + p + "_" + op: p for p in ("s7", "opcua") for op in ("read", "read_many", "status", "poll")
}
RUNTIME.update(dict.fromkeys(WEB_READS, "webapi"))
ENGINEERING = frozenset(
    "superplc_" + op
    for op in (
        "session",
        "status",
        "online_status",
        "online_configuration",
        "read_block",
        "read_tag_table",
        "project_tree",
        "xref",
        "resolve",
        "inspect",
        "batch",
        "hmi_list_screens",
        "hmi_list_tags",
        "watch_table_list",
        "hmi_status",
        "hmi_list",
        "hw_read_device",
        "hw_read_module_addresses",
    )
)
LOCAL = dict.fromkeys(("superplc_vci_dirty_files", "superplc_lad_read",
                       "superplc_lad_compare", "superplc_lad_validate"), "local")
ASYNC_READ = ENGINEERING | RUNTIME.keys() | LOCAL.keys() | {"superplc_snapshot"}
# Offline compilation may coexist with independent read-only transports.
OVERLAP = ASYNC_READ | {"superplc_compile", "superplc_hmi_compile", "superplc_vci_compare_workspace"}


@dataclass
class Work:
    key: str
    tool: str
    args: dict
    lane: str
    context: contextvars.Context
    promise: Future
    created: float
    priority: int
    deferred: bool
    timeout_seconds: float
    generation: object


class Scheduler:
    def __init__(self, sta, invoke, generation=lambda: None):
        self.workers = {
            "tia": sta,
            **{lane: ThreadPoolExecutor(1, "plc-" + lane) for lane in ("s7", "opcua", "webapi", "local")},
        }
        self.invoke, self.generation = invoke, generation
        self.lock = RLock()
        self.running, self.pending = {}, []
        self.jobs = Jobs()

    def _compatible(self, lane, tool):
        return not self.running or (
            lane not in self.running
            and tool in OVERLAP
            and all(w.tool in OVERLAP for w in self.running.values())
        )

    def snapshot(self):
        with self.lock:
            now = time.monotonic()
            active = [
                dict(tool=w.tool, event_id=w.key, lane=w.lane, active_for_seconds=round(now - w.created, 1))
                for w in self.running.values()
            ]
            first = next((a for a in active if a["lane"] == "tia"), active[0] if active else {})
            return (
                dict(
                    active=bool(active or self.pending),
                    tool="",
                    event_id="",
                    active_for_seconds=0.0,
                    lanes=active,
                    queued=len(self.pending),
                )
                | first
            )

    def submit(self, key, tool, args, *, deferred=False, background=False, timeout_seconds=120):
        if deferred and tool not in ASYNC_READ:
            raise ValueError("Only listed reads can be submitted asynchronously")
        lane = RUNTIME.get(tool, LOCAL.get(tool, "tia"))
        if tool == "superplc_snapshot":
            lane = args.get("protocol")
            if lane not in ("s7", "opcua", "webapi"):
                raise ValueError("Invalid protocol")
        with self.lock:
            ready = self._compatible(lane, tool)
            if not ready and (
                not deferred
                or tool not in ASYNC_READ
                or len(self.pending) >= 16
                or any(w.tool not in OVERLAP for w in self.running.values())
            ):
                current = self.running.get(lane) or next(iter(self.running.values()))
                return None, dict(
                    ok=False,
                    status="busy",
                    active_tool=current.tool,
                    active_event_id=current.key,
                    active_for_seconds=round(time.monotonic() - current.created, 1),
                    message="SuperPLC busy. Check the original event. Never replay a pending write.",
                )
            w = Work(
                key,
                tool,
                args,
                lane,
                contextvars.copy_context(),
                Future(),
                time.monotonic(),
                int(background),
                deferred,
                timeout_seconds,
                self.generation(),
            )
            self.jobs.begin(key, tool, CLIENT.get(), lane)
            if ready:
                self._start(w)
            else:
                self.pending.append(w)
            return w.promise, None

    def _start(self, w):
        self.running[w.lane] = w
        try:
            self.workers[w.lane].submit(w.context.run, self._execute, w)
        except Exception as exc:
            self.running.pop(w.lane)
            self.jobs.finish(w.key, {"ok": False, "error": classify_error(exc, tool_name=w.tool).to_dict()})
            w.promise.set_exception(exc)
            self._drain()

    def _drain(self):
        # Stable priority. A background job ages into the interactive tier.
        now = time.monotonic()
        for w in sorted(self.pending, key=lambda x: x.priority if now - x.created < 5 else 0):
            if w in self.pending and self._compatible(w.lane, w.tool):
                self.pending.remove(w)
                self._start(w)

    def _execute(self, w):
        exception = None
        try:
            with self.jobs.executing(w.key):
                if w.deferred and (w.generation != self.generation() or time.monotonic() - w.created > 30):
                    result = failure("SESSION.STALE_REQUEST", "Queued read expired or the target changed.")
                else:
                    result = self.invoke(w.key, w.tool, w.args)
        except BaseException as exc:
            exception = exc
            result = dict(ok=False, error=classify_error(exc, tool_name=w.tool).to_dict())
        try:
            self.jobs.finish(
                w.key,
                result if isinstance(result, dict) else {"ok": True},
                retain=w.tool in ASYNC_READ
                and (w.deferred or time.monotonic() - w.created >= w.timeout_seconds),
            )
        finally:
            with self.lock:
                self.running.pop(w.lane)
                self._drain()
            if exception is None:
                w.promise.set_result(result)
            else:
                w.promise.set_exception(exception)

    def close(self):
        for lane in ("s7", "opcua", "webapi", "local"):
            self.workers[lane].shutdown()
