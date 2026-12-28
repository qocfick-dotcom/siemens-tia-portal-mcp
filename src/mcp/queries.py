"""MCP discovery, bounded reads and receipt APIs. Writes stay on their original tools."""

from __future__ import annotations
import json
import time
from src.mcp.jobs import progress
from src.mcp.scheduler import ASYNC_READ, ENGINEERING
from src.mcp.schemas import base_response
from src.mcp_session_guard import CLIENT, failure, is_disposed

LIVE_TABLES = {"superplc_watch_table_live", "superplc_db_snapshot_compare"}
QUERY_NAMES = {"superplc_" + k for k in ("session", "resolve", "inspect", "batch", "snapshot")} | LIVE_TABLES
BATCH = ENGINEERING - {"superplc_session", "superplc_status", "superplc_batch"}
KINDS = ("block", "tag_table", "type", "tag", "device", "screen", "hmi_tag")
TEXT = {"type": "string", "minLength": 1}
ARGS = {"type": "object"}
WAIT = {"type": "integer", "minimum": 0, "maximum": 3000}


def enum(values):
    return {"type": "string", "enum": sorted(values)}


def array(item, maximum):
    return {"type": "array", "items": item, "minItems": 1, "maxItems": maximum}


def obj(properties, required=()):
    return {
        "type": "object",
        "properties": properties,
        "additionalProperties": False,
        "required": list(required),
    }


def spec(name, description, properties, *required):
    return dict(
        name="superplc_" + name,
        description=description,
        inputSchema=obj(properties, required),
        metadata=dict(
            danger_level="low",
            requires_connection=name in ("resolve", "inspect", "batch", "snapshot") or "superplc_" + name in LIVE_TABLES,
            category="query",
        ),
        annotations={"readOnlyHint": True},
    )


PUBLIC_SPECS = [
    spec(
        "session",
        "Verify and bind the current TIA PID, path and PLC without walking the tree. Equivalent to status(include_tree_preview=false).",
        {},
    ),
    spec(
        "resolve",
        "Search engineering metadata by name, type/number or address. Time-stamped hints only. Use refresh for external edits.",
        dict(
            query={"type": "string"},
            kinds=array(enum(KINDS), len(KINDS)),
            refresh={"type": "boolean"},
            limit={"type": "integer", "minimum": 1, "maximum": 250},
            offset={"type": "integer", "minimum": 0},
        ),
    ),
    spec(
        "inspect",
        "Read fresh source and/or cross references of named blocks under the current binding. Returns individual source pages.",
        dict(
            names=array(TEXT, 32),
            include=array(enum(("source", "references", "metadata")), 3),
            offset={"type": "integer", "minimum": 0},
            limit={"type": "integer", "minimum": 1, "maximum": 64000},
        ),
        "names",
    ),
    spec(
        "batch",
        "Combine 2–16 different read-only steps. For one step call its tool directly. Stops on first failure.",
        dict(steps=array(obj(dict(tool=enum(BATCH), arguments=ARGS), ("tool",)), 16)),
        "steps",
    ),
    spec(
        "snapshot",
        "Read live values on an already verified S7, OPC UA or Web API connection. Bad or missing samples fail the snapshot.",
        dict(protocol=enum(("s7", "opcua", "webapi")), targets=array(TEXT, 200)),
        "protocol",
        "targets",
    ),
    spec(
        "watch_table_live",
        "Read a page of a bound TIA watch table via verified Web API symbols or classic S7 addresses. Never processes force tables or modify values.",
        dict(table_name=TEXT, protocol=enum(("webapi", "s7")),
             offset=dict(type="integer", minimum=0, maximum=1000000), limit=dict(type="integer", minimum=1, maximum=200)),
        "table_name", "protocol",
    ),
    spec(
        "db_snapshot_compare",
        "Compare the existing TIA DB snapshot against a verified Web API session. Check both target identities. No new snapshot or restore.",
        dict(block_name=TEXT, members=array(TEXT, 200),
             offset=dict(type="integer", minimum=0, maximum=1000000), limit=dict(type="integer", minimum=1, maximum=200)),
        "block_name",
    ),
    spec(
        "submit",
        "Submit a bounded read-only job. Accepted does not mean completed. Follow the event_id with superplc_job.",
        dict(tool=enum(ASYNC_READ), arguments=ARGS, priority=enum(("interactive", "background"))),
        "tool",
    ),
    spec(
        "job",
        "Inspect one original event. Submitted read content is available to the original client for a limited time.",
        dict(event_id=TEXT, wait_ms=WAIT),
        "event_id",
    ),
    spec(
        "events",
        "Poll the broker's bounded event history with a cursor. No PLC I/O. On reset discard the old cursor.",
        dict(after={"type": "integer", "minimum": 0}, wait_ms=WAIT),
    ),
]
SCHEMAS = {s["name"]: s["inputSchema"] for s in PUBLIC_SPECS}


