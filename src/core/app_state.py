from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional
import uuid
from datetime import datetime

from src.core.mcp_session import load_mcp_session, merge_connection, save_mcp_session


DEFAULT_CONNECTION: Dict[str, Any] = {
    "connected": False,
    "tia_process_name": "",
    "tia_pid": None,
    "project_name": "",
    "plc_name": "",
    "online": False,
}


@dataclass
class AppState:
    goal: str = ""
    project_summary: str = "未连接项目"
    workflow_state: str = "idle"
    progress: int = 0
    active_node: str = "无"
    evidence: List[str] = field(default_factory=list)
    diffs: List[str] = field(default_factory=list)
    logs: List[str] = field(default_factory=list)
    metadata: Dict[str, Any] = field(default_factory=dict)
    current_task: Dict[str, Any] = field(default_factory=dict)
    audit_trail: List[Dict[str, Any]] = field(default_factory=list)

    def __post_init__(self) -> None:
        stored = load_mcp_session()
        self.metadata.setdefault(
            "connection",
            merge_connection(dict(DEFAULT_CONNECTION), stored.get("connection")),
        )
        self.metadata.setdefault("goal_context", {})
        self.metadata.setdefault("workflow_view", {})
        self.metadata.setdefault("facts", {})

    def _connection(self) -> Dict[str, Any]:
        return self.metadata.setdefault("connection", dict(DEFAULT_CONNECTION))

    def set_connection(
        self,
        *,
        connected: bool = False,
        tia_process_name: str = "",
        tia_pid: Optional[int] = None,
        project_name: str = "",
        plc_name: str = "",
        online: bool = False,
    ) -> None:
        self._connection().update({
            "connected": bool(connected),
            "tia_process_name": str(tia_process_name or ""),
            "tia_pid": tia_pid,
            "project_name": str(project_name or ""),
            "plc_name": str(plc_name or ""),
            "online": bool(online),
        })
        if project_name:
            self.project_summary = str(project_name)
        save_mcp_session({"connection": self._connection()})

    def connection_snapshot(self) -> Dict[str, Any]:
        return dict(self._connection())

    def append_log(self, message: str) -> None:
        self.logs.append(str(message or ""))

    def set_goal(self, goal: str):
        self.goal = str(goal or "")
        self.metadata.setdefault("goal_context", {})["goal"] = self.goal

    def set_workflow(self, state: str, progress: int = 0, active_node: str = "无"):
        self.workflow_state = str(state or "idle")
        self.progress = int(progress or 0)
        self.active_node = str(active_node or "无")
        self.metadata.setdefault("workflow_view", {})
        self.metadata["workflow_view"].update({
            "state": self.workflow_state,
            "progress": self.progress,
            "active_node": self.active_node,
            "updated_at": datetime.now().isoformat(timespec="seconds"),
        })

    def set_context_snapshot(self, *, retrieval: Dict[str, Any] = None, evidence: Dict[str, Any] = None, analysis: Dict[str, Any] = None) -> None:
        snapshot = self.metadata.setdefault("context_snapshot", {})
        if retrieval is not None:
            snapshot["retrieval"] = retrieval
        if evidence is not None:
            snapshot["evidence"] = evidence
        if analysis is not None:
            snapshot["analysis"] = analysis
        snapshot["updated_at"] = datetime.now().isoformat(timespec="seconds")
        retrieval_summary = str(snapshot.get("retrieval", {}).get("summary") or "")
        evidence_summary = str(snapshot.get("evidence", {}).get("summary") or snapshot.get("evidence", {}).get("focus_block") or "")
        analysis_summary = str(snapshot.get("analysis", {}).get("patch_plan_id") or snapshot.get("analysis", {}).get("summary") or "")
        self.metadata["latest_context_summary"] = " | ".join([x for x in [retrieval_summary, evidence_summary, analysis_summary] if x])
        self.metadata["context_versions"] = {
            "retrieval_at": snapshot.get("retrieval", {}).get("retrieved_at", ""),
            "evidence_at": snapshot.get("evidence", {}).get("read_at", ""),
            "analysis_at": snapshot.get("analysis", {}).get("analyzed_at", ""),
        }

    def start_task(self, goal: str) -> Dict[str, Any]:
        task = {
            "task_id": uuid.uuid4().hex,
            "goal": str(goal or ""),
            "state": "planning",
            "status": "running",
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "updated_at": datetime.now().isoformat(timespec="seconds"),
            "steps": [],
            "evidence": [],
            "risks": [],
            "outputs": [],
            "context_summary": "",
            "retrieval_summary": "",
            "evidence_summary": "",
            "analysis_summary": "",
            "index_generated_at": "",
            "retrieval_version": 0,
        }
        self.current_task = task
        return task

    def set_task_context_summary(self, retrieval_summary: str = "", evidence_summary: str = "", analysis_summary: str = "") -> None:
        if not self.current_task:
            self.start_task(self.goal)
        self.current_task["retrieval_summary"] = str(retrieval_summary or "")
        self.current_task["evidence_summary"] = str(evidence_summary or "")
        self.current_task["analysis_summary"] = str(analysis_summary or "")
        pieces = [self.current_task["retrieval_summary"], self.current_task["evidence_summary"], self.current_task["analysis_summary"]]
        self.current_task["context_summary"] = " | ".join([p for p in pieces if p])
        self.current_task["updated_at"] = datetime.now().isoformat(timespec="seconds")

    def add_task_step(self, kind: str, title: str, status: str = "pending", detail: str = "") -> Dict[str, Any]:
        if not self.current_task:
            self.start_task(self.goal)
        step = {
            "step_id": uuid.uuid4().hex,
            "kind": str(kind or "generic"),
            "title": str(title or "未命名步骤"),
            "status": str(status or "pending"),
            "detail": str(detail or ""),
            "started_at": datetime.now().isoformat(timespec="seconds") if status == "in_progress" else "",
            "ended_at": "",
            "retry": 0,
            "tool": "",
            "input": "",
            "output": "",
        }
        self.current_task.setdefault("steps", []).append(step)
        self.current_task["updated_at"] = datetime.now().isoformat(timespec="seconds")
        return step

    def mark_task_step(self, step_id: str, status: str, detail: str = "", output: str = "") -> None:
        steps = self.current_task.get("steps", []) if self.current_task else []
        for step in steps:
            if step.get("step_id") != step_id:
                continue
            step["status"] = str(status or step.get("status") or "pending")
            if detail:
                step["detail"] = str(detail)
            if output:
                step["output"] = str(output)
            if step.get("status") in ("completed", "failed", "blocked", "cancelled"):
                step["ended_at"] = datetime.now().isoformat(timespec="seconds")
            self.current_task["updated_at"] = datetime.now().isoformat(timespec="seconds")
            return

    def add_evidence(self, label: str, evidence_hash: str = "", source: str = "") -> None:
        if not self.current_task:
            self.start_task(self.goal)
        item = {"label": str(label or ""), "hash": str(evidence_hash or ""), "source": str(source or "")}
        self.current_task.setdefault("evidence", []).append(item)
        self.evidence.append(str(label or ""))
        self.metadata.setdefault("evidence_index", []).append(item)
        self.metadata["last_evidence_update_at"] = datetime.now().isoformat(timespec="seconds")

    def add_context_fact(self, key: str, value: Any) -> None:
        self.metadata.setdefault("facts", {})[str(key or "")] = value

    def append_audit(self, event_type: str, detail: str, payload: Dict[str, Any] = None) -> None:
        evt = {
            "ts": datetime.now().isoformat(timespec="seconds"),
            "type": str(event_type or "event"),
            "detail": str(detail or ""),
            "payload": payload or {},
        }
        self.audit_trail.append(evt)
        if self.current_task:
            self.current_task.setdefault("audit", []).append(evt)
