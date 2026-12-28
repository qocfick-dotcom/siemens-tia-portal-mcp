"""Bounded, read-only S7 Web API operations. All times except PLC fields are client UTC."""

import math
import re
from datetime import datetime, timezone
from src.plc_web_client import PlcWebError


def _now():
    return datetime.now(timezone.utc).isoformat()


def _int(name, value, lower, upper):
    if type(value) is not int or not lower <= value <= upper:
        raise ValueError(f"{name} must be an integer between {lower} and {upper}")
    return value


def _text(value):
    if (not isinstance(value, str) or not value.strip() or len(value) > 1024
            or re.search(r'[\x00-\x1f]', value)):
        raise ValueError("Expected a non-empty symbolic path up to 1024 characters")
    return value


def _symbol(var, db=False):
    """Keep fully qualified STEP 7 symbols intact, quote only an unquoted DB name."""
    var = _text(var)
    if var.startswith('"'):
        return var
    root = re.split(r'[.\[]', var, maxsplit=1)[0]
    if not root or '"' in root:
        raise ValueError("Invalid symbol root")
    if db or var[len(root):].startswith("."):
        return _text(f'"{root}"' + var[len(root):])
    return var


def _child(parent, name):
    _text(name)
    if not name.startswith('"') and any(c in name for c in '.[] '):
        # A literal dot or bracket in one returned member is not a path separator.
        name = f'"{name}"'
    return _text(parent + '.' + name)


def _valid(value):
    # Siemens returns JSON null e.g. for invalid REAL, CHAR or STRING values.
    if isinstance(value, dict):
        return bool(value) and all(_valid(v) for v in value.values())
    if isinstance(value, list):
        return bool(value) and all(_valid(v) for v in value)
    return isinstance(value, (str, int)) or (isinstance(value, float) and math.isfinite(value))


def _indices(dimensions):
    """Iterate lazily, including negative/non-zero lower bounds, last dimension first."""
    if not isinstance(dimensions, list) or not 1 <= len(dimensions) <= 16:
        raise ValueError("Invalid array dimensions returned by the PLC")
    bounds = []
    for dim in dimensions:
        if not isinstance(dim, dict):
            raise ValueError("Invalid array dimension")
        start = _int("start_index", dim.get("start_index"), -(2**31), 2**31 - 1)
        count = _int("count", dim.get("count"), 1, 2**32 - 1)
        bounds.append((start, start + count))
    cursor = [lo for lo, _ in bounds]
    while True:
        yield "[" + ",".join(map(str, cursor)) + "]"
        for i in reversed(range(len(cursor))):
            cursor[i] += 1
            if cursor[i] < bounds[i][1]:
                break
            cursor[i] = bounds[i][0]
        else:
            return


def _redundancy(redundancy_id):
    if redundancy_id is None:
        return {}
    return {"redundancy_id": _int("redundancy_id", redundancy_id, 1, 2)}


_CPU_INFO = {
    "api": ("Api.Version", "Api.Ping", "Api.GetQuantityStructures"),
    "performance": ("Plc.ReadRuntimeInformation", "Plc.ReadMemoryInformation",
                    "Plc.ReadLoadMemoryInformation"),
    "identity": ("Plc.ReadCpuType", "Plc.ReadStationName", "Plc.ReadModuleName"),
    "time": ("Plc.ReadSystemTime", "Plc.ReadTimeSettings"),
    "project": ("Project.ReadInformation", "Project.ReadLanguages"),
    "communication": ("Communication.ReadProtocolResources",),
    "safety": ("Failsafe.ReadRuntimeGroups",),
    "redundancy": ("Redundancy.ReadSystemInformation", "Redundancy.ReadSystemState",
                   "Redundancy.ReadSyncupProgress"),
}
_PER_CPU = {"Plc.ReadOperatingMode", "Plc.ReadModeSelectorState", "Plc.ReadModuleName",
            "Plc.ReadLoadMemoryInformation"}
