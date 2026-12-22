from __future__ import annotations

from datetime import datetime
from time import perf_counter
from typing import Any, Dict, List, Optional


def compile_result_ok(result: Optional[Dict[str, Any]]) -> bool:
    if not isinstance(result, dict):
        return True
    if int(result.get("error_count", 0) or 0) > 0:
        return False
    state = str(result.get("state", "") or "").lower()
    if "error" in state:
        return False
    return str(result.get("status", "") or "").lower() not in {"failed", "error"}


def _safe_str(value: Any) -> str:
    if value is None:
        return ""
    try:
        text = str(value)
    except Exception:
        return ""
    return text.replace("\x00", "").strip()


def _serialize_compiler_messages(
    messages: Any,
    *,
    depth: int = 0,
    max_depth: int = 24,
    max_messages: int = 500,
    acc: Optional[List[Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """Flatten Openness CompilerResultMessage tree (recursive Messages)."""
    if acc is None:
        acc = []
    if messages is None or depth > max_depth or len(acc) >= max_messages:
        return acc

    try:
        iterator = iter(messages)
    except TypeError:
        return acc

    for message in iterator:
        if len(acc) >= max_messages:
            break
        entry: Dict[str, Any] = {
            "depth": depth,
            "path": _safe_str(getattr(message, "Path", "")),
            "description": _safe_str(getattr(message, "Description", "")),
            "state": _safe_str(getattr(message, "State", "")),
            "error_count": int(getattr(message, "ErrorCount", 0) or 0),
            "warning_count": int(getattr(message, "WarningCount", 0) or 0),
        }
        dt = getattr(message, "DateTime", None)
        if dt is not None:
            try:
                entry["date_time"] = dt.ToString("o") if hasattr(dt, "ToString") else _safe_str(dt)
            except Exception:
                entry["date_time"] = _safe_str(dt)
        acc.append(entry)

        nested = getattr(message, "Messages", None)
        if nested is not None:
            _serialize_compiler_messages(
                nested,
                depth=depth + 1,
                max_depth=max_depth,
                max_messages=max_messages,
                acc=acc,
            )

    return acc


class TiaCodeTransformService:
    def __init__(self, manager: Any) -> None:
        self.manager = manager

    def patch_lad_network(self, block_name: str, network_index: int, network_xml: str, mode: str = "full_network_replace", intent=None):
        return self.manager._patch_lad_network_impl(block_name, network_index, network_xml, mode=mode, intent=intent)

    def compile_plc(self, *, max_messages: int = 500, save_project: bool = True,
                    diagnostics_only: bool = False) -> Dict[str, Any]:
        start = perf_counter()
        plc = getattr(self.manager, "plc_software", None)
        if plc is None:
            raise RuntimeError("SuperPLC is not connected to a PLC software target")

        from Siemens.Engineering.Compiler import ICompilable

        compilable = plc.GetService[ICompilable]()
        if compilable is None:
            raise RuntimeError("Current PLC software target does not provide ICompilable")

        return self._run_compiler(compilable, start, max_messages, save_project, diagnostics_only)

    def _run_compiler(self, compilable, start, max_messages, save_project, diagnostics_only):
        ready = perf_counter()
        result = compilable.Compile()
        compiled = perf_counter()
        if result is None:
            raise RuntimeError("Missing PLC compiler result")
        errors, warnings = getattr(result, "ErrorCount", None), getattr(result, "WarningCount", None)
        if diagnostics_only and (errors is None or warnings is None):
            raise RuntimeError("Missing PLC compiler counters")
        error_count, warning_count = int(errors or 0), int(warnings or 0)
        state = _safe_str(getattr(result, "State", ""))
        if diagnostics_only and (not state or min(error_count, warning_count) < 0):
            raise RuntimeError("Incomplete PLC compiler result")
        # Transactions only expose diagnostics. Do not traverse a clean
        # Openness message tree across the process boundary.
        clean = diagnostics_only and not error_count and not warning_count and state.lower() in ("success", "ok")
        messages = [] if clean else _serialize_compiler_messages(getattr(result, "Messages", None), max_messages=max_messages)
        reported = perf_counter()
        passed = compile_result_ok(
            {"error_count": error_count, "state": state, "status": "passed" if error_count == 0 else "failed"}
        )
        save_result = {"ok": False, "skipped": True}
        if save_project:
            try:
                project = getattr(self.manager, "project", None)
                if project is None:
                    raise RuntimeError("TIA Portal project is not available for Save()")
                project.Save()
                save_result = {"ok": True, "saved_at": datetime.now().isoformat(timespec="seconds")}
            except Exception as exc:
                save_result = {"ok": False, "error": str(exc)}
        finished = perf_counter()

        return {
            "status": "passed" if passed and (not save_project or save_result["ok"]) else "failed",
            "compiler_ms": dict(resolve=round((ready-start)*1000), native=round((compiled-ready)*1000),
                                diagnostics=round((reported-compiled)*1000), save=round((finished-reported)*1000)),
            "clean_messages_skipped": clean,
            "state": state,
            "error_count": error_count,
            "warning_count": warning_count,
            "message_count": len(messages),
            "messages_truncated": len(messages) >= max_messages,
            "messages": messages,
            "compiled_at": datetime.now().isoformat(timespec="seconds"),
            "project_saved": bool(save_result["ok"]),
            "save_result": save_result,
        }
