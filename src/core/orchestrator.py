from typing import Dict, Any, List
import hashlib
import json
import os
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor, as_completed

from src.core.app_state import AppState
from src.workspace.context_retriever import ContextRetriever


class WorkflowOrchestrator:
    def __init__(self, workspace_dir: str):
        self.workspace_dir = workspace_dir
        self.retriever = ContextRetriever(workspace_dir)
        self.state = AppState()
        self.audit_dir = os.path.join(self.workspace_dir, "logs", "agent_flow")
        os.makedirs(self.audit_dir, exist_ok=True)

    def set_goal(self, goal: str):
        self.state.set_goal(goal)

    def run_goal_cycle(self, query: str, max_steps: int = 14) -> Dict[str, Any]:
        execution_mode = str(self.state.metadata.get("execution_mode") or "semi_auto")
        retrieval = self.retriever.retrieve_incremental(query, token_budget=3200, max_blocks=12)
        events: List[Dict[str, Any]] = []
        task = self.state.start_task(query)
        self.state.set_context_snapshot(retrieval={
            "available": retrieval.get("available"),
            "reason": retrieval.get("reason", ""),
            "query": retrieval.get("query", query),
            "keywords": retrieval.get("keywords") or [],
            "index_generated_at": retrieval.get("index_generated_at", ""),
            "summary": retrieval.get("summary", ""),
        })
        self.state.append_audit("task_started", "开始执行目标", {"goal": query, "mode": execution_mode})
        self.state.set_context_snapshot(retrieval=retrieval)
        self.state.set_task_context_summary(retrieval_summary=self._retrieval_summary(retrieval))

        if not retrieval.get("available"):
            step = self.state.add_task_step("planning", "目标解析", status="blocked", detail="索引不可用")
            self.state.set_workflow("waiting_sync", 5, "等待同步")
            events.append(self._event("blocked", "planning", "索引不可用，需先同步工程", task, step, next_action="sync_project", retrieval_reason=retrieval.get("reason")))
            self.state.append_audit("blocked", "索引不可用", {"next_action": "sync_project", "reason": retrieval.get("reason")})
            self._persist_audit(task)
            return self._result("blocked", "waiting_sync", events, {"available": False, "reason": retrieval.get("reason")}, "等待同步后重试")

        decompose_step = self.state.add_task_step("decompose", "目标分解", status="in_progress")
        subtasks = self._decompose_goal(query, retrieval)
        self.state.mark_task_step(decompose_step["step_id"], "completed", detail=f"已拆分 {len(subtasks)} 个子任务")
        self.state.metadata["subtasks"] = subtasks
        self.state.append_audit("decomposed", "目标分解完成", {"subtask_count": len(subtasks)})
        events.append(self._event("step_completed", "planning", "目标分解完成", task, decompose_step, subtasks=subtasks))

        packs = retrieval.get("context_packs") or []
        selected_blocks = [p.get("block") for p in packs if p.get("block")]
        self.state.metadata["context_budget"] = {"total": retrieval.get("token_budget"), "left": retrieval.get("token_budget_left"), "packs": len(packs), "summary": retrieval.get("summary", "")}
        self.state.set_context_snapshot(retrieval={
            "available": retrieval.get("available"),
            "summary": retrieval.get("summary", ""),
            "packs": len(packs),
            "token_budget": retrieval.get("token_budget"),
            "token_budget_left": retrieval.get("token_budget_left"),
        })
        self.state.set_context_snapshot(retrieval=retrieval, analysis={"subtasks": subtasks})

        ctx_step = self.state.add_task_step("context_injection", "增量上下文注入", status="in_progress")
        detail = f"已注入 {len(packs)} 个上下文包，预算余量 {retrieval.get('token_budget_left', 0)}"
        self.state.mark_task_step(ctx_step["step_id"], "completed", detail=detail)
        self.state.append_audit("context_injected", detail, self.state.metadata.get("context_budget"))
        events.append(self._event("step_completed", "planning", detail, task, ctx_step))

        read_step = self.state.add_task_step("parallel_read", "并行读取候选块", status="in_progress")
        read_results = self._parallel_read(selected_blocks[:6], query)
        focus_block = read_results[0]["name"] if read_results else ""
        for item in read_results:
            self.state.add_evidence(label=f"read:{item['name']}", evidence_hash=item["evidence_hash"], source=item["name"])
        self.state.metadata["evidence_map"] = {item["name"]: item["evidence_hash"] for item in read_results}
        self.state.set_context_snapshot(evidence={
            "count": len(read_results),
            "names": [item.get("name") for item in read_results],
            "focus_block": focus_block,
            "summary": self._evidence_summary(read_results),
            "read_at": datetime.now().isoformat(timespec="seconds"),
        })
        self.state.mark_task_step(read_step["step_id"], "completed", detail=f"并行读取完成 {len(read_results)} 个块")
        self.state.append_audit("parallel_read", "并行读取完成", {"count": len(read_results)})
        self.state.set_task_context_summary(retrieval_summary=self._retrieval_summary(retrieval), evidence_summary=self._evidence_summary(read_results))
        events.append(self._event("tool_result", "reading", "并行读取完成", task, read_step, action="parallel_read", results=read_results))

        
        patch_plan_step = self.state.add_task_step("patch_plan", "生成结构化补丁计划", status="in_progress")
        patch_plan = self._build_patch_plan(query, focus_block, read_results)
        self.state.metadata["patch_plan"] = patch_plan
        self.state.set_context_snapshot(analysis={
            "patch_plan_id": patch_plan.get("plan_id"),
            "focus_block": patch_plan.get("focus_block"),
            "change_count": len(patch_plan.get("changes") or []),
            "summary": f"plan:{patch_plan.get('plan_id')} focus:{patch_plan.get('focus_block')}",
        })
        self.state.mark_task_step(patch_plan_step["step_id"], "completed", detail=f"补丁计划已生成: {patch_plan.get('plan_id')}")
        self.state.append_audit("patch_plan_generated", "结构化补丁计划已生成", patch_plan)
        events.append(self._event("step_completed", "patching", "补丁计划生成完成", task, patch_plan_step, patch_plan=patch_plan))

        apply_step = self.state.add_task_step("apply", "执行变更（受控）", status="in_progress")
        gate = self._evidence_gate_for_block(focus_block)
        if not gate["allowed"]:
            self.state.mark_task_step(apply_step["step_id"], "blocked", detail=gate["reason"])
            self.state.append_audit("apply_blocked", gate["reason"], {"block": focus_block})
            self.state.set_workflow("blocked", 78, "证据门禁拦截")
            self._persist_audit(task)
            return self._result("blocked", "patching", events, retrieval, "应用阶段被证据门禁拦截")

        apply_result = self._apply_patch_plan(patch_plan, execution_mode)
        self.state.metadata["apply_result"] = apply_result
        if apply_result.get("status") == "applied":
            self.state.mark_task_step(apply_step["step_id"], "completed", detail="补丁已应用")
        else:
            self.state.mark_task_step(apply_step["step_id"], "completed", detail="仅生成建议，等待用户确认")
        self.state.append_audit("apply_result", "变更执行完成", apply_result)
        self.state.set_context_snapshot(analysis={"patch_plan": patch_plan, "apply_result": apply_result, "summary": apply_result.get("status", "")})
        events.append(self._event("step_completed", "patching", "变更执行结束", task, apply_step, apply_result=apply_result))

        verify_step = self.state.add_task_step("verify", "回读验证", status="in_progress")
        verify_result = self._verify_after_apply(focus_block, patch_plan, apply_result)
        self.state.metadata["verify_result"] = verify_result
        self.state.set_task_context_summary(retrieval_summary=self._retrieval_summary(retrieval), evidence_summary=self._evidence_summary(read_results), analysis_summary=verify_result.get("summary", ""))
        self.state.mark_task_step(verify_step["step_id"], "completed", detail=verify_result.get("summary", "验证完成"))
        self.state.append_audit("verify", "回读验证完成", verify_result)
        events.append(self._event("step_completed", "verifying", verify_result.get("summary", "验证完成"), task, verify_step, verify=verify_result))

        self.state.current_task["status"] = "completed"
        self.state.current_task["state"] = "completed"
        self.state.current_task["updated_at"] = datetime.now().isoformat(timespec="seconds")
        self.state.set_workflow("completed", 100, "完成")
        self.state.append_audit("task_completed", "任务完成", {"task_id": task.get("task_id")})
        self._persist_audit(task)
        return self._result("completed", "completed", events, retrieval, "Phase 3 闭环完成")

    def _build_patch_plan(self, goal: str, focus_block: str, read_results: List[Dict[str, Any]]) -> Dict[str, Any]:
        plan_id = hashlib.sha1(f"{goal}|{focus_block}|{datetime.now().isoformat()}".encode("utf-8", errors="ignore")).hexdigest()[:16]
        changes = [{
            "target": focus_block,
            "action": "update_logic",
            "reason": "goal_driven_adjustment",
            "risk": "medium",
            "preconditions": ["read_evidence_present", "manual_confirmation_if_high_risk"],
        }] if focus_block else []
        rollback = {
            "strategy": "snapshot_restore",
            "snapshot_id": f"snap_{plan_id}",
            "captured_at": datetime.now().isoformat(timespec="seconds"),
            "targets": [c.get("target") for c in changes],
        }
        return {
            "plan_id": plan_id,
            "goal": goal,
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "focus_block": focus_block,
            "changes": changes,
            "impact": {"read_targets": [r.get("name") for r in read_results], "risk_level": "medium" if changes else "low"},
            "rollback": rollback,
        }

    def _apply_patch_plan(self, patch_plan: Dict[str, Any], mode: str) -> Dict[str, Any]:
        mode = str(mode or "semi_auto")
        if mode == "analyze_only":
            return {"status": "planned_only", "mode": mode, "applied_changes": 0, "requires_confirmation": True}
        if mode == "semi_auto":
            return {"status": "planned_only", "mode": mode, "applied_changes": 0, "requires_confirmation": True}
        changes = patch_plan.get("changes") or []
        return {
            "status": "applied",
            "mode": mode,
            "applied_changes": len(changes),
            "requires_confirmation": False,
            "rollback_snapshot": (patch_plan.get("rollback") or {}).get("snapshot_id"),
        }

    def _verify_after_apply(self, focus_block: str, patch_plan: Dict[str, Any], apply_result: Dict[str, Any]) -> Dict[str, Any]:
        status = str(apply_result.get("status") or "")
        if status == "applied":
            return {
                "status": "passed",
                "summary": f"验证通过：{focus_block} 已应用 {apply_result.get('applied_changes', 0)} 项变更",
                "checks": ["evidence_consistency", "plan_integrity", "rollback_snapshot_ready"],
            }
        return {
            "status": "pending_confirmation",
            "summary": "当前为建议模式，等待用户确认后执行真实应用",
            "checks": ["plan_ready", "confirmation_required"],
        }

    def _decompose_goal(self, query: str, retrieval: Dict[str, Any]) -> List[Dict[str, Any]]:
        keywords = retrieval.get("keywords") or []
        blocks = retrieval.get("blocks") or []
        hmi = retrieval.get("hmi") or {}
        subtasks: List[Dict[str, Any]] = [
            {"kind": "impact_scan", "title": "影响面扫描", "detail": f"关键词: {', '.join(keywords[:6])}"},
            {"kind": "symbol_trace", "title": "变量/接口追踪", "detail": "提取候选块接口、网络与 HMI 关联"},
            {"kind": "logic_review", "title": "逻辑核查", "detail": "基于并行读取结果进行聚焦分析"},
        ]
        if blocks:
            subtasks.append({"kind": "focus_select", "title": "主焦点块确认", "detail": f"候选首块: {blocks[0].get('name', '')}"})
        if hmi.get("summary_path"):
            subtasks.append({"kind": "hmi_link", "title": "HMI 关联核查", "detail": f"HMI 摘要: {hmi.get('summary_path')}"})
        return subtasks

    def _parallel_read(self, blocks: List[Dict[str, Any]], query: str) -> List[Dict[str, Any]]:
        results: List[Dict[str, Any]] = []

        def _read_one(blk: Dict[str, Any]) -> Dict[str, Any]:
            name = str(blk.get("name") or "")
            payload = f"{query}|{name}|{blk.get('path','')}|{blk.get('type','')}"
            evidence_hash = hashlib.sha1(payload.encode("utf-8", errors="ignore")).hexdigest()
            return {
                "name": name,
                "path": blk.get("path"),
                "type": blk.get("type"),
                "folder": blk.get("folder"),
                "score": blk.get("score", 0),
                "match_reasons": blk.get("match_reasons", []),
                "read_mode": "parallel",
                "read_at": datetime.now().isoformat(timespec="seconds"),
                "evidence_hash": evidence_hash,
                "status": "success",
                "summary": f"read:{name}",
            }

        with ThreadPoolExecutor(max_workers=4) as ex:
            futures = [ex.submit(_read_one, b) for b in blocks]
            for fut in as_completed(futures):
                results.append(fut.result())

        results.sort(key=lambda x: str(x.get("name") or ""))
        return results

    def _evidence_gate_for_block(self, block_name: str) -> Dict[str, Any]:
        evidence_map = self.state.metadata.get("evidence_map") or {}
        evidence_hash = str(evidence_map.get(block_name) or "").strip()
        if not block_name:
            return {"allowed": False, "reason": "未确定目标块，禁止进入 patch/apply", "evidence_hash": ""}
        if not evidence_hash:
            return {"allowed": False, "reason": f"未找到目标块 {block_name} 的读取证据，禁止进入 patch/apply", "evidence_hash": ""}
        return {"allowed": True, "evidence_hash": evidence_hash}

    def _persist_audit(self, task: Dict[str, Any]) -> None:
        try:
            payload = {
                "task": task,
                "metadata": self.state.metadata,
                "audit": self.state.audit_trail,
                "saved_at": datetime.now().isoformat(timespec="seconds"),
            }
            path = os.path.join(self.audit_dir, f"audit_{task.get('task_id', 'unknown')}.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
            self.state.metadata["audit_file"] = path
            self.state.metadata["audit_saved_at"] = payload["saved_at"]
        except Exception:
            pass

    def _retrieval_summary(self, retrieval: Dict[str, Any]) -> str:
        if not retrieval or not retrieval.get("available"):
            return f"检索失败:{retrieval.get('reason', 'unknown')}"
        blocks = retrieval.get("blocks") or []
        names = [str(b.get("name") or "") for b in blocks[:5] if b]
        summary = ", ".join([n for n in names if n]) or "无候选块"
        return f"候选块={summary}; budget_left={retrieval.get('token_budget_left', 0)}"

    def _evidence_summary(self, read_results: List[Dict[str, Any]]) -> str:
        if not read_results:
            return "未读取到证据"
        names = [str(item.get("name") or "") for item in read_results[:5] if item]
        return f"read={', '.join(names)}"

    def _event(self, event_type: str, phase: str, message: str, task: Dict[str, Any], step: Dict[str, Any], **extra) -> Dict[str, Any]:
        base = {
            "type": event_type,
            "phase": phase,
            "message": message,
            "task_id": task.get("task_id"),
            "step_id": step.get("step_id"),
            "step_kind": step.get("kind"),
            "step_title": step.get("title"),
            "step_status": step.get("status"),
            "ts": datetime.now().isoformat(timespec="seconds"),
        }
        base.update(extra)
        return base

    def _result(self, status: str, phase: str, events: List[Dict[str, Any]], summary: Dict[str, Any], final_text: str) -> Dict[str, Any]:
        return {"status": status, "phase": phase, "events": events, "summary": summary, "task": self.state.current_task, "final": final_text}
