from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from src.hmi.xml_patch import (
    build_station_replacements,
    normalize_station,
    patch_directory,
    patch_text,
)

logger = logging.getLogger(__name__)

DEFAULT_STATION_IO_BINDINGS = {
    "IO_StepNo": "{prefix}_StepNo",
    "IO_RunFlag": "{prefix}_RunFlag",
    "IO_EndFlag": "{prefix}_EndFlag",
}

DEFAULT_STATION_PLC_TAGS = (
    ("{prefix}_StepNo", "Int", "{station}_Seq_DB.StepNo"),
    ("{prefix}_RunFlag", "Bool", "{station}_Seq_DB.RunFlag"),
    ("{prefix}_EndFlag", "Bool", "{station}_Seq_DB.EndFlag"),
)


class TiaHmiClassicService:
    """WinCC Classic HMI (精简屏 / 精智屏 HmiTarget) via Simatic ML export/import."""

    def __init__(self, manager: Any) -> None:
        self.manager = manager

    def _safe_str(self, value: Any) -> str:
        if value is None:
            return ""
        try:
            return str(value)
        except Exception:
            return ""

    def _sanitize_openness_text(self, value: Any) -> str:
        text = self._safe_str(value)
        return re.sub(r"[\ud800-\udfff]", "", text).strip()

    def _project(self) -> Any:
        project = getattr(self.manager, "project", None)
        if project is None:
            raise RuntimeError("No TIA project is open. Run superplc_open_project or superplc_connect first.")
        return project

    def _iter_collection(self, value: Any) -> Iterable[Any]:
        if value is None:
            return []
        try:
            return list(value)
        except Exception:
            pass
        try:
            return [value[i] for i in range(int(value.Count))]
        except Exception:
            pass
        for attr in ("Items", "Screens", "Tags", "Connections", "TagTables", "Folders", "TextLists"):
            try:
                nested = getattr(value, attr, None)
                if nested is not None:
                    return list(nested)
            except Exception:
                continue
        return []

    @staticmethod
    def _software_kind(software: Any) -> str:
        type_name = str(type(software))
        if "HmiUnified" in type_name:
            return "unified"
        if "HmiTarget" in type_name:
            return "classic"
        if "HmiSoftware" in type_name:
            return "classic"
        return "unknown"

    def discover_hmi_devices(self) -> List[Dict[str, Any]]:
        from Siemens.Engineering.HW.Features import SoftwareContainer

        rows: List[Dict[str, Any]] = []
        for device in self._iter_collection(self._project().Devices):
            device_name = self._safe_str(getattr(device, "Name", ""))
            type_identifier = ""
            try:
                type_identifier = self._safe_str(device.GetAttribute("TypeIdentifier"))
            except Exception:
                type_identifier = self._safe_str(getattr(device, "TypeIdentifier", ""))

            for item in self._iter_collection(getattr(device, "DeviceItems", None)):
                try:
                    container = item.GetService[SoftwareContainer]()
                    if container is None or container.Software is None:
                        continue
                    software = container.Software
                    sw_type = str(type(software))
                    if "HmiTarget" not in sw_type and "HmiSoftware" not in sw_type:
                        continue
                    kind = self._software_kind(software)
                    rows.append(
                        {
                            "device_name": device_name,
                            "software_name": self._safe_str(getattr(software, "Name", "")),
                            "hmi_kind": kind,
                            "type_identifier": type_identifier,
                            "software_type": sw_type,
                            "is_classic": kind == "classic",
                            "mcp_supported": kind == "classic",
                        }
                    )
                except Exception:
                    logger.debug("[TiaHmiClassicService] skip device item", exc_info=True)
        rows.sort(key=lambda row: (0 if row.get("is_classic") else 9, row.get("device_name", "")))
        return rows

    def list_devices(self) -> Dict[str, Any]:
        devices = self.discover_hmi_devices()
        return {
            "status": "ok",
            "device_count": len(devices),
            "devices": devices,
            "connected_hmi": self._safe_str(
                getattr(self.manager, "hmi_device_name", "")
                or getattr(getattr(self.manager, "hmi_software", None), "Name", "")
            ),
            "hmi_connected": bool(getattr(self.manager, "hmi_connected", False)),
            "note": "MCP HMI automation supports Classic (HmiTarget) only. Unified devices are listed but not automatable.",
        }

    def _require_classic_target(self) -> Any:
        if not getattr(self.manager, "hmi_connected", False) or getattr(self.manager, "hmi_software", None) is None:
            raise RuntimeError("HMI not connected. Run superplc_hmi_connect with target_hmi_name (Classic panel).")
        software = self.manager.hmi_software
        if self._software_kind(software) != "classic":
            raise RuntimeError(
                f"Connected HMI is '{self._software_kind(software)}' ({type(software)}). "
                "MCP supports Classic panels (HmiTarget / 精简屏 / 精智屏) only. "
                "Connect to KTP/TP/OP device via superplc_hmi_connect."
            )
        return software

    def _walk_screen_folders(self, folder: Any, prefix: str = "") -> Iterable[Tuple[str, Any, Any]]:
        folder_name = self._safe_str(getattr(folder, "Name", ""))
        path = f"{prefix}/{folder_name}".strip("/") if folder_name else prefix
        screens = getattr(folder, "Screens", None)
        for screen in self._iter_collection(screens):
            name = self._safe_str(getattr(screen, "Name", ""))
            yield name, screen, folder
        for sub in self._iter_collection(getattr(folder, "Folders", None)):
            yield from self._walk_screen_folders(sub, path)

    def _find_screen(self, target: Any, screen_name: str) -> Tuple[Any, Any]:
        name = self._sanitize_openness_text(screen_name)
        screen_folder = getattr(target, "ScreenFolder", None)
        if screen_folder is None:
            raise RuntimeError("HmiTarget.ScreenFolder not available.")
        matches = [(screen, folder) for sname, screen, folder in
                   self._walk_screen_folders(screen_folder) if sname == name]
        if len(matches) > 1:
            raise RuntimeError(f"Screen '{name}' is ambiguous across folders.")
        if matches:
            return matches[0]
        raise RuntimeError(f"Screen '{name}' not found on Classic HMI.")

    @staticmethod
    def _folder_parts(path: str) -> List[str]:
        if not isinstance(path, str):
            raise ValueError("Folder path must be a string")
        if path == "":
            return []
        parts = path.replace("\\", "/").split("/")
        if any(not p or p != p.strip() or p in {".", ".."} or
               any(c in p for c in ':*?\"<>|') or any(ord(c) < 32 for c in p)
               for p in parts):
            raise ValueError("Use a relative folder path with nonempty literal names")
        return parts

    def _walk_folders(self, root: Any, prefix: str = ""):
        yield prefix, root
        for folder in self._iter_collection(getattr(root, "Folders", None)):
            name = self._safe_str(folder.Name)
            yield from self._walk_folders(folder, f"{prefix}/{name}".strip("/"))

    def _exact_folder(self, root: Any, path: str) -> Any:
        current = root
        for part in self._folder_parts(path):
            found = [f for f in self._iter_collection(getattr(current, "Folders", None))
                     if self._safe_str(f.Name) == part]
            if len(found) != 1:
                raise RuntimeError(f"HMI folder path missing or ambiguous: {path} (at {part})")
            current = found[0]
        return current

    def organize_folders(self, kind: str = "screens", paths: Optional[List[str]] = None,
                         *, dry_run: bool = True) -> Dict[str, Any]:
        """Inspect or explicitly create relative nested folders; never move objects."""
        if kind not in {"screens", "tags"}:
            raise ValueError("kind must be screens or tags")
        target = self._require_classic_target()
        root = getattr(target, "ScreenFolder" if kind == "screens" else "TagFolder")
        requested = paths or []
        if not isinstance(requested, list):
            raise ValueError("paths must be a list")
        # Validate every path before the first Create call.
        expanded = set()
        for path in requested:
            parts = self._folder_parts(path)
            expanded.update("/".join(parts[:n]) for n in range(1, len(parts) + 1))
        known = {p: folder for p, folder in self._walk_folders(root)}
        missing = sorted(expanded - set(known), key=lambda p: (p.count("/"), p))
        created = []
        if not dry_run:
            for path in missing:
                parent, _, name = path.rpartition("/")
                try:
                    known[path] = known[parent].Folders.Create(name)
                    created.append(path)
                    # Persist each bounded structural change, even if a later one fails.
                    self._project().Save()
                except Exception as exc:
                    raise RuntimeError(f"Folder creation stopped at {path}; created={created}; {exc}") from exc
            for path in expanded:
                self._exact_folder(root, path)
        rows = []
        for path, folder in self._walk_folders(root):
            row = {"path": path}
            if kind == "screens":
                row["screens"] = [self._safe_str(s.Name) for s in
                                  self._iter_collection(getattr(folder, "Screens", None))]
            else:
                row["tables"] = [{"name": self._safe_str(t.Name),
                                  "tag_count": len(self._iter_collection(t.Tags))}
                                 for t in self._iter_collection(getattr(folder, "TagTables", None))]
            rows.append(row)
        return {"status": "preview" if dry_run else "verified", "kind": kind,
                "dry_run": dry_run, "missing": missing, "created": created,
                "folders": rows, "saved": bool(created)}

    def _resolve_tag_folder(self, target: Any, tag_folder: Optional[str] = None) -> Any:
        tag_folder_root = getattr(target, "TagFolder", None)
        if tag_folder_root is None:
            raise RuntimeError("HmiTarget.TagFolder not available.")
        current = tag_folder_root
        folder_path = self._sanitize_openness_text(tag_folder).replace("\\", "/") if tag_folder else ""
        if folder_path:
            for part in folder_path.split("/"):
                if not part:
                    continue
                nxt = None
                for folder in self._iter_collection(getattr(current, "Folders", None)):
                    if self._sanitize_openness_text(getattr(folder, "Name", "")) == part:
                        nxt = folder
                        break
                if nxt is None:
                    raise RuntimeError(f"HMI tag folder not found: {folder_path} (missing {part})")
                current = nxt
        return current

    def _resolve_tag_table(self, target: Any, tag_table_name: Optional[str] = None, *, tag_folder: Optional[str] = None) -> Any:
        current = self._resolve_tag_folder(target, tag_folder)
        folder_path = tag_folder or ""
        requested = self._sanitize_openness_text(tag_table_name)
        tables = getattr(current, "TagTables", None)
        if tables is None:
            raise RuntimeError("TagTables composition not available.")
        if requested:
            found = tables.Find(requested) if hasattr(tables, "Find") else None
            if found is not None:
                return found
            for table in self._iter_collection(tables):
                if self._sanitize_openness_text(getattr(table, "Name", "")) == requested:
                    return table
            raise RuntimeError(f"Tag table '{tag_table_name}' not found under '{folder_path or 'TagFolder'}'.")
        default = getattr(current, "DefaultTagTable", None)
        if default is not None:
            return default
        for table in self._iter_collection(tables):
            return table
        raise RuntimeError(f"Tag table '{tag_table_name or ''}' not found.")

    def _find_hmi_tag(
        self,
        target: Any,
        tag_name: str,
        *,
        tag_table_name: Optional[str] = None,
        tag_folder: Optional[str] = None,
    ) -> Tuple[Optional[Any], str]:
        name = self._sanitize_openness_text(tag_name)
        if tag_table_name or tag_folder:
            try:
                table = self._resolve_tag_table(target, tag_table_name, tag_folder=tag_folder)
                tags = getattr(table, "Tags", None)
                if tags is not None:
                    try:
                        tag = tags.Find(name)
                    except Exception:
                        tag = None
                    if tag is not None:
                        return tag, self._sanitize_openness_text(getattr(table, "Name", ""))
            except Exception:
                pass

        def walk_folder(folder: Any) -> Tuple[Optional[Any], str]:
            for table in self._iter_collection(getattr(folder, "TagTables", None)):
                tags = getattr(table, "Tags", None)
                if tags is None:
                    continue
                try:
                    tag = tags.Find(name)
                except Exception:
                    tag = None
                if tag is not None:
                    return tag, self._sanitize_openness_text(getattr(table, "Name", ""))
            for sub in self._iter_collection(getattr(folder, "Folders", None)):
                found, table_name = walk_folder(sub)
                if found is not None:
                    return found, table_name
            return None, ""

        tag_folder_root = getattr(target, "TagFolder", None)
        if tag_folder_root is None:
            return None, ""
        return walk_folder(tag_folder_root)

    def _resolve_plc_connection_name(self, target: Any, connection_name: Optional[str] = None) -> str:
        requested = self._sanitize_openness_text(connection_name)
        connections = list(self._iter_collection(getattr(target, "Connections", None)))
        if requested:
            for conn in connections:
                if self._sanitize_openness_text(getattr(conn, "Name", "")) == requested:
                    return requested
        for conn in connections:
            partner = self._sanitize_openness_text(getattr(conn, "Partner", ""))
            if partner.upper() == "PLC" or "PLC" in partner.upper():
                return self._sanitize_openness_text(getattr(conn, "Name", ""))
        if connections:
            return self._sanitize_openness_text(getattr(connections[0], "Name", ""))
        return requested

    def _load_hmi_manifest(self, manifest_path: Optional[str]) -> Dict[str, Any]:
        if not manifest_path:
            return {}
        path = Path(manifest_path)
        if not path.is_absolute():
            raise ValueError("manifest_path must be an absolute path.")
        if not path.exists():
            raise FileNotFoundError(f"manifest_path not found: {path}")
        text = path.read_text(encoding="utf-8")
        if path.suffix.lower() == ".json":
            data = json.loads(text)
        else:
            try:
                import yaml
            except ImportError as exc:
                raise RuntimeError("Use hmi_manifest.json or install PyYAML.") from exc
            data = yaml.safe_load(text) or {}
        if not isinstance(data, dict):
            raise ValueError("hmi manifest must be a mapping.")
        return data

    def status(self) -> Dict[str, Any]:
        connected = bool(getattr(self.manager, "hmi_connected", False))
        software = getattr(self.manager, "hmi_software", None)
        payload: Dict[str, Any] = {
            "status": "connected" if connected else "disconnected",
            "hmi_connected": connected,
            "device_name": self._safe_str(getattr(self.manager, "hmi_device_name", "")),
            "software_name": self._safe_str(getattr(software, "Name", "")) if software else "",
            "hmi_kind": self._software_kind(software) if software else "",
            "mcp_supported": self._software_kind(software) == "classic" if software else False,
            "available_devices": self.discover_hmi_devices(),
        }
        if not connected or software is None:
            return payload
        if self._software_kind(software) != "classic":
            payload["warning"] = "Connected device is not Classic HmiTarget; HMI MCP tools will reject calls."
            return payload
        try:
            screens = list(self._walk_screen_folders(getattr(software, "ScreenFolder")))
            tag_tables = self._iter_collection(getattr(getattr(software, "TagFolder", None), "TagTables", None))
            tag_count = 0
            for table in tag_tables:
                tag_count += len(self._iter_collection(getattr(table, "Tags", None)))
            connections = self._iter_collection(getattr(software, "Connections", None))
            text_lists = self._iter_collection(getattr(software, "TextLists", None))
            payload.update(
                {
                    "screen_count": len(screens),
                    "tag_count": tag_count,
                    "connection_count": len(list(connections)),
                    "text_list_count": len(list(text_lists)),
                    "screens_preview": [name for name, _, _ in screens[:30]],
                }
            )
        except Exception as exc:
            payload["inspect_error"] = self._safe_str(exc)
        return payload

    def list_screens(self, *, limit: int = 200) -> Dict[str, Any]:
        target = self._require_classic_target()
        rows: List[Dict[str, Any]] = []
        paths = [(folder, path) for path, folder in self._walk_folders(target.ScreenFolder)]
        for name, screen, folder in self._walk_screen_folders(getattr(target, "ScreenFolder")):
            rows.append(
                {
                    "name": name,
                    "folder": self._safe_str(getattr(folder, "Name", "")),
                    "folder_path": next((path for obj, path in paths if obj == folder), ""),
                    "type": self._safe_str(type(screen)),
                }
            )
            if len(rows) >= max(1, int(limit)):
                break
        return {"status": "ok", "screen_count": len(rows), "screens": rows}

    def read_screen(self, screen_name: str) -> Dict[str, Any]:
        target = self._require_classic_target()
        screen, folder = self._find_screen(target, screen_name)
        return {
            "status": "ok",
            "screen": {
                "name": self._safe_str(getattr(screen, "Name", "")),
                "folder": self._safe_str(getattr(folder, "Name", "")),
                "type": self._safe_str(type(screen)),
                "note": "Classic screens are Simatic ML XML; use export_screen for full content.",
            },
        }

    def export_screen(self, screen_name: str, output_path: str) -> Dict[str, Any]:
        import System
        from Siemens.Engineering import ExportOptions

        target = self._require_classic_target()
        screen, folder = self._find_screen(target, screen_name)
        out = Path(output_path)
        if not out.is_absolute():
            raise ValueError("output_path must be an absolute path.")
        out.parent.mkdir(parents=True, exist_ok=True)
        screen.Export(System.IO.FileInfo(str(out)), ExportOptions.WithDefaults)
        return {
            "status": "exported",
            "screen_name": screen_name,
            "folder": self._safe_str(getattr(folder, "Name", "")),
            "output_path": str(out),
        }

    def import_screen(
        self,
        input_path: str,
        *,
        screen_folder_name: Optional[str] = None,
        override: bool = True,
    ) -> Dict[str, Any]:
        import System
        from Siemens.Engineering import ImportOptions

        target = self._require_classic_target()
        src = Path(input_path)
        if not src.is_absolute() or not src.is_file():
            raise FileNotFoundError(f"input_path must be an existing absolute file: {src}")

        folder = self._exact_folder(target.ScreenFolder, screen_folder_name or "")

        screens = getattr(folder, "Screens", None)
        if screens is None or not hasattr(screens, "Import"):
            raise RuntimeError("Screen composition Import not available.")
        options = ImportOptions.Override if override else getattr(ImportOptions, "None")
        imported = screens.Import(System.IO.FileInfo(str(src)), options)
        return {
            "status": "imported",
            "input_path": str(src),
            "screen_folder": self._safe_str(getattr(folder, "Name", "")),
            "override": bool(override),
            "import_result": self._safe_str(imported),
        }

    def replace_screen(self, screen_name: str, input_path: str, backup_path: str,
                       *, dry_run: bool = True,
                       target_folder_path: Optional[str] = None) -> Dict[str, Any]:
        """Explicit same-name replacement, backed up before Delete+Import.

        This is not a transaction. If TIA disposes the session during import,
        the exported backup and last saved project remain the recovery sources.
        """
        import xml.etree.ElementTree as ET
        import tempfile
        import System
        from Siemens.Engineering import ExportOptions, ImportOptions

        src, backup = Path(input_path), Path(backup_path)
        if not src.is_absolute() or not src.is_file():
            raise ValueError("input_path must be an existing absolute XML file")
        if not backup.is_absolute() or backup.resolve() == src.resolve() or backup.exists():
            raise ValueError("backup_path must be a new absolute file, distinct from input_path")
        root = ET.parse(src).getroot()
        screens = root.findall("Hmi.Screen.Screen")
        if len(screens) != 1 or len([e for e in root if e.tag.startswith("Hmi.")]) != 1:
            raise ValueError("Replacement XML must contain exactly one screen")
        replacement = screens[0]
        if replacement.findtext("AttributeList/Name") != screen_name:
            raise ValueError("Replacement name differs from requested screen_name")
        target = self._require_classic_target()
        current, folder = self._find_screen(target, screen_name)
        destination = folder if target_folder_path is None else self._exact_folder(
            target.ScreenFolder, target_folder_path)
        number = int(replacement.findtext("AttributeList/Number"))
        def exported_number(screen):
            # Classic XML's Number is not a public Screen.Number property.
            with tempfile.TemporaryDirectory(prefix="hmi_screen_readback_") as temp:
                path = Path(temp) / "screen.xml"
                screen.Export(System.IO.FileInfo(str(path)), ExportOptions.WithDefaults)
                return int(ET.parse(path).findtext("Hmi.Screen.Screen/AttributeList/Number"))

        if exported_number(current) != number:
            raise ValueError("Screen number must be preserved during replacement")
        for handler in replacement.iter("Hmi.Event.FunctionListEventHandler"):
            if len(handler.findall("ObjectList/Hmi.Event.FunctionListEntry")) > 16:
                raise ValueError("Basic event list exceeds 16 functions")
        result = {"screen_name": screen_name, "screen_number": number,
                  "folder": str(folder.Name), "input_path": str(src),
                  "backup_path": str(backup), "dry_run": bool(dry_run),
                  "target_folder_path": target_folder_path}
        if dry_run:
            return {"status": "preview", **result}
        backup.parent.mkdir(parents=True, exist_ok=True)
        current.Export(System.IO.FileInfo(str(backup)), ExportOptions.WithDefaults)
        # Save the recoverable baseline before the destructive half of replacement.
        self._project().Save()
        current.Delete()
        try:
            destination.Screens.Import(System.IO.FileInfo(str(src)), getattr(ImportOptions, "None"))
            readback, readback_folder = self._find_screen(target, screen_name)
            if readback_folder != destination:
                raise RuntimeError("Replacement readback folder mismatch")
            if exported_number(readback) != number:
                raise RuntimeError("Replacement readback number mismatch")
        except Exception as exc:
            restored = False
            rollback_error = ""
            try:
                exists = any(name == screen_name for name, _, _ in self._walk_screen_folders(target.ScreenFolder))
                if not exists:
                    folder.Screens.Import(System.IO.FileInfo(str(backup)), getattr(ImportOptions, "None"))
                    self._project().Save()
                    restored = True
            except Exception as rollback_exc:
                rollback_error = str(rollback_exc)
            raise RuntimeError(f"Screen replacement failed; restored={restored}; backup={backup}; "
                               f"rollback_error={rollback_error}; error={exc}") from exc
        self._project().Save()
        return {"status": "replaced", "saved": True, **result}

    def _screen_template_root(self, target: Any) -> Any:
        stf = getattr(target, "ScreenTemplateFolder", None)
        if stf is None:
            raise RuntimeError("HmiTarget.ScreenTemplateFolder not available.")
        return stf

    def _walk_screen_template_folders(
        self, folder: Any, prefix: str = ""
    ) -> Iterable[Tuple[str, Any, Any]]:
        folder_name = self._sanitize_openness_text(getattr(folder, "Name", ""))
        path = f"{prefix}/{folder_name}".strip("/") if folder_name else prefix
        templates = getattr(folder, "ScreenTemplates", None)
        for template in self._iter_collection(templates):
            name = self._safe_str(getattr(template, "Name", ""))
            if name:
                yield name, template, folder
        for sub in self._iter_collection(getattr(folder, "Folders", None)):
            yield from self._walk_screen_template_folders(sub, path)

    def _find_screen_template(self, target: Any, template_name: str) -> Tuple[Any, Any]:
        name = self._sanitize_openness_text(template_name)
        if not name:
            raise ValueError("template_name is required")
        matches: List[Tuple[Any, Any]] = []
        for tname, template, folder in self._walk_screen_template_folders(self._screen_template_root(target)):
            if tname == name:
                matches.append((template, folder))
        if not matches:
            available = [row[0] for row in self._walk_screen_template_folders(self._screen_template_root(target))]
            raise RuntimeError(f"Screen template '{name}' not found. Available: {available}")
        if len(matches) > 1:
            raise RuntimeError(f"Screen template '{name}' is ambiguous across template folders.")
        return matches[0]

    def list_screen_templates(self, *, limit: int = 200) -> Dict[str, Any]:
        target = self._require_classic_target()
        rows: List[Dict[str, Any]] = []
        for name, template, folder in self._walk_screen_template_folders(self._screen_template_root(target)):
            folder_name = self._safe_str(getattr(folder, "Name", ""))
            rows.append(
                {
                    "name": name,
                    "folder": folder_name,
                    "type": self._safe_str(type(template)),
                }
            )
            if len(rows) >= max(1, int(limit)):
                break
        rows.sort(key=lambda row: row.get("name", ""))
        return {"status": "ok", "template_count": len(rows), "templates": rows}

    def export_screen_template(self, template_name: str, output_path: str) -> Dict[str, Any]:
        import System
        from Siemens.Engineering import ExportOptions

        target = self._require_classic_target()
        template, folder = self._find_screen_template(target, template_name)
        out = Path(output_path)
        if not out.is_absolute():
            raise ValueError("output_path must be an absolute path.")
        out.parent.mkdir(parents=True, exist_ok=True)
        if out.exists():
            out.unlink()
        template.Export(System.IO.FileInfo(str(out)), ExportOptions.WithDefaults)
        return {
            "status": "exported",
            "template_name": template_name,
            "folder": self._safe_str(getattr(folder, "Name", "")),
            "output_path": str(out),
        }

    def import_screen_template(
        self,
        input_path: str,
        *,
        template_name: Optional[str] = None,
        override: bool = True,
    ) -> Dict[str, Any]:
        import System
        from Siemens.Engineering import ImportOptions

        target = self._require_classic_target()
        src = Path(input_path)
        if not src.is_absolute() or not src.is_file():
            raise FileNotFoundError(f"input_path must be an existing absolute file: {src}")

        if template_name:
            _, folder = self._find_screen_template(target, template_name)
        else:
            folder = self._screen_template_root(target)

        templates = getattr(folder, "ScreenTemplates", None)
        if templates is None or not hasattr(templates, "Import"):
            raise RuntimeError("ScreenTemplateFolder.ScreenTemplates.Import not available.")
        options = ImportOptions.Override if override else getattr(ImportOptions, "None")
        imported = templates.Import(System.IO.FileInfo(str(src)), options)
        names = [row[0] for row in self._walk_screen_template_folders(folder)]
        return {
            "status": "imported",
            "input_path": str(src),
            "template_folder": self._safe_str(getattr(folder, "Name", "")),
            "template_name": self._sanitize_openness_text(template_name) or None,
            "override": bool(override),
            "import_result": self._safe_str(imported),
            "templates_in_folder": names,
        }

    def list_tags(self, *, tag_table_name: Optional[str] = None, limit: int = 500) -> Dict[str, Any]:
        target = self._require_classic_target()
        table = self._resolve_tag_table(target, tag_table_name)
        rows: List[Dict[str, Any]] = []
        for tag in self._iter_collection(getattr(table, "Tags", None)):
            row = {"name": self._safe_str(getattr(tag, "Name", ""))}
            for attr in ("DataType", "Connection", "PlcTag", "Address", "Length"):
                try:
                    row[attr.lower()] = self._safe_str(tag.GetAttribute(attr))
                except Exception:
                    try:
                        row[attr.lower()] = self._safe_str(getattr(tag, attr, ""))
                    except Exception:
                        pass
            rows.append(row)
            if len(rows) >= max(1, int(limit)):
                break
        return {
            "status": "ok",
            "tag_table_name": self._safe_str(getattr(table, "Name", "")),
            "tag_count": len(rows),
            "tags": rows,
        }

    def list_connections(self) -> Dict[str, Any]:
        target = self._require_classic_target()
        rows: List[Dict[str, Any]] = []
        connections = self._connections(target)
        for conn in connections:
            rows.append(
                {
                    "name": self._safe_str(getattr(conn, "Name", "")),
                    "partner": self._safe_str(getattr(conn, "Partner", "")),
                }
            )
        return {"status": "ok", "connection_count": len(rows), "connections": rows,
                "scope": "exportable_nonintegrated_connections",
                "note": "Classic Openness does not export integrated connections; an empty list does not mean the HMI has no configured PLC connection."}

    def _connections(self, target):
        # Do not report an empty collection when pythonnet failed to expose it.
        try:
            collection = target.Connections
        except AttributeError:
            prop = target.GetType().GetProperty("Connections")
            if prop is None:
                raise RuntimeError("HmiTarget.Connections is unavailable")
            collection = prop.GetValue(target)
        try:
            return list(collection)
        except Exception:
            return [collection[i] for i in range(int(collection.Count))]

    def export_connection(self, connection_name: str, output_path: str):
        import System
        from Siemens.Engineering import ExportOptions
        target = self._require_classic_target()
        matches = [c for c in self._connections(target) if str(c.Name) == connection_name]
        if len(matches) != 1:
            raise ValueError(f"Expected one exportable connection named {connection_name!r}; found {len(matches)}. Classic Openness does not support exporting integrated connections.")
        out = Path(output_path)
        if not out.is_absolute():
            raise ValueError("output_path must be absolute")
        out.parent.mkdir(parents=True, exist_ok=True)
        matches[0].Export(System.IO.FileInfo(str(out)), ExportOptions.WithDefaults)
        return {"status": "exported", "connection_name": connection_name, "output_path": str(out)}

    def import_connection(self, input_path: str, dry_run: bool = True, override: bool = False):
        import xml.etree.ElementTree as ET
        target = self._require_classic_target()
        src = Path(input_path)
        if not src.is_absolute() or not src.is_file():
            raise ValueError("input_path must be an existing absolute file")
        root = ET.parse(src).getroot()
        objects = root.findall("Hmi.Communication.Connection")
        if not objects or any(c.tag not in ("Engineering", "DocumentInfo", "Hmi.Communication.Connection") for c in root):
            raise ValueError("Expected a connection-only Simatic ML document")
        names = [c.findtext("AttributeList/Name") for c in objects]
        if any(not n for n in names) or len(names) != len(set(names)):
            raise ValueError("Connection names must be present and unique")
        existing = {str(c.Name) for c in self._connections(target)}
        conflicts = sorted(existing.intersection(names))
        if conflicts and not override:
            raise ValueError(f"Existing connections require explicit override: {conflicts}")
        result = {"dry_run": dry_run, "connections": names, "conflicts": conflicts, "input_path": str(src),
                  "scope": "nonintegrated_connections", "note": "Integrated-connection conflicts cannot be fully preflighted; Openness rejects replacing an integrated connection."}
        if not dry_run:
            import System
            from Siemens.Engineering import ImportOptions
            target.Connections.Import(System.IO.FileInfo(str(src)), ImportOptions.Override if override else getattr(ImportOptions, "None"))
            result["readback"] = self.list_connections()
        return result

    def delete_tags(
        self,
        *,
        tag_names: Optional[List[str]] = None,
        name_prefix: Optional[str] = None,
        name_contains: Optional[str] = None,
        tag_table_name: Optional[str] = None,
        tag_folder: Optional[str] = None,
        dry_run: bool = False,
    ) -> Dict[str, Any]:
        target = self._require_classic_target()
        table = self._resolve_tag_table(target, tag_table_name, tag_folder=tag_folder)
        requested = {self._sanitize_openness_text(name) for name in (tag_names or []) if self._sanitize_openness_text(name)}
        prefix = self._sanitize_openness_text(name_prefix)
        contains = self._sanitize_openness_text(name_contains)
        matched: List[str] = []
        deleted: List[str] = []
        errors: List[Dict[str, str]] = []

        for tag in self._iter_collection(getattr(table, "Tags", None)):
            name = self._sanitize_openness_text(getattr(tag, "Name", ""))
            if not name:
                continue
            if requested and name not in requested:
                continue
            if prefix and not name.startswith(prefix):
                continue
            if contains and contains not in name:
                continue
            if not requested and not prefix and not contains:
                continue
            matched.append(name)
            if dry_run:
                continue
            try:
                tag.Delete()
                deleted.append(name)
            except Exception as exc:
                errors.append({"name": name, "error": self._safe_str(exc)})

        return {
            "status": "ok",
            "dry_run": bool(dry_run),
            "tag_table_name": self._safe_str(getattr(table, "Name", "")),
            "tag_folder": self._sanitize_openness_text(tag_folder),
            "matched_count": len(matched),
            "deleted_count": len(deleted),
            "matched": matched,
            "deleted": deleted,
            "errors": errors,
        }

    def export_tag_table(self, tag_table_name: str, output_path: str, *, tag_folder: Optional[str] = None) -> Dict[str, Any]:
        import System
        from Siemens.Engineering import ExportOptions

        target = self._require_classic_target()
        table = self._resolve_tag_table(target, tag_table_name, tag_folder=tag_folder)
        out = Path(output_path)
        if not out.is_absolute():
            raise ValueError("output_path must be an absolute path.")
        out.parent.mkdir(parents=True, exist_ok=True)
        table.Export(System.IO.FileInfo(str(out)), ExportOptions.WithDefaults)
        return {
            "status": "exported",
            "tag_table_name": self._safe_str(getattr(table, "Name", "")),
            "tag_folder": self._sanitize_openness_text(tag_folder),
            "output_path": str(out),
        }

    def import_tag_table(
        self,
        tag_table_name: str,
        input_path: str,
        *,
        override: bool = True,
        tag_folder: Optional[str] = None,
    ) -> Dict[str, Any]:
        import System
        from Siemens.Engineering import ImportOptions

        target = self._require_classic_target()
        src = Path(input_path)
        if not src.is_absolute() or not src.is_file():
            raise FileNotFoundError(f"input_path not found: {src}")
        import xml.etree.ElementTree as ET

        root = ET.parse(src).getroot()
        table_nodes = root.findall("Hmi.Tag.TagTable")
        options = ImportOptions.Override if override else getattr(ImportOptions, "None")
        if table_nodes:
            # Whole-table XML uses TagTables.Import; Tags.Import only accepts tags.
            # Keep the legacy flat-tag path and its default-table behavior intact.
            if len(table_nodes) != 1 or root.findall("Hmi.Tag.Tag"):
                raise ValueError("Import one complete HMI tag table per file; do not mix flat tags.")
            table_name = self._sanitize_openness_text(table_nodes[0].findtext("AttributeList/Name"))
            if not table_name or (tag_table_name and table_name != self._sanitize_openness_text(tag_table_name)):
                raise ValueError("XML tag table name must match tag_table_name.")
            folder = self._resolve_tag_folder(target, tag_folder)
            tables = getattr(folder, "TagTables", None)
            if tables is None or not hasattr(tables, "Import"):
                raise RuntimeError("TagFolder.TagTables.Import not available.")
            names = [self._sanitize_openness_text(n.findtext("AttributeList/Name"))
                     for n in table_nodes[0].findall("ObjectList/Hmi.Tag.Tag")]
            if not all(names) or len(names) != len(set(names)):
                raise ValueError("Empty or duplicate HMI tag names.")
            # HMI names are global: never silently move/clone a referenced tag.
            for name in names:
                existing, owner = self._find_hmi_tag(target, name)
                if existing is not None and owner != table_name:
                    raise ValueError(f"Tag '{name}' already belongs to '{owner}'. Explicit migration required.")
            imported = tables.Import(System.IO.FileInfo(str(src)), options)
            table = self._resolve_tag_table(target, table_name, tag_folder=tag_folder)
            actual = {self._safe_str(getattr(t, "Name", "")) for t in self._iter_collection(table.Tags)}
            missing = sorted(set(names) - actual)
            if missing:
                raise RuntimeError(f"HMI table import incomplete: {missing}")
            return {"status": "imported", "tag_table_name": table_name,
                    "tag_folder": self._sanitize_openness_text(tag_folder), "input_path": str(src),
                    "override": bool(override), "import_scope": "table", "imported_tag_count": len(names),
                    "readback_verified": True, "import_result": self._safe_str(imported)}
        table = self._resolve_tag_table(target, tag_table_name, tag_folder=tag_folder)
        tags = getattr(table, "Tags", None)
        if tags is None or not hasattr(tags, "Import"):
            raise RuntimeError("TagTable.Tags.Import not available.")
        imported = tags.Import(System.IO.FileInfo(str(src)), options)
        return {
            "status": "imported",
            "tag_table_name": self._safe_str(getattr(table, "Name", "")),
            "tag_folder": self._sanitize_openness_text(tag_folder),
            "input_path": str(src),
            "override": bool(override),
            "import_result": self._safe_str(imported),
        }

    def export_text_list(self, text_list_name: str, output_path: str) -> Dict[str, Any]:
        import System
        from Siemens.Engineering import ExportOptions

        target = self._require_classic_target()
        name = self._sanitize_openness_text(text_list_name)
        text_lists = getattr(target, "TextLists", None)
        if text_lists is None:
            raise RuntimeError("HmiTarget.TextLists not available.")
        found = text_lists.Find(name) if hasattr(text_lists, "Find") else None
        if found is None:
            available = [self._safe_str(getattr(t, "Name", "")) for t in self._iter_collection(text_lists)]
            raise RuntimeError(f"Text list '{name}' not found. Available: {available}")
        out = Path(output_path)
        if not out.is_absolute():
            raise ValueError("output_path must be an absolute path.")
        out.parent.mkdir(parents=True, exist_ok=True)
        if out.exists():
            out.unlink()
        found.Export(System.IO.FileInfo(str(out)), ExportOptions.WithDefaults)
        return {"status": "exported", "text_list_name": name, "output_path": str(out)}

    def import_text_list(self, input_path: str, *, override: bool = True) -> Dict[str, Any]:
        import System
        from Siemens.Engineering import ImportOptions

        target = self._require_classic_target()
        src = Path(input_path)
        if not src.is_absolute() or not src.is_file():
            raise FileNotFoundError(f"input_path not found: {src}")
        text_lists = getattr(target, "TextLists", None)
        if text_lists is None or not hasattr(text_lists, "Import"):
            raise RuntimeError("TextLists.Import not available.")
        options = ImportOptions.Override if override else getattr(ImportOptions, "None")
        imported = text_lists.Import(System.IO.FileInfo(str(src)), options)
        names = [self._safe_str(getattr(t, "Name", "")) for t in self._iter_collection(text_lists)]
        return {
            "status": "imported",
            "input_path": str(src),
            "text_list_count": len(names),
            "text_lists": names,
            "import_result": self._safe_str(imported),
        }

    def list_text_lists(self, *, limit: int = 500) -> Dict[str, Any]:
        target = self._require_classic_target()
        text_lists = getattr(target, "TextLists", None)
        if text_lists is None:
            raise RuntimeError("HmiTarget.TextLists not available.")
        rows: List[Dict[str, Any]] = []
        for item in self._iter_collection(text_lists):
            name = self._safe_str(getattr(item, "Name", ""))
            if not name:
                continue
            rows.append({"name": name})
            if len(rows) >= max(1, int(limit)):
                break
        rows.sort(key=lambda row: row.get("name", ""))
        return {"status": "ok", "text_list_count": len(rows), "text_lists": rows}

    def read_text_list(
        self,
        text_list_name: str,
        *,
        work_dir: Optional[str] = None,
        export_path: Optional[str] = None,
    ) -> Dict[str, Any]:
        from src.hmi.text_list_xml import extract_list_name, parse_entries

        name = self._sanitize_openness_text(text_list_name)
        base = Path(work_dir) if work_dir else Path.cwd() / "hmi_text_list_cache"
        if work_dir and not base.is_absolute():
            raise ValueError("work_dir must be absolute when provided.")
        base.mkdir(parents=True, exist_ok=True)
        out = Path(export_path) if export_path else base / f"{name}_read.xml"
        if not out.is_absolute():
            raise ValueError("export_path must be absolute when provided.")
        if out.exists():
            out.unlink()
        export_result = self.export_text_list(name, str(out))
        xml_text = out.read_text(encoding="utf-8", errors="replace")
        entries = parse_entries(xml_text)
        return {
            "status": "ok",
            "text_list_name": extract_list_name(xml_text) or name,
            "export_path": str(out),
            "entry_count": len(entries),
            "entries": entries,
            "export": export_result,
        }

    def write_text_list(
        self,
        text_list_name: str,
        entries: List[Dict[str, Any]],
        *,
        work_dir: str,
        reference_text_list_name: Optional[str] = None,
        import_after_write: bool = True,
        add_missing: bool = True,
        remove_values: Optional[List[int]] = None,
    ) -> Dict[str, Any]:
        from src.hmi.text_list_xml import extract_list_name, parse_entries, patch_entries, rename_text_list

        name = self._sanitize_openness_text(text_list_name)
        if not name:
            raise ValueError("text_list_name is required")
        base = Path(work_dir)
        if not base.is_absolute():
            raise ValueError("work_dir must be an absolute path.")
        base.mkdir(parents=True, exist_ok=True)

        ref_name = self._sanitize_openness_text(reference_text_list_name) or name
        ref_export = base / f"{ref_name}_ref.xml"
        if ref_export.exists():
            ref_export.unlink()
        self.export_text_list(ref_name, str(ref_export))
        xml_text = ref_export.read_text(encoding="utf-8", errors="replace")

        updates: Dict[int, str] = {}
        for row in entries:
            if not isinstance(row, dict):
                continue
            value = row.get("value", row.get("step_no", row.get("from")))
            text = row.get("text", row.get("label", ""))
            if value is None:
                continue
            updates[int(value)] = self._sanitize_openness_text(text)

        patched_xml, patch_stats = patch_entries(
            xml_text,
            updates,
            add_missing=bool(add_missing),
            remove_values=remove_values,
        )
        if ref_name != name:
            patched_xml = rename_text_list(patched_xml, name)

        out_path = base / f"{name}_patched.xml"
        out_path.write_text(patched_xml, encoding="utf-8")
        before = parse_entries(xml_text)
        after = parse_entries(patched_xml)

        import_result = None
        if import_after_write:
            import_result = self.import_text_list(str(out_path))

        return {
            "status": "written",
            "text_list_name": extract_list_name(patched_xml) or name,
            "reference_text_list": ref_name,
            "patched_path": str(out_path),
            "patch_stats": patch_stats,
            "before_entry_count": len(before),
            "after_entry_count": len(after),
            "import": import_result,
        }

    def sync_alarm_text_lists_from_plc(
        self,
        *,
        plc_root: str,
        work_dir: str,
        manifest_path: Optional[str] = None,
        station_filter: Optional[List[str]] = None,
        dry_run: bool = True,
        import_after_write: bool = False,
    ) -> Dict[str, Any]:
        from src.hmi.plc_alarm_catalog import build_alarm_catalog, catalog_to_text_list_updates
        from src.hmi.text_list_xml import parse_entries

        manifest = self._load_hmi_manifest(manifest_path) if manifest_path else {}
        sync_cfg = manifest.get("alarm_sync") or {}
        base = Path(work_dir)
        if not base.is_absolute():
            raise ValueError("work_dir must be an absolute path.")
        base.mkdir(parents=True, exist_ok=True)

        catalog = build_alarm_catalog(
            Path(plc_root),
            cylinder_db_rel=str(sync_cfg.get("cylinder_db_rel") or ""),
            servo_axis_count=int(sync_cfg.get("servo_axis_count") or 32),
        )
        catalog_path = base / "plc_alarm_catalog.json"
        catalog_path.write_text(
            json.dumps(catalog, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        pattern = str(
            sync_cfg.get("per_station_lv2_list_pattern")
            or "DEMO00_{station}_LV2_Alarms"
        )
        reference = str(sync_cfg.get("reference_text_list") or "3000_ST_Alarm")
        stations = station_filter or list(sync_cfg.get("stations") or ["OP10"])
        plans: List[Dict[str, Any]] = []

        for station_id in stations:
            station_id = self._sanitize_openness_text(station_id)
            list_name = pattern.format(station=station_id, wp=int(station_id.replace("OP", "")) // 10 if station_id.startswith("OP") else 0)
            updates = catalog_to_text_list_updates(catalog, station_id=station_id, level="LV2")
            if not updates:
                plans.append({"station": station_id, "text_list_name": list_name, "status": "skipped", "reason": "no LV2 catalog entries"})
                continue

            existing_entries: List[Dict[str, Any]] = []
            try:
                read_result = self.read_text_list(list_name, work_dir=str(base / "reads"))
                existing_entries = read_result.get("entries") or []
            except Exception:
                try:
                    read_result = self.read_text_list(reference, work_dir=str(base / "reads"))
                    existing_entries = read_result.get("entries") or []
                except Exception as exc:
                    plans.append({"station": station_id, "text_list_name": list_name, "status": "failed", "error": self._safe_str(exc)})
                    continue

            existing_map = {int(row["value"]): row.get("text", "") for row in existing_entries}
            changed = {
                value: text
                for value, text in updates.items()
                if existing_map.get(value) != text
            }
            plan = {
                "station": station_id,
                "text_list_name": list_name,
                "reference_text_list": reference,
                "target_entry_count": len(updates),
                "changed_count": len(changed),
                "changed_preview": [{"value": k, "text": v} for k, v in sorted(changed.items())[:20]],
                "status": "planned",
            }
            if not changed and len(existing_map) >= len(updates):
                plan["status"] = "unchanged"
                plans.append(plan)
                continue

            if dry_run:
                plan["status"] = "dry_run"
                plans.append(plan)
                continue

            write_result = self.write_text_list(
                list_name,
                [{"value": value, "text": text} for value, text in updates.items()],
                work_dir=str(base / "writes"),
                reference_text_list_name=reference if list_name != reference else list_name,
                import_after_write=bool(import_after_write),
                add_missing=True,
            )
            plan["status"] = "applied"
            plan["write"] = write_result
            plans.append(plan)

        return {
            "status": "ok",
            "dry_run": bool(dry_run),
            "catalog_path": str(catalog_path),
            "alarm_count": catalog.get("alarm_count", 0),
            "plans": plans,
        }

    @staticmethod
    def _alarm_identifier(alarm: Any) -> Optional[int]:
        for attribute in ("ID", "Id", "AlarmId", "Number"):
            try:
                value = getattr(alarm, attribute)
                return int(value)
            except Exception:
                continue
        return None

    def _alarm_zh_item(self, alarm: Any) -> Any:
        for attribute in ("AlarmText", "Text", "DisplayText"):
            multilingual = getattr(alarm, attribute, None)
            if multilingual is None:
                continue
            items = getattr(multilingual, "Items", None)
            if items is None:
                items = getattr(multilingual, "Texts", None)
            candidates = list(self._iter_collection(items))
            for item in candidates:
                culture = self._safe_str(
                    getattr(item, "Culture", None)
                    or getattr(item, "Language", None)
                    or getattr(item, "Locale", None)
                )
                if "zh" in culture.lower():
                    return item
            if candidates:
                return candidates[0]
        return None

    def patch_discrete_alarm_texts(
        self,
        patches: Dict[str, str],
        *,
        dry_run: bool = True,
        confirmation: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Plan or apply zh-CN Classic HMI discrete-alarm text patches by alarm ID."""

        requested: Dict[int, str] = {}
        for raw_id, raw_text in (patches or {}).items():
            alarm_id = int(raw_id)
            text = self._sanitize_openness_text(raw_text)
            if alarm_id < 0 or not text:
                raise ValueError("discrete alarm patches require non-negative IDs and non-empty text")
            requested[alarm_id] = text
        if not requested:
            raise ValueError("discrete_alarm_texts must not be empty")
        if not dry_run and confirmation != "PATCH_HMI_DISCRETE_ALARM_TEXTS":
            raise ValueError("non-dry-run alarm patch requires confirmation=PATCH_HMI_DISCRETE_ALARM_TEXTS")

        target = self._require_classic_target()
        alarms = getattr(target, "DiscreteAlarms", None)
        if alarms is None:
            for attribute in ("AlarmInfo", "HmiAlarmProvider"):
                parent = getattr(target, attribute, None)
                alarms = getattr(parent, "DiscreteAlarms", None) if parent is not None else None
                if alarms is not None:
                    break
        if alarms is None:
            raise RuntimeError("Classic HMI DiscreteAlarms composition not available")

        found: Dict[int, Any] = {}
        for alarm in self._iter_collection(alarms):
            alarm_id = self._alarm_identifier(alarm)
            if alarm_id is not None and alarm_id in requested:
                found[alarm_id] = alarm

        changes = []
        for alarm_id, new_text in sorted(requested.items()):
            alarm = found.get(alarm_id)
            if alarm is None:
                continue
            item = self._alarm_zh_item(alarm)
            if item is None:
                changes.append({"id": alarm_id, "status": "blocked", "reason": "zh-CN text item not found"})
                continue
            current = self._safe_str(getattr(item, "Text", None) or getattr(item, "Value", None))
            row = {"id": alarm_id, "old_text": current, "new_text": new_text, "changed": current != new_text}
            if not dry_run and row["changed"]:
                if hasattr(item, "Text"):
                    item.Text = new_text
                elif hasattr(item, "Value"):
                    item.Value = new_text
                else:
                    row.update({"status": "blocked", "reason": "text item is not writable"})
                    changes.append(row)
                    continue
                row["status"] = "applied"
            else:
                row["status"] = "dry_run" if dry_run and row["changed"] else "unchanged"
            changes.append(row)

        saved = False
        if not dry_run and any(row.get("status") == "applied" for row in changes):
            project = self._project()
            project.Save()
            saved = True
        missing = sorted(set(requested) - set(found))
        blocked = [row for row in changes if row.get("status") == "blocked"]
        return {
            "status": "blocked" if missing or blocked else ("dry_run" if dry_run else "applied"),
            "dry_run": bool(dry_run),
            "requested_count": len(requested),
            "found_count": len(found),
            "changed_count": sum(bool(row.get("changed")) for row in changes),
            "missing_ids": missing,
            "changes": changes,
            "saved": saved,
        }

    def ensure_tag(
        self,
        tag_name: str,
        *,
        data_type: str,
        plc_tag: Optional[str] = None,
        connection_name: Optional[str] = None,
        tag_table_name: Optional[str] = None,
    ) -> Dict[str, Any]:
        target = self._require_classic_target()
        name = self._sanitize_openness_text(tag_name)
        if not name:
            raise ValueError("tag_name is required")

        conn = self._resolve_plc_connection_name(target, connection_name)
        tag, table_name = self._find_hmi_tag(target, name)
        if tag is None:
            raise RuntimeError(
                f"HMI tag '{name}' not found in tag tables. "
                "Create tag in TIA or import_tag_table with a patched Simatic ML tag XML."
            )

        updates: Dict[str, str] = {}
        if data_type:
            updates["DataType"] = data_type
        if conn:
            updates["Connection"] = conn
        if plc_tag:
            updates["PlcTag"] = self._sanitize_openness_text(plc_tag)

        applied: Dict[str, str] = {}
        for attr, value in updates.items():
            try:
                tag.SetAttribute(attr, value)
                applied[attr] = value
            except Exception:
                try:
                    setattr(tag, attr, value)
                    applied[attr] = value
                except Exception as exc:
                    logger.debug("[TiaHmiClassicService] tag attr %s skipped: %s", attr, exc)

        return {
            "status": "updated",
            "tag_name": name,
            "tag_table_name": table_name,
            "applied": applied,
        }

    def ensure_station_plc_tags(
        self,
        station: str,
        *,
        connection_name: Optional[str] = None,
        tag_table_name: Optional[str] = None,
    ) -> Dict[str, Any]:
        station_id = normalize_station(station)
        prefix = station_id
        results: List[Dict[str, Any]] = []
        errors: List[str] = []
        for pattern, data_type, plc_member in DEFAULT_STATION_PLC_TAGS:
            tag_name = pattern.format(prefix=prefix)
            plc_tag = plc_member.format(station=station_id)
            try:
                results.append(
                    self.ensure_tag(
                        tag_name,
                        data_type=data_type,
                        plc_tag=plc_tag,
                        connection_name=connection_name,
                        tag_table_name=tag_table_name,
                    )
                )
            except Exception as exc:
                errors.append(f"{tag_name}: {self._safe_str(exc)}")
        return {
            "status": "ok" if not errors else "partial",
            "station": station_id,
            "tags": results,
            "errors": errors,
        }

    def patch_artifacts(
        self,
        *,
        work_dir: str,
        from_station: str,
        to_station: str,
        from_screen: Optional[str] = None,
        to_screen: Optional[str] = None,
        glob: str = "*.xml",
    ) -> Dict[str, Any]:
        directory = Path(work_dir)
        if not directory.is_absolute():
            raise ValueError("work_dir must be an absolute path.")
        replacements = build_station_replacements(
            from_station,
            to_station,
            from_screen=from_screen,
            to_screen=to_screen,
        )
        return patch_directory(directory, replacements, glob=glob)

    def write_step_text_list_artifact(
        self,
        station: str,
        entries: List[Dict[str, Any]],
        output_dir: str,
        *,
        list_name: Optional[str] = None,
        reference_export_path: Optional[str] = None,
    ) -> Dict[str, Any]:
        station_id = normalize_station(station)
        text_list_name = self._sanitize_openness_text(list_name or f"{station_id}_Steps")
        out = Path(output_dir)
        if not out.is_absolute():
            raise ValueError("output_dir must be an absolute path.")
        out.mkdir(parents=True, exist_ok=True)

        rows: List[Tuple[int, str]] = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            step_no = entry.get("step_no", entry.get("StepNo", entry.get("value")))
            text = entry.get("text", entry.get("StepName", entry.get("name", "")))
            if step_no is None:
                continue
            rows.append((int(step_no), self._sanitize_openness_text(text)))
        rows.sort(key=lambda pair: pair[0])
        if not rows:
            raise ValueError("entries must contain at least one step_no/text pair.")

        json_path = out / f"{text_list_name}.json"
        json_path.write_text(
            json.dumps(
                {"station": station_id, "text_list_name": text_list_name, "entries": [{"step_no": s, "text": t} for s, t in rows]},
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        csv_path = out / f"{text_list_name}.csv"
        csv_lines = ["StepNo,StepName,Station"]
        for step_no, text in rows:
            csv_lines.append(f'{step_no},"{text.replace(chr(34), chr(34)+chr(34))}",{station_id}')
        csv_path.write_text("\n".join(csv_lines) + "\n", encoding="utf-8-sig")

        xml_path = out / f"{text_list_name}.xml"
        if reference_export_path and Path(reference_export_path).is_file():
            ref = Path(reference_export_path).read_text(encoding="utf-8", errors="replace")
            body_lines = []
            for step_no, text in rows:
                safe = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
                body_lines.append(f'    <Entry Value="{step_no}"><Text><MultiLanguageText Lang="zh-CN">{safe}</MultiLanguageText></Text></Entry>')
            if "<Name>" in ref:
                patched = re.sub(r"<Name>[^<]+</Name>", f"<Name>{text_list_name}</Name>", ref, count=1)
                if "<Entries>" in patched:
                    patched = re.sub(
                        r"<Entries>.*</Entries>",
                        "<Entries>\n" + "\n".join(body_lines) + "\n  </Entries>",
                        patched,
                        count=1,
                        flags=re.DOTALL,
                    )
                else:
                    patched = patched + "\n<Entries>\n" + "\n".join(body_lines) + "\n</Entries>\n"
                xml_path.write_text(patched, encoding="utf-8")
            else:
                xml_path.write_text(self._minimal_text_list_xml(text_list_name, rows), encoding="utf-8")
        else:
            xml_path.write_text(self._minimal_text_list_xml(text_list_name, rows), encoding="utf-8")

        return {
            "status": "written",
            "station": station_id,
            "text_list_name": text_list_name,
            "entry_count": len(rows),
            "files": [str(xml_path), str(csv_path), str(json_path)],
            "import_note": "Import OPxx_Steps.xml via superplc_hmi_import_text_list after validating format in TIA.",
        }

    @staticmethod
    def _minimal_text_list_xml(name: str, rows: List[Tuple[int, str]]) -> str:
        lines = [
            '<?xml version="1.0" encoding="utf-8"?>',
            "<Document>",
            f'  <TextList Name="{name}">',
            "    <Entries>",
        ]
        for step_no, text in rows:
            safe = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            lines.append(f'      <Entry Value="{step_no}"><Text><MultiLanguageText Lang="zh-CN">{safe}</MultiLanguageText></Text></Entry>')
        lines.extend(["    </Entries>", "  </TextList>", "</Document>"])
        return "\n".join(lines) + "\n"

    def setup_station_screen(
        self,
        station: str,
        *,
        template_screen: Optional[str] = None,
        from_station: Optional[str] = None,
        screen_name: Optional[str] = None,
        work_dir: Optional[str] = None,
        connection_name: Optional[str] = None,
        tag_table_name: Optional[str] = None,
        step_entries: Optional[List[Dict[str, Any]]] = None,
        step_entries_path: Optional[str] = None,
        import_screen: bool = True,
        import_text_list_after_write: bool = False,
        manifest_path: Optional[str] = None,
    ) -> Dict[str, Any]:
        manifest = self._load_hmi_manifest(manifest_path)
        station_id = normalize_station(station)
        src_station = normalize_station(from_station or manifest.get("reference_station") or "OP10")
        template = self._sanitize_openness_text(
            template_screen or manifest.get("template_screen") or manifest.get("reference_screen") or ""
        )
        target_screen = self._sanitize_openness_text(
            screen_name or str(manifest.get("screen_name_pattern") or "{station}_Auto").format(station=station_id)
        )
        base_work = Path(work_dir or manifest.get("work_dir") or "")
        if not str(base_work):
            raise ValueError("work_dir is required (absolute path) or set work_dir in hmi_manifest.json")
        if not base_work.is_absolute():
            raise ValueError("work_dir must be an absolute path.")
        base_work.mkdir(parents=True, exist_ok=True)

        entries = list(step_entries or [])
        if step_entries_path:
            path = Path(step_entries_path)
            payload = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(payload, dict) and isinstance(payload.get("entries"), list):
                entries.extend(payload["entries"])
            elif isinstance(payload, list):
                entries.extend(payload)

        screen_export = base_work / f"{template}_export.xml"
        screen_patched = base_work / f"{target_screen}.xml"
        export_result = self.export_screen(template, str(screen_export))
        patched_text = patch_text(
            screen_export.read_text(encoding="utf-8", errors="replace"),
            build_station_replacements(src_station, station_id, from_screen=template, to_screen=target_screen),
        )
        screen_patched.write_text(patched_text, encoding="utf-8")

        import_result = None
        if import_screen:
            import_result = self.import_screen(str(screen_patched))

        tag_result = self.ensure_station_plc_tags(
            station_id,
            connection_name=connection_name,
            tag_table_name=tag_table_name,
        )

        text_list_result = None
        text_list_import = None
        if entries:
            text_out = base_work / "text_lists"
            list_pattern = str(manifest.get("text_list_name_pattern") or "{station}_Steps")
            ref_export = manifest.get("text_list_reference_export")
            text_list_result = self.write_step_text_list_artifact(
                station_id,
                entries,
                str(text_out),
                list_name=list_pattern.format(station=station_id),
                reference_export_path=ref_export,
            )
            if import_text_list_after_write:
                xml_file = next((p for p in text_list_result.get("files", []) if p.endswith(".xml")), None)
                if xml_file:
                    try:
                        text_list_import = self.import_text_list(xml_file)
                    except Exception as exc:
                        text_list_import = {"status": "failed", "error": self._safe_str(exc)}

        return {
            "status": "ok",
            "station": station_id,
            "template_screen": template,
            "screen_name": target_screen,
            "work_dir": str(base_work),
            "export_screen": export_result,
            "patched_screen": str(screen_patched),
            "import_screen": import_result,
            "tags": tag_result,
            "text_list": text_list_result,
            "text_list_import": text_list_import,
            "workflow_note": "Classic path: export template Simatic ML → patch XML → import screen; tags updated via ensure_tag.",
        }

    def _get_hmi_compilable(self, target: Any) -> Tuple[Any, str]:
        from Siemens.Engineering.Compiler import ICompilable

        candidates: List[Any] = [target]
        device_name = self._safe_str(getattr(self.manager, "hmi_device_name", ""))
        for device in self._iter_collection(self._project().Devices):
            if device_name and self._safe_str(getattr(device, "Name", "")) != device_name:
                continue
            candidates.append(device)
            for item in self._iter_collection(getattr(device, "DeviceItems", None)):
                candidates.append(item)
        for obj in candidates:
            get_service = getattr(obj, "GetService", None)
            if not callable(get_service):
                continue
            try:
                compilable = get_service[ICompilable]()
                if compilable is not None:
                    return compilable, self._safe_str(type(obj))
            except Exception:
                continue
        return None, ""

    def compile_hmi(self, *, max_messages: int = 200) -> Dict[str, Any]:
        target = self._require_classic_target()
        compilable, source_type = self._get_hmi_compilable(target)
        if compilable is None:
            return {
                "status": "skipped",
                "success": False,
                "message": "ICompilable not found for Classic HMI target.",
            }
        result = compilable.Compile()
        messages = self._flatten_compiler_messages(getattr(result, "Messages", None), max_messages=max_messages)
        error_count = int(getattr(result, "ErrorCount", 0) or 0)
        return {
            "status": "compiled",
            "compile_source_type": source_type,
            "state": self._safe_str(getattr(result, "State", "")),
            "error_count": error_count,
            "warning_count": int(getattr(result, "WarningCount", 0) or 0),
            "success": error_count == 0,
            "messages": messages,
        }

    def read_element(self, element_type: str, element_name: str) -> Dict[str, Any]:
        kind = str(element_type or "").strip().lower()
        name = str(element_name or "").strip()
        if kind in {"screen", "screens"}:
            return self.read_screen(name)
        if kind in {"tag", "tags"}:
            tag, table_name = self._find_hmi_tag(self._require_classic_target(), name)
            if tag is None:
                raise RuntimeError(f"HMI tag '{name}' not found.")
            # Attribute names differ from direct properties in Classic. Report
            # only values actually read, and expose the available schema.
            values, errors, infos = {}, {}, []
            for info in tag.GetAttributeInfos():
                key = str(info.Name)
                infos.append({"name": key, "type": str(getattr(info, "Type", "")), "access": str(getattr(info, "AccessMode", ""))})
                try:
                    values[key] = self._safe_str(tag.GetAttribute(key))
                except Exception as exc:
                    errors[key] = self._safe_str(exc)
            row = {"name": name, "table": table_name,
                   "datatype": values.get("DataType", values.get("DataTypeName", "")),
                   "connection": values.get("Connection", ""),
                   "plctag": values.get("ControllerTag", values.get("PlcTag", "")),
                   "address": values.get("LogicalAddress", values.get("Address", "")),
                   "length": values.get("Length", "")}
            return {"status": "ok", "tag": row,
                    "attributes": values, "attribute_infos": infos, "read_errors": errors}
        if kind in {"connection", "connections"}:
            rows = self.list_connections().get("connections", [])
            match = [row for row in rows if row.get("name") == name]
            if not match:
                raise RuntimeError(f"HMI connection '{name}' not found.")
            return {"status": "ok", "connection": match[0]}
        if kind in {"text_list", "text_lists", "textlist"}:
            return self.read_text_list(name)
        raise ValueError(f"Unsupported element_type '{element_type}'. Use screen|tag|connection|text_list.")

    def _flatten_compiler_messages(self, composition: Any, *, max_messages: int) -> List[Dict[str, str]]:
        rows: List[Dict[str, str]] = []

        def walk(node: Any, path: str = "") -> None:
            if node is None or len(rows) >= max_messages:
                return
            try:
                desc = self._safe_str(getattr(node, "Description", ""))
                state = self._safe_str(getattr(node, "State", ""))
                node_path = self._safe_str(getattr(node, "Path", "")) or path
                if desc or state:
                    rows.append({"path": node_path, "state": state, "description": desc})
                for child in self._iter_collection(getattr(node, "Messages", None)):
                    walk(child, node_path)
            except Exception:
                return

        for msg in self._iter_collection(composition):
            walk(msg)
        return rows
