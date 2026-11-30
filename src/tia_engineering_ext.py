"""Openness capabilities added from the official TIA Portal Openness manual.

Each feature cites its manual section (TIA Portal Openness system manual, 11/2023):

- Exclusive access / transactions ............ 5.2.14, 5.2.20
- Cross references ........................... 5.11.2.7, 5.11.2.8
- Fingerprint fast station compare ........... 5.11.2.6
- Change device / device item type ........... 5.10.10 (DeviceItem.ChangeType)
- DB member start values without export ...... 6.4.2.18
- VCI mapping path update .................... 5.14.12 (WorkspaceMapping.RelativeWorkspacePath)
- VCI workspace create / InitializeStatus .... 5.14.16, 5.14.17

All mutating entry points default to dry-run and require an explicit
confirmation token, matching the existing SuperPLC safety conventions.
"""
from __future__ import annotations

import json
import shutil
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional

# This module is hot-reloaded on every extension call (TiaApiFacade._reload_engineering_ext);
# reload the tracker with it so fixes there also apply without restarting MCP.
import importlib as _importlib

from src import vci_dirty_tracker as _vci_dirty_tracker

_importlib.reload(_vci_dirty_tracker)

XREF_FILTERS = {
    "all": "AllObjects",
    "with_references": "ObjectsWithReferences",
    "without_references": "ObjectsWithoutReferences",
    "unused": "UnusedObjects",
}

# Access enum values (Siemens.Engineering.CrossReference.Access) that modify the target.
WRITE_ACCESS_NAMES = {"Write", "WriteAndSymbol", "RW", "ReadWriteAndSymbol", "Modify"}

CONFIRM_CHANGE_TYPE = "CHANGE_DEVICE_TYPE"
CONFIRM_DB_START_VALUES = "WRITE_DB_START_VALUES"
CONFIRM_VCI_FIX_MAPPINGS = "FIX_VCI_MAPPINGS"
CONFIRM_VCI_INITIALIZE = "INITIALIZE_VCI_STATUS"
CONFIRM_VCI_REBUILD = "REBUILD_VCI_WORKSPACE"
CONFIRM_CHANGE_TRANSACTION = "APPLY_CHANGE_TRANSACTION"


def classify_access(access_name: str) -> str:
    """Map a CrossReference Access enum name to read/write/call/other."""
    name = str(access_name or "").strip()
    if name in WRITE_ACCESS_NAMES:
        return "write"
    if name in {"Read", "ReadAndSymbol"}:
        return "read"
    if name in {"Call", "UC", "CC", "Open"}:
        return "call"
    return "other"


def decode_source_bytes(data: bytes) -> Dict[str, Any]:
    """Classify the text encoding of a workspace file without converting it."""
    if data.startswith(b"\xef\xbb\xbf"):
        try:
            return {"encoding": "utf-8-sig", "text": data[3:].decode("utf-8"), "ok": True}
        except UnicodeDecodeError as exc:
            return {"encoding": "utf-8-sig", "ok": False, "error": str(exc)}
    try:
        return {"encoding": "utf-8", "text": data.decode("utf-8"), "ok": True}
    except UnicodeDecodeError:
        pass
    try:
        return {"encoding": "gb18030", "text": data.decode("gb18030"), "ok": True}
    except UnicodeDecodeError as exc:
        return {"encoding": "unknown", "ok": False, "error": str(exc)}


def fingerprint_diff(previous: Dict[str, str], current: Dict[str, str]) -> Dict[str, Any]:
    keys = sorted(set(previous) | set(current))
    changed = [k for k in keys if k in previous and k in current and previous[k] != current[k]]
    added = [k for k in keys if k not in previous]
    removed = [k for k in keys if k not in current]
    return {
        "equal": not (changed or added or removed),
        "changed": changed,
        "added": added,
        "removed": removed,
    }


