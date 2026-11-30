"""Incremental VCI mapping connect (TIA UI Connect equivalent) for Openness-imported blocks."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT_FOLDER_STRIP = {
    "程序块",
    "Program blocks",
    "BlockGroup",
    "PLC 数据类型",
    "PLC data types",
    "PlcTypes",
    "TypeGroup",
    "PLC 变量",
    "PLC tags",
    "PlcTagTableGroup",
    "TagTableGroup",
}

SKIP_BLOCK_NAMES = {
    "LCCF_typeDiagnostics",
    "LCCF_typeEnetAdaptConfig",
    "LCCF_typeEnetAdaptData",
}


def _normalize_group_path(group_path: str) -> str:
    parts = [p for p in str(group_path or "").replace("\\", "/").split("/") if p]
    if parts and parts[0] in ROOT_FOLDER_STRIP:
        parts = parts[1:]
    return "/".join(parts)


def _block_extension(block) -> str:
    lang = str(getattr(block, "ProgrammingLanguage", "") or "").upper()
    return ".scl" if "SCL" in lang else ".xml"


def workspace_plc_prefix(vci_root: Path) -> str:
    """Disk folder that holds 程序块 / PLC tags. Standard projects use PLC; 1200 twins may use PLC_<name>."""
    root = Path(vci_root)
    if (root / "PLC").is_dir():
        return "PLC"
    hits: List[str] = []
    try:
        children = list(root.iterdir())
    except OSError:
        return "PLC"
    for child in children:
        if not child.is_dir() or child.name.startswith("."):
            continue
        if (child / "程序块").is_dir() or (child / "Program blocks").is_dir():
            hits.append(child.name)
    if not hits:
        return "PLC"
    for name in hits:
        if name.upper().startswith("PLC"):
            return name
    return hits[0]


def _plc_search_roots(vci_root: Path) -> List[Path]:
    prefix = workspace_plc_prefix(vci_root)
    candidate = Path(vci_root) / prefix
    if candidate.is_dir():
        return [candidate]
    return [Path(vci_root)]


def _rel_block(group_path: str, name: str, ext: str, tree_prefix: str = "PLC") -> str:
    gp = _normalize_group_path(group_path).replace("/", "\\").strip("\\")
    if gp:
        return f"\\{tree_prefix}\\程序块\\{gp}\\{name}{ext}"
    return f"\\{tree_prefix}\\程序块\\{name}{ext}"


def _rel_type(group_path: str, name: str, tree_prefix: str = "PLC") -> str:
    gp = _normalize_group_path(group_path).replace("/", "\\").strip("\\")
    if gp:
        return f"\\{tree_prefix}\\PLC 数据类型\\{gp}\\{name}.xml"
    return f"\\{tree_prefix}\\PLC 数据类型\\{name}.xml"


def _rel_tag(group_path: str, name: str, tree_prefix: str = "PLC") -> str:
    gp = _normalize_group_path(group_path).replace("/", "\\").strip("\\")
    if gp:
        return f"\\{tree_prefix}\\PLC 变量\\{gp}\\{name}.xml"
    return f"\\{tree_prefix}\\PLC 变量\\{name}.xml"


def _disk_vci_path(vci_root: Path, local_file: Path) -> str:
    rel = local_file.relative_to(vci_root)
    return "\\" + str(rel).replace("/", "\\")


def _strip_workspace_root(path: str, vci_root: Path) -> str:
    raw = str(path or "").replace("/", "\\").strip()
    stripped = raw.lstrip("\\")
    root = str(Path(vci_root).resolve()).replace("/", "\\").rstrip("\\")
    if stripped.casefold().startswith(root.casefold() + "\\"):
        stripped = stripped[len(root) + 1 :]
    elif stripped.casefold() == root.casefold():
        stripped = ""
    return "\\" + stripped.strip("\\") if stripped else "\\"


def _path_tail_key(path: str) -> str:
    parts = [p for p in str(path or "").replace("/", "\\").strip("\\").split("\\") if p]
    if parts and parts[0].upper().startswith("PLC"):
        parts = parts[1:]
    return "\\".join(parts).casefold()


def vci_paths_equivalent(left: str, right: str, vci_root: Path) -> bool:
    """True when two VCI paths name the same workspace file (PLC vs PLC_OPxx, absolute vs relative)."""
    a = _strip_workspace_root(left, vci_root)
    b = _strip_workspace_root(right, vci_root)
    if a.replace("/", "\\").casefold() == b.replace("/", "\\").casefold():
        return True
    return _path_tail_key(a) == _path_tail_key(b) and _path_tail_key(a) != ""


def _engineering_key(obj: object) -> str:
    name = str(getattr(obj, "Name", "") or "").strip()
    kind = type(obj).__name__
    return f"{kind}::{name}"


def _find_local_file_for_name(vci_root: Path, name: str) -> Optional[Path]:
    hits: List[Path] = []
    for plc_root in _plc_search_roots(vci_root):
        for ext in (".scl", ".xml"):
            hits.extend(plc_root.rglob(f"{name}{ext}"))
    if not hits:
        return None
    if len(hits) == 1:
        return hits[0]
    block_hits = [p for p in hits if "程序块" in p.parts or "Program blocks" in p.parts]
    return block_hits[0] if block_hits else hits[0]


def _get_workspace(vci, name: str):
    for root in vci._vci_root_candidates():
        collection = vci._workspace_collection(root.get("object"))
        ws = vci._find_named(collection, name)
        if ws is not None:
            return ws, vci._workspace_mapping_collection(ws)
    raise RuntimeError(f"workspace not found: {name!r}")


def _mapped_project_keys(vci, workspace) -> set[str]:
    """Stable keys for already-mapped TIA objects. Do not use id(COM wrapper)."""
    seen: set[str] = set()
    mc = vci._workspace_mapping_collection(workspace)
    for mapping in vci._iter_collection(mc):
        try:
            linked = getattr(mapping, "EngineeringObject", None) or getattr(mapping, "LinkedProjectObject", None)
            if linked is not None:
                seen.add(_engineering_key(linked))
        except Exception:
            continue
    return seen


def _mapped_relative_paths(vci, workspace) -> set[str]:
    paths: set[str] = set()
    mc = vci._workspace_mapping_collection(workspace)
    for mapping in vci._iter_collection(mc):
        rel = vci._relative_workspace_path(mapping)
        if rel:
            paths.add(rel.replace("/", "\\"))
    return paths


def _collect_project_items(project_svc, vci_root: Path) -> List[Tuple[str, object, str]]:
    prefix = workspace_plc_prefix(vci_root)
    items: List[Tuple[str, object, str]] = []
    for block, group_path in project_svc._iter_blocks():
        name = str(getattr(block, "Name", "") or "").strip()
        if not name or name in SKIP_BLOCK_NAMES:
            continue
        items.append((name, block, _rel_block(group_path, name, _block_extension(block), prefix)))
    for plc_type, group_path in project_svc._iter_plc_types():
        name = str(getattr(plc_type, "Name", "") or "").strip()
        if name:
            items.append((name, plc_type, _rel_type(group_path, name, prefix)))
    for table, group_path in project_svc._iter_tag_tables():
        name = str(getattr(table, "Name", "") or "").strip()
        if name:
            items.append((name, table, _rel_tag(group_path, name, prefix)))
    return items


def _item_dict(name: str, obj: object, rel: str, vci_root: Path, *, source: str = "tia") -> Dict[str, Any]:
    local = vci_root / rel.lstrip("\\").replace("\\", "/")
    return {
        "name": name,
        "object": obj,
        "relative_path": rel,
        "local_path": str(local),
        "source": source,
    }


def _discover_unmapped(vci, workspace, project_svc, vci_root: Path, *, require_local_file: bool) -> List[Dict[str, Any]]:
    mapped_keys = _mapped_project_keys(vci, workspace)
    mapped_paths = {p.replace("/", "\\").casefold() for p in _mapped_relative_paths(vci, workspace)}
    pending: List[Dict[str, Any]] = []
    for name, obj, rel in _collect_project_items(project_svc, vci_root):
        if _engineering_key(obj) in mapped_keys:
            continue
        if rel.replace("/", "\\").casefold() in mapped_paths:
            continue
        local = vci_root / rel.lstrip("\\").replace("\\", "/")
        if require_local_file and not local.is_file():
            continue
        pending.append(_item_dict(name, obj, rel, vci_root))
    return pending


def _discover_disk_orphans(vci, workspace, project_svc, vci_root: Path) -> List[Dict[str, Any]]:
    mapped_paths = {p.replace("/", "\\").casefold() for p in _mapped_relative_paths(vci, workspace)}
    mapped_keys = _mapped_project_keys(vci, workspace)
    by_name = {name: (obj, rel) for name, obj, rel in _collect_project_items(project_svc, vci_root)}
    pending: List[Dict[str, Any]] = []
    for plc_root in _plc_search_roots(vci_root):
        for local in sorted(plc_root.rglob("*")):
            if not local.is_file() or local.suffix.lower() not in {".scl", ".xml"}:
                continue
            rel = _disk_vci_path(vci_root, local)
            if rel.replace("/", "\\").casefold() in mapped_paths:
                continue
            name = local.stem
            hit = by_name.get(name)
            if hit is None:
                continue
            obj, _tia_rel = hit
            if _engineering_key(obj) in mapped_keys:
                continue
            pending.append(_item_dict(name, obj, rel, vci_root, source="disk_orphan"))
    return pending


def _resolve_by_names(project_svc, names: List[str], vci_root: Path) -> Tuple[List[Dict[str, Any]], List[str]]:
    index = {name: (obj, rel) for name, obj, rel in _collect_project_items(project_svc, vci_root)}
    pending: List[Dict[str, Any]] = []
    missing: List[str] = []
    for name in names:
        hit = index.get(name)
        if hit is None:
            missing.append(name)
            continue
        obj, rel = hit
        local = vci_root / rel.lstrip("\\").replace("\\", "/")
        if not local.is_file():
            alt = _find_local_file_for_name(vci_root, name)
            if alt is not None:
                rel = _disk_vci_path(vci_root, alt)
        pending.append(_item_dict(name, obj, rel, vci_root))
    return pending, missing


def _resolve_by_paths(project_svc, paths: List[str], vci_root: Path) -> Tuple[List[Dict[str, Any]], List[str]]:
    pending: List[Dict[str, Any]] = []
    matched: set[str] = set()
    requested = list(paths)
    for name, obj, rel in _collect_project_items(project_svc, vci_root):
        for req in requested:
            if not vci_paths_equivalent(rel, req, vci_root):
                continue
            pending.append(_item_dict(name, obj, rel, vci_root))
            matched.add(req)
            break
    missing = [p for p in requested if p not in matched]
    return pending, missing


def _create_mapping(vci, mapping_collection, item: Dict[str, Any]):
    rel = item["relative_path"]
    obj = item["object"]
    try:
        ok, value, method = vci._create_named(mapping_collection, ["Create"], rel, obj)
    except Exception as exc:
        return False, f"{exc} (Create)", None
    if ok:
        return True, method, value
    err = value if isinstance(value, str) else str(value)
    return False, f"{err} ({method})", None


def _fix_mapping_path(vci, mapping, rel_path: str) -> Tuple[bool, str]:
    norm = vci._normalize_relative_workspace_path(rel_path)
    try:
        setattr(mapping, "RelativeWorkspacePath", norm)
        return True, norm
    except Exception as exc:
        return False, str(exc)


def _recreate_mapping(vci, mapping_collection, item: Dict[str, Any], old_mapping):
    ok_del, value_del, method_del = vci._delete_named(old_mapping)
    if not ok_del:
        err = value_del if isinstance(value_del, str) else str(value_del)
        return False, f"delete failed: {err} ({method_del})", None
    return _create_mapping(vci, mapping_collection, item)


def _refresh_mapping_status(vci, mapping) -> None:
    ok_status, status_svc, _ = vci._get_individual_status_service(mapping)
    if ok_status and status_svc is not None:
        try:
            status_svc.UpdateStatus()
        except Exception:
            pass


def _sync_mapping(vci, mapping, vci_root: Path, direction: str, *, force: bool = True) -> Tuple[bool, str]:
    ok, value, method = vci._sync_workspace_mapping(mapping, vci_root, direction=direction, force=force)
    if ok:
        return True, method
    msg = str(value)
    if "compare status of equal" in msg.lower():
        return True, "already_equal"
    return False, f"{msg} ({method})"


def _sync_item(vci, mapping, item: Dict[str, Any], vci_root: Path, *, pull: bool, push: bool) -> Tuple[bool, str, str]:
    if not pull and not push:
        return True, "skipped", "none"
    direction = "pull" if pull else "push"
    ok, detail = _sync_mapping(vci, mapping, vci_root, direction)
    if ok:
        return True, detail, direction
    if pull and ("inconsistent" in detail.lower() or "compile the block" in detail.lower()):
        local = Path(item.get("local_path", ""))
        if local.is_file():
            ok2, detail2 = _sync_mapping(vci, mapping, vci_root, "push")
            if ok2:
                return True, f"pull_failed_push_ok: {detail2}", "push"
    return False, detail, direction


def _public_result(entry: Dict[str, Any]) -> Dict[str, Any]:
    out = {k: v for k, v in entry.items() if k != "object"}
    return out


def run_vci_connect_blocks(
    vci,
    project_svc,
    *,
    workspace_name: str,
    vci_root: Path,
    discover_unmapped: bool = False,
    block_names: Optional[List[str]] = None,
    relative_paths: Optional[List[str]] = None,
    pull: bool = False,
    push: bool = False,
    require_local_file: bool = True,
    save_project: bool = True,
) -> Dict[str, Any]:
    if pull and push:
        raise ValueError("use either pull or push, not both")

    try:
        project = getattr(getattr(vci, "manager", None), "project", None)
        if project is not None:
            project.Save()
    except Exception:
        pass

    workspace, mc = _get_workspace(vci, workspace_name)
    discovery: Dict[str, Any] = {}

    if discover_unmapped:
        pending_tia = _discover_unmapped(vci, workspace, project_svc, vci_root, require_local_file=require_local_file)
        pending_disk = _discover_disk_orphans(vci, workspace, project_svc, vci_root)
        seen = {p["name"] for p in pending_tia}
        pending = pending_tia + [p for p in pending_disk if p["name"] not in seen]
        discovery = {
            "mode": "discover_unmapped",
            "count": len(pending),
            "names": [p["name"] for p in pending],
            "from_tia_path": [p["name"] for p in pending_tia],
            "from_disk_orphan": [p["name"] for p in pending_disk if p["name"] not in seen],
        }
    elif relative_paths:
        pending, missing = _resolve_by_paths(project_svc, relative_paths, vci_root)
        discovery = {"mode": "paths", "count": len(pending), "missing_paths": missing}
        if missing:
            return {
                "status": "failed",
                "workspace_name": workspace_name,
                "local_path": str(vci_root),
                "discovery": discovery,
                "error": f"paths not found in project: {missing}",
            }
    elif block_names:
        pending, missing = _resolve_by_names(project_svc, block_names, vci_root)
        discovery = {"mode": "block_names", "count": len(pending), "missing_blocks": missing}
        if missing and not pending:
            return {
                "status": "failed",
                "workspace_name": workspace_name,
                "local_path": str(vci_root),
                "discovery": discovery,
                "error": f"blocks not found in project: {missing}",
            }
    else:
        return {
            "status": "failed",
            "workspace_name": workspace_name,
            "local_path": str(vci_root),
            "error": "specify discover_unmapped, block_names, or relative_paths",
        }

    created = skipped = connect_failed = 0
    errors: List[str] = []
    results: List[Dict[str, Any]] = []

    for item in pending:
        obj = item["object"]
        rel = item["relative_path"]
        entry: Dict[str, Any] = {"name": item["name"], "relative_path": rel}
        try:
            existing = vci._find_mapping_for_project_object(workspace, obj)
        except Exception as exc:
            connect_failed += 1
            entry["connect"] = "failed"
            entry["error"] = str(exc)
            errors.append(f"{item['name']}: {exc}")
            results.append(entry)
            continue

        if existing is not None:
            mapping = existing
            cur_rel = vci._relative_workspace_path(mapping) or ""
            local = Path(item["local_path"])
            if local.is_file() and not vci_paths_equivalent(cur_rel, rel, vci_root):
                ok_fix, fix_detail = _fix_mapping_path(vci, mapping, rel)
                _refresh_mapping_status(vci, mapping)
                entry["connect"] = "path_fixed" if ok_fix else "path_fix_failed"
                entry["previous_path"] = cur_rel
                entry["fix_detail"] = fix_detail
                if not ok_fix:
                    connect_failed += 1
                    errors.append(f"{item['name']} path fix: {fix_detail}")
                    results.append(entry)
                    continue
            else:
                entry["connect"] = "already_mapped"
            skipped += 1
        else:
            ok_map, detail, mapping = _create_mapping(vci, mc, item)
            if ok_map and mapping is not None:
                created += 1
                entry["connect"] = "created"
                entry["method"] = detail
            else:
                connect_failed += 1
                entry["connect"] = "failed"
                entry["error"] = detail
                errors.append(f"{item['name']} ({rel}): {detail}")
                results.append(entry)
                continue

        if pull or push:
            ok_sync, sync_detail, direction = _sync_item(vci, mapping, item, vci_root, pull=pull, push=push)
            if not ok_sync and (
                "workspacefilemissing" in sync_detail.lower()
                or "the file is deleted" in sync_detail.lower()
            ):
                ok_re, re_detail, new_mapping = _recreate_mapping(vci, mc, item, mapping)
                if ok_re and new_mapping is not None:
                    mapping = new_mapping
                    created += 1
                    entry["connect"] = "recreated"
                    entry["recreate_detail"] = re_detail
                    ok_sync, sync_detail, direction = _sync_item(vci, mapping, item, vci_root, pull=pull, push=push)
            entry["sync"] = direction
            entry["sync_ok"] = ok_sync
            entry["sync_detail"] = sync_detail
            if not ok_sync:
                errors.append(f"{item['name']} sync {direction}: {sync_detail}")

        results.append(entry)

    saved = False
    save_error = ""
    if save_project:
        try:
            vci.manager.project.Save()
            saved = True
        except Exception as exc:
            save_error = str(exc)

    sync_ok = all(r.get("sync_ok", True) for r in results if "sync_ok" in r)
    overall_ok = connect_failed == 0 and sync_ok
    status = "ok" if overall_ok else ("partial" if created or skipped else "failed")

    return {
        "status": status,
        "workspace_name": workspace_name,
        "local_path": str(vci_root),
        "discovery": discovery,
        "created": created,
        "skipped_existing": skipped,
        "failed": connect_failed,
        "errors": errors,
        "results": results,
        "saved": saved,
        "save_error": save_error,
    }
