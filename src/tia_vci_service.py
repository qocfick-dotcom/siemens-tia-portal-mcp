from __future__ import annotations

import json
import re
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, asdict
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from src.tia_code_transform_service import compile_result_ok


@dataclass
class VciWorkspaceInfo:
    name: str
    source: str = ""
    member_count: int = 0
    members: Optional[List[str]] = None


@dataclass
class VciMappingInfo:
    name: str
    source: str = ""
    member_count: int = 0
    members: Optional[List[str]] = None


class _SelectedPaths(set):
    """Narrow candidate comparisons without weakening the VCI equivalence check."""
    def __init__(self, paths):
        from src.tia_vci_connect_blocks import _path_tail_key
        super().__init__(paths)
        self.by_tail = {}
        for path in self:
            self.by_tail.setdefault(_path_tail_key(path), []).append(path)


class TiaVciService:
    """High-level VCI adapter for SuperPLC.

    The service is intentionally split into two layers:
    - discovery/adaptation against the connected TIA project using reflection
    - local offline workspace bookkeeping for AI-assisted inspection

    The implementation remains defensive because the exact Openness VCI surface
    varies across TIA versions. We prefer explicit workspace/mapping operations
    and return structured diagnostics whenever the real VCI entry point cannot
    be resolved.
    """

    DEFAULT_WORKSPACE_NAME = "WorkSpace_AIPLC"
    DEFAULT_MAPPING_NAME = "WorkSpace_AIPLC_Mapping"

    def __init__(self, manager: Any) -> None:
        self.manager = manager
        self.root = Path.cwd()

    # ---------------------------------------------------------------------
    # Core context helpers
    # ---------------------------------------------------------------------
    def _project(self) -> Any:
        project = getattr(self.manager, "project", None)
        if project is None:
            raise RuntimeError("SuperPLC is not connected to a TIA Portal project")
        return project

    def _project_name(self) -> str:
        project = self._project()
        name = str(getattr(project, "Name", "") or "").strip()
        if name:
            return name
        project_path = str(getattr(project, "Path", "") or "").strip()
        if project_path:
            return Path(project_path.rstrip("\\/")).name
        return "tia_project"

    def _safe_name(self, value: str, fallback: str = "unnamed") -> str:
        import re

        value = str(value or "").strip() or fallback
        value = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", value)
        value = re.sub(r"\s+", " ", value).strip(" .")
        return value or fallback

    def _resolve_local_path(self, local_path: Optional[str] = None) -> Path:
        raw = str(local_path or "").strip()
        if not raw:
            raise ValueError(
                "local_path is required: absolute path to the TIA VCI workspace root "
                "(project-side folder, not under SuperPLC)."
            )
        path = Path(raw)
        if not path.is_absolute():
            raise ValueError("local_path must be an absolute path to the project VCI workspace root.")
        return path.resolve()

    def _ensure_local_layout(self, local_path: Path) -> Dict[str, str]:
        local_path.mkdir(parents=True, exist_ok=True)
        (local_path / "reports").mkdir(parents=True, exist_ok=True)
        (local_path / "backups").mkdir(parents=True, exist_ok=True)
        (local_path / ".vci").mkdir(parents=True, exist_ok=True)
        export_format_config = self._ensure_vci_export_format_config(local_path)
        return {
            "local_path": str(local_path),
            "reports_path": str(local_path / "reports"),
            "backups_path": str(local_path / "backups"),
            "vci_config_dir": str(local_path / ".vci"),
            "export_format_config_path": export_format_config.get("path", ""),
            "export_format_config_created": str(bool(export_format_config.get("created"))),
        }

    def _iter_public_members(self, obj: Any) -> List[str]:
        if obj is None:
            return []
        try:
            return sorted([name for name in dir(obj) if not name.startswith("_")])
        except Exception:
            return []

    def _iter_collection(self, value: Any) -> Iterable[Any]:
        if value is None:
            return []
        try:
            return list(value)
        except Exception:
            pass
        for attr in ("Items", "Workspaces", "MappedObjects", "WorkspaceMappings", "Mappings", "Groups"):
            try:
                nested = getattr(value, attr)
                return self._iter_collection(nested)
            except Exception:
                continue
        return []

    def _get_first_attr(self, obj: Any, names: List[str]) -> Any:
        for name in names:
            try:
                value = getattr(obj, name)
                if value is not None:
                    return value
            except Exception:
                continue
        return None

    def _call_first(self, obj: Any, names: List[str], *args: Any) -> tuple[bool, Any, str]:
        last_error: Any = None
        for name in names:
            try:
                member = getattr(obj, name)
            except Exception:
                continue
            try:
                if callable(member):
                    return True, member(*args), name
                invoke = getattr(member, "Invoke", None)
                if callable(invoke):
                    return True, invoke(*args), name
            except Exception as exc:
                last_error = exc
                continue
        return False, last_error, ""

    def _load_vci_types(self) -> tuple[bool, Dict[str, Any], str]:
        """Load documented Openness VCI types.

        The official API entry is:
        project.GetService<Siemens.Engineering.VersionControl.VersionControlInterface>()
        then versionControlInterface.WorkspaceGroup.
        """
        try:
            import clr  # noqa: F401
            import System
            from System.Globalization import CultureInfo
            from System.IO import DirectoryInfo
            from Siemens.Engineering.VersionControl import (  # type: ignore
                SynchronizationMode,
                VersionControlInterface,
            )

            # WorkspaceMapping/IndividualObjectSynchronizationStatus was
            # superseded by MappedObject.GetStatus()/Synchronize() in V20 and
            # removed from the newest API surface. Keep it optional so the
            # adapter can use the documented V20 API first while remaining
            # compatible with V18/V19 projects.
            try:
                from Siemens.Engineering.VersionControl import IndividualObjectSynchronizationStatus  # type: ignore
            except Exception:
                IndividualObjectSynchronizationStatus = None

            return True, {
                "CultureInfo": CultureInfo,
                "DirectoryInfo": DirectoryInfo,
                "IndividualObjectSynchronizationStatus": IndividualObjectSynchronizationStatus,
                "SynchronizationMode": SynchronizationMode,
                "VersionControlInterface": VersionControlInterface,
                "System": System,
            }, ""
        except Exception as exc:
            return False, {}, str(exc)

    def _get_vci_interface(self) -> tuple[bool, Any, Dict[str, Any], str]:
        ok, types, error = self._load_vci_types()
        if not ok:
            return False, None, types, error
        project = self._project()
        vci_type = types["VersionControlInterface"]
        try:
            get_service = getattr(project, "GetService")
            try:
                vci = get_service[vci_type]()
            except Exception:
                vci = get_service(vci_type)
            if vci is None:
                return False, None, types, "project.GetService<VersionControlInterface>() returned null"
            return True, vci, types, ""
        except Exception as exc:
            return False, None, types, str(exc)

    def _get_workspace_group(self) -> tuple[bool, Any, Dict[str, Any], str]:
        ok, vci, types, error = self._get_vci_interface()
        if not ok:
            return False, None, types, error
        try:
            group = getattr(vci, "WorkspaceGroup")
            if group is None:
                return False, None, types, "VersionControlInterface.WorkspaceGroup returned null"
            return True, group, types, ""
        except Exception as exc:
            return False, None, types, str(exc)

    def _directory_info(self, local_path: Path) -> Any:
        ok, types, error = self._load_vci_types()
        if not ok:
            raise RuntimeError(error)
        return types["DirectoryInfo"](str(local_path))

    def _set_workspace_root_path(self, workspace: Any, local_path: Path) -> List[str]:
        updated: List[str] = []
        try:
            setattr(workspace, "RootPath", self._directory_info(local_path))
            updated.append("RootPath")
        except Exception:
            updated.extend(self._set_path_property(workspace, local_path))
        return updated

    def _object_name(self, obj: Any) -> str:
        for attr in ("Name", "DisplayName", "Label"):
            try:
                value = str(getattr(obj, attr, "") or "").strip()
                if value:
                    return value
            except Exception:
                pass
        return str(obj or "")

    def _sync_object_name(self, sync_object: Any) -> str:
        for attr in ("EngineeringObject", "LinkedProjectObject"):
            try:
                linked = getattr(sync_object, attr, None)
            except Exception:
                linked = None
            linked_name = self._object_name(linked)
            if linked_name:
                return linked_name
        return self._object_name(sync_object)

    def _find_named(self, collection: Any, name: str) -> Any:
        name_cf = str(name or "").casefold()
        if collection is None:
            return None
        for method in ("Find", "FindByName", "GetByName"):
            try:
                found = getattr(collection, method)(name)
                if found is not None:
                    return found
            except Exception:
                pass
        for item in self._iter_collection(collection):
            if self._object_name(item).casefold() == name_cf:
                return item
        return None

    def _create_named(self, collection: Any, names: List[str], *args: Any) -> tuple[bool, Any, str]:
        if collection is None:
            return False, None, ""
        return self._call_first(collection, names, *args)

    def _delete_named(self, target: Any) -> tuple[bool, Any, str]:
        if target is None:
            return False, None, ""
        return self._call_first(target, ["Delete", "Remove", "DeleteFromProject", "RemoveFromProject", "Dispose"])

    def _set_path_property(self, obj: Any, local_path: Path) -> List[str]:
        updated: List[str] = []
        for attr in ("Path", "LocalPath", "WorkspacePath", "Directory", "FolderPath"):
            try:
                if hasattr(obj, attr):
                    setattr(obj, attr, str(local_path))
                    updated.append(attr)
            except Exception:
                continue
        return updated

    # ---------------------------------------------------------------------
    # Discovery / adaptation
    # ---------------------------------------------------------------------
    def _discover_vci_api(self) -> Dict[str, Any]:
        project = self._project()
        manager = self.manager
        dll_hints = []
        for attr in ("fallback_dll_path", "connected_version", "portal", "project", "_bootstrap"):
            try:
                value = getattr(manager, attr, None)
                if value is not None:
                    dll_hints.append({"source": attr, "value": str(value)})
            except Exception:
                continue

        project_members = self._iter_public_members(project)
        composition_infos = []
        service_infos = []
        for method_name, sink in (("GetCompositionInfos", composition_infos), ("GetServiceInfos", service_infos)):
            try:
                method = getattr(project, method_name, None)
                if callable(method):
                    result = method()
                    for item in self._iter_collection(result):
                        sink.append({"name": self._object_name(item), "members": self._iter_public_members(item)[:40]})
            except Exception:
                continue

        service_ok, vci, _types, service_error = self._get_vci_interface()
        group_ok, workspace_group, _types2, group_error = self._get_workspace_group()
        project_hits = [name for name in project_members if any(term in name.lower() for term in ("versioncontrol", "vci", "workspace", "mapping"))]
        has_real_entry = bool(service_ok and group_ok and workspace_group is not None)
        notes = [] if has_real_entry else ["project.GetService<VersionControlInterface>() 或 VersionControlInterface.WorkspaceGroup 不可用。"]
        if service_error:
            notes.append(service_error)
        if group_error and group_error != service_error:
            notes.append(group_error)
        return {
            "project_member_hits": project_hits,
            "composition_hits": composition_infos,
            "service_hits": service_infos,
            "dll_hints": dll_hints[:40],
            "documented_api": "project.GetService<Siemens.Engineering.VersionControl.VersionControlInterface>().WorkspaceGroup",
            "service_resolved": bool(service_ok),
            "workspace_group_resolved": bool(group_ok),
            "has_real_entry": has_real_entry,
            "backend_mode": "real_vci" if has_real_entry else "unsupported",
            "notes": notes,
            "service_error": service_error,
            "workspace_group_error": group_error,
            "vci_type": str(type(vci)) if vci is not None else "",
        }

    def _vci_root_candidates(self) -> List[Dict[str, Any]]:
        candidates: List[Dict[str, Any]] = []
        ok, workspace_group, _types, error = self._get_workspace_group()
        if ok and workspace_group is not None:
            candidates.append({
                "source": "project.GetService<VersionControlInterface>().WorkspaceGroup",
                "object": workspace_group,
                "members": self._iter_public_members(workspace_group)[:80],
            })
        elif error:
            candidates.append({"source": "documented_api_error", "object": None, "members": [], "error": error})
        return [item for item in candidates if item.get("object") is not None]

    def _workspace_collection(self, root_obj: Any) -> Any:
        return self._get_first_attr(root_obj, ["Workspaces", "VciWorkspaces", "Workspace", "Items", "Children"])

    def _workspace_mapping_collection(self, workspace_obj: Any) -> Any:
        return self._get_first_attr(workspace_obj, ["Mappings", "WorkspaceMappings", "VciWorkspaceMappings", "Items"])

    def _workspace_sync_collection(self, workspace_obj: Any) -> Any:
        """Return the documented synchronization collection for this TIA version.

        V20 introduced Workspace.MappedObjects and deprecated Workspace.Mappings.
        Creation/update code still uses the legacy mapping composition where it
        exists, while status and synchronization always prefer MappedObjects.
        """
        mapped_objects = self._get_first_attr(workspace_obj, ["MappedObjects"])
        if mapped_objects is not None:
            return mapped_objects
        return self._workspace_mapping_collection(workspace_obj)

    def _workspace_root_path(self, workspace_obj: Any) -> str:
        try:
            root_path = getattr(workspace_obj, "RootPath", None)
            if root_path is None:
                return ""
            full_name = getattr(root_path, "FullName", None)
            return str(full_name or root_path or "")
        except Exception:
            return ""

    def _paths_equal(self, left: Any, right: Any) -> bool:
        left_text = str(left or "").strip()
        right_text = str(right or "").strip()
        if not left_text and not right_text:
            return True
        if not left_text or not right_text:
            return False
        try:
            return Path(left_text).resolve().casefold() == Path(right_text).resolve().casefold()
        except Exception:
            return left_text.casefold().rstrip("\\/") == right_text.casefold().rstrip("\\/")

    def _find_workspace_by_name(self, workspace_name: str, exclude: Any = None) -> Any:
        workspace_name_cf = str(workspace_name or "").casefold()
        for root in self._vci_root_candidates():
            collection = self._workspace_collection(root.get("object"))
            for item in self._iter_collection(collection):
                if exclude is not None and item == exclude:
                    continue
                if self._object_name(item).casefold() == workspace_name_cf:
                    return item
        return None

    def _set_workspace_name(self, workspace: Any, new_name: str) -> List[str]:
        updated: List[str] = []
        try:
            setattr(workspace, "Name", str(new_name))
            updated.append("Name")
        except Exception:
            pass
        return updated

    def _relative_workspace_path(self, mapping_obj: Any) -> str:
        try:
            legacy_path = str(getattr(mapping_obj, "RelativeWorkspacePath", "") or "")
            if legacy_path:
                return legacy_path
        except Exception:
            pass

        # V20 MappedObject exposes the directory, base file name and file
        # format separately instead of RelativeWorkspacePath.
        try:
            directory_obj = getattr(mapping_obj, "DirectoryPath", None)
            directory = str(getattr(directory_obj, "FullName", None) or directory_obj or "")
            file_name = str(getattr(mapping_obj, "FileNameWithoutExtension", "") or "").strip()
            file_format = str(getattr(mapping_obj, "FileFormat", "") or "").strip()
        except Exception:
            return ""
        if not file_name:
            return ""

        format_key = file_format.casefold().lstrip(".")
        extension = {
            "simaticml": ".xml",
            "xml": ".xml",
            "scl": ".scl",
            "stl": ".awl",
            "awl": ".awl",
            "db": ".db",
        }.get(format_key, f".{format_key}" if format_key else "")
        if extension and file_name.casefold().endswith(extension.casefold()):
            extension = ""

        directory = directory.replace("/", "\\").strip()
        # DirectoryPath is documented as workspace-relative. Some Openness
        # builds stringify it as a rooted path; remove a discovered workspace
        # root when possible before normalizing it as a VCI relative path.
        current = mapping_obj
        for _ in range(4):
            try:
                current = getattr(current, "Parent", None)
            except Exception:
                current = None
            if current is None:
                break
            root_path = self._workspace_root_path(current)
            if root_path and directory.casefold().startswith(root_path.replace("/", "\\").rstrip("\\").casefold()):
                directory = directory[len(root_path.rstrip("\\/")):]
                break
        combined = "\\".join(part for part in (directory.strip("\\"), file_name + extension) if part)
        return self._normalize_relative_workspace_path(combined)

    def _normalize_relative_workspace_path(self, value: str) -> str:
        rel = str(value or "").strip().replace("/", "\\")
        rel = rel.lstrip("\\")
        if not rel:
            rel = "PLC\\PLC.xml"
        if ".." in Path(rel).parts:
            raise ValueError("VCI relativeWorkspacePath must not contain '..'")
        return "\\" + rel

    def _default_relative_path_for_object(self, obj: Any) -> str:
        name = self._safe_name(self._object_name(obj), "ProjectObject")
        return self._normalize_relative_workspace_path(f"PLC\\Objects\\{name}.xml")

    def _safe_snapshot_text(self, value: Any, max_len: int = 240) -> str:
        try:
            text = str(value)
        except Exception as exc:
            text = f"<stringify failed: {exc}>"
        text = text.replace("\x00", "")
        if len(text) > max_len:
            text = text[:max_len] + "...<truncated>"
        return text

    def _workspace_config_member_snapshot(self, workspace_obj: Any) -> List[Dict[str, Any]]:
        """Return small JSON-safe reflection details for VCI Workspace config-like members."""
        if workspace_obj is None:
            return []
        keywords = (
            "auto",
            "assign",
            "path",
            "sync",
            "synchron",
            "segment",
            "format",
            "export",
            "import",
            "configuration",
            "config",
            "workspace",
            "language",
            "mapping",
        )
        result: List[Dict[str, Any]] = []
        names = [name for name in self._iter_public_members(workspace_obj) if any(term in name.lower() for term in keywords)]
        for name in names[:80]:
            entry: Dict[str, Any] = {
                "name": self._safe_snapshot_text(name, 120),
                "member_type": "",
                "can_read": False,
                "can_write": False,
                "current_value": "",
                "value_type": "",
                "is_callable": False,
                "error": "",
            }
            value: Any = None
            read_ok = False
            try:
                value = getattr(workspace_obj, name)
                read_ok = True
                entry["can_read"] = True
                entry["member_type"] = self._safe_snapshot_text(type(value), 180)
                entry["value_type"] = self._safe_snapshot_text(type(value), 180)
                entry["is_callable"] = bool(callable(value))
                if callable(value):
                    entry["current_value"] = "<callable>"
                elif isinstance(value, (str, int, float, bool)) or value is None:
                    entry["current_value"] = value
                    if isinstance(value, bool):
                        entry["bool_value"] = value
                else:
                    full_name = getattr(value, "FullName", None)
                    name_value = getattr(value, "Name", None)
                    entry["current_value"] = self._safe_snapshot_text(full_name or name_value or value)
            except Exception as exc:
                entry["error"] = self._safe_snapshot_text(exc)
            if read_ok and not callable(value):
                try:
                    setattr(workspace_obj, name, value)
                    entry["can_write"] = True
                except Exception:
                    entry["can_write"] = False
            result.append(entry)
        return result

    def _selected_workspace_mapping(self, workspace_name: str, mapping_name: str) -> Tuple[Optional[Any], Optional[Any], Optional[Dict[str, Any]]]:
        for root in self._vci_root_candidates():
            collection = self._workspace_collection(root.get("object"))
            workspace = self._find_named(collection, workspace_name)
            if workspace is None:
                continue
            mapping_collection = self._workspace_sync_collection(workspace)
            mapping = self._find_named(mapping_collection, mapping_name)
            if mapping is None:
                requested = self._normalize_relative_workspace_path(mapping_name).casefold()
                for candidate in self._iter_collection(mapping_collection):
                    candidate_path = self._relative_workspace_path(candidate)
                    if candidate_path and self._normalize_relative_workspace_path(candidate_path).casefold() == requested:
                        mapping = candidate
                        break
            return workspace, mapping, root
        return None, None, None

    def _find_mapping_for_project_object(self, workspace: Any, project_object: Any) -> Any:
        mapping_collection = self._workspace_sync_collection(workspace)
        if mapping_collection is None or project_object is None:
            return None
        try:
            mapping = mapping_collection.Find(project_object)
            if mapping is not None:
                return mapping
        except Exception:
            pass
        for mapping in self._iter_collection(mapping_collection):
            try:
                linked_object = getattr(mapping, "EngineeringObject", None)
                if linked_object is None:
                    linked_object = getattr(mapping, "LinkedProjectObject", None)
                if linked_object == project_object:
                    return mapping
            except Exception:
                continue
        return None

    def _resolve_linked_project_object(self, target_object_name: Optional[str] = None) -> Any:
        target = str(target_object_name or "").strip()
        project_service = getattr(self.manager, "_project_service", None)
        if target and project_service is not None:
            finder = getattr(project_service, "_find_block", None)
            if callable(finder):
                block = finder(target)
                if block is not None:
                    return block
        plc = getattr(self.manager, "plc_software", None)
        if plc is not None:
            return plc
        return self._project()

    def _backend_mode(self, discovery: Dict[str, Any], roots: List[Dict[str, Any]]) -> str:
        if bool(discovery.get("has_real_entry")) and bool(roots):
            return "real_vci"
        if bool(discovery.get("has_real_entry")):
            return "real_vci_no_root"
        return "unsupported"

    # ---------------------------------------------------------------------
    # Local bookkeeping
    # ---------------------------------------------------------------------
    def _resolve_workspace_root(self, project_name: str = None) -> Path:
        name = project_name or self._project_name()
        return Path.cwd() / "_workspace" / self._safe_name(name)

    def _default_export_formats_config(self) -> str:
        return """<!--Changing the content of this file will impact the VCI export workflows-->
<ExportExtensions>
  <ExportExtension ObjectId="HMI Unified Global Scripts" Value="Simatic SD (.yml, .js)" />
  <ExportExtension ObjectId="Code blocks - LAD" Value=".xml" />
  <ExportExtension ObjectId="Code blocks - FBD" Value=".xml" />
  <ExportExtension ObjectId="Code blocks - SCL" Value=".scl" />
  <ExportExtension ObjectId="Code blocks - STL" Value=".xml" />
  <ExportExtension ObjectId="Code blocks - GRAPH" Value=".xml" />
  <ExportExtension ObjectId="Data blocks" Value=".xml" />
  <ExportExtension ObjectId="Safety data blocks (F-DBs)" Value=".xml" />
  <ExportExtension ObjectId="PLC data types" Value=".xml" />
  <ExportExtension ObjectId="F-compliant PLC data types (UDT)" Value=".xml" />
  <ExportExtension ObjectId="PLC tag tables" Value=".xml" />
  <ExportExtension ObjectId="Technology objects" Value=".xml" />
</ExportExtensions>"""

    def _ensure_vci_export_format_config(self, local_path: Path) -> Dict[str, Any]:
        vci_dir = local_path / ".vci"
        vci_dir.mkdir(parents=True, exist_ok=True)
        config_path = vci_dir / "workspace.vci.exportFormats.config"
        if config_path.exists() and config_path.stat().st_size > 0:
            return {"configured": True, "created": False, "path": str(config_path)}
        config_path.write_text(self._default_export_formats_config(), encoding="utf-8")
        return {"configured": True, "created": True, "path": str(config_path)}

    def _local_file_snapshot(self, local_path: Path) -> Dict[str, int]:
        if not local_path.exists():
            return {}
        ignored = {"backups", "reports"}
        snapshot: Dict[str, int] = {}
        for path in local_path.rglob("*"):
            if not path.is_file() or any(part in ignored for part in path.relative_to(local_path).parts):
                continue
            snapshot[path.relative_to(local_path).as_posix()] = path.stat().st_mtime_ns
        return snapshot

    def _changed_files(self, before: Dict[str, int], after: Dict[str, int]) -> List[str]:
        names = set(before) | set(after)
        return sorted([name for name in names if before.get(name) != after.get(name)])

    def _get_individual_status_service(self, mapping: Any) -> tuple[bool, Any, str]:
        # V20 MappedObject owns GetStatus/Synchronize directly. Returning the
        # mapped object through the same adapter keeps all classification and
        # sync code version-neutral.
        if callable(getattr(mapping, "GetStatus", None)) and callable(getattr(mapping, "Synchronize", None)):
            return True, mapping, "MappedObject"
        ok, types, error = self._load_vci_types()
        if not ok:
            return False, None, error
        status_type = types.get("IndividualObjectSynchronizationStatus")
        if status_type is None:
            return False, None, "IndividualObjectSynchronizationStatus is unavailable and the object is not a V20 MappedObject"
        try:
            get_service = getattr(mapping, "GetService")
            try:
                service = get_service[status_type]()
            except Exception:
                service = get_service(status_type)
            if service is None:
                return False, None, "mapping.GetService<IndividualObjectSynchronizationStatus>() returned null"
            return True, service, ""
        except Exception as exc:
            return False, None, str(exc)

    def _compare_status_payload(self, status_service: Any) -> Dict[str, Any]:
        try:
            compare = status_service.GetStatus()
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        state = getattr(compare, "CompareState", None)
        details = getattr(compare, "IndividualObjectCompareDetails", None)
        return {
            "ok": True,
            "compare_state": str(state),
            "compare_details": str(details),
        }

    def _refresh_compare_status(self, sync_object: Any) -> Dict[str, Any]:
        """Refresh and read a mapped object's state without synchronizing it."""
        update = getattr(sync_object, "UpdateStatus", None)
        if callable(update):
            try:
                update()
            except Exception as exc:
                payload = self._compare_status_payload(sync_object)
                payload["status_update_warning"] = str(exc)
                return payload
        return self._compare_status_payload(sync_object)

    def _compare_detail_flags(self, status_payload: Dict[str, Any]) -> tuple[bool, bool]:
        details = str(status_payload.get("compare_details") or "")
        return "ProjectObjectChanged" in details, "WorkspaceFileChanged" in details

    def _classify_pull_status(self, status_payload: Dict[str, Any], *, force: bool = False) -> Dict[str, Any]:
        """Classify a ProjectToWorkspace operation using Siemens VCI states."""
        state = str(status_payload.get("compare_state") or "")
        project_changed, workspace_changed = self._compare_detail_flags(status_payload)
        if not status_payload.get("ok", False):
            return {"ok": False, "classification": "compare_failed", "would_pull": False, "reason": status_payload.get("error") or "VCI compare failed."}
        if self._compare_is_equal(status_payload):
            return {"ok": True, "classification": "equal", "would_pull": bool(force), "reason": "force=true" if force else "project_and_workspace_are_equal"}
        if "WorkspaceFileMissing" in state:
            return {"ok": True, "classification": "missing_local_file", "would_pull": True, "reason": "workspace_file_missing"}
        if "Unknown" in state:
            return {"ok": bool(force), "classification": "unknown", "would_pull": bool(force), "reason": "force=true" if force else "VCI status is unknown"}
        if project_changed and workspace_changed:
            return {"ok": bool(force), "classification": "conflict", "would_pull": bool(force), "reason": "force=true" if force else "project object and workspace file both changed"}
        if workspace_changed:
            return {"ok": bool(force), "classification": "workspace_changed", "would_pull": bool(force), "reason": "force=true" if force else "workspace file changed; refusing to overwrite local work"}
        if project_changed:
            return {"ok": True, "classification": "project_changed", "would_pull": True, "reason": "project_object_changed"}
        # An unequal state without details is treated conservatively. Some TIA
        # versions omit detail flags after a workspace file is deleted; allow a
        # forced recovery only instead of guessing the winning side.
        return {"ok": bool(force), "classification": "unequal_unspecified", "would_pull": bool(force), "reason": "force=true" if force else "unequal VCI state has no change-side details"}

    def _is_safe_to_sync(self, status_payload: Dict[str, Any], direction: str, force: bool = False) -> tuple[bool, str]:
        if force:
            return True, "force=true"
        state = str(status_payload.get("compare_state") or "")
        details = str(status_payload.get("compare_details") or "")
        if not status_payload.get("ok", False):
            return False, status_payload.get("error") or "无法获取 VCI 同步状态"
        if direction == "pull":
            if "WorkspaceFileChanged" in details:
                return False, "本地工作区文件已修改，拒绝 ProjectToWorkspace 覆盖导出"
            return True, "safe_for_project_to_workspace"
        if "ProjectObjectChanged" in details:
            return False, "博图项目对象也已修改，拒绝 WorkspaceToProject 导入以避免冲突"
        if "WorkspaceFileMissing" in state:
            return False, "工作区文件缺失，无法导入"
        if "Unknown" in state:
            return False, "VCI 状态未知，拒绝自动导入"
        return True, "safe_for_workspace_to_project"

    def _sync_workspace_mapping(self, mapping: Any, local_path: Path, direction: str, force: bool = False, *, current_check=None) -> tuple[bool, Any, str]:
        ok, types, error = self._load_vci_types()
        if not ok:
            return False, error, "load_vci_types"
        service_ok, status_service, service_error = self._get_individual_status_service(mapping)
        if not service_ok:
            return False, service_error, "GetService<IndividualObjectSynchronizationStatus>"
        # Only a fresh check made on this exact V20 handle, in the same
        # synchronous loop iteration. Never reuse a dry-run or a previous item.
        if (direction == "push" and not force and status_service is mapping
                and current_check is not None and current_check[0] is mapping
                and current_check[1].get("ok") and not current_check[1].get("status_update_warning")):
            before_status = current_check[1]["compare"]
        else:
            before_status = self._refresh_compare_status(status_service)
        if direction == "pull":
            pull_plan = self._classify_pull_status(before_status, force=force)
            if pull_plan.get("classification") == "equal" and not force:
                return True, {
                    "up_to_date": True,
                    "skipped": True,
                    "classification": "equal",
                    "before_status": before_status,
                    "local_path": str(local_path),
                }, "compare_equal_skip"
            if not pull_plan.get("ok") or not pull_plan.get("would_pull"):
                return False, {"reason": pull_plan.get("reason"), "classification": pull_plan.get("classification"), "before_status": before_status}, "status_guard"
        allowed, reason = self._is_safe_to_sync(before_status, direction=direction, force=force)
        if not allowed:
            return False, {"reason": reason, "before_status": before_status}, "status_guard"
        mode = types["SynchronizationMode"].ProjectToWorkspace if direction == "pull" else types["SynchronizationMode"].WorkspaceToProject
        try:
            t0 = time.monotonic()
            result = status_service.Synchronize(mode)
            t1 = time.monotonic()
            after_status = self._refresh_compare_status(status_service)
            t2 = time.monotonic()
            api_name = "MappedObject.Synchronize" if service_error == "MappedObject" else "IndividualObjectSynchronizationStatus.Synchronize"
            return True, {"result": result, "before_status": before_status, "after_status": after_status,
                          "synchronize_ms": round((t1-t0)*1000), "readback_ms": round((t2-t1)*1000),
                          "local_path": str(local_path)}, f"{api_name}({direction})"
        except Exception as exc:
            api_name = "MappedObject.Synchronize" if service_error == "MappedObject" else "IndividualObjectSynchronizationStatus.Synchronize"
            return False, {"error": str(exc), "before_status": before_status}, f"{api_name}({direction})"

    def _sanitize_json_value(self, value: Any) -> Any:
        if isinstance(value, str):
            return "".join(ch for ch in value if not 0xD800 <= ord(ch) <= 0xDFFF)
        if isinstance(value, dict):
            return {self._sanitize_json_value(key): self._sanitize_json_value(item) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [self._sanitize_json_value(item) for item in value]
        if value is None or isinstance(value, (bool, int, float)):
            return value
        try:
            return self._sanitize_json_value(str(value))
        except Exception:
            return "<unserializable>"

    def _write_json(self, path: Path, payload: Dict[str, Any]) -> str:
        path.parent.mkdir(parents=True, exist_ok=True)
        safe_payload = self._sanitize_json_value(payload)
        path.write_text(
            json.dumps(safe_payload, ensure_ascii=False, indent=2, default=str),
            encoding="utf-8",
        )
        return str(path)

    def _save_project(self) -> Dict[str, Any]:
        started = time.monotonic()
        try:
            self._project().Save()
            return {
                "ok": True,
                "saved_at": datetime.now().isoformat(timespec="seconds"),
                "duration_seconds": round(time.monotonic() - started, 3),
            }
        except Exception as exc:
            return {
                "ok": False,
                "error": str(exc),
                "duration_seconds": round(time.monotonic() - started, 3),
            }

    def _mapping_local_file(self, local_path: Path, relative_path: str) -> Path:
        normalized_relative = self._mapping_path_relative_to_root(local_path, relative_path)
        normalized = normalized_relative.replace("\\", "/").lstrip("/")
        parts = [part for part in normalized.split("/") if part not in {"", "."}]
        if any(part == ".." for part in parts):
            raise ValueError(f"VCI mapping path must not contain '..': {relative_path}")
        return local_path.joinpath(*parts)

    def _mapping_path_relative_to_root(self, local_path: Path, mapping_path: str) -> str:
        """Normalize VCI paths that some TIA builds expose as rooted paths.

        V20 may return DirectoryPath as ``\\D:\\...\\workspace\\PLC`` even
        though the API documents it as workspace-relative.  Joining that raw
        value to RootPath duplicates the workspace prefix.  Strip the exact
        configured root, reject other absolute paths, and return the canonical
        leading-backslash VCI path used by filters and reports.
        """
        raw = str(mapping_path or "").strip().replace("/", "\\")
        candidate = raw.lstrip("\\")
        root = str(Path(local_path).resolve()).strip().replace("/", "\\").rstrip("\\")
        candidate_cf = candidate.casefold()
        root_cf = root.casefold()
        if candidate_cf == root_cf:
            candidate = ""
        elif candidate_cf.startswith(root_cf + "\\"):
            candidate = candidate[len(root) + 1 :]
        elif re.match(r"^[A-Za-z]:\\", candidate):
            raise ValueError(
                f"VCI mapping path is outside workspace root: {mapping_path} (root: {local_path})"
            )
        return self._normalize_relative_workspace_path(candidate)

    def _build_rel_filter(self, local_path: Path, relative_paths: Optional[List[str]]) -> Optional[set[str]]:
        if not relative_paths:
            return None
        keys: set[str] = set()
        for path in relative_paths:
            try:
                keys.add(self._mapping_path_relative_to_root(local_path, str(path)).casefold())
            except Exception:
                keys.add(self._normalize_relative_workspace_path(str(path)).casefold())
        return _SelectedPaths(keys)

    def _mapping_in_rel_filter(self, local_path: Path, mapping: Any, rel_filter: Optional[set[str]]) -> bool:
        if not rel_filter:
            return True
        from src.tia_vci_connect_blocks import vci_paths_equivalent

        try:
            rel = self._mapping_path_relative_to_root(local_path, self._relative_workspace_path(mapping))
        except Exception:
            return False
        if rel.casefold() in rel_filter:
            return True
        candidates = rel_filter
        if isinstance(rel_filter, _SelectedPaths):
            from src.tia_vci_connect_blocks import _path_tail_key
            candidates = rel_filter.by_tail.get(_path_tail_key(rel), ())
        return any(vci_paths_equivalent(rel, req, local_path) for req in candidates)

    def _finish_push(self, compile_after):
        """Legacy single/batch push: run the compiler without its implicit save."""
        result = None
        if compile_after:
            try:
                result = self.manager.compile_plc(save_project=False)
            except Exception as exc:
                result = {"status": "failed", "error": str(exc), "messages": []}
            if not isinstance(result, dict) or not compile_result_ok(result):
                return "pushed_compile_failed", result, {"ok": False, "skipped": True}
        saved = self._save_project()
        return ("pushed" if saved.get("ok") else "pushed_save_failed"), result, saved

    def _compare_is_equal(self, status_payload: Dict[str, Any]) -> bool:
        state = str(status_payload.get("compare_state") or "")
        return bool(re.search(r"(^|[.\s,;])Equal($|[\s,;])", state, flags=re.IGNORECASE))

    def _mapping_preflight(self, mapping: Any, local_path: Path) -> Dict[str, Any]:
        relative_path = self._mapping_path_relative_to_root(
            local_path, self._relative_workspace_path(mapping)
        )
        result: Dict[str, Any] = {
            "path": relative_path,
            "mapping_name": self._object_name(mapping),
        }
        try:
            local_file = self._mapping_local_file(local_path, relative_path)
            result["local_file"] = str(local_file)
            result["local_file_exists"] = local_file.is_file()
            result["local_file_size"] = local_file.stat().st_size if local_file.is_file() else 0
        except Exception as exc:
            result.update({"ok": False, "classification": "invalid_path", "error": str(exc)})
            return result

        if not result["local_file_exists"]:
            result.update({
                "ok": False,
                "classification": "missing_local_file",
                "error": "The mapped VCI workspace file does not exist.",
            })
            return result
        if not result["local_file_size"]:
            result.update({
                "ok": False,
                "classification": "empty_local_file",
                "error": "The mapped VCI workspace file is empty.",
            })
            return result

        if local_file.suffix.casefold() == ".xml":
            try:
                ET.parse(local_file)
                result["local_xml_valid"] = True
            except Exception as exc:
                result.update({
                    "ok": False,
                    "classification": "invalid_xml",
                    "local_xml_valid": False,
                    "error": str(exc),
                })
                return result

        if local_file.suffix.casefold() == ".scl":
            try:
                from .scl_encoding_guard import assert_scl_file_push_ready

                assert_scl_file_push_ready(local_file)
                result["local_scl_encoding_ok"] = True
            except Exception as exc:
                result.update({
                    "ok": False,
                    "classification": "invalid_scl_encoding",
                    "local_scl_encoding_ok": False,
                    "error": str(exc),
                    "would_push": False,
                })
                return result

        service_ok, status_service, service_error = self._get_individual_status_service(mapping)
        if not service_ok:
            result.update({
                "ok": False,
                "classification": "status_unavailable",
                "error": service_error,
            })
            return result
        # V20 MappedObject exposes GetStatus directly. Only a failed optional
        # refresh invalidates this iteration's check for immediate reuse.
        compare = self._refresh_compare_status(status_service)
        if "status_update_warning" in compare:
            result["status_update_warning"] = compare.pop("status_update_warning")
        result["compare"] = compare
        if not compare.get("ok"):
            result.update({
                "ok": False,
                "classification": "compare_failed",
                "error": compare.get("error") or "VCI compare failed.",
            })
            return result
        if self._compare_is_equal(compare):
            result.update({"ok": True, "classification": "equal", "would_push": False})
            return result

        allowed, reason = self._is_safe_to_sync(compare, direction="push", force=False)
        result["guard_reason"] = reason
        if not allowed:
            result.update({
                "ok": False,
                "classification": "conflict",
                "error": reason,
                "would_push": False,
            })
            return result
        result.update({"ok": True, "classification": "changed", "would_push": True})
        return result

    def _pull_preflight(self, sync_object: Any, local_path: Path, *, force: bool = False) -> Dict[str, Any]:
        relative_path = self._mapping_path_relative_to_root(
            local_path, self._relative_workspace_path(sync_object)
        )
        result: Dict[str, Any] = {
            "path": relative_path,
            "object_name": self._sync_object_name(sync_object),
            "mapping_name": self._object_name(sync_object),
        }
        try:
            local_file = self._mapping_local_file(local_path, relative_path)
            result["local_file"] = str(local_file)
            result["local_file_exists"] = local_file.is_file()
            result["local_file_size"] = local_file.stat().st_size if local_file.is_file() else 0
        except Exception as exc:
            result.update({"ok": False, "classification": "invalid_path", "would_pull": False, "error": str(exc)})
            return result

        service_ok, status_service, service_kind = self._get_individual_status_service(sync_object)
        result["status_api"] = service_kind
        if not service_ok:
            result.update({"ok": False, "classification": "status_unavailable", "would_pull": False, "error": service_kind})
            return result
        compare = self._refresh_compare_status(status_service)
        result["compare"] = compare
        result.update(self._classify_pull_status(compare, force=force))
        if not result.get("ok") and not result.get("error"):
            result["error"] = result.get("reason")
        return result

    def compare_workspace(
        self,
        workspace_name: Optional[str] = None,
        local_path: Optional[str] = None,
        *,
        relative_paths: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """Compare every selected VCI object without modifying TIA or local files."""
        return self.pull_workspace_changed(
            workspace_name=workspace_name,
            local_path=local_path,
            dry_run=True,
            force=False,
            relative_paths=relative_paths,
        )

    def _write_manifest(self, local_path: Path, payload: Dict[str, Any]) -> str:
        manifest = {
            "schema_version": 2,
            "mode": "offline_debug_vci_workspace",
            "offline_debug": True,
            "vci_workspace_contract": self.DEFAULT_WORKSPACE_NAME,
            "project_name": self._project_name(),
            "plc_name": str(getattr(self.manager, "plc_display_name", "") or getattr(getattr(self.manager, "plc_software", None), "Name", "") or ""),
            "tia_version": str(getattr(self.manager, "connected_version", "") or ""),
            "updated_at": datetime.now().isoformat(timespec="seconds"),
            **payload,
        }
        path = local_path / "manifest.json"
        return self._write_json(path, manifest)

    def _write_report(self, local_path: Path, name: str, payload: Dict[str, Any]) -> str:
        report_path = local_path / "reports" / name
        return self._write_json(report_path, payload)

    # ---------------------------------------------------------------------
    # Public structured API
    # ---------------------------------------------------------------------
    def status(self, workspace_name: Optional[str] = None, mapping_name: Optional[str] = None, local_path: Optional[str] = None) -> Dict[str, Any]:
        workspace_name = str(workspace_name or self.DEFAULT_WORKSPACE_NAME).strip()
        mapping_name = str(mapping_name or self.DEFAULT_MAPPING_NAME).strip()
        resolved_path = self._resolve_local_path(local_path)
        local_files = []
        if resolved_path.exists():
            for path in resolved_path.rglob("*"):
                if path.is_file() and "backups" not in path.parts:
                    local_files.append(str(path.relative_to(resolved_path)))
                    if len(local_files) >= 200:
                        break

        discovery = self._discover_vci_api()
        roots = self._vci_root_candidates()
        workspaces: List[Dict[str, Any]] = []
        selected_workspace = None
        selected_root = None
        for root in roots:
            collection = self._workspace_collection(root.get("object"))
            workspace = self._find_named(collection, workspace_name)
            if workspace is not None and selected_workspace is None:
                selected_workspace = workspace
                selected_root = root
            for item in self._iter_collection(collection):
                mappings = []
                mapping_collection = self._workspace_sync_collection(item)
                for mapping in self._iter_collection(mapping_collection):
                    mappings.append(VciMappingInfo(name=self._relative_workspace_path(mapping) or self._object_name(mapping), source=root.get("source", ""), member_count=len(self._iter_public_members(mapping)), members=self._iter_public_members(mapping)[:40]).__dict__ | {
                        "relative_workspace_path": self._relative_workspace_path(mapping),
                        "linked_project_object": self._sync_object_name(mapping),
                    })
                workspaces.append(VciWorkspaceInfo(name=self._object_name(item), source=root.get("source", ""), member_count=len(self._iter_public_members(item)), members=self._iter_public_members(item)[:60]).__dict__ | {
                    "tia_workspace_name": self._object_name(item),
                    "tia_root_path": self._workspace_root_path(item),
                    "mappings": mappings,
                    "mapping_count": len(mappings),
                    "config_member_snapshot": self._workspace_config_member_snapshot(item),
                })

        backend_mode = self._backend_mode(discovery, roots)
        local_layout = self._ensure_local_layout(resolved_path)
        return {
            "status": "ok",
            "project_name": self._project_name(),
            "requested_tia_workspace_name": workspace_name,
            "requested_mapping_name": mapping_name,
            "requested_local_root_path": str(resolved_path),
            "local_root_exists": resolved_path.exists(),
            "local_file_preview": local_files,
            "local_root_empty": resolved_path.exists() and not any(resolved_path.iterdir()) if resolved_path.exists() else True,
            "vci_available": bool(discovery.get("has_real_entry")),
            "backend_mode": backend_mode,
            "can_debug_locally": bool(discovery.get("has_real_entry")),
            "can_sync_back_via_vci": bool(discovery.get("has_real_entry")) and selected_workspace is not None,
            "vci_workflow": {
                "tia_workspace_name": workspace_name,
                "mapping_relative_path_or_name": mapping_name,
                "local_root_path": str(resolved_path),
                "pull_direction": "TIA Portal project object -> VCI workspace RootPath file",
                "push_direction": "VCI workspace RootPath file -> TIA Portal project object",
            },
            "vci_roots": [{"source": r.get("source"), "members": r.get("members")} for r in roots],
            "diagnostics": self._project_diagnostics(),
            "tia_workspace_found": selected_workspace is not None,
            "tia_workspace_source": selected_root.get("source") if selected_root else "",
            "tia_vci_workspaces": workspaces,
            "tia_vci_workspace_count": len(workspaces),
            "workspaces": workspaces,
            "local_layout": local_layout,
            "warnings": [] if discovery.get("has_real_entry") else ["未在当前 TIA Openness 项目对象上发现可识别的博图 VCI 入口；当前只能做本地布局与状态检查，不能伪造 VCI 工作区。"],
            "vci_discovery": discovery,
        }

    def _project_diagnostics(self) -> Dict[str, Any]:
        project = self._project()
        member_names = self._iter_public_members(project)
        interesting_terms = ("vci", "version", "workspace", "mapping", "interface", "project")
        interesting_members = [name for name in member_names if any(term in name.lower() for term in interesting_terms)]
        return {
            "project_type": str(type(project)),
            "project_member_count": len(member_names),
            "project_interesting_members": interesting_members[:160],
            "plc_software_type": str(type(getattr(self.manager, "plc_software", None))),
            "connected_version": str(getattr(self.manager, "connected_version", "") or ""),
            "vci_discovery": self._discover_vci_api(),
        }

    def list_workspaces(self) -> Dict[str, Any]:
        discovery = self._discover_vci_api()
        roots = self._vci_root_candidates()
        result: List[Dict[str, Any]] = []
        for root in roots:
            collection = self._workspace_collection(root.get("object"))
            for workspace in self._iter_collection(collection):
                result.append(
                    VciWorkspaceInfo(
                        name=self._object_name(workspace),
                        source=root.get("source", ""),
                        member_count=len(self._iter_public_members(workspace)),
                        members=self._iter_public_members(workspace)[:80],
                    ).__dict__
                )
        return {
            "status": "ok" if discovery.get("has_real_entry") else "unsupported",
            "vci_available": bool(discovery.get("has_real_entry")),
            "backend_mode": self._backend_mode(discovery, roots),
            "project_name": self._project_name(),
            "tia_vci_workspaces": result,
            "tia_vci_workspace_count": len(result),
            "workspaces": result,
            "count": len(result),
            "warnings": [] if discovery.get("has_real_entry") else ["未发现可用 VCI 根对象，无法枚举博图内 VCI 工作区。"],
            "vci_discovery": discovery,
        }

    def list_mappings(self, workspace_name: Optional[str] = None) -> Dict[str, Any]:
        workspace_name = str(workspace_name or self.DEFAULT_WORKSPACE_NAME).strip()
        discovery = self._discover_vci_api()
        roots = self._vci_root_candidates()
        result: List[Dict[str, Any]] = []
        selected_workspace = None
        selected_root = None
        for root in roots:
            collection = self._workspace_collection(root.get("object"))
            workspace = self._find_named(collection, workspace_name)
            if workspace is None:
                continue
            selected_workspace = workspace
            selected_root = root
            mapping_collection = self._workspace_sync_collection(workspace)
            for mapping in self._iter_collection(mapping_collection):
                result.append(
                    VciMappingInfo(
                        name=self._object_name(mapping),
                        source=root.get("source", ""),
                        member_count=len(self._iter_public_members(mapping)),
                        members=self._iter_public_members(mapping)[:80],
                    ).__dict__
                )
        return {
            "status": "ok" if selected_workspace is not None else "not_found",
            "vci_available": bool(discovery.get("has_real_entry")),
            "backend_mode": self._backend_mode(discovery, roots),
            "project_name": self._project_name(),
            "workspace_name": workspace_name,
            "workspace_found": selected_workspace is not None,
            "workspace_source": selected_root.get("source") if selected_root else "",
            "mappings": result,
            "count": len(result),
            "warnings": [] if selected_workspace is not None else [f"未找到工作区 {workspace_name!r}，无法枚举 mapping。"],
            "vci_discovery": discovery,
        }

    def create_workspace(self, workspace_name: Optional[str] = None, local_path: Optional[str] = None) -> Dict[str, Any]:
        workspace_name = str(workspace_name or self.DEFAULT_WORKSPACE_NAME).strip()
        resolved_path = self._resolve_local_path(local_path)
        self._ensure_local_layout(resolved_path)
        discovery = self._discover_vci_api()
        roots = self._vci_root_candidates()
        if not discovery.get("has_real_entry"):
            return {"status": "unsupported", "vci_available": False, "workspace_name": workspace_name, "local_path": str(resolved_path), "error": "未发现真实 VCI 接口"}

        created = False
        attempts: List[Dict[str, Any]] = []
        selected_root = None
        workspace_obj = None
        for root in roots:
            collection = self._workspace_collection(root.get("object"))
            workspace_obj = self._find_named(collection, workspace_name)
            if workspace_obj is not None:
                selected_root = root
                break
            directory_info = self._directory_info(resolved_path)
            create_attempts = [
                ("Create(name, rootPath)", (workspace_name, directory_info)),
                ("Create(name)", (workspace_name,)),
            ]
            for label, args in create_attempts:
                ok, value, method = self._create_named(collection, ["Create"], *args)
                attempts.append({"operation": "create_workspace", "signature": label, "method": method, "ok": ok, "error": str(value) if not ok and value is not None else ""})
                if ok:
                    created = True
                    workspace_obj = value
                    selected_root = root
                    break
            if workspace_obj is not None:
                break
        updated_root = []
        if workspace_obj is not None:
            updated_root = self._set_workspace_root_path(workspace_obj, resolved_path)
        manifest_path = self._write_manifest(resolved_path, {
            "workspace_name": workspace_name,
            "mapping_name": self.DEFAULT_MAPPING_NAME,
            "local_path": str(resolved_path),
            "tia_workspace_found": workspace_obj is not None,
            "tia_workspace_created": created,
            "tia_workspace_root_path": self._workspace_root_path(workspace_obj) if workspace_obj is not None else "",
            "last_pull_at": None,
            "last_push_at": None,
            "vci_available": True,
        })
        return {
            "status": "ok" if workspace_obj is not None else "failed",
            "vci_available": True,
            "backend_mode": self._backend_mode(discovery, roots),
            "project_name": self._project_name(),
            "workspace_name": workspace_name,
            "local_path": str(resolved_path),
            "manifest_path": manifest_path,
            "workspace_found": workspace_obj is not None,
            "created_workspace": created,
            "updated_root_properties": updated_root,
            "tia_workspace_root_path": self._workspace_root_path(workspace_obj) if workspace_obj is not None else "",
            "selected_root": selected_root.get("source") if selected_root else "",
            "attempts": attempts,
        }

    def create_mapping(self, workspace_name: Optional[str] = None, mapping_name: Optional[str] = None, local_path: Optional[str] = None, update_existing_mapping: bool = False, target_object_name: Optional[str] = None, relative_workspace_path: Optional[str] = None) -> Dict[str, Any]:
        workspace_name = str(workspace_name or self.DEFAULT_WORKSPACE_NAME).strip()
        mapping_name = str(mapping_name or self.DEFAULT_MAPPING_NAME).strip()
        resolved_path = self._resolve_local_path(local_path)
        self._ensure_local_layout(resolved_path)
        discovery = self._discover_vci_api()
        if not discovery.get("has_real_entry"):
            return {"status": "unsupported", "vci_available": False, "workspace_name": workspace_name, "mapping_name": mapping_name, "local_path": str(resolved_path), "error": "未发现真实 VCI 接口"}

        workspace, _legacy_mapping, root = self._selected_workspace_mapping(workspace_name, mapping_name)
        attempts: List[Dict[str, Any]] = []
        created = False
        if workspace is None:
            return {"status": "not_found", "vci_available": True, "workspace_name": workspace_name, "mapping_name": mapping_name, "local_path": str(resolved_path), "error": f"工作区 {workspace_name!r} 不存在"}

        project_object = self._resolve_linked_project_object(target_object_name)
        mapping = self._find_mapping_for_project_object(workspace, project_object)
        rel_path = self._normalize_relative_workspace_path(relative_workspace_path or mapping_name if mapping_name.lower().endswith(".xml") else relative_workspace_path or self._default_relative_path_for_object(project_object))

        if mapping is None:
            mapping_collection = self._workspace_mapping_collection(workspace)
            ok, value, method = self._create_named(mapping_collection, ["Create"], rel_path, project_object)
            attempts.append({"operation": "create_mapping", "signature": "Create(relativeWorkspacePath, linkedProjectObject)", "relative_workspace_path": rel_path, "linked_project_object": self._object_name(project_object), "method": method, "ok": ok, "error": str(value) if not ok and value is not None else ""})
            if ok:
                mapping = value
                created = True

        if mapping is not None and update_existing_mapping:
            try:
                setattr(mapping, "RelativeWorkspacePath", rel_path)
                attempts.append({"operation": "update_mapping_path", "property": "RelativeWorkspacePath", "value": rel_path, "ok": True})
            except Exception as exc:
                attempts.append({"operation": "update_mapping_path", "property": "RelativeWorkspacePath", "value": rel_path, "ok": False, "error": str(exc)})

        manifest_path = self._write_manifest(resolved_path, {
            "workspace_name": workspace_name,
            "mapping_name": mapping_name,
            "local_path": str(resolved_path),
            "tia_workspace_found": True,
            "tia_mapping_found": mapping is not None,
            "tia_mapping_created": created,
            "relative_workspace_path": self._relative_workspace_path(mapping) or rel_path,
            "linked_project_object": self._object_name(project_object),
            "last_pull_at": None,
            "last_push_at": None,
            "vci_available": True,
        })
        return {
            "status": "ok" if mapping is not None else "failed",
            "vci_available": True,
            "backend_mode": self._backend_mode(discovery, self._vci_root_candidates()),
            "project_name": self._project_name(),
            "workspace_name": workspace_name,
            "mapping_name": mapping_name,
            "local_path": str(resolved_path),
            "manifest_path": manifest_path,
            "workspace_found": workspace is not None,
            "mapping_found": mapping is not None,
            "created_mapping": created,
            "relative_workspace_path": self._relative_workspace_path(mapping) or rel_path,
            "linked_project_object": self._object_name(project_object),
            "selected_root": root.get("source") if root else "",
            "attempts": attempts,
        }

    def update_workspace(
        self,
        workspace_name: Optional[str] = None,
        local_path: Optional[str] = None,
        new_workspace_name: Optional[str] = None,
    ) -> Dict[str, Any]:
        workspace_name = str(workspace_name or self.DEFAULT_WORKSPACE_NAME).strip()
        new_name = str(new_workspace_name or "").strip()
        resolved_path = self._resolve_local_path(local_path) if str(local_path or "").strip() else None
        discovery = self._discover_vci_api()
        workspace, _, root = self._selected_workspace_mapping(workspace_name, self.DEFAULT_MAPPING_NAME)
        if workspace is None:
            return {
                "status": "not_found",
                "vci_available": bool(discovery.get("has_real_entry")),
                "workspace_name": workspace_name,
                "error": f"工作区 {workspace_name!r} 不存在",
            }
        if resolved_path is None and not new_name:
            return {
                "status": "failed",
                "vci_available": bool(discovery.get("has_real_entry")),
                "workspace_name": workspace_name,
                "error": "至少指定 local_path 或 new_workspace_name 之一",
            }

        before_root = self._workspace_root_path(workspace)
        before_name = self._object_name(workspace)
        attempts: List[Dict[str, Any]] = []
        updated_properties: List[str] = []

        if resolved_path is not None:
            self._ensure_local_layout(resolved_path)
            if not self._paths_equal(before_root, resolved_path):
                root_updated = self._set_workspace_root_path(workspace, resolved_path)
                attempts.append({
                    "operation": "set_root_path",
                    "from": before_root,
                    "to": str(resolved_path),
                    "ok": bool(root_updated),
                })
                updated_properties.extend(root_updated)
            else:
                attempts.append({
                    "operation": "set_root_path",
                    "from": before_root,
                    "to": str(resolved_path),
                    "ok": True,
                    "skipped": True,
                    "reason": "RootPath 已与 local_path 一致",
                })

        if new_name and new_name.casefold() != before_name.casefold():
            conflict = self._find_workspace_by_name(new_name, exclude=workspace)
            if conflict is not None:
                return {
                    "status": "failed",
                    "vci_available": bool(discovery.get("has_real_entry")),
                    "workspace_name": workspace_name,
                    "new_workspace_name": new_name,
                    "error": f"工作区名称 {new_name!r} 已被其它 VCI 工作区占用",
                    "attempts": attempts,
                }
            name_updated = self._set_workspace_name(workspace, new_name)
            attempts.append({
                "operation": "set_name",
                "from": before_name,
                "to": new_name,
                "ok": bool(name_updated),
                "error": "" if name_updated else "workspace.Name 写入失败",
            })
            if not name_updated:
                return {
                    "status": "failed",
                    "vci_available": bool(discovery.get("has_real_entry")),
                    "workspace_name": workspace_name,
                    "new_workspace_name": new_name,
                    "error": f"无法将工作区 {before_name!r} 重命名为 {new_name!r}",
                    "attempts": attempts,
                }
            updated_properties.extend(name_updated)

        after_name = self._object_name(workspace)
        after_root = self._workspace_root_path(workspace)
        manifest_root = resolved_path or Path(before_root) if before_root else Path.cwd()
        if resolved_path is not None:
            manifest_root = resolved_path
        elif after_root:
            manifest_root = Path(after_root)

        if updated_properties:
            try:
                project = self._project()
                if project is not None:
                    project.Save()
                    attempts.append({"operation": "save_project", "ok": True})
            except Exception as exc:
                attempts.append({"operation": "save_project", "ok": False, "error": str(exc)})

        manifest_path = self._write_manifest(manifest_root, {
            "workspace_name": after_name,
            "mapping_name": self.DEFAULT_MAPPING_NAME,
            "local_path": str(manifest_root),
            "tia_workspace_found": True,
            "tia_workspace_updated": bool(updated_properties),
            "previous_workspace_name": before_name,
            "previous_root_path": before_root,
            "vci_available": bool(discovery.get("has_real_entry")),
        })
        return {
            "status": "ok" if updated_properties else "unchanged",
            "vci_available": bool(discovery.get("has_real_entry")),
            "workspace_name": after_name,
            "previous_workspace_name": before_name,
            "local_path": str(manifest_root),
            "previous_root_path": before_root,
            "tia_root_path": after_root,
            "workspace_found": True,
            "updated_properties": updated_properties,
            "mapping_count": len(list(self._iter_collection(self._workspace_sync_collection(workspace)))),
            "manifest_path": manifest_path,
            "selected_root": root.get("source") if root else "",
            "attempts": attempts,
        }

    def update_mapping(self, workspace_name: Optional[str] = None, mapping_name: Optional[str] = None, local_path: Optional[str] = None) -> Dict[str, Any]:
        workspace_name = str(workspace_name or self.DEFAULT_WORKSPACE_NAME).strip()
        mapping_name = str(mapping_name or self.DEFAULT_MAPPING_NAME).strip()
        resolved_path = self._resolve_local_path(local_path)
        discovery = self._discover_vci_api()
        workspace, mapping, root = self._selected_workspace_mapping(workspace_name, mapping_name)
        if workspace is None or mapping is None:
            return {"status": "not_found", "vci_available": bool(discovery.get("has_real_entry")), "workspace_name": workspace_name, "mapping_name": mapping_name, "error": f"未找到 workspace/mapping: {workspace_name!r}/{mapping_name!r}"}
        updated = self._set_path_property(mapping, resolved_path)
        manifest_path = self._write_manifest(resolved_path, {"workspace_name": workspace_name, "mapping_name": mapping_name, "local_path": str(resolved_path), "tia_mapping_found": True, "tia_mapping_updated": bool(updated), "vci_available": bool(discovery.get("has_real_entry"))})
        return {"status": "ok", "vci_available": bool(discovery.get("has_real_entry")), "workspace_name": workspace_name, "mapping_name": mapping_name, "local_path": str(resolved_path), "mapping_found": True, "updated_properties": updated, "manifest_path": manifest_path, "selected_root": root.get("source") if root else ""}

    def delete_workspace(self, workspace_name: Optional[str] = None) -> Dict[str, Any]:
        workspace_name = str(workspace_name or self.DEFAULT_WORKSPACE_NAME).strip()
        discovery = self._discover_vci_api()
        workspace, _, root = self._selected_workspace_mapping(workspace_name, self.DEFAULT_MAPPING_NAME)
        if workspace is None:
            return {"status": "not_found", "vci_available": bool(discovery.get("has_real_entry")), "workspace_name": workspace_name, "error": f"工作区 {workspace_name!r} 不存在"}
        ok, value, method = self._delete_named(workspace)
        return {"status": "deleted" if ok else "failed", "vci_available": bool(discovery.get("has_real_entry")), "workspace_name": workspace_name, "method": method, "error": "" if ok else str(value), "selected_root": root.get("source") if root else ""}

    def delete_mapping(self, workspace_name: Optional[str] = None, mapping_name: Optional[str] = None) -> Dict[str, Any]:
        workspace_name = str(workspace_name or self.DEFAULT_WORKSPACE_NAME).strip()
        mapping_name = str(mapping_name or self.DEFAULT_MAPPING_NAME).strip()
        discovery = self._discover_vci_api()
        workspace, mapping, root = self._selected_workspace_mapping(workspace_name, mapping_name)
        if workspace is None or mapping is None:
            return {"status": "not_found", "vci_available": bool(discovery.get("has_real_entry")), "workspace_name": workspace_name, "mapping_name": mapping_name, "error": f"未找到 workspace/mapping: {workspace_name!r}/{mapping_name!r}"}
        ok, value, method = self._delete_named(mapping)
        return {"status": "deleted" if ok else "failed", "vci_available": bool(discovery.get("has_real_entry")), "workspace_name": workspace_name, "mapping_name": mapping_name, "method": method, "error": "" if ok else str(value), "selected_root": root.get("source") if root else ""}

    def sync_state(self, workspace_name: Optional[str] = None, mapping_name: Optional[str] = None, local_path: Optional[str] = None) -> Dict[str, Any]:
        status = self.status(workspace_name=workspace_name, mapping_name=mapping_name, local_path=local_path)
        workspace_name = str(workspace_name or self.DEFAULT_WORKSPACE_NAME).strip()
        mapping_name = str(mapping_name or self.DEFAULT_MAPPING_NAME).strip()
        workspace, mapping, root = self._selected_workspace_mapping(workspace_name, mapping_name)
        return {
            "status": "ok" if workspace is not None else "not_found",
            "project_name": self._project_name(),
            "workspace_name": workspace_name,
            "mapping_name": mapping_name,
            "vci_available": bool(status.get("vci_available")),
            "backend_mode": status.get("backend_mode"),
            "workspace_found": workspace is not None,
            "mapping_found": mapping is not None,
            "selected_root": root.get("source") if root else "",
            "status_snapshot": status,
        }

    def ensure_workspace(self, workspace_name: Optional[str] = None, mapping_name: Optional[str] = None, local_path: Optional[str] = None, create_if_missing: bool = True, update_existing_mapping: bool = False, update_existing_workspace: bool = False, new_workspace_name: Optional[str] = None, target_object_name: Optional[str] = None, relative_workspace_path: Optional[str] = None) -> Dict[str, Any]:
        workspace_name = str(workspace_name or self.DEFAULT_WORKSPACE_NAME).strip()
        mapping_name = str(mapping_name or self.DEFAULT_MAPPING_NAME).strip()
        resolved_path = self._resolve_local_path(local_path)
        self._ensure_local_layout(resolved_path)
        discovery = self._discover_vci_api()

        if not discovery.get("has_real_entry"):
            manifest_path = self._write_manifest(resolved_path, {
                "workspace_name": workspace_name,
                "mapping_name": mapping_name,
                "local_path": str(resolved_path),
                "tia_workspace_found": False,
                "tia_mapping_found": False,
                "tia_workspace_created": False,
                "tia_mapping_created": False,
                "last_pull_at": None,
                "last_push_at": None,
                "vci_available": False,
            })
            return {
                "status": "unsupported",
                "project_name": self._project_name(),
                "workspace_name": workspace_name,
                "mapping_name": mapping_name,
                "local_path": str(resolved_path),
                "manifest_path": manifest_path,
                "vci_available": False,
                "backend_mode": "unsupported",
                "workspace_found": False,
                "mapping_found": False,
                "created_workspace": False,
                "created_mapping": False,
                "warnings": ["未发现真实 VCI 接口；已仅创建本地调试布局，不会伪造 TIA Portal 工作区。"],
            }

        root_result = self.list_workspaces()
        workspace = None
        mapping = None
        attempts: List[Dict[str, Any]] = []
        workspace_obj, mapping_obj, selected_root = self._selected_workspace_mapping(workspace_name, mapping_name)
        if workspace_obj is None and create_if_missing:
            create_workspace_result = self.create_workspace(workspace_name, str(resolved_path))
            attempts.append({"operation": "create_workspace", "result": create_workspace_result})
            workspace_obj, mapping_obj, selected_root = self._selected_workspace_mapping(workspace_name, mapping_name)
        elif workspace_obj is not None and update_existing_workspace:
            update_workspace_result = self.update_workspace(
                workspace_name,
                local_path=str(resolved_path) if str(local_path or "").strip() else None,
                new_workspace_name=new_workspace_name,
            )
            attempts.append({"operation": "update_workspace", "result": update_workspace_result})
            effective_name = str(update_workspace_result.get("workspace_name") or workspace_name).strip()
            workspace_obj, mapping_obj, selected_root = self._selected_workspace_mapping(effective_name, mapping_name)
        workspace = workspace_obj
        mapping_skipped = False
        if workspace is not None:
            if str(target_object_name or "").strip():
                project_object = self._resolve_linked_project_object(target_object_name)
                mapping = self._find_mapping_for_project_object(workspace, project_object) or mapping_obj
                if mapping is None and create_if_missing:
                    create_mapping_result = self.create_mapping(workspace_name, mapping_name, str(resolved_path), update_existing_mapping=update_existing_mapping, target_object_name=target_object_name, relative_workspace_path=relative_workspace_path)
                    attempts.append({"operation": "create_mapping", "result": create_mapping_result})
                    workspace_obj, _legacy_mapping, selected_root = self._selected_workspace_mapping(workspace_name, mapping_name)
                    mapping = self._find_mapping_for_project_object(workspace_obj, self._resolve_linked_project_object(target_object_name)) if workspace_obj is not None else None
                elif mapping is not None and update_existing_mapping:
                    attempts.append({"operation": "update_mapping", "result": self.update_mapping(workspace_name, mapping_name, str(resolved_path))})
            else:
                mapping_skipped = True
                attempts.append({
                    "operation": "create_mapping",
                    "skipped": True,
                    "reason": "target_object_name 未指定；仅创建/校验 TIA VCI Workspace，不默认映射整个 PlcSoftware。",
                })

        manifest_path = self._write_manifest(resolved_path, {
            "workspace_name": workspace_name,
            "mapping_name": mapping_name,
            "local_path": str(resolved_path),
            "tia_workspace_found": workspace is not None,
            "tia_mapping_found": mapping is not None,
            "tia_workspace_created": any(item.get("operation") == "create_workspace" for item in attempts),
            "tia_mapping_created": any(item.get("operation") == "create_mapping" and not item.get("skipped") for item in attempts),
            "mapping_skipped": mapping_skipped,
            "last_pull_at": None,
            "last_push_at": None,
            "vci_available": True,
        })
        return {
            "status": "ok" if workspace is not None else "vci_workspace_missing",
            "project_name": self._project_name(),
            "workspace_name": workspace_name,
            "mapping_name": mapping_name,
            "local_path": str(resolved_path),
            "manifest_path": manifest_path,
            "vci_available": True,
            "backend_mode": self._backend_mode(discovery, self._vci_root_candidates()),
            "workspace_found": workspace is not None,
            "mapping_found": mapping is not None,
            "created_workspace": any(item.get("operation") == "create_workspace" for item in attempts),
            "created_mapping": any(item.get("operation") == "create_mapping" and not item.get("skipped") for item in attempts),
            "mapping_skipped": mapping_skipped,
            "target_object_name": str(target_object_name or "").strip(),
            "tia_workspace_found": workspace is not None,
            "tia_mapping_found": mapping is not None,
            "tia_workspace_created": any(item.get("operation") == "create_workspace" for item in attempts),
            "tia_mapping_created": any(item.get("operation") == "create_mapping" and not item.get("skipped") for item in attempts),
            "selected_root": selected_root.get("source") if selected_root else "",
            "attempts": attempts,
            "warnings": [],
            "root_scan": root_result,
        }

    def pull(self, workspace_name: Optional[str] = None, mapping_name: Optional[str] = None, local_path: Optional[str] = None, force: bool = False, target_object_name: Optional[str] = None, relative_workspace_path: Optional[str] = None) -> Dict[str, Any]:
        workspace_name = str(workspace_name or self.DEFAULT_WORKSPACE_NAME).strip()
        mapping_name = str(mapping_name or self.DEFAULT_MAPPING_NAME).strip()
        resolved_path = self._resolve_local_path(local_path)
        ensure = self.ensure_workspace(
            workspace_name,
            mapping_name,
            str(resolved_path),
            create_if_missing=True,
            target_object_name=target_object_name,
            relative_workspace_path=relative_workspace_path,
        )
        before_files = self._local_file_snapshot(resolved_path)
        sync_attempts: List[Dict[str, Any]] = []
        discovery = self._discover_vci_api()
        roots = self._vci_root_candidates()
        if not discovery.get("has_real_entry"):
            report_path = self._write_report(resolved_path, "last_pull_failed.json", {
                "direction": "tia_to_local",
                "status": "failed",
                "changed_files": [],
                "changed_file_count": 0,
                "sync_method": "none",
                "error": "真实 VCI 接口不可用，拒绝回退到本地假同步。",
                "sync_attempts": sync_attempts,
            })
            return {
                "status": "unsupported",
                "project_name": self._project_name(),
                "workspace_name": workspace_name,
                "mapping_name": mapping_name,
                "local_path": str(resolved_path),
                "report_path": str(report_path),
                "ensure": ensure,
                "vci_status": self.status(workspace_name, mapping_name, str(resolved_path)),
                "sync_attempts": sync_attempts,
                "warnings": ["未发现真实 VCI 接口；pull 只能建立本地布局，不能伪造同步。"],
                "vci_discovery": discovery,
            }

        workspace, mapping, _ = self._selected_workspace_mapping(workspace_name, mapping_name)
        if workspace is not None and str(target_object_name or "").strip():
            mapping = self._find_mapping_for_project_object(workspace, self._resolve_linked_project_object(target_object_name)) or mapping
        for target_label, target in (("mapping", mapping),):
            if target is None:
                continue
            ok, value, method = self._sync_workspace_mapping(target, resolved_path, direction="pull", force=force)
            sync_attempts.append({"target": target_label, "method": method, "ok": ok, "detail": value if ok else None, "error": str(value) if not ok and value is not None else ""})
            if ok:
                after_files = self._local_file_snapshot(resolved_path)
                changed = self._changed_files(before_files, after_files)
                up_to_date = bool(isinstance(value, dict) and value.get("up_to_date"))
                manifest_path = self._write_manifest(resolved_path, {
                    "workspace_name": workspace_name,
                    "mapping_name": mapping_name,
                    "local_path": str(resolved_path),
                    "last_pull_at": None if up_to_date else datetime.now().isoformat(timespec="seconds"),
                    "last_push_at": None,
                })
                report_path = self._write_report(resolved_path, "last_pull.json", {
                    "direction": "tia_to_local_inspection",
                    "changed_files": changed[:500],
                    "changed_file_count": len(changed),
                    "sync_method": method,
                    "up_to_date": up_to_date,
                    "force": bool(force),
                })
                return {
                    "status": "up_to_date" if up_to_date else "pulled",
                    "project_name": self._project_name(),
                    "workspace_name": workspace_name,
                    "mapping_name": mapping_name,
                    "local_path": str(resolved_path),
                    "manifest_path": manifest_path,
                    "report_path": str(report_path),
                    "changed_files": changed,
                    "changed_file_count": len(changed),
                    "sync_method": method,
                    "sync_attempts": sync_attempts,
                    "force": bool(force),
                    "up_to_date": up_to_date,
                }

        report_path = self._write_report(resolved_path, "last_pull_failed.json", {
            "direction": "tia_to_local_inspection",
            "status": "failed",
            "changed_files": [],
            "changed_file_count": 0,
            "sync_method": "none",
            "error": "未找到可同步的 VCI Mapping；请指定 target_object_name 并确保该对象支持 WorkspaceMapping。",
            "sync_attempts": sync_attempts,
            "force": bool(force),
        })
        return {
            "status": "failed",
            "project_name": self._project_name(),
            "workspace_name": workspace_name,
            "mapping_name": mapping_name,
            "local_path": str(resolved_path),
            "report_path": str(report_path),
            "ensure": ensure,
            "vci_status": self.status(workspace_name, mapping_name, str(resolved_path)),
            "sync_attempts": sync_attempts,
            "warnings": ["没有成功调用真实博图 VCI 同步；VCI pull 现在只对明确的 WorkspaceMapping 执行，不会对整个 Workspace 做伪同步。"],
            "vci_discovery": discovery,
        }

    def push(self, workspace_name: Optional[str] = None, mapping_name: Optional[str] = None, local_path: Optional[str] = None, dry_run: bool = True, compile: bool = False, target_object_name: Optional[str] = None, relative_workspace_path: Optional[str] = None) -> Dict[str, Any]:
        workspace_name = str(workspace_name or self.DEFAULT_WORKSPACE_NAME).strip()
        mapping_name = str(mapping_name or self.DEFAULT_MAPPING_NAME).strip()
        resolved_path = self._resolve_local_path(local_path)
        ensure = self.ensure_workspace(workspace_name, mapping_name, str(resolved_path), create_if_missing=True, target_object_name=target_object_name, relative_workspace_path=relative_workspace_path)
        before_files = self._local_file_snapshot(resolved_path)
        sync_attempts: List[Dict[str, Any]] = []
        discovery = self._discover_vci_api()
        workspace, mapping, selected_root = self._selected_workspace_mapping(workspace_name, mapping_name)
        if workspace is not None and str(target_object_name or "").strip():
            mapping = self._find_mapping_for_project_object(workspace, self._resolve_linked_project_object(target_object_name)) or mapping
        local_modified_files = sorted(before_files.keys())[:1000]
        report_path = resolved_path / "reports" / ("last_push_dry_run.json" if dry_run else "last_push.json")
        report_path.parent.mkdir(parents=True, exist_ok=True)

        plan = {
            "direction": "local_to_tia",
            "workspace_name": workspace_name,
            "mapping_name": mapping_name,
            "local_path": str(resolved_path),
            "local_file_count": len(before_files),
            "local_file_preview": local_modified_files[:200],
            "vci_available": bool(discovery.get("has_real_entry")),
            "workspace_found": workspace is not None,
            "mapping_found": mapping is not None,
            "target_object_name": str(target_object_name or "").strip(),
            "selected_root": selected_root.get("source") if selected_root else "",
        }
        preflight = self._mapping_preflight(mapping, resolved_path) if mapping is not None else {
            "ok": False,
            "classification": "mapping_not_found",
            "error": "No matching VCI mapping was found.",
        }
        plan["preflight"] = preflight

        if dry_run:
            report = {
                **plan,
                "status": "dry_run",
                "sync_method": "none",
                "would_push": bool(preflight.get("would_push")),
            }
            self._write_json(report_path, report)
            return {
                "status": "dry_run",
                "project_name": self._project_name(),
                "workspace_name": workspace_name,
                "mapping_name": mapping_name,
                "local_path": str(resolved_path),
                "report_path": str(report_path),
                "ensure": ensure,
                "warnings": [] if plan["vci_available"] else ["当前未发现真实 VCI 接口；dry-run 仅生成计划，不会写入博图。"],
                **plan,
            }

        if not plan["vci_available"] or workspace is None or mapping is None:
            report = {**plan, "status": "failed", "error": "真实 VCI 工作区不可用，拒绝回写。"}
            self._write_json(report_path, report)
            return {
                "status": "failed",
                "project_name": self._project_name(),
                "workspace_name": workspace_name,
                "mapping_name": mapping_name,
                "local_path": str(resolved_path),
                "report_path": str(report_path),
                "error": report["error"],
                "ensure": ensure,
                "vci_discovery": discovery,
                **plan,
            }

        if preflight.get("classification") == "equal":
            report = {
                **plan,
                "status": "pushed",
                "up_to_date": True,
                "sync_method": "none",
                "compile_requested": bool(compile),
                "compile_result": None,
                "save_result": None,
                "sync_attempts": [],
            }
            self._write_json(report_path, report)
            return {
                "project_name": self._project_name(),
                "workspace_name": workspace_name,
                "mapping_name": mapping_name,
                "local_path": str(resolved_path),
                "report_path": str(report_path),
                **report,
            }

        if not preflight.get("ok"):
            report = {
                **plan,
                "status": "failed",
                "error": preflight.get("error") or "VCI preflight blocked the push.",
                "sync_attempts": [],
            }
            self._write_json(report_path, report)
            return {
                "project_name": self._project_name(),
                "workspace_name": workspace_name,
                "mapping_name": mapping_name,
                "local_path": str(resolved_path),
                "report_path": str(report_path),
                **report,
            }

        for target_label, target in (("mapping", mapping),):
            if target is None:
                continue
            ok, value, method = self._sync_workspace_mapping(target, resolved_path, direction="push", force=False)
            sync_attempts.append({"target": target_label, "method": method, "ok": ok, "detail": value if ok else None, "error": str(value) if not ok and value is not None else ""})
            if ok:
                push_status, compile_result, save_result = self._finish_push(compile)
                post_compile_save_result = save_result if compile else None
                manifest_path = self._write_manifest(resolved_path, {
                    "workspace_name": workspace_name,
                    "mapping_name": mapping_name,
                    "local_path": str(resolved_path),
                    "last_push_at": datetime.now().isoformat(timespec="seconds"),
                })
                report = {
                    **plan,
                    "status": push_status,
                    "sync_method": method,
                    "compile_requested": bool(compile),
                    "compile_result": compile_result,
                    "save_result": save_result,
                    "post_compile_save_result": post_compile_save_result,
                    "sync_attempts": sync_attempts,
                }
                self._write_json(report_path, report)
                return {
                    "status": push_status,
                    "project_name": self._project_name(),
                    "workspace_name": workspace_name,
                    "mapping_name": mapping_name,
                    "local_path": str(resolved_path),
                    "manifest_path": manifest_path,
                    "report_path": str(report_path),
                    "sync_attempts": sync_attempts,
                    "sync_method": method,
                    "compile_result": compile_result,
                    "save_result": save_result,
                    "post_compile_save_result": post_compile_save_result,
                    **plan,
                }

        report = {**plan, "status": "failed", "sync_attempts": sync_attempts, "error": "No VCI sync-back method succeeded."}
        self._write_json(report_path, report)
        return {
            "status": "failed",
            "project_name": self._project_name(),
            "workspace_name": workspace_name,
            "mapping_name": mapping_name,
            "local_path": str(resolved_path),
            "report_path": str(report_path),
            "sync_attempts": sync_attempts,
            "error": report["error"],
            **plan,
        }

    def _existing_scope(self, workspace_name, local, paths):
        """A targeted operation needs one bound workspace, not a second inventory.

        Never cache a status, mapping handle, or permission between calls. The
        caller stays on the serialized TIA lane and runs the real preflight.
        """
        if not paths or not local.is_dir():
            return None
        for root in self._vci_root_candidates():
            ws = self._find_named(self._workspace_collection(root.get("object")), workspace_name)
            if ws is None:
                continue
            actual = self._workspace_root_path(ws)
            if not actual or Path(actual).resolve() != local:
                raise ValueError("VCI workspace RootPath is missing or differs from local_path")
            source = str(root.get("source") or "")
            summary = dict(status="ok", workspace_name=workspace_name, project_name=self._project_name(),
                           mapping_name=self.DEFAULT_MAPPING_NAME, local_path=str(local), workspace_found=True,
                           selected_root=source, created_workspace=False, created_mapping=False,
                           tia_workspace_found=True, tia_workspace_created=False, tia_mapping_created=False,
                           mapping_skipped=True, mapping_found=False, tia_mapping_found=False,
                           backend_mode="real_vci", vci_available=True, attempts=[], warnings=[],
                           target_object_name="", manifest_path=str(local / "manifest.json"),
                           root_scan=None, mode="bound_paths")
            return root, ws, summary
        return None

    def _select_live(self, collection, local, paths, rel_filter):
        """Use indexed block paths only as hints. Require exact live identity and path.
        Legacy adapters and aliases fall back as a whole before any synchronization.
        """
        from src.mcp_session_guard import is_disposed

        if paths and len(rel_filter or ()) == len(paths):
            try:
                names = [Path(p).stem for p in paths]
                if (all(Path(p).suffix.lower() == ".scl" for p in paths)
                        and len({n.casefold() for n in names}) == len(names)
                        and callable(getattr(collection, "Find", None))):
                    count = int(collection.Count)
                    blocks = self.manager._project_service._blocks_at(names)
                    selected = []
                    for path, name in zip(paths, names):
                        block = blocks[name]
                        mapping = collection.Find(block)
                        if mapping is None or str(block.Name) != name:
                            break
                        linked = self._get_first_attr(mapping, ["EngineeringObject", "LinkedProjectObject"])
                        if linked is None:
                            break
                        # Some Openness builds return an IEngineeringObject view
                        # without a typed Name property. Still require equality.
                        linked_name = getattr(linked, "Name", None)
                        if linked_name is None and callable(getattr(linked, "GetAttribute", None)):
                            linked_name = linked.GetAttribute("Name")
                        if str(linked_name) != name or (linked != block and not (
                                callable(getattr(linked, "Equals", None)) and linked.Equals(block))):
                            break
                        actual = self._mapping_path_relative_to_root(local, self._relative_workspace_path(mapping))
                        expected = self._mapping_path_relative_to_root(local, path)
                        if not actual or actual.casefold() != expected.casefold():
                            break
                        selected.append(mapping)
                    if len(selected) == len(paths) and count == int(collection.Count) and count >= len(selected):
                        return selected, count - len(selected), "indexed_find"
            except Exception as exc:
                if is_disposed(exc):
                    raise
        mappings = list(self._iter_collection(collection))
        def possible(mapping):
            if not rel_filter:
                return True
            # Cheap V20 rejection only. Never accept a mapping on the leaf alone.
            if not getattr(mapping, "RelativeWorkspacePath", None):
                leaf = str(getattr(mapping, "FileNameWithoutExtension", "") or "").strip().casefold()
                if leaf and leaf not in leaves:
                    return False
            return self._mapping_in_rel_filter(local, mapping, rel_filter)
        leaves = {part for p in (rel_filter or ()) for part in (Path(p).name, Path(p).stem)}
        selected = [m for m in mappings if possible(m)]
        return selected, len(mappings) - len(selected), "enumerated"

    def _scope_snapshot(self, local, paths, dry_run):
        if not dry_run or not paths:
            return self._local_file_snapshot(local)
        snapshot = {}
        for path in paths:
            rel = self._mapping_path_relative_to_root(local, path)
            p = self._mapping_local_file(local, rel)
            if p.is_file():
                snapshot[p.relative_to(local).as_posix()] = p.stat().st_mtime_ns
        return snapshot

    def pull_workspace_changed(
        self,
        workspace_name: Optional[str] = None,
        local_path: Optional[str] = None,
        *,
        dry_run: bool = True,
        force: bool = False,
        relative_paths: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """Compare all selected mappings and pull only safe project-side changes.

        The public Openness API synchronizes one MappedObject at a time. This
        method mirrors the TIA workspace editor's effective behaviour by first
        classifying every mapping and calling Synchronize(ProjectToWorkspace)
        only for project-changed or missing workspace files. Equal objects and
        local/conflicting changes never invoke Synchronize unless force=true.
        """
        workspace_name = str(workspace_name or self.DEFAULT_WORKSPACE_NAME).strip()
        resolved_path = self._resolve_local_path(local_path)
        started_lookup = time.monotonic()
        scope = self._existing_scope(workspace_name, resolved_path, relative_paths)
        if scope and not dry_run and not (resolved_path / ".vci").is_dir():
            self._ensure_vci_export_format_config(resolved_path)
        ensure = scope[2] if scope else self.ensure_workspace(
            workspace_name, self.DEFAULT_MAPPING_NAME, str(resolved_path), create_if_missing=False)
        rel_filter = self._build_rel_filter(resolved_path, relative_paths)

        report_name = "last_pull_changed_dry_run.json" if dry_run else "last_pull_changed.json"
        report_path = resolved_path / "reports" / report_name
        started_at = datetime.now().isoformat(timespec="seconds")
        started = time.monotonic()
        counts = {
            "compared": 0,
            "planned": 0,
            "pulled": 0,
            "skipped_equal": 0,
            "skipped_local_changed": 0,
            "blocked_conflicts": 0,
            "blocked_unknown": 0,
            "blocked_other": 0,
            "failed": 0,
            "skipped_filtered": 0,
        }
        items: List[Dict[str, Any]] = []
        workspace = None
        selected_root = ""
        before_files = self._scope_snapshot(resolved_path, relative_paths, dry_run)
        selection = "missing"
        lookup_ms = None
        for root in ([scope[0]] if scope else self._vci_root_candidates()):
            workspace = scope[1] if scope else self._find_named(self._workspace_collection(root.get("object")), workspace_name)
            if workspace is None:
                continue
            selected_root = str(root.get("source") or "")
            sync_collection = self._workspace_sync_collection(workspace)
            selected, counts["skipped_filtered"], selection = self._select_live(
                sync_collection, resolved_path, relative_paths, rel_filter)
            lookup_ms = round((time.monotonic() - started_lookup) * 1000)

            for index, sync_object in enumerate(selected, start=1):
                item_started = time.monotonic()
                item = self._pull_preflight(sync_object, resolved_path, force=force)
                item.update({"index": index, "total": len(selected)})
                counts["compared"] += 1
                classification = str(item.get("classification") or "")
                would_pull = bool(item.get("would_pull"))

                if classification == "equal" and not force:
                    counts["skipped_equal"] += 1
                    item["status"] = "up_to_date"
                elif classification == "workspace_changed" and not force:
                    counts["skipped_local_changed"] += 1
                    item["status"] = "local_changed"
                elif classification == "conflict" and not force:
                    counts["blocked_conflicts"] += 1
                    item["status"] = "conflict"
                elif classification == "unknown" and not force:
                    counts["blocked_unknown"] += 1
                    item["status"] = "blocked_unknown"
                elif would_pull and item.get("ok"):
                    if dry_run:
                        counts["planned"] += 1
                        item["status"] = "would_pull"
                    else:
                        ok, value, method = self._sync_workspace_mapping(
                            sync_object, resolved_path, direction="pull", force=force,
                        )
                        item["method"] = method
                        item["sync_detail"] = value if ok else None
                        if ok:
                            if isinstance(value, dict) and value.get("skipped"):
                                counts["skipped_equal"] += 1
                                item["status"] = "up_to_date"
                            else:
                                counts["pulled"] += 1
                                item["status"] = "pulled"
                        else:
                            counts["failed"] += 1
                            item["status"] = "failed"
                            item["error"] = str(value)[:1000]
                else:
                    counts["blocked_other"] += 1
                    item["status"] = "blocked"

                item["duration_seconds"] = round(time.monotonic() - item_started, 3)
                items.append(item)
                self._write_json(report_path, {
                    "status": "running_dry_run" if dry_run else "running",
                    "workspace_name": workspace_name,
                    "local_path": str(resolved_path),
                    "started_at": started_at,
                    "current_index": index,
                    "total_selected": len(selected),
                    **counts,
                    "items": items,
                })
            break

        after_files = self._scope_snapshot(resolved_path, relative_paths, dry_run)
        changed_files = self._changed_files(before_files, after_files)
        blocked = (
            counts["skipped_local_changed"]
            + counts["blocked_conflicts"]
            + counts["blocked_unknown"]
            + counts["blocked_other"]
        )
        if workspace is None:
            status = "failed"
        elif dry_run:
            status = "dry_run"
        elif counts["failed"] or blocked:
            status = "partial" if counts["pulled"] else "blocked"
        elif counts["pulled"]:
            status = "pulled"
        else:
            status = "up_to_date"

        result = {
            "status": status,
            "project_name": self._project_name(),
            "workspace_name": workspace_name,
            "local_path": str(resolved_path),
            "workspace_found": workspace is not None,
            "selected_root": selected_root,
            "dry_run": bool(dry_run),
            "force": bool(force),
            "started_at": started_at,
            "duration_seconds": round(time.monotonic() - started, 3),
            "changed_files": changed_files,
            "changed_file_count": len(changed_files),
            "report_path": str(report_path),
            "ensure": ensure,
            "selection": selection, "lookup_ms": lookup_ms,
            **counts,
            "items": items,
        }
        from src.vci_dirty_tracker import DirtyTracker

        # Equal items seed the baseline (so one compare_workspace run creates it);
        # pulled files were just written from the project, so they are in sync too.
        result["baseline"] = self._update_dirty_baseline(
            DirtyTracker(resolved_path), items, None,
            pushed_synced=not dry_run, pushed_status="pulled",
        )
        self._write_json(report_path, result)
        if not dry_run and counts["pulled"] > 0:
            result["manifest_path"] = self._write_manifest(resolved_path, {
                "workspace_name": workspace_name,
                "local_path": str(resolved_path),
                "last_pull_at": datetime.now().isoformat(timespec="seconds"),
                "last_pull_mode": "incremental_changed_only",
            })
            self._write_json(report_path, result)
        return result

    def _planned_mappings(self, collection, local, paths, batch):
        if (tuple(paths)!=batch["paths"] or len(paths)!=len(batch["links"])
                or int(collection.Count)!=batch["count"]):
            raise ValueError("VCI selection changed before synchronization")
        result=[]
        for path,(mapping, block) in zip(paths,batch["links"]):
            if block is None or not collection.Contains(mapping):
                raise ValueError("VCI mapping disappeared")
            linked=self._get_first_attr(mapping, ["EngineeringObject","LinkedProjectObject"])
            if linked is None or (linked!=block and not linked.Equals(block)):
                raise ValueError("VCI mapping target changed")
            actual=self._mapping_path_relative_to_root(local,self._relative_workspace_path(mapping))
            if actual!=self._mapping_path_relative_to_root(local,path):
                raise ValueError("VCI mapping path changed")
            result.append(mapping)
        return result

    def push_workspace_all(
        self,
        workspace_name: Optional[str] = None,
        local_path: Optional[str] = None,
        *,
        dry_run: bool = True,
        force: bool = False,
        compile_after: bool = False,
        relative_paths: Optional[List[str]] = None,
        save_project: bool = True,
        auto_detect: bool = False,
        _in_transaction: bool = False,
        _batch=None,
    ) -> Dict[str, Any]:
        """Preflight and incrementally push all selected VCI mappings.

        save_project=False skips both project saves (and compile) so the push can
        run inside an Openness Transaction, where Save is not allowed (manual 5.2.20).

        auto_detect=True (and no relative_paths) selects only files that changed
        since the local baseline (src/vci_dirty_tracker.py); without a baseline it
        falls back to a full compare, which then seeds the baseline.

        Dry-run performs real local-file validation and VCI comparison without
        calling Synchronize. Non-dry-run skips compare-equal mappings unless
        force=true, saves the project after imports, and writes an incremental
        report on completion. Transaction callers return results directly.
        """
        from src.vci_dirty_tracker import DirtyTracker

        workspace_name = str(workspace_name or self.DEFAULT_WORKSPACE_NAME).strip()
        resolved_path = self._resolve_local_path(local_path)
        tracker = DirtyTracker(resolved_path)
        dirty: Optional[Dict[str, Any]] = None
        if auto_detect and not relative_paths:
            dirty = tracker.diff()
            if dirty.get("baseline"):
                if not dirty["dirty"]:
                    return {
                        "status": "nothing_to_push",
                        "workspace_name": workspace_name,
                        "local_path": str(resolved_path),
                        "dry_run": bool(dry_run),
                        "pushed": 0, "failed": 0, "planned": 0, "skipped_equal": 0,
                        "dirty_detection": dirty,
                        "items": [],
                    }
                relative_paths = list(dirty["dirty"])
            else:
                dirty["fallback"] = "full_compare (seeds the baseline)"
        started_lookup = time.monotonic()
        scope = self._existing_scope(workspace_name, resolved_path, relative_paths)
        if _in_transaction and not scope:
            return dict(status="failed", workspace_found=False, items=[], error="Bound VCI workspace not found")
        ensure = scope[2] if scope else self.ensure_workspace(workspace_name, self.DEFAULT_MAPPING_NAME, str(resolved_path), create_if_missing=False)
        rel_filter = self._build_rel_filter(resolved_path, relative_paths)

        report_name = "last_push_all_dry_run.json" if dry_run else "last_push_all.json"
        report_path = resolved_path / "reports" / report_name
        started_at = datetime.now().isoformat(timespec="seconds")
        started = time.monotonic()
        pushed = failed = skipped_equal = skipped_filtered = planned = 0
        items: List[Dict[str, Any]] = []
        workspace = None
        selection = "missing"
        lookup_ms = None
        for root in ([scope[0]] if scope else self._vci_root_candidates()):
            workspace = scope[1] if scope else self._find_named(self._workspace_collection(root.get("object")), workspace_name)
            if workspace is None:
                continue
            mc = self._workspace_sync_collection(workspace)
            # Always reacquire the workspace at the bound root. During the
            # exclusive step recheck each live link. A changed handle aborts
            # the transaction, never substitutes another mapping.
            if _batch and not dry_run and _in_transaction:
                selected = self._planned_mappings(mc, resolved_path, relative_paths, _batch)
                skipped_filtered = _batch["count"] - len(selected)
                selection = "indexed_find"
                _batch["reused"] = True
            else:
                selected, skipped_filtered, selection = self._select_live(mc, resolved_path, relative_paths, rel_filter)
                if (_batch is not None and dry_run and _in_transaction and selection=="indexed_find"
                        and callable(getattr(mc,"Contains",None))):
                    _batch.update(count=int(mc.Count), paths=tuple(relative_paths), links=[
                        (m, self._get_first_attr(m, ["EngineeringObject","LinkedProjectObject"])) for m in selected])
            lookup_ms = round((time.monotonic() - started_lookup) * 1000)

            for index, mapping in enumerate(selected, start=1):
                if failed and _in_transaction and not dry_run:
                    break
                item_started = time.monotonic()
                try:
                    rel = self._mapping_path_relative_to_root(
                        resolved_path, self._relative_workspace_path(mapping)
                    )
                    if _batch and not dry_run and rel != self._mapping_path_relative_to_root(resolved_path,relative_paths[index-1]):
                        raise ValueError("VCI mapping moved before synchronization")
                    preflight = self._mapping_preflight(mapping, resolved_path)
                except Exception as exc:
                    failed += 1
                    items.append({
                        "index": index,
                        "total": len(selected),
                        "status": "failed",
                        "error": str(exc),
                        "duration_seconds": round(time.monotonic() - item_started, 3),
                    })
                    continue
                item: Dict[str, Any] = {
                    **preflight,
                    "index": index,
                    "total": len(selected),
                }
                if dry_run:
                    if preflight.get("classification") == "equal":
                        skipped_equal += 1
                        item["status"] = "up_to_date"
                    elif preflight.get("ok"):
                        planned += 1
                        item["status"] = "would_push"
                    else:
                        failed += 1
                        item["status"] = "blocked"
                    item["duration_seconds"] = round(time.monotonic() - item_started, 3)
                    items.append(item)
                    continue

                classification = str(preflight.get("classification") or "")
                if classification == "equal" and not force:
                    skipped_equal += 1
                    item["status"] = "up_to_date"
                    item["duration_seconds"] = round(time.monotonic() - item_started, 3)
                    items.append(item)
                    continue

                force_can_bypass = force and classification == "conflict"
                if not preflight.get("ok") and not force_can_bypass:
                    failed += 1
                    item["status"] = "blocked"
                    item["duration_seconds"] = round(time.monotonic() - item_started, 3)
                    items.append(item)
                    continue

                preflight_ms = round((time.monotonic() - item_started)*1000)
                ok, value, method = self._sync_workspace_mapping(
                    mapping, resolved_path, direction="push", force=force,
                    current_check=(mapping, preflight) if _in_transaction and not save_project else None,
                )
                item["preflight_ms"] = preflight_ms
                if ok and isinstance(value, dict):
                    for key in ("synchronize_ms", "readback_ms"):
                        if key in value:
                            item[key] = value[key]
                if ok:
                    pushed += 1
                    item.update({"status": "pushed", "method": method, "sync_detail": value})
                else:
                    failed += 1
                    item.update({"status": "failed", "method": method, "error": str(value)[:1000]})
                item["duration_seconds"] = round(time.monotonic() - item_started, 3)
                items.append(item)
            break

        save_result: Any = None
        compile_result: Any = None
        post_compile_save_result: Any = None
        if workspace is None:
            status = "failed"
        elif dry_run:
            status = "dry_run"
        elif failed > 0:
            status = "partial"
        elif save_project and pushed:
            status, compile_result, save_result = self._finish_push(compile_after)
            post_compile_save_result = save_result if compile_after else None
        else:
            status = "pushed"

        result = {
            "status": status,
            "workspace_name": workspace_name,
            "local_path": str(resolved_path),
            "workspace_found": workspace is not None,
            "pushed": pushed,
            "failed": failed,
            "planned": planned,
            "skipped": skipped_equal + skipped_filtered,
            "skipped_equal": skipped_equal,
            "skipped_filtered": skipped_filtered,
            "force": bool(force),
            "compile_requested": bool(compile_after),
            "started_at": started_at,
            "finished_at": datetime.now().isoformat(timespec="seconds"),
            "duration_seconds": round(time.monotonic() - started, 3),
            "report_path": str(report_path),
            "items": items if _in_transaction else items[:500],
            "ensure": ensure,
            "selection": selection, "lookup_ms": lookup_ms,
            "save_result": save_result,
            "compile_result": compile_result,
            "post_compile_save_result": post_compile_save_result,
        }
        if _in_transaction:
            result.pop("report_path", None)
            return result
        result["baseline"] = self._update_dirty_baseline(
            tracker, items, dirty,
            # Pushed files count as synced only once the project is saved; inside a
            # transaction (save_project=False) the caller records them after commit.
            pushed_synced=bool(not dry_run and save_project and (save_result or {}).get("ok")),
            pushed_status="pushed",
        )
        self._write_json(report_path, result)
        return result

    def _update_dirty_baseline(
        self,
        tracker: Any,
        items: List[Dict[str, Any]],
        dirty: Optional[Dict[str, Any]],
        *,
        pushed_synced: bool,
        pushed_status: str,
    ) -> Dict[str, Any]:
        """Record files proven in sync (Equal, or synced and saved) into the dirty-file baseline."""
        from src.vci_dirty_tracker import normalize_rel, synced_paths

        info: Dict[str, Any] = {}
        if dirty is not None:
            info["dirty_detection"] = {k: v for k, v in dirty.items() if k != "dirty"}
            item_keys = {normalize_rel(str(i.get("path") or "")).casefold() for i in items if i.get("path")}
            unmapped = [p for p in dirty.get("dirty", []) if normalize_rel(p).casefold() not in item_keys]
            if unmapped:
                info["dirty_without_mapping"] = unmapped[:50]
                info["hint"] = "These changed files have no VCI mapping; connect them with superplc_vci_connect_blocks."
        try:
            statuses = {"up_to_date"} | ({pushed_status} if pushed_synced else set())
            info["recorded"] = tracker.record(synced_paths(items, statuses))
        except Exception as exc:  # the baseline is an accelerator; never fail the sync because of it
            info["error"] = str(exc)
        return info

    def connect_blocks(
        self,
        workspace_name: Optional[str] = None,
        local_path: Optional[str] = None,
        *,
        discover_unmapped: bool = False,
        block_names: Optional[List[str]] = None,
        relative_paths: Optional[List[str]] = None,
        pull: bool = False,
        push: bool = False,
        require_local_file: bool = True,
        save_project: bool = True,
    ) -> Dict[str, Any]:
        """Create VCI mappings for Openness-imported blocks (UI Connect equivalent). Incremental only."""
        from src.tia_vci_connect_blocks import run_vci_connect_blocks

        workspace_name = str(workspace_name or self.DEFAULT_WORKSPACE_NAME).strip()
        resolved_path = self._resolve_local_path(local_path)
        project_svc = getattr(self.manager, "_project_service", None)
        if project_svc is None:
            return {
                "status": "failed",
                "workspace_name": workspace_name,
                "local_path": str(resolved_path),
                "error": "project service unavailable; connect to TIA first",
            }
        return run_vci_connect_blocks(
            self,
            project_svc,
            workspace_name=workspace_name,
            vci_root=resolved_path,
            discover_unmapped=bool(discover_unmapped),
            block_names=list(block_names or []) or None,
            relative_paths=list(relative_paths or []) or None,
            pull=bool(pull),
            push=bool(push),
            require_local_file=bool(require_local_file),
            save_project=bool(save_project),
        )
