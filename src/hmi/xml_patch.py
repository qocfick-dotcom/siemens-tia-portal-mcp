"""Offline Simatic ML XML patching for Classic HMI station rollout."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple


def normalize_station(station: str) -> str:
    raw = str(station or "").strip().upper().replace(" ", "")
    if not raw:
        raise ValueError("station is required")
    if raw.isdigit():
        return f"OP{raw}"
    if not raw.startswith("OP"):
        return f"OP{raw}"
    return raw


def build_station_replacements(
    from_station: str,
    to_station: str,
    *,
    from_screen: Optional[str] = None,
    to_screen: Optional[str] = None,
) -> List[Tuple[str, str]]:
    src = normalize_station(from_station)
    dst = normalize_station(to_station)
    pairs: List[Tuple[str, str]] = [
        (src, dst),
        (f"{src}_", f"{dst}_"),
        (f"{src}_Seq_DB", f"{dst}_Seq_DB"),
        (f"{src}_Steps", f"{dst}_Steps"),
    ]
    if from_screen and to_screen and from_screen != to_screen:
        pairs.append((from_screen, to_screen))
    # Longer keys first to avoid partial replacement issues.
    pairs.sort(key=lambda item: len(item[0]), reverse=True)
    deduped: List[Tuple[str, str]] = []
    seen = set()
    for old, new in pairs:
        if old in seen or old == new:
            continue
        seen.add(old)
        deduped.append((old, new))
    return deduped


def patch_text(content: str, replacements: Iterable[Tuple[str, str]]) -> str:
    out = content
    for old, new in replacements:
        out = out.replace(old, new)
    return out


def patch_files(
    paths: Iterable[Path],
    replacements: Iterable[Tuple[str, str]],
    *,
    output_suffix: str = "",
) -> Dict[str, Any]:
    rows: List[Dict[str, Any]] = []
    repl = list(replacements)
    for path in paths:
        src = Path(path)
        if not src.is_file():
            continue
        raw = src.read_bytes()
        for encoding in ("utf-8", "utf-8-sig", "utf-16", "utf-16-le", "gb18030"):
            try:
                text = raw.decode(encoding)
                break
            except Exception:
                text = None
        if text is None:
            rows.append({"path": str(src), "status": "skipped", "reason": "decode failed"})
            continue
        patched = patch_text(text, repl)
        if output_suffix:
            dst = src.with_name(f"{src.stem}{output_suffix}{src.suffix}")
        else:
            dst = src
        dst.write_text(patched, encoding="utf-8")
        rows.append(
            {
                "path": str(dst),
                "source": str(src),
                "status": "patched",
                "changed": patched != text,
            }
        )
    return {"status": "ok", "files": rows, "replacement_count": len(repl)}


def patch_directory(
    directory: Path,
    replacements: Iterable[Tuple[str, str]],
    *,
    glob: str = "*.xml",
    output_suffix: str = "_patched",
) -> Dict[str, Any]:
    directory = Path(directory)
    if not directory.is_dir():
        raise FileNotFoundError(f"directory not found: {directory}")
    files = sorted(directory.rglob(glob))
    work_dir = directory / "patched"
    work_dir.mkdir(parents=True, exist_ok=True)
    staged: List[Path] = []
    repl = list(replacements)
    for src in files:
        text = src.read_text(encoding="utf-8", errors="replace")
        patched = patch_text(text, repl)
        rel = src.relative_to(directory)
        dst = work_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(patched, encoding="utf-8")
        staged.append(dst)
    return {
        "status": "ok",
        "work_dir": str(work_dir),
        "files": [str(p) for p in staged],
        "replacement_count": len(repl),
    }


def sanitize_xml_name(value: str) -> str:
    return re.sub(r"[^\w\-. ]", "_", str(value or "").strip())
