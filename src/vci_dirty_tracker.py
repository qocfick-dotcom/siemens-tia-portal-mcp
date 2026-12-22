"""Local dirty-file tracking for a VCI workspace.

Problem: comparing every mapping through Openness costs ~0.33 s per object
(UpdateStatus + GetStatus); a 247-object workspace spends ~60-80 s just to learn
that nearly everything is Equal.

Idea: keep a baseline of files known to be in sync with the TIA project
(size, mtime_ns, sha1). A local scan (milliseconds) then yields the files that
changed since, and only those are handed to VCI.

Baseline rules (conservative; a wrong "clean" would silently skip a push):
- An entry is recorded only for a file VCI reported Equal, or that was pushed /
  pulled successfully AND the project was saved/committed.
- size+mtime equal -> clean. Otherwise the sha1 decides, so touch-only changes
  (editor re-save, copy) are not reported as dirty.
- No/foreign/corrupt baseline -> callers fall back to a full compare.
"""
from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime
from pathlib import Path
from typing import Dict, Iterable, List, Optional

BASELINE_VERSION = 1
BASELINE_RELATIVE = Path("reports") / "vci_file_baseline.json"
TRACKED_SUFFIXES = {".scl", ".xml", ".db", ".udt", ".awl"}
EXCLUDED_TOP_DIRS = {"backups", "reports"}


def normalize_rel(rel: str) -> str:
    """Canonical VCI relative path: leading backslash, backslash separators."""
    text = str(rel or "").strip().replace("/", "\\").lstrip("\\")
    return "\\" + text


def _key(rel: str) -> str:
    return normalize_rel(rel).casefold()


def _sha1(path: Path) -> str:
    digest = hashlib.sha1()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 16), b""):
            digest.update(chunk)
    return digest.hexdigest()


def scan_workspace(root: Path) -> Dict[str, Dict[str, object]]:
    """Fast stat-only scan of tracked files below root (no hashing)."""
    root = Path(root)
    found: Dict[str, Dict[str, object]] = {}
    if not root.is_dir():
        return found

    def walk(directory: str, depth: int) -> None:
        try:
            entries = list(os.scandir(directory))
        except OSError:
            return
        for entry in entries:
            name = entry.name
            if entry.is_dir(follow_symlinks=False):
                if depth == 0 and (name.casefold() in EXCLUDED_TOP_DIRS or name.startswith((".", "_"))):
                    continue
                walk(entry.path, depth + 1)
            elif (
                depth > 0  # root-level files are TIA's own (e.g. Vci.db), never mapped objects
                and entry.is_file(follow_symlinks=False)
                and os.path.splitext(name)[1].casefold() in TRACKED_SUFFIXES
            ):
                stat = entry.stat()
                rel = normalize_rel(os.path.relpath(entry.path, root))
                found[rel.casefold()] = {"rel": rel, "size": stat.st_size, "mtime_ns": stat.st_mtime_ns}

    walk(str(root), 0)
    return found


class DirtyTracker:
    def __init__(self, root: Path | str) -> None:
        self.root = Path(root)
        self.path = self.root / BASELINE_RELATIVE

    # -------------------------------------------------------------- storage
    def load(self) -> Optional[Dict[str, object]]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict) or data.get("version") != BASELINE_VERSION:
            return None
        if str(data.get("root", "")).casefold() != str(self.root.resolve()).casefold():
            return None  # copied from another workspace (e.g. after cloning a station)
        if not isinstance(data.get("files"), dict):
            return None
        return data

    def _save(self, files: Dict[str, Dict[str, object]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": BASELINE_VERSION,
            "root": str(self.root.resolve()),
            "updated_at": datetime.now().isoformat(timespec="seconds"),
            "file_count": len(files),
            "files": files,
        }
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, self.path)

    # ------------------------------------------------------------ operations
    def diff(self, *, refresh_baseline=True) -> Dict[str, object]:
        baseline = self.load()
        current = scan_workspace(self.root)
        if baseline is None:
            return {
                "baseline": False,
                "baseline_path": str(self.path),
                "scanned": len(current),
                "hint": "No baseline yet: run superplc_vci_compare_workspace once (Equal files seed the baseline).",
            }
        base_files: Dict[str, Dict[str, object]] = baseline["files"]  # type: ignore[assignment]
        changed: List[str] = []
        added: List[str] = []
        touched = 0
        refreshed = False
        for key, info in current.items():
            known = base_files.get(key)
            if known is None:
                added.append(info["rel"])  # type: ignore[arg-type]
                continue
            if known.get("size") == info["size"] and known.get("mtime_ns") == info["mtime_ns"]:
                continue
            try:
                digest = _sha1(self.root / str(info["rel"]).lstrip("\\"))
            except OSError:
                changed.append(info["rel"])  # type: ignore[arg-type]
                continue
            if digest == known.get("sha1"):
                touched += 1
                known["size"], known["mtime_ns"] = info["size"], info["mtime_ns"]
                refreshed = True
            else:
                changed.append(info["rel"])  # type: ignore[arg-type]
        removed = [str(v.get("rel")) for k, v in base_files.items() if k not in current]
        if refreshed and refresh_baseline:
            self._save(base_files)  # remember touch-only files so they are not re-hashed next time
        return {
            "baseline": True,
            "baseline_path": str(self.path),
            "baseline_updated_at": baseline.get("updated_at"),
            "scanned": len(current),
            "tracked": len(base_files),
            "changed": sorted(changed),
            "added": sorted(added),
            "removed": sorted(removed),
            "touched_only": touched,
            "dirty": sorted(changed + added),
        }

    def record(self, rels: Iterable[str]) -> int:
        """Mark files as in sync with the project (current content becomes the baseline)."""
        baseline = self.load()
        files: Dict[str, Dict[str, object]] = dict(baseline["files"]) if baseline else {}  # type: ignore[arg-type]
        count = 0
        for rel in rels:
            if not rel:
                continue
            rel_n = normalize_rel(rel)
            path = self.root / rel_n.lstrip("\\")
            try:
                stat = path.stat()
                files[_key(rel_n)] = {"rel": rel_n, "size": stat.st_size, "mtime_ns": stat.st_mtime_ns, "sha1": _sha1(path)}
            except OSError:
                files.pop(_key(rel_n), None)
            count += 1
        if count:
            self._save(files)
        return count

    def forget(self, rels: Iterable[str]) -> int:
        baseline = self.load()
        if baseline is None:
            return 0
        files: Dict[str, Dict[str, object]] = dict(baseline["files"])  # type: ignore[arg-type]
        removed = sum(1 for rel in rels if files.pop(_key(rel), None) is not None)
        if removed:
            self._save(files)
        return removed


def synced_paths(items: Iterable[Dict[str, object]], ok_statuses: Iterable[str]) -> List[str]:
    """Paths of report items whose state proves file == project."""
    statuses = set(ok_statuses)
    out = []
    for item in items:
        path = item.get("path") or item.get("relative_path")
        if not path:
            continue
        if item.get("status") in statuses or item.get("classification") == "equal":
            out.append(str(path))
    return out
