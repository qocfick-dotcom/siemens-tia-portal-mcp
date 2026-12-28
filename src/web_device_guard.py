"""One exact Web API request per owner decision. Read-only queries never enter this path."""
import hashlib
import json
import re
from contextlib import nullcontext
from contextvars import ContextVar

from src.device_guard import Blocked, Operation, canonical
from src.plc_web_files import TRANSFER_METHODS, UPLOAD_METHODS, _local_path, _params
from src.plc_web_reads import WebReads, _valid
from src.plc_web_writes import _prepare, _raw, db_items


# A ticket for one of these downloads cannot change the device. Backups, restore
# and DownloadAndClear are intentionally excluded.
_READ_FILES = {"Files.Download", "Modules.DownloadServiceData",
               "PlcProgram.DownloadProfilingData", "WebApp.DownloadResource"}
_PERMIT = ContextVar("superplc_web_permit", default=None)


def check_command(client, command):
    """Reject unscoped public transport calls, including raw command/batch/POST paths."""
    permit = _PERMIT.get()
    if (not permit or permit["client"] is not client or not permit["steps"]
            or permit["steps"][0] != canonical(command)):
        raise Blocked("Use a validated Web API service operation. Nothing was sent.")
    permit["steps"].pop(0)


def _variables(client, items):
    calls = _prepare(items)
    # Do not include credentials from a current or proposed value in the owner preview.
    sensitive = r"password|passwd|secret|credential|auth[_-]?token|token|private[_-]?key|api[_-]?key|\u5bc6\u7801|\u53e3\u4ee4|\u5bc6\u94a5"
    if any(re.search(sensitive, p["var"], re.I) for _, p in calls):
        raise Blocked("Credential-bearing Web API points cannot be sent for confirmation.")
    reads = [("PlcProgram.Read", dict(var=p["var"], mode=p["mode"])) for _, p in calls]
    try:
        rows = client.batch(reads)
        if len(rows) != len(calls):
            raise ValueError()
        before = []
        for row, (_, p) in zip(rows, calls):
            old = row.get("result")
            if row.get("ok") is not True or not (_raw(old) if p["mode"] == "raw" else _valid(old)):
                raise ValueError()
            before.append(old)
    except Exception:
        raise Blocked("Cannot verify all current Web API values. No write sent.") from None
    return calls, dict(points=[dict(p, before=v) for (_, p), v in zip(calls, before)])


def _describe(client, op, method, args):
    if op in ("write", "write_many", "db_write") or method == "PlcProgram.Write":
        if op == "write":
            items = [args]
        elif op == "write_many":
            items = args["items"]
        elif op == "db_write":
            items = db_items(**args)[1]
        else:
            p = args.get("params", {})
            if not {"var", "value"} <= p.keys() or p.keys() - {"var", "value", "mode"}:
                raise ValueError("Expected var, value and optional mode")
            items = [dict(target=p["var"], value=p["value"], mode=p.get("mode", "simple"))]
        return _variables(client, items)
    params = args.get("params", {}) if op in ("call", "transfer") else args
    if method in TRANSFER_METHODS:
        if op != "transfer":
            raise ValueError("Ticket methods require webapi_transfer.")
        _params(method, params)
        upload = method in UPLOAD_METHODS
        path = _local_path(args["local_path"], upload, args.get("overwrite", False))
        if upload:
            sha = hashlib.sha256()
            with path.open("rb") as stream:
                while data := stream.read(128 * 1024):
                    sha.update(data)
            if args.get("expected_sha256") and args["expected_sha256"].lower() != sha.hexdigest():
                raise ValueError("Upload source changed.")
            # WebFiles rechecks and freezes these exact bytes before the ticket is requested.
            args["expected_sha256"] = sha.hexdigest()
        if method in ("Plc.CreateBackup", "Plc.RestoreBackup"):
            if client.call("Plc.ReadOperatingMode", {}) != "stop":
                raise Blocked("CPU must already be in STOP.")
        return (method, params), args
    if op == "transfer" or method in ("Api.Login", "Api.Logout", "Api.CloseTicket", "Api.ChangePassword"):
        raise Blocked("Unsupported or credential-bearing command.")
    details = dict(arguments=params)
    if method == "Plc.RequestChangeOperatingMode":
        selector = {k: params[k] for k in ("redundancy_id",) if k in params}
        sample = WebReads(client).cpu_status(**selector)
        if not sample["good"]:
            raise Blocked("Current PLC mode unavailable.")
        details["before"] = sample["raw_mode"]
    return (method, params), details


def _observations(method, result):
    """Only confirmed scalar process values, never raw RPC results or diagnostic text."""
    if method == "Plc.RequestChangeOperatingMode":
        if "mode_matches" in result and result.get("readback_method") == "Plc.ReadOperatingMode":
            return {"readback": result["readback"]}
    elif method == "PlcProgram.Write":
        def scalar(row):
            value = row.get("readback")
            # Numeric 64-bit PLC data may be decimal text. Leave arbitrary strings,
            # binary payloads and structured values in the local tool receipt only.
            return (type(value) in (bool, int, float)
                    or (type(value) is str and re.fullmatch(r"-?[0-9]{1,20}", value)))
        if "items" in result:
            values = [row["readback"] for row in result["items"]
                      if row.get("verified") is True and scalar(row)]
            if values:
                return {"readback": values}
        elif result.get("outcome") in ("verified", "changed") and scalar(result):
            return {"readback": result["readback"]}
    return {}


def execute(client, name, op, method, args, invoke):
    args = json.loads(canonical(args))
    status = client.status()
    target = {k: status.get(k) for k in ("host", "port", "certificate_sha256", "connected_at")}
    target["generation"] = getattr(client, "_generation", None)
    if not status.get("connected") or not target["host"] or not target["generation"]:
        raise Blocked("No verified Web API session.")
    command, parameters = _describe(client, op, method, args)
    steps = [canonical(command)]
    if op == "transfer":
        steps += [canonical("ticket_post"), canonical("ticket_close")]
    mutation = method not in _READ_FILES
    ctx = Operation(name, method, target, parameters) if mutation else nullcontext()
    with ctx as owner:
        if not client.status().get("connected") or client._generation != target["generation"]:
            if owner:
                owner.mark("changed", dispatched=False)
            raise Blocked("Web API session changed.")
        token = _PERMIT.set(dict(client=client, steps=steps))
        try:
            result = invoke(args)
        finally:
            _PERMIT.reset(token)
        if owner:
            state = result.get("outcome", "unknown")
            if result.get("mode_matches") is False:
                result.update(ok=False, outcome="changed")
                state = "changed"
            elif state == "completed" or result.get("mode_matches") is True:
                state = "verified"
            elif state == "accepted":
                state = "accepted_unverified"
                if method == "Plc.RequestChangeOperatingMode":
                    result["outcome"] = state
            elif state == "partial" and all(row.get("accepted") is True for row in result["items"]):
                state = ("changed" if any(row["outcome"] == "changed" for row in result["items"])
                         else "accepted_unverified")
            elif state not in ("changed", "verified", "accepted_unverified"):
                state = "unknown"
            owner.mark(state, outcome=result.get("outcome", "unknown"), **_observations(method, result))
            result["owner_event"] = owner.event
        return result