def validate(value, schema):
    if "anyOf" in schema:
        for variant in schema["anyOf"]:
            try:
                validate(value, variant)
                return
            except ValueError:
                continue
        raise ValueError("Argument does not match any supported value type")
    kind = schema["type"]
    if kind == "number":
        if type(value) not in (int, float):
            raise ValueError("Expected a number")
        return
    if type(value) != {"string": str, "boolean": bool, "integer": int, "object": dict, "array": list}[kind]:
        raise ValueError("Invalid argument type, expected " + kind)
    if "enum" in schema and value not in schema["enum"]:
        raise ValueError("Unsupported choice or operation")
    if kind == "object" and "properties" in schema:
        if value.keys() - schema["properties"].keys() or set(schema["required"]) - value.keys():
            raise ValueError("Missing or unexpected query arguments")
        for k, v in value.items():
            validate(v, schema["properties"][k])
    elif kind == "array":
        if not schema["minItems"] <= len(value) <= schema["maxItems"]:
            raise ValueError("Query list length is out of range")
        for item in value:
            validate(item, schema["items"])
    elif kind == "integer" and not schema.get("minimum", 0) <= value <= schema.get("maximum", 2**63 - 1):
        raise ValueError("Number out of range")
    elif kind == "string" and not schema.get("minLength", 0) <= len(value.strip()) <= schema.get("maxLength", 512):
        raise ValueError("Invalid string length")


def route_control(broker, request, client):
    params = request.get("params") or {}
    name = params.get("name") or params.get("tool")
    if request.get("id") is None or name not in SCHEMAS:
        return None
    args = params.get("arguments", params.get("input", {}))
    loop = broker.loop
    jobs = loop.scheduler.jobs
    rid = request.get("id")
    try:
        if "arguments" in params and "input" in params:
            raise ValueError("Specify arguments only once")
        validate(args, SCHEMAS[name])
        if name in QUERY_NAMES:
            return None
        wait = args.get("wait_ms", 0)
        if name == "superplc_submit":
            return loop._handle_tool_call(
                rid,
                {"name": args["tool"], "arguments": args.get("arguments", {})},
                deferred=True,
                background=args.get("priority") == "background",
            )
        if name == "superplc_job":
            key = args["event_id"]
            row = jobs.query(key, client, wait)
            if row is None:
                health = broker.session.health()
                row = next(
                    (
                        e
                        for e in (health["recovery_required"], health["last_change"], health["last_event"])
                        if e and e.get("event_id") == key
                    ),
                    None,
                )
                if row and row is health["recovery_required"]:
                    row = dict(row, state="unknown", recovery_required=True)
            response = (
                base_response(True, "job", data=row)
                if row
                else failure(
                    "JOB.NOT_FOUND",
                    "Unknown or expired receipt. Verify the original operation before any change.",
                )
            )
        else:
            data = jobs.events(args.get("after", 0), wait)
            response = base_response(True, "events", data=dict(data, instance=broker.session.instance))
    except ValueError as exc:
        response = base_response(False, name, error=exc)
    return {
        "jsonrpc": "2.0",
        "id": rid,
        "result": {
            "isError": not response["ok"],
            "content": [{"type": "text", "text": json.dumps(response, ensure_ascii=True, default=str)}],
        },
    }


def _resolve(service, args):
    kinds = args.get("kinds", ["block", "tag_table", "type"])
    rows = service.inventory(list(dict.fromkeys(kinds)), args.get("refresh", False))
    q = args.get("query", "").strip().casefold()

    def match(r):
        key = r["type"].lower().replace("plc", "")
        return (
            q in r["name"].casefold()
            or q == key + str(r.get("number", ""))
            or q == str(r.get("address", "")).casefold()
            or q in r.get("group_path", "").casefold()
        )

    rows = [r for r in rows if match(r)]
    start = args.get("offset", 0)
    return dict(
        total=len(rows),
        items=rows[start : start + args.get("limit", 50)],
        offset=start,
        generation=service._index_generation,
        live_values=False,
    )


