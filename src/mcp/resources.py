from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional

from .experience import build_experience_candidates


@dataclass(frozen=True)
class ResourceDoc:
    uri: str
    title: str
    description: str
    path: Optional[Path]


class SuperPLCResources:
    def __init__(self, root: Path) -> None:
        self.root = root

    def iter_docs(self) -> List[ResourceDoc]:
        items = [
            ("resource://superplc/openness-global-memory", "openness-global-memory", "Openness reference memory", self.root / "Antigravity_Workspace" / "Global_Memory.md"),
            ("resource://superplc/agent-project-index", "agent-project-index", "Workspace project index", self.root / "Antigravity_Workspace" / ".agent_index" / "project_index.json"),
            ("resource://superplc/agent-blocks", "agent-blocks", "Workspace block index", self.root / "Antigravity_Workspace" / ".agent_index" / "blocks.json"),
            ("resource://superplc/agent-interfaces", "agent-interfaces", "Workspace interface index", self.root / "Antigravity_Workspace" / ".agent_index" / "interfaces.json"),
            ("resource://superplc/agent-networks", "agent-networks", "Workspace network index", self.root / "Antigravity_Workspace" / ".agent_index" / "networks.json"),
            ("resource://superplc/agent-hmi", "agent-hmi", "Workspace HMI index", self.root / "Antigravity_Workspace" / ".agent_index" / "hmi.json"),
        ]
        docs = [ResourceDoc(uri=u, title=t, description=d, path=p) for u, t, d, p in items if p.exists()]
        docs.extend(
            [
                ResourceDoc(
                    uri="resource://superplc/experience-candidates",
                    title="experience-candidates",
                    description="Bounded review-only candidates aggregated from structured MCP failures",
                    path=None,
                ),
                ResourceDoc(
                    uri="resource://superplc/experience-policy",
                    title="experience-policy",
                    description="Health, error-envelope, retention, and experience-promotion policy",
                    path=self.root / "docs" / "MCP_HEALTH_AND_EXPERIENCE.md",
                ),
            ]
        )
        return [doc for doc in docs if doc.path is None or doc.path.exists()]

    def read(self, uri: str) -> Optional[str]:
        if uri == "resource://superplc/experience-candidates":
            configured_dir = os.environ.get("SUPERPLC_EVENT_LOG_DIR", "").strip()
            log_dir = Path(configured_dir) if configured_dir else self.root / "logs"
            return json.dumps(
                build_experience_candidates(log_dir), ensure_ascii=False, indent=2
            )
        for doc in self.iter_docs():
            if doc.uri == uri and doc.path is not None:
                return doc.path.read_text(encoding="utf-8", errors="ignore")
        return None
