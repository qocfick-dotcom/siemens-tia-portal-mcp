"""File-only LAD operations. Never attach to TIA or synchronize a workspace."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import tempfile
import xml.etree.ElementTree as ET

from .drawing import draw
from .graph import block_of, encode, inspect, parse, require

LIMIT = 16 * 1024 * 1024
SPECS = {"superplc_lad_" + op for op in ("write", "validate", "patch", "read", "compare")}


def file_path(value, suffixes=(".xml",)):
    path = Path(value)
    require(path.is_absolute() and path.suffix.lower() in suffixes,
            f"expected an absolute path with extension {suffixes}")
    return path


def read_bytes(path):
    with path.open("rb") as f:
        data = f.read(LIMIT + 1)
    require(0 < len(data) <= LIMIT, f"{path.name} is empty or exceeds 16 MiB")
    return data


def sha(data):
    return hashlib.sha256(data).hexdigest()


def xsd_check(doc, *, required=False):
    """Use trusted local Siemens XSDs, never schema locations from a document."""
    folder = Path(__file__).resolve().parents[2] / "schema/PublicAPI/V20/Schemas"
    files = {"FlgNet": "SW.PlcBlocks.LADFBD_v5.xsd", "Sections": "SW.InterfaceSections_v5.xsd"}
    if not all((folder / f).is_file() for f in files.values()):
        require(not required, f"install V20 PublicAPI schemas under {folder}")
        return "unavailable"
    import clr
    clr.AddReference("System.Xml")
    from System.IO import StringReader
    from System.Xml import XmlReader, XmlReaderSettings, XmlUrlResolver, ValidationType
    from System.Xml.Schema import XmlSchemaSet
    for tag, file in files.items():
        settings = XmlReaderSettings()
        settings.XmlResolver = None
        settings.ValidationType = ValidationType.Schema
        schemas = XmlSchemaSet()
        schemas.XmlResolver = XmlUrlResolver()
        schemas.Add(None, str(folder / file))
        schemas.Compile()
        settings.Schemas = schemas
        # These XSDs define unqualified fragments, with v5 checked by inspect().
        for part in doc.iter(tag):
            if tag == "Sections" and not part.get("xmlns"):
                continue  # Nested structures are validated with the parent interface.
            text = ET.tostring(part, encoding="unicode").replace(' xmlns="' + part.get("xmlns") + '"', "", 1)
            reader = XmlReader.Create(StringReader(text), settings)
            try:
                while reader.Read():
                    pass
            finally:
                reader.Dispose()
    return "passed"


def compare(left, right):
    header = [k for k in left if k != "networks" and left[k] != right[k]]
    before, after = left["networks"], right["networks"]
    changes = []
    for i in range(max(len(before), len(after))):
        if i >= min(len(before), len(after)):
            fields = ["added" if i >= len(before) else "removed"]
        else:
            fields = [k for k in before[i] if before[i][k] != after[i][k]]
        if fields:
            changes.append({"network_index": i + 1, "fields": fields})
    return dict(equal=not header and not changes, header=header, changed_count=len(changes),
                changes=changes[:100], truncated=len(changes) > 100)


def patch(doc, network_index, operation, drawing=None):
    objects = block_of(doc).find("ObjectList")
    units = objects.findall("SW.Blocks.CompileUnit")
    require(operation in {"insert", "replace", "delete"}, "invalid patch operation")
    require(type(network_index) is int and 1 <= network_index <= len(units) + (operation == "insert"),
            "network_index is 1-based and must be in range")
    start = max(int(e.get("ID"), 16) for e in doc.iter() if e.get("ID")) + 1
    offset = list(objects).index(units[min(network_index, len(units)) - 1]) + (network_index > len(units))
    if operation == "delete":
        require(drawing is None and len(units) > 1, "delete needs no drawing and must leave a network")
    else:
        fragment = draw(drawing or "", fragment=True, start_id=start)
        require(len(fragment) == 1, "pass exactly one network, starting with >")
        objects.insert(offset, fragment[0])
    if operation != "insert":
        objects.remove(units[network_index - 1])


def _store(path, data, original):
    # New files are created exclusively. Only a reviewed in-place patch may replace a file.
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, suffix=".tmp") as f:
        stage = Path(f.name)
        try:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        except Exception:
            f.close()
            stage.unlink(missing_ok=True)
            raise
    try:
        if original is None:
            os.link(stage, path)
        else:
            require(not path.is_symlink() and read_bytes(path) == original, "source changed before patch")
            os.replace(stage, path)
    finally:
        stage.unlink(missing_ok=True)


def run(name, args):
    op = name.removeprefix("superplc_lad_")
    raw = None
    if op == "write":
        require(("source_path" in args) != ("drawing" in args), "pass either drawing or source_path")
        source = args.get("drawing")
        if source is None:
            source = read_bytes(file_path(args["source_path"], (".lad",))).decode("utf-8-sig")
        doc = draw(source, title=args.get("title"))
    else:
        src = file_path(args["source_path"])
        raw = read_bytes(src)
        doc = parse(raw)
        if op == "patch":
            inspect(doc)
            patch(doc, args["network_index"], args["operation"], args.get("drawing"))
    decoded = inspect(doc)
    networks = decoded["networks"]
    result = {k:decoded[k] for k in ("name", "number", "kind", "language")}
    result.update(network_count=len(networks), actions=sum(len(n["actions"]) for n in networks))
    if raw is not None:
        result["source_digest"] = sha(raw)
    if op == "read":
        start, size = args.get("network_index", 1), args.get("limit", 5)
        require(type(start) is int and type(size) is int and 1 <= start <= len(networks)
                and 1 <= size <= 50, "invalid network range")
        result.update(texts=decoded["texts"], interface=decoded["interface"],
                      networks=[dict(network_index=i, **networks[i-1])
                                for i in range(start, min(start + size, len(networks) + 1))],
                      next_index=start + size if start + size <= len(networks) else None)
    elif op == "compare":
        right = inspect(parse(read_bytes(file_path(args["compare_with"]))))
        result.update(compare(decoded, right))
    else:
        result["xsd"] = xsd_check(doc, required=args.get("require_xsd", False))
        if op in ("write", "patch"):
            out = file_path(args["output_path"])
            require(type(args.get("dry_run", True)) is bool, "expected boolean dry_run")
            inplace = op == "patch" and src == out
            require(not out.is_symlink() and (inplace or not out.exists()), "refusing to replace another file")
            data = encode(doc)
            require(len(data) <= LIMIT and inspect(parse(data)) == decoded, "serialization check failed")
            result.update(output_path=str(out), digest=sha(data), status="dry_run_ok")
            if not args.get("dry_run", True):
                if inplace:
                    require(args.get("source_digest") == sha(raw), "in-place patch requires matching source_digest")
                if "expected_digest" in args:
                    require(args["expected_digest"] == sha(data), "drawing or options changed")
                _store(out, data, raw if inplace else None)
                require(read_bytes(out) == data, "local write could not be verified")
                result["status"] = "written"
    return result
