"""One independent Siemens Web API connection per SuperPLC broker."""
from __future__ import annotations

from datetime import datetime, timezone
from threading import RLock

from src.mcp.webapi import PREFIX, WEB_READS, WEB_CHANGES, WEB_SPECS
from src.plc_web_client import PlcWebClient, PlcWebError, READ_METHODS, web_certificate
from src.plc_web_reads import WebReads
from src.plc_web_writes import WebWrites
from src.plc_web_files import TRANSFER_METHODS, WebFiles


_COMMANDS = {
    "set_mode": "Plc.RequestChangeOperatingMode",
    "acknowledge": "Alarms.Acknowledge",
    "set_time": "Plc.SetSystemTime",
}
_OBSERVE = {
    "Plc.RequestChangeOperatingMode": "Plc.ReadOperatingMode",
    "Plc.SetSystemTime": "Plc.ReadSystemTime",
    "Plc.SetTimeSettings": "Plc.ReadTimeSettings",
    "Redundancy.RequestChangeSystemState": "Redundancy.ReadSystemState",
    "WebServer.ChangeResponseHeaders": "WebServer.ReadResponseHeaders",
    "WebServer.SetDefaultPage": "WebServer.ReadDefaultPage",
}


def _observed():
    return datetime.now(timezone.utc).isoformat()


def _invoke(client, method, params, *, read_only=False):
    # Keep the read lane side-effect free. Unclassified firmware additions are
    # available via the exclusive call lane, never through a read-only tool.
    if read_only and method not in READ_METHODS:
        raise ValueError("Use webapi_call for methods outside the documented read set.")
    if method in ("Api.Login", "Api.Logout"):
        raise ValueError("Use webapi_connect or webapi_disconnect for session ownership.")
    if method in TRANSFER_METHODS:
        raise ValueError("Use webapi_transfer with this method and the local file path.")
    if method == "PlcProgram.Write":
        if not {"var", "value"} <= params.keys() or params.keys() - {"var", "value", "mode"}:
            raise ValueError("PlcProgram.Write requires var, value and optional mode.")
        return WebWrites(client).write(params["var"], params["value"], params.get("mode", "simple"))
    response = client.call(method, params)
    record = dict(method=method, result=response, observed_at=_observed())
    if method in READ_METHODS:
        return record
    # A request acknowledgement and the observed state can legitimately differ
    # during a transition. Never resend an accepted command on a readback error.
    if response is None or response is False:
        return dict(record, ok=False, outcome="unknown", do_not_replay=True)
    record.update(ok=True, outcome="accepted", do_not_replay=True)
    if method == "Api.ChangePassword":
        record["reauthentication_required"] = True
    if method in _OBSERVE:
        query = _OBSERVE[method]
        args = {}
        if query == "Plc.ReadOperatingMode" and "redundancy_id" in params:
            args["redundancy_id"] = params["redundancy_id"]
        try:
            if query == "Plc.ReadOperatingMode":
                sample = WebReads(client).cpu_status(**args)
                if not sample["good"]:
                    raise ValueError("No definite PLC operating mode.")
                observed = sample["raw_mode"]
            else:
                observed = client.call(query, args)
            record.update(readback=observed, readback_method=query, readback_at=_observed())
            if query == "Plc.ReadOperatingMode":
                record["mode_matches"] = observed == params.get("mode")
        except Exception as exc:
            record["readback_error"] = dict(code=getattr(exc, "code", "UNAVAILABLE"),
                                            message="Command accepted. Readback unavailable. Do not resend.")
    return record


class WebApiRuntimeService:
    def __init__(self, factory=PlcWebClient):
        self._factory = factory
        self._client = None
        self._lock = RLock()

    def close(self):
        with self._lock:
            client, self._client = self._client, None
            if client is not None:
                return client.close()
            return {"connected": False, "logout": "not_needed"}

    def dispatch(self, name, args):
        # Validate even direct facade calls. The dedicated transport owns endpoint,
        # session credentials, parameter encoding and response correlation.
        from src.mcp.queries import validate
        validate(args, WEB_SPECS[name]["input_schema"])
        op = name[len(PREFIX):]
        if op == "certificate":
            return web_certificate(**args)
        if op == "discover":
            options = dict(args)
            method = options.pop("method", "Api.Browse")
            client = self._factory(**options)
            try:
                return client.discover(method)
            finally:
                client.close()
        with self._lock:
            if op == "status":
                state = self._client.status() if self._client else {"connected": False}
                return dict(state, read_only=False, observed_at=_observed())
            if op == "disconnect":
                return self.close()
            if op == "connect":
                if self._client is not None:
                    raise RuntimeError("Verify webapi_status and explicitly disconnect the current session first.")
                candidate = self._factory(**args)
                try:
                    state = candidate.connect()
                    if state.get("connected") is not True:
                        raise RuntimeError("Web API session was not established.")
                except Exception:
                    candidate.close()
                    raise
                self._client = candidate
                return dict(state, read_only=False)
            if name not in WEB_READS and name not in WEB_CHANGES:
                raise ValueError("Unsupported Web API operation")
            if self._client is None or not self._client.status()["connected"]:
                raise PlcWebError("NOT_CONNECTED", "No active Web API session. Check webapi_status. No automatic login.", "not_sent")
            if op == "query" or (op == "call" and args["method"] in READ_METHODS):
                return _invoke(self._client, args["method"], args.get("params", {}), read_only=True)
            if name in WEB_CHANGES:
                from src.web_device_guard import execute
                method = _COMMANDS.get(op) or args.get("method") or "PlcProgram.Write"

                def invoke(payload):
                    if op in ("write", "write_many", "db_write"):
                        return getattr(WebWrites(self._client), op)(**payload)
                    if op == "transfer":
                        return WebFiles(self._client).transfer(**{"params": {}, **payload})
                    return _invoke(self._client, method, payload.get("params", {}) if op == "call" else payload)

                return execute(self._client, name, op, method, args, invoke)
            reads = WebReads(self._client)
            if op == "read":
                return reads.read_many([args["target"]], mode=args.get("mode", "simple"))["items"][0]
            return getattr(reads, op)(**args)
