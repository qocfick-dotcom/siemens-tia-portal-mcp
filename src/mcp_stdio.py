from __future__ import annotations

import json
import os
import queue
import re
import sys
import threading
import time
import traceback
from concurrent.futures import Future, TimeoutError
from typing import Any, Dict, Optional

from src.mcp.scheduler import Scheduler
from src.mcp.webapi import WEB_CHANGES
from src.mcp.errors import ErrorDescriptor, classify_error
from src.mcp.observability import EventRecorder, bind_event, get_event_recorder


class StaSingleThreadExecutor:
    """A single CLR STA thread for all TIA Openness object access and callbacks."""

    def __init__(self, thread_name: str = "superplc-mcp-tia-sta"):
        import clr  # noqa: F401 - initializes pythonnet before importing System
        from System.Threading import ApartmentState, Thread, ThreadStart

        self._queue = queue.Queue()
        self._closed = False
        self._thread = Thread(ThreadStart(self._worker))
        self._thread.Name = thread_name
        self._thread.IsBackground = True
        self._thread.SetApartmentState(ApartmentState.STA)
        self._thread.Start()

    def _worker(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                return
            future, fn, args, kwargs = item
            if not future.set_running_or_notify_cancel():
                continue
            try:
                future.set_result(fn(*args, **kwargs))
            except BaseException as exc:
                future.set_exception(exc)

    def submit(self, fn, *args, **kwargs) -> Future:
        if self._closed:
            raise RuntimeError("TIA STA executor is closed.")
        future = Future()
        self._queue.put((future, fn, args, kwargs))
        return future

    @property
    def apartment_state(self) -> str:
        return str(self._thread.GetApartmentState())

    @property
    def is_alive(self) -> bool:
        return bool(self._thread.IsAlive)

    def shutdown(self, wait: bool = True) -> None:
        if self._closed:
            return
        self._closed = True
        self._queue.put(None)
        if wait:
            self._thread.Join()


class MCPStdioLoop:
    _LONG_TOOL_TIMEOUTS = {
        "superplc_compile": 600.0,
        "superplc_open_project": 900.0,
        "superplc_retrieve_project": 900.0,
        "superplc_archive_project": 900.0,
        "superplc_vci_pull": 600.0,
        "superplc_vci_push": 600.0,
        "superplc_vci_push_workspace_all": 900.0,
        "superplc_vci_connect_blocks": 900.0,
        "superplc_vci_rebuild_workspace": 1800.0,
        "superplc_vci_initialize_status": 600.0,
        "superplc_change_transaction": 1800.0,
        "superplc_import_blocks": 1800.0,
        "superplc_vci_prepare_edit": 600.0,
        "superplc_xref": 300.0,
        "superplc_unused_tags": 900.0,
        "superplc_hw_change_type": 300.0,
        "superplc_online_fingerprint": 120.0,
        "superplc_vci_compare_workspace": 600.0,
        "superplc_hmi_compile": 900.0,
        "superplc_hmi_transfer_preview": 900.0,
        "superplc_hmi_transfer_apply": 60.0,
        "superplc_online_connect": 300.0,
        "superplc_online_compare_software": 600.0,
        "superplc_download_apply": 1800.0,
        "superplc_upload_apply": 1800.0,
        "superplc_opcua_endpoints": 45.0,
        "superplc_opcua_trust_preview": 45.0,
        "superplc_opcua_connect": 60.0,
        "superplc_opcua_browse": 60.0,
        "superplc_opcua_read_many": 60.0,
        "superplc_s7_probe": 30.0,
        "superplc_s7_connect": 30.0,
        "superplc_s7_read_many": 60.0,
    }

    def __init__(
        self,
        protocol,
        tool_handler,
        resource_handler=None,
        prompt_handler=None,
        tool_timeout_seconds: float = 120.0,
        event_recorder: Optional[EventRecorder] = None,
        server_version: str = "",
        relay=None,
        service_health=None,
        generation=lambda: None,
    ):
        self.protocol = protocol
        self.tool_handler = tool_handler
        self.resource_handler = resource_handler
        self.prompt_handler = prompt_handler
        env_default = os.environ.get("SUPERPLC_TOOL_TIMEOUT_SECONDS", "").strip()
        self.tool_timeout_seconds = float(env_default or tool_timeout_seconds or 120.0)
        self._write_lock = threading.Lock()
        self._relay = relay
        self._service_health = service_health
        if relay is not None:
            # A stdio client owns no CLR thread, Openness handle or event journal.
            return
        self.server_version = server_version
        self._started_at = time.monotonic()
        self._event_recorder = event_recorder or get_event_recorder(server_version=server_version)
        # Siemens requires callback-based operations such as DownloadProvider.Download
        # to execute on an STA thread; otherwise its delegates may never be delivered.
        self._executor = StaSingleThreadExecutor()
        self.scheduler = Scheduler(self._executor, self._invoke_tool, generation)

    def _sanitize_unicode(self, value: Any) -> Any:
        if isinstance(value, str):
            return "".join(ch for ch in value if not 0xD800 <= ord(ch) <= 0xDFFF)
        if isinstance(value, dict):
            return {self._sanitize_unicode(key): self._sanitize_unicode(item) for key, item in value.items()}
        if isinstance(value, list):
            return [self._sanitize_unicode(item) for item in value]
        if isinstance(value, tuple):
            return [self._sanitize_unicode(item) for item in value]
        if value is None or isinstance(value, (bool, int, float)):
            return value
        try:
            return self._sanitize_unicode(str(value))
        except Exception:
            return "<unserializable>"

    def _write(self, payload: Dict[str, Any]) -> None:
        try:
            text = json.dumps(self._sanitize_unicode(payload), ensure_ascii=False, default=str)
        except Exception as exc:
            fallback = {
                "jsonrpc": "2.0",
                "id": payload.get("id") if isinstance(payload, dict) else None,
                "error": {"code": -32603, "message": f"Failed to encode response: {exc}"},
            }
            text = json.dumps(fallback, ensure_ascii=True)
        with self._write_lock:
            sys.stdout.write(text + "\n")
            sys.stdout.flush()

    def _log_stderr(self, message: str) -> None:
        try:
            print(f"[superplc-mcp] {message}", file=sys.stderr, flush=True)
        except Exception:
            pass

    def _timeout_for_tool(self, name: str) -> float:
        env_name = "SUPERPLC_TOOL_TIMEOUT_" + re.sub(r"[^A-Za-z0-9]+", "_", name).upper()
        configured = os.environ.get(env_name, "").strip()
        if configured:
            try:
                return max(1.0, float(configured))
            except ValueError:
                self._log_stderr(f"Ignoring invalid {env_name}={configured!r}")
        return self._LONG_TOOL_TIMEOUTS.get(name, self.tool_timeout_seconds)

    def _invoke_tool(self, event_id: str, name: str, arguments: Dict[str, Any]):
        with bind_event(event_id):
            return self.tool_handler(name, arguments)

    def _health_snapshot(self) -> Dict[str, Any]:
        active = self.scheduler.snapshot()
        telemetry = self._event_recorder.health()
        healthy = self._executor.is_alive and not bool(telemetry.get("last_error"))
        return {
            "ok": healthy,
            "status": "healthy" if healthy else "degraded",
            "status_options": {"include_tree_preview": True},
            "uptime_seconds": round(max(0.0, time.monotonic() - self._started_at), 1),
            "sta_worker": {
                "alive": self._executor.is_alive,
                "apartment_state": self._executor.apartment_state,
            },
            "active_operation": active,
            "server_version": self.server_version,
            "telemetry": telemetry,
            **({"service": self._service_health()} if self._service_health else {}),
        }

    @staticmethod
    def _ensure_structured_error(result: Dict[str, Any], *, tool_name: str) -> ErrorDescriptor:
        existing = result.get("error")
        if isinstance(existing, dict) and existing.get("code"):
            return classify_error(existing, tool_name=tool_name)
        data = result.get("data") if isinstance(result.get("data"), dict) else {}
        raw_error = data.get("error") or existing or "unknown error"
        descriptor = classify_error(raw_error, tool_name=tool_name)
        result["error"] = descriptor.to_dict()
        if isinstance(data, dict):
            data.setdefault("error", descriptor.message)
            result["data"] = data
        return descriptor

    def _handle_tool_call(
        self, request_id: Any, params: Dict[str, Any], *, deferred=False, background=False
    ) -> Dict[str, Any]:
        name = str(params.get("name") or params.get("tool") or params.get("tool_name") or "").strip()
        arguments = params.get("arguments") or params.get("input") or {}
        if not isinstance(arguments, dict):
            arguments = {}
        timeout_seconds = self._timeout_for_tool(name)
        meta = params.get("_meta")
        wait = meta.get("superplc/wait_ms") if isinstance(meta, dict) else None
        if type(wait) is int and wait > 0:
            timeout_seconds = min(timeout_seconds, wait / 1000)
        event_id = self._event_recorder.new_event_id()
        started_at = time.monotonic()
        self._event_recorder.record(
            "tool.call.started",
            event_id=event_id,
            tool=name,
            request_id=request_id,
            timeout_seconds=timeout_seconds,
            arguments="<redacted>" if name in WEB_CHANGES or name in {"superplc_webapi_connect", "superplc_webapi_query"} else arguments,
        )
        try:
            future, busy = self.scheduler.submit(
                event_id,
                name,
                arguments,
                deferred=deferred,
                background=background,
                timeout_seconds=timeout_seconds,
            )
            if busy is not None:
                descriptor = classify_error(busy.get("message") or "operation busy", tool_name=name)
                busy["event_id"] = event_id
                busy["error"] = descriptor.to_dict()
                self._event_recorder.record(
                    "tool.call.rejected",
                    event_id=event_id,
                    tool=name,
                    duration_ms=round((time.monotonic() - started_at) * 1000, 1),
                    error_code=descriptor.code,
                    reason="active_operation",
                    active_tool=busy.get("active_tool"),
                )
                text = json.dumps(busy, ensure_ascii=False, indent=2)
                return {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "result": {"content": [{"type": "text", "text": text}], "isError": True},
                }
            # Async admission is explicit. Account for completion exactly once.
            if deferred:

                def finish_async(f):
                    row = self.scheduler.jobs.query(event_id, "")
                    if row:
                        self._event_recorder.record(
                            "tool.call.finished",
                            tool=name,
                            event_id=event_id,
                            ok=row["state"] == "succeeded",
                            error_code=row.get("error_code", ""),
                            duration_ms=row["duration_ms"],
                            queue_ms=row["queue_ms"],
                            execution_ms=row["execution_ms"],
                            lane=row["lane"],
                        )

                future.add_done_callback(finish_async)
                accepted = dict(ok=True, action="submit", status="accepted", event_id=event_id, tool=name)
                return {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "result": {"content": [{"type": "text", "text": json.dumps(accepted)}], "isError": False},
                }
            try:
                result = future.result(timeout=timeout_seconds)
            except TimeoutError as exc:
                # A tool can itself raise TimeoutError. It is not a pending STA job.
                if future.done() and future.exception() is exc:
                    raise RuntimeError(f"Tool raised a timeout: {exc}") from exc
                raise
            is_error = bool(isinstance(result, dict) and not result.get("ok", True))
            error_code = ""
            if isinstance(result, dict):
                result.setdefault("event_id", event_id)
                if name == "superplc_status":
                    result.setdefault("mcp_health", self._health_snapshot())
                if is_error:
                    error_code = self._ensure_structured_error(result, tool_name=name).code
            text = json.dumps(self._sanitize_unicode(result), ensure_ascii=False, indent=2, default=str)
            tool_result = {
                "content": [{"type": "text", "text": text}],
                "isError": is_error,
            }
            job = self.scheduler.jobs.query(event_id, "") or {}
            self._event_recorder.record(
                "tool.call.finished",
                lane=job.get("lane"), queue_ms=job.get("queue_ms"), execution_ms=job.get("execution_ms"),
                event_id=event_id,
                tool=name,
                duration_ms=round((time.monotonic() - started_at) * 1000, 1),
                ok=not is_error,
                error_code=error_code,
                result_action=result.get("action") if isinstance(result, dict) else "",
            )
        except TimeoutError:
            message = (
                f"Tool execution timed out after {timeout_seconds:g}s: {name}. "
                "Execution is still tracked. Check superplc_job with the original event_id. "
                "Do not repeat the command."
            )
            self._log_stderr(message)
            descriptor = classify_error(message, tool_name=name)
            payload = {
                "ok": False,
                "status": "timeout_pending",
                "event_id": event_id,
                "action": name,
                "data": {"error": message},
                "error": descriptor.to_dict(),
            }
            self._event_recorder.record(
                "tool.call.timed_out",
                event_id=event_id,
                tool=name,
                duration_ms=round((time.monotonic() - started_at) * 1000, 1),
                error_code=descriptor.code,
                timeout_seconds=timeout_seconds,
                outcome=descriptor.outcome,
            )

            def record_background_completion(completed_future) -> None:
                try:
                    completed_result = completed_future.result()
                    completed_ok = not (
                        isinstance(completed_result, dict) and not completed_result.get("ok", True)
                    )
                    background_error = ""
                    if not completed_ok and isinstance(completed_result, dict):
                        background_error = self._ensure_structured_error(
                            completed_result, tool_name=name
                        ).code
                    self._event_recorder.record(
                        "tool.call.background_finished",
                        event_id=event_id,
                        tool=name,
                        duration_ms=round((time.monotonic() - started_at) * 1000, 1),
                        ok=completed_ok,
                        error_code=background_error,
                    )
                except Exception as background_exc:
                    background_descriptor = classify_error(background_exc, tool_name=name)
                    self._event_recorder.record(
                        "tool.call.background_failed",
                        event_id=event_id,
                        tool=name,
                        duration_ms=round((time.monotonic() - started_at) * 1000, 1),
                        ok=False,
                        error_code=background_descriptor.code,
                        message=background_descriptor.message,
                    )

            future.add_done_callback(record_background_completion)
            tool_result = {
                "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)}],
                "isError": True,
            }
        except Exception as exc:
            self._log_stderr(f"Tool execution failed: {name}: {exc}\n{traceback.format_exc()}")
            descriptor = classify_error(exc, tool_name=name)
            payload = {
                "ok": False,
                "status": "failed",
                "event_id": event_id,
                "action": name,
                "data": {"error": descriptor.message},
                "error": descriptor.to_dict(),
            }
            self._event_recorder.record(
                "tool.call.failed",
                event_id=event_id,
                tool=name,
                duration_ms=round((time.monotonic() - started_at) * 1000, 1),
                error_code=descriptor.code,
                exception_type=type(exc).__name__,
                message=descriptor.message,
            )
            tool_result = {
                "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)}],
                "isError": True,
            }
        return {"jsonrpc": "2.0", "id": request_id, "result": tool_result}

    def _handle_resource_read(self, request_id: Any, params: Dict[str, Any]) -> Dict[str, Any]:
        uri = str(params.get("uri") or "").strip()
        if not uri:
            return {"jsonrpc": "2.0", "id": request_id, "error": {"code": -32602, "message": "Missing uri"}}
        if self.resource_handler is None:
            return {"jsonrpc": "2.0", "id": request_id, "error": {"code": -32601, "message": "resources/read not supported"}}
        return {"jsonrpc": "2.0", "id": request_id, "result": self.resource_handler(uri)}

    def _handle_prompt_get(self, request_id: Any, params: Dict[str, Any]) -> Dict[str, Any]:
        name = str(params.get("name") or "").strip()
        if not name:
            return {"jsonrpc": "2.0", "id": request_id, "error": {"code": -32602, "message": "Missing name"}}
        if self.prompt_handler is None:
            return {"jsonrpc": "2.0", "id": request_id, "error": {"code": -32601, "message": "prompts/get not supported"}}
        return {"jsonrpc": "2.0", "id": request_id, "result": self.prompt_handler(name, params)}

    def _extract_request_id_from_raw(self, raw: str) -> Any:
        match = re.search(r'"id"\s*:\s*("(?:[^"\\]|\\.)*"|-?\d+(?:\.\d+)?)', raw)
        if not match:
            return None
        token = match.group(1)
        try:
            return json.loads(token)
        except Exception:
            return token.strip('"')

    def _repair_invalid_json_escapes(self, raw: str) -> str:
        # Some MCP clients send Windows/VCI paths with raw single backslashes.
        # A regex cannot repair these safely because sequences such as "\f" and
        # "\t" are legal JSON escapes but are usually literal path characters.
        # Repair each JSON string token and treat path-like values specially.
        def repair_content(content: str) -> str:
            path_like = bool(re.match(r"^[A-Za-z]:\\", content)) or content.startswith("\\")
            out = []
            index = 0
            while index < len(content):
                ch = content[index]
                if ch != "\\":
                    out.append(ch)
                    index += 1
                    continue
                if index + 1 >= len(content):
                    out.append("\\\\")
                    index += 1
                    continue
                nxt = content[index + 1]
                if nxt in {'\\', '"'}:
                    out.extend(("\\", nxt))
                    index += 2
                    continue
                valid_unicode = (
                    nxt == "u"
                    and index + 5 < len(content)
                    and all(c in "0123456789abcdefABCDEF" for c in content[index + 2:index + 6])
                )
                if not path_like and (nxt in "/bfnrt" or valid_unicode):
                    out.extend(("\\", nxt))
                    index += 2
                    continue
                out.append("\\\\")
                index += 1
            return "".join(out)

        repaired = []
        index = 0
        while index < len(raw):
            if raw[index] != '"':
                repaired.append(raw[index])
                index += 1
                continue
            end = index + 1
            while end < len(raw):
                if raw[end] == '"':
                    backslashes = 0
                    cursor = end - 1
                    while cursor > index and raw[cursor] == "\\":
                        backslashes += 1
                        cursor -= 1
                    if backslashes % 2 == 0:
                        break
                end += 1
            if end >= len(raw):
                repaired.append(raw[index:])
                break
            repaired.append('"' + repair_content(raw[index + 1:end]) + '"')
            index = end + 1
        return "".join(repaired)

    def serve(self) -> None:
        for raw in sys.stdin:
            raw = raw.strip()
            if not raw:
                continue
            try:
                request = json.loads(raw)
            except Exception as exc:
                repaired = self._repair_invalid_json_escapes(raw)
                if repaired != raw:
                    try:
                        request = json.loads(repaired)
                        self._log_stderr("Repaired malformed JSON-RPC payload with invalid backslash escapes")
                    except Exception:
                        request_id = self._extract_request_id_from_raw(raw)
                        if request_id is not None:
                            self._write({
                                "jsonrpc": "2.0",
                                "id": request_id,
                                "result": {
                                    "content": [{"type": "text", "text": f"Invalid JSON-RPC payload: {exc}"}],
                                    "isError": True,
                                },
                            })
                        else:
                            self._log_stderr(f"Ignoring malformed JSON-RPC payload: {exc}")
                        continue
                else:
                    request_id = self._extract_request_id_from_raw(raw)
                    if request_id is not None:
                        self._write({
                            "jsonrpc": "2.0",
                            "id": request_id,
                            "result": {
                                "content": [{"type": "text", "text": f"Invalid JSON-RPC payload: {exc}"}],
                                "isError": True,
                            },
                        })
                    else:
                        self._log_stderr(f"Ignoring malformed JSON-RPC payload: {exc}")
                    continue

            if isinstance(request, list):
                for item in request:
                    try:
                        response = self._dispatch(item)
                    except Exception as exc:
                        self._log_stderr(f"Dispatch failed: {exc}\n{traceback.format_exc()}")
                        response = {"jsonrpc": "2.0", "id": item.get("id") if isinstance(item, dict) else None, "error": {"code": -32603, "message": str(exc)}}
                    if response is not None:
                        self._write(response)
                continue

            try:
                response = self._dispatch(request)
            except Exception as exc:
                self._log_stderr(f"Dispatch failed: {exc}\n{traceback.format_exc()}")
                response = {"jsonrpc": "2.0", "id": request.get("id") if isinstance(request, dict) else None, "error": {"code": -32603, "message": str(exc)}}
            if response is not None:
                self._write(response)

    def _dispatch(self, request: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        if not isinstance(request, dict):
            self._log_stderr("Ignoring non-object JSON-RPC payload")
            return None

        if "method" not in request:
            # JSON-RPC responses/notifications from the peer may contain only id+result/error.
            # This stdio loop is server-side and should ignore them instead of replying with
            # Method not found, which can confuse strict MCP clients.
            if "result" in request or "error" in request or "id" in request:
                return None
            self._log_stderr("Ignoring JSON-RPC payload without method")
            return None

        method = str(request.get("method") or "").strip()
        request_id = request.get("id")
        params = request.get("params") or {}

        # Cursor's MCP adapter validates JSON-RPC response ids as numbers/strings.
        # If the peer sends id: null (or omits id), treat it as a notification and
        # do not answer; replying with {"id": null} triggers a client-side schema
        # error and can leave tool calls displayed as permanently running.
        if request_id is None:
            self._log_stderr(f"Ignoring notification/null-id request: {method}")
            return None

        if self._relay is not None:
            return self._relay(request)
        proto_response = self.protocol.handle(request)
        if proto_response is not None:
            return proto_response

        if method in ("tools/call", "call_tool"):
            return self._handle_tool_call(request_id, params)

        if method in ("resources/read", "read_resource"):
            return self._handle_resource_read(request_id, params)

        if method in ("prompts/get", "get_prompt"):
            return self._handle_prompt_get(request_id, params)

        if method in ("ping", "health"):
            return {"jsonrpc": "2.0", "id": request_id, "result": self._health_snapshot()}

        if request_id is None:
            return None
        return {"jsonrpc": "2.0", "id": request_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}