def _inspect(session, args):
    service = session.manager._project_service
    names = list(dict.fromkeys(n.strip() for n in args["names"]))
    include = args.get("include", ["source", "metadata"])
    output = {}
    if "metadata" in include or "source" in include:
        progress("resolve")
        blocks = service._blocks_at(names)
        items = []
        for i, name in enumerate(names, 1):
            progress(f"inspect {i}/{len(names)}")
            obj = blocks[name]
            item = service._block_meta(obj) if "metadata" in include else {"name": name}
            if "source" in include:
                source = service._read_single_block(name, obj)
                start = args.get("offset", 0)
                item.update(
                    source=source[start : start + args.get("limit", 12000)], offset=start, length=len(source)
                )
                item["truncated"] = start + len(item["source"]) < len(source)
            items.append(item)
        output["items"] = items
    if "references" in include:
        progress("references")
        ref = session.call("superplc_xref", dict(object_names=names, object_kind="block"))
        if not ref.get("ok"):
            return ref
        output["references"] = ref["data"]["result"]
    return base_response(True, "inspect", data=output)


def snapshot(session, protocol, targets):
    # Re-enter the guard with the original client binding and original read contract.
    payload = {"node_ids" if protocol == "opcua" else "targets": targets}
    reply = session.call("superplc_" + protocol + "_read_many", payload)
    if not reply.get("ok"):
        return reply
    result = reply["data"]["result"]
    rows = result.get("items", [])
    bad = []
    for i, row in enumerate(rows):
        good = row.get("quality") == "Good" if protocol == "s7" else row.get("good") is True
        if row.get("ok") is not True or not good or "value" not in row:
            bad.append(i)
            row.pop("value", None)
    data = dict(protocol=protocol, result=result, invalid_indexes=bad, observed_at=time.time())
    if bad or len(rows) != len(targets):
        return base_response(
            False,
            "snapshot",
            data=data,
            error=dict(
                code="RUNTIME.BAD_QUALITY",
                category="quality",
                message="Incomplete or invalid samples. Do not use invalid values.",
            ),
        )
    return base_response(True, "snapshot", data=data)


def handle_query(session, name, args):
    """All direct work runs on the original STA with live per-client session validation."""
    try:
        validate(args, SCHEMAS[name])
        if name == "superplc_snapshot":
            return snapshot(session, **args)
        if name == "superplc_session":
            result = session.call("superplc_status", {"include_tree_preview": False})
            result["action"] = "session"
            return result
        if session.handover.blocks(name, args):
            return failure("SESSION.LEGACY_ACTIVE", "Waiting for legacy clients to exit.")
        if session.manager.portal is None:
            return failure("PRECONDITION.NOT_CONNECTED", "No active TIA session.")
        denied = session._refresh_target()
        if denied:
            return denied
        if not session.target or CLIENT.get() not in session.bound["tia"]:
            return failure("SESSION.TARGET_CHANGED", "Verify superplc_session for this client first.")
        generation = session.generation()
        if name in LIVE_TABLES:
            # Composite reads run exclusively on the STA. Both sessions must
            # already belong to this client before any engineering data is read.
            from src.mcp.live_tables import watch_table_live, db_snapshot_compare
            protocol = args.get("protocol", "webapi")
            if CLIENT.get() not in session.bound[protocol] or protocol not in session.runtime_active:
                return failure("SESSION.TARGET_CHANGED", f"Verify superplc_{protocol}_status before reading this target.")
            status = session.call(f"superplc_{protocol}_status", {})
            if not status.get("ok"):
                return status
            connection = status["data"]["result"]
            if connection.get("connected") is not True:
                return failure("PRECONDITION.NOT_CONNECTED", f"Inactive {protocol} session.")
            fun = watch_table_live if name == "superplc_watch_table_live" else db_snapshot_compare
            result = fun(session, **args)
            result.setdefault("data", {})["live_target"] = {
                key: connection[key] for key in ("host", "port", "address", "rack", "slot", "tcp_port", "certificate_sha256")
                if key in connection
            }
        elif name == "superplc_resolve":
            result = base_response(True, "resolve", data=_resolve(session.manager._project_service, args))
        elif name == "superplc_inspect":
            result = _inspect(session, args)
        else:
            items = []
            for i, step in enumerate(args["steps"], 1):
                progress(f"batch {i}/{len(args['steps'])}")
                start = time.monotonic()
                row = session.call(step["tool"], step.get("arguments", {}))
                items.append(
                    dict(
                        tool=step["tool"], elapsed_ms=round(1000 * (time.monotonic() - start), 2), result=row
                    )
                )
                if not row.get("ok"):
                    return base_response(
                        False, "batch", data=dict(items=items, failed_step=i), error=row.get("error")
                    )
                if generation != session.generation():
                    return failure("SESSION.TARGET_CHANGED", "Target changed during batch.")
            result = base_response(True, "batch", data=dict(items=items))
        session._refresh_target()
        if generation != session.generation():
            return failure("SESSION.TARGET_CHANGED", "Discarded results after target change.")
        result.setdefault("data", {}).update(target=session.target, generation=generation[1])
        return result
    except Exception as exc:
        if name != "superplc_snapshot" and is_disposed(exc):
            session._forget_stale()
        raise
