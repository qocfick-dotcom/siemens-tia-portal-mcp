from __future__ import annotations
from src.mcp.webapi import WEB_CHANGES, WEB_SPECS
from src.device_guard import Blocked, Unverified

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any, Dict

from src.mcp.schemas import artifact, base_response
from src.tia_code_transform_service import compile_result_ok
from src.tia_connection_state import ConnectionState
from src.tia_online_service import DownloadNotDispatched, DownloadUnverified


class TiaApiFacade:
    def __init__(self, manager: Any) -> None:
        self.manager = manager

    def _strip_invalid_unicode(self, value: Any) -> Any:
        if isinstance(value, str):
            import re
            return re.sub(r"[\ud800-\udfff]", "", value)
        if isinstance(value, dict):
            return {self._strip_invalid_unicode(k): self._strip_invalid_unicode(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self._strip_invalid_unicode(v) for v in value]
        if isinstance(value, tuple):
            return tuple(self._strip_invalid_unicode(v) for v in value)
        return value

    def _safe_error_message(self, exc: Exception) -> str:
        msg = str(exc or "")
        lowered = msg.lower()
        if isinstance(exc, UnicodeEncodeError) or "surrogates not allowed" in lowered or ("utf-16" in lowered and "can't encode" in lowered):
            return f"{msg} | 检测到非法 Unicode 字符（surrogate），请清理输入文本后重试"
        return msg

    def _api_response(self, ok: bool, action: str, **data):
        error = data.pop("error", None)
        return base_response(ok, action, data=data, error=error)

    def _api_artifact(self, kind: str, text: str, **meta):
        return artifact(kind, text, meta=meta)

    def _trace_write_scl(self, action: str, **data) -> None:
        try:
            log_dir = Path.cwd() / "logs"
            log_dir.mkdir(parents=True, exist_ok=True)
            payload = json.dumps(data, ensure_ascii=False, default=str)
            line = f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S.%f')[:-3]}] {action} | {payload}\n"
            with (log_dir / "write_scl_block_trace.log").open("a", encoding="utf-8") as handle:
                handle.write(line)
                handle.flush()
        except Exception:
            pass

    def _api_lad_analysis(self, block_name: str, raw_text: str, network_index: int = None):
        raw_text = str(raw_text or "")
        return {
            "block_name": block_name,
            "network_index": network_index,
            "summary": "LAD/FBD block text captured for review.",
            "risk": "unknown",
            "findings": [],
            "suggestions": [],
            "artifact": self._api_artifact(
                "lad_analysis_source",
                raw_text,
                block_name=block_name,
                network_index=network_index,
            ),
        }

    def connection_snapshot(self) -> Dict[str, Any]:
        project_name = ""
        project_path = ""
        try:
            project_path = str(getattr(self.manager.project, "Path", "") or "").strip()
            project_name = str(getattr(self.manager.project, "Name", "") or "").strip()
        except Exception:
            pass
        if not project_name and project_path:
            import os
            project_name = os.path.basename(project_path.rstrip("\\/"))

        state = ConnectionState(
            plc_connected=bool(getattr(self.manager, "connected", False)),
            hmi_connected=bool(getattr(self.manager, "hmi_connected", False)),
            version=getattr(self.manager, "connected_version", None),
            project_name=project_name,
            project_path=project_path,
            plc_name=getattr(self.manager, "plc_display_name", "") or (getattr(getattr(self.manager, "plc_software", None), "Name", "") or ""),
            hmi_name=getattr(getattr(self.manager, "hmi_software", None), "Name", "") or "",
            selected_pid=getattr(self.manager, "_current_connect_pid", None),
            selected_plc_name=getattr(self.manager, "plc_display_name", "") or (getattr(getattr(self.manager, "plc_software", None), "Name", "") or ""),
            selected_hmi_name=getattr(getattr(self.manager, "hmi_software", None), "Name", "") or "",
        )
        return state.to_dict()

    def api_status(self, *, include_tree_preview: bool = True):
        if type(include_tree_preview) is not bool:
            return self._api_response(False, "status", error="include_tree_preview must be a boolean.")
        if not include_tree_preview:
            # Always query the actual TIA binding. Skip only the optional inventory.
            return self._api_response(True, "status", connection=self.connection_snapshot(),
                                      project_tree_preview="", tree_preview_included=False)
        return self._api_response(
            True,
            "status",
            connection=self.connection_snapshot(),
            project_tree_preview=(self.manager._project_service.get_project_tree(limit=4000)
                                  if self.manager.connected and hasattr(self.manager, "_project_service")
                                  else self.manager.get_project_tree()[:4000] if self.manager.connected else ""),
        )

    def _online_call(self, action: str, method, **payload):
        try:
            result = method(**payload) if payload else method()
            return self._api_response(True, action, result=self._strip_invalid_unicode(result))
        except Blocked as exc:
            return base_response(False, action, data={"dispatch": "not_dispatched"}, error=dict(
                code="G97.OWNER_CONFIRMATION", category="precondition", outcome="no_side_effect",
                message=str(exc), retryable=False)) | {"status": "blocked"}
        except (Unverified, TimeoutError) as exc:
            return self._api_response(False, action, error=dict(code=getattr(exc, "code", "DEVICE.UNVERIFIED"),
                category="verification", outcome=getattr(exc, "state", "unknown"), retryable=False,
                message=self._safe_error_message(exc)))
        except Exception as exc:
            return self._api_response(False, action, error=self._safe_error_message(exc))

    def api_online_configuration(self):
        return self._online_call("online_configuration", self.manager.online_configuration)

    def api_online_status(self):
        return self._online_call("online_status", self.manager.online_status)

    def api_online_connect(self, **payload):
        clean = {key: value for key, value in payload.items() if value not in (None, "")}
        return self._online_call("online_connect", self.manager.online_connect, **clean)

    def api_online_disconnect(self):
        return self._online_call("online_disconnect", self.manager.online_disconnect)

    def api_online_compare_software(self):
        return self._online_call("online_compare_software", self.manager.online_compare_software)

    def api_watch_table_list(self):
        return self._online_call("watch_table_list", self.manager.watch_table_list)

    def api_watch_table_export(self, **payload):
        return self._online_call("watch_table_export", self.manager.watch_table_export, **payload)

    def api_watch_table_import(self, **payload):
        return self._online_call("watch_table_import", self.manager.watch_table_import, **payload)

    def api_download_preview(self, **payload):
        clean = {key: value for key, value in payload.items() if value not in (None, "")}
        return self._online_call("download_preview", self.manager.download_preview, **clean)

    def api_download_apply(self, **payload):
        clean = {key: value for key, value in payload.items() if value not in (None, "")}
        try:
            result = self._strip_invalid_unicode(self.manager.download_apply(**clean))
        except DownloadNotDispatched as exc:
            return base_response(False, "download_apply", data={"dispatch": "not_dispatched"}, error=dict(
                code=exc.code, category="precondition", outcome="no_side_effect",
                message=self._strip_invalid_unicode(str(exc)))) | {"status": "blocked"}
        except Exception as exc:
            # Do not let a phrase such as "busy" or "must be offline" in a
            # native exception turn an attempted download into a safe retry.
            attempted = isinstance(exc, DownloadUnverified)
            return self._api_response(False, "download_apply", dispatch="dispatched" if attempted else "unknown",
                error=dict(code=exc.code if attempted else "DOWNLOAD.UNVERIFIED",
                           category="verification", outcome="unknown",
                           message=self._strip_invalid_unicode(self._safe_error_message(exc))))
        state = str(result.get("result_state", "") if isinstance(result, dict) else "")
        if state.lower() not in {"success", "warning", "successwithwarnings"}:
            return self._api_response(False, "download_apply", dispatch="dispatched", result=result, error=dict(
                code="DOWNLOAD.UNVERIFIED", category="verification", outcome="unknown",
                message=f"Download state {state or 'missing'}. Check device and event before any further action."))
        return self._api_response(True, "download_apply", dispatch="dispatched", result=result)

    def api_upload_preview(self, **payload):
        return self._online_call("upload_preview", self.manager.upload_preview, **payload)

    def api_upload_apply(self, **payload):
        return self._online_call("upload_apply", self.manager.upload_apply, **payload)

    def api_opcua(self, action: str, **payload):
        method = getattr(self.manager, action)
        return self._online_call(action, method, **payload)

    def api_s7(self, action: str, **payload):
        method = getattr(self.manager, action)
        return self._online_call(action, method, **payload)

    def api_hmi_transfer(self, action: str, **payload):
        method = getattr(self.manager, action)
        return self._online_call(action, method, **payload)

    def _resolve_connect_target_pid(self, target_pid=None, selection_index=None, selection_label=None, project_name=None):
        if target_pid not in (None, ""):
            return target_pid, None

        processes = self.manager.get_running_processes()
        if not processes:
            return None, "未检测到运行中的 TIA Portal 项目。"

        if selection_label not in (None, ""):
            label = str(selection_label).strip().upper()
            if len(label) == 1 and "A" <= label <= "Z":
                selection_index = ord(label) - ord("A")
            elif label.isdigit():
                selection_index = int(label) - 1
            else:
                return None, f"无法识别选择项: {selection_label}，请使用 A/B/C 或 1/2/3。"

        if selection_index not in (None, ""):
            try:
                index = int(selection_index)
            except Exception:
                return None, f"selection_index 不是有效数字: {selection_index}"
            if index < 0 or index >= len(processes):
                return None, f"selection_index 超出范围: {index}，当前可选 0..{len(processes) - 1}。"
            return processes[index].get("pid"), None

        if project_name not in (None, ""):
            needle = str(project_name).strip().lower()
            matches = [p for p in processes if needle in str(p.get("project", "")).lower()]
            if len(matches) == 1:
                return matches[0].get("pid"), None
            if not matches:
                return None, f"未找到匹配项目名的 TIA Portal 进程: {project_name}"
            summary = ", ".join([f"PID={p.get('pid')} {p.get('project')}" for p in matches])
            return None, f"项目名匹配到多个进程，请改用 selection_label 或 target_pid: {summary}"

        return None, None

    def api_connect(self, target_pid=None, target_plc_name=None, target_hmi_name=None, selection_index=None, selection_label=None, project_name=None):
        target_pid, resolve_error = self._resolve_connect_target_pid(
            target_pid=target_pid,
            selection_index=selection_index,
            selection_label=selection_label,
            project_name=project_name,
        )
        if resolve_error:
            return self._api_response(False, "connect_plc", error=resolve_error, connection=self.connection_snapshot())
        if target_pid is not None:
            self.manager._current_connect_pid = target_pid
        ok, msg = self.manager.connect(target_pid=target_pid, target_plc_name=target_plc_name)
        if not ok:
            if isinstance(msg, str) and msg.startswith("MULTIPLE_PLCS:"):
                plc_names = [item for item in msg.split(":", 1)[1].split(",") if item]
                return self._api_response(
                    False,
                    "connect_plc",
                    code="MULTIPLE_PLCS",
                    message="当前项目中发现多个 PLC，请先选择一个再连接。",
                    available_plcs=[{"name": name.strip(), "label": name.strip()} for name in plc_names],
                    connection=self.connection_snapshot(),
                )
            return self._api_response(False, "connect_plc", message=msg, connection=self.connection_snapshot())
        self.manager.sync_connection(online=True)
        hmi_result = None
        if target_hmi_name is not None or self.manager.hmi_connected is False:
            hok, hmsg = self.manager.connect_hmi(target_hmi_name=target_hmi_name)
            if not hok and isinstance(hmsg, str) and hmsg.startswith("MULTIPLE_HMIS:"):
                hmi_names = [item for item in hmsg.split(":", 1)[1].split(",") if item]
                hmi_result = {
                    "ok": False,
                    "code": "MULTIPLE_HMIS",
                    "message": "当前项目中发现多个 HMI，请先选择一个再连接。",
                    "available_hmis": [{"name": name.strip(), "label": name.strip()} for name in hmi_names],
                }
            else:
                hmi_result = {"ok": hok, "message": hmsg}
        return self._api_response(
            True,
            "connect",
            message=msg,
            connection=self.connection_snapshot(),
            hmi=hmi_result,
            project_tree_preview=(self.manager.get_project_tree()[:8000] if self.manager.connected else ""),
        )

    def _normalize_tia_version(self, value: Any = None) -> str:
        text = str(value if value not in (None, "") else getattr(self.manager, "connected_version", "") or "").strip()
        if not text:
            return ""
        text = text.replace("_", ".")
        if text.upper().startswith("V"):
            return "V" + text[1:]
        return f"V{text}"

    def _schema_root_for_version(self, version: str) -> Path:
        return Path.cwd() / "schema" / "PublicAPI" / version / "Schemas"

    def _is_schema_required_language(self, language: Any) -> bool:
        upper = str(language or "").upper()
        return any(token in upper for token in ("LAD", "FBD", "GRAPH"))

    def _schema_candidate_patterns(self, language: Any) -> list[str]:
        upper = str(language or "").upper()
        patterns = [
            "SW.Common_*.xsd",
            "SW.InterfaceSections_*.xsd",
            "SW.Interface.Snapshot.xsd",
            "SW.PlcBlocks.Access_*.xsd",
            "SW.PlcBlocks.CompileUnitCommon_*.xsd",
        ]
        if "GRAPH" in upper:
            patterns.append("SW.PlcBlocks.Graph_*.xsd")
        if "LAD" in upper or "FBD" in upper:
            patterns.append("SW.PlcBlocks.LADFBD_*.xsd")
        return patterns

    def _build_schema_context(self, language: Any = None, *, operation: str = "analyze", block_name: str = "") -> dict:
        version = self._normalize_tia_version()
        required = self._is_schema_required_language(language)
        context = {
            "enabled": False,
            "required": required,
            "operation": operation,
            "block_name": block_name,
            "language": str(language or ""),
            "tia_version": version,
            "schema_root": "",
            "candidate_files": [],
            "warnings": [],
            "note": "For LAD/FBD/GRAPH XML, use matching PublicAPI XSD before structural analysis or patching.",
        }
        if not required:
            context["reason"] = "Schema context is secondary for this block language."
            return context
        if not version:
            context["reason"] = "TIA version is unknown; cannot resolve matching PublicAPI schema root."
            context["warnings"].append("Resolve TIA version from scan/connect/workspace metadata before non-dry-run LAD/FBD/GRAPH patching.")
            return context
        schema_root = self._schema_root_for_version(version)
        context["schema_root"] = str(schema_root)
        if not schema_root.is_dir():
            context["reason"] = f"PublicAPI schema root not found for {version}."
            context["warnings"].append(f"Expected schema directory is missing: {schema_root}")
            return context
        seen = set()
        candidates = []
        for pattern in self._schema_candidate_patterns(language):
            for path in sorted(schema_root.glob(pattern)):
                normalized = str(path)
                if normalized not in seen:
                    seen.add(normalized)
                    candidates.append(normalized)
        context["candidate_files"] = candidates
        context["enabled"] = bool(candidates)
        context["reason"] = "Resolved matching PublicAPI schema candidates." if candidates else "No matching schema candidates found."
        if required and not candidates:
            context["warnings"].append("No candidate XSD files were found; do not rely on model memory for XML patching.")
        return context

    def _read_schema_excerpt(self, path: Path, *, max_chars: int) -> dict:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except Exception as exc:
            return {"path": str(path), "attached": False, "error": str(exc), "excerpt": ""}
        excerpt = text[:max_chars]
        return {
            "path": str(path),
            "file_name": path.name,
            "attached": True,
            "chars": len(excerpt),
            "truncated": len(text) > len(excerpt),
            "excerpt": excerpt,
        }

    def _build_schema_excerpts(self, schema_context: dict, *, max_files: int = 8, max_chars_per_file: int = 12000, max_total_chars: int = 60000) -> dict:
        attached = []
        warnings = []
        if not schema_context.get("required"):
            return {"attached": False, "reason": "Schema excerpt is not required for this block language.", "files": [], "warnings": []}
        candidates = [Path(p) for p in schema_context.get("candidate_files") or []]
        if not candidates:
            return {"attached": False, "reason": "No schema candidate files were resolved.", "files": [], "warnings": ["Analyze LAD/FBD/GRAPH with caution; XSD excerpts are missing."]}
        total_chars = 0
        for path in candidates[:max_files]:
            remaining = max_total_chars - total_chars
            if remaining <= 0:
                warnings.append("Schema excerpt total size limit reached; remaining candidate XSD files were omitted.")
                break
            excerpt = self._read_schema_excerpt(path, max_chars=min(max_chars_per_file, remaining))
            attached.append(excerpt)
            total_chars += int(excerpt.get("chars") or 0)
        omitted = max(0, len(candidates) - len(attached))
        if omitted:
            warnings.append(f"{omitted} candidate XSD file(s) omitted to keep analyze_block response compact.")
        return {
            "attached": any(item.get("attached") for item in attached),
            "file_count": len(attached),
            "total_chars": total_chars,
            "max_files": max_files,
            "max_chars_per_file": max_chars_per_file,
            "max_total_chars": max_total_chars,
            "files": attached,
            "warnings": warnings,
            "note": "These are bounded PublicAPI XSD excerpts for LAD/FBD/GRAPH XML structure review; read full files when patch details require it.",
        }

    def _block_schema_context(self, block_name: str, *, operation: str) -> dict:
        block = self.manager._find_block_recursive(self.manager.plc_software.BlockGroup, block_name) if getattr(self.manager, "connected", False) else None
        language = str(getattr(block, "ProgrammingLanguage", "") or "") if block is not None else ""
        return self._build_schema_context(language, operation=operation, block_name=block_name)

    def api_read_block(self, target_blocks):
        service = getattr(self.manager, "_project_service", None)
        if service is not None and hasattr(service, "read_block_details"):
            result, languages = service.read_block_details(target_blocks)
        else:
            result, languages = self.manager.read_block(target_blocks), {}
        if isinstance(target_blocks, list):
            targets = [str(x) for x in target_blocks]
        elif isinstance(target_blocks, str) and "," in target_blocks:
            targets = [x.strip() for x in target_blocks.split(",") if x.strip()]
        else:
            targets = [str(target_blocks)]
        schema_contexts = [
            self._build_schema_context(languages[t.strip()], operation="read_block", block_name=t)
            if t.strip() in languages else self._block_schema_context(t, operation="read_block")
            for t in targets if t]
        artifact = self._api_artifact("block_read", result, target=targets)
        return self._api_response(True, "read_block", target=targets, artifact=artifact, schema_contexts=schema_contexts)

    def api_read_tag_table(self, target_tag_tables):
        # Strip lone surrogates before any json.dumps — preview encoding used to raise
        # UnicodeEncodeError ('surrogates not allowed') and abort the MCP tool.
        result = self._strip_invalid_unicode(self.manager.read_tag_table(target_tag_tables))
        preview = json.dumps(result, ensure_ascii=False, default=str)
        artifact_obj = self._api_artifact("tag_table_read", preview, target=result.get("requested"), missing=result.get("missing"))
        return self._api_response(True, "read_tag_table", result=result, artifact=artifact_obj)

    def api_read_plc_type(self, target_types):
        result = self._strip_invalid_unicode(self.manager.read_plc_type(target_types))
        preview = json.dumps(result, ensure_ascii=False, default=str)
        artifact_obj = self._api_artifact("plc_type_read", preview, target=result.get("requested"), missing=result.get("missing"))
        return self._api_response(True, "read_plc_type", result=result, artifact=artifact_obj)

    def api_read_hmi(self, element_type: str, element_name: str):
        try:
            result = self._strip_invalid_unicode(self.manager.read_hmi_element(element_type, element_name))
            preview = json.dumps(result, ensure_ascii=False, default=str)
            artifact_obj = self._api_artifact("hmi_read", preview, element_type=element_type, element_name=element_name)
            return self._api_response(True, "read_hmi", result=result, artifact=artifact_obj)
        except Exception as e:
            return self._api_response(False, "read_hmi", error=self._safe_error_message(e))

    def api_hmi_list(self):
        try:
            result = self.manager.hmi_list_devices()
            return self._api_response(True, "hmi_list", result=result)
        except Exception as e:
            return self._api_response(False, "hmi_list", error=self._safe_error_message(e))

    def api_hmi_connect(self, target_hmi_name: str):
        try:
            ok, msg = self.manager.connect_hmi(target_hmi_name=target_hmi_name)
            if ok:
                return self._api_response(True, "hmi_connect", message=msg, result=self.manager.hmi_status())
            if isinstance(msg, str) and msg.startswith("MULTIPLE_HMIS:"):
                names = [item for item in msg.split(":", 1)[1].split(",") if item]
                return self._api_response(
                    False,
                    "hmi_connect",
                    error="MULTIPLE_HMIS",
                    result={"available_hmis": names, "message": msg},
                )
            return self._api_response(False, "hmi_connect", error=msg)
        except Exception as e:
            return self._api_response(False, "hmi_connect", error=self._safe_error_message(e))

    def api_hmi_status(self):
        try:
            result = self.manager.hmi_status()
            return self._api_response(True, "hmi_status", result=result)
        except Exception as e:
            return self._api_response(False, "hmi_status", error=self._safe_error_message(e))

    def api_hmi_list_screens(self, **payload):
        try:
            result = self.manager.hmi_list_screens(limit=int(payload.get("limit", 200)))
            return self._api_response(True, "hmi_list_screens", result=result)
        except Exception as e:
            return self._api_response(False, "hmi_list_screens", error=self._safe_error_message(e))

    def api_hmi_export_screen(self, **payload):
        try:
            result = self.manager.hmi_export_screen(payload.get("screen_name"), payload.get("output_path"))
            return self._api_response(True, "hmi_export_screen", result=result)
        except Exception as e:
            return self._api_response(False, "hmi_export_screen", error=self._safe_error_message(e))

    def api_hmi_import_screen(self, **payload):
        try:
            result = self.manager.hmi_import_screen(
                payload.get("input_path"),
                screen_folder_name=payload.get("screen_folder_name"),
                override=bool(payload.get("override", True)),
            )
            return self._api_response(True, "hmi_import_screen", result=result)
        except Exception as e:
            return self._api_response(False, "hmi_import_screen", error=self._safe_error_message(e))

    def api_hmi_list_screen_templates(self, **payload):
        try:
            result = self.manager.hmi_list_screen_templates(limit=int(payload.get("limit", 200)))
            return self._api_response(True, "hmi_list_screen_templates", result=result)
        except Exception as e:
            return self._api_response(False, "hmi_list_screen_templates", error=self._safe_error_message(e))

    def api_hmi_export_screen_template(self, **payload):
        try:
            result = self.manager.hmi_export_screen_template(
                payload.get("template_name"),
                payload.get("output_path"),
            )
            return self._api_response(True, "hmi_export_screen_template", result=result)
        except Exception as e:
            return self._api_response(False, "hmi_export_screen_template", error=self._safe_error_message(e))

    def api_hmi_import_screen_template(self, **payload):
        try:
            result = self.manager.hmi_import_screen_template(
                payload.get("input_path"),
                template_name=payload.get("template_name"),
                override=bool(payload.get("override", True)),
            )
            return self._api_response(True, "hmi_import_screen_template", result=result)
        except Exception as e:
            return self._api_response(False, "hmi_import_screen_template", error=self._safe_error_message(e))

    def api_hmi_list_tags(self, **payload):
        try:
            result = self.manager.hmi_list_tags(
                tag_table_name=payload.get("tag_table_name"),
                limit=int(payload.get("limit", 500)),
            )
            return self._api_response(True, "hmi_list_tags", result=result)
        except Exception as e:
            return self._api_response(False, "hmi_list_tags", error=self._safe_error_message(e))

    def api_hmi_list_connections(self):
        try:
            result = self.manager.hmi_list_connections()
            return self._api_response(True, "hmi_list_connections", result=result)
        except Exception as e:
            return self._api_response(False, "hmi_list_connections", error=self._safe_error_message(e))

    def api_hmi_export_tag_table(self, **payload):
        try:
            result = self.manager.hmi_export_tag_table(
                payload.get("tag_table_name") or "",
                payload.get("output_path"),
                tag_folder=payload.get("tag_folder"),
            )
            return self._api_response(True, "hmi_export_tag_table", result=result)
        except Exception as e:
            return self._api_response(False, "hmi_export_tag_table", error=self._safe_error_message(e))

    def api_hmi_import_tag_table(self, **payload):
        try:
            result = self.manager.hmi_import_tag_table(
                payload.get("tag_table_name") or "",
                payload.get("input_path"),
                override=bool(payload.get("override", True)),
                tag_folder=payload.get("tag_folder"),
            )
            return self._api_response(True, "hmi_import_tag_table", result=result)
        except Exception as e:
            return self._api_response(False, "hmi_import_tag_table", error=self._safe_error_message(e))

    def api_hmi_delete_tags(self, **payload):
        try:
            result = self.manager.hmi_delete_tags(
                tag_names=payload.get("tag_names"),
                name_prefix=payload.get("name_prefix"),
                name_contains=payload.get("name_contains"),
                tag_table_name=payload.get("tag_table_name"),
                tag_folder=payload.get("tag_folder"),
                dry_run=bool(payload.get("dry_run", False)),
            )
            return self._api_response(True, "hmi_delete_tags", result=result)
        except Exception as e:
            return self._api_response(False, "hmi_delete_tags", error=self._safe_error_message(e))

    def api_hmi_export_text_list(self, **payload):
        try:
            result = self.manager.hmi_export_text_list(payload.get("text_list_name"), payload.get("output_path"))
            return self._api_response(True, "hmi_export_text_list", result=result)
        except Exception as e:
            return self._api_response(False, "hmi_export_text_list", error=self._safe_error_message(e))

    def api_hmi_compile(self, **payload):
        try:
            result = self.manager.hmi_compile(max_messages=int(payload.get("max_messages", 200)))
            ok = bool(result.get("success"))
            return self._api_response(ok, "hmi_compile", result=result)
        except Exception as e:
            return self._api_response(False, "hmi_compile", error=self._safe_error_message(e))

    def api_hmi_ensure_tag(self, **payload):
        try:
            result = self.manager.hmi_ensure_tag(
                payload.get("tag_name"),
                data_type=payload.get("data_type"),
                plc_tag=payload.get("plc_tag"),
                connection_name=payload.get("connection_name"),
                tag_table_name=payload.get("tag_table_name"),
            )
            return self._api_response(True, "hmi_ensure_tag", result=result)
        except Exception as e:
            return self._api_response(False, "hmi_ensure_tag", error=self._safe_error_message(e))

    def api_hmi_patch_artifacts(self, **payload):
        try:
            result = self.manager.hmi_patch_artifacts(
                work_dir=payload.get("work_dir"),
                from_station=payload.get("from_station"),
                to_station=payload.get("to_station"),
                from_screen=payload.get("from_screen"),
                to_screen=payload.get("to_screen"),
                glob=payload.get("glob", "*.xml"),
            )
            return self._api_response(True, "hmi_patch_artifacts", result=result)
        except Exception as e:
            return self._api_response(False, "hmi_patch_artifacts", error=self._safe_error_message(e))

    def api_hmi_setup_station_screen(self, **payload):
        try:
            result = self.manager.hmi_setup_station_screen(
                payload.get("station"),
                template_screen=payload.get("template_screen"),
                from_station=payload.get("from_station"),
                screen_name=payload.get("screen_name"),
                work_dir=payload.get("work_dir"),
                connection_name=payload.get("connection_name"),
                tag_table_name=payload.get("tag_table_name"),
                step_entries=payload.get("step_entries"),
                step_entries_path=payload.get("step_entries_path"),
                import_screen=bool(payload.get("import_screen", True)),
                import_text_list_after_write=bool(payload.get("import_text_list_after_write", False)),
                manifest_path=payload.get("manifest_path"),
            )
            return self._api_response(True, "hmi_setup_station_screen", result=result)
        except Exception as e:
            return self._api_response(False, "hmi_setup_station_screen", error=self._safe_error_message(e))

    def api_hmi_write_step_text_list(self, **payload):
        try:
            result = self.manager.hmi_write_step_text_list(
                payload.get("station"),
                payload.get("entries") or [],
                payload.get("output_dir"),
                list_name=payload.get("list_name"),
                reference_export_path=payload.get("reference_export_path"),
            )
            return self._api_response(True, "hmi_write_step_text_list", result=result)
        except Exception as e:
            return self._api_response(False, "hmi_write_step_text_list", error=self._safe_error_message(e))

    def api_hmi_import_text_list(self, **payload):
        try:
            result = self.manager.hmi_import_text_list(
                payload.get("input_path"),
                override=bool(payload.get("override", True)),
            )
            ok = result.get("status") == "imported"
            return self._api_response(ok, "hmi_import_text_list", result=result)
        except Exception as e:
            return self._api_response(False, "hmi_import_text_list", error=self._safe_error_message(e))

    def api_hmi_list_text_lists(self, **payload):
        try:
            result = self.manager.hmi_list_text_lists(limit=int(payload.get("limit", 500)))
            return self._api_response(True, "hmi_list_text_lists", result=result)
        except Exception as e:
            return self._api_response(False, "hmi_list_text_lists", error=self._safe_error_message(e))

    def api_hmi_read_text_list(self, **payload):
        try:
            result = self.manager.hmi_read_text_list(
                payload.get("text_list_name"),
                work_dir=payload.get("work_dir"),
                export_path=payload.get("export_path"),
            )
            return self._api_response(True, "hmi_read_text_list", result=result)
        except Exception as e:
            return self._api_response(False, "hmi_read_text_list", error=self._safe_error_message(e))

    def api_hmi_write_text_list(self, **payload):
        try:
            result = self.manager.hmi_write_text_list(
                payload.get("text_list_name"),
                payload.get("entries") or [],
                work_dir=payload.get("work_dir"),
                reference_text_list_name=payload.get("reference_text_list_name"),
                import_after_write=bool(payload.get("import_after_write", True)),
                add_missing=bool(payload.get("add_missing", True)),
                remove_values=payload.get("remove_values"),
            )
            ok = result.get("status") == "written"
            return self._api_response(ok, "hmi_write_text_list", result=self._strip_invalid_unicode(result))
        except Exception as e:
            return self._api_response(False, "hmi_write_text_list", error=self._safe_error_message(e))

    def api_hmi_sync_alarm_text_lists_from_plc(self, **payload):
        try:
            patches = payload.get("discrete_alarm_texts")
            if patches:
                result = self.manager.hmi_patch_discrete_alarm_texts(
                    patches,
                    dry_run=bool(payload.get("dry_run", True)),
                    confirmation=payload.get("confirmation"),
                )
            else:
                result = self.manager.hmi_sync_alarm_text_lists_from_plc(
                    plc_root=payload.get("plc_root"),
                    work_dir=payload.get("work_dir"),
                    manifest_path=payload.get("manifest_path"),
                    station_filter=payload.get("station_filter"),
                    dry_run=bool(payload.get("dry_run", True)),
                    import_after_write=bool(payload.get("import_after_write", False)),
                )
            return self._api_response(True, "hmi_sync_alarm_text_lists_from_plc", result=result)
        except Exception as e:
            return self._api_response(False, "hmi_sync_alarm_text_lists_from_plc", error=self._safe_error_message(e))

    def api_write_scl_block(self, block_name: str, source_path: str, dry_run: bool = True, compile_after: bool = False):
        block_name = str(block_name or "").strip()
        source_path = str(source_path or "").strip()
        self._trace_write_scl(
            "tia_api api_write_scl_block entered",
            block_name=block_name,
            source_path=source_path,
            dry_run=dry_run,
            compile_after=compile_after,
        )
        try:
            if not block_name:
                return self._api_response(False, "write_scl_block", error="block_name is required", result={"status": "failed"})
            if not source_path:
                return self._api_response(False, "write_scl_block", error="source_path is required", result={"status": "failed"})
            source_file = Path(source_path)
            if not source_file.is_file():
                return self._api_response(False, "write_scl_block", error=f"source_path does not exist: {source_path}", result={"status": "failed"})
            self._trace_write_scl(
                "tia_api api_write_scl_block read source_path start",
                block_name=block_name,
                source_path=source_path,
            )
            source_text = self.manager._project_service._read_tia_text_file(source_file)
            self._trace_write_scl(
                "tia_api api_write_scl_block read source_path done",
                block_name=block_name,
                source_length=len(source_text or ""),
                source_lines=len((source_text or "").splitlines()),
            )
            self._trace_write_scl("tia_api api_write_scl_block manager.write_scl_block start", block_name=block_name, source_path=source_path)
            result = self.manager.write_scl_block(block_name, source_path, dry_run=dry_run, compile_after=compile_after)
            self._trace_write_scl("tia_api api_write_scl_block manager.write_scl_block done", block_name=block_name, status=result.get("status"))
            ok = str(result.get("status", "")).lower() not in {"failed", "write_failed", "written_compile_failed"}
            source_length = result.get("source_length")
            source_lines = result.get("source_lines")
            integrity = {
                "requested": {"block_name": block_name, "source_path": source_path, "dry_run": dry_run, "compile": compile_after},
                "source": {
                    "length": source_length,
                    "lines": source_lines,
                    "changed": result.get("changed"),
                },
                "write": {
                    "status": result.get("status"),
                    "verified_written": result.get("verified_written"),
                    "generated_objects": result.get("generated_objects", [])[:20],
                },
                "compile": {
                    "requested": bool(compile_after),
                    "result": result.get("compile_result"),
                    "error": result.get("compile_error"),
                },
                "verification": {
                    "error": result.get("verify_error"),
                    "preview": result.get("verify_preview"),
                },
            }
            integrity = {k: v for k, v in integrity.items() if v is not None}
            response_error = result.get("error") or result.get("compile_error") or result.get("verify_error")
            self._trace_write_scl("tia_api api_write_scl_block response ready", block_name=block_name, ok=ok, status=result.get("status"))
            return self._api_response(ok, "write_scl_block", result=integrity, error=response_error)
        except Exception as e:
            self._trace_write_scl("tia_api api_write_scl_block exception", block_name=block_name, error=str(e))
            return self._api_response(False, "write_scl_block", error=str(e), result={"status": "failed"})

    def api_create_db(self, **payload):
        try:
            clean_payload = self._strip_invalid_unicode(payload or {})
            result = self.manager.create_db(**clean_payload)
            return self._api_response(True, "create_db", result=self._strip_invalid_unicode(result))
        except Exception as e:
            return self._api_response(False, "create_db", error=self._safe_error_message(e), result={"status": "failed"})

    def api_write_db_values(self, **payload):
        try:
            clean_payload = self._strip_invalid_unicode(payload or {})
            result = self.manager.write_db_values(**clean_payload)
            return self._api_response(True, "write_db_values", result=self._strip_invalid_unicode(result))
        except Exception as e:
            return self._api_response(False, "write_db_values", error=self._safe_error_message(e), result={"status": "failed"})

    def api_sync_db(self, **payload):
        try:
            clean_payload = self._strip_invalid_unicode(payload or {})
            result = self.manager.sync_db(**clean_payload)
            return self._api_response(True, "sync_db", result=self._strip_invalid_unicode(result))
        except Exception as e:
            return self._api_response(False, "sync_db", error=self._safe_error_message(e), result={"status": "failed"})

    def api_export_workspace(self, output_dir: str = None, include_xml: bool = True, include_sources: bool = True, overwrite: bool = True):
        try:
            result = self.manager.export_workspace(output_dir=output_dir, include_xml=include_xml, include_sources=include_sources, overwrite=overwrite)
            return self._api_response(True, "export_workspace", result=result)
        except Exception as e:
            return self._api_response(False, "export_workspace", error=str(e), result={"status": "failed"})

    def api_ensure_workspace_current(self, auto_export: bool = True, force_refresh: bool = False):
        try:
            result = self.manager.ensure_workspace_current(auto_export=bool(auto_export), force_refresh=bool(force_refresh))
            ok = bool(result.get("ok")) if isinstance(result, dict) else False
            error = None if ok else (result.get("error") if isinstance(result, dict) else "workspace preflight failed")
            return self._api_response(ok, "ensure_workspace_current", result=result, error=error)
        except Exception as e:
            return self._api_response(False, "ensure_workspace_current", error=str(e), result={"ok": False, "status": "failed"})

    def _write_vci_status_report(self, result: Dict[str, Any], workspace_name: str = None, local_path: str = None) -> str:
        requested = str(workspace_name or result.get("requested_tia_workspace_name") or result.get("workspace_name") or "all").strip() or "all"
        safe_name = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in requested).strip("._") or "all"
        raw_local_path = str(local_path or result.get("requested_local_root_path") or result.get("local_path") or "").strip()
        if raw_local_path:
            report_root = Path(raw_local_path)
            if not report_root.is_absolute():
                report_root = Path.cwd() / report_root
        else:
            project_name = str(result.get("project_name") or "tia_project").strip() or "tia_project"
            safe_project = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in project_name).strip("._") or "tia_project"
            report_root = Path.cwd() / "vci_workspace" / safe_project
        report_dir = report_root / "reports"
        report_dir.mkdir(parents=True, exist_ok=True)
        report_path = report_dir / f"vci_status_{safe_name}.json"
        report_path.write_text(json.dumps(self._strip_invalid_unicode(result), ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        return str(report_path)

    def _summarize_vci_status(self, result: Dict[str, Any], report_path: str) -> Dict[str, Any]:
        workspaces = result.get("tia_vci_workspaces") or result.get("workspaces") or []
        workspace_summaries = []
        selected_name = str(result.get("requested_tia_workspace_name") or result.get("workspace_name") or "").strip()
        selected_snapshot = []
        if isinstance(workspaces, list):
            for item in workspaces:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("tia_workspace_name") or item.get("name") or "")
                config_snapshot = item.get("config_member_snapshot") or []
                config_count = len(config_snapshot) if isinstance(config_snapshot, list) else 0
                workspace_summaries.append({
                    "tia_workspace_name": name,
                    "tia_root_path": item.get("tia_root_path") or "",
                    "mapping_count": item.get("mapping_count", 0),
                    "config_member_count": config_count,
                })
                if selected_name and name == selected_name and isinstance(config_snapshot, list):
                    selected_snapshot = config_snapshot[:80]
        return {
            "status": result.get("status"),
            "project_name": result.get("project_name"),
            "vci_available": bool(result.get("vci_available")),
            "backend_mode": result.get("backend_mode"),
            "requested_tia_workspace_name": selected_name,
            "workspace_found": bool(result.get("tia_workspace_found", result.get("workspace_found"))),
            "workspace_source": result.get("tia_workspace_source", result.get("workspace_source")) or "",
            "workspace_count": len(workspace_summaries),
            "workspace_summaries": workspace_summaries,
            "selected_config_member_snapshot": selected_snapshot,
            "report_path": report_path,
            "warnings": result.get("warnings") or [],
        }

    def api_vci_status(self, workspace_name: str = None, mapping_name: str = None, local_path: str = None):
        try:
            result = self.manager.vci_status(workspace_name=workspace_name, mapping_name=mapping_name, local_path=local_path)
            clean_result = self._strip_invalid_unicode(result if isinstance(result, dict) else {"raw_result": result})
            report_path = self._write_vci_status_report(clean_result, workspace_name=workspace_name, local_path=local_path)
            summary = self._summarize_vci_status(clean_result, report_path)
            return self._api_response(True, "vci_status", result=summary)
        except Exception as e:
            return self._api_response(False, "vci_status", error=self._safe_error_message(e), result={"status": "failed"})

    def api_ensure_vci_workspace(self, workspace_name: str = None, mapping_name: str = None, local_path: str = None, create_if_missing: bool = True, update_existing_mapping: bool = False, update_existing_workspace: bool = False, new_workspace_name: str = None, target_object_name: str = None, relative_workspace_path: str = None):
        try:
            result = self.manager.ensure_vci_workspace(
                workspace_name=workspace_name,
                mapping_name=mapping_name,
                local_path=local_path,
                create_if_missing=bool(create_if_missing),
                update_existing_mapping=bool(update_existing_mapping),
                update_existing_workspace=bool(update_existing_workspace),
                new_workspace_name=new_workspace_name,
                target_object_name=target_object_name,
                relative_workspace_path=relative_workspace_path,
            )
            ok = str(result.get("status", "")).lower() not in {"failed", "vci_workspace_missing", "tia_vci_unavailable"} if isinstance(result, dict) else True
            return self._api_response(ok, "ensure_vci_workspace", result=self._strip_invalid_unicode(result), error=None if ok else result.get("status"))
        except Exception as e:
            return self._api_response(False, "ensure_vci_workspace", error=self._safe_error_message(e), result={"status": "failed"})

    def api_vci_update_workspace(self, workspace_name: str = None, local_path: str = None, new_workspace_name: str = None):
        try:
            result = self.manager.vci_update_workspace(
                workspace_name=workspace_name,
                local_path=local_path,
                new_workspace_name=new_workspace_name,
            )
            status = str(result.get("status", "")).lower() if isinstance(result, dict) else ""
            ok = status in {"ok", "unchanged"}
            return self._api_response(ok, "vci_update_workspace", result=self._strip_invalid_unicode(result), error=None if ok else result.get("error") or result.get("status"))
        except Exception as e:
            return self._api_response(False, "vci_update_workspace", error=self._safe_error_message(e), result={"status": "failed"})

    def api_vci_pull(self, workspace_name: str = None, mapping_name: str = None, local_path: str = None, force: bool = False, target_object_name: str = None, relative_workspace_path: str = None):
        try:
            result = self.manager.vci_pull(workspace_name=workspace_name, mapping_name=mapping_name, local_path=local_path, force=bool(force), target_object_name=target_object_name, relative_workspace_path=relative_workspace_path)
            ok = str(result.get("status", "")).lower() not in {"failed"} if isinstance(result, dict) else True
            return self._api_response(ok, "vci_pull", result=self._strip_invalid_unicode(result), error=None if ok else result.get("error"))
        except Exception as e:
            return self._api_response(False, "vci_pull", error=self._safe_error_message(e), result={"status": "failed"})

    def api_vci_push(self, workspace_name: str = None, mapping_name: str = None, local_path: str = None, dry_run: bool = True, compile_after: bool = False, target_object_name: str = None, relative_workspace_path: str = None):
        try:
            result = self.manager.vci_push(workspace_name=workspace_name, mapping_name=mapping_name, local_path=local_path, dry_run=bool(dry_run), compile=bool(compile_after), target_object_name=target_object_name, relative_workspace_path=relative_workspace_path)
            status = str(result.get("status", "")).lower() if isinstance(result, dict) else ""
            ok = status not in {"failed", "pushed_compile_failed", "pushed_save_failed"}
            error = None
            if status == "pushed_compile_failed":
                compile_result = (result or {}).get("compile_result") or {}
                error_count = int(compile_result.get("error_count", 0) or 0)
                error = f"VCI push succeeded but compile finished with {error_count} error(s)"
            elif status == "pushed_save_failed":
                save_result = (result or {}).get("post_compile_save_result") or (result or {}).get("save_result") or {}
                error = f"VCI push succeeded but TIA project Save() failed: {save_result.get('error') or 'unknown error'}"
            elif not ok:
                error = result.get("error")
            return self._api_response(ok, "vci_push", result=self._strip_invalid_unicode(result), error=error)
        except Exception as e:
            return self._api_response(False, "vci_push", error=self._safe_error_message(e), result={"status": "failed"})

    def api_sync_tag_table(self, tag_table_name: str, source_path: str = None, xml_path: str = None, dry_run: bool = True, compile_after: bool = False, create_if_missing: bool = False, target_group_path: str = ""):
        try:
            result = self.manager.sync_tag_table(
                tag_table_name,
                source_path=source_path,
                xml_path=xml_path,
                dry_run=dry_run,
                compile=compile_after,
                create_if_missing=create_if_missing,
                target_group_path=target_group_path or "",
            )
            ok = result.get("status") not in ("write_failed", "validation_failed") if isinstance(result, dict) else True
            return self._api_response(ok, "sync_tag_table", result=result, error=None if ok else result.get("error"))
        except Exception as e:
            return self._api_response(False, "sync_tag_table", error=str(e), result={"status": "failed"})

    def api_delete_plc_objects(self, objects=None, dry_run: bool = True, confirmation: str = "", compile_after: bool = False):
        try:
            result = self.manager.delete_plc_objects(
                objects=objects or [], dry_run=dry_run, confirmation=confirmation or "", compile=compile_after
            )
            ok = result.get("status") not in {"validation_failed", "confirmation_required", "written_compile_failed"}
            return self._api_response(ok, "delete_plc_objects", result=result, error=None if ok else result.get("error"))
        except Exception as e:
            return self._api_response(False, "delete_plc_objects", error=self._safe_error_message(e), result={"status": "failed"})

    def api_sync_plc_type(self, type_name: str, source_path: str = None, xml_path: str = None, dry_run: bool = False, compile_after: bool = True, create_if_missing: bool = False, target_group_path: str = ""):
        try:
            result = self.manager.sync_plc_type(
                type_name,
                source_path=source_path,
                xml_path=xml_path,
                dry_run=dry_run,
                compile=compile_after,
                create_if_missing=create_if_missing,
                target_group_path=target_group_path or "",
            )
            ok = result.get("status") not in ("write_failed", "validation_failed") if isinstance(result, dict) else True
            return self._api_response(ok, "sync_plc_type", result=result, error=None if ok else result.get("error"))
        except Exception as e:
            return self._api_response(False, "sync_plc_type", error=str(e), result={"status": "failed"})

    def api_analyze_block(self, block_name: str, network_index: int = None):
        if not self.manager.connected:
            return self._api_response(False, "analyze_block", error="未连接")
        block = self.manager._find_block_recursive(self.manager.plc_software.BlockGroup, block_name)
        if not block:
            return self._api_response(False, "analyze_block", error=f"未找到目标块: {block_name}")
        raw = self.manager.read_block(block_name)
        language = str(getattr(block, "ProgrammingLanguage", "UNKNOWN") or "UNKNOWN")
        schema_context = self._build_schema_context(language, operation="analyze_block", block_name=block_name)
        schema_excerpts = self._build_schema_excerpts(schema_context) if schema_context.get("required") else {
            "attached": False,
            "reason": "Schema excerpt is not required for this block language.",
            "files": [],
            "warnings": [],
        }
        analysis = self._api_lad_analysis(block_name, raw, network_index=network_index)
        analysis.update({
            "language": language,
            "raw_preview": raw[:8000],
            "schema_context": schema_context,
            "schema_context_attached": bool(schema_excerpts.get("attached")),
            "schema_excerpts": schema_excerpts,
        })
        return self._api_response(
            True,
            "analyze_block",
            analysis=analysis,
            schema_context=schema_context,
            schema_context_attached=bool(schema_excerpts.get("attached")),
            schema_excerpts=schema_excerpts,
        )

    def api_patch_lad_network(self, block_name: str, network_index: int, network_xml: str, mode: str = "full_network_replace", intent=None):
        schema_context = self._block_schema_context(block_name, operation="patch_lad_network")
        if schema_context.get("required") and not schema_context.get("enabled"):
            return self._api_response(
                False,
                "patch_lad_network",
                error="PublicAPI schema context is required for LAD/FBD/GRAPH patching but could not be resolved.",
                block_name=block_name,
                network_index=network_index,
                mode=mode,
                schema_context=schema_context,
            )
        result = self.manager.patch_lad_network(block_name, network_index, network_xml, mode=mode, intent=intent)
        ok = not str(result or "").startswith("❌")
        artifact = self._api_artifact("patch_result", result, block_name=block_name, network_index=network_index, mode=mode)
        return self._api_response(ok, "patch_lad_network", block_name=block_name, network_index=network_index, mode=mode, artifact=artifact, schema_context=schema_context)

    def api_compile(self, max_messages: int = 500, *, warmup_for=None):
        try:
            if warmup_for is not None:
                if not getattr(self.manager, "shared_broker", False):
                    raise RuntimeError("Offline preparation requires the shared broker")
                result = self.manager.compile_plc(max_messages=max_messages, save_project=False, diagnostics_only=True)
                result["warmup"] = True
            else:
                result = self.manager.compile_plc(max_messages=max_messages)
            ok = compile_result_ok(result)
            error = None
            if not ok:
                error_count = int(result.get("error_count", 0) or 0)
                error = f"PLC compile finished with {error_count} error(s)"
            return self._api_response(ok, "compile", result=result, error=error)
        except Exception as e:
            return self._api_response(
                False,
                "compile",
                error=self._safe_error_message(e),
                result={"status": "failed", "error_count": -1, "messages": []},
            )

    def api_read_analyze_patch_compile(self, block_name: str, network_index: int, network_xml: str, intent=None):
        schema_context = self._block_schema_context(block_name, operation="pipeline")
        if schema_context.get("required") and not schema_context.get("enabled"):
            return self._api_response(
                False,
                "pipeline",
                error="PublicAPI schema context is required for LAD/FBD/GRAPH pipeline patching but could not be resolved.",
                schema_context=schema_context,
            )
        read_result = self.api_read_block(block_name)
        analyze_result = self.api_analyze_block(block_name, network_index=network_index)
        patch_result = self.api_patch_lad_network(block_name, network_index, network_xml, intent=intent)
        compile_result = self.api_compile() if patch_result.get("ok") else self._api_response(False, "compile", error="patch failed; compile skipped")
        pipeline = {
            "read": read_result,
            "analyze": analyze_result,
            "patch": patch_result,
            "compile": compile_result,
        }
        return self._api_response(
            bool(patch_result.get("ok") and compile_result.get("ok")),
            "pipeline",
            pipeline=pipeline,
            schema_context=schema_context,
        )

    def api_clone_project(self, **payload):
        try:
            result = self.manager.clone_project(
                source_path=payload.get("source_path") or payload.get("source_ap20_path"),
                target_dir=payload.get("target_dir"),
                new_project_name=payload.get("new_project_name") or payload.get("project_name"),
                overwrite=bool(payload.get("overwrite", False)),
            )
            return self._api_response(True, "clone_project", result=result)
        except Exception as e:
            return self._api_response(False, "clone_project", error=self._safe_error_message(e))

    def api_open_project(self, **payload):
        try:
            result = self.manager.open_project(
                project_path=payload.get("project_path") or payload.get("ap20_path"),
                mode=payload.get("mode") or "open_with_upgrade",
                with_ui=bool(payload.get("with_ui", True)),
                tia_version=payload.get("tia_version"),
                target_plc_name=payload.get("target_plc_name") or payload.get("plc_name"),
                force=bool(payload.get("force", False)),
            )
            return self._api_response(True, "open_project", result=result, connection=self.connection_snapshot())
        except Exception as e:
            return self._api_response(False, "open_project", error=self._safe_error_message(e))

    def api_close_project(self, **payload):
        try:
            result = self.manager.close_project(save=bool(payload.get("save", True)))
            return self._api_response(True, "close_project", result=result)
        except Exception as e:
            return self._api_response(False, "close_project", error=self._safe_error_message(e))

    def api_archive_project(self, **payload):
        try:
            result = self.manager.archive_project(
                target_directory=payload.get("target_directory") or payload.get("target_dir"),
                target_name=payload.get("target_name") or payload.get("archive_name"),
                archivation_mode=payload.get("archivation_mode") or payload.get("mode") or "Compressed",
                save_before=bool(payload.get("save_before", True)),
            )
            return self._api_response(True, "archive_project", result=result, connection=self.connection_snapshot())
        except Exception as e:
            return self._api_response(False, "archive_project", error=self._safe_error_message(e))

    def api_retrieve_project(self, **payload):
        try:
            isolate = payload.get("isolate")
            if isolate is None:
                isolate = True
            result = self.manager.retrieve_project(
                archive_path=payload.get("archive_path") or payload.get("source_path"),
                target_directory=payload.get("target_directory") or payload.get("target_dir"),
                mode=payload.get("mode") or "retrieve_with_upgrade",
                with_ui=bool(payload.get("with_ui", False)),
                tia_version=payload.get("tia_version"),
                target_plc_name=payload.get("target_plc_name") or payload.get("plc_name"),
                isolate=bool(isolate),
                close_current=bool(payload.get("close_current", False)),
                force=bool(payload.get("force", False)),
            )
            return self._api_response(
                True,
                "retrieve_project",
                result=result,
                connection=self.connection_snapshot() if result.get("bound_to_session") else None,
            )
        except Exception as e:
            return self._api_response(False, "retrieve_project", error=self._safe_error_message(e))

    def api_hw_list(self, **payload):
        try:
            result = self.manager.hw_list(
                include_device_items=bool(payload.get("include_device_items", True)),
                include_subnets=bool(payload.get("include_subnets", True)),
                export_aml=bool(payload.get("export_aml", True)),
                full=bool(payload.get("full", True)),
                output_path=payload.get("output_path"),
            )
            preview = json.dumps(result, ensure_ascii=False)[:12000]
            return self._api_response(True, "hw_list", result=result, artifact=self._api_artifact("hw_list", preview))
        except Exception as e:
            return self._api_response(False, "hw_list", error=self._safe_error_message(e))

    def api_hw_read_device(self, **payload):
        try:
            result = self.manager.hw_read_device(device_name=payload.get("device_name"))
            preview = json.dumps(result, ensure_ascii=False)[:12000]
            return self._api_response(True, "hw_read_device", result=result, artifact=self._api_artifact("hw_read_device", preview))
        except Exception as e:
            return self._api_response(False, "hw_read_device", error=self._safe_error_message(e))

    def api_hw_catalog_search(self, **payload):
        try:
            result = self.manager.hw_catalog_search(
                filter_string=payload.get("filter_string") or payload.get("filter") or "",
                parent_type_identifier=payload.get("parent_type_identifier") or payload.get("parent_type_id"),
                limit=int(payload.get("limit", 25)),
            )
            return self._api_response(True, "hw_catalog_search", result=result)
        except Exception as e:
            return self._api_response(False, "hw_catalog_search", error=self._safe_error_message(e))

    def api_hw_create_device(self, **payload):
        try:
            result = self.manager.hw_create_device(
                type_identifier=payload.get("type_identifier") or payload.get("type_id"),
                device_item_name=payload.get("device_item_name") or payload.get("item_name"),
                device_name=payload.get("device_name"),
                dry_run=bool(payload.get("dry_run", False)),
            )
            return self._api_response(result.get("status") != "failed", "hw_create_device", result=result)
        except Exception as e:
            return self._api_response(False, "hw_create_device", error=self._safe_error_message(e))

    def api_hw_set_attributes(self, **payload):
        try:
            result = self.manager.hw_set_attributes(
                device_name=payload.get("device_name"),
                attributes=payload.get("attributes") or {},
                device_item_path=payload.get("device_item_path") or payload.get("item_path"),
                dry_run=bool(payload.get("dry_run", False)),
                batch=bool(payload.get("batch", False)),
            )
            ok = not (isinstance(result, dict) and result.get("status") == "failed")
            return self._api_response(ok, "hw_set_attributes", result=result, error=None if ok else str(result.get("error") or result.get("attribute_errors")))
        except Exception as e:
            return self._api_response(False, "hw_set_attributes", error=self._safe_error_message(e))

    def api_hw_delete_device(self, **payload):
        try:
            result = self.manager.hw_delete_device(
                device_name=payload.get("device_name"),
                dry_run=bool(payload.get("dry_run", False)),
            )
            ok = result.get("status") != "failed" if isinstance(result, dict) else True
            return self._api_response(ok, "hw_delete_device", result=result)
        except Exception as e:
            return self._api_response(False, "hw_delete_device", error=self._safe_error_message(e))

    def api_hw_set_module_start_address(self, **payload):
        try:
            result = self.manager.hw_set_module_start_address(
                device_name=payload.get("device_name"),
                module_name=payload.get("module_name"),
                io_type=payload.get("io_type"),
                start=payload.get("start"),
                dry_run=bool(payload.get("dry_run", False)),
            )
            ok = (
                result.get("status") == "dry_run" or bool(result.get("ok"))
                if isinstance(result, dict)
                else True
            )
            return self._api_response(ok, "hw_set_module_start_address", result=result)
        except Exception as e:
            return self._api_response(False, "hw_set_module_start_address", error=self._safe_error_message(e))

    def api_hw_assign_io_system(self, **payload):
        try:
            result = self.manager.hw_assign_io_system(
                controller_device_name=payload.get("controller_device_name"),
                remote_device_name=payload.get("remote_device_name"),
                subnet_name=payload.get("subnet_name"),
                io_system_name=payload.get("io_system_name"),
                controller_interface_path=payload.get("controller_interface_path"),
                remote_interface_path=payload.get("remote_interface_path"),
                remote_connector_index=int(payload.get("remote_connector_index", 0)),
                dry_run=bool(payload.get("dry_run", False)),
            )
            ok = bool(result.get("ok")) if isinstance(result, dict) else True
            return self._api_response(ok, "hw_assign_io_system", result=result)
        except Exception as e:
            return self._api_response(False, "hw_assign_io_system", error=self._safe_error_message(e))

    def api_hw_plug_module(self, **payload):
        try:
            slot_raw = payload.get("slot", None)
            slot = None if slot_raw is None or slot_raw == "" else int(slot_raw)
            slot_range = payload.get("slot_range")
            if isinstance(slot_range, str):
                slot_range = [int(x) for x in slot_range.replace(";", ",").split(",") if x.strip()]
            result = self.manager.hw_plug_module(
                device_name=payload.get("device_name"),
                type_identifier=payload.get("type_identifier") or payload.get("type_id"),
                module_name=payload.get("module_name"),
                slot=slot,
                dry_run=bool(payload.get("dry_run", False)),
                parent_path=payload.get("parent_path") or payload.get("parent"),
                auto_probe=bool(payload.get("auto_probe", True)),
                slot_range=slot_range,
            )
            return self._api_response(True, "hw_plug_module", result=result)
        except Exception as e:
            return self._api_response(False, "hw_plug_module", error=self._safe_error_message(e))

    def api_hw_read_module_addresses(self, **payload):
        try:
            result = self.manager.hw_read_module_addresses(payload.get("device_name"))
            return self._api_response(True, "hw_read_module_addresses", result=result)
        except Exception as e:
            return self._api_response(False, "hw_read_module_addresses", error=self._safe_error_message(e))

    def api_hw_list_profidrive_identifiers(self, **payload):
        try:
            result = self.manager.hw_list_profidrive_identifiers(
                device_name_prefix=payload.get("device_name_prefix", "SRV_"),
                telegram_suffix=payload.get("telegram_suffix", "~驱动对象_1~标准报文_111_PZD-12_12"),
            )
            return self._api_response(True, "hw_list_profidrive_identifiers", result=result)
        except Exception as e:
            return self._api_response(False, "hw_list_profidrive_identifiers", error=self._safe_error_message(e))

    def api_hw_rename_gsd_dap(self, **payload):
        try:
            also = payload.get("also_rename_device")
            if also is None:
                also = True
            result = self.manager.hw_rename_gsd_dap(
                device_name=payload.get("device_name"),
                dap_name=payload.get("dap_name"),
                dry_run=bool(payload.get("dry_run", False)),
                also_rename_device=bool(also),
            )
            ok = result.get("status") != "failed" if isinstance(result, dict) else True
            return self._api_response(ok, "hw_rename_gsd_dap", result=result)
        except Exception as e:
            return self._api_response(False, "hw_rename_gsd_dap", error=self._safe_error_message(e))

    def api_vci_push_workspace_all(self, **payload):
        try:
            result = self.manager.vci_push_workspace_all(
                workspace_name=payload.get("workspace_name"),
                local_path=payload.get("local_path"),
                dry_run=bool(payload.get("dry_run", True)),
                force=bool(payload.get("force", False)),
                compile_after=bool(payload.get("compile", False)),
                relative_paths=payload.get("relative_paths"),
                auto_detect=bool(payload.get("auto_detect", False)),
            )
            status = str(result.get("status", "")).lower()
            ok = status in {"pushed", "dry_run", "nothing_to_push"}
            error = None if ok else (
                "VCI workspace push did not complete cleanly; inspect result.report_path and failed items."
            )
            return self._api_response(ok, "vci_push_workspace_all", result=self._strip_invalid_unicode(result), error=error)
        except Exception as e:
            return self._api_response(False, "vci_push_workspace_all", error=self._safe_error_message(e))

    def api_vci_compare_workspace(self, **payload):
        try:
            result = self.manager.vci_compare_workspace(
                workspace_name=payload.get("workspace_name"),
                local_path=payload.get("local_path"),
                relative_paths=payload.get("relative_paths"),
            )
            ok = str(result.get("status", "")).lower() == "dry_run"
            error = None if ok else "VCI workspace comparison failed; inspect result.report_path."
            return self._api_response(ok, "vci_compare_workspace", result=self._strip_invalid_unicode(result), error=error)
        except Exception as e:
            return self._api_response(False, "vci_compare_workspace", error=self._safe_error_message(e))

    def api_vci_pull_workspace_changed(self, **payload):
        try:
            result = self.manager.vci_pull_workspace_changed(
                workspace_name=payload.get("workspace_name"),
                local_path=payload.get("local_path"),
                dry_run=bool(payload.get("dry_run", True)),
                force=bool(payload.get("force", False)),
                relative_paths=payload.get("relative_paths"),
            )
            status = str(result.get("status", "")).lower()
            ok = status in {"dry_run", "pulled", "up_to_date", "partial", "blocked"}
            error = None if ok else "VCI incremental pull failed; inspect result.report_path."
            return self._api_response(ok, "vci_pull_workspace_changed", result=self._strip_invalid_unicode(result), error=error)
        except Exception as e:
            return self._api_response(False, "vci_pull_workspace_changed", error=self._safe_error_message(e))

    def api_vci_connect_blocks(self, **payload):
        try:
            result = self.manager.vci_connect_blocks(
                workspace_name=payload.get("workspace_name"),
                local_path=payload.get("local_path"),
                discover_unmapped=bool(payload.get("discover_unmapped", False)),
                block_names=payload.get("block_names"),
                relative_paths=payload.get("relative_paths"),
                pull=bool(payload.get("pull", False)),
                push=bool(payload.get("push", False)),
                require_local_file=bool(payload.get("require_local_file", True)),
                save_project=bool(payload.get("save_project", True)),
            )
            ok = str(result.get("status", "")).lower() == "ok"
            return self._api_response(ok, "vci_connect_blocks", result=self._strip_invalid_unicode(result))
        except Exception as e:
            return self._api_response(False, "vci_connect_blocks", error=self._safe_error_message(e))

    # action -> (TiaEngineeringExtService method, allowed payload keys)
    _EXTENSION_ACTIONS = {
        "ext_cross_references": ("cross_references", ("object_names", "object_kind", "filter", "access_filter", "max_depth", "max_locations")),
        "ext_unused_tags": ("unused_tags", ("tag_table_names", "max_tags")),
        "ext_db_start_values": ("db_start_values", ("block_name", "member_paths", "values", "dry_run", "confirmation", "max_members")),
        "ext_hw_change_type": ("hw_change_type", ("device_name", "type_identifier", "device_item_path", "dry_run", "confirmation")),
        "ext_vci_fix_mappings": ("vci_fix_mappings", ("workspace_name", "items", "dry_run", "confirmation")),
        "ext_vci_initialize_status": ("vci_initialize_status", ("workspace_name", "local_path", "relative_paths", "dry_run", "confirmation")),
        "ext_vci_rebuild_workspace": ("vci_rebuild_workspace", ("workspace_name", "local_path", "dry_run", "confirmation", "initialize_unknown")),
        "ext_change_transaction": ("change_transaction", ("workspace_name", "local_path", "relative_paths", "dry_run", "confirmation", "compile", "backup", "use_transaction", "force", "auto_detect", "expected_digest", "require_all_changed", "create_blocks")),
        "ext_vci_dirty_files": ("vci_dirty_files", ("local_path",)),
        "ext_vci_prepare_edit": ("vci_prepare_edit", ("workspace_name", "local_path", "block_names", "relative_paths", "dry_run")),
        "ext_fingerprint": ("fingerprint", ("address", "mode_name", "pc_interface_name", "pc_interface_number", "save_path", "compare_with")),
    }
    _EXTENSION_FAILED_STATES = {
        "failed", "partial", "validation_failed", "confirmation_required", "preflight_failed",
        "rolled_back", "changed_unverified", "applied_compile_failed", "applied_save_failed", "attention",
    }

    def api_extension(self, action: str, payload: dict):
        if action == "ext_change_transaction" and "expected_target" in payload:
            raise RuntimeError("Expected target must be checked by the shared session")
        method_name, allowed = self._EXTENSION_ACTIONS[action]
        kwargs = {key: payload[key] for key in allowed if key in payload and payload[key] is not None}
        try:
            ext = self.manager._engineering_ext
            if ext is None:
                raise RuntimeError("engineering extension service is not initialized")
            result = getattr(ext, method_name)(**kwargs)
            status = str(result.get("status", "")) if isinstance(result, dict) else ""
            ok = status not in self._EXTENSION_FAILED_STATES
            error = None if ok else (result.get("error") if isinstance(result, dict) else None) or status
            if action == "ext_change_transaction":
                ok = status in {"dry_run_ok","applied","nothing_to_push"}
                if not ok and status not in {"confirmation_required","validation_failed","preflight_failed","rolled_back"}:
                    error = dict(code="TRANSACTION."+str(status or "unknown").upper(),category="verification",
                                 message=error or "Unrecognized transaction result",
                                 outcome="unknown" if status not in {"applied_compile_failed","partial"} else "partial")
            return self._api_response(
                ok, action, result=self._strip_invalid_unicode(result),
                error=error,
            )
        except Exception as e:
            return self._api_response(False, action, error=self._safe_error_message(e), result={"status": "failed"})

    def dispatch_api(self, action: str, payload=None):
        payload = payload or {}
        raw_action = str(action or "").strip()
        normalized_action = raw_action.lower().replace("-", "_").replace(" ", "_")
        if normalized_action.startswith("superplc_"):
            normalized_action = normalized_action[len("superplc_"):]

        if "superplc_" + normalized_action in WEB_SPECS:
            changing = "superplc_" + normalized_action in WEB_CHANGES
            try:
                result = self.manager._webapi_service.dispatch("superplc_" + normalized_action, payload)
                if changing and result.get("ok") is False:
                    outcome = result.get("outcome", "unknown")
                    issue = result.get("error") or {}
                    code = issue.get("code") if isinstance(issue, dict) else None
                    return self._api_response(False, normalized_action, result=self._strip_invalid_unicode(result),
                                              error=dict(code="WEBAPI." + str(code or outcome.upper()),
                                                         category="webapi", outcome=outcome, retryable=False,
                                                         message=f"Web API outcome: {outcome}. Check the individual results. Do not replay."))
                if normalized_action in ("webapi_read", "webapi_cpu_status") and not result.get("good"):
                    issue = result.get("error") or result.get("errors", {}).get("Plc.ReadOperatingMode")
                    return self._api_response(False, normalized_action, result=result,
                                              error=issue or "Bad Web API sample.")
                if normalized_action == "webapi_cpu_info" and not result.get("values"):
                    return self._api_response(False, normalized_action, result=result,
                                              error="No requested CPU information available. Check result.errors.")
                return self._api_response(True, normalized_action, result=self._strip_invalid_unicode(result))
            except Exception as exc:
                state = getattr(exc, "state", "not_sent" if isinstance(exc, (ValueError, TypeError)) else "unknown")
                outcome = "rejected" if state == "failed" else state
                return self._api_response(False, normalized_action, error=dict(
                    code="WEBAPI." + str(getattr(exc, "code", "ERROR")),
                    outcome=outcome if changing else "no_side_effect", retryable=False,
                    category="webapi", message=self._safe_error_message(exc)))

        if normalized_action in self._EXTENSION_ACTIONS:
            return self.api_extension(normalized_action, payload)

        if normalized_action in {"hmi_export_connection", "hmi_import_connection", "hmi_generate_layout", "hmi_save_project", "hmi_replace_screen", "hmi_organize_folders"}:
            try:
                result = getattr(self.manager, normalized_action)(**payload)
                return self._api_response(True, normalized_action, result=result)
            except Exception as exc:
                return self._api_response(False, normalized_action, error=self._safe_error_message(exc))

        if normalized_action == "status":
            return self.api_status(include_tree_preview=payload.get("include_tree_preview", True))
        if normalized_action == "connect":
            return self.api_connect(
                target_pid=payload.get("target_pid"),
                selection_index=payload.get("selection_index"),
                selection_label=payload.get("selection_label"),
                project_name=payload.get("project_name"),
                target_plc_name=payload.get("target_plc_name"),
                target_hmi_name=payload.get("target_hmi_name"),
            )
        if normalized_action == "online_configuration":
            return self.api_online_configuration()
        if normalized_action == "online_status":
            return self.api_online_status()
        if normalized_action == "online_connect":
            return self.api_online_connect(**payload)
        if normalized_action == "online_disconnect":
            return self.api_online_disconnect()
        if normalized_action == "online_compare_software":
            return self.api_online_compare_software()
        if normalized_action == "watch_table_list":
            return self.api_watch_table_list()
        if normalized_action == "watch_table_export":
            return self.api_watch_table_export(**payload)
        if normalized_action == "watch_table_import":
            return self.api_watch_table_import(**payload)
        if normalized_action == "download_preview":
            return self.api_download_preview(**payload)
        if normalized_action == "download_apply":
            return self.api_download_apply(**payload)
        if normalized_action == "upload_preview":
            return self.api_upload_preview(**payload)
        if normalized_action == "upload_apply":
            return self.api_upload_apply(**payload)
        if normalized_action in {
            "opcua_endpoints",
            "opcua_trust_preview",
            "opcua_trust_apply",
            "opcua_connect",
            "opcua_status",
            "opcua_disconnect",
            "opcua_browse",
            "opcua_resolve",
            "opcua_read",
            "opcua_read_many",
            "opcua_subscribe",
            "opcua_subscribe_alarms",
            "opcua_poll",
            "opcua_unsubscribe",
            "opcua_write_preview",
            "opcua_write_apply",
        }:
            return self.api_opcua(normalized_action, **payload)
        if normalized_action in {
            "s7_probe",
            "s7_connect",
            "s7_status",
            "s7_disconnect",
            "s7_catalog_build",
            "s7_catalog_build_project",
            "s7_catalog_status",
            "s7_resolve",
            "s7_read",
            "s7_read_many",
            "s7_watch",
            "s7_poll",
            "s7_unwatch",
            "s7_write_preview",
            "s7_write_apply",
        }:
            return self.api_s7(normalized_action, **payload)
        if normalized_action == "read_block":
            return self.api_read_block(payload.get("target_blocks") or payload.get("block_name") or payload.get("blocks"))
        if normalized_action == "read_tag_table":
            return self.api_read_tag_table(payload.get("target_tag_tables") or payload.get("tag_table_name") or payload.get("tag_tables"))
        if normalized_action == "read_plc_type":
            return self.api_read_plc_type(payload.get("target_types") or payload.get("type_name") or payload.get("types"))
        if normalized_action == "read_hmi":
            return self.api_read_hmi(payload.get("element_type"), payload.get("element_name"))
        if normalized_action == "hmi_list":
            return self.api_hmi_list()
        if normalized_action == "hmi_connect":
            return self.api_hmi_connect(payload.get("target_hmi_name"))
        if normalized_action == "hmi_status":
            return self.api_hmi_status()
        if normalized_action == "hmi_list_screens":
            return self.api_hmi_list_screens(**payload)
        if normalized_action == "hmi_export_screen":
            return self.api_hmi_export_screen(**payload)
        if normalized_action == "hmi_import_screen":
            return self.api_hmi_import_screen(**payload)
        if normalized_action == "hmi_list_screen_templates":
            return self.api_hmi_list_screen_templates(**payload)
        if normalized_action == "hmi_export_screen_template":
            return self.api_hmi_export_screen_template(**payload)
        if normalized_action == "hmi_import_screen_template":
            return self.api_hmi_import_screen_template(**payload)
        if normalized_action == "hmi_list_tags":
            return self.api_hmi_list_tags(**payload)
        if normalized_action == "hmi_list_connections":
            return self.api_hmi_list_connections()
        if normalized_action == "hmi_export_tag_table":
            return self.api_hmi_export_tag_table(**payload)
        if normalized_action == "hmi_import_tag_table":
            return self.api_hmi_import_tag_table(**payload)
        if normalized_action == "hmi_delete_tags":
            return self.api_hmi_delete_tags(**payload)
        if normalized_action == "hmi_export_text_list":
            return self.api_hmi_export_text_list(**payload)
        if normalized_action == "hmi_compile":
            return self.api_hmi_compile(**payload)
        if normalized_action in {
            "hmi_transfer_capabilities",
            "hmi_transfer_preview",
            "hmi_transfer_apply",
            "hmi_transfer_status",
            "hmi_transfer_cancel",
        }:
            return self.api_hmi_transfer(normalized_action, **payload)
        if normalized_action == "hmi_ensure_tag":
            return self.api_hmi_ensure_tag(**payload)
        if normalized_action == "hmi_patch_artifacts":
            return self.api_hmi_patch_artifacts(**payload)
        if normalized_action == "hmi_setup_station_screen":
            return self.api_hmi_setup_station_screen(**payload)
        if normalized_action == "hmi_write_step_text_list":
            return self.api_hmi_write_step_text_list(**payload)
        if normalized_action == "hmi_import_text_list":
            return self.api_hmi_import_text_list(**payload)
        if normalized_action == "hmi_list_text_lists":
            return self.api_hmi_list_text_lists(**payload)
        if normalized_action == "hmi_read_text_list":
            return self.api_hmi_read_text_list(**payload)
        if normalized_action == "hmi_write_text_list":
            return self.api_hmi_write_text_list(**payload)
        if normalized_action == "hmi_sync_alarm_text_lists_from_plc":
            return self.api_hmi_sync_alarm_text_lists_from_plc(**payload)
        if normalized_action == "set_block_numbers":
            try:
                result = self.manager.set_block_numbers(
                    payload.get("assignments") or [],
                    dry_run=bool(payload.get("dry_run", True)),
                    save=bool(payload.get("save", True)),
                )
                ok = str(result.get("status", "")).lower() in {"dry_run", "set"}
                return self._api_response(ok, "set_block_numbers", result=self._strip_invalid_unicode(result))
            except Exception as e:
                return self._api_response(False, "set_block_numbers", error=self._safe_error_message(e))
        if normalized_action == "write_scl_block":
            return self.api_write_scl_block(
                payload.get("block_name"),
                payload.get("source_path"),
                dry_run=bool(payload.get("dry_run", True)),
                compile_after=bool(payload.get("compile", False)),
            )
        if normalized_action == "export_workspace":
            return self.api_export_workspace(
                output_dir=payload.get("output_dir"),
                include_xml=bool(payload.get("include_xml", True)),
                include_sources=bool(payload.get("include_sources", True)),
                overwrite=bool(payload.get("overwrite", True)),
            )
        if normalized_action == "ensure_workspace_current":
            return self.api_ensure_workspace_current(
                auto_export=bool(payload.get("auto_export", True)),
                force_refresh=bool(payload.get("force_refresh", False)),
            )
        if normalized_action == "vci_status":
            return self.api_vci_status(
                workspace_name=payload.get("workspace_name"),
                mapping_name=payload.get("mapping_name"),
                local_path=payload.get("local_path"),
            )
        if normalized_action == "ensure_vci_workspace":
            return self.api_ensure_vci_workspace(
                workspace_name=payload.get("workspace_name"),
                mapping_name=payload.get("mapping_name"),
                local_path=payload.get("local_path"),
                create_if_missing=bool(payload.get("create_if_missing", True)),
                update_existing_mapping=bool(payload.get("update_existing_mapping", False)),
                update_existing_workspace=bool(payload.get("update_existing_workspace", False)),
                new_workspace_name=payload.get("new_workspace_name"),
                target_object_name=payload.get("target_object_name"),
                relative_workspace_path=payload.get("relative_workspace_path"),
            )
        if normalized_action == "vci_update_workspace":
            return self.api_vci_update_workspace(
                workspace_name=payload.get("workspace_name"),
                local_path=payload.get("local_path"),
                new_workspace_name=payload.get("new_workspace_name"),
            )
        if normalized_action == "vci_pull":
            return self.api_vci_pull(
                workspace_name=payload.get("workspace_name"),
                mapping_name=payload.get("mapping_name"),
                local_path=payload.get("local_path"),
                force=bool(payload.get("force", False)),
                target_object_name=payload.get("target_object_name"),
                relative_workspace_path=payload.get("relative_workspace_path"),
            )
        if normalized_action in {"vci_push", "vci_sync_back"}:
            return self.api_vci_push(
                workspace_name=payload.get("workspace_name"),
                mapping_name=payload.get("mapping_name"),
                local_path=payload.get("local_path"),
                dry_run=bool(payload.get("dry_run", True)),
                compile_after=bool(payload.get("compile", False)),
                target_object_name=payload.get("target_object_name"),
                relative_workspace_path=payload.get("relative_workspace_path"),
            )
        if normalized_action == "analyze_block":
            return self.api_analyze_block(payload.get("block_name"), network_index=payload.get("network_index"))
        if normalized_action == "patch_lad_network":
            return self.api_patch_lad_network(
                payload.get("block_name"),
                payload.get("network_index"),
                payload.get("network_xml") or payload.get("xml") or "",
                mode=payload.get("mode") or payload.get("patch_mode") or "full_network_replace",
                intent=payload.get("intent"),
            )
        if normalized_action == "create_db":
            return self.api_create_db(**payload)
        if normalized_action == "write_db_values":
            return self.api_write_db_values(**payload)
        if normalized_action == "sync_db":
            return self.api_sync_db(**payload)
        if normalized_action == "sync_tag_table":
            return self.api_sync_tag_table(
                tag_table_name=payload.get("tag_table_name") or payload.get("table_name"),
                source_path=payload.get("source_path"),
                xml_path=payload.get("xml_path"),
                dry_run=bool(payload.get("dry_run", True)),
                compile_after=bool(payload.get("compile", False)),
                create_if_missing=bool(payload.get("create_if_missing", False)),
                target_group_path=payload.get("target_group_path") or payload.get("group_path") or "",
            )
        if normalized_action == "delete_plc_objects":
            return self.api_delete_plc_objects(
                objects=payload.get("objects") or [],
                dry_run=bool(payload.get("dry_run", True)),
                confirmation=payload.get("confirmation") or "",
                compile_after=bool(payload.get("compile", False)),
            )
        if normalized_action == "sync_plc_type":
            return self.api_sync_plc_type(
                type_name=payload.get("type_name") or payload.get("plc_type_name"),
                source_path=payload.get("source_path"),
                xml_path=payload.get("xml_path"),
                dry_run=bool(payload.get("dry_run", False)),
                compile_after=bool(payload.get("compile", True)),
                create_if_missing=bool(payload.get("create_if_missing", False)),
                target_group_path=payload.get("target_group_path") or payload.get("group_path") or "",
            )
        if normalized_action == "compile":
            max_messages = payload.get("max_messages", 500)
            try:
                max_messages = int(max_messages)
            except (TypeError, ValueError):
                max_messages = 500
            return self.api_compile(max_messages=max_messages, warmup_for=payload.get("warmup_for"))
        if normalized_action == "pipeline":
            return self.api_read_analyze_patch_compile(
                payload.get("block_name"),
                payload.get("network_index"),
                payload.get("network_xml") or payload.get("xml") or "",
                intent=payload.get("intent"),
            )
        if normalized_action == "clone_project":
            return self.api_clone_project(**payload)
        if normalized_action == "open_project":
            return self.api_open_project(**payload)
        if normalized_action == "close_project":
            return self.api_close_project(**payload)
        if normalized_action == "archive_project":
            return self.api_archive_project(**payload)
        if normalized_action == "retrieve_project":
            return self.api_retrieve_project(**payload)
        if normalized_action == "hw_list":
            return self.api_hw_list(**payload)
        if normalized_action == "hw_read_device":
            return self.api_hw_read_device(**payload)
        if normalized_action == "hw_catalog_search":
            return self.api_hw_catalog_search(**payload)
        if normalized_action == "hw_create_device":
            return self.api_hw_create_device(**payload)
        if normalized_action == "hw_set_attributes":
            return self.api_hw_set_attributes(**payload)
        if normalized_action == "hw_delete_device":
            return self.api_hw_delete_device(**payload)
        if normalized_action == "hw_set_module_start_address":
            return self.api_hw_set_module_start_address(**payload)
        if normalized_action == "hw_assign_io_system":
            return self.api_hw_assign_io_system(**payload)
        if normalized_action == "hw_plug_module":
            return self.api_hw_plug_module(**payload)
        if normalized_action == "hw_read_module_addresses":
            return self.api_hw_read_module_addresses(**payload)
        if normalized_action == "hw_list_profidrive_identifiers":
            return self.api_hw_list_profidrive_identifiers(**payload)
        if normalized_action == "hw_rename_gsd_dap":
            return self.api_hw_rename_gsd_dap(**payload)
        if normalized_action == "vci_push_workspace_all":
            return self.api_vci_push_workspace_all(**payload)
        if normalized_action == "vci_compare_workspace":
            return self.api_vci_compare_workspace(**payload)
        if normalized_action == "vci_pull_workspace_changed":
            return self.api_vci_pull_workspace_changed(**payload)
        if normalized_action == "vci_connect_blocks":
            return self.api_vci_connect_blocks(**payload)
        return self._api_response(False, raw_action or "unknown", error=f"unknown action: {raw_action}")
