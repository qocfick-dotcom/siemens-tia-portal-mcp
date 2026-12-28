from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, Tuple


@dataclass(frozen=True)
class ErrorDescriptor:
    code: str
    message: str
    category: str
    retryable: bool = False
    outcome: str = "no_side_effect"
    next_actions: Tuple[Dict[str, Any], ...] = field(default_factory=tuple)

    def to_dict(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "code": self.code,
            "message": self.message,
            "category": self.category,
            "retryable": self.retryable,
            "outcome": self.outcome,
        }
        if self.next_actions:
            payload["next_actions"] = [dict(item) for item in self.next_actions]
        return payload


class MCPError(Exception):
    code = "MCP.ERROR"
    category = "mcp"
    retryable = False
    outcome = "no_side_effect"
    next_actions: Tuple[Dict[str, Any], ...] = ()

    def descriptor(self) -> ErrorDescriptor:
        return ErrorDescriptor(
            code=self.code,
            message=str(self),
            category=self.category,
            retryable=self.retryable,
            outcome=self.outcome,
            next_actions=self.next_actions,
        )


class MCPValidationError(MCPError):
    code = "INPUT.INVALID"
    category = "validation"


class MCPConnectionError(MCPError):
    code = "PRECONDITION.NOT_CONNECTED"
    category = "precondition"
    next_actions = ({"tool": "superplc_status", "arguments": {}},)


_MUTATING_MARKERS = (
    "_transaction",
    "_apply",
    "_push",
    "_import",
    "_write",
    "_create",
    "_delete",
    "_replace",
    "_organize_folders",
    "_save_project",
    "_set_",
    "_plug_",
    "_compile",
    "_download",
    "_upload",
    "_open_project",
    "_close_project",
)


def is_mutating_tool(tool_name: str) -> bool:
    from src.mcp.webapi import WEB_CHANGES
    lowered = str(tool_name or "").lower()
    return lowered in WEB_CHANGES or any(marker in lowered for marker in _MUTATING_MARKERS)


def _descriptor(
    code: str,
    message: str,
    category: str,
    *,
    retryable: bool = False,
    outcome: str = "no_side_effect",
    next_actions: Iterable[Dict[str, Any]] = (),
) -> ErrorDescriptor:
    return ErrorDescriptor(
        code=code,
        message=str(message or "unknown error"),
        category=category,
        retryable=retryable,
        outcome=outcome,
        next_actions=tuple(dict(item) for item in next_actions),
    )


def classify_error(error: Any, *, tool_name: str = "") -> ErrorDescriptor:
    if isinstance(error, ErrorDescriptor):
        return error
    if isinstance(error, MCPError):
        return error.descriptor()
    if isinstance(error, dict):
        message = str(error.get("message") or error.get("error") or "unknown error")
        return ErrorDescriptor(
            code=str(error.get("code") or "MCP.UNCLASSIFIED"),
            message=message,
            category=str(error.get("category") or "unknown"),
            retryable=bool(error.get("retryable", False)),
            outcome=str(error.get("outcome") or "no_side_effect"),
            next_actions=tuple(error.get("next_actions") or ()),
        )

    if isinstance(error, (ValueError, TypeError, FileNotFoundError)):
        return _descriptor("INPUT.INVALID", str(error), "validation")
    if isinstance(error, PermissionError):
        return _descriptor("SAFETY.DENIED", str(error), "safety")

    message = str(error or "unknown error")
    lowered = message.lower()
    unknown_outcome = "unknown" if is_mutating_tool(tool_name) else "no_side_effect"

    if "disposed" in lowered or "engineeringobjectdisposedexception" in lowered:
        return _descriptor(
            "TIA.OBJECT_DISPOSED",
            message,
            "stale_session",
            outcome=unknown_outcome,
            next_actions=(
                {"tool": "superplc_status", "arguments": {}},
                {"tool": "superplc_connect", "note": "Attach to the same TIA PID before retrying."},
            ),
        )
    if ("busy" in lowered or "still executing" in lowered) and "timed out" not in lowered:
        return _descriptor(
            "OPERATION.BUSY",
            message,
            "concurrency",
            retryable=True,
            next_actions=({"tool": "health", "note": "Wait until active_operation is empty."},),
        )
    if "timed out" in lowered or "timeout" in lowered:
        return _descriptor(
            "OPERATION.TIMEOUT_PENDING",
            message,
            "timeout",
            outcome="pending",
            next_actions=({"tool": "health", "note": "Do not retry while the operation remains active."},),
        )
    if "not found" in lowered or "找不到" in lowered:
        return _descriptor("RESOURCE.NOT_FOUND",message,"resource",outcome=unknown_outcome)
    if "已连接到" in message or "未连接到" in message or "no active plc binding" in lowered:
        return _descriptor("SESSION.BINDING_REQUIRED",message,"stale_context")
    if "preflight_failed" in lowered or "preflight failed" in lowered:
        return _descriptor("VALIDATION.PREFLIGHT_FAILED",message,"validation")
    if "changed_unverified" in lowered or "verification failed" in lowered:
        return _descriptor("OPERATION.UNVERIFIED",message,"verification",outcome="unknown")
    if "blocked by default" in lowered or "not trusted" in lowered:
        return _descriptor("SAFETY.DENIED",message,"safety")
    if "confirmation" in lowered or "confirm=true" in lowered:
        return _descriptor("SAFETY.CONFIRMATION_REQUIRED", message, "safety")
    if "not connected" in lowered or "no tia project" in lowered or "no plc project" in lowered:
        return _descriptor(
            "PRECONDITION.NOT_CONNECTED",
            message,
            "precondition",
            next_actions=({"tool": "superplc_status", "arguments": {}},),
        )
    if "online" in lowered and ("must be offline" in lowered or "require" in lowered or "block" in lowered):
        return _descriptor(
            "PRECONDITION.PLC_NOT_OFFLINE",
            message,
            "precondition",
            next_actions=({"tool": "superplc_online_status", "arguments": {}},),
        )
    if "must be absolute" in lowered or "is required" in lowered or "unsupported" in lowered:
        return _descriptor("INPUT.INVALID", message, "validation")
    if (
        "context" in lowered and "mismatch" in lowered
    ) or (
        "workspace" in lowered and "mismatch" in lowered
    ):
        return _descriptor("PROJECT.CONTEXT_MISMATCH", message, "stale_context")
    if "not unique" in lowered or "already exists" in lowered:
        return _descriptor("RESOURCE.CONFLICT", message, "conflict", outcome=unknown_outcome)
    return _descriptor("MCP.UNCLASSIFIED", message, "unknown", outcome=unknown_outcome)