class TiaEngineeringExtService:
    def __init__(self, manager: Any) -> None:
        self.manager = manager

    # ------------------------------------------------------------------
    # Shared helpers
    # ------------------------------------------------------------------
    @property
    def _project_svc(self):
        return self.manager._project_service

    @property
    def _vci(self):
        return self.manager._vci_service

    @property
    def _hw(self):
        return self.manager._hw_service

    def _project(self):
        project = getattr(self.manager, "project", None)
        if project is None:
            raise RuntimeError("No TIA project is open.")
        return project

    def _portal(self):
        portal = getattr(self.manager, "portal", None)
        if portal is None:
            raise RuntimeError("Not attached to a TIA Portal instance.")
        return portal

    @staticmethod
    def _s(value: Any) -> str:
        try:
            return "" if value is None else str(value)
        except Exception:
            return "<unprintable>"

    @staticmethod
    def _iter(collection: Any) -> Iterable[Any]:
        if collection is None:
            return []
        try:
            return list(collection)
        except Exception:
            return []

    @contextmanager
    def exclusive_transaction(self, description: str, *, use_transaction: bool = True) -> Iterator[Dict[str, Any]]:
        """ExclusiveAccess + Transaction (manual 5.2.14 / 5.2.20).

        Yields a state dict; set state["commit"] = True to commit. Anything else
        (including an exception) rolls back every change made in the block.
        Compile / Save / Go online are not allowed inside (manual 5.2.20).
        """
        portal = self._portal()
        project = self._project()
        state: Dict[str, Any] = {"commit": False, "transaction": bool(use_transaction)}
        exclusive = portal.ExclusiveAccess(f"SuperPLC: {description}")
        try:
            if not use_transaction:
                yield state
                return
            transaction = exclusive.Transaction(project, f"SuperPLC: {description}")
            try:
                yield state
                if state.get("commit"):
                    transaction.CommitOnDispose()
                    state["committed"] = True
                else:
                    state["committed"] = False
            finally:
                transaction.Dispose()
        finally:
            exclusive.Dispose()

    # ------------------------------------------------------------------
    # Cross references (manual 5.11.2.7 / 5.11.2.8)
    # ------------------------------------------------------------------
    def _find_xref_target(self, name: str, kind: str) -> tuple[Any, str]:
        svc = self._project_svc
        kind = (kind or "auto").lower()
        if kind in {"auto", "block"}:
            block = svc._find_block(name)
            if block is not None:
                return block, "block"
        if kind in {"auto", "plc_type"}:
            obj, _meta = svc._find_named_object(name, svc._iter_plc_types, svc._plc_type_meta)
            if obj is not None:
                return obj, "plc_type"
        if kind in {"auto", "tag"}:
            for table, _group in svc._iter_tag_tables():
                for collection_name in ("Tags", "UserConstants"):
                    collection = getattr(table, collection_name, None)
                    if collection is None:
                        continue
                    try:
                        found = collection.Find(name)
                    except Exception:
                        found = None
                    if found is not None:
                        return found, "tag" if collection_name == "Tags" else "constant"
        raise RuntimeError(f"cross-reference target not found: {name} (kind={kind})")

    def _xref_service(self, obj: Any):
        from Siemens.Engineering.CrossReference import CrossReferenceService  # type: ignore

        service = obj.GetService[CrossReferenceService]()
        if service is None:
            raise RuntimeError("This object does not provide CrossReferenceService.")
        return service

    def _serialize_location(self, location: Any) -> Dict[str, Any]:
        access = self._s(getattr(location, "Access", ""))
        return {
            "name": self._s(getattr(location, "Name", "")),
            "reference_location": self._s(getattr(location, "ReferenceLocation", "")),
            "reference_type": self._s(getattr(location, "ReferenceType", "")),
            "access": access,
            "access_class": classify_access(access),
            "referenced_as": self._s(getattr(location, "ReferncedAsName", "") or getattr(location, "ReferencedAsName", "")),
            "address": self._s(getattr(location, "Address", "")),
            "type_name": self._s(getattr(location, "TypeName", "")),
        }

    def _serialize_source(self, source: Any, depth: int, max_depth: int, budget: Dict[str, int], access_filter: Optional[str]) -> Dict[str, Any]:
        entry: Dict[str, Any] = {
            "name": self._s(getattr(source, "Name", "")),
            "address": self._s(getattr(source, "Address", "")),
            "type_name": self._s(getattr(source, "TypeName", "")),
            "device": self._s(getattr(source, "Device", "")),
            "path": self._s(getattr(source, "Path", "")),
            "references": [],
        }
        for ref in self._iter(getattr(source, "References", None)):
            locations = []
            for loc in self._iter(getattr(ref, "Locations", None)):
                if budget["locations"] <= 0:
                    entry["truncated"] = True
                    break
                item = self._serialize_location(loc)
                if access_filter and item["access_class"] != access_filter:
                    continue
                locations.append(item)
                budget["locations"] -= 1
            if access_filter and not locations:
                continue
            entry["references"].append({
                "name": self._s(getattr(ref, "Name", "")),
                "address": self._s(getattr(ref, "Address", "")),
                "type_name": self._s(getattr(ref, "TypeName", "")),
                "path": self._s(getattr(ref, "Path", "")),
                "locations": locations,
            })
        if depth < max_depth:
            children = []
            for child in self._iter(getattr(source, "Children", None)):
                if budget["locations"] <= 0:
                    entry["truncated"] = True
                    break
                child_entry = self._serialize_source(child, depth + 1, max_depth, budget, access_filter)
                if child_entry["references"] or child_entry.get("children"):
                    children.append(child_entry)
            if children:
                entry["children"] = children
        return entry

    def cross_references(
        self,
        object_names: List[str],
        object_kind: str = "auto",
        filter: str = "all",
        access_filter: Optional[str] = None,
        max_depth: int = 2,
        max_locations: int = 1000,
    ) -> Dict[str, Any]:
        from Siemens.Engineering.CrossReference import CrossReferenceFilter  # type: ignore

        names = [str(n).strip() for n in (object_names or []) if str(n).strip()]
        if not names:
            raise ValueError("object_names is required")
        if filter not in XREF_FILTERS:
            raise ValueError(f"filter must be one of {sorted(XREF_FILTERS)}")
        if access_filter not in (None, "", "read", "write", "call", "other"):
            raise ValueError("access_filter must be read, write, call or other")
        enum_value = getattr(CrossReferenceFilter, XREF_FILTERS[filter])
        budget = {"locations": max(1, int(max_locations))}
        results = []
        for name in names:
            try:
                obj, kind = self._find_xref_target(name, object_kind)
                xref = self._xref_service(obj).GetCrossReferences(enum_value)
                sources = [
                    self._serialize_source(src, 0, max(0, int(max_depth)), budget, access_filter or None)
                    for src in self._iter(getattr(xref, "Sources", None))
                ]
                writers = sorted({
                    f"{ref['path'] or ref['name']} @ {loc['reference_location']}"
                    for src in sources
                    for ref in src["references"]
                    for loc in ref["locations"]
                    if loc["access_class"] == "write"
                })
                results.append({"name": name, "kind": kind, "ok": True, "sources": sources, "write_locations": writers})
            except Exception as exc:
                results.append({"name": name, "ok": False, "error": str(exc)})
        return {
            "status": "ok" if all(r["ok"] for r in results) else "partial",
            "filter": filter,
            "access_filter": access_filter or None,
            "results": results,
            "location_budget_left": budget["locations"],
            "note": "Member-level objects (DB/tag members) are reported as text only (manual 5.11.2.8).",
        }

    def unused_tags(self, tag_table_names: Optional[List[str]] = None, max_tags: int = 2000) -> Dict[str, Any]:
        """List PLC tags whose cross-reference result has no locations."""
        from Siemens.Engineering.CrossReference import CrossReferenceFilter  # type: ignore

        wanted = {str(n).casefold() for n in (tag_table_names or []) if str(n).strip()}
        unused, checked, errors = [], 0, []
        for table, group in self._project_svc._iter_tag_tables():
            table_name = self._s(getattr(table, "Name", ""))
            if wanted and table_name.casefold() not in wanted:
                continue
            for tag in self._iter(getattr(table, "Tags", None)):
                if checked >= max_tags:
                    break
                checked += 1
                tag_name = self._s(getattr(tag, "Name", ""))
                try:
                    xref = self._xref_service(tag).GetCrossReferences(CrossReferenceFilter.AllObjects)
                    has_location = any(
                        True
                        for src in self._iter(getattr(xref, "Sources", None))
                        for ref in self._iter(getattr(src, "References", None))
                        for _loc in self._iter(getattr(ref, "Locations", None))
                    )
                    if not has_location:
                        unused.append({
                            "tag_table": table_name,
                            "group": group,
                            "name": tag_name,
                            "address": self._s(getattr(tag, "LogicalAddress", "")),
                            "data_type": self._s(getattr(tag, "DataTypeName", "")),
                        })
                except Exception as exc:
                    errors.append({"tag_table": table_name, "name": tag_name, "error": str(exc)})
        return {
            "status": "ok" if not errors else "partial",
            "checked": checked,
            "truncated": checked >= max_tags,
            "unused_count": len(unused),
            "unused": unused,
            "errors": errors[:50],
        }

    # ------------------------------------------------------------------
    # DB start values without export (manual 6.4.2.18)
    # ------------------------------------------------------------------
    def _iter_members(self, members: Any, prefix: str = "") -> Iterable[tuple[str, Any]]:
        for member in self._iter(members):
            name = self._s(getattr(member, "Name", ""))
            path = f"{prefix}.{name}" if prefix else name
            yield path, member
            yield from self._iter_members(getattr(member, "Members", None), path)

    def _member_snapshot(self, path: str, member: Any) -> Dict[str, Any]:
        out: Dict[str, Any] = {"path": path}
        for attr, key in (("DataTypeName", "data_type"), ("StartValue", "start_value"), ("Retain", "retain"), ("ExternalWritable", "external_writable")):
            try:
                out[key] = self._s(member.GetAttribute(attr))
            except Exception:
                pass
        return out

    def db_start_values(
        self,
        block_name: str,
        member_paths: Optional[List[str]] = None,
        values: Optional[Dict[str, Any]] = None,
        dry_run: bool = True,
        confirmation: str = "",
        max_members: int = 500,
        save: bool = True,
    ) -> Dict[str, Any]:
        block = self._project_svc._find_block(block_name)
        if block is None:
            raise RuntimeError(f"Block not found: {block_name}")
        interface = getattr(block, "Interface", None)
        if interface is None:
            raise RuntimeError(f"{block_name} has no Interface (not a DB?)")
        members = interface.Members

        def find(path: str):
            member = None
            try:
                member = members.Find(path)
            except Exception:
                member = None
            if member is None:
                for p, m in self._iter_members(members):
                    if p == path:
                        return m
            return member

        if not values:
            if member_paths:
                rows = []
                for path in member_paths:
                    member = find(path)
                    rows.append(self._member_snapshot(path, member) if member is not None else {"path": path, "error": "not found"})
            else:
                rows = []
                for path, member in self._iter_members(members):
                    if len(rows) >= max_members:
                        break
                    rows.append(self._member_snapshot(path, member))
            return {"status": "read", "block_name": block_name, "members": rows, "count": len(rows)}

        plan, missing = [], []
        for path, new_value in values.items():
            member = find(path)
            if member is None:
                missing.append(path)
                continue
            snap = self._member_snapshot(path, member)
            plan.append({"path": path, "old": snap.get("start_value"), "new": self._s(new_value), "data_type": snap.get("data_type"), "_member": member})
        public_plan = [{k: v for k, v in p.items() if k != "_member"} for p in plan]
        result: Dict[str, Any] = {"block_name": block_name, "plan": public_plan, "missing": missing, "dry_run": bool(dry_run)}
        if missing:
            result.update({"status": "validation_failed", "error": "members not found: " + ", ".join(missing)})
            return result
        if dry_run:
            result.update({"status": "dry_run_ok", "required_confirmation": CONFIRM_DB_START_VALUES})
            return result
        if confirmation != CONFIRM_DB_START_VALUES:
            result.update({"status": "confirmation_required", "error": f"confirmation must equal {CONFIRM_DB_START_VALUES}"})
            return result
        written = []
        with self.exclusive_transaction(f"DB start values {block_name}") as tx:
            for item in plan:
                item["_member"].SetAttribute("StartValue", item["new"])
                written.append(item["path"])
            tx["commit"] = True
        result["written"] = written
        result["after"] = [self._member_snapshot(p, find(p)) for p in written]
        if save:
            self._project().Save()
            result["saved"] = True
        result["status"] = "written"
        result["note"] = "Start values change the offline project; download (with reinitialization if needed) to apply in the PLC."
        return result

    # ------------------------------------------------------------------
    # Change device / device item type (manual 5.10.10)
    # ------------------------------------------------------------------
    def hw_change_type(
        self,
        device_name: str,
        type_identifier: str,
        device_item_path: Optional[str] = None,
        dry_run: bool = True,
        confirmation: str = "",
        save: bool = True,
    ) -> Dict[str, Any]:
        type_identifier = str(type_identifier or "").strip()
        if not type_identifier:
            raise ValueError("type_identifier is required, e.g. OrderNumber:6ES7 513-1AM03-0AB0/V3.1")
        device = self._hw._find_device(device_name)
        if device_item_path:
            item = self._hw._resolve_device_item_path(device, device_item_path)
        else:
            # Default: the CPU = the device item that owns PLC software (SoftwareContainer).
            # Racks ("Rail_0") and the device itself are never chosen implicitly.
            from Siemens.Engineering.HW.Features import SoftwareContainer  # type: ignore

            item = None
            for candidate, depth in self._hw._iter_device_items(device):
                if depth == 0:
                    continue
                try:
                    container = candidate.GetService[SoftwareContainer]()
                except Exception:
                    container = None
                if container is not None and getattr(container, "Software", None) is not None:
                    item = candidate
                    break
            if item is None:
                raise RuntimeError("No CPU (SoftwareContainer) found on this device; pass device_item_path explicitly.")
        before = {
            "name": self._s(getattr(item, "Name", "")),
            "type_identifier": self._s(getattr(item, "TypeIdentifier", "")),
            "order_number": self._s(getattr(item, "OrderNumber", "")),
            "firmware": self._s(getattr(item, "FirmwareVersion", "")),
        }
        result: Dict[str, Any] = {"device_name": device_name, "device_item_path": device_item_path, "before": before, "target_type_identifier": type_identifier, "dry_run": bool(dry_run)}
        if before["type_identifier"] == type_identifier:
            result["status"] = "already_target_type"
            return result
        if dry_run:
            result.update({
                "status": "dry_run_ok",
                "required_confirmation": CONFIRM_CHANGE_TYPE,
                "limits": "Openness gives no list of change partners and no feedback message; switching to a different module family is rejected (manual 5.10.10). Archive the project first.",
            })
            return result
        if confirmation != CONFIRM_CHANGE_TYPE:
            result.update({"status": "confirmation_required", "error": f"confirmation must equal {CONFIRM_CHANGE_TYPE}"})
            return result
        self._hw._require_offline()
        try:
            item.ChangeType(type_identifier)
        except Exception as exc:
            result.update({"status": "failed", "error": str(exc)})
            return result
        # ChangeType gives no feedback: re-resolve and read back.
        device = self._hw._find_device(device_name)
        refreshed = self._hw._resolve_device_item_path(device, device_item_path) if device_item_path else None
        if refreshed is None:
            for candidate, _depth in self._hw._iter_device_items(device):
                if self._s(getattr(candidate, "Name", "")) == before["name"]:
                    refreshed = candidate
                    break
        after = {
            "name": self._s(getattr(refreshed, "Name", "")) if refreshed is not None else "",
            "type_identifier": self._s(getattr(refreshed, "TypeIdentifier", "")) if refreshed is not None else "",
            "order_number": self._s(getattr(refreshed, "OrderNumber", "")) if refreshed is not None else "",
            "firmware": self._s(getattr(refreshed, "FirmwareVersion", "")) if refreshed is not None else "",
        }
        result["after"] = after
        verified = after["type_identifier"].casefold() == type_identifier.casefold()
        if save and verified:
            self._project().Save()
            result["saved"] = True
        result["status"] = "changed" if verified else "changed_unverified"
        result["next_step"] = (
            "Run superplc_connect (force=true) so SuperPLC re-resolves the PLC software of the changed CPU, "
            "then compile and check IO addresses / interface settings the new type may reset."
        )
        return result

    # ------------------------------------------------------------------
    # VCI helpers (manual 5.14.11 - 5.14.17)
    # ------------------------------------------------------------------
    def _workspace(self, workspace_name: str):
        ws = self._vci._find_workspace_by_name(workspace_name)
        if ws is None:
            raise RuntimeError(f"VCI workspace not found: {workspace_name}")
        return ws

    # V20: mappings created in the TIA UI live in Workspace.MappedObjects (EngineeringObject,
    # read-only DirectoryPath/FileNameWithoutExtension); the legacy Workspace.Mappings
    # composition (LinkedProjectObject, writable RelativeWorkspacePath) still exists and its
    # Create() still works. Look in both and prefer the legacy entry for writes.
    def _mapping_entries(self, workspace: Any) -> List[Dict[str, Any]]:
        entries: List[Dict[str, Any]] = []
        sources = [("mapping", self._vci._workspace_mapping_collection(workspace))]
        try:
            sources.append(("mapped_object", getattr(workspace, "MappedObjects", None)))
        except Exception:
            pass
        for source, collection in sources:
            for mapping in self._vci._iter_collection(collection):
                try:
                    rel = self._workspace_relative(workspace, self._vci._relative_workspace_path(mapping))
                except Exception:
                    rel = ""
                entries.append({"source": source, "mapping": mapping, "rel": rel, "name": self._linked_name(mapping)})
        return entries

    @staticmethod
    def _linked_object(mapping: Any) -> Any:
        for attr in ("LinkedProjectObject", "EngineeringObject"):
            try:
                obj = getattr(mapping, attr, None)
            except Exception:
                obj = None
            if obj is not None:
                return obj
        return None

    def _linked_name(self, mapping: Any) -> str:
        """pythonnet hands the linked object back typed as IEngineeringObject, which hides
        .Name; the dynamic GetAttribute("Name") works for every engineering object."""
        obj = self._linked_object(mapping)
        if obj is None:
            return ""
        try:
            name = getattr(obj, "Name", None)
            if name:
                return self._s(name)
        except Exception:
            pass
        try:
            return self._s(obj.GetAttribute("Name"))
        except Exception:
            return ""

    def _workspace_relative(self, workspace: Any, rel: str) -> str:
        """V20 MappedObject paths can come back rooted (\\D:\\...\\Vci\\PLC_x\\...); strip the RootPath."""
        text = str(rel or "").replace("/", "\\")
        root = self._vci._workspace_root_path(workspace).replace("/", "\\").rstrip("\\")
        probe = text.lstrip("\\")
        if root and probe.casefold().startswith(root.casefold()):
            return "\\" + probe[len(root):].lstrip("\\")
        return text

    def _mapping_for_name(self, workspace: Any, object_name: str) -> List[Dict[str, Any]]:
        hits = [e for e in self._mapping_entries(workspace) if e["name"] == object_name]
        hits.sort(key=lambda e: 0 if e["source"] == "mapping" else 1)
        return hits

    @staticmethod
    def _distinct_paths(hits: List[Dict[str, Any]]) -> List[str]:
        seen: List[str] = []
        for h in hits:
            if h["rel"] and h["rel"].casefold() not in [s.casefold() for s in seen]:
                seen.append(h["rel"])
        return seen

    def _resolve_project_object(self, name: str) -> Any:
        block = self._project_svc._find_block(name)
        if block is not None:
            return block
        obj, _kind = self._find_xref_target(name, "auto")
        return obj

    def _repoint(self, workspace: Any, name: str, target: str) -> str:
        """Point the object's mapping at target. Legacy setter first, else delete + recreate."""
        hits = self._mapping_for_name(workspace, name)
        for h in hits:
            if h["source"] == "mapping":
                try:
                    h["mapping"].RelativeWorkspacePath = target
                    return "repointed"
                except Exception:
                    break
        obj = self._resolve_project_object(name)
        for h in hits:
            try:
                h["mapping"].Delete()
            except Exception:
                pass
        self._vci._workspace_mapping_collection(workspace).Create(target, obj)
        return "recreated"

    def capture_block_vci_mappings(self, block_name: str) -> List[Dict[str, str]]:
        """Record every workspace mapping of a block before it is regenerated."""
        captured: List[Dict[str, str]] = []
        try:
            for root in self._vci._vci_root_candidates():
                for ws in self._vci._iter_collection(self._vci._workspace_collection(root.get("object"))):
                    for rel in self._distinct_paths(self._mapping_for_name(ws, block_name)):
                        captured.append({"workspace": self._vci._object_name(ws), "relative_path": rel})
        except Exception:
            return captured
        return captured

    def restore_block_vci_mappings(self, block_name: str, captured: List[Dict[str, str]]) -> List[Dict[str, Any]]:
        """Re-point (or recreate) mappings after GenerateBlocksFromSource replaced the block."""
        outcomes: List[Dict[str, Any]] = []
        if not captured:
            return outcomes
        if self._project_svc._find_block(block_name) is None:
            return [{"status": "block_missing"}]
        for entry in captured:
            ws_name, rel = entry["workspace"], entry["relative_path"]
            try:
                ws = self._workspace(ws_name)
                current = self._distinct_paths(self._mapping_for_name(ws, block_name))
                if len(current) == 1 and current[0].casefold() == rel.casefold():
                    outcomes.append({"workspace": ws_name, "relative_path": rel, "status": "unchanged"})
                    continue
                if not current:
                    self._vci._workspace_mapping_collection(ws).Create(rel, self._resolve_project_object(block_name))
                    outcomes.append({"workspace": ws_name, "relative_path": rel, "status": "recreated"})
                    continue
                status = self._repoint(ws, block_name, rel)
                outcomes.append({"workspace": ws_name, "relative_path": rel, "previous": current, "status": status})
            except Exception as exc:
                outcomes.append({"workspace": ws_name, "relative_path": rel, "status": "failed", "error": str(exc)})
        return outcomes

    def vci_fix_mappings(
        self,
        workspace_name: str,
        items: List[Dict[str, str]],
        dry_run: bool = True,
        confirmation: str = "",
        save: bool = True,
    ) -> Dict[str, Any]:
        ws = self._workspace(workspace_name)
        plan = []
        for item in items or []:
            name = str(item.get("object_name") or "").strip()
            target = self._vci._normalize_relative_workspace_path(str(item.get("relative_path") or ""))
            hits = self._mapping_for_name(ws, name)
            paths = self._distinct_paths(hits)
            if not hits:
                tail = name.casefold() + "."
                near = [
                    {"source": e["source"], "rel": e["rel"], "name": e["name"], "type": type(self._linked_object(e["mapping"])).__name__}
                    for e in self._mapping_entries(ws) if e["rel"].casefold().rsplit("\\", 1)[-1].startswith(tail)
                ][:4]
                plan.append({"object_name": name, "target": target, "status": "no_mapping", "action": "create", "same_file_name_entries": near})
            elif len(paths) > 1:
                plan.append({"object_name": name, "target": target, "status": "ambiguous", "current": paths})
            else:
                current = paths[0] if paths else ""
                same = current.casefold() == target.casefold()
                plan.append({
                    "object_name": name,
                    "current": current,
                    "sources": sorted({h["source"] for h in hits}),
                    "target": target,
                    "status": "ok" if same else "repoint",
                    "action": "none" if same else "repoint_mapping",
                })
        result: Dict[str, Any] = {"workspace_name": workspace_name, "plan": plan, "dry_run": bool(dry_run)}
        if any(p["status"] == "ambiguous" for p in plan):
            result.update({"status": "validation_failed", "error": "an object is mapped to several files; fix it in the VCI editor"})
            return result
        if dry_run:
            result.update({"status": "dry_run_ok", "required_confirmation": CONFIRM_VCI_FIX_MAPPINGS})
            return result
        if confirmation != CONFIRM_VCI_FIX_MAPPINGS:
            result.update({"status": "confirmation_required", "error": f"confirmation must equal {CONFIRM_VCI_FIX_MAPPINGS}"})
            return result
        for p in plan:
            try:
                if p["status"] == "repoint":
                    p["result"] = self._repoint(ws, p["object_name"], p["target"])
                elif p["status"] == "no_mapping":
                    self._vci._workspace_mapping_collection(ws).Create(p["target"], self._resolve_project_object(p["object_name"]))
                    p["result"] = "created"
                else:
                    p["result"] = "unchanged"
            except Exception as exc:
                p["result"] = "failed"
                p["error"] = str(exc)
        failed = [p for p in plan if p.get("result") == "failed"]
        if save and not failed:
            self._project().Save()
            result["saved"] = True
        result["status"] = "fixed" if not failed else "partial"
        result["next_step"] = "Run superplc_vci_compare_workspace on the affected paths; the target file must exist or the state becomes WorkspaceFileMissing."
        return result

    def _status_service(self, mapping: Any):
        """MappedObject (V20) carries GetStatus itself; legacy mappings expose the status service."""
        ok, service, _kind = self._vci._get_individual_status_service(mapping)
        return service if ok else None

    def vci_initialize_status(
        self,
        workspace_name: str,
        local_path: str,
        relative_paths: Optional[List[str]] = None,
        dry_run: bool = True,
        confirmation: str = "",
    ) -> Dict[str, Any]:
        """Set Unknown ('?') mappings to Equal (manual 5.14.17).

        Only valid when neither the file nor the project object was modified since
        the mapping was created, e.g. right after a clone or a fresh connect.
        InitializeStatus lives on IndividualObjectSynchronizationStatus (legacy mapping
        service), so each Unknown object is initialized through its legacy entry.
        """
        ws = self._workspace(workspace_name)
        root = Path(local_path)
        rel_filter = self._vci._build_rel_filter(root, relative_paths)
        entries = self._mapping_entries(ws)
        primary = [e for e in entries if e["source"] == "mapped_object"] or entries
        state_counts: Dict[str, int] = {}
        candidates = []
        for e in primary:
            if not self._vci._mapping_in_rel_filter(root, e["mapping"], rel_filter):
                continue
            service = self._status_service(e["mapping"])
            payload = self._vci._compare_status_payload(service) if service is not None else {"ok": False, "error": "no status service"}
            state = payload.get("compare_state") if payload.get("ok") else f"error: {payload.get('error')}"
            key = str(state).split(".")[-1][:60]
            state_counts[key] = state_counts.get(key, 0) + 1
            if "Unknown" in str(state):
                candidates.append({"relative_path": e["rel"], "name": e["name"], "state": state})
        result: Dict[str, Any] = {
            "workspace_name": workspace_name, "unknown": candidates, "unknown_count": len(candidates),
            "state_counts": state_counts, "dry_run": bool(dry_run),
        }
        if dry_run or not candidates:
            result.update({"status": "dry_run_ok" if candidates else "nothing_to_do", "required_confirmation": CONFIRM_VCI_INITIALIZE})
            return result
        if confirmation != CONFIRM_VCI_INITIALIZE:
            result.update({"status": "confirmation_required", "error": f"confirmation must equal {CONFIRM_VCI_INITIALIZE}"})
            return result
        done, failed = 0, []
        legacy = [e for e in entries if e["source"] == "mapping"]
        for c in candidates:
            try:
                target = next((e for e in legacy if e["name"] == c["name"] and e["rel"].casefold() == c["relative_path"].casefold()), None)
                service = None
                if target is not None:
                    from Siemens.Engineering.VersionControl import IndividualObjectSynchronizationStatus  # type: ignore

                    service = target["mapping"].GetService[IndividualObjectSynchronizationStatus]()
                if service is None or not hasattr(service, "InitializeStatus"):
                    raise RuntimeError("no legacy mapping with InitializeStatus for this object")
                service.InitializeStatus()
                done += 1
            except Exception as exc:
                failed.append({"relative_path": c["relative_path"], "error": str(exc)})
        result.update({"status": "initialized" if not failed else "partial", "initialized": done, "failed": failed})
        return result

    def vci_rebuild_workspace(
        self,
        workspace_name: str,
        local_path: str,
        dry_run: bool = True,
        confirmation: str = "",
        initialize_unknown: bool = True,
    ) -> Dict[str, Any]:
        """Replace the manual 'rebuild workspace in the TIA UI' step after cloning a station.

        1. Create the workspace with RootPath (manual 5.14.16) or re-point an existing one.
        2. Map every PLC block/type/tag table that has a matching file (manual 5.14.11).
        3. Optionally InitializeStatus for mappings that come up Unknown (manual 5.14.17).
        """
        from src.tia_vci_connect_blocks import _discover_unmapped

        root = Path(local_path)
        if not root.is_absolute():
            raise ValueError("local_path must be absolute")
        existing = self._vci._find_workspace_by_name(workspace_name)
        current_root = self._vci._workspace_root_path(existing) if existing is not None else ""
        plan: Dict[str, Any] = {
            "workspace_name": workspace_name,
            "local_path": str(root),
            "workspace_exists": existing is not None,
            "current_root_path": current_root,
            "root_path_action": "create" if existing is None else ("none" if self._vci._paths_equal(current_root, root) else "update"),
            "local_plc_files": sum(1 for p in root.rglob("*") if p.suffix.lower() in {".scl", ".xml"}) if root.is_dir() else 0,
        }
        if not root.is_dir():
            return {"status": "validation_failed", "error": f"local_path does not exist: {root}", "plan": plan}
        if existing is not None:
            pending = _discover_unmapped(self._vci, existing, self._project_svc, root, require_local_file=True)
            plan["would_connect"] = len(pending)
            plan["would_connect_sample"] = [p["relative_path"] for p in pending[:30]]
        else:
            plan["would_connect"] = "all PLC objects with a matching file (workspace is created first)"
        if dry_run:
            return {"status": "dry_run_ok", "plan": plan, "required_confirmation": CONFIRM_VCI_REBUILD, "dry_run": True}
        if confirmation != CONFIRM_VCI_REBUILD:
            return {"status": "confirmation_required", "plan": plan, "error": f"confirmation must equal {CONFIRM_VCI_REBUILD}"}
        steps: Dict[str, Any] = {}
        if existing is None:
            steps["create_workspace"] = self._vci.create_workspace(workspace_name, str(root))
        elif plan["root_path_action"] == "update":
            steps["update_workspace"] = self._vci.update_workspace(workspace_name=workspace_name, local_path=str(root))
        steps["connect"] = self._vci.connect_blocks(
            workspace_name, str(root), discover_unmapped=True, require_local_file=True, save_project=True,
        )
        if initialize_unknown:
            steps["initialize_status"] = self.vci_initialize_status(
                workspace_name, str(root), dry_run=False, confirmation=CONFIRM_VCI_INITIALIZE,
            )
        steps["compare"] = self._vci.compare_workspace(workspace_name=workspace_name, local_path=str(root))
        return {"status": "rebuilt", "plan": plan, "steps": steps}

    # ------------------------------------------------------------------
    # Pre-edit check: bring the files to be edited up to date with TIA
    # ------------------------------------------------------------------
    # pull_workspace_changed item status -> what it means for editing
    _PREPARE_VERDICT = {
        "pulled": ("ready", "TIA had a newer version; pulled into the workspace"),
        "would_pull": ("ready", "TIA has a newer version (dry-run, not pulled)"),
        "up_to_date": ("ready", "workspace file equals TIA"),
        "local_changed": ("ready_local_edits", "workspace already has unpushed edits; TIA side unchanged"),
        "conflict": ("conflict", "changed both in TIA and in the workspace; resolve before editing"),
        "blocked_unknown": ("blocked", "VCI state unknown; run superplc_vci_initialize_status or compare manually"),
        "blocked": ("blocked", "VCI refused the pull; see detail"),
        "failed": ("blocked", "pull failed; see detail"),
    }

    def vci_prepare_edit(
        self,
        workspace_name: str,
        local_path: str,
        block_names: Optional[List[str]] = None,
        relative_paths: Optional[List[str]] = None,
        dry_run: bool = False,
    ) -> Dict[str, Any]:
        """Targeted pull compare for the objects about to be edited.

        Only the named objects are compared (~0.3 s each instead of the whole
        workspace). Project-side changes are pulled; local edits and conflicts are
        never overwritten (pull_workspace_changed guards). Returns the absolute
        file paths to edit. Changes only workspace files, never the TIA project.
        """
        root = Path(local_path)
        ws = self._workspace(workspace_name)
        paths: List[str] = [str(p) for p in (relative_paths or []) if str(p).strip()]
        unmapped: List[str] = []
        if block_names:
            entries = self._mapping_entries(ws)
            for name in block_names:
                hits = self._distinct_paths([e for e in entries if e["name"] == str(name).strip()])
                if hits:
                    paths.extend(hits)
                else:
                    unmapped.append(str(name))
        seen: set = set()
        paths = [p for p in paths if not (p.casefold() in seen or seen.add(p.casefold()))]
        if not paths:
            return {"status": "validation_failed", "error": "no mapped objects to prepare", "unmapped": unmapped}

        pull = self._vci.pull_workspace_changed(
            workspace_name=workspace_name, local_path=str(root), dry_run=bool(dry_run), force=False, relative_paths=paths,
        )
        files, found = [], set()
        for item in pull.get("items", []):
            rel = str(item.get("path") or "")
            found.add(rel.casefold())
            verdict, meaning = self._PREPARE_VERDICT.get(str(item.get("status")), ("blocked", str(item.get("status"))))
            files.append({
                "relative_path": rel,
                "file": item.get("local_file") or str(root / rel.lstrip("\\")),
                "verdict": verdict,
                "meaning": meaning,
                "detail": item.get("reason") or item.get("error") or None,
            })
        not_found = [p for p in paths if p.casefold() not in found and self._vci._mapping_path_relative_to_root(root, p).casefold() not in found]
        blocking = [f for f in files if f["verdict"] in {"conflict", "blocked"}]
        return {
            "status": "ready" if not blocking and not unmapped and not not_found else "attention",
            "dry_run": bool(dry_run),
            "duration_seconds": pull.get("duration_seconds"),
            "pulled": pull.get("pulled", 0),
            "files": files,
            "unmapped_block_names": unmapped,
            "paths_without_mapping": not_found,
            "next_step": "Edit the 'ready' files, then superplc_change_transaction(auto_detect=true).",
        }

    # ------------------------------------------------------------------
    # Local dirty-file detection (no TIA access)
    # ------------------------------------------------------------------
    def vci_dirty_files(self, local_path: str) -> Dict[str, Any]:
        from src.vci_dirty_tracker import DirtyTracker

        root = Path(local_path)
        if not root.is_dir():
            raise ValueError(f"local_path does not exist: {root}")
        diff = DirtyTracker(root).diff()
        diff["status"] = "ok" if diff.get("baseline") else "no_baseline"
        return diff

    # ------------------------------------------------------------------
    # One-shot change transaction (manual 5.2.14 / 5.2.20 + VCI sync)
    # ------------------------------------------------------------------
    def _encoding_preflight(self, root: Path, relative_paths: List[str]) -> List[Dict[str, Any]]:
        from src.scl_encoding_guard import assert_scl_text_clean

        rows = []
        for rel in relative_paths:
            path = root / str(rel).lstrip("\\/").replace("\\", "/")
            row: Dict[str, Any] = {"relative_path": rel, "exists": path.is_file()}
            if not path.is_file():
                row["ok"] = False
                row["error"] = "file missing"
                rows.append(row)
                continue
            info = decode_source_bytes(path.read_bytes())
            row["encoding"] = info["encoding"]
            row["ok"] = bool(info["ok"])
            if not info["ok"]:
                row["error"] = info.get("error")
            elif path.suffix.lower() == ".scl":
                try:
                    assert_scl_text_clean(info["text"], label=path.name)
                except Exception as exc:
                    row["ok"] = False
                    row["error"] = str(exc)
            rows.append(row)
        return rows

    def _backup(self, root: Path, relative_paths: List[str]) -> str:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        target = root / "backups" / f"{stamp}_txn"
        for rel in relative_paths:
            src = root / str(rel).lstrip("\\/").replace("\\", "/")
            if src.is_file():
                dst = target / src.relative_to(root)
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
        return str(target)

    def change_transaction(
        self,
        workspace_name: str,
        local_path: str,
        relative_paths: Optional[List[str]] = None,
        dry_run: bool = True,
        confirmation: str = "",
        compile: bool = True,
        backup: bool = True,
        use_transaction: bool = True,
        force: bool = False,
        auto_detect: bool = False,
    ) -> Dict[str, Any]:
        """Encoding preflight -> backup -> compare -> push (one undo unit) -> compile -> compare -> save.

        auto_detect=True with no relative_paths takes the changed files from the local
        dirty-file baseline (src/vci_dirty_tracker.py).
        """
        from src.vci_dirty_tracker import DirtyTracker

        root = Path(local_path)
        paths = [str(p) for p in (relative_paths or []) if str(p).strip()]
        dirty = None
        if not paths and auto_detect:
            dirty = DirtyTracker(root).diff()
            if not dirty.get("baseline"):
                return {"status": "validation_failed", "error": "no dirty-file baseline yet; run superplc_vci_compare_workspace once, or pass relative_paths", "dirty_detection": dirty}
            if not dirty["dirty"]:
                return {"status": "nothing_to_push", "workspace_name": workspace_name, "dirty_detection": dirty}
            paths = list(dirty["dirty"])
        if not paths:
            raise ValueError("relative_paths is required (or set auto_detect=true)")
        report: Dict[str, Any] = {"workspace_name": workspace_name, "relative_paths": paths, "dry_run": bool(dry_run)}
        if dirty is not None:
            report["dirty_detection"] = {k: v for k, v in dirty.items() if k != "dirty"}
        preflight = self._encoding_preflight(root, paths)
        report["encoding_preflight"] = preflight
        bad = [r for r in preflight if not r.get("ok")]
        if bad:
            report.update({"status": "preflight_failed", "error": "encoding/structure preflight failed", "failed_files": bad})
            return report
        plan = self._vci.push_workspace_all(workspace_name=workspace_name, local_path=str(root), dry_run=True, relative_paths=paths, force=force)
        report["plan_summary"] = {k: plan.get(k) for k in ("status", "planned", "skipped_equal", "failed", "blocked") if k in plan}
        report["plan_items"] = [
            {k: item.get(k) for k in ("path", "status", "guard_reason", "error", "classification") if k in item}
            for item in plan.get("items", [])
        ]
        if dry_run:
            report.update({"status": "dry_run_ok", "required_confirmation": CONFIRM_CHANGE_TRANSACTION})
            return report
        if confirmation != CONFIRM_CHANGE_TRANSACTION:
            report.update({"status": "confirmation_required", "error": f"confirmation must equal {CONFIRM_CHANGE_TRANSACTION}"})
            return report
        if backup:
            report["backup_dir"] = self._backup(root, paths)
        push: Dict[str, Any] = {}
        try:
            with self.exclusive_transaction(f"push {len(paths)} file(s)", use_transaction=use_transaction) as tx:
                push = self._vci.push_workspace_all(
                    workspace_name=workspace_name, local_path=str(root), dry_run=False,
                    relative_paths=paths, force=force, compile_after=False, save_project=False,
                )
                push_failed = int(push.get("failed", 0) or 0)
                tx["commit"] = push_failed == 0
                report["transaction"] = {"used": use_transaction}
        except Exception as exc:
            report.update({"status": "rolled_back", "error": f"transaction aborted: {exc}"})
            return report
        report["push"] = {k: push.get(k) for k in ("status", "pushed", "failed", "skipped_equal") if k in push}
        report["push_items"] = [
            {k: item.get(k) for k in ("path", "status", "error") if k in item}
            for item in push.get("items", []) if item.get("status") not in ("up_to_date",)
        ]
        report["transaction"]["committed"] = bool(int(push.get("failed", 0) or 0) == 0)
        if not report["transaction"]["committed"]:
            report["status"] = "rolled_back" if use_transaction else "partial"
            report["error"] = "one or more pushes failed; " + ("all changes in this batch were rolled back" if use_transaction else "earlier pushes remain applied")
            return report
        if compile:
            from src.tia_code_transform_service import compile_result_ok

            compile_result = self.manager.compile_plc()
            report["compile"] = {k: compile_result.get(k) for k in ("state", "error_count", "warning_count") if isinstance(compile_result, dict)}
            report["compile_messages"] = [
                m for m in (compile_result.get("messages") or []) if str(m.get("state", "")).lower() in {"error", "warning"}
            ][:50] if isinstance(compile_result, dict) else []
            compile_ok = compile_result_ok(compile_result) if isinstance(compile_result, dict) else False
        else:
            compile_ok = True
        compare = self._vci.compare_workspace(workspace_name=workspace_name, local_path=str(root), relative_paths=paths)
        not_equal = [
            {"path": item.get("path"), "classification": item.get("classification")}
            for item in compare.get("items", []) if item.get("classification") != "equal"
        ]
        report["post_compare"] = {"not_equal": not_equal, "checked": len(compare.get("items", []))}
        save = self._vci._save_project()
        report["save"] = save
        if not save.get("ok"):
            # The post-compare recorded Equal files as synced; without a saved project that is not durable.
            DirtyTracker(root).forget(paths)
        report["status"] = "applied" if compile_ok and save.get("ok") else ("applied_compile_failed" if not compile_ok else "applied_save_failed")
        report["undo_hint"] = "In TIA Portal the whole batch is one undo entry named 'SuperPLC: push ...' until the project is closed."
        return report

    # ------------------------------------------------------------------
    # Fingerprints (manual 5.11.2.6)
    # ------------------------------------------------------------------
    def fingerprint(
        self,
        address: str,
        mode_name: str = "PN/IE",
        pc_interface_name: Optional[str] = None,
        pc_interface_number: int = 1,
        save_path: Optional[str] = None,
        compare_with: Optional[str] = None,
    ) -> Dict[str, Any]:
        from Siemens.Engineering.FingerprintData import FingerprintDataProvider  # type: ignore
        from Siemens.Engineering.Online import OnlineConfigurationDelegate  # type: ignore

        provider = self._portal().GetService[FingerprintDataProvider]()
        if provider is None:
            raise RuntimeError("FingerprintDataProvider is not available in this TIA Portal.")
        configuration = provider.Configuration
        mode = configuration.Modes.Find(mode_name)
        if mode is None:
            raise RuntimeError(f"Connection mode not found: {mode_name}")
        if pc_interface_name:
            pc_interface = mode.PcInterfaces.Find(pc_interface_name, int(pc_interface_number))
        else:
            interfaces = list(mode.PcInterfaces)
            if len(interfaces) != 1:
                raise RuntimeError(f"Choose pc_interface_name from: {[self._s(i.Name) for i in interfaces]}")
            pc_interface = interfaces[0]
        if pc_interface is None:
            raise RuntimeError(f"PC interface not found: {pc_interface_name}")
        target = pc_interface.Addresses.Create(str(address))
        messages: List[str] = []

        def on_config(online_configuration):
            # Read-access passwords are not handled here: refuse instead of guessing.
            messages.append(self._s(getattr(online_configuration, "Message", "")))
            raise RuntimeError(f"PLC requires interactive configuration: {online_configuration.GetType().Name}")

        data = provider.GetFingerprintData(target, OnlineConfigurationDelegate(on_config))
        current = {
            self._s(item.FingerprintDataIdentifier): self._s(item.FingerprintDataValue)
            for item in self._iter(getattr(data, "FingerprintDataItems", None))
        }
        result: Dict[str, Any] = {"address": address, "fingerprints": current, "count": len(current), "config_messages": messages}
        if compare_with:
            previous = json.loads(Path(compare_with).read_text(encoding="utf-8")).get("fingerprints", {})
            result["compare"] = fingerprint_diff(previous, current)
        if save_path:
            out = Path(save_path)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps({"address": address, "captured_at": datetime.now().isoformat(timespec="seconds"), "fingerprints": current}, ensure_ascii=False, indent=2), encoding="utf-8")
            result["saved_to"] = str(out)
        result["status"] = "ok"
        return result
