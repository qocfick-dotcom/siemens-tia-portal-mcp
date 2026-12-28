"""SIMATIC PlcProgram.Write. Write once, then read back only acknowledged symbols."""

import math
import struct

from src.plc_web_reads import _now, _symbol, _text, _valid


def _raw(value):
    return (isinstance(value, list) and bool(value)
            and all(type(b) is int and 0 <= b <= 255 for b in value))


def _check_simple(value):
    # No tag inference. 64-bit IEC integers and time values are decimal strings
    # in simple mode, including values that happen to fit in 32 bits.
    if type(value) is bool:
        return
    if type(value) is int:
        if not -(2**31) <= value < 2**32:
            raise ValueError("Use a decimal string for 64-bit PLC integers in simple mode")
        return
    if isinstance(value, float) and math.isfinite(value):
        return
    if isinstance(value, str) and len(value) <= 254:
        value.encode("utf-8", "strict")
        return
    if isinstance(value, dict) and value:
        for key, child in value.items():
            if not isinstance(key, str) or not key:
                raise ValueError("Use string keys for PLC fields and array indices")
            _check_simple(child)
        return
    raise ValueError("Invalid simple PLC value. Use raw mode for byte arrays")


def _prepare(items):
    if not isinstance(items, list) or not 1 <= len(items) <= 500:
        raise ValueError("Supply 1 to 500 write items")
    seen = set()
    calls = []
    for item in items:
        if (not isinstance(item, dict) or not {"target", "value"} <= item.keys()
                or item.keys() - {"target", "value", "mode"}):
            raise ValueError("Each write item requires target and value, with optional mode")
        symbol = _symbol(item["target"])
        # A bulk request has no forward-order guarantee. A single final read cannot
        # verify two different writes to the same symbol.
        key = (symbol[1:-1] if symbol.startswith('"') and symbol.endswith('"')
               and symbol.count('"') == 2 and "." not in symbol else symbol).casefold()
        if key in seen:
            raise ValueError("Duplicate PLC symbol in one write batch")
        seen.add(key)
        value = item["value"]
        mode = item.get("mode", "simple")
        if mode == "simple":
            _check_simple(value)
        elif mode != "raw" or not _raw(value):
            raise ValueError("Raw mode requires a non-empty array of bytes 0..255")
        calls.append(("PlcProgram.Write", {"var": symbol, "value": value, "mode": mode}))
    return calls


def _same(expected, actual):
    # Python equality alone equates True with 1, including inside dictionaries.
    if isinstance(expected, dict):
        return (isinstance(actual, dict) and expected.keys() == actual.keys()
                and all(_same(v, actual[k]) for k, v in expected.items()))
    if type(expected) is bool or type(actual) is bool:
        return expected is actual
    return expected == actual


def _possible_real(expected, actual):
    if type(expected) is not float or type(actual) not in (float, int):
        return False
    try:
        return struct.unpack(">f", struct.pack(">f", expected))[0] == actual
    except (OverflowError, struct.error):
        return False


def _error(reply, default):
    error = reply.get("error")
    if isinstance(error, dict) and "code" in error:
        return error
    return {"code": "INDETERMINATE", "message": default}


def db_items(var, members, mode="simple"):
    root = _symbol(var, db=True)
    if not isinstance(members, dict) or not 1 <= len(members) <= 500:
        raise ValueError("Supply 1 to 500 relative DB member paths and values")
    items = []
    for member, value in members.items():
        separator = "" if _text(member).startswith("[") else "."
        items.append(dict(target=root + separator + member, value=value, mode=mode))
    return root, items


class WebWrites:
    def __init__(self, client):
        self.client = client

    def write(self, target, value, mode="simple"):
        return self.write_many([{"target": target, "value": value, "mode": mode}])["items"][0]

    def db_write(self, var, members, mode="simple"):
        root, items = db_items(var, members, mode)
        return {"var": root, **self.write_many(items)}

    def write_many(self, items):
        calls = _prepare(items)
        started = _now()
        try:
            replies = self.client.write_batch(calls)
        except Exception:
            # The transport normally reports errors per item. If control is lost,
            # do not infer rejection from an exception or resubmit the operation.
            replies = []
        if not isinstance(replies, list) or len(replies) != len(calls):
            replies = [{} for _ in calls]
        received = _now()
        rows = []
        accepted = []
        for item, (_, params), reply in zip(items, calls, replies):
            reply = reply if isinstance(reply, dict) else {}
            row = dict(method="PlcProgram.Write", target=item["target"], symbol=params["var"], mode=params["mode"],
                       requested_value=params["value"], started_at=started, observed_at=received,
                       ok=False, verified=False, retryable=False, do_not_replay=True)
            state = reply.get("state")
            if state == "succeeded" and reply.get("ok") is True and reply.get("result") is True:
                row.update(accepted=True, outcome="accepted_unverified")
                accepted.append(row)
            elif state in ("failed", "not_sent") and reply.get("ok") is False:
                outcome = "rejected" if state == "failed" else "not_sent"
                row.update(accepted=False, outcome=outcome, error=_error(reply, outcome))
            else:
                row.update(accepted=None, outcome="unknown", error=_error(
                    reply, "Write result unknown. Do not resend. Inspect the original event."))
            rows.append(row)
        if accepted:
            self._verify(accepted)
        outcomes = {r["outcome"] for r in rows}
        outcome = "unknown" if "unknown" in outcomes else (
            next(iter(outcomes)) if len(outcomes) == 1 else "partial")
        complete = outcome == "verified"
        return dict(method="PlcProgram.Write", items=rows, count=len(rows), outcome=outcome,
                    complete=complete, ok=complete, retryable=False, do_not_replay=True,
                    started_at=started, observed_at=_now())

    def _verify(self, rows):
        calls = [("PlcProgram.Read", {"var": r["symbol"], "mode": r["mode"]}) for r in rows]
        try:
            replies = self.client.batch(calls)
        except Exception:
            replies = []
        if not isinstance(replies, list) or len(replies) != len(rows):
            replies = [{} for _ in rows]
        received = _now()
        rounded = []
        for row, reply in zip(rows, replies):
            reply = reply if isinstance(reply, dict) else {}
            value = reply.get("result")
            row["readback_at"] = received
            valid = _valid(value) if row["mode"] == "simple" else _raw(value)
            if reply.get("ok") is not True or not valid:
                row["error"] = _error(reply, "Accepted but readback unavailable. Do not resend.")
                continue
            row["readback"] = value
            expected = row["requested_value"]
            if _same(expected, value):
                row.update(outcome="verified", ok=True, verified=True)
            else:
                row.update(outcome="changed", warning="Readback differs after acceptance. Do not resend.")
                if _possible_real(expected, value):
                    rounded.append(row)
        # Only confirm an IEEE-754 binary32 rounding difference if the PLC identifies
        # that tag as REAL. Never use a blanket tolerance for LREAL or integer values.
        if rounded:
            self._verify_real(rounded)

    def _verify_real(self, rows):
        try:
            calls = [("PlcProgram.Browse", {"var": r["symbol"], "mode": "var"}) for r in rows]
            metadata = self.client.batch(calls)
            if len(metadata) != len(rows):
                return
        except Exception:
            return
        for row, reply in zip(rows, metadata):
            if not isinstance(reply, dict) or reply.get("ok") is not True:
                continue
            fields = reply.get("result")
            if (isinstance(fields, list) and len(fields) == 1 and isinstance(fields[0], dict)
                    and str(fields[0].get("datatype", "")).lower() == "real"):
                row.pop("warning", None)
                row.update(outcome="verified", ok=True, verified=True, comparison="REAL_binary32")