_MODULES = {
    "browse": "Modules.Browse", "status": "Modules.ReadStatus", "leds": "Modules.ReadLeds",
    "identification": "Modules.ReadIdentificationMaintenance", "parameters": "Modules.ReadParameters",
    "safety": "Failsafe.ReadParameters",
}


class WebReads:
    """The client checks session, advertised methods and permissions for each call."""

    def __init__(self, client):
        self.client = client

    def _metadata(self, params):
        rows = self.client.call("PlcProgram.Browse", params)
        if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
            raise ValueError("Invalid PlcProgram.Browse response")
        return rows

    def browse(self, var="", mode="children", types=None, limit=200, offset=0):
        _int("limit", limit, 1, 1000)
        _int("offset", offset, 0, 1_000_000)
        if mode not in ("var", "children") or (mode == "var" and not var):
            raise ValueError("Use children or supply a symbol for var mode")
        params = {"mode": mode}
        if var != "":
            params["var"] = _symbol(var)
        if types is not None:
            if (var or not isinstance(types, list) or not 1 <= len(types) <= 3
                    or any(t not in ("data_blocks", "tags", "code_blocks") for t in types)):
                raise ValueError("Use types at root only, with data_blocks, tags or code_blocks")
            params["type"] = types
        rows = self._metadata(params)
        page = rows[offset:offset + limit]
        return {"var": params.get("var", ""), "mode": mode, "items": page,
                "count": len(page), "total": len(rows), "offset": offset,
                "truncated": offset + len(page) < len(rows), "observed_at": _now()}

    def _read_many(self, method, targets, mode):
        if not isinstance(targets, list) or not 1 <= len(targets) <= 500:
            raise ValueError("Supply 1 to 500 symbolic targets")
        if mode not in ("simple", "raw"):
            raise ValueError("Use simple or raw mode")
        calls = [(method, {"var": _symbol(t), "mode": mode}) for t in targets]
        started = _now()
        replies = self.client.batch(calls)
        received = _now()
        if len(replies) != len(calls):
            raise ValueError("Incomplete PLC Web API batch")
        items = []
        for target, (_, params), reply in zip(targets, calls, replies):
            value = reply.get("result")
            valid = (_valid(value) if mode == "simple" else
                     isinstance(value, list) and bool(value)
                     and all(type(b) is int and 0 <= b <= 255 for b in value))
            good = reply.get("ok") is True and valid
            item = {"target": target, "ok": good, "good": good, "observed_at": received}
            if params["var"] != target:
                item["symbol"] = params["var"]
            if good:
                item["value"] = value
            else:
                item["error"] = reply.get("error") or {
                    "code": "INVALID_VALUE", "message": "Missing, null or invalid PLC value"}
            items.append(item)
        return {"method": method, "mode": mode, "items": items, "count": len(items),
                "complete": all(i["good"] for i in items),
                "started_at": started, "observed_at": received, "time_source": "client_utc"}

    def read_many(self, targets, mode="simple"):
        return self._read_many("PlcProgram.Read", targets, mode)

    def db_live(self, var, members=None, max_depth=4, limit=100, mode="simple"):
        """Only walk the named DB branch. No offsets, DB numbers or array bases inferred."""
        root = _symbol(var, db=True)
        _int("limit", limit, 1, 500)
        _int("max_depth", max_depth, 1, 8)
        if mode not in ("simple", "raw"):
            raise ValueError("Use simple or raw mode")
        if members is not None:
            if not isinstance(members, list) or not 1 <= len(members) <= limit:
                raise ValueError("Supply between 1 and limit relative members")
            paths = [root + ("" if _text(m).startswith("[") else ".") + m for m in members]
            return {**self.read_many(paths, mode), "var": root, "truncated": False,
                    "issues": [], "browse_requests": 0}

        paths = []
        types = []
        issues = []
        requests = 0
        truncated = False

        def walk(path, depth, metadata=None):
            nonlocal requests, truncated
            if metadata and metadata.get("array_dimensions"):
                element = {k: v for k, v in metadata.items() if k != "array_dimensions"}
                for index in _indices(metadata["array_dimensions"]):
                    if len(paths) + len(issues) >= limit:
                        truncated = True
                        return
                    walk(_text(path + index), depth, element)
                return
            if metadata:
                dtype = str(metadata.get("datatype", "")).lower()
                if dtype == "unsupported" and not metadata.get("has_children"):
                    issues.append({"target": path, "reason": "unsupported"})
                    return
                if not metadata.get("has_children") and dtype not in ("struct", "datablock"):
                    paths.append(path)
                    types.append(dtype)
                    return
            if depth >= max_depth or requests >= 32:
                truncated = True
                issues.append({"target": path,
                               "reason": "depth_limit" if depth >= max_depth else "browse_limit"})
                return
            requests += 1
            try:
                children = self._metadata({"var": path, "mode": "children"})
            except PlcWebError as exc:
                # Only address-level errors on a nested branch can be isolated.
                # Session, permission and transport errors always stop the walk.
                if path == root or exc.code not in (200, 201, 202, 203, 204):
                    raise
                issues.append({"target": path, "reason": exc.message, "code": exc.code})
                return
            if not children:
                issues.append({"target": path, "reason": "no_visible_members"})
            for entry in children:
                if len(paths) + len(issues) >= limit:
                    truncated = True
                    break
                walk(_child(path, entry.get("name")), depth + 1, entry)

        # An explicit branch may itself be an array or scalar. Query its dimensions first.
        if re.fullmatch(r'"[^"]+"', root):
            walk(root, 0)
        else:
            requests += 1
            meta = self._metadata({"var": root, "mode": "var"})
            if len(meta) != 1:
                raise ValueError("Expected exactly one visible DB branch")
            walk(root, 0, meta[0])
        data = self.read_many(paths, mode) if paths else {
            "items": [], "count": 0, "complete": False, "observed_at": _now()}
        for row, dtype in zip(data["items"], types):
            row["datatype"] = dtype
        data.update(var=root, issues=issues, truncated=truncated, browse_requests=requests,
                    complete=data["complete"] and not issues and not truncated)
        return data

    def _group(self, methods, redundancy_id):
        rh = _redundancy(redundancy_id)
        available = set(self.client.status()["methods"])
        calls = [(m, rh if m in _PER_CPU else {}) for m in methods if m in available]
        results = self.client.batch(calls) if calls else []
        if len(results) != len(calls):
            raise ValueError("Incomplete PLC Web API batch")
        data = {}
        errors = {m: {"code": -32601, "message": "Not advertised by this PLC"}
                  for m in methods if m not in available}
        for (method, _), reply in zip(calls, results):
            if reply.get("ok") is True and reply.get("result") is not None:
                data[method] = reply["result"]
            else:
                errors[method] = reply.get("error") or {
                    "code": "INVALID_VALUE", "message": "No result"}
        return {"values": data, "errors": errors, "complete": not errors,
                "observed_at": _now(), **rh}

    def cpu_status(self, details=False, redundancy_id=None):
        method = "Plc.ReadOperatingMode"
        if type(details) is not bool:
            raise ValueError("details must be boolean")
        if details:
            methods = ((method, "Plc.ReadModeSelectorState") + _CPU_INFO["time"]
                       + _CPU_INFO["identity"] + _CPU_INFO["performance"])
            out = self._group(methods, redundancy_id)
            raw = out["values"].pop(method, None)
        else:
            params = _redundancy(redundancy_id)
            raw = self.client.call(method, params)
            out = {"observed_at": _now(), **params}
        known = ("run", "stop", "startup", "hold", "stop_self_init", "run_redundant",
                 "syncup", "run_syncup", "remote_unknown", "unknown")
        state = raw if raw in known else "unknown"
        good = state not in ("unknown", "remote_unknown")
        if not good:
            out["complete"] = False
            out.setdefault("errors", {}).setdefault(method, {
                "code": "UNKNOWN_STATE", "message": "No definite CPU mode available"})
        return {**out, "source": method, "operating_mode": state.upper(),
                "raw_mode": raw, "good": good}

    def cpu_info(self, section="performance", redundancy_id=None):
        if section not in _CPU_INFO:
            raise ValueError("Unknown CPU information section")
        return {"section": section, **self._group(_CPU_INFO[section], redundancy_id)}

    def _language(self, language):
        if language not in ("auto", ""):
            if not re.fullmatch(r"[a-zA-Z]{2,8}(?:-[a-zA-Z0-9]{1,8}){0,4}", _text(language)):
                raise ValueError("Use a language tag such as zh-CN, en-US or auto")
            return language
        if "Project.ReadLanguages" in self.client.status()["methods"]:
            langs = self.client.call("Project.ReadLanguages", {})
            active = [l["language"] for l in langs["languages"]
                      if l.get("active", True) and l.get("language")]
            for preferred in ("zh-cn", "zh", "en-us", "en"):
                for tag in active:
                    if tag.lower() == preferred:
                        return tag
            if active:
                return active[0]
        return "en-US"

    def _events(self, method, params):
        result = self.client.call(method, params)
        total_key = "count_total" if method == "Syslog.Browse" else "count_current"
        if not isinstance(result, dict) or type(result.get(total_key)) is not int:
            raise ValueError("Missing PLC event count")
        entries = result.get("entries", [])
        cap = params.get("count", 1)
        if not isinstance(entries, list) or len(entries) > cap:
            raise ValueError("Invalid PLC event collection")
        data = {**result, "method": method, "entries": entries,
                "returned": len(entries), "observed_at": _now()}
        if "language" in params:
            data["requested_language"] = params["language"]
            if result.get("language") == "invalid":
                data["warning"] = "Language unavailable. Event IDs may have no localized text."
            if result[total_key] > 0 and cap > 0 and not entries:
                data["warning"] = "PLC reports events but returned no entries."
        return data

    def diagnostic_buffer(self, language="auto", count=20, detailed=False):
        _int("count", count, 0, 100)
        if type(detailed) is not bool:
            raise ValueError("detailed must be boolean")
        attrs = ["short_text", "long_text", "help_text"] if detailed else ["short_text"]
        return self._events("DiagnosticBuffer.Browse", {
            "language": self._language(language), "count": count,
            "filters": {"mode": "include", "attributes": attrs}})

    def alarms(self, language="auto", count=20, alarm_id=""):
        _int("count", count, 0, 100)
        # Some firmware rejects count + alarm_id. Use only the unique ID for a single alarm.
        extra = {"alarm_id": _text(alarm_id)} if alarm_id != "" else {"count": count}
        return self._events("Alarms.Browse", {"language": self._language(language), **extra})

    def syslog(self, count=20, first=0, redundancy_id=None):
        _int("count", count, 0, 20)
        _int("first", first, 0, 2**64 - 1)
        return self._events("Syslog.Browse", {
            "count": count, "first": first, **_redundancy(redundancy_id)})

    def technology(self, targets=None, mode="simple"):
        if targets is not None:
            return self._read_many("Technology.Read", targets, mode)
        result = self.client.call("Technology.BrowseObjects", {})
        return {**result, "observed_at": _now()}

    def modules(self, view="browse", hwid=None, language="auto", im_number=0, im_type="actual"):
        if view not in _MODULES:
            raise ValueError("Unknown module view")
        params = {}
        if hwid is not None or view != "browse":
            params["hwid"] = _int("hwid", hwid, 0, 65535)
        if view == "browse":
            params["mode"] = "children"
        elif view == "status":
            params["language"] = self._language(language)
        elif view == "leds" and hwid not in (49, 65149, 65349):
            raise ValueError("ReadLeds requires CPU HWID 49, 65149 or 65349")
        elif view == "identification":
            if im_type not in ("actual", "configured"):
                raise ValueError("Specify actual or configured")
            params.update(type=im_type, number=_int("im_number", im_number, 0, 3))
        result = self.client.call(_MODULES[view], params)
        return {"method": _MODULES[view], "parameters": params,
                "result": result, "observed_at": _now()}
