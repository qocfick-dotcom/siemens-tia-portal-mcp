from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Optional

from src.tia_code_transform_service import compile_result_ok
from src.mcp.jobs import progress


class TiaProjectService:
    def __init__(self, manager: Any) -> None:
        self.manager = manager
        # Paths only. Never retain Openness handles or a live value between requests.
        self._block_paths = {}
        self._inventory = {}
        self._index_generation = 0

    def invalidate_index(self):
        self._block_paths.clear()
        self._inventory.clear()
        self._index_generation += 1

    def _blocks_at(self, names):
        """One traversal for misses. Check the actual block even on a path hit."""
        progress("block_lookup")
        root = self._ensure_plc().BlockGroup
        pending = dict.fromkeys(names)
        result = {}
        groups = {(): root}
        for name in tuple(pending):
            path = self._block_paths.get(name)
            if path is None:
                continue
            try:
                for i, part in enumerate(path):
                    if path[: i + 1] not in groups:
                        groups[path[: i + 1]] = groups[path[:i]].Groups.Find(part)
                block = groups[path].Blocks.Find(name)
                if block is not None and str(block.Name) == name:
                    result[name] = block
                    pending.pop(name)
                    continue
            except Exception as exc:
                from src.mcp_session_guard import is_disposed

                if is_disposed(exc):
                    raise
            self._block_paths.pop(name, None)
        if pending:
            progress("group_search")
            for group, path in self._paths(root):
                for name in tuple(pending):
                    block = group.Blocks.Find(name)
                    if block is not None:
                        self._block_paths[name] = path
                        result[name] = block
                        pending.pop(name)
                if not pending:
                    break
        if pending:
            raise RuntimeError("Block not found: " + ", ".join(pending))
        return result

    def _paths(self, group, path=()):
        yield group, path
        for child in group.Groups:
            yield from self._paths(child, (*path, str(child.Name)))

    def inventory(self, kinds, refresh=False):
        """Time-stamped discovery data. Actions always resolve again in TIA."""
        import time

        result = []
        for kind in kinds:
            hit = self._inventory.get(kind)
            if refresh or not hit or time.monotonic() - hit[0] >= 30:
                rows = []
                if kind == "block":
                    root = self._ensure_plc().BlockGroup
                    for group, path in self._paths(root):
                        for obj in group.Blocks:
                            row = self._brief_block(obj, "/".join((str(root.Name), *path)))
                            row["type"] = type(obj).__name__
                            self._block_paths[row["name"]] = path
                            rows.append(row)
                elif kind in ("tag_table", "type"):
                    iterator = self._iter_tag_tables if kind == "tag_table" else self._iter_plc_types
                    for obj, path in iterator():
                        rows.append({"name": str(obj.Name), "group_path": path, "type": type(obj).__name__})
                elif kind == "tag":
                    for table, path in self._iter_tag_tables():
                        table_path = path + "/" + str(table.Name)
                        for tag in table.Tags:
                            rows.append(
                                dict(
                                    name=str(tag.Name),
                                    group_path=table_path,
                                    type="tag",
                                    address=self._read_attr(tag, "LogicalAddress"),
                                )
                            )
                elif kind == "device":
                    project = self.manager.project

                    def devices(group, path):
                        if group is None:
                            return
                        for device in getattr(group, "Devices", ()):
                            rows.append(dict(name=str(device.Name), type="device", group_path=path))
                        for sub in getattr(group, "DeviceGroups", ()):
                            devices(sub, path + "/" + str(sub.Name))

                    devices(project, "Project")
                    devices(getattr(project, "UngroupedDevicesGroup", None), "Ungrouped")
                elif kind in ("screen", "hmi_tag"):
                    if not self.manager.hmi_connected or self.manager.hmi_software is None:
                        raise RuntimeError("No active Classic HMI binding.")
                    if kind == "screen":
                        data = self.manager.hmi_list_screens(limit=10000)
                        rows.extend(
                            dict(name=r["name"], group_path=r["folder_path"], type=kind)
                            for r in data["screens"]
                        )
                    else:
                        data = self.manager.hmi_list_tags(limit=10000)
                        rows.extend(
                            dict(
                                name=r["name"],
                                group_path=data["tag_table_name"],
                                type=kind,
                                address=r.get("address", ""),
                            )
                            for r in data["tags"]
                        )
                    if len(rows) >= 10000:
                        raise ValueError("HMI catalog limit exceeded, use scoped HMI tools")
                else:
                    raise ValueError("Unsupported inventory kind")
                hit = (time.monotonic(), time.time(), rows)
                self._inventory[kind] = hit
            result.extend(dict(row, kind=kind, observed_at=hit[1]) for row in hit[2])
        return result

    def _brief_block(self, block, group_name):
        return dict(
            name=self._read_attr(block, "Name"),
            number=self._read_attr(block, "Number"),
            language=self._read_attr(block, "ProgrammingLanguage"),
            group_path=group_name,
        )

    def _is_unicode_surrogate_error(self, exc: Exception) -> bool:
        msg = str(exc or "")
        return (
            isinstance(exc, UnicodeEncodeError)
            or "surrogates not allowed" in msg.lower()
            or "utf-16" in msg.lower() and "can't encode" in msg.lower()
        )

    def _normalize_member_path(self, path: str) -> str:
        path = self._sanitize_openness_text(path or "").strip()
        path = re.sub(r"\s+", "", path)
        path = path.replace("\u3002", ".")
        path = path.replace("['", "[").replace("']", "]")
        path = re.sub(r"\[(\d+)\]", r"[\1]", path)
        path = re.sub(r"\.+", ".", path).strip(".")
        return path

    def _strip_scl_identifier_quotes(self, value: str) -> str:
        value = str(value or "").strip()
        if len(value) >= 2 and value[0] == '"' and value[-1] == '"':
            return value[1:-1].replace('""', '"')
        return value

    def _extract_member_paths(self, text: str) -> set[str]:
        text = self._normalize_text(text or "")
        candidates: set[str] = set()
        # TIA/SCL allows international identifiers when they are quoted, e.g. "温度设定值".
        # Unquoted identifiers may also contain Unicode word characters in Python regex.
        assignment_pattern = re.compile(
            r'(?m)^\s*((?:"(?:[^"]|"")+")|(?:[^\s:=;<>"\']+))\s*:=\s*'
        )
        for m in assignment_pattern.finditer(text):
            candidates.add(self._normalize_member_path(self._strip_scl_identifier_quotes(m.group(1))))
        for m in re.finditer(r'Path="([^"]+)"', text):
            candidates.add(self._normalize_member_path(m.group(1)))
        return {c for c in candidates if c}

    def _ensure_plc(self):
        plc = getattr(self.manager, "plc_software", None)
        if plc is None:
            raise RuntimeError("SuperPLC is not connected to a PLC software target")
        return plc

    def _finalize_compile_after(self, result: dict) -> dict:
        compile_result = result.get("compile_result")
        if not isinstance(compile_result, dict) or compile_result.get("error"):
            return result
        if compile_result_ok(compile_result):
            return result
        error_count = int(compile_result.get("error_count", 0) or 0)
        result.update(
            {
                "status": "written_compile_failed",
                "compile_error": f"PLC compile finished with {error_count} error(s)",
            }
        )
        return result

    def _iter_block_groups(self, group, parent_path: str = "") -> Iterable[tuple[Any, str]]:
        group_name = str(getattr(group, "Name", "") or "").strip()
        current_path = "/".join(part for part in (parent_path, group_name) if part)
        yield group, current_path
        try:
            for child in group.Groups:
                yield from self._iter_block_groups(child, current_path)
        except Exception:
            return

    def _iter_blocks(self) -> Iterable[tuple[Any, str]]:
        root = self._ensure_plc().BlockGroup
        for group, group_path in self._iter_block_groups(root):
            try:
                for block in group.Blocks:
                    yield block, group_path
            except Exception:
                continue

    def _get_first_attr(self, obj: Any, names: list[str]) -> Any:
        for name in names:
            try:
                value = getattr(obj, name)
                if value is not None:
                    return value
            except Exception:
                continue
        return None

    def _iter_named_groups(self, root: Any, collection_names: list[str], parent_path: str = "") -> Iterable[tuple[Any, str]]:
        if root is None:
            return
        group_name = str(getattr(root, "Name", "") or "").strip()
        current_path = "/".join(part for part in (parent_path, group_name) if part)
        yield root, current_path
        groups = self._get_first_attr(root, collection_names)
        if groups is None:
            return
        try:
            for child in groups:
                yield from self._iter_named_groups(child, collection_names, current_path)
        except Exception:
            return

    def _iter_tag_tables(self) -> Iterable[tuple[Any, str]]:
        plc = self._ensure_plc()
        root = self._get_first_attr(plc, ["TagTableGroup", "PlcTagTableGroup", "TagTables"])
        for group, group_path in self._iter_named_groups(root, ["Groups"]):
            tables = self._get_first_attr(group, ["TagTables", "Tables"])
            if tables is None:
                continue
            try:
                for table in tables:
                    yield table, group_path
            except Exception:
                continue

    def _iter_plc_types(self) -> Iterable[tuple[Any, str]]:
        plc = self._ensure_plc()
        root = self._get_first_attr(plc, ["TypeGroup", "PlcTypeGroup", "DataTypeGroup", "PlcDataTypeGroup"])
        for group, group_path in self._iter_named_groups(root, ["Groups"]):
            types = self._get_first_attr(group, ["Types", "PlcTypes", "DataTypes"])
            if types is None:
                continue
            try:
                for plc_type in types:
                    yield plc_type, group_path
            except Exception:
                continue

    def _path_from_group_path(self, base: Path, group_path: str, fallback: str = "root") -> Path:
        parts = [self._safe_name(part, fallback) for part in str(group_path or "").split("/") if part]
        if not parts:
            parts = [fallback]
        target = base
        for part in parts:
            target = target / part
        return target

    def _find_block(self, block_name: str) -> Optional[Any]:
        block_name = str(block_name or "").strip()
        if not block_name:
            return None
        root = self._ensure_plc().BlockGroup
        for group, _group_path in self._iter_block_groups(root):
            try:
                block = group.Blocks.Find(block_name)
                if block is not None:
                    return block
            except Exception:
                pass
        return None

    def _read_attr(self, obj: Any, name: str, default=""):
        try:
            value = getattr(obj, name)
            return str(value) if value is not None else default
        except Exception:
            return default

    def _block_meta(self, block: Any, group_name: str = "") -> dict:
        return {
            "name": self._read_attr(block, "Name"),
            "number": self._read_attr(block, "Number"),
            "type": type(block).__name__,
            "language": self._read_attr(block, "ProgrammingLanguage"),
            "group": str(group_name or "").split("/")[-1] if group_name else "",
            "group_path": group_name,
            "tia_path": f"Program blocks/{group_name}" if group_name else "Program blocks",
            "is_consistent": self._read_attr(block, "IsConsistent"),
            "modified_date": self._read_attr(block, "ModifiedDate"),
            "compile_date": self._read_attr(block, "CompileDate"),
        }

    def _tag_table_meta(self, table: Any, group_path: str = "") -> dict:
        name = self._read_attr(table, "Name")
        return {
            "name": name,
            "type": type(table).__name__,
            "group": str(group_path or "").split("/")[-1] if group_path else "",
            "group_path": group_path,
            "tia_path": f"PLC tags/{group_path}/{name}" if group_path else f"PLC tags/{name}",
        }

    def _plc_type_meta(self, plc_type: Any, group_path: str = "") -> dict:
        name = self._read_attr(plc_type, "Name")
        return {
            "name": name,
            "type": type(plc_type).__name__,
            "group": str(group_path or "").split("/")[-1] if group_path else "",
            "group_path": group_path,
            "tia_path": f"PLC data types/{group_path}/{name}" if group_path else f"PLC data types/{name}",
            "modified_date": self._read_attr(plc_type, "ModifiedDate"),
        }

    def _tree_lines(self):
        plc = self._ensure_plc()
        yield f"PLC: {getattr(plc, 'Name', '')}"
        yield "Program blocks:"
        for block, group_name in self._iter_blocks():
            meta = self._brief_block(block, group_name)
            # A path from a preview is only a hint. Always verify the real name on a hit.
            if group_name and meta["name"]:
                self._block_paths[meta["name"]] = tuple(group_name.split("/")[1:])
            suffix = f" [{meta['language']}]" if meta.get("language") else ""
            number = f" #{meta['number']}" if meta.get("number") else ""
            group = f" ({meta['group_path']})" if meta.get("group_path") else ""
            yield f"- {meta['name']}{number}{suffix}{group}"
        yield "PLC tags:"
        for table, group_path in self._iter_tag_tables():
            meta = self._tag_table_meta(table, group_path)
            group = f" ({meta['group_path']})" if meta.get("group_path") else ""
            yield f"- {meta['name']}{group}"
        yield "PLC data types:"
        for plc_type, group_path in self._iter_plc_types():
            meta = self._plc_type_meta(plc_type, group_path)
            group = f" ({meta['group_path']})" if meta.get("group_path") else ""
            yield f"- {meta['name']}{group}"

    def get_project_tree(self, limit=None):
        lines, size = [], 0
        for line in self._tree_lines():
            lines.append(line)
            size += len(line) + 1
            if limit is not None and size > limit:
                break
        return "\n".join(lines)[:limit]

    def _generate_source(self, block: Any, extension: str) -> str:
        import System
        from System.Collections.Generic import List as NetList
        from Siemens.Engineering.SW.ExternalSources import GenerateOptions, IGenerateSource

        source_group = self._ensure_plc().ExternalSourceGroup
        fd, path = tempfile.mkstemp(prefix="superplc_", suffix=extension)
        os.close(fd)
        try:
            try:
                os.remove(path)
            except OSError:
                pass
            net_blocks = NetList[IGenerateSource]()
            net_blocks.Add(block)
            source_group.GenerateSource(net_blocks, System.IO.FileInfo(path), getattr(GenerateOptions, "None"))
            return Path(path).read_text(encoding="utf-8-sig", errors="replace")
        finally:
            try:
                os.remove(path)
            except OSError:
                pass

    def _export_xml(self, block: Any) -> str:
        return self._export_object_xml(block)

    def _export_object_xml(self, obj: Any) -> str:
        import System
        from Siemens.Engineering import ExportOptions

        fd, path = tempfile.mkstemp(prefix="superplc_", suffix=".xml")
        os.close(fd)
        try:
            try:
                os.remove(path)
            except OSError:
                pass
            obj.Export(System.IO.FileInfo(path), ExportOptions.WithReadOnly)
            # errors=surrogatepass keeps lone surrogates from broken comments visible so we can strip them.
            text = Path(path).read_text(encoding="utf-8-sig", errors="surrogatepass")
            return self._sanitize_openness_text(text)
        finally:
            try:
                os.remove(path)
            except OSError:
                pass

    def _safe_name(self, value: str, fallback: str = "unnamed") -> str:
        value = str(value or "").strip() or fallback
        value = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", value)
        value = re.sub(r"\s+", " ", value).strip(" .")
        return value or fallback

    def _strip_invalid_unicode(self, value: Any) -> Any:
        if isinstance(value, str):
            return re.sub(r"[\ud800-\udfff]", "", value)
        if isinstance(value, dict):
            return {self._strip_invalid_unicode(k): self._strip_invalid_unicode(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self._strip_invalid_unicode(v) for v in value]
        if isinstance(value, tuple):
            return tuple(self._strip_invalid_unicode(v) for v in value)
        return value

    def _ascii_source_key(self, value: str, fallback: str = "source") -> str:
        normalized = self._safe_name(value, fallback)
        ascii_only = re.sub(r"[^0-9A-Za-z_.-]+", "_", normalized)
        ascii_only = re.sub(r"_+", "_", ascii_only).strip("._-")
        return ascii_only or fallback

    def _source_extension_for_block(self, block: Any) -> str:
        language = str(getattr(block, "ProgrammingLanguage", "") or "").upper()
        if "SCL" in language:
            return ".scl"
        if "STL" in language or "AWL" in language:
            return ".awl"
        type_name = type(block).__name__.lower()
        if "type" in type_name:
            return ".udt"
        if "data" in type_name or type_name.endswith("db"):
            return ".db"
        return ".scl"

    def _read_single_block(self, block_name: str, block=None) -> str:
        if block is None:
            block = self._find_block(block_name)
        if block is None:
            raise RuntimeError(f"Block not found: {block_name}")

        progress("source_export")
        meta = self._brief_block(block,"")
        meta["type"] = type(block).__name__
        language = str(meta.get("language") or "").upper()
        if "SCL" in language:
            body = self._generate_source(block, ".scl")
            kind = "SCL_SOURCE"
        elif "STL" in language or "AWL" in language:
            body = self._generate_source(block, ".awl")
            kind = "STL_SOURCE"
        else:
            body = self._export_xml(block)
            kind = "SIMATIC_ML_XML"

        header = [
            f"// SuperPLC block export: {meta.get('name')}",
            f"// kind: {kind}",
            f"// language: {meta.get('language')}",
            f"// number: {meta.get('number')}",
            f"// type: {meta.get('type')}",
            "",
        ]
        return "\n".join(header) + body

    def read_block_details(self, target_blocks):
        if isinstance(target_blocks, list):
            names = [str(x).strip() for x in target_blocks if str(x).strip()]
        elif isinstance(target_blocks, str) and "," in target_blocks:
            names = [x.strip() for x in target_blocks.split(",") if x.strip()]
        else:
            names = [str(target_blocks).strip()]
        if not names or not names[0]:
            raise RuntimeError("target_blocks is required")
        blocks = self._blocks_at(names)
        exports = {name: self._read_single_block(name, block) for name, block in blocks.items()}
        progress("format_result")
        languages = {name: self._read_attr(block, "ProgrammingLanguage") for name, block in blocks.items()}
        return "\n\n" + "\n\n// ----- NEXT BLOCK -----\n\n".join(exports[n] for n in names), languages

    def read_block(self, target_blocks):
        return self.read_block_details(target_blocks)[0]

    def _trace_write_scl(self, action: str, **data) -> None:
        try:
            log_dir = Path.cwd() / "logs"
            log_dir.mkdir(parents=True, exist_ok=True)
            payload = json.dumps(data, ensure_ascii=False, default=str)
            line = f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S.%f')[:-3]}] {action} | {payload}\n"
            with (log_dir / "write_scl_block_trace.log").open("a", encoding="utf-8") as handle:
                handle.write(line)
                handle.flush()
        except Exception:
            pass

    def _stage_log(self, action: str, **data) -> None:
        self._trace_write_scl(action, **data)
        try:
            self.manager._rtlog(action, **data)
        except Exception:
            pass

    def _validate_complete_scl_source(self, block_name: str, source_text: str) -> None:
        stripped = re.sub(r"^\ufeff", "", source_text).strip()
        if not stripped:
            raise RuntimeError("scl_source is empty")

        block_patterns = [
            ("FUNCTION_BLOCK", "END_FUNCTION_BLOCK"),
            ("FUNCTION", "END_FUNCTION"),
            ("ORGANIZATION_BLOCK", "END_ORGANIZATION_BLOCK"),
            ("DATA_BLOCK", "END_DATA_BLOCK"),
        ]
        upper_source = stripped.upper()
        matched = [(start, end) for start, end in block_patterns if re.search(rf"\b{start}\b", upper_source)]
        if not matched:
            raise RuntimeError(
                "scl_source must be a complete SCL block source, not a partial snippet. "
                "Expected FUNCTION_BLOCK/FUNCTION/ORGANIZATION_BLOCK/DATA_BLOCK header."
            )
        missing_end = [end for _, end in matched if not re.search(rf"\b{end}\b", upper_source)]
        if missing_end:
            raise RuntimeError(
                "scl_source must be a complete SCL block source; missing terminator(s): "
                + ", ".join(missing_end)
            )

        name_pattern = re.compile(
            r'\b(?:FUNCTION_BLOCK|FUNCTION|ORGANIZATION_BLOCK|DATA_BLOCK)\s+((?:"(?:[^"]|"")+")|(?:[^\s:;]+))',
            re.IGNORECASE,
        )
        match = name_pattern.search(stripped)
        if match:
            declared_name = self._strip_scl_identifier_quotes(match.group(1))
            if block_name and declared_name and declared_name.casefold() != block_name.casefold():
                raise RuntimeError(
                    f"scl_source declares block '{declared_name}', but target block is '{block_name}'. "
                    "Refusing to import a mismatched complete SCL source."
                )

    def _generate_blocks_from_external_source(self, external_source: Any, target_group: Any = None):
        """Generate PLC blocks from an external SCL source.

        Openness documents that GenerateBlocksFromSource overwrites existing blocks and
        should be called with GenerateBlockOption.None (or KeepOnError). Some TIA/.NET
        versions expose slightly different enum/type names, and pythonnet overload
        resolution is more reliable when we pass the documented enum explicitly.
        """
        from Siemens.Engineering.SW.ExternalSources import GenerateBlockOption

        generator = getattr(external_source, "GenerateBlocksFromSource", None)
        if generator is None:
            generator = getattr(external_source, "GenerateBlocks", None)
        if generator is None:
            raise RuntimeError("External source does not expose GenerateBlocksFromSource/GenerateBlocks")

        option = getattr(GenerateBlockOption, "None")
        attempts = [("option", (option,)), ("no_args", tuple())]

        last_error = None
        for label, args in attempts:
            self._stage_log("write_scl_block generate attempt start", overload=label)
            try:
                if callable(generator):
                    result = generator(*args)
                    self._stage_log("write_scl_block generate attempt done", overload=label)
                    return result
                invoke = getattr(generator, "Invoke", None)
                if callable(invoke):
                    result = invoke(*args)
                    self._stage_log("write_scl_block generate attempt done", overload=label)
                    return result
            except Exception as exc:
                last_error = exc
                self._stage_log("write_scl_block generate attempt failed", overload=label, error=str(exc))
                continue
        if last_error is not None:
            raise last_error
        raise RuntimeError(f"Unsupported external source generator member: {type(generator).__name__}")

    def _diff_preview(self, before: str, after: str, *, limit: int = 80) -> str:
        import difflib
        before_n = (before or "").replace("\r\n", "\n").replace("\r", "\n").splitlines()
        after_n = (after or "").replace("\r\n", "\n").replace("\r", "\n").splitlines()
        return "\n".join(difflib.unified_diff(before_n[:limit], after_n[:limit], fromfile="current", tofile="desired", lineterm=""))

    def _read_text_source_for_block(self, block: Any) -> str:
        language = str(getattr(block, "ProgrammingLanguage", "") or "").upper()
        if "SCL" in language:
            return self._generate_source(block, ".scl")
        return self._export_xml(block)

    def _normalize_text(self, text: str) -> str:
        return (text or "").replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff")

    def _sanitize_openness_text(self, text: Any) -> str:
        value = "" if text is None else str(text)
        value = self._normalize_text(value)
        return "".join(ch if ord(ch) < 0xD800 or ord(ch) > 0xDFFF else "_" for ch in value)

    def _sanitize_value(self, value: Any) -> Any:
        if isinstance(value, str):
            return self._sanitize_openness_text(value)
        if isinstance(value, list):
            return [self._sanitize_value(v) for v in value]
        if isinstance(value, tuple):
            return tuple(self._sanitize_value(v) for v in value)
        if isinstance(value, dict):
            return {self._sanitize_value(k): self._sanitize_value(v) for k, v in value.items()}
        return value

    def _read_tia_text_file(self, path: Path) -> str:
        data = Path(path).read_bytes()
        if data.startswith(b"\xff\xfe") or data.startswith(b"\xfe\xff"):
            return data.decode("utf-16")
        if data.startswith(b"\xef\xbb\xbf"):
            return data.decode("utf-8-sig")
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError as utf8_error:
            for enc in ("gb18030", "mbcs", "gbk"):
                try:
                    return data.decode(enc)
                except Exception:
                    continue
            raise RuntimeError(
                f"Cannot decode TIA text file '{path}'. Expected UTF-8/UTF-8 BOM/UTF-16/"
                f"GB18030, and Windows ANSI fallback also failed: {utf8_error}"
            ) from utf8_error

    def _import_source_file(self, source_file: Path, source_name: str):
        plc = self._ensure_plc()
        source_group = plc.ExternalSourceGroup.ExternalSources
        try:
            existing = source_group.Find(source_name)
            if existing is not None:
                existing.Delete()
        except Exception:
            pass
        return source_group.CreateFromFile(source_name, str(source_file))

    def _generate_and_verify(self, block_name: str, expected_text: str, *, extension: str = ".scl") -> dict:
        refreshed = self._find_block(block_name)
        verify_source = None
        if refreshed is not None:
            try:
                verify_source = self._generate_source(refreshed, extension)
            except Exception as exc:
                return {"verify_error": str(exc)}
        normalized_verify = self._normalize_text(verify_source or "")
        normalized_expected = self._normalize_text(expected_text)
        return {
            "verified_written": bool(verify_source is not None and normalized_verify == normalized_expected),
            "verify_preview": normalized_verify[:500] if verify_source and normalized_verify != normalized_expected else None,
        }

    def set_block_numbers(self, assignments, dry_run: bool = True, save: bool = True) -> dict:
        """Set PLC block numbers. FC/FB/OB and DB are separate number spaces."""
        if not isinstance(assignments, list) or not assignments:
            raise RuntimeError("assignments must be a non-empty list of {name, number}")
        planned = []
        for item in assignments:
            if not isinstance(item, dict):
                raise RuntimeError("each assignment must be an object with name and number")
            name = str(item.get("name") or "").strip()
            number = int(item.get("number"))
            if not name or number < 1:
                raise RuntimeError(f"invalid assignment: {item}")
            block = self._find_block(name)
            if block is None:
                raise RuntimeError(f"block not found: {name}")
            old = int(self._read_attr(block, "Number") or 0)
            planned.append({"name": name, "old": old, "number": number, "block": block})
        if dry_run:
            return {
                "status": "dry_run",
                "items": [{"name": x["name"], "old": x["old"], "number": x["number"]} for x in planned],
            }
        changed = []
        try:
            for item in planned:
                if item["old"] == item["number"]:
                    changed.append({"name": item["name"], "old": item["old"], "number": item["number"], "status": "unchanged"})
                    continue
                item["block"].Number = item["number"]
                new_number = int(self._read_attr(item["block"], "Number") or 0)
                changed.append({"name": item["name"], "old": item["old"], "number": new_number, "status": "set"})
        except Exception as exc:
            raise RuntimeError(f"set block number failed after {changed}: {exc}") from exc
        saved = False
        if save:
            project = getattr(self.manager, "project", None)
            if project is not None:
                project.Save()
                saved = True
        return {"status": "set", "saved": saved, "items": changed}

    def write_scl_block(self, block_name: str, source_path: str, dry_run: bool = True, compile_after: bool = False) -> dict:
        block_name = str(block_name or "").strip()
        source_path = str(source_path or "").strip()
        self._stage_log("write_scl_block start", block_name=block_name, source_path=source_path, dry_run=dry_run, compile_after=compile_after)
        if not block_name:
            raise RuntimeError("block_name is required")
        if not source_path:
            raise RuntimeError("source_path is required")
        source_file = Path(source_path)
        if not source_file.is_file():
            raise RuntimeError(f"source_path does not exist: {source_path}")
        source_text = self._normalize_text(self._read_tia_text_file(source_file))
        try:
            from .scl_encoding_guard import assert_scl_text_clean

            assert_scl_text_clean(source_text, label=source_file.name)
        except RuntimeError:
            raise
        self._validate_complete_scl_source(block_name, source_text)
        block = self._find_block(block_name)
        if block is None:
            raise RuntimeError(f"Block not found: {block_name}")
        language = str(getattr(block, "ProgrammingLanguage", "") or "")
        if "SCL" not in language.upper():
            raise RuntimeError(f"Block {block_name} is not an SCL block: {language}")
        current_source = self._read_text_source_for_block(block)
        changed = self._normalize_text(current_source) != source_text
        result = {"block_name": block_name, "language": language, "dry_run": bool(dry_run), "compile_requested": bool(compile_after), "changed": changed, "source_length": len(source_text), "source_lines": len(source_text.splitlines())}
        if dry_run:
            result.update({"status": "dry_run_ok", "diff_preview": self._diff_preview(current_source, source_text)})
            return result
        source_name = f"superplc_{self._ascii_source_key(block_name)}"
        fd, path = tempfile.mkstemp(prefix=f"superplc_{self._safe_name(block_name)}_", suffix=".scl")
        os.close(fd)
        external_source = None
        # GenerateBlocksFromSource replaces the block object, which drops or moves its
        # VCI mapping (seen as Main -> \PLC\Objects\Main.xml). Record mappings first
        # and restore them afterwards via WorkspaceMapping.RelativeWorkspacePath (manual 5.14.12).
        ext = getattr(self.manager, "_engineering_ext", None)
        captured_mappings = ext.capture_block_vci_mappings(block_name) if ext is not None else []
        try:
            Path(path).write_text(source_text, encoding="utf-8-sig", newline="\r\n")
            external_source = self._import_source_file(Path(path), source_name)
            generated_objects = self._generate_blocks_from_external_source(external_source, target_group=getattr(block, "Parent", None))
            result["generated_objects"] = [str(getattr(obj, "Name", "") or obj) for obj in (generated_objects or [])]
        except Exception as exc:
            result.update({"status": "write_failed", "error": str(exc), "temp_source_path": path})
            return result
        finally:
            if external_source is not None:
                try:
                    external_source.Delete()
                except Exception:
                    pass
            try:
                os.remove(path)
            except OSError:
                pass
        if captured_mappings:
            result["vci_mappings"] = ext.restore_block_vci_mappings(block_name, captured_mappings)
        result.update(self._generate_and_verify(block_name, source_text, extension=".scl"))
        number_match = re.search(r"(?m)^[ \t]*//\s*NUMBER\s+(\d+)\s*$", source_text)
        if number_match:
            refreshed = self._find_block(block_name)
            if refreshed is None:
                result["number_error"] = "block missing after generate"
            else:
                target_number = int(number_match.group(1))
                old_number = int(self._read_attr(refreshed, "Number") or 0)
                if old_number != target_number:
                    turned_off = False
                    for attr in ("AutoNumber", "AutomaticNumbering"):
                        try:
                            setattr(refreshed, attr, False)
                            turned_off = True
                            break
                        except Exception as exc:
                            result[f"autonumber_{attr}"] = str(exc)
                    if not turned_off:
                        try:
                            refreshed.SetAttribute("AutoNumber", False)
                            turned_off = True
                        except Exception as exc:
                            result["autonumber_SetAttribute"] = str(exc)
                    refreshed.Number = target_number
                result["number"] = int(self._read_attr(refreshed, "Number") or 0)
                result["number_before"] = old_number
        if compile_after:
            try:
                result["compile_result"] = self.manager.compile_plc()
                result = self._finalize_compile_after(result)
                if result.get("status") == "written_compile_failed":
                    return result
            except Exception as exc:
                result.update({"status": "written_compile_failed", "compile_error": str(exc)})
                return result
        result["status"] = "written"
        return result

    def _create_or_replace_block_from_text(self, block_name: str, text: str, *, source_kind: str, dry_run: bool, compile_after: bool) -> dict:
        block_name = self._sanitize_openness_text(block_name or "").strip()
        text = self._sanitize_openness_text(text)
        current = None
        existing = self._find_block(block_name)
        if existing is not None:
            try:
                current = self._read_text_source_for_block(existing)
            except Exception:
                current = None
        result = {"block_name": block_name, "dry_run": bool(dry_run), "compile_requested": bool(compile_after), "changed": self._normalize_text(current or "") != text, "source_kind": source_kind, "source_length": len(text), "source_lines": len(text.splitlines()), "diff_preview": self._diff_preview(current or "", text)}
        if dry_run:
            result["status"] = "dry_run_ok"
            return result
        source_name = f"superplc_{self._ascii_source_key(block_name)}_{self._ascii_source_key(source_kind, 'source')}"
        fd, path = tempfile.mkstemp(prefix=f"superplc_{self._safe_name(block_name)}_", suffix={"scl": ".scl", "xml": ".xml", "db": ".db"}.get(source_kind, ".txt"))
        os.close(fd)
        external_source = None
        try:
            Path(path).write_text(text, encoding="utf-8-sig", newline="\r\n")
            external_source = self._import_source_file(Path(path), source_name)
            self._generate_blocks_from_external_source(external_source, target_group=getattr(existing, "Parent", None) if existing else None)
            result["status"] = "written"
        except Exception as exc:
            result.update({"status": "write_failed", "error": str(exc)})
            return result
        finally:
            if external_source is not None:
                try:
                    external_source.Delete()
                except Exception:
                    pass
            try:
                os.remove(path)
            except OSError:
                pass
        if compile_after:
            try:
                result["compile_result"] = self.manager.compile_plc()
                result = self._finalize_compile_after(result)
            except Exception as exc:
                result.update({"status": "written_compile_failed", "compile_error": str(exc)})
        return result

    def create_db(self, block_name: str, db_kind: str = "global", udt_name: str = None, fb_name: str = None, comment: str = None, optimized: bool = True, source_path: str = None, xml_path: str = None, dry_run: bool = True, compile: bool = False) -> dict:
        block_name = self._sanitize_openness_text(block_name or "").strip()
        db_kind = self._sanitize_openness_text(db_kind or "global").strip().lower()
        udt_name = self._sanitize_openness_text(udt_name or "").strip() or None
        fb_name = self._sanitize_openness_text(fb_name or "").strip() or None
        comment = self._sanitize_openness_text(comment or "").strip()
        source_path = self._sanitize_openness_text(source_path or "").strip() or None
        xml_path = self._sanitize_openness_text(xml_path or "").strip() or None

        if not block_name:
            raise RuntimeError("block_name is required")

        source_kind = "db"
        payload_text = None

        if source_path:
            p = Path(str(source_path))
            if not p.is_file():
                raise RuntimeError(f"source_path does not exist: {source_path}")
            payload_text = self._sanitize_openness_text(self._read_tia_text_file(p))
            source_kind = p.suffix.lstrip(".").lower() or "scl"
        elif xml_path:
            p = Path(str(xml_path))
            if not p.is_file():
                raise RuntimeError(f"xml_path does not exist: {xml_path}")
            payload_text = self._sanitize_openness_text(self._read_tia_text_file(p))
            source_kind = "xml"
        else:
            if db_kind == "instance":
                if not fb_name:
                    raise RuntimeError("fb_name is required for instance DB creation")
                title = f"{block_name}"
                payload_text = "\n".join([
                    f'DATA_BLOCK "{title}"',
                    '{ S7_Optimized_Access := ' + ('TRUE' if bool(optimized) else 'FALSE') + ' }',
                    f'  // {comment}' if comment else '  // instance DB generated by SuperPLC',
                    f'  {fb_name};',
                    "BEGIN",
                    "END_DATA_BLOCK",
                ])
            else:
                if not udt_name:
                    raise RuntimeError("udt_name is required for global DB creation")
                title = f"{block_name}"
                payload_text = "\n".join([
                    f'DATA_BLOCK "{title}"',
                    '{ S7_Optimized_Access := ' + ('TRUE' if bool(optimized) else 'FALSE') + ' }',
                    f'  // {comment}' if comment else '  // global DB generated by SuperPLC',
                    "VERSION : 0.1",
                    "NON_RETAIN",
                    f'  "Data" : "{udt_name}";',
                    "BEGIN",
                    "END_DATA_BLOCK",
                ])

        try:
            return self._create_or_replace_block_from_text(block_name, payload_text, source_kind=source_kind, dry_run=dry_run, compile_after=compile)
        except Exception as exc:
            if self._is_unicode_surrogate_error(exc):
                raise RuntimeError(f"{exc} | 检测到非法 Unicode 字符（surrogate），请清理输入文本后重试") from exc
            raise

    def _format_db_value_literal(self, value: Any) -> str:
        value = self._sanitize_value(value)
        if isinstance(value, bool):
            return "TRUE" if value else "FALSE"
        if value is None:
            return "NULL"
        if isinstance(value, (int, float)):
            return str(value)
        if isinstance(value, str):
            escaped = value.replace('"', '\\"')
            return f'"{escaped}"'
        if isinstance(value, (list, tuple)):
            return "[" + ", ".join(self._format_db_value_literal(v) for v in value) + "]"
        return json.dumps(self._sanitize_value(value), ensure_ascii=False)

    def _apply_member_path_patch(self, text: str, path: str, value: Any) -> tuple[str, bool]:
        literal = self._format_db_value_literal(value)
        patterns = [
            rf'(?m)^(\s*"?{re.escape(path)}"?\s*:=\s*)(.*?)(\s*(?://.*)?$)',
            rf'(?m)^(\s*"?{re.escape(path)}"?\s*:=\s*)(.*)$',
            rf'(?m)^(\s*<Member[^>]*Path="{re.escape(path)}"[^>]*Value=")(.*?)("[^>]*>)',
            rf'(?m)^(\s*<Subelement[^>]*Path="{re.escape(path)}"[^>]*StartValue=")(.*?)("[^>]*>)',
        ]
        for pattern in patterns:
            candidate, count = re.subn(pattern, rf'\1{literal}\3', text)
            if count:
                return candidate, True
        return text, False

    def write_db_values(self, block_name: str, values: list = None, source_path: str = None, dry_run: bool = True, compile: bool = False) -> dict:
        block_name = self._sanitize_openness_text(block_name or "").strip()
        source_path = self._sanitize_openness_text(source_path or "").strip() or None
        if not block_name:
            raise RuntimeError("block_name is required")

        if source_path:
            p = Path(str(source_path))
            if not p.is_file():
                raise RuntimeError(f"source_path does not exist: {source_path}")
            text = self._sanitize_openness_text(self._read_tia_text_file(p))
        else:
            block = self._find_block(block_name)
            if block is None:
                raise RuntimeError(f"Block not found: {block_name}")
            text = self._sanitize_openness_text(self._read_text_source_for_block(block))

        values = list(values or [])
        if not values:
            raise RuntimeError("values is required for write_db_values")

        available_paths = self._extract_member_paths(text)
        updated = text
        matched_paths = []
        missing_paths = []

        for item in values:
            item = item or {}
            raw_path = self._sanitize_openness_text(item.get("path", "")).strip()
            value = item.get("value")
            normalized_path = self._normalize_member_path(raw_path)
            if not normalized_path:
                continue
            if normalized_path not in available_paths:
                missing_paths.append(raw_path or normalized_path)
                continue
            updated, matched = self._apply_member_path_patch(updated, raw_path, value)
            if not matched and raw_path != normalized_path:
                updated, matched = self._apply_member_path_patch(updated, normalized_path, value)
            if matched:
                matched_paths.append(normalized_path)
            else:
                missing_paths.append(raw_path or normalized_path)

        result = {
            "block_name": block_name,
            "changed": self._normalize_text(updated) != self._normalize_text(text),
            "matched_paths": matched_paths,
            "missing_paths": missing_paths,
            "source_length": len(updated),
            "source_lines": len(updated.splitlines()),
            "diff_preview": self._diff_preview(text, updated),
        }

        if missing_paths:
            result["status"] = "validation_failed"
            result["error"] = "Some DB member paths were not found in the source (strict validation)"
            if dry_run:
                return result
            raise RuntimeError(f"Some DB member paths were not found in the source (strict): {', '.join(missing_paths)}")

        if dry_run:
            result["status"] = "dry_run_ok"
            return result

        try:
            return self._create_or_replace_block_from_text(block_name, updated, source_kind="db", dry_run=False, compile_after=compile)
        except Exception as exc:
            if self._is_unicode_surrogate_error(exc):
                raise RuntimeError(f"{exc} | 检测到非法 Unicode 字符（surrogate），请清理输入文本后重试") from exc
            raise

    def sync_db(self, block_name: str, source_path: str = None, xml_path: str = None, dry_run: bool = True, compile: bool = False) -> dict:
        block_name = self._sanitize_openness_text(block_name or "").strip()
        source_path = self._sanitize_openness_text(source_path or "").strip() or None
        xml_path = self._sanitize_openness_text(xml_path or "").strip() or None
        if not block_name:
            raise RuntimeError("block_name is required")
        if not source_path and not xml_path:
            raise RuntimeError("source_path or xml_path is required")

        block = self._find_block(block_name)
        if block is None:
            raise RuntimeError(f"Block not found: {block_name}")

        current = self._sanitize_openness_text(self._read_text_source_for_block(block))
        source_file = Path(str(source_path or xml_path))
        if not source_file.is_file():
            raise RuntimeError(f"source file does not exist: {source_file}")

        desired = self._sanitize_openness_text(self._read_tia_text_file(source_file))
        source_kind = "xml" if xml_path else (source_file.suffix.lstrip(".").lower() or "scl")

        result = {
            "block_name": block_name,
            "changed": self._normalize_text(current) != self._normalize_text(desired),
            "source_kind": source_kind,
            "diff_preview": self._diff_preview(current, desired),
        }
        if dry_run:
            result["status"] = "dry_run_ok"
            return result
        try:
            return self._create_or_replace_block_from_text(block_name, desired, source_kind=source_kind, dry_run=False, compile_after=compile)
        except Exception as exc:
            if self._is_unicode_surrogate_error(exc):
                raise RuntimeError(f"{exc} | 检测到非法 Unicode 字符（surrogate），请清理输入文本后重试") from exc
            raise

    def _workspace_project_root(self, project_name: str = None) -> Path:
        name = project_name or str(getattr(getattr(self.manager, "project", None), "Name", "") or "superplc_project")
        return Path.cwd() / "_workspace" / self._safe_name(name)

    def _mirror_project_root(self, project_name: str = None) -> Path:
        name = project_name or str(getattr(getattr(self.manager, "project", None), "Name", "") or "superplc_project")
        return Path.cwd() / "mirror" / self._safe_name(name)

    def _stable_hash(self, value: Any) -> str:
        import hashlib
        text = json.dumps(self._strip_invalid_unicode(value), ensure_ascii=False, sort_keys=True, default=str)
        return hashlib.sha1(text.encode("utf-8", errors="ignore")).hexdigest()

    def _directory_content_hash(self, root: Path, *, exclude_dirs: set[str] | None = None, exclude_files: set[str] | None = None) -> str:
        import hashlib
        exclude_dirs = set(exclude_dirs or set())
        exclude_files = set(exclude_files or set())
        digest = hashlib.sha1()
        if not root.exists():
            return ""
        for path in sorted(p for p in root.rglob("*") if p.is_file()):
            rel = path.relative_to(root).as_posix()
            parts = set(path.relative_to(root).parts[:-1])
            if parts.intersection(exclude_dirs) or path.name in exclude_files:
                continue
            digest.update(rel.encode("utf-8", errors="ignore"))
            try:
                digest.update(path.read_bytes())
            except Exception as exc:
                digest.update(str(exc).encode("utf-8", errors="ignore"))
        return digest.hexdigest()

    def _mirror_manifest_path(self, mirror_root: Path) -> Path:
        return mirror_root / "manifest.json"

    def _read_json_file(self, path: Path) -> dict:
        try:
            if path.is_file():
                return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return {}
        return {}

    def _ensure_mirror_from_workspace(
        self,
        workspace_root: Path,
        project_name: str,
        plc_name: str,
        *,
        force_refresh: bool = False,
        overwrite_dirty: bool = False,
    ) -> dict:
        """Initialize or validate the editable mirror from the _workspace baseline.

        _workspace remains the exported TIA baseline. mirror is the AI Coding work copy.
        A dirty mirror is never overwritten unless overwrite_dirty is explicitly true.
        """
        mirror_root = self._mirror_project_root(project_name)
        manifest_path = self._mirror_manifest_path(mirror_root)
        workspace_hash = self._directory_content_hash(workspace_root, exclude_dirs={".agent_index"})
        mirror_exists = mirror_root.exists()
        manifest = self._read_json_file(manifest_path)
        baseline_hash = str(manifest.get("mirror_baseline_hash") or manifest.get("workspace_baseline_hash") or "")
        baseline_workspace_hash = str(manifest.get("workspace_export_hash") or "")
        mirror_hash = self._directory_content_hash(
            mirror_root,
            exclude_dirs={"generated", "reports", "backups", ".agent_index"},
            exclude_files={"manifest.json"},
        ) if mirror_exists else ""
        mirror_dirty = bool(mirror_exists and baseline_hash and mirror_hash and mirror_hash != baseline_hash)
        workspace_changed_since_mirror_init = bool(mirror_exists and baseline_workspace_hash and baseline_workspace_hash != workspace_hash)

        result = {
            "mirror_root": str(mirror_root),
            "mirror_plc_root": str(mirror_root / "PLC" / self._safe_name(plc_name)),
            "mirror_manifest": str(manifest_path),
            "mirror_exists": mirror_exists,
            "mirror_dirty": mirror_dirty,
            "mirror_initialized": False,
            "mirror_refreshed": False,
            "mirror_skipped": False,
            "mirror_current": False,
            "workspace_export_hash": workspace_hash,
            "mirror_baseline_hash": baseline_hash,
            "workspace_changed_since_mirror_init": workspace_changed_since_mirror_init,
            "recommended_next_action": "use mirror for local AI Coding only after reviewing dirty/current state",
        }

        if mirror_exists and mirror_dirty and not overwrite_dirty:
            result["mirror_skipped"] = True
            result["warning"] = "mirror has local changes; skipped refresh to avoid overwriting AI Coding work"
            if force_refresh:
                result["warning"] += "; force_refresh did not override dirty mirror because overwrite_dirty_mirror was not true"
            result["recommended_next_action"] = "review mirror diff, backup/merge, or rerun with overwrite_dirty_mirror only after explicit user choice"
            return result

        should_refresh = (
            (not mirror_exists)
            or force_refresh
            or (workspace_changed_since_mirror_init and not mirror_dirty)
        )
        if should_refresh:
            was_existing = mirror_root.exists()
            if was_existing:
                shutil.rmtree(mirror_root)
            shutil.copytree(workspace_root, mirror_root)
            plc_mirror_root = mirror_root / "PLC" / self._safe_name(plc_name)
            for extra in ("generated", "reports", "backups"):
                (plc_mirror_root / extra).mkdir(parents=True, exist_ok=True)
            mirror_hash = self._directory_content_hash(
                mirror_root,
                exclude_dirs={"generated", "reports", "backups", ".agent_index"},
                exclude_files={"manifest.json"},
            )
            mirror_manifest = {
                "schema_version": 2,
                "mode": "mirror_batch_ai_coding_workspace",
                "project_name": project_name,
                "plc_name": plc_name,
                "mirror_root": str(mirror_root),
                "mirror_plc_root": str(plc_mirror_root),
                "workspace_root": str(workspace_root),
                "workspace_export_hash": workspace_hash,
                "mirror_baseline_hash": mirror_hash,
                "workspace_baseline_hash": mirror_hash,
                "initialized_at": datetime.utcnow().isoformat(timespec="seconds") + "Z",
                "last_refreshed_at": datetime.utcnow().isoformat(timespec="seconds") + "Z",
                "dirty": False,
                "directory_contract": {
                    "_workspace": "TIA exported baseline; do not use as primary editable AI Coding copy.",
                    "mirror": "Editable AI Coding mirror for explicit Mirror Batch workflows.",
                    "_tia_cache": "Temporary MCP import/export/dry-run artifacts.",
                },
                "notes": [
                    "_workspace is the TIA exported baseline.",
                    "mirror is the editable AI Coding workspace.",
                    "Do not overwrite dirty mirror content without explicit user choice.",
                ],
            }
            manifest_path.write_text(json.dumps(mirror_manifest, ensure_ascii=False, indent=2), encoding="utf-8")
            result["mirror_exists"] = True
            result["mirror_initialized"] = not was_existing
            result["mirror_refreshed"] = was_existing
            result["mirror_dirty"] = False
            result["mirror_current"] = True
            result["mirror_baseline_hash"] = mirror_hash
            result["recommended_next_action"] = "mirror is ready for explicit Mirror Batch local AI Coding"
            return result

        result["mirror_current"] = bool(mirror_exists and baseline_hash == mirror_hash and not workspace_changed_since_mirror_init)
        if result["mirror_current"]:
            result["recommended_next_action"] = "mirror is current and clean; safe to use for explicit Mirror Batch local AI Coding"
        elif workspace_changed_since_mirror_init:
            result["recommended_next_action"] = "workspace changed since mirror initialization; refresh or merge mirror before Mirror Batch work"
        return result

    def _live_workspace_manifest(self, project_root: Path, plc_root: Path, project_name: str, plc_name: str, tree_text: str, blocks: list[dict], tags: list[dict] = None, types: list[dict] = None) -> dict:
        import hashlib
        tags = list(tags or [])
        types = list(types or [])
        tree_hash = hashlib.sha1(tree_text.encode("utf-8", errors="ignore")).hexdigest()
        return {
            "schema_version": 2,
            "generated_at": datetime.utcnow().isoformat(timespec="seconds") + "Z",
            "project_name": project_name,
            "project_path": str(getattr(getattr(self.manager, "project", None), "Path", "") or ""),
            "tia_version": str(getattr(self.manager, "connected_version", "") or ""),
            "plc_name": plc_name,
            "project_root": str(project_root),
            "plc_root": str(plc_root),
            "project_tree_hash": tree_hash,
            "hashes": {
                "blocks": self._stable_hash([{k: v for k, v in item.items() if k != "files"} for item in blocks]),
                "tags": self._stable_hash([{k: v for k, v in item.items() if k != "files"} for item in tags]),
                "types": self._stable_hash([{k: v for k, v in item.items() if k != "files"} for item in types]),
            },
            "blocks": blocks,
            "tags": tags,
            "types": types,
            "counts": {"blocks": len(blocks), "tags": len(tags), "types": len(types)},
        }

    def _write_workspace_indexes(self, project_root: Path, manifest: dict) -> None:
        index_dir = project_root / ".agent_index"
        index_dir.mkdir(parents=True, exist_ok=True)
        blocks = list(manifest.get("blocks") or [])
        tags = list(manifest.get("tags") or [])
        types = list(manifest.get("types") or [])
        project_index = {
            "schema_version": 2,
            "generated_at": manifest.get("generated_at"),
            "project_name": manifest.get("project_name"),
            "project_path": manifest.get("project_path"),
            "tia_version": manifest.get("tia_version"),
            "plcs": [{"name": manifest.get("plc_name"), "path": str(Path("PLC") / str(manifest.get("plc_name") or ""))}],
            "project_tree_hash": manifest.get("project_tree_hash"),
            "hashes": manifest.get("hashes") or {},
            "counts": manifest.get("counts") or {},
            "blocks": blocks,
            "tags": tags,
            "types": types,
        }
        (index_dir / "project_index.json").write_text(json.dumps(project_index, ensure_ascii=False, indent=2), encoding="utf-8")
        (index_dir / "blocks.json").write_text(json.dumps(blocks, ensure_ascii=False, indent=2), encoding="utf-8")
        (index_dir / "tags.json").write_text(json.dumps(tags, ensure_ascii=False, indent=2), encoding="utf-8")
        (index_dir / "types.json").write_text(json.dumps(types, ensure_ascii=False, indent=2), encoding="utf-8")

    def export_workspace(self, output_dir: str = None, include_xml: bool = True, include_sources: bool = True, overwrite: bool = True) -> dict:
        plc = self._ensure_plc()
        project_name = str(getattr(getattr(self.manager, "project", None), "Name", "") or "superplc_project")
        plc_name = str(getattr(plc, "Name", "") or getattr(self.manager, "plc_display_name", "") or "plc")
        project_root = Path(output_dir).expanduser().resolve() if output_dir else self._workspace_project_root(project_name)
        plc_root = project_root / "PLC" / self._safe_name(plc_name)

        if project_root.exists() and overwrite:
            shutil.rmtree(project_root)
        plc_root.mkdir(parents=True, exist_ok=True)

        blocks_dir = plc_root / "blocks"
        tags_dir = plc_root / "tags"
        types_dir = plc_root / "types"
        xml_dir = plc_root / "simaticml"
        blocks_dir.mkdir(parents=True, exist_ok=True)
        tags_dir.mkdir(parents=True, exist_ok=True)
        types_dir.mkdir(parents=True, exist_ok=True)
        if include_xml:
            xml_dir.mkdir(parents=True, exist_ok=True)

        manifest_blocks = []
        manifest_tags = []
        manifest_types = []

        for block, group_name in self._iter_blocks():
            meta = self._block_meta(block, group_name)
            name = meta.get("name") or "unnamed"
            safe_name = self._safe_name(name)
            block_entry = {**meta, "plc_name": plc_name, "files": {}}
            group_dir = self._path_from_group_path(blocks_dir, group_name)
            group_dir.mkdir(parents=True, exist_ok=True)

            if include_sources:
                ext = self._source_extension_for_block(block)
                try:
                    source = self._generate_source(block, ext)
                    source_path = group_dir / f"{safe_name}{ext}"
                    source_path.write_text(source, encoding="utf-8")
                    block_entry["files"]["source"] = str(source_path.relative_to(project_root)).replace("\\", "/")
                except Exception as exc:
                    block_entry["source_error"] = str(exc)

            if include_xml:
                try:
                    xml = self._export_xml(block)
                    xml_group_dir = self._path_from_group_path(xml_dir, group_name)
                    xml_group_dir.mkdir(parents=True, exist_ok=True)
                    xml_path = xml_group_dir / f"{safe_name}.xml"
                    xml_path.write_text(xml, encoding="utf-8")
                    block_entry["files"]["xml"] = str(xml_path.relative_to(project_root)).replace("\\", "/")
                except Exception as exc:
                    block_entry["xml_error"] = str(exc)

            manifest_blocks.append(block_entry)

        for table, group_path in self._iter_tag_tables():
            meta = self._tag_table_meta(table, group_path)
            name = meta.get("name") or "unnamed_tag_table"
            tag_entry = {**meta, "plc_name": plc_name, "files": {}}
            try:
                xml = self._export_object_xml(table)
                xml_group_dir = self._path_from_group_path(xml_dir / "tags", group_path)
                xml_group_dir.mkdir(parents=True, exist_ok=True)
                xml_path = xml_group_dir / f"{self._safe_name(name)}.xml"
                xml_path.write_text(xml, encoding="utf-8")
                tag_entry["files"]["xml"] = str(xml_path.relative_to(project_root)).replace("\\", "/")
                readable_group_dir = self._path_from_group_path(tags_dir, group_path)
                readable_group_dir.mkdir(parents=True, exist_ok=True)
                readable_path = readable_group_dir / f"{self._safe_name(name)}.xml"
                readable_path.write_text(xml, encoding="utf-8")
                tag_entry["files"]["source"] = str(readable_path.relative_to(project_root)).replace("\\", "/")
            except Exception as exc:
                tag_entry["xml_error"] = str(exc)
            manifest_tags.append(tag_entry)

        for plc_type, group_path in self._iter_plc_types():
            meta = self._plc_type_meta(plc_type, group_path)
            name = meta.get("name") or "unnamed_type"
            type_entry = {**meta, "plc_name": plc_name, "files": {}}
            try:
                xml = self._export_object_xml(plc_type)
                xml_group_dir = self._path_from_group_path(xml_dir / "types", group_path)
                xml_group_dir.mkdir(parents=True, exist_ok=True)
                xml_path = xml_group_dir / f"{self._safe_name(name)}.xml"
                xml_path.write_text(xml, encoding="utf-8")
                type_entry["files"]["xml"] = str(xml_path.relative_to(project_root)).replace("\\", "/")
                readable_group_dir = self._path_from_group_path(types_dir, group_path)
                readable_group_dir.mkdir(parents=True, exist_ok=True)
                readable_path = readable_group_dir / f"{self._safe_name(name)}.xml"
                readable_path.write_text(xml, encoding="utf-8")
                type_entry["files"]["source"] = str(readable_path.relative_to(project_root)).replace("\\", "/")
            except Exception as exc:
                type_entry["xml_error"] = str(exc)
            manifest_types.append(type_entry)

        tree_text = self.get_project_tree()
        manifest = self._live_workspace_manifest(project_root, plc_root, project_name, plc_name, tree_text, manifest_blocks, manifest_tags, manifest_types)
        (project_root / "project_tree.txt").write_text(tree_text, encoding="utf-8")
        (project_root / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        (plc_root / "project_tree.txt").write_text(tree_text, encoding="utf-8")
        (plc_root / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        global_memory = plc_root / "Global_Memory.md"
        if not global_memory.exists():
            global_memory.write_text(f"# Global Memory\n\n- Project: {project_name}\n- PLC: {plc_name}\n", encoding="utf-8")
        self._write_workspace_indexes(project_root, manifest)

        return {
            "root": str(project_root),
            "plc_root": str(plc_root),
            "block_count": len(manifest_blocks),
            "tag_table_count": len(manifest_tags),
            "type_count": len(manifest_types),
            "manifest": str((project_root / "manifest.json")),
            "project_tree": str((project_root / "project_tree.txt")),
        }

    def ensure_workspace_current(self, auto_export: bool = True, force_refresh: bool = False, overwrite_dirty_mirror: bool = False) -> dict:
        plc = self._ensure_plc()
        project_name = str(getattr(getattr(self.manager, "project", None), "Name", "") or "superplc_project")
        plc_name = str(getattr(plc, "Name", "") or getattr(self.manager, "plc_display_name", "") or "plc")
        project_root = self._workspace_project_root(project_name)
        mirror_root = self._mirror_project_root(project_name)
        manifest_path = project_root / "manifest.json"
        live_tree = self.get_project_tree()
        live_blocks = [self._block_meta(block, group_name) for block, group_name in self._iter_blocks()]
        live_tags = [self._tag_table_meta(table, group_path) for table, group_path in self._iter_tag_tables()]
        live_types = [self._plc_type_meta(plc_type, group_path) for plc_type, group_path in self._iter_plc_types()]
        live_manifest = self._live_workspace_manifest(project_root, project_root / "PLC" / self._safe_name(plc_name), project_name, plc_name, live_tree, live_blocks, live_tags, live_types)

        reasons = []
        current = {}
        if force_refresh:
            reasons.append("force_refresh requested")
        if not project_root.exists():
            reasons.append(f"workspace missing: {project_root}")
        if not manifest_path.is_file():
            reasons.append(f"manifest missing: {manifest_path}")
        if not (project_root / "PLC" / self._safe_name(plc_name)).is_dir():
            reasons.append(f"PLC folder missing: {project_root / 'PLC' / self._safe_name(plc_name)}")
        if not reasons:
            try:
                current = json.loads(manifest_path.read_text(encoding="utf-8"))
            except Exception as exc:
                reasons.append(f"manifest unreadable: {exc}")
        if current:
            if current.get("project_name") != project_name:
                reasons.append("project_name mismatch")
            if current.get("plc_name") != plc_name:
                reasons.append("plc_name mismatch")
            if current.get("project_tree_hash") != live_manifest.get("project_tree_hash"):
                reasons.append("project_tree_hash mismatch")
            current_names = sorted(str(b.get("tia_path") or b.get("name") or "") for b in current.get("blocks") or [])
            live_names = sorted(str(b.get("tia_path") or b.get("name") or "") for b in live_blocks)
            if current_names != live_names:
                reasons.append("block list mismatch")
            current_tags = sorted(str(t.get("tia_path") or t.get("name") or "") for t in current.get("tags") or [])
            live_tag_names = sorted(str(t.get("tia_path") or t.get("name") or "") for t in live_tags)
            if current_tags != live_tag_names:
                reasons.append("tag table list mismatch")
            current_types = sorted(str(t.get("tia_path") or t.get("name") or "") for t in current.get("types") or [])
            live_type_names = sorted(str(t.get("tia_path") or t.get("name") or "") for t in live_types)
            if current_types != live_type_names:
                reasons.append("PLC type list mismatch")
            if (current.get("hashes") or {}).get("tags") != (live_manifest.get("hashes") or {}).get("tags"):
                reasons.append("tag table hash mismatch")
            if (current.get("hashes") or {}).get("types") != (live_manifest.get("hashes") or {}).get("types"):
                reasons.append("PLC type hash mismatch")

        if reasons and auto_export:
            export_result = self.export_workspace(overwrite=True)
            refreshed_root = Path(export_result.get("root") or project_root)
            mirror_result = self._ensure_mirror_from_workspace(
                refreshed_root,
                project_name,
                plc_name,
                force_refresh=force_refresh,
                overwrite_dirty=overwrite_dirty_mirror,
            )
            return {
                "ok": True,
                "status": "refreshed",
                "mode_contract": {
                    "default_mode": "observe",
                    "modify_default": "direct_patch",
                    "explicit_batch_mode": "mirror_batch",
                },
                "reasons": reasons,
                "workspace": export_result,
                "workspace_root": str(refreshed_root),
                "mirror_root": str(mirror_root),
                "project_name": project_name,
                "plc_name": plc_name,
                "mirror": mirror_result,
                "recommended_next_action": "use _workspace for baseline analysis; use mirror only for explicit Mirror Batch AI Coding",
            }
        if reasons:
            return {
                "ok": False,
                "status": "stale",
                "error": "; ".join(reasons),
                "mode_contract": {
                    "default_mode": "observe",
                    "modify_default": "direct_patch",
                    "explicit_batch_mode": "mirror_batch",
                },
                "reasons": reasons,
                "workspace_root": str(project_root),
                "mirror_root": str(mirror_root),
                "project_name": project_name,
                "plc_name": plc_name,
                "mirror": {
                    "mirror_root": str(mirror_root),
                    "mirror_exists": mirror_root.exists(),
                },
                "recommended_next_action": "refresh/export _workspace before analysis or writeback planning",
            }
        mirror_result = self._ensure_mirror_from_workspace(
            project_root,
            project_name,
            plc_name,
            force_refresh=force_refresh,
            overwrite_dirty=overwrite_dirty_mirror,
        )
        return {
            "ok": True,
            "status": "current",
            "mode_contract": {
                "default_mode": "observe",
                "modify_default": "direct_patch",
                "explicit_batch_mode": "mirror_batch",
            },
            "workspace_root": str(project_root),
            "mirror_root": str(mirror_root),
            "project_name": project_name,
            "plc_name": plc_name,
            "mirror": mirror_result,
            "recommended_next_action": "use _workspace for baseline analysis; use mirror only for explicit Mirror Batch AI Coding",
        }

    def _read_named_exported_objects(self, target_names, iterator, meta_func, kind: str) -> dict:
        if isinstance(target_names, list):
            names = [str(x).strip() for x in target_names if str(x).strip()]
        elif isinstance(target_names, str) and "," in target_names:
            names = [x.strip() for x in target_names.split(",") if x.strip()]
        else:
            names = [str(target_names or "").strip()]
        if not names or not names[0]:
            raise RuntimeError(f"target_{kind}s is required")
        wanted = {name.lower(): name for name in names}
        found = []
        missing = set(wanted.values())
        for obj, group_path in iterator():
            meta = meta_func(obj, group_path)
            name = str(meta.get("name") or "")
            if name.lower() not in wanted:
                continue
            entry = {"meta": self._sanitize_value(meta)}
            try:
                # Openness XML may contain lone surrogates from corrupted comments;
                # sanitize before JSON serialization to MCP clients.
                text = self._sanitize_openness_text(self._export_object_xml(obj))
                entry["xml"] = text
            except Exception as exc:
                entry["error"] = self._sanitize_openness_text(str(exc))
            found.append(entry)
            missing.discard(wanted[name.lower()])
        return self._sanitize_value(
            {"kind": kind, "requested": names, "found": found, "missing": sorted(missing)}
        )

    def read_tag_table(self, target_tag_tables):
        return self._read_named_exported_objects(target_tag_tables, self._iter_tag_tables, self._tag_table_meta, "tag_table")

    def read_plc_type(self, target_types):
        return self._read_named_exported_objects(target_types, self._iter_plc_types, self._plc_type_meta, "plc_type")

    def _find_named_object(self, target_name: str, iterator, meta_func) -> tuple[Any, dict] | tuple[None, None]:
        target = str(target_name or "").strip()
        if not target:
            return None, None
        for obj, group_path in iterator():
            meta = meta_func(obj, group_path)
            name = str(meta.get("name") or "")
            if name.casefold() == target.casefold():
                return obj, meta
        return None, None

    def _read_text_source_for_exported_object(self, obj: Any) -> str:
        return self._sanitize_openness_text(self._export_object_xml(obj))

    def _import_xml_to_parent(self, parent: Any, xml_path: Path):
        import System
        from Siemens.Engineering import ImportOptions

        importer = getattr(parent, "Import", None)
        if importer is None:
            raise RuntimeError(f"Parent object {type(parent).__name__} does not expose Import")
        option = getattr(ImportOptions, "Override", None)
        if option is None:
            option = getattr(ImportOptions, "None")
        attempts = [
            ("fileinfo_option", (System.IO.FileInfo(str(xml_path)), option)),
            ("fileinfo", (System.IO.FileInfo(str(xml_path)),)),
            ("path_option", (str(xml_path), option)),
            ("path", (str(xml_path),)),
        ]
        last_error = None
        for label, args in attempts:
            try:
                return importer(*args)
            except Exception as exc:
                last_error = exc
                continue
        if last_error is not None:
            raise last_error
        raise RuntimeError("Unsupported Import overload")

    def _import_xml_for_kind(self, parent: Any, xml_path: Path, object_kind: str):
        import System
        from Siemens.Engineering import ImportOptions

        composition_attr = None
        if object_kind == "tag_table":
            composition_attr = "TagTables"
        elif object_kind == "plc_type":
            composition_attr = "Types"

        if composition_attr:
            composition = getattr(parent, composition_attr, None)
            importer = getattr(composition, "Import", None) if composition is not None else None
            if importer is not None:
                option = getattr(ImportOptions, "Override", None)
                if option is None:
                    option = getattr(ImportOptions, "None")
                attempts = [
                    ("fileinfo_option", (System.IO.FileInfo(str(xml_path)), option)),
                    ("fileinfo", (System.IO.FileInfo(str(xml_path)),)),
                    ("path_option", (str(xml_path), option)),
                    ("path", (str(xml_path),)),
                ]
                last_error = None
                for label, args in attempts:
                    try:
                        return importer(*args)
                    except Exception as exc:
                        last_error = exc
                        continue
                if last_error is not None:
                    raise last_error

        return self._import_xml_to_parent(parent, xml_path)

    def _mojibake_path_candidates(self, value: str) -> list[str]:
        text = str(value or "")
        candidates = [text]
        for encode_name, decode_name in (("latin1", "utf-8"), ("cp1252", "utf-8"), ("gbk", "utf-8"), ("cp936", "utf-8"), ("utf-8", "gbk"), ("utf-8", "cp936")):
            try:
                repaired = text.encode(encode_name, errors="strict").decode(decode_name, errors="strict")
                if repaired and repaired not in candidates:
                    candidates.append(repaired)
            except Exception:
                continue
        return candidates

    def _resolve_existing_source_file(self, source_path: str) -> Path:
        original = str(source_path or "")
        checked: list[str] = []
        seen: set[str] = set()

        def check_path(path: Path) -> Optional[Path]:
            key = str(path)
            if key not in seen:
                seen.add(key)
                checked.append(key)
            if path.is_file():
                return path.resolve()
            return None

        for candidate in self._mojibake_path_candidates(original):
            path = Path(candidate)
            found = check_path(path)
            if found:
                return found
            if not path.is_absolute():
                found = check_path(Path.cwd() / path)
                if found:
                    return found

        basename_candidates: list[str] = []
        for candidate in self._mojibake_path_candidates(original):
            try:
                name = Path(candidate).name
                if name and name not in basename_candidates:
                    basename_candidates.append(name)
            except Exception:
                continue
        search_roots = [Path.cwd() / "_tia_cache", Path.cwd() / "_workspace"]
        matches: list[Path] = []
        for root in search_roots:
            if not root.is_dir():
                continue
            for basename in basename_candidates:
                try:
                    matches.extend(path.resolve() for path in root.rglob(basename) if path.is_file())
                except Exception:
                    continue
        unique_matches = []
        for match in matches:
            if match not in unique_matches:
                unique_matches.append(match)
        if len(unique_matches) == 1:
            return unique_matches[0]
        if len(unique_matches) > 1:
            raise RuntimeError("source file ambiguous: " + original + " | candidates: " + "; ".join(str(p) for p in unique_matches[:20]))
        raise RuntimeError("source file does not exist: " + original + " | checked: " + "; ".join(checked[:12]))

    def _ascii_safe_name(self, value: str, fallback: str = "item") -> str:
        safe = self._safe_name(value, fallback)
        safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", safe).strip("._ ")
        return safe or fallback

    def _stage_xml_source_file(self, source_file: Path, object_name: str, object_kind: str, desired: str) -> Path:
        cache_dir = Path.cwd() / "_tia_cache" / f"sync_{self._ascii_safe_name(object_kind, 'object')}"
        cache_dir.mkdir(parents=True, exist_ok=True)
        staged_path = cache_dir / f"{self._ascii_safe_name(object_name, 'object')}.xml"
        staged_path.write_text(desired, encoding="utf-8-sig", newline="\r\n")
        return staged_path.resolve()

    def _import_group_root_aliases(self, object_kind: str) -> set[str]:
        type_roots = {"types", "plc data types", "plc datatype", "plc datatypes", "plc types", "plc type", "plc 数据类型", "数据类型"}
        tag_roots = {"tags", "plc tags", "plc tag tables", "plc tag table", "plc 变量", "plc 变量表", "变量", "变量表"}
        if object_kind == "plc_type":
            return type_roots
        if object_kind == "tag_table":
            return tag_roots
        return set()

    def _normalize_import_group_path(self, object_kind: str, target_group_path: str = "") -> dict:
        raw = self._sanitize_openness_text(target_group_path or "").strip()
        root_aliases = self._import_group_root_aliases(object_kind)
        candidates = []
        best = {
            "original_path": raw,
            "normalized_path": "",
            "encoding_repaired": False,
            "stripped_prefixes": [],
            "path_candidates": [],
        }

        for candidate in self._mojibake_path_candidates(raw):
            candidate_text = str(candidate or "").replace("\\", "/").strip()
            parts = [part.strip() for part in candidate_text.split("/") if part.strip()]
            stripped_prefixes = []
            while parts and parts[0].casefold() in root_aliases:
                stripped_prefixes.append(parts.pop(0))
            normalized = "/".join(parts)
            if normalized not in candidates:
                candidates.append(normalized)
            item = {
                "original_path": raw,
                "normalized_path": normalized,
                "encoding_repaired": candidate != raw,
                "stripped_prefixes": stripped_prefixes,
                "path_candidates": candidates.copy(),
            }
            if not normalized:
                best = item
                break
            if best["normalized_path"] == "" or not any(ch in normalized for ch in "鏁鎵洏绫瀷嵁"):
                best = item
                if item["encoding_repaired"] or stripped_prefixes:
                    break
        best["path_candidates"] = candidates or [""]
        return best

    def _group_path_candidates(self, target_path: str) -> list[str]:
        candidates: list[str] = []
        for candidate in self._mojibake_path_candidates(target_path or ""):
            normalized = str(candidate or "").replace("\\", "/").strip()
            if normalized not in candidates:
                candidates.append(normalized)
        if not candidates:
            candidates.append("")
        return candidates

    def _find_group_by_path(self, root_group: Any, target_path: str, child_attrs: list[str]) -> tuple[Any, str, list[str]]:
        last_missing = str(target_path or "")
        candidates = self._group_path_candidates(target_path)
        for candidate_path in candidates:
            target_parts = [part.strip() for part in str(candidate_path or "").split("/") if part.strip()]
            if not target_parts:
                return root_group, "", candidates
            root_name = str(getattr(root_group, "Name", "") or "")
            if target_parts and root_name and target_parts[0].casefold() == root_name.casefold():
                target_parts = target_parts[1:]
            current = root_group
            resolved_parts = []
            missing = False
            for part in target_parts:
                found = None
                matched_name = ""
                children = self._get_first_attr(current, child_attrs)
                if children is not None:
                    for part_candidate in self._mojibake_path_candidates(part):
                        try:
                            finder = getattr(children, "Find", None)
                            if callable(finder):
                                found = finder(part_candidate)
                        except Exception:
                            found = None
                        if found is not None:
                            matched_name = str(getattr(found, "Name", "") or part_candidate)
                            break
                        try:
                            for child in children:
                                if str(getattr(child, "Name", "") or "").casefold() == str(part_candidate).casefold():
                                    found = child
                                    matched_name = str(getattr(child, "Name", "") or part_candidate)
                                    break
                        except Exception:
                            pass
                        if found is not None:
                            break
                if found is None:
                    last_missing = candidate_path
                    missing = True
                    break
                resolved_parts.append(matched_name or part)
                current = found
            if not missing:
                return current, "/".join(resolved_parts), candidates
        raise RuntimeError(f"group path not found: {last_missing}")

    def _default_import_parent_for_kind(self, object_kind: str, target_group_path: str = "") -> tuple[Any, dict]:
        plc = self._ensure_plc()
        group_path_info = self._normalize_import_group_path(object_kind, target_group_path)
        normalized_group_path = str(group_path_info.get("normalized_path") or "")
        if object_kind == "plc_type":
            root = self._get_first_attr(plc, ["TypeGroup", "PlcTypeGroup", "DataTypeGroup", "PlcDataTypeGroup"])
            if root is None:
                raise RuntimeError("PLC type group root not found")
            parent, resolved_path, find_candidates = self._find_group_by_path(root, normalized_group_path, ["Groups"])
        elif object_kind == "tag_table":
            root = self._get_first_attr(plc, ["TagTableGroup", "PlcTagTableGroup", "TagTables"])
            if root is None:
                raise RuntimeError("PLC tag table group root not found")
            parent, resolved_path, find_candidates = self._find_group_by_path(root, normalized_group_path, ["Groups"])
        else:
            raise RuntimeError(f"Unsupported import object kind: {object_kind}")
        group_path_info["resolved_path"] = resolved_path
        group_path_info["find_candidates"] = find_candidates
        return parent, group_path_info

    def _sync_exported_xml_object(self, object_name: str, source_path: str = None, xml_path: str = None, dry_run: bool = False, compile: bool = True, *, iterator=None, meta_func=None, object_kind: str = "object", create_if_missing: bool = False, target_group_path: str = "") -> dict:
        object_name = self._sanitize_openness_text(object_name or "").strip()
        source_path = self._sanitize_openness_text(source_path or "").strip() or None
        xml_path = self._sanitize_openness_text(xml_path or "").strip() or None
        if not object_name:
            raise RuntimeError(f"{object_kind}_name is required")
        if not source_path and not xml_path:
            raise RuntimeError("source_path or xml_path is required")
        source_file = self._resolve_existing_source_file(str(xml_path or source_path))
        desired = self._sanitize_openness_text(self._read_tia_text_file(source_file))
        staged_path = self._stage_xml_source_file(source_file, object_name, object_kind, desired)

        target_group_path_info = self._normalize_import_group_path(object_kind, target_group_path)
        obj, meta = self._find_named_object(object_name, iterator, meta_func)
        created = False
        if obj is None and not create_if_missing:
            raise RuntimeError(f"{object_kind} not found: {object_name}")
        if obj is not None:
            current = self._read_text_source_for_exported_object(obj)
            changed = self._normalize_text(current) != self._normalize_text(desired)
            diff_preview = self._diff_preview(current, desired)
            if object_kind in ("plc_type", "tag_table"):
                meta_group_path = str((meta or {}).get("group_path") or target_group_path_info.get("normalized_path") or "")
                parent, resolved_group_path_info = self._default_import_parent_for_kind(object_kind, meta_group_path)
            else:
                parent = getattr(obj, "Parent", None)
                if parent is None:
                    raise RuntimeError(f"Cannot import {object_kind}: parent group is unavailable")
                resolved_group_path_info = target_group_path_info.copy()
                resolved_group_path_info["resolved_path"] = str((meta or {}).get("group_path") or target_group_path_info.get("normalized_path") or "")
                resolved_group_path_info["find_candidates"] = resolved_group_path_info.get("path_candidates", [])
        else:
            current = ""
            changed = True
            diff_preview = f"Create new {object_kind}: {object_name}\nSource: {source_file}"
            parent, resolved_group_path_info = self._default_import_parent_for_kind(object_kind, str(target_group_path_info.get("normalized_path") or ""))
            tia_base = "PLC data types" if object_kind == "plc_type" else "PLC tags" if object_kind == "tag_table" else object_kind
            resolved_path = str(resolved_group_path_info.get("resolved_path") or "")
            meta = {"name": object_name, "group_path": resolved_path, "tia_path": f"{tia_base}/{resolved_path}/{object_name}" if resolved_path else f"{tia_base}/{object_name}"}
            created = True
        resolved_target_group_path = str(resolved_group_path_info.get("resolved_path") or "")
        if isinstance(meta, dict):
            meta["normalized_group_path"] = str(resolved_group_path_info.get("normalized_path") or "")
            meta["resolved_group_path"] = resolved_target_group_path
        import_method = "parent.Types.Import" if object_kind == "plc_type" else "parent.TagTables.Import" if object_kind == "tag_table" else "parent.Import"
        result = {
            "object_kind": object_kind,
            "name": object_name,
            "meta": meta,
            "changed": changed,
            "create_if_missing": bool(create_if_missing),
            "created": created,
            "source_path": str(source_file),
            "resolved_source_path": str(source_file),
            "staged_source_path": str(staged_path),
            "target_group_path": target_group_path,
            "normalized_target_group_path": str(target_group_path_info.get("normalized_path") or ""),
            "resolved_target_group_path": resolved_target_group_path,
            "target_group_path_info": target_group_path_info,
            "resolved_group_path_info": resolved_group_path_info,
            "path_encoding_repaired": bool(target_group_path_info.get("encoding_repaired") or resolved_group_path_info.get("encoding_repaired")),
            "stripped_group_path_prefixes": list(dict.fromkeys(list(target_group_path_info.get("stripped_prefixes") or []) + list(resolved_group_path_info.get("stripped_prefixes") or []))),
            "group_path_candidates": list(dict.fromkeys(list(target_group_path_info.get("path_candidates") or []) + list(resolved_group_path_info.get("path_candidates") or []) + list(resolved_group_path_info.get("find_candidates") or []))),
            "import_method": import_method,
            "diff_preview": diff_preview,
        }
        if dry_run:
            result["status"] = "dry_run_create_ok" if created else "dry_run_ok"
            return result

        try:
            self._import_xml_for_kind(parent, staged_path, object_kind)
            result["status"] = "created" if created else "written"
        except Exception as exc:
            result.update({"status": "write_failed", "error": str(exc)})
            return result
        if compile:
            try:
                result["compile_result"] = self.manager.compile_plc()
                result = self._finalize_compile_after(result)
            except Exception as exc:
                result.update({"status": "written_compile_failed", "compile_error": str(exc)})
        return result

    def sync_tag_table(self, tag_table_name: str, source_path: str = None, xml_path: str = None, dry_run: bool = True, compile: bool = False, create_if_missing: bool = False, target_group_path: str = "") -> dict:
        return self._sync_exported_xml_object(
            tag_table_name,
            source_path=source_path,
            xml_path=xml_path,
            dry_run=dry_run,
            compile=compile,
            iterator=self._iter_tag_tables,
            meta_func=self._tag_table_meta,
            object_kind="tag_table",
            create_if_missing=bool(create_if_missing),
            target_group_path=target_group_path or "",
        )

    DELETE_KINDS = {
        "block",
        "tag_table",
        "plc_type",                  # manual 5.11.3.21  PlcType.Delete()
        "technology_object",         # manual 5.11.4.6   TechnologicalInstanceDB.Delete()
        "block_group",               # manual 5.11.3.10  PlcBlockUserGroup.Delete()
        "tag_table_group",           # manual 5.11.5.6
        "plc_type_group",
        "technology_object_group",   # manual 5.11.4.8
    }

    # group kind -> (root attribute candidates, content collections that must be empty)
    _GROUP_KINDS = {
        "block_group": (["BlockGroup"], ["Blocks", "Groups"]),
        "tag_table_group": (["TagTableGroup", "PlcTagTableGroup"], ["TagTables", "Groups"]),
        "plc_type_group": (["TypeGroup", "PlcTypeGroup"], ["Types", "Groups"]),
        "technology_object_group": (["TechnologicalObjectGroup"], ["TechnologicalObjects", "Groups"]),
    }

    def _iter_technology_objects(self) -> Iterable[tuple[Any, str]]:
        root = self._get_first_attr(self._ensure_plc(), ["TechnologicalObjectGroup"])
        for group, group_path in self._iter_named_groups(root, ["Groups"]):
            items = self._get_first_attr(group, ["TechnologicalObjects"])
            if items is None:
                continue
            try:
                for item in items:
                    yield item, group_path
            except Exception:
                continue

    def _technology_object_meta(self, obj: Any, group_path: str = "") -> dict:
        return {
            "name": self._read_attr(obj, "Name"),
            "type": type(obj).__name__,
            "number": self._read_attr(obj, "Number"),
            "group_path": group_path,
        }

    def _find_user_group(self, kind: str, name: str) -> tuple[Any, dict] | tuple[None, None]:
        """Resolve a user group by path below the system root ("A/B") or by unique leaf name."""
        root_attrs, content_names = self._GROUP_KINDS[kind]
        root = self._get_first_attr(self._ensure_plc(), root_attrs)
        if root is None:
            return None, None
        wanted = name.replace("\\", "/").strip("/").casefold()
        matches = []
        for group, group_path in self._iter_named_groups(root, ["Groups"]):
            if group is root:
                continue
            relative = "/".join(group_path.split("/")[1:])
            leaf = relative.split("/")[-1]
            if relative.casefold() == wanted or ("/" not in wanted and leaf.casefold() == wanted):
                matches.append((group, relative))
        if len(matches) != 1:
            if len(matches) > 1:
                raise RuntimeError(f"group name {name!r} is ambiguous: {[m[1] for m in matches]}; pass the full path")
            return None, None
        group, relative = matches[0]
        contents = {}
        for collection_name in content_names:
            collection = self._get_first_attr(group, [collection_name])
            try:
                contents[collection_name] = len(list(collection)) if collection is not None else 0
            except Exception:
                contents[collection_name] = -1
        return group, {"name": self._read_attr(group, "Name"), "group_path": relative, "contents": contents, "empty": all(v == 0 for v in contents.values())}

    def _xref_use_count(self, obj: Any) -> Optional[dict]:
        """Best-effort cross-reference location counts per ReferenceType (manual 5.11.2.8).

        A block's result contains both what it uses ("Uses") and where it is used
        ("UsedBy"); only UsedBy means deleting it breaks somebody else.
        """
        try:
            from Siemens.Engineering.CrossReference import CrossReferenceFilter, CrossReferenceService  # type: ignore

            service = obj.GetService[CrossReferenceService]()
            if service is None:
                return None
            result = service.GetCrossReferences(CrossReferenceFilter.AllObjects)
            counts: dict = {}
            for source in result.Sources:
                for reference in source.References:
                    for location in reference.Locations:
                        key = str(getattr(location, "ReferenceType", "") or "Unknown")
                        counts[key] = counts.get(key, 0) + 1
            return counts
        except Exception:
            return None

    def delete_plc_objects(self, objects: list[dict], dry_run: bool = True, confirmation: str = "", compile: bool = False) -> dict:
        """Delete exact PLC objects after an explicit preview/confirmation gate.

        Groups are deleted only when empty: deleting a non-empty group would remove
        every block/table inside it.
        """
        requested = list(objects or [])
        if not requested:
            raise RuntimeError("objects is required")
        if len(requested) > 20:
            raise RuntimeError("at most 20 objects may be deleted in one call")

        resolved = []
        seen = set()
        for item in requested:
            kind = str((item or {}).get("kind") or "").strip().lower()
            name = self._sanitize_openness_text(str((item or {}).get("name") or "")).strip()
            if kind not in self.DELETE_KINDS:
                raise RuntimeError(f"unsupported object kind: {kind or '<empty>'}; use one of {sorted(self.DELETE_KINDS)}")
            if not name:
                raise RuntimeError("each object requires an exact name")
            key = (kind, name.casefold())
            if key in seen:
                raise RuntimeError(f"duplicate delete target: {kind}:{name}")
            seen.add(key)
            if kind == "block":
                obj, meta = self._find_named_object(name, self._iter_blocks, self._block_meta)
            elif kind == "tag_table":
                obj, meta = self._find_named_object(name, self._iter_tag_tables, self._tag_table_meta)
            elif kind == "plc_type":
                obj, meta = self._find_named_object(name, self._iter_plc_types, self._plc_type_meta)
            elif kind == "technology_object":
                obj, meta = self._find_named_object(name, self._iter_technology_objects, self._technology_object_meta)
            else:
                obj, meta = self._find_user_group(kind, name)
            entry = {"kind": kind, "name": name, "found": obj is not None, "meta": meta or {}, "object": obj}
            if obj is not None and kind in {"block", "plc_type", "technology_object"}:
                entry["referenced_locations"] = self._xref_use_count(obj)
            resolved.append(entry)

        preview = [{k: v for k, v in item.items() if k != "object"} for item in resolved]
        missing = [f"{item['kind']}:{item['name']}" for item in resolved if not item["found"]]
        result = {"requested": len(requested), "targets": preview, "missing": missing, "dry_run": bool(dry_run)}
        if missing:
            result.update({"status": "validation_failed", "error": "delete targets not found: " + ", ".join(missing)})
            return result
        not_empty = [f"{item['kind']}:{item['name']}" for item in resolved if item["kind"].endswith("_group") and not item["meta"].get("empty")]
        if not_empty:
            result.update({"status": "validation_failed", "error": "groups are not empty (delete or move their contents first): " + ", ".join(not_empty)})
            return result
        in_use = [
            f"{item['kind']}:{item['name']}"
            for item in resolved
            if ((item.get("referenced_locations") or {}).get("UsedBy") or 0) > 0
        ]
        if in_use:
            result["warning"] = "still referenced; deleting makes callers inconsistent until fixed: " + ", ".join(in_use)
        if dry_run:
            result["status"] = "dry_run_ok"
            result["required_confirmation"] = "DELETE_PLC_OBJECTS"
            return result
        if confirmation != "DELETE_PLC_OBJECTS":
            result.update({"status": "confirmation_required", "error": "confirmation must equal DELETE_PLC_OBJECTS"})
            return result

        deleted = []
        for item in resolved:
            item["object"].Delete()
            deleted.append({"kind": item["kind"], "name": item["name"], "meta": item["meta"]})
        result.update({"status": "deleted", "deleted": deleted})
        project = getattr(self.manager, "project", None)
        if project is not None:
            project.Save()
            result["saved"] = True
        if compile:
            result["compile_result"] = self.manager.compile_plc()
            result = self._finalize_compile_after(result)
        return result

    def sync_plc_type(self, type_name: str, source_path: str = None, xml_path: str = None, dry_run: bool = False, compile: bool = True, create_if_missing: bool = False, target_group_path: str = "") -> dict:
        result = self._sync_exported_xml_object(
            type_name,
            source_path=source_path,
            xml_path=xml_path,
            dry_run=dry_run,
            compile=compile,
            iterator=self._iter_plc_types,
            meta_func=self._plc_type_meta,
            object_kind="plc_type",
            create_if_missing=bool(create_if_missing),
            target_group_path=target_group_path,
        )
        result["online_risk_warning"] = "PLC type import can require the PLC to be offline; verify the target PLC is not online before applying changes."
        return result

    def read_hmi(self, element_type: str, element_name: str):
        raise NotImplementedError("HMI read is not part of the current MCP optimization scope")
