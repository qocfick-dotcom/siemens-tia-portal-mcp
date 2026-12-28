"""Combine existing Openness definitions and the guarded runtime snapshot operation."""

import math
import re
import struct
import tempfile
import time
import xml.etree.ElementTree as ET
from datetime import datetime
from itertools import islice
from pathlib import Path

from src.mcp.queries import snapshot
from src.mcp.schemas import base_response
from src.mcp_session_guard import is_disposed
from src.s7_runtime_service import S7RuntimeService


def _bounds(offset, limit):
    if not 0 <= offset <= 1_000_000 or not 1 <= limit <= 200:
        raise ValueError("Expected offset 0..1000000 and limit 1..200")


def _sample(session, protocol, rows):
    selected = [row for row in rows if "target" in row]
    if not selected:
        return None
    result = snapshot(session, protocol, [row["target"] for row in selected])
    samples = result.get("data", {}).get("result", {}).get("items", [])
    if len(samples) != len(selected):
        if not result.get("ok"):
            return result
        raise RuntimeError("Wrong number of samples, cannot match them to the requested rows")
    for row, sample in zip(selected, samples):
        valid = sample.get("quality") == "Good" if protocol == "s7" else sample.get("good") is True
        row["good"] = bool(valid and sample.get("ok") is True and sample.get("value") is not None)
        row["observed_at"] = sample.get("observed_at") or sample.get("timestamp")
        if row["good"]:
            row["value"] = sample["value"]
        else:
            row["error"] = sample.get("error") or "Invalid or missing sample"
    return None


def _page(action, protocol, rows, offset, more, **fields):
    bad = [row["index"] for row in rows if not row.get("good")]
    data = dict(protocol=protocol, items=rows, offset=offset, count=len(rows), truncated=more,
                observed_at=time.time(), invalid_indexes=bad, **fields)
    if bad:
        return base_response(False, action, data=data, error={
            "code": "RUNTIME.BAD_QUALITY", "category": "quality",
            "message": "One or more rows could not be sampled. Check invalid_indexes."})
    return base_response(True, action, data=data)


_ABS = re.compile(r"%?(?:[IQM](?:[BWDL]\d+|X?\d+\.[0-7])|DB\d+\.DB(?:[BWDL]\d+|X\d+\.[0-7]))", re.I)


def _watch_target(manager, protocol, name, address):
    if protocol == "webapi":
        symbol = name or address
        if (not symbol or symbol.startswith("%") or _ABS.fullmatch(symbol)
                or len(symbol) > 1024 or re.search(r'[\x00-\x1f]', symbol)):
            raise ValueError("No supported Web API symbol")
        return symbol
    # Only use an existing mapping or a complete explicit address, never a guessed DB offset.
    direct = address or name
    explicit = S7RuntimeService.parse_address(direct) if _ABS.fullmatch(direct) else None
    if name and not name.startswith("%"):
        symbol = re.sub(r'^"([^"]+)"(?=\.|$)', r'\1', name)
        try:
            spec = manager.s7_resolve(target=symbol)
        except ValueError:
            spec = None
        if spec and spec.get("symbol"):
            if explicit and any(spec[k] != getattr(explicit, k)
                                for k in ("area", "db_number", "byte", "bit", "size")):
                raise ValueError("Catalog symbol disagrees with the explicit address")
            return symbol
    if explicit:
        # Resolve using the very same text the guarded S7 reader will use.
        if manager.s7_resolve(target=direct)["address_key"] != explicit.key:
            raise ValueError("Explicit address conflicts with the symbol catalog")
        return direct
    raise ValueError("No catalog symbol or complete standard S7 address")


def watch_table_live(session, table_name, protocol, offset=0, limit=100):
    _bounds(offset, limit)
    if protocol not in ("s7", "webapi"):
        raise ValueError("Choose s7 or webapi")
    tables = session.manager.plc_software.WatchAndForceTableGroup.WatchTables
    table = tables.Find(table_name)
    if table is None:
        raise ValueError("Watch table not found")
    entries = list(islice(table.Entries, offset, offset + limit + 1))
    rows = []
    for index, entry in enumerate(entries[:limit], offset):
        row = dict(index=index, good=False)
        rows.append(row)
        try:
            name = str(entry.Name or "").strip()
            address = str(entry.Address or "").strip()
            row.update(name=name, address=address)
            row["target"] = _watch_target(session.manager, protocol, name, address)
        except (ValueError, AttributeError) as exc:
            row["error"] = str(exc)
    return _sample(session, protocol, rows) or _page(
        "watch_table_live", protocol, rows, offset, len(entries) > limit, table_name=table_name)


def _export_snapshot(block, output):
    from Siemens.Engineering import ExportOptions
    from Siemens.Engineering.SW.Blocks import InterfaceSnapshot
    from System.IO import FileInfo

    service = block.GetService[InterfaceSnapshot]()
    if service is None:
        raise ValueError("The block does not provide a DB snapshot service")
    service.Export(FileInfo(str(output)), ExportOptions.WithReadOnly)


