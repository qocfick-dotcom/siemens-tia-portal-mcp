from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, Iterable, List


FAILURE_EVENT_TYPES = {
    "tool.call.failed",
    "tool.call.timed_out",
    "tool.call.rejected",
    "tool.call.background_failed",
}


def _event_files(log_dir: Path) -> Iterable[Path]:
    current = Path(log_dir) / "mcp_events.jsonl"
    backups = sorted(
        current.parent.glob(f"{current.name}.*"),
        key=lambda path: path.name,
        reverse=True,
    )
    yield from backups
    if current.exists():
        yield current


def build_experience_candidates(
    log_dir: Path,
    *,
    minimum_distinct_events: int = 2,
    max_events: int = 50000,
    max_candidates: int = 100,
) -> Dict[str, Any]:
    """Build a bounded review queue; this never promotes or writes experience."""

    clusters: Dict[str, Dict[str, Any]] = defaultdict(
        lambda: {
            "tool": "",
            "error_code": "MCP.UNCLASSIFIED",
            "event_ids": set(),
            "occurrences": 0,
            "first_seen": "",
            "last_seen": "",
            "latest_message": "",
        }
    )
    scanned = 0
    invalid_lines = 0
    for path in _event_files(Path(log_dir)):
        try:
            handle = path.open("r", encoding="utf-8", errors="replace")
        except OSError:
            continue
        with handle:
            for line in handle:
                if scanned >= max_events:
                    break
                try:
                    event = json.loads(line)
                except Exception:
                    invalid_lines += 1
                    continue
                scanned += 1
                if event.get("event_type") not in FAILURE_EVENT_TYPES:
                    continue
                tool = str(event.get("tool") or "<unknown-tool>")
                error_code = str(event.get("error_code") or "MCP.UNCLASSIFIED")
                signature = f"{tool}|{error_code}"
                cluster = clusters[signature]
                cluster["tool"] = tool
                cluster["error_code"] = error_code
                cluster["occurrences"] += 1
                event_id = str(event.get("event_id") or "")
                if event_id:
                    cluster["event_ids"].add(event_id)
                timestamp = str(event.get("timestamp") or "")
                if timestamp and (not cluster["first_seen"] or timestamp < cluster["first_seen"]):
                    cluster["first_seen"] = timestamp
                if timestamp and (not cluster["last_seen"] or timestamp > cluster["last_seen"]):
                    cluster["last_seen"] = timestamp
                    cluster["latest_message"] = str(event.get("message") or "")[:500]
            if scanned >= max_events:
                break

    candidates: List[Dict[str, Any]] = []
    for signature, cluster in clusters.items():
        distinct_events = len(cluster.pop("event_ids"))
        candidates.append(
            {
                "signature": signature,
                **cluster,
                "distinct_events": distinct_events,
                "review_state": (
                    "review_ready"
                    if distinct_events >= max(1, int(minimum_distinct_events))
                    else "quarantined"
                ),
                "promotion_allowed": False,
                "required_before_promotion": [
                    "reproduce_or_confirm_independent_sessions",
                    "classify_scope_and_root_cause",
                    "add_regression_test",
                    "assign_owner_and_expiry",
                ],
            }
        )
    candidates.sort(
        key=lambda item: (
            item["review_state"] != "review_ready",
            -int(item["distinct_events"]),
            -int(item["occurrences"]),
            item["signature"],
        )
    )
    candidates = candidates[: max(0, int(max_candidates))]
    return {
        "schema_version": 1,
        "policy": {
            "mode": "review_only",
            "automatic_promotion": False,
            "minimum_distinct_events": max(1, int(minimum_distinct_events)),
            "max_events_scanned": max_events,
            "max_candidates_returned": max_candidates,
        },
        "summary": {
            "events_scanned": scanned,
            "invalid_lines": invalid_lines,
            "candidate_count": len(candidates),
            "review_ready_count": sum(
                item["review_state"] == "review_ready" for item in candidates
            ),
            "unclassified_count": sum(
                item["error_code"] == "MCP.UNCLASSIFIED" for item in candidates
            ),
        },
        "candidates": candidates,
    }
