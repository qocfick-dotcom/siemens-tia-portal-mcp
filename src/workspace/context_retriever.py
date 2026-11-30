import os
import re
from typing import Any, Dict, List, Tuple

from src.workspace.project_index import ProjectIndexStore, ProjectIndexer


_STOP_WORDS = {
    "the", "and", "for", "with", "from", "into", "this", "that", "请", "帮我", "一下", "这个", "那个",
    "检查", "分析", "修复", "修改", "新增", "创建", "读取", "看看", "问题", "bug", "程序", "逻辑",
}


class ContextRetriever:
    """Lightweight retriever over .agent_index/project_index.json with incremental budgeted context."""

    def __init__(self, workspace_dir: str):
        self.workspace_dir = os.path.abspath(str(workspace_dir or ""))
        self.store = ProjectIndexStore(self.workspace_dir)
        self.indexer = ProjectIndexer(self.workspace_dir)

    def build_prompt_context(self, query: str, max_chars: int = 5000) -> str:
        data = self.retrieve_incremental(query, token_budget=3000, max_blocks=10)
        if not data.get("available"):
            reason = str(data.get("reason") or "project_index_not_found")
            return (
                "【结构化检索上下文】\n"
                f"查询: {str(query or '').strip()}\n"
                f"检索状态: unavailable | reason={reason}\n"
                "建议: 先同步/重建项目索引，再继续 read 目标块。\n"
            )

        lines = [
            "【结构化检索上下文】",
            f"查询: {str(query or '').strip()}",
            f"索引时间: {str(data.get('index_generated_at') or 'unknown')}",
            f"检索摘要: {str(data.get('summary') or '')}",
        ]

        packs = data.get("context_packs") or []
        if packs:
            lines.append("候选 PLC 块:")
            for i, pack in enumerate(packs, start=1):
                blk = pack.get("block") or {}
                name = str(blk.get("name") or "")
                btype = str(blk.get("type") or "")
                folder = str(blk.get("folder") or "")
                score = pack.get("score", 0)
                reason = ", ".join(pack.get("match_reasons") or [])
                lines.append(f"{i}. [{btype}] {name} ({folder}) score={score} reason={reason}")

                interfaces = pack.get("interfaces") or []
                if interfaces:
                    sample = interfaces[:4]
                    formatted = ", ".join([f"{x.get('path')}:{x.get('datatype')}" for x in sample])
                    lines.append(f"   接口: {formatted}")

                networks = pack.get("networks") or []
                if networks:
                    nums = [str(x.get("network")) for x in networks[:6]]
                    lines.append("   网络: N" + "/N".join(nums))
        else:
            lines.append("未命中明确候选块，请先 read 目标块。")

        hmi = data.get("hmi") or {}
        if hmi.get("summary_path"):
            lines.append(f"HMI摘要: {hmi.get('summary_path')} (chars={hmi.get('summary_chars')})")

        text = "\n".join(lines) + "\n"
        if len(text) > max_chars:
            text = text[: max(800, max_chars - 40)] + "\n...(检索上下文已截断)...\n"
        return text

    def retrieve(self, query: str, max_blocks: int = 8, max_interfaces_per_block: int = 8, max_networks_per_block: int = 6) -> Dict[str, Any]:
        index = self.store.load()
        if not index:
            index = self.indexer.build()
        if not index:
            return {
                "available": False,
                "reason": "project_index_not_found",
                "fallback_suggestion": "rebuild_project_index",
                "query": str(query or ""),
                "next_best_action": "read target block directly",
            }

        keywords = self._extract_keywords(query)
        scored_blocks = self._score_blocks(index.get("blocks") or [], keywords)
        top_blocks = [item for _, item in scored_blocks[:max_blocks]]
        block_names = {str(item.get("name") or "") for item in top_blocks}

        interfaces_by_block: Dict[str, List[Dict[str, Any]]] = {name: [] for name in block_names}
        for item in index.get("interfaces") or []:
            block = str(item.get("block") or "")
            if block not in block_names:
                continue
            if len(interfaces_by_block.setdefault(block, [])) >= max_interfaces_per_block:
                continue
            interfaces_by_block[block].append(item)

        networks_by_block: Dict[str, List[Dict[str, Any]]] = {name: [] for name in block_names}
        for item in index.get("networks") or []:
            block = str(item.get("block") or "")
            if block not in block_names:
                continue
            if len(networks_by_block.setdefault(block, [])) >= max_networks_per_block:
                continue
            networks_by_block[block].append(item)

        return {
            "available": True,
            "query": str(query or ""),
            "keywords": keywords,
            "index_generated_at": index.get("generated_at"),
            "counts": index.get("counts") or {},
            "blocks": top_blocks,
            "interfaces_by_block": interfaces_by_block,
            "networks_by_block": networks_by_block,
            "hmi": index.get("hmi") or {},
            "summary": self._build_summary(top_blocks, index.get("hmi") or {}),
            "retrieved_at": self._now(),
        }

    def retrieve_incremental(self, query: str, token_budget: int = 3000, max_blocks: int = 10) -> Dict[str, Any]:
        result = self.retrieve(query, max_blocks=max_blocks)
        if not result.get("available"):
            return result

        budget_left = max(500, int(token_budget or 3000))
        packs: List[Dict[str, Any]] = []
        for blk in result.get("blocks") or []:
            name = str(blk.get("name") or "")
            interfaces = (result.get("interfaces_by_block") or {}).get(name, [])[:6]
            networks = (result.get("networks_by_block") or {}).get(name, [])[:4]
            est = self._estimate_tokens_for_pack(blk, interfaces, networks)
            if est > budget_left and packs:
                continue
            packs.append({
                "block": blk,
                "interfaces": interfaces,
                "networks": networks,
                "estimated_tokens": est,
                "score": blk.get("score", 0),
                "match_reasons": blk.get("match_reasons", []),
            })
            budget_left -= est
            if budget_left <= 300:
                break

        result["context_packs"] = packs
        result["token_budget"] = token_budget
        result["token_budget_left"] = max(0, budget_left)
        result["summary"] = result.get("summary") or self._build_summary([p.get("block") for p in packs if p.get("block")], result.get("hmi") or {})
        return result

    def _build_summary(self, blocks: List[Dict[str, Any]], hmi: Dict[str, Any]) -> str:
        names = [str(b.get("name") or "") for b in blocks if b]
        parts = []
        if names:
            parts.append("候选块=" + ", ".join(names[:5]))
        if hmi.get("summary_path"):
            parts.append(f"HMI={hmi.get('summary_path')}")
        return " | ".join(parts) if parts else "未命中明确候选块"

    def _now(self) -> str:
        from datetime import datetime
        return datetime.now().isoformat(timespec="seconds")

    def _estimate_tokens_for_pack(self, block: Dict[str, Any], interfaces: List[Dict[str, Any]], networks: List[Dict[str, Any]]) -> int:
        size = len(str(block.get("name") or "")) + len(str(block.get("folder") or ""))
        size += sum(len(str(i.get("path") or "")) + len(str(i.get("datatype") or "")) for i in interfaces)
        size += sum(30 + len(str(n.get("title") or "")) for n in networks)
        return max(120, size // 3)

    def _extract_keywords(self, query: str) -> List[str]:
        raw = str(query or "")
        tokens = re.findall(r'[A-Za-z_][A-Za-z0-9_]*|\d+|[\u4e00-\u9fff]{2,}', raw)
        out: List[str] = []
        seen = set()
        for token in tokens:
            t = token.strip()
            if not t:
                continue
            if t.lower() in _STOP_WORDS or t in _STOP_WORDS:
                continue
            if len(t) > 40:
                continue
            key = t.lower()
            if key in seen:
                continue
            seen.add(key)
            out.append(t)
        return out[:20]

    def _score_blocks(self, blocks: List[Dict[str, Any]], keywords: List[str]) -> List[Tuple[int, Dict[str, Any]]]:
        scored: List[Tuple[int, Dict[str, Any]]] = []
        lowered_keywords = [str(k).lower() for k in keywords if str(k).strip()]
        for block in blocks:
            name = str(block.get("name") or "")
            folder = str(block.get("folder") or "")
            block_type = str(block.get("type") or "")
            path = str(block.get("path") or "")
            index_keywords = [str(k).lower() for k in (block.get("keywords") or [])]
            haystack = f"{name} {folder} {block_type} {path} {' '.join(index_keywords)}".lower()
            score = 0
            reasons: List[str] = []
            for kw in lowered_keywords:
                if kw == name.lower():
                    score += 20
                    reasons.append(f"name_exact:{kw}")
                elif kw in name.lower():
                    score += 12
                    reasons.append(f"name_contains:{kw}")
                elif kw in folder.lower():
                    score += 6
                    reasons.append(f"folder_contains:{kw}")
                elif kw in block_type.lower():
                    score += 5
                    reasons.append(f"type_contains:{kw}")
                elif kw in path.lower():
                    score += 4
                    reasons.append(f"path_contains:{kw}")
                elif kw in index_keywords:
                    score += 8
                    reasons.append(f"index_keyword:{kw}")
                elif kw in haystack:
                    score += 3
                    reasons.append(f"haystack:{kw}")
            if not lowered_keywords and name:
                score = 1
                reasons.append("default_candidate")
            if score > 0:
                item = dict(block)
                item["score"] = score
                item["match_reasons"] = reasons[:6]
                scored.append((score, item))
        scored.sort(key=lambda x: (-x[0], str(x[1].get("name") or "").lower()))
        return scored