def _saved_values(block, block_name, members, offset, limit):
    # SnapshotValues can be namespaced. Retain only the requested page, including missing members.
    wanted = members[offset:offset + limit] if members is not None else None
    keep = set(wanted or [])
    found = {}
    meta = {}
    total = 0
    with tempfile.TemporaryDirectory(prefix="superplc_snapshot_") as tmp:
        path = Path(tmp) / "snapshot.xml"
        _export_snapshot(block, path)
        with path.open("rb") as stream:
            for _, node in ET.iterparse(stream):
                tag = node.tag.rsplit("}", 1)[-1]
                if tag in ("SnapshotDate", "StructureModified", "Name"):
                    meta[tag] = node.text
                elif tag == "Value" and "Path" in node.attrib:
                    member = node.attrib["Path"]
                    if member in keep or (wanted is None and offset <= total < offset + limit):
                        found[member] = dict(snapshot_value=node.text, data_type=node.get("Type"))
                    total += 1
                node.clear()
    if meta.get("Name") and meta["Name"] != block_name:
        raise ValueError("Exported snapshot does not belong to the selected DB")
    page = wanted if wanted is not None else list(found)
    rows = []
    for index, member in enumerate(page, offset):
        row = dict(index=index, member=member, good=False, **found.get(member, {}))
        target = f'"{block_name}"' + ("" if member.startswith("[") else ".") + member
        if 1 <= len(target) <= 1024 and member.strip() and not re.search(r'[\x00-\x1f]', member):
            row["target"] = target
        else:
            row["error"] = "Invalid DB member path"
        rows.append(row)
    return meta, rows, total, (len(members) if members is not None else total) > offset + limit


def _structure_changed(meta):
    try:
        def stamp(key):
            text = meta[key]
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                raise ValueError("Missing timestamp offset")
            # Keep the seventh digit in .NET timestamps when both times are in one microsecond.
            extra = re.search(r"\.(\d{6})(\d)", text)
            return dt, int(extra[2]) if extra else 0
        return stamp("StructureModified") > stamp("SnapshotDate")
    except (KeyError, TypeError, ValueError, AttributeError):
        return None


def _equal(dtype, old, live):
    """Compare only known STEP 7 literal representations, never coerce unknowns to False."""
    if not dtype or old is None:
        return None
    kind = dtype.upper()
    text = old.strip()
    try:
        if kind == "BOOL" and type(live) is bool and text.upper() in ("TRUE", "FALSE"):
            return (text.upper() == "TRUE") == live
        if kind in ("INT", "DINT", "SINT", "LINT", "UINT", "UDINT", "USINT", "ULINT",
                    "BYTE", "WORD", "DWORD", "LWORD"):
            if type(live) is not int and not (kind in ("LINT", "ULINT", "LWORD") and isinstance(live, str)):
                return None
            literal = text.upper().removeprefix(kind + "#").replace("_", "")
            base, sep, digits = literal.partition("#")
            if sep and base not in ("2", "8", "10", "16"):
                return None
            return (int(digits, int(base)) if sep else int(literal)) == int(live)
        if kind in ("REAL", "LREAL") and type(live) in (float, int):
            n = float(text)
            if math.isfinite(n) and math.isfinite(live):
                if kind == "REAL":
                    return struct.pack(">f", n) == struct.pack(">f", live)
                return n == live
        if kind.startswith(("STRING", "WSTRING")) and isinstance(live, str):
            if len(text) >= 2 and text[0] == text[-1] and text[0] in ("'", '"') and "$" not in text:
                return text[1:-1] == live
    except (ValueError, OverflowError, struct.error):
        pass
    return None


def db_snapshot_compare(session, block_name, members=None, offset=0, limit=100):
    _bounds(offset, limit)
    if members is not None and (not isinstance(members, list) or not 1 <= len(members) <= 200):
        raise ValueError("Expected 1..200 relative DB member names")
    block = session.manager._project_service._find_block(block_name)
    if block is None:
        raise ValueError("Block not found")
    name = str(block.Name)
    meta, rows, total, more = _saved_values(block, name, members, offset, limit)
    changed = _structure_changed(meta)
    failed = _sample(session, "webapi", rows)
    if failed:
        return failed
    for row in rows:
        equal = None
        if not row["good"]:
            row["reason"] = "live_value_unavailable"
            # Access flags are engineering metadata only, never proof of runtime access.
            try:
                member = block.Interface.Members.Find(row["member"])
                flag = member.GetAttribute("ExternalAccessible")
                if type(flag) is bool:
                    row["external_accessible"] = flag
            except Exception as exc:
                if is_disposed(exc):
                    raise
        elif "snapshot_value" not in row:
            row["reason"] = "no_saved_value"
        elif changed is not False:
            row["reason"] = "structure_changed" if changed else "unverified_snapshot_dates"
        else:
            equal = _equal(row["data_type"], row["snapshot_value"], row["value"])
            if equal is None:
                row["reason"] = "unsupported_literal_or_type"
        row["comparison"] = "unknown" if equal is None else ("same" if equal else "different")
    return _page("db_snapshot_compare", "webapi", rows, offset, more,
                 block_name=name, SnapshotDate=meta.get("SnapshotDate"),
                 StructureModified=meta.get("StructureModified"), structure_changed=changed,
                 snapshot_count=total, has_snapshot=bool(total))
