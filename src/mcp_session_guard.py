"""Policy applied on the broker's sole STA. Never copy or persist a TIA object."""
from __future__ import annotations

import contextvars
import json
import os
import time
import uuid
from pathlib import Path

from src.mcp.observability import current_event_id

CLIENT = contextvars.ContextVar("bridge_id", default="")
_SESSION_ACTIONS = {"superplc_status", "superplc_connect", "superplc_scan_processes"}
_RUNTIME = ("superplc_s7_", "superplc_opcua_")


def atomic_json(path: Path, data):
    temporary = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("x", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def foreign_sessions(process):
    """AttachedSessions is provided by TIA V20. Earlier versions may lack it."""
    sessions = getattr(process, "AttachedSessions", ())
    return sorted({int(s.ProcessId) for s in sessions if int(s.ProcessId) != os.getpid()})


def failure(code, message):
    return {"ok": False, "status": "blocked", "error": {
        "code": code, "message": message, "category": "session", "outcome": "no_side_effect",
    }, "data": {"error": message}}


def is_disposed(error):
    text = str(error).lower()
    return any(s in text for s in (
        "engineeringobjectdisposedexception", "access to a disposed object",
        "tia portal has either been disposed", "tia portal cannot be accessed because",
        "tia.object_disposed",
    ))


class SharedSession:
    def __init__(self, manager, services, root):
        from src.mcp_handover import Handover
        self.manager, self.services = manager, services
        manager.shared_broker = True
        self.handover = Handover(root)
        self.journal = root / "operation.json"
        self.recovery = None
        self.last_change = None
        if self.journal.exists():
            previous = json.loads(self.journal.read_text(encoding="utf-8"))
            if previous["state"] in ("running", "unknown"):
                self.recovery = previous
            else:
                self.last_change = previous
        self.instance = uuid.uuid4().hex
        self.bound = {"tia": set(), "s7": set(), "opcua": set()}
        self.runtime_active = set()
        self.target = None
        self.last_event = None
        self.last_reset = None
        self.epoch = 0

    def generation(self):
        return self.instance, self.epoch

    def _invalidate(self):
        self.epoch += 1
        project = getattr(self.manager, "_project_service", None)
        if project is not None and hasattr(project, "invalidate_index"):
            project.invalidate_index()


    def health(self):
        # Only immutable snapshots here. This path must work while Openness is blocked.
        return {"pid": os.getpid(), "instance": self.instance, "target": self.target, "generation": self.epoch,
                "runtime_active": sorted(self.runtime_active), "last_event": self.last_event, "last_change": self.last_change,
                "recovery_required": self.recovery, "last_reset": self.last_reset,
                "handover": self.handover.state}

    def has_connections(self):
        return self.manager.portal is not None or bool(self.runtime_active)

    def resolve(self, event_id):
        if not event_id or not self.recovery or self.recovery["event_id"] != event_id:
            return {"ok": False, "reason": "No matching unresolved event"}
        entry = dict(self.recovery, state="reviewed", reviewed_at=time.time())
        atomic_json(self.journal, entry)
        self.last_change, self.recovery = entry, None
        return {"ok": True, "reviewed": event_id}

    def _forget_stale(self):
        self._invalidate()
        self.bound["tia"].clear()
        self.target = None
        self.last_reset = {"event_id": current_event_id(), "reason": "TIA.OBJECT_DISPOSED"}
        # Release only our stale handles. Never close the project or start another portal.
        self.manager._lifecycle_service._dispose_portal()

    def _refresh_target(self, check_sessions=False):
        mgr = self.manager
        if mgr.portal is None:
            target = None
        else:
            process = mgr.portal.GetCurrentProcess()
            if process is None:
                # V20 can return null after a portal exit. Reuse the stale-session
                # cleanup path and abort this request before any dispatch.
                raise RuntimeError("TIA.OBJECT_DISPOSED: portal process no longer exists")
            mgr._current_connect_pid = int(process.Id)
            if check_sessions:
                foreign = foreign_sessions(process)
                if foreign:
                    return failure("SESSION.OTHER_CLIENT", f"Other Openness clients {foreign} on PID {process.Id}. No write.")
            target = {"pid": int(process.Id), "project": str(getattr(mgr.project, "Path", "") or ""),
                      "plc": str(mgr.plc_display_name or ""), "hmi": str(mgr.hmi_device_name or "")}
        if target != self.target:
            self._invalidate()
            self.bound["tia"].clear()
            self.target = target
        return None

    def _changing(self, name, args):
        spec = self.services.tools.get_tool_spec(name)
        if not spec or name in _SESSION_ACTIONS or name.endswith("_preview"):
            return False
        dry_run = spec.input_schema.get("properties", {}).get("dry_run")
        if dry_run is not None and args.get("dry_run", dry_run.get("default")) is True:
            return False
        return spec.danger_level != "low" or name.endswith(("_disconnect", "_save_project"))

    def _check_warmup(self, request):
        expected = dict(instance=self.instance, generation=self.epoch,
                        **{k:(self.target or {}).get(k) for k in ("pid","project","plc")})
        if (not self.target or not expected["plc"] or not expected["project"]
                or not isinstance(request, dict) or request != expected
                or type(request.get("generation")) is not int or type(request.get("pid")) is not int):
            return failure("SESSION.TARGET_CHANGED", "Offline preparation target or generation changed")
        if self.runtime_active:
            return failure("SESSION.RUNTIME_ACTIVE", "Disconnect runtime sessions before offline preparation")
        state = self.manager.online_status()
        if state.get("online_state") != "Offline" or state.get("plc_name") != expected["plc"]:
            return failure("SESSION.OFFLINE_REQUIRED", "Cannot verify offline target")

    def call(self, name, args):
        from src.mcp.queries import handle_query, QUERY_NAMES
        if name in QUERY_NAMES:
            return handle_query(self, name, args)
        event = {"tool": name, "event_id": current_event_id(), "started": time.time()}
        client = CLIENT.get()
        if name == "_handover" and client == "_internal":
            self.handover.attach(self)
            return {"ok": self.handover.state["state"] == "attached"}
        if self.handover.blocks(name, args):
            return failure("SESSION.LEGACY_ACTIVE", "Waiting for legacy clients to exit. Check superplc_service_health.")
        changing = self._changing(name, args)
        if changing and self.recovery:
            return failure("SESSION.REVIEW_REQUIRED", f"Reconcile prior event {self.recovery['event_id']} first.")
        scope = name.split("_")[1] if name.startswith(_RUNTIME) else "tia"
        from src.lad.local import SPECS as lad_local
        if name in lad_local or name == "superplc_vci_dirty_files":
            # Local-only diff never touches the portal, its handles or a device.
            return self.services.call_tool(name, args)
        if name == "superplc_s7_catalog_build_project":
            scope = "tia"
        binding = self.bound[scope]
        if scope == "tia":
            try:
                if self.manager.portal is not None:
                    denied = self._refresh_target(check_sessions=changing)
                    if denied:
                        return denied
            except Exception as exc:
                if is_disposed(exc):
                    self._forget_stale()
                raise
            if self.target and name not in _SESSION_ACTIONS and client not in binding:
                return failure("SESSION.TARGET_CHANGED", "Call superplc_status and verify the shared TIA target first.")
            if name == "superplc_open_project" and self.target and not args.get("force"):
                return failure("SESSION.ALREADY_OPEN", "A TIA session already exists. Check superplc_status.")
        elif name.endswith(("_read", "_read_many", "_poll", "_write_preview", "_write_apply", "_disconnect")) and client not in binding:
            return failure("SESSION.TARGET_CHANGED", f"Verify superplc_{scope}_status before controlling this connection.")

        if name in {"superplc_change_transaction", "superplc_import_blocks"} and "expected_target" in args:
            # Bind exactly the input that the client validated, before advancing
            # the shared generation. The tools layer still enforces Offline.
            expected = dict(instance=self.instance, generation=self.epoch,
                            **{k:(self.target or {}).get(k) for k in ("pid","project","plc")})
            target = args["expected_target"]
            if (not changing or not self.target or not expected["plc"] or not expected["project"]
                    or target != expected or type(target.get("generation")) is not int
                    or type(target.get("pid")) is not int or self.runtime_active):
                return failure("SESSION.TARGET_CHANGED","Offline transaction target or session changed")
            if (not args.get("expected_digest") or not args.get("relative_paths") or args.get("force")
                    or args.get("auto_detect") or not args.get("compile", True)
                    or not args.get("use_transaction", True)):
                return failure("SESSION.INVALID_PLAN","Expected an exact, content-bound normal sync")
            args = dict(args)
            args.pop("expected_target")
            args["require_all_changed"] = True
        if name == "superplc_compile" and "warmup_for" in args:
            denied = self._check_warmup(args["warmup_for"])
            if denied:
                return denied
        if changing:
            if scope == "tia":
                self._invalidate()
            event.update(target=self.target, state="running")
            atomic_json(self.journal, event)

        state = "unknown"
        try:
            from src.mcp.jobs import progress
            progress("dispatch")
            result = self.services.call_tool(name, args)
            ok = result.get("ok", True)
            if scope == "tia":
                if not ok and is_disposed(result):
                    self._forget_stale()
                    return result
                if name in _SESSION_ACTIONS or name in {
                    "superplc_open_project", "superplc_close_project", "superplc_retrieve_project",
                    "superplc_hmi_connect", "superplc_clone_project",
                }:
                    self._refresh_target()
                    if ok and self.target and name != "superplc_scan_processes":
                        binding.add(client)
            elif name.endswith(("_connect", "_disconnect")):
                binding.clear()
                if ok and name.endswith("_connect"):
                    self.runtime_active.add(scope)
                    binding.add(client)
                elif ok:
                    self.runtime_active.discard(scope)
            elif ok and name.endswith("_status"):
                binding.add(client)
            error = result.get("error") or {}
            outcome = error.get("outcome") if isinstance(error, dict) else None
            if ok:
                state = "succeeded"
            elif outcome not in ("pending", "unknown") and "timed out" not in str(error).lower():
                state = "failed"
            return result
        except Exception as exc:
            if scope == "tia" and is_disposed(exc):
                self._forget_stale()
            raise
        finally:
            finished = dict(event, state=state, finished=time.time())
            self.last_event = finished
            if changing:
                # If finalization fails, the durable running marker must still block new writes.
                self.recovery = event
                atomic_json(self.journal, finished)
                self.last_change = finished
                self.recovery = finished if state == "unknown" else None
