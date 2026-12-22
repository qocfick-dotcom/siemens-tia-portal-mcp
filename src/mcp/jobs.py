"""Bounded in-memory result receipts. Only plain JSON is exposed outside a worker."""

from __future__ import annotations
import contextvars
import json
import time
import threading
from collections import OrderedDict, deque
from contextlib import contextmanager

_phase = contextvars.ContextVar("superplc_job_progress", default=None)


def progress(stage):
    publish = _phase.get()
    if publish:
        publish(stage)


class Jobs:
    # Event journal on disk remains the recovery authority for mutations.
    def __init__(self):
        self.lock = threading.Condition()
        self.entries = OrderedDict()
        self.changes = deque(maxlen=512)
        self.seq = 0
        self.bytes = 0

    def _publish(self, job):
        self.seq += 1
        job["sequence"] = self.seq
        self.changes.append({k: v for k, v in job.items() if k not in ("payload", "owner", "tick")})
        self.lock.notify_all()

    def begin(self, key, tool, owner, lane):
        with self.lock:
            j = dict(
                event_id=key,
                tool=tool,
                owner=owner,
                lane=lane,
                state="queued",
                submitted=time.time(),
                tick=time.monotonic(),
                stage="admitted",
            )
            self.entries[key] = j
            self._publish(j)

    def stage(self, key, stage):
        with self.lock:
            j = self.entries[key]
            j.update(state="running", stage=stage, elapsed_ms=round((time.monotonic() - j["tick"]) * 1000, 2))
            j.setdefault("started", time.time())
            j.setdefault("queue_ms", round(1000 * (time.monotonic() - j["tick"]), 2))
            self._publish(j)

    @contextmanager
    def executing(self, key):
        token = _phase.set(lambda stage: self.stage(key, stage))
        self.stage(key, "executing")
        try:
            yield
        finally:
            _phase.reset(token)

    def finish(self, key, result, retain=False):
        # Never cache tokens or write results. Visibility of read content is per bridge.
        packed = b""
        if retain:
            try:
                packed = json.dumps(result, ensure_ascii=True, default=str).encode("ascii")
            except (TypeError, ValueError, RecursionError):
                pass
        with self.lock:
            j = self.entries[key]
            err = result.get("error") or {}
            outcome = err.get("outcome") if isinstance(err, dict) else None
            state = (
                "succeeded"
                if result.get("ok", True)
                else ("unknown" if outcome in ("unknown", "pending") else "failed")
            )
            elapsed = round(1000 * (time.monotonic() - j["tick"]), 2)
            j.update(
                state=state,
                stage="finished",
                finished=time.time(),
                duration_ms=elapsed,
                elapsed_ms=elapsed,
                execution_ms=round(elapsed - j.get("queue_ms", 0), 2),
            )
            if isinstance(err, dict) and err.get("code"):
                j["error_code"] = err["code"]
            if packed and len(packed) <= 4 * 1024 * 1024:
                j["payload"] = packed
                self.bytes += len(packed)
            self._publish(j)
            if len(self.entries) <= 256 and self.bytes <= 16 * 1024 * 1024:
                return
            for event, row in list(self.entries.items()):
                if len(self.entries) <= 256 and self.bytes <= 16 * 1024 * 1024:
                    break
                if "finished" in row:
                    self.bytes -= len(row.get("payload", b""))
                    del self.entries[event]

    def query(self, key, owner, wait_ms=0):
        with self.lock:
            self.lock.wait_for(
                lambda: key not in self.entries or "finished" in self.entries[key], wait_ms / 1000
            )
            j = self.entries.get(key)
            if not j:
                return None
            info = {k: v for k, v in j.items() if k not in ("payload", "owner", "tick")}
            packed = j.get("payload") if j["owner"] == owner else None
        if packed:
            info["result"] = json.loads(packed)
        return info

    def events(self, after, wait_ms):
        with self.lock:
            self.lock.wait_for(lambda: self.seq != after, wait_ms / 1000)
            reset = after > self.seq or bool(self.changes and after < self.changes[0]["sequence"] - 1)
            rows = [r for r in self.changes if reset or r["sequence"] > after][:96]
            cursor = rows[-1]["sequence"] if rows else self.seq
            return dict(events=rows, cursor=cursor, head=self.seq, has_more=cursor < self.seq, reset=reset)
