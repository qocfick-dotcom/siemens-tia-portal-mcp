from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, List, Optional

from .errors import ErrorDescriptor, classify_error
from .webapi import WEB_SPECS


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_schema: Dict[str, Any]
    danger_level: str = "low"
    requires_connection: bool = False
    category: str = "general"


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def base_response(
    ok: bool,
    action: str,
    data: Optional[Dict[str, Any]] = None,
    error: Optional[Any] = None,
    *,
    event_id: Optional[str] = None,
    context: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    payload: Dict[str, Any] = {
        "ok": bool(ok),
        "action": action,
        "timestamp": now_iso(),
        "data": data or {},
    }
    if event_id:
        payload["event_id"] = str(event_id)
    if context:
        payload["context"] = dict(context)
    if not ok:
        descriptor: ErrorDescriptor = classify_error(error, tool_name=action)
        # Keep data.error for existing clients while exposing stable machine-readable fields.
        payload["data"] = {**payload["data"], "error": descriptor.message}
        payload["error"] = descriptor.to_dict()
    return payload


def artifact(kind: str, text: str, *, format: str = "text", meta: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    text = str(text or "")
    return {
        "kind": kind,
        "format": format,
        "preview": text[:12000],
        "length": len(text),
        "lines": len(text.splitlines()),
        "meta": meta or {},
    }


STATUS_TOOL = ToolSpec(
    name="superplc_status",
    description="Get current SuperPLC connection status. Use include_tree_preview=false for binding checks without enumerating the PLC project tree.",
    input_schema={"type": "object", "properties": {
        "include_tree_preview": {"type": "boolean", "default": True,
                                 "description": "Include the legacy project tree preview."}
    }, "additionalProperties": False},
    danger_level="low",
    requires_connection=False,
    category="status",
)

SCAN_PROCESS_TOOL = ToolSpec(
    name="superplc_scan_processes",
    description="Scan running TIA Portal processes. If already connected to a project, blocked unless force=true.",
    input_schema={
        "type": "object",
        "properties": {
            "force": {"type": "boolean", "default": False, "description": "Allow scanning even when already connected to a TIA project."},
            "allow_when_connected": {"type": "boolean", "default": False, "description": "Alias for force for compatibility."},
        },
        "additionalProperties": False,
    },
    danger_level="low",
    requires_connection=False,
    category="connection",
)

CONNECT_TOOL = ToolSpec(
    name="superplc_connect",
    description="Connect to a running TIA Portal project and optional HMI. If already connected to the same project, reconnect is skipped unless force=true.",
    input_schema={
        "type": "object",
        "properties": {
            "target_pid": {"type": ["integer", "string"]},
            "selection_index": {"type": ["integer", "string"], "description": "Zero-based index from the latest scan/list order."},
            "selection_label": {"type": "string", "description": "Option label such as A, B, C or 1, 2, 3."},
            "project_name": {"type": "string", "description": "Substring match against scanned TIA Portal project/window name."},
            "target_plc_name": {"type": "string"},
            "target_hmi_name": {"type": "string"},
            "force": {"type": "boolean", "default": False, "description": "Allow reconnecting or switching to a different TIA project."},
            "allow_reconnect": {"type": "boolean", "default": False, "description": "Alias for force for compatibility."},
        },
        "additionalProperties": True,
    },
    danger_level="medium",
    requires_connection=False,
    category="connection",
)

PROJECT_TREE_TOOL = ToolSpec(
    name="superplc_project_tree",
    description="Get current PLC project tree and block hierarchy.",
    input_schema={"type": "object", "properties": {}, "additionalProperties": False},
    danger_level="low",
    requires_connection=True,
    category="inspect",
)

READ_BLOCK_TOOL = ToolSpec(
    name="superplc_read_block",
    description="Read one or more PLC blocks or UDTs.",
    input_schema={
        "type": "object",
        "properties": {
            "target_blocks": {
                "oneOf": [
                    {"type": "string"},
                    {"type": "array", "items": {"type": "string"}},
                ]
            }
        },
        "required": ["target_blocks"],
        "additionalProperties": False,
    },
    danger_level="low",
    requires_connection=True,
    category="read",
)

READ_TAG_TABLE_TOOL = ToolSpec(
    name="superplc_read_tag_table",
    description="Read one or more PLC tag tables as exported XML artifacts.",
    input_schema={
        "type": "object",
        "properties": {
            "target_tag_tables": {
                "oneOf": [
                    {"type": "string", "description": "Tag table name or comma-separated names."},
                    {"type": "array", "items": {"type": "string"}},
                ]
            }
        },
        "required": ["target_tag_tables"],
        "additionalProperties": False,
    },
    danger_level="low",
    requires_connection=True,
    category="read",
)

READ_PLC_TYPE_TOOL = ToolSpec(
    name="superplc_read_plc_type",
    description="Read one or more PLC data types/UDTs as exported XML artifacts.",
    input_schema={
        "type": "object",
        "properties": {
            "target_types": {
                "oneOf": [
                    {"type": "string", "description": "PLC data type name or comma-separated names."},
                    {"type": "array", "items": {"type": "string"}},
                ]
            }
        },
        "required": ["target_types"],
        "additionalProperties": False,
    },
    danger_level="low",
    requires_connection=True,
    category="read",
)

READ_HMI_TOOL = ToolSpec(
    name="superplc_read_hmi",
    description="Read Classic HMI screen, tag, or connection metadata (element_type: screen|tag|connection).",
    input_schema={
        "type": "object",
        "properties": {
            "element_type": {"type": "string", "enum": ["screen", "tag", "connection"]},
            "element_name": {"type": "string"},
        },
        "required": ["element_type", "element_name"],
        "additionalProperties": False,
    },
    danger_level="low",
    requires_connection=True,
    category="hmi",
)

HMI_LIST_TOOL = ToolSpec(
    name="superplc_hmi_list",
    description="List HMI devices; Classic (HmiTarget / 精简屏/精智屏) are MCP-supported. Unified listed but not automatable.",
    input_schema={"type": "object", "properties": {}, "additionalProperties": False},
    danger_level="low",
    requires_connection=False,
    category="hmi",
)

HMI_CONNECT_TOOL = ToolSpec(
    name="superplc_hmi_connect",
    description="Connect to Classic HMI (KTP/TP/OP HmiTarget) by device name. Rejects WinCC Unified.",
    input_schema={
        "type": "object",
        "properties": {
            "target_hmi_name": {"type": "string", "description": "Device name, e.g. HMI_OP73"},
        },
        "required": ["target_hmi_name"],
        "additionalProperties": False,
    },
    danger_level="medium",
    requires_connection=False,
    category="hmi",
)

HMI_STATUS_TOOL = ToolSpec(
    name="superplc_hmi_status",
    description="Inspect connected Classic HMI: screens, tags, connections, text lists.",
    input_schema={"type": "object", "properties": {}, "additionalProperties": False},
    danger_level="low",
    requires_connection=True,
    category="hmi",
)

HMI_LIST_SCREENS_TOOL = ToolSpec(
    name="superplc_hmi_list_screens",
    description="List screens on connected Classic HMI (ScreenFolder traversal).",
    input_schema={
        "type": "object",
        "properties": {"limit": {"type": "integer", "default": 200}},
        "additionalProperties": False,
    },
    danger_level="low",
    requires_connection=True,
    category="hmi",
)

HMI_EXPORT_SCREEN_TOOL = ToolSpec(
    name="superplc_hmi_export_screen",
    description="Export a Classic HMI screen to Simatic ML XML (absolute output_path).",
    input_schema={
        "type": "object",
        "properties": {
            "screen_name": {"type": "string"},
            "output_path": {"type": "string", "description": "Absolute .xml file path"},
        },
        "required": ["screen_name", "output_path"],
        "additionalProperties": False,
    },
    danger_level="low",
    requires_connection=True,
    category="hmi",
)

HMI_IMPORT_SCREEN_TOOL = ToolSpec(
    name="superplc_hmi_import_screen",
    description="Import a patched Classic screen Simatic ML XML into ScreenFolder.",
    input_schema={
        "type": "object",
        "properties": {
            "input_path": {"type": "string"},
            "screen_folder_name": {"type": "string", "description": "Exact relative folder path, e.g. Diagnostics/IO; missing paths are rejected. Omit for root."},
            "override": {"type": "boolean", "default": True},
        },
        "required": ["input_path"],
        "additionalProperties": False,
    },
    danger_level="high",
    requires_connection=True,
    category="hmi",
)

HMI_LIST_SCREEN_TEMPLATES_TOOL = ToolSpec(
    name="superplc_hmi_list_screen_templates",
    description="List Classic HMI screen templates (ScreenTemplateFolder / 画面模板).",
    input_schema={
        "type": "object",
        "properties": {"limit": {"type": "integer", "default": 200}},
        "additionalProperties": False,
    },
    danger_level="low",
    requires_connection=True,
    category="hmi",
)

HMI_EXPORT_SCREEN_TEMPLATE_TOOL = ToolSpec(
    name="superplc_hmi_export_screen_template",
    description="Export a Classic HMI screen template (e.g. Main, Station_I) to Simatic ML XML.",
    input_schema={
        "type": "object",
        "properties": {
            "template_name": {"type": "string"},
            "output_path": {"type": "string", "description": "Absolute .xml file path"},
        },
        "required": ["template_name", "output_path"],
        "additionalProperties": False,
    },
    danger_level="low",
    requires_connection=True,
    category="hmi",
)

HMI_IMPORT_SCREEN_TEMPLATE_TOOL = ToolSpec(
    name="superplc_hmi_import_screen_template",
    description="Import a patched screen template Simatic ML XML into ScreenTemplateFolder.",
    input_schema={
        "type": "object",
        "properties": {
            "input_path": {"type": "string"},
            "template_name": {
                "type": "string",
                "description": "Existing template name; selects import target folder (optional)",
            },
            "override": {"type": "boolean", "default": True},
        },
        "required": ["input_path"],
        "additionalProperties": False,
    },
    danger_level="high",
    requires_connection=True,
    category="hmi",
)

HMI_LIST_TAGS_TOOL = ToolSpec(
    name="superplc_hmi_list_tags",
    description="List HMI tags on Classic HMI (optional tag_table_name).",
    input_schema={
        "type": "object",
        "properties": {
            "tag_table_name": {"type": "string"},
            "limit": {"type": "integer", "default": 500},
        },
        "additionalProperties": False,
    },
    danger_level="low",
    requires_connection=True,
    category="hmi",
)

HMI_LIST_CONNECTIONS_TOOL = ToolSpec(
    name="superplc_hmi_list_connections",
    description="List PLC-HMI connections on Classic HMI.",
    input_schema={"type": "object", "properties": {}, "additionalProperties": False},
    danger_level="low",
    requires_connection=True,
    category="hmi",
)

HMI_EXPORT_TAG_TABLE_TOOL = ToolSpec(
    name="superplc_hmi_export_tag_table",
    description="Export Classic HMI tag table to Simatic ML XML (absolute output_path).",
    input_schema={
        "type": "object",
        "properties": {
            "tag_table_name": {"type": "string", "description": "Optional; default tag table if omitted"},
            "tag_folder": {"type": "string", "description": "Nested folder path, e.g. Project/Cylinder"},
            "output_path": {"type": "string"},
        },
        "required": ["output_path"],
        "additionalProperties": False,
    },
    danger_level="low",
    requires_connection=True,
    category="hmi",
)

HMI_IMPORT_TAG_TABLE_TOOL = ToolSpec(
    name="superplc_hmi_import_tag_table",
    description="Import Simatic ML tag XML into Classic HMI tag table.",
    input_schema={
        "type": "object",
        "properties": {
            "tag_table_name": {"type": "string"},
            "tag_folder": {"type": "string", "description": "Nested folder path, e.g. Project/Cylinder"},
            "input_path": {"type": "string"},
            "override": {"type": "boolean", "default": True},
        },
        "required": ["input_path"],
        "additionalProperties": False,
    },
    danger_level="high",
    requires_connection=True,
    category="hmi",
)

HMI_EXPORT_TEXT_LIST_TOOL = ToolSpec(
    name="superplc_hmi_export_text_list",
    description="Export Classic HMI text list to Simatic ML XML.",
    input_schema={
        "type": "object",
        "properties": {
            "text_list_name": {"type": "string"},
            "output_path": {"type": "string"},
        },
        "required": ["text_list_name", "output_path"],
        "additionalProperties": False,
    },
    danger_level="low",
    requires_connection=True,
    category="hmi",
)

HMI_COMPILE_TOOL = ToolSpec(
    name="superplc_hmi_compile",
    description="Compile connected Classic HMI and return compiler messages.",
    input_schema={
        "type": "object",
        "properties": {"max_messages": {"type": "integer", "default": 200}},
        "additionalProperties": False,
    },
    danger_level="high",
    requires_connection=True,
    category="hmi",
)

HMI_TRANSFER_CAPABILITIES_TOOL = ToolSpec(
    name="superplc_hmi_transfer_capabilities",
    description="Inspect fail-closed TIA Portal V18 Classic KTP900 Ethernet transfer readiness.",
    input_schema={"type": "object", "properties": {}, "additionalProperties": False},
    danger_level="low",
    requires_connection=True,
    category="hmi",
)

HMI_TRANSFER_PREVIEW_TOOL = ToolSpec(
    name="superplc_hmi_transfer_preview",
    description="Compile and prepare a short-lived, context-bound KTP900 transfer plan. Does not transfer.",
    input_schema={
        "type": "object",
        "properties": {
            "target_ip": {"type": "string", "description": "KTP900 Ethernet IPv4 address."},
            "compile_before": {"type": "boolean", "default": True},
            "start_runtime_after": {"type": "boolean", "default": True},
            "preserve_user_data": {"type": "boolean", "default": True},
            "token_ttl_seconds": {"type": "integer", "minimum": 30, "maximum": 900, "default": 300},
        },
        "required": ["target_ip"],
        "additionalProperties": False,
    },
    danger_level="high",
    requires_connection=True,
    category="hmi",
)

HMI_TRANSFER_APPLY_TOOL = ToolSpec(
    name="superplc_hmi_transfer_apply",
    description="Start the exact previewed KTP900 software transfer through the configured pinned V18 helper after G97 owner confirmation.",
    input_schema={
        "type": "object",
        "properties": {
            "transfer_token": {"type": "string"},
            "confirmation": {"type": "string", "description": "Must equal TRANSFER_TO_KTP900."},
        },
        "required": ["transfer_token", "confirmation"],
        "additionalProperties": False,
    },
    danger_level="critical",
    requires_connection=True,
    category="hmi",
)

HMI_TRANSFER_STATUS_TOOL = ToolSpec(
    name="superplc_hmi_transfer_status",
    description="Poll a KTP900 transfer job and read its result and bounded log tails.",
    input_schema={
        "type": "object",
        "properties": {"job_id": {"type": "string"}},
        "required": ["job_id"],
        "additionalProperties": False,
    },
    danger_level="low",
    requires_connection=True,
    category="hmi",
)

HMI_TRANSFER_CANCEL_TOOL = ToolSpec(
    name="superplc_hmi_transfer_cancel",
    description="Cancel a running KTP900 transfer helper process after a separate G97 owner check.",
    input_schema={
        "type": "object",
        "properties": {
            "job_id": {"type": "string"},
            "confirmation": {"type": "string", "description": "Must equal CANCEL_HMI_TRANSFER."},
        },
        "required": ["job_id", "confirmation"],
        "additionalProperties": False,
    },
    danger_level="critical",
    requires_connection=True,
    category="hmi",
)

HMI_ENSURE_TAG_TOOL = ToolSpec(
    name="superplc_hmi_ensure_tag",
    description="Update existing Classic HMI tag PLC binding (tag must exist in TIA). OPxx_StepNo / RunFlag / EndFlag.",
    input_schema={
        "type": "object",
        "properties": {
            "tag_name": {"type": "string"},
            "data_type": {"type": "string"},
            "plc_tag": {"type": "string"},
            "connection_name": {"type": "string"},
            "tag_table_name": {"type": "string"},
        },
        "required": ["tag_name", "data_type"],
        "additionalProperties": False,
    },
    danger_level="high",
    requires_connection=True,
    category="hmi",
)

HMI_DELETE_TAGS_TOOL = ToolSpec(
    name="superplc_hmi_delete_tags",
    description="Delete Classic HMI tags by name list or prefix/contains filter within a tag table.",
    input_schema={
        "type": "object",
        "properties": {
            "tag_names": {"type": "array", "items": {"type": "string"}},
            "name_prefix": {"type": "string"},
            "name_contains": {"type": "string"},
            "tag_table_name": {"type": "string"},
            "tag_folder": {"type": "string", "description": "Nested folder path, e.g. Project/Error"},
            "dry_run": {"type": "boolean", "default": False},
        },
        "additionalProperties": False,
    },
    danger_level="high",
    requires_connection=True,
    category="hmi",
)

HMI_PATCH_ARTIFACTS_TOOL = ToolSpec(
    name="superplc_hmi_patch_artifacts",
    description="Patch Simatic ML XML files offline for station rollout (OP10→OPxx tag/screen names).",
    input_schema={
        "type": "object",
        "properties": {
            "work_dir": {"type": "string"},
            "from_station": {"type": "string"},
            "to_station": {"type": "string"},
            "from_screen": {"type": "string"},
            "to_screen": {"type": "string"},
            "glob": {"type": "string", "default": "*.xml"},
        },
        "required": ["work_dir", "from_station", "to_station"],
        "additionalProperties": False,
    },
    danger_level="medium",
    requires_connection=True,
    category="hmi",
)

HMI_SETUP_STATION_SCREEN_TOOL = ToolSpec(
    name="superplc_hmi_setup_station_screen",
    description=(
        "Classic template workflow: export template screen XML → patch OPxx → import screen; "
        "ensure OPxx tags; optional step text list XML from step_entries."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "station": {"type": "string"},
            "template_screen": {"type": "string"},
            "from_station": {"type": "string", "description": "Reference station in template, default OP10"},
            "screen_name": {"type": "string"},
            "work_dir": {"type": "string", "description": "Absolute working directory for export/patch"},
            "connection_name": {"type": "string"},
            "tag_table_name": {"type": "string"},
            "step_entries": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"step_no": {"type": "integer"}, "text": {"type": "string"}},
                    "required": ["step_no", "text"],
                },
            },
            "step_entries_path": {"type": "string"},
            "import_screen": {"type": "boolean", "default": True},
            "import_text_list_after_write": {"type": "boolean", "default": False},
            "manifest_path": {"type": "string"},
        },
        "required": ["station"],
        "additionalProperties": False,
    },
    danger_level="high",
    requires_connection=True,
    category="hmi",
)

HMI_WRITE_STEP_TEXT_LIST_TOOL = ToolSpec(
    name="superplc_hmi_write_step_text_list",
    description="Write Classic text list XML/csv/json for OPxx step prompts (import via hmi_import_text_list).",
    input_schema={
        "type": "object",
        "properties": {
            "station": {"type": "string"},
            "entries": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"step_no": {"type": "integer"}, "text": {"type": "string"}},
                    "required": ["step_no", "text"],
                },
            },
            "output_dir": {"type": "string"},
            "list_name": {"type": "string"},
            "reference_export_path": {"type": "string"},
        },
        "required": ["station", "entries", "output_dir"],
        "additionalProperties": False,
    },
    danger_level="medium",
    requires_connection=True,
    category="hmi",
)

HMI_IMPORT_TEXT_LIST_TOOL = ToolSpec(
    name="superplc_hmi_import_text_list",
    description="Import Classic HMI text list Simatic ML XML.",
    input_schema={
        "type": "object",
        "properties": {
            "input_path": {"type": "string"},
            "override": {"type": "boolean", "default": True},
        },
        "required": ["input_path"],
        "additionalProperties": False,
    },
    danger_level="high",
    requires_connection=True,
    category="hmi",
)

HMI_LIST_TEXT_LISTS_TOOL = ToolSpec(
    name="superplc_hmi_list_text_lists",
    description="List Classic HMI text lists (步序/报警文本列表).",
    input_schema={
        "type": "object",
        "properties": {"limit": {"type": "integer", "default": 500}},
        "additionalProperties": False,
    },
    danger_level="low",
    requires_connection=True,
    category="hmi",
)

HMI_READ_TEXT_LIST_TOOL = ToolSpec(
    name="superplc_hmi_read_text_list",
    description="Export and parse Classic HMI text list entries (value → zh-CN text).",
    input_schema={
        "type": "object",
        "properties": {
            "text_list_name": {"type": "string"},
            "work_dir": {"type": "string"},
            "export_path": {"type": "string"},
        },
        "required": ["text_list_name"],
        "additionalProperties": False,
    },
    danger_level="low",
    requires_connection=True,
    category="hmi",
)

HMI_WRITE_TEXT_LIST_TOOL = ToolSpec(
    name="superplc_hmi_write_text_list",
    description="Patch Classic HMI text list entries from reference export and optionally import into TIA.",
    input_schema={
        "type": "object",
        "properties": {
            "text_list_name": {"type": "string"},
            "entries": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "value": {"type": "integer"},
                        "text": {"type": "string"},
                    },
                    "required": ["value", "text"],
                },
            },
            "work_dir": {"type": "string"},
            "reference_text_list_name": {"type": "string"},
            "import_after_write": {"type": "boolean", "default": True},
            "add_missing": {"type": "boolean", "default": True},
            "remove_values": {"type": "array", "items": {"type": "integer"}},
        },
        "required": ["text_list_name", "entries", "work_dir"],
        "additionalProperties": False,
    },
    danger_level="high",
    requires_connection=True,
    category="hmi",
)

HMI_SYNC_ALARMS_FROM_PLC_TOOL = ToolSpec(
    name="superplc_hmi_sync_alarms_from_plc",
    description=(
        "Build PLC alarm catalogs and sync HMI alarm text lists, or plan/apply explicit "
        "Classic HMI discrete-alarm zh-CN text patches by alarm ID."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "plc_root": {"type": "string"},
            "work_dir": {"type": "string"},
            "manifest_path": {"type": "string"},
            "station_filter": {"type": "array", "items": {"type": "string"}},
            "dry_run": {"type": "boolean", "default": True},
            "import_after_write": {"type": "boolean", "default": False},
            "discrete_alarm_texts": {
                "type": "object",
                "additionalProperties": {"type": "string"},
                "description": "Optional mapping of discrete alarm ID to zh-CN text; bypasses PLC catalog mode.",
            },
            "confirmation": {
                "type": "string",
                "description": "Non-dry-run ID patches require PATCH_HMI_DISCRETE_ALARM_TEXTS.",
            },
        },
        "required": ["work_dir"],
        "additionalProperties": False,
    },
    danger_level="high",
    requires_connection=True,
    category="hmi",
)

ANALYZE_BLOCK_TOOL = ToolSpec(
    name="superplc_analyze_block",
    description="Analyze a PLC block and return findings, risk, and suggestions.",
    input_schema={
        "type": "object",
        "properties": {
            "block_name": {"type": "string"},
            "network_index": {"type": ["integer", "string", "null"]},
        },
        "required": ["block_name"],
        "additionalProperties": False,
    },
    danger_level="low",
    requires_connection=True,
    category="analyze",
)

PATCH_LAD_NETWORK_TOOL = ToolSpec(
    name="superplc_patch_lad_network",
    description="Patch a LAD/FBD network using a full CompileUnit XML payload or intent.",
    input_schema={
        "type": "object",
        "properties": {
            "block_name": {"type": "string"},
            "network_index": {"type": ["integer", "string"]},
            "network_xml": {"type": "string"},
            "mode": {"type": "string"},
            "intent": {},
        },
        "required": ["block_name", "network_index", "network_xml"],
        "additionalProperties": True,
    },
    danger_level="high",
    requires_connection=True,
    category="patch",
)

SET_BLOCK_NUMBERS_TOOL = ToolSpec(
    name="superplc_set_block_numbers",
    description="Set PLC block numbers. FC/FB/OB and DB use separate number spaces. Defaults to dry-run.",
    input_schema={
        "type": "object",
        "properties": {
            "assignments": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string"},
                        "number": {"type": "integer"},
                    },
                    "required": ["name", "number"],
                    "additionalProperties": False,
                },
            },
            "dry_run": {"type": "boolean", "default": True},
            "save": {"type": "boolean", "default": True},
        },
        "required": ["assignments"],
        "additionalProperties": False,
    },
    danger_level="high",
    requires_connection=True,
    category="write",
)

WRITE_SCL_BLOCK_TOOL = ToolSpec(
    name="superplc_write_scl_block",
    description=(
        "Write an SCL block back into the connected TIA Portal project from a local source file. "
        "This tool only accepts source_path; inline source is intentionally unsupported. "
        "Use a complete .scl file that contains the final block source. Dry-run only validates and compares, "
        "while compile controls whether the PLC is compiled after writing."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "block_name": {"type": "string", "description": "Exact block name in the connected TIA Portal project."},
            "source_path": {
                "type": "string",
                "description": "Absolute or workspace-relative path to a local .scl file containing the complete final source.",
            },
            "dry_run": {"type": "boolean", "default": True, "description": "Validate and compare only; do not write to TIA Portal."},
            "compile": {"type": "boolean", "default": False, "description": "Compile the PLC after writing."},
        },
        "required": ["block_name", "source_path"],
        "additionalProperties": False,
    },
    danger_level="high",
    requires_connection=True,
    category="write",
)

CREATE_DB_TOOL = ToolSpec(
    name="superplc_create_db",
    description=(
        "Create or replace a DB block from a local source file or generated DB source. "
        "Supports global DB and instance DB workflows with optional UDT/FB association, comments, and optimized settings."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "block_name": {"type": "string"},
            "db_kind": {"type": "string", "enum": ["global", "instance"], "default": "global"},
            "udt_name": {"type": "string", "description": "UDT/type name for a global DB definition."},
            "fb_name": {"type": "string", "description": "FB name for an instance DB."},
            "comment": {"type": "string"},
            "optimized": {"type": "boolean", "default": True},
            "source_path": {"type": "string", "description": "Optional local .db/.scl/.xml source path."},
            "xml_path": {"type": "string", "description": "Optional SIMATIC ML XML source path."},
            "dry_run": {"type": "boolean", "default": True},
            "compile": {"type": "boolean", "default": False},
        },
        "required": ["block_name"],
        "additionalProperties": False,
    },
    danger_level="high",
    requires_connection=True,
    category="write",
)

WRITE_DB_VALUES_TOOL = ToolSpec(
    name="superplc_write_db_values",
    description=(
        "Modify DB values by member path, including arrays, nested structures, and initial/current value separation. "
        "Best-effort implementation supports full DB source replacement or value patching workflow."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "block_name": {"type": "string"},
            "values": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string"},
                        "value": {},
                        "value_kind": {"type": "string", "enum": ["current", "initial"], "default": "current"},
                    },
                    "required": ["path", "value"],
                    "additionalProperties": False,
                },
            },
            "source_path": {"type": "string", "description": "Optional full replacement DB source file."},
            "dry_run": {"type": "boolean", "default": True},
            "compile": {"type": "boolean", "default": False},
        },
        "required": ["block_name"],
        "additionalProperties": False,
    },
    danger_level="high",
    requires_connection=True,
    category="write",
)

SYNC_DB_TOOL = ToolSpec(
    name="superplc_sync_db",
    description=(
        "Synchronize a DB from an exported source/XML file back into TIA Portal, with optional dry-run and diff preview."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "block_name": {"type": "string"},
            "source_path": {"type": "string"},
            "xml_path": {"type": "string"},
            "dry_run": {"type": "boolean", "default": True},
            "compile": {"type": "boolean", "default": False},
        },
        "required": ["block_name"],
        "additionalProperties": False,
    },
    danger_level="high",
    requires_connection=True,
    category="write",
)

SYNC_TAG_TABLE_TOOL = ToolSpec(
    name="superplc_sync_tag_table",
    description="Synchronize a PLC tag table from an exported XML file back into TIA Portal, with optional dry-run and diff preview.",
    input_schema={
        "type": "object",
        "properties": {
            "tag_table_name": {"type": "string"},
            "source_path": {"type": "string", "description": "Optional XML source path."},
            "xml_path": {"type": "string", "description": "Optional exported tag table XML path."},
            "create_if_missing": {"type": "boolean", "default": False, "description": "Create the PLC tag table when it does not already exist."},
            "target_group_path": {"type": "string", "description": "Optional PLC tag-table group path used when create_if_missing is true."},
            "dry_run": {"type": "boolean", "default": True},
            "compile": {"type": "boolean", "default": False},
        },
        "required": ["tag_table_name"],
        "additionalProperties": False,
    },
    danger_level="high",
    requires_connection=True,
    category="write",
)

DELETE_PLC_OBJECTS_TOOL = ToolSpec(
    name="superplc_delete_plc_objects",
    description=(
        "Safely delete exact PLC blocks, tag tables, PLC data types (UDT), technology objects, or EMPTY user groups "
        "(block/tag-table/type/technology-object groups; name = path below the system folder, e.g. '10_Press_BIW'). "
        "Dry-run shows cross-reference UsedBy counts. Defaults to dry-run; apply requires confirmation=DELETE_PLC_OBJECTS."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "objects": {
                "type": "array", "minItems": 1, "maxItems": 20,
                "items": {
                    "type": "object",
                    "properties": {
                        "kind": {"type": "string", "enum": [
                            "block", "tag_table", "plc_type", "technology_object",
                            "block_group", "tag_table_group", "plc_type_group", "technology_object_group",
                        ]},
                        "name": {"type": "string"},
                    },
                    "required": ["kind", "name"], "additionalProperties": False,
                },
            },
            "dry_run": {"type": "boolean", "default": True},
            "confirmation": {"type": "string", "description": "For apply, must equal DELETE_PLC_OBJECTS."},
            "compile": {"type": "boolean", "default": False},
        },
        "required": ["objects"], "additionalProperties": False,
    },
    danger_level="high", requires_connection=True, category="write",
)

SYNC_PLC_TYPE_TOOL = ToolSpec(
    name="superplc_sync_plc_type",
    description="Synchronize a PLC data type/UDT from an exported XML file back into TIA Portal, with optional dry-run and diff preview.",
    input_schema={
        "type": "object",
        "properties": {
            "type_name": {"type": "string"},
            "source_path": {"type": "string", "description": "Optional XML source path."},
            "xml_path": {"type": "string", "description": "Optional exported PLC type XML path."},
            "create_if_missing": {"type": "boolean", "default": False, "description": "Create the PLC data type if it is not found."},
            "target_group_path": {"type": "string", "description": "Optional PLC data type group path used when create_if_missing is true."},
            "dry_run": {"type": "boolean", "default": False},
            "compile": {"type": "boolean", "default": True},
        },
        "required": ["type_name"],
        "additionalProperties": False,
    },
    danger_level="high",
    requires_connection=True,
    category="write",
)

VCI_STATUS_TOOL = ToolSpec(
    name="superplc_vci_status",
    description=(
        "Inspect the connected TIA project's VCI capability and the local offline workspace status. "
        "local_path must be the absolute path to the TIA VCI workspace root (outside SuperPLC)."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "workspace_name": {"type": "string", "description": "VCI workspace name. Defaults to WorkSpace_AIPLC."},
            "mapping_name": {"type": "string", "description": "VCI mapping name. Defaults to WorkSpace_AIPLC_Mapping."},
            "local_path": {"type": "string", "description": "Absolute path to the TIA VCI workspace root (project-side, not under SuperPLC)."},
        },
        "required": ["local_path"],
        "additionalProperties": False,
    },
    danger_level="low",
    requires_connection=True,
    category="vci",
)

ENSURE_VCI_WORKSPACE_TOOL = ToolSpec(
    name="superplc_ensure_vci_workspace",
    description=(
        "Create or validate a TIA VCI workspace and map it to the project-side local folder. "
        "local_path must be the absolute path to the TIA VCI workspace root (outside SuperPLC)."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "workspace_name": {"type": "string", "description": "VCI workspace name. Defaults to WorkSpace_AIPLC."},
            "mapping_name": {"type": "string", "description": "VCI mapping name. Defaults to WorkSpace_AIPLC_Mapping."},
            "local_path": {"type": "string", "description": "Absolute path to the TIA VCI workspace root (project-side, not under SuperPLC)."},
            "target_object_name": {"type": "string", "description": "Optional PLC block name to map. If omitted, the current PlcSoftware is mapped."},
            "relative_workspace_path": {"type": "string", "description": "Optional VCI relative file path, e.g. \\PLC\\Blocks\\FB1.xml."},
            "create_if_missing": {"type": "boolean", "default": True, "description": "Create the VCI workspace/mapping when missing."},
            "update_existing_workspace": {"type": "boolean", "default": False, "description": "When the named workspace already exists, update its RootPath and/or rename it (see new_workspace_name)."},
            "new_workspace_name": {"type": "string", "description": "Optional new TIA VCI workspace name when update_existing_workspace is true."},
            "update_existing_mapping": {"type": "boolean", "default": False, "description": "Allow updating an existing mapping path after user confirmation."},
        },
        "required": ["local_path"],
        "additionalProperties": False,
    },
    danger_level="medium",
    requires_connection=True,
    category="vci",
)

VCI_UPDATE_WORKSPACE_TOOL = ToolSpec(
    name="superplc_vci_update_workspace",
    description=(
        "Update an existing TIA VCI workspace RootPath and/or Name (Openness workspace.RootPath / workspace.Name). "
        "Use after cloning a project whose inherited workspace still points at an old folder. "
        "At least one of local_path or new_workspace_name must be provided."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "workspace_name": {"type": "string", "description": "Existing TIA VCI workspace name to update (e.g. Workspace_1)."},
            "local_path": {"type": "string", "description": "New absolute path for the VCI workspace root (project-side .workspace folder)."},
            "new_workspace_name": {"type": "string", "description": "Optional new display name for the TIA VCI workspace (e.g. DEMO00_VCI)."},
        },
        "required": ["workspace_name"],
        "additionalProperties": False,
    },
    danger_level="medium",
    requires_connection=True,
    category="vci",
)

VCI_PULL_TOOL = ToolSpec(
    name="superplc_vci_pull",
    description=(
        "Pull the connected TIA project into the project-side VCI workspace folder (TIA → local). "
        "local_path must be the absolute path to the TIA VCI workspace root (outside SuperPLC)."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "workspace_name": {"type": "string", "description": "VCI workspace name. Defaults to WorkSpace_AIPLC."},
            "mapping_name": {"type": "string", "description": "VCI mapping name. Defaults to WorkSpace_AIPLC_Mapping."},
            "local_path": {"type": "string", "description": "Absolute path to the TIA VCI workspace root (project-side, not under SuperPLC)."},
            "target_object_name": {"type": "string", "description": "Optional PLC block name to map and synchronize."},
            "relative_workspace_path": {"type": "string", "description": "Optional VCI relative file path, e.g. \\PLC\\Blocks\\FB1.xml."},
            "force": {"type": "boolean", "default": False, "description": "Allow ProjectToWorkspace even when the status guard would normally stop."},
        },
        "required": ["local_path"],
        "additionalProperties": False,
    },
    danger_level="medium",
    requires_connection=True,
    category="vci",
)

VCI_PUSH_TOOL = ToolSpec(
    name="superplc_vci_push",
    description=(
        "Push modified local VCI workspace files back into the connected TIA project (local → TIA). "
        "Defaults to dry-run. local_path must be the absolute path to the TIA VCI workspace root (outside SuperPLC)."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "workspace_name": {"type": "string", "description": "VCI workspace name. Defaults to WorkSpace_AIPLC."},
            "mapping_name": {"type": "string", "description": "VCI mapping name. Defaults to WorkSpace_AIPLC_Mapping."},
            "local_path": {"type": "string", "description": "Absolute path to the TIA VCI workspace root (project-side, not under SuperPLC)."},
            "target_object_name": {"type": "string", "description": "Optional PLC block name to map and synchronize."},
            "relative_workspace_path": {"type": "string", "description": "Optional VCI relative file path, e.g. \\PLC\\Blocks\\FB1.xml."},
            "dry_run": {"type": "boolean", "default": True, "description": "Plan and validate sync-back without writing to TIA Portal."},
            "compile": {"type": "boolean", "default": False, "description": "Compile only when explicitly requested after a successful non-dry-run sync-back."},
        },
        "required": ["local_path"],
        "additionalProperties": False,
    },
    danger_level="high",
    requires_connection=True,
    category="vci",
)

EXPORT_WORKSPACE_TOOL = ToolSpec(
    name="superplc_export_workspace",
    description="Export the connected PLC project into a local Cursor-readable file tree.",
    input_schema={
        "type": "object",
        "properties": {
            "output_dir": {"type": "string"},
            "include_xml": {"type": "boolean", "default": True},
            "include_sources": {"type": "boolean", "default": True},
            "overwrite": {"type": "boolean", "default": True},
        },
        "additionalProperties": True,
    },
    danger_level="low",
    requires_connection=True,
    category="export",
)

COMPILE_TOOL = ToolSpec(
    name="superplc_compile",
    description=(
        "Compile the current PLC project and return structured compiler output "
        "(error_count, warning_count, state, messages with path/description)."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "warmup_for": {
                "type": "object",
                "description": "Explicit offline compiler preparation only. Updates build state without saving or downloading. Pass the current broker identity and target after operator authorization.",
                "properties": {"instance":{"type":"string"}, "generation":{"type":"integer"},
                               "pid":{"type":"integer"}, "project":{"type":"string"}, "plc":{"type":"string"}},
                "required": ["instance","generation","pid","project","plc"],
                "additionalProperties": False,
            },
            "max_messages": {
                "type": "integer",
                "default": 500,
                "description": "Maximum flattened compiler messages to return (recursive Messages tree).",
            },
        },
        "additionalProperties": False,
    },
    danger_level="high",
    requires_connection=True,
    category="compile",
)

CLONE_PROJECT_TOOL = ToolSpec(
    name="superplc_clone_project",
    description=(
        "Copy a TIA project folder from a template (.apXX file or project directory) to a new location. "
        "Renames the .apXX and .info files when new_project_name is given."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "source_path": {"type": "string", "description": "Absolute path to .apXX file or project directory."},
            "target_dir": {"type": "string", "description": "Absolute parent directory for the cloned project folder."},
            "new_project_name": {"type": "string", "description": "New project folder and .apXX base name."},
            "overwrite": {"type": "boolean", "default": False},
        },
        "required": ["source_path", "target_dir"],
        "additionalProperties": False,
    },
    danger_level="medium",
    requires_connection=False,
    category="project",
)

OPEN_PROJECT_TOOL = ToolSpec(
    name="superplc_open_project",
    description=(
        "Open a TIA project file via Openness (Projects.Open / OpenWithUpgrade). "
        "Creates a TIA Portal instance if not already connected. Does not require a pre-opened UI session."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "project_path": {"type": "string", "description": "Absolute path to the .apXX project file."},
            "mode": {
                "type": "string",
                "enum": ["open_with_upgrade", "open"],
                "default": "open_with_upgrade",
            },
            "with_ui": {"type": "boolean", "default": True},
            "tia_version": {"type": "string", "description": "Optional override, e.g. 20.0 (inferred from .ap20 by default)."},
            "target_plc_name": {"type": "string"},
            "force": {"type": "boolean", "default": False, "description": "Dispose attach session and open file programmatically."},
        },
        "required": ["project_path"],
        "additionalProperties": False,
    },
    danger_level="high",
    requires_connection=False,
    category="project",
)

CLOSE_PROJECT_TOOL = ToolSpec(
    name="superplc_close_project",
    description="Close the currently open TIA project. Disposes owned TIA Portal instance when applicable.",
    input_schema={
        "type": "object",
        "properties": {
            "save": {"type": "boolean", "default": True},
        },
        "additionalProperties": False,
    },
    danger_level="medium",
    requires_connection=False,
    category="project",
)

ARCHIVE_PROJECT_TOOL = ToolSpec(
    name="superplc_archive_project",
    description=(
        "Archive the currently open TIA project via Openness Project.Archive. "
        "Saves first by default. Use Compressed (default) so the .zap* can be retrieved later. "
        "Official ref: Archiving and Retrieving a project."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "target_directory": {
                "type": "string",
                "description": "Absolute directory where the archive file will be written.",
            },
            "target_name": {
                "type": "string",
                "description": "Archive file name, e.g. MyProject.zap20. Defaults to <ProjectName>.zap<major>.",
            },
            "archivation_mode": {
                "type": "string",
                "enum": [
                    "None",
                    "DiscardRestorableData",
                    "Compressed",
                    "DiscardRestorableDataAndCompressed",
                ],
                "default": "Compressed",
                "description": "Only Compressed / DiscardRestorableDataAndCompressed can be Retrieve'd.",
            },
            "save_before": {
                "type": "boolean",
                "default": True,
                "description": "Save project before Archive (required by Openness when there are unsaved changes).",
            },
        },
        "required": ["target_directory"],
        "additionalProperties": False,
    },
    danger_level="medium",
    requires_connection=True,
    category="project",
)

RETRIEVE_PROJECT_TOOL = ToolSpec(
    name="superplc_retrieve_project",
    description=(
        "Retrieve (unpack) a compressed TIA archive (.zap*) via Projects.Retrieve / RetrieveWithUpgrade. "
        "Default isolate=true uses a temporary portal so an already-open UI project is not closed. "
        "Official ref: Archiving and Retrieving a project."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "archive_path": {
                "type": "string",
                "description": "Absolute path to compressed archive (.zap20 / .zap15_1 / ...).",
            },
            "target_directory": {
                "type": "string",
                "description": "Absolute directory to extract the project into.",
            },
            "mode": {
                "type": "string",
                "enum": ["retrieve_with_upgrade", "retrieve"],
                "default": "retrieve_with_upgrade",
                "description": "Use retrieve_with_upgrade for older TIA archives.",
            },
            "isolate": {
                "type": "boolean",
                "default": True,
                "description": "If true, retrieve in a temporary portal and leave the current session untouched.",
            },
            "with_ui": {
                "type": "boolean",
                "default": False,
                "description": "Show UI for temporary/managed portal used by retrieve.",
            },
            "tia_version": {
                "type": "string",
                "description": "Openness DLL major version override, e.g. 20.",
            },
            "target_plc_name": {"type": "string"},
            "close_current": {
                "type": "boolean",
                "default": False,
                "description": "When isolate=false, close the current project before retrieve.",
            },
            "force": {
                "type": "boolean",
                "default": False,
                "description": "When isolate=false, allow retrieve into an attached UI session.",
            },
        },
        "required": ["archive_path", "target_directory"],
        "additionalProperties": False,
    },
    danger_level="high",
    requires_connection=False,
    category="project",
)

HW_LIST_TOOL = ToolSpec(
    name="superplc_hw_list",
    description=(
        "List all hardware devices (project.Devices + DeviceGroups + UngroupedDevicesGroup), "
        "subnets, and optional CAx/AML export per Openness 5.9.7 / 6.5."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "include_device_items": {"type": "boolean", "default": True},
            "include_subnets": {"type": "boolean", "default": True},
            "export_aml": {"type": "boolean", "default": True, "description": "Export project-level CAx AML via CaxProvider."},
            "full": {"type": "boolean", "default": True, "description": "Enumerate all device locations, not only project.Devices."},
            "output_path": {"type": "string", "description": "Optional absolute JSON output path."},
        },
        "additionalProperties": False,
    },
    danger_level="low",
    requires_connection=False,
    category="hardware",
)

HW_READ_DEVICE_TOOL = ToolSpec(
    name="superplc_hw_read_device",
    description="Read one device and its full device-item tree from the open TIA project.",
    input_schema={
        "type": "object",
        "properties": {
            "device_name": {"type": "string"},
        },
        "required": ["device_name"],
        "additionalProperties": False,
    },
    danger_level="low",
    requires_connection=False,
    category="hardware",
)

HW_CATALOG_SEARCH_TOOL = ToolSpec(
    name="superplc_hw_catalog_search",
    description="Search TIA HardwareCatalog for type identifiers (OrderNumber / GSD) before creating devices.",
    input_schema={
        "type": "object",
        "properties": {
            "filter_string": {"type": "string", "default": ""},
            "parent_type_identifier": {"type": "string"},
            "limit": {"type": "integer", "default": 25},
        },
        "additionalProperties": False,
    },
    danger_level="low",
    requires_connection=False,
    category="hardware",
)

HW_CREATE_DEVICE_TOOL = ToolSpec(
    name="superplc_hw_create_device",
    description="Create a hardware device via Devices.CreateWithItem(type_identifier, device_item_name, device_name).",
    input_schema={
        "type": "object",
        "properties": {
            "type_identifier": {"type": "string"},
            "device_item_name": {"type": "string"},
            "device_name": {"type": "string"},
            "dry_run": {"type": "boolean", "default": False},
        },
        "required": ["type_identifier", "device_item_name", "device_name"],
        "additionalProperties": False,
    },
    danger_level="high",
    requires_connection=False,
    category="hardware",
)

HW_SET_ATTRIBUTES_TOOL = ToolSpec(
    name="superplc_hw_set_attributes",
    description="Set hardware attributes on a device or nested device item (SetAttributes batch API).",
    input_schema={
        "type": "object",
        "properties": {
            "device_name": {"type": "string"},
            "device_item_path": {"type": "string", "description": "Optional path like PLC_1/PROFINET interface"},
            "attributes": {"type": "object", "additionalProperties": True},
            "dry_run": {"type": "boolean", "default": False},
            "batch": {
                "type": "boolean", "default": False,
                "description": "Apply all attributes in one SetAttributes call; TIA orders dependencies and reports each rejected attribute (V19+).",
            },
        },
        "required": ["device_name", "attributes"],
        "additionalProperties": False,
    },
    danger_level="high",
    requires_connection=False,
    category="hardware",
)

HW_DELETE_DEVICE_TOOL = ToolSpec(
    name="superplc_hw_delete_device",
    description="Delete a hardware device from the project (e.g. template GSD clones after fleet is created).",
    input_schema={
        "type": "object",
        "properties": {
            "device_name": {"type": "string"},
            "dry_run": {"type": "boolean", "default": False},
        },
        "required": ["device_name"],
        "additionalProperties": False,
    },
    danger_level="high",
    requires_connection=False,
    category="hardware",
)

HW_SET_MODULE_START_ADDRESS_TOOL = ToolSpec(
    name="superplc_hw_set_module_start_address",
    description="Set GSD module IO StartAddress on SM child (Input/Output, not Diagnosis).",
    input_schema={
        "type": "object",
        "properties": {
            "device_name": {"type": "string"},
            "module_name": {"type": "string"},
            "io_type": {"type": "string", "description": "Input or Output"},
            "start": {"type": "integer"},
            "dry_run": {"type": "boolean", "default": False},
        },
        "required": ["device_name", "module_name", "io_type", "start"],
        "additionalProperties": False,
    },
    danger_level="high",
    requires_connection=False,
    category="hardware",
)

HW_ASSIGN_IO_SYSTEM_TOOL = ToolSpec(
    name="superplc_hw_assign_io_system",
    description=(
        "Connect a remote PROFINET/DP device interface to a named subnet and the PLC "
        "IoController's IO system. Requires the selected PLC to be Offline; supports dry-run."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "controller_device_name": {"type": "string", "description": "PLC station device name."},
            "remote_device_name": {"type": "string", "description": "Remote IO device name."},
            "subnet_name": {"type": "string", "description": "Existing PROFINET/DP subnet name."},
            "io_system_name": {"type": "string", "description": "Created only if the PLC has no IO system."},
            "controller_interface_path": {"type": "string", "description": "Optional PLC interface DeviceItem path; auto-detected only when unique."},
            "remote_interface_path": {"type": "string", "description": "Optional remote interface DeviceItem path; auto-detected only when unique."},
            "remote_connector_index": {"type": "integer", "default": 0, "description": "IoConnectors collection index; Siemens examples use 0."},
            "dry_run": {"type": "boolean", "default": False},
        },
        "required": ["controller_device_name", "remote_device_name", "subnet_name"],
        "additionalProperties": False,
    },
    danger_level="high",
    requires_connection=False,
    category="hardware",
)

HW_PLUG_MODULE_TOOL = ToolSpec(
    name="superplc_hw_plug_module",
    description=(
        "Plug a module via CanPlugNew/PlugNew. Auto-probes rack/DAP/drive/device parents "
        "and slots (needed for SINAMICS V90 telegram IDS_TEL111 which fails on rack-only)."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "device_name": {"type": "string"},
            "type_identifier": {"type": "string"},
            "module_name": {"type": "string"},
            "slot": {"type": ["integer", "null"], "description": "Preferred slot; with auto_probe also scans 0..15"},
            "parent_path": {
                "type": "string",
                "description": "Optional DeviceItem path (e.g. SRV_OP65_Torque). Empty = auto-probe parents.",
            },
            "auto_probe": {
                "type": "boolean",
                "default": True,
                "description": "Probe parents/slots until CanPlugNew=true (default true).",
            },
            "slot_range": {
                "type": "array",
                "items": {"type": "integer"},
                "description": "Optional explicit slots to try (e.g. [7,8,9] for S7-1200).",
            },
            "dry_run": {"type": "boolean", "default": False},
        },
        "required": ["device_name", "type_identifier", "module_name"],
        "additionalProperties": False,
    },
    danger_level="high",
    requires_connection=False,
    category="hardware",
)

HW_READ_MODULE_ADDRESSES_TOOL = ToolSpec(
    name="superplc_hw_read_module_addresses",
    description="Read IO StartAddress/Length for all GSD modules on a device.",
    input_schema={
        "type": "object",
        "properties": {
            "device_name": {"type": "string"},
        },
        "required": ["device_name"],
        "additionalProperties": False,
    },
    danger_level="low",
    requires_connection=False,
    category="hardware",
)

HW_LIST_PROFIDRIVE_IDENTIFIERS_TOOL = ToolSpec(
    name="superplc_hw_list_profidrive_identifiers",
    description="List profidrive HW identifier strings for Inovance/SV660F servos (SINA_POS_LADDER).",
    input_schema={
        "type": "object",
        "properties": {
            "device_name_prefix": {"type": "string", "default": "SRV_"},
            "telegram_suffix": {"type": "string", "default": "~驱动对象_1~标准报文_111_PZD-12_12"},
        },
        "additionalProperties": False,
    },
    danger_level="low",
    requires_connection=False,
    category="hardware",
)

HW_RENAME_GSD_DAP_TOOL = ToolSpec(
    name="superplc_hw_rename_gsd_dap",
    description=(
        "Rename GSD DAP item to match device name (profidrive HW identifiers). "
        "also_rename_device=true (default) also renames Device.Name via SetAttribute."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "device_name": {"type": "string", "description": "Current PN/device name (e.g. GSD device_4)"},
            "dap_name": {"type": "string", "description": "Target DAP (+ device) name; defaults to device_name"},
            "also_rename_device": {
                "type": "boolean",
                "default": True,
                "description": "Also rename Device.Name to dap_name (DeviceName==DapName rule).",
            },
            "dry_run": {"type": "boolean", "default": False},
        },
        "required": ["device_name"],
        "additionalProperties": False,
    },
    danger_level="high",
    requires_connection=False,
    category="hardware",
)

VCI_PUSH_WORKSPACE_ALL_TOOL = ToolSpec(
    name="superplc_vci_push_workspace_all",
    description="Preflight or incrementally push VCI mappings. Defaults to a real compare-only dry-run; actual pushes skip compare-equal mappings and save the TIA project.",
    input_schema={
        "type": "object",
        "properties": {
            "workspace_name": {"type": "string"},
            "local_path": {"type": "string", "description": "Absolute path to VCI workspace root"},
            "dry_run": {"type": "boolean", "default": True, "description": "Validate local files and query VCI compare status without calling Synchronize."},
            "force": {"type": "boolean", "default": False, "description": "Explicitly bypass the VCI conflict guard. Equal mappings are otherwise skipped."},
            "compile": {"type": "boolean", "default": False},
            "relative_paths": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Optional filter, e.g. [\\\\PLC\\\\PLC 变量\\\\Input.xml]",
            },
            "auto_detect": {
                "type": "boolean", "default": False,
                "description": "Without relative_paths: push only files changed since the local baseline (fast). No baseline -> full compare that seeds it.",
            },
        },
        "required": ["local_path"],
        "additionalProperties": False,
    },
    danger_level="high",
    requires_connection=False,
    category="vci",
)

VCI_COMPARE_WORKSPACE_TOOL = ToolSpec(
    name="superplc_vci_compare_workspace",
    description=(
        "Compare every selected VCI mapped object without synchronizing or rewriting mapped PLC files. "
        "Classifies equal, project-changed, workspace-changed, conflict, missing, and unknown states."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "workspace_name": {"type": "string"},
            "local_path": {"type": "string", "description": "Absolute path to VCI workspace root."},
            "relative_paths": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Optional exact VCI relative-path filter.",
            },
        },
        "required": ["local_path"],
        "additionalProperties": False,
    },
    danger_level="low",
    requires_connection=True,
    category="vci",
)

VCI_PULL_WORKSPACE_CHANGED_TOOL = ToolSpec(
    name="superplc_vci_pull_workspace_changed",
    description=(
        "Compare all selected VCI mapped objects and pull only project-changed or missing workspace files. "
        "Equal objects are skipped; local-only changes and conflicts are preserved. Defaults to compare-only dry-run."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "workspace_name": {"type": "string"},
            "local_path": {"type": "string", "description": "Absolute path to VCI workspace root."},
            "dry_run": {"type": "boolean", "default": True, "description": "Compare and plan only; do not call Synchronize."},
            "force": {"type": "boolean", "default": False, "description": "Explicitly overwrite equal, local-changed, conflicting, or unknown items. Use only for forced recovery."},
            "relative_paths": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Optional exact VCI relative-path filter.",
            },
        },
        "required": ["local_path"],
        "additionalProperties": False,
    },
    danger_level="medium",
    requires_connection=True,
    category="vci",
)

VCI_CONNECT_BLOCKS_TOOL = ToolSpec(
    name="superplc_vci_connect_blocks",
    description=(
        "Incrementally create VCI mappings for Openness-imported PLC blocks/types/tags "
        "(equivalent to TIA VCI UI Connect). Does NOT delete existing mappings. "
        "Use after Openness import when blocks exist in TIA and on disk but show as unconnected. "
        "local_path must be the absolute project VCI workspace root (e.g. .../.workspace)."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "workspace_name": {
                "type": "string",
                "description": "TIA VCI workspace name (e.g. DEMO00_VCI). Defaults to WorkSpace_AIPLC.",
            },
            "local_path": {
                "type": "string",
                "description": "Absolute path to the TIA VCI workspace root (project-side .workspace folder).",
            },
            "discover_unmapped": {
                "type": "boolean",
                "default": False,
                "description": "Auto-find TIA objects without mapping that have matching local files.",
            },
            "block_names": {
                "type": "array",
                "items": {"type": "string"},
                "description": "PLC block/type/tag names to connect, e.g. [\"FC_HMI_Status\", \"HMI_Status_DB\"].",
            },
            "relative_paths": {
                "type": "array",
                "items": {"type": "string"},
                "description": "VCI relative paths. Accepts \\\\PLC\\\\..., \\\\PLC_<name>\\\\..., or absolute workspace paths; matching is prefix-insensitive.",
            },
            "pull": {
                "type": "boolean",
                "default": False,
                "description": "After connect, pull TIA → local (default after Openness import).",
            },
            "push": {
                "type": "boolean",
                "default": False,
                "description": "After connect, push local → TIA (when disk is source of truth).",
            },
            "require_local_file": {
                "type": "boolean",
                "default": True,
                "description": "With discover_unmapped, skip objects with no matching disk file.",
            },
            "save_project": {
                "type": "boolean",
                "default": True,
                "description": "Save TIA project after mapping changes.",
            },
        },
        "required": ["local_path"],
        "additionalProperties": False,
    },
    danger_level="medium",
    requires_connection=True,
    category="vci",
)

PIPELINE_TOOL = ToolSpec(
    name="superplc_pipeline",
    description="Run read -> analyze -> patch -> compile for a LAD network.",
    input_schema={
        "type": "object",
        "properties": {
            "block_name": {"type": "string"},
            "network_index": {"type": ["integer", "string"]},
            "network_xml": {"type": "string"},
            "intent": {},
        },
        "required": ["block_name", "network_index", "network_xml"],
        "additionalProperties": True,
    },
    danger_level="high",
    requires_connection=True,
    category="pipeline",
)

ONLINE_SELECTION_PROPERTIES = {
    "mode_name": {"type": "string", "default": "PN/IE"},
    "pc_interface_name": {"type": "string"},
    "pc_interface_number": {"type": "integer", "default": 1},
    "target_interface_name": {"type": "string"},
    "subnet_name": {"type": "string"},
    "address": {"type": "string"},
}

ONLINE_CONFIGURATION_TOOL = ToolSpec(
    name="superplc_online_configuration",
    description="List Openness online modes, PC interfaces, target interfaces, subnets, and addresses for the selected PLC.",
    input_schema={"type": "object", "properties": {}, "additionalProperties": False},
    danger_level="low", requires_connection=True, category="online",
)
ONLINE_STATUS_TOOL = ToolSpec(
    name="superplc_online_status",
    description="Read the PLC OnlineProvider state (Offline, Connecting, Online, Disconnecting, Incompatible, NotReachable, or Protected).",
    input_schema={"type": "object", "properties": {}, "additionalProperties": False},
    danger_level="low", requires_connection=True, category="online",
)
ONLINE_CONNECT_TOOL = ToolSpec(
    name="superplc_online_connect",
    description="Apply an explicit Openness connection configuration and establish the PLC online connection.",
    input_schema={"type": "object", "properties": ONLINE_SELECTION_PROPERTIES, "additionalProperties": False},
    danger_level="medium", requires_connection=True, category="online",
)
ONLINE_DISCONNECT_TOOL = ToolSpec(
    name="superplc_online_disconnect",
    description="Disconnect the Openness online connection to the selected PLC.",
    input_schema={"type": "object", "properties": {}, "additionalProperties": False},
    danger_level="medium", requires_connection=True, category="online",
)
ONLINE_COMPARE_SOFTWARE_TOOL = ToolSpec(
    name="superplc_online_compare_software",
    description="Compare selected offline PLC software with the connected online PLC using PlcSoftware.CompareToOnline.",
    input_schema={"type": "object", "properties": {}, "additionalProperties": False},
    danger_level="low", requires_connection=True, category="online",
)
WATCH_TABLE_LIST_TOOL = ToolSpec(
    name="superplc_watch_table_list",
    description="List offline PLC watch and force tables. Openness does not expose runtime monitoring or force activation.",
    input_schema={"type": "object", "properties": {}, "additionalProperties": False},
    danger_level="low", requires_connection=True, category="online",
)
WATCH_TABLE_EXPORT_TOOL = ToolSpec(
    name="superplc_watch_table_export",
    description="Export an offline watch or force table to SIMATIC ML.",
    input_schema={
        "type": "object",
        "properties": {
            "table_kind": {"type": "string", "enum": ["watch", "force"]},
            "table_name": {"type": "string"},
            "output_path": {"type": "string", "description": "Absolute output XML path."},
        },
        "required": ["table_kind", "output_path"],
        "additionalProperties": False,
    },
    danger_level="low", requires_connection=True, category="online",
)
WATCH_TABLE_IMPORT_TOOL = ToolSpec(
    name="superplc_watch_table_import",
    description="Preview or import a SIMATIC ML watch/force table into the offline project. Defaults to dry-run.",
    input_schema={
        "type": "object",
        "properties": {
            "table_kind": {"type": "string", "enum": ["watch", "force"]},
            "input_path": {"type": "string", "description": "Absolute input XML path."},
            "override": {"type": "boolean", "default": False},
            "dry_run": {"type": "boolean", "default": True},
            "confirm": {"type": "boolean", "default": False},
        },
        "required": ["table_kind", "input_path"],
        "additionalProperties": False,
    },
    danger_level="high", requires_connection=True, category="online",
)
DOWNLOAD_PREVIEW_TOOL = ToolSpec(
    name="superplc_download_preview",
    description="Preview the PLC target, online_state, can_apply, blockers and scoped callback policy. TIA provides actual callbacks only during download.",
    input_schema={"type": "object", "properties": ONLINE_SELECTION_PROPERTIES, "additionalProperties": False},
    danger_level="low", requires_connection=True, category="online",
)
DOWNLOAD_APPLY_TOOL = ToolSpec(
    name="superplc_download_apply",
    description="Download through Openness after Offline preview with can_apply=true and no blockers. Requires G97 owner confirmation. Stop/start require separate operations. Verify KeepOnlineUserManagementData when requested. Software-only ConsistentBlocksDownload and software AlarmTextLibrariesDownload require verified ConsistentDownload. No implicit full download, reset, expansion or protection change. Inspect the original event on callback failure.",
    input_schema={
        "type": "object",
        "properties": {
            **ONLINE_SELECTION_PROPERTIES,
            "download_scope": {
                "type": "string",
                "enum": ["hardware", "software", "software_changes", "hardware_and_software", "hardware_and_software_changes"],
            },
            "stop_before": {"type": "boolean", "default": False, "description": "Must be false. Request STOP separately."},
            "start_after": {"type": "boolean", "default": False, "description": "Must be false. Request RUN separately."},
            "confirmation": {"type": "string", "description": "Must equal DOWNLOAD_TO_PLC."},
        },
        "required": ["download_scope", "confirmation"],
        "additionalProperties": False,
    },
    danger_level="critical", requires_connection=True, category="online",
)
UPLOAD_PREVIEW_TOOL = ToolSpec(
    name="superplc_upload_preview",
    description="Preview a StationUpload target; no project change is made.",
    input_schema={
        "type": "object",
        "properties": {
            "mode_name": {"type": "string", "default": "PN/IE"},
            "pc_interface_name": {"type": "string"},
            "pc_interface_number": {"type": "integer", "default": 1},
            "address": {"type": "string"},
        },
        "required": ["pc_interface_name", "address"],
        "additionalProperties": False,
    },
    danger_level="low", requires_connection=True, category="online",
)
UPLOAD_APPLY_TOOL = ToolSpec(
    name="superplc_upload_apply",
    description="Upload a station into the open project through StationUploadProvider and save it. Requires exact confirmation token.",
    input_schema={
        "type": "object",
        "properties": {
            "mode_name": {"type": "string", "default": "PN/IE"},
            "pc_interface_name": {"type": "string"},
            "pc_interface_number": {"type": "integer", "default": 1},
            "address": {"type": "string"},
            "confirmation": {"type": "string", "description": "Must equal UPLOAD_STATION_TO_PROJECT."},
        },
        "required": ["pc_interface_name", "address", "confirmation"],
        "additionalProperties": False,
    },
    danger_level="critical", requires_connection=True, category="online",
)

OPCUA_ENDPOINTS_TOOL = ToolSpec(
    name="superplc_opcua_endpoints",
    description="Discover OPC UA endpoints, security policies, token types, and server certificate fingerprints without starting a persistent session.",
    input_schema={
        "type": "object",
        "properties": {
            "endpoint_url": {"type": "string"},
            "timeout": {"type": "number", "default": 10},
        },
        "required": ["endpoint_url"],
        "additionalProperties": False,
    },
    danger_level="low", requires_connection=False, category="opcua",
)
OPCUA_TRUST_PREVIEW_TOOL = ToolSpec(
    name="superplc_opcua_trust_preview",
    description="Read currently presented OPC UA server certificates and SHA-256 fingerprints without trusting them.",
    input_schema=OPCUA_ENDPOINTS_TOOL.input_schema,
    danger_level="low", requires_connection=False, category="opcua",
)
OPCUA_TRUST_APPLY_TOOL = ToolSpec(
    name="superplc_opcua_trust_apply",
    description="Pin a currently presented OPC UA server certificate fingerprint. Requires exact confirmation.",
    input_schema={
        "type": "object",
        "properties": {
            "endpoint_url": {"type": "string"},
            "fingerprint": {"type": "string"},
            "confirmation": {"type": "string", "description": "Must equal TRUST_OPCUA_SERVER_CERTIFICATE."},
        },
        "required": ["endpoint_url", "fingerprint", "confirmation"],
        "additionalProperties": False,
    },
    danger_level="high", requires_connection=False, category="opcua",
)
OPCUA_CONNECT_TOOL = ToolSpec(
    name="superplc_opcua_connect",
    description="Create the persistent OPC UA runtime session. Secure mode is default; SecurityPolicy None requires allow_insecure=true.",
    input_schema={
        "type": "object",
        "properties": {
            "endpoint_url": {"type": "string"},
            "security_policy": {"type": "string", "default": "None"},
            "security_mode": {"type": "string", "enum": ["None", "Sign", "SignAndEncrypt"], "default": "None"},
            "client_certificate_path": {"type": "string"},
            "client_private_key_path": {"type": "string"},
            "username": {"type": "string"},
            "password_env": {"type": "string", "description": "Environment variable containing the password; plaintext passwords are not accepted."},
            "allow_insecure": {"type": "boolean", "default": False},
            "timeout": {"type": "number", "default": 10},
            "reconnect_max_delay": {"type": "number", "default": 30},
            "write_allowlist": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "node_id": {"type": "string"},
                        "data_type": {"type": "string"},
                        "min": {"type": "number"},
                        "max": {"type": "number"},
                        "description": {"type": "string"},
                    },
                    "required": ["node_id", "data_type"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["endpoint_url"],
        "additionalProperties": False,
    },
    danger_level="medium", requires_connection=False, category="opcua",
)
OPCUA_STATUS_TOOL = ToolSpec(
    name="superplc_opcua_status",
    description="Return OPC UA session health, endpoint, subscriptions, monitored-node count, and last error.",
    input_schema={"type": "object", "properties": {}, "additionalProperties": False},
    danger_level="low", requires_connection=False, category="opcua",
)
OPCUA_DISCONNECT_TOOL = ToolSpec(
    name="superplc_opcua_disconnect",
    description="Disconnect OPC UA and remove all runtime subscriptions.",
    input_schema={"type": "object", "properties": {}, "additionalProperties": False},
    danger_level="low", requires_connection=False, category="opcua",
)
OPCUA_BROWSE_TOOL = ToolSpec(
    name="superplc_opcua_browse",
    description="Browse OPC UA nodes with explicit depth and node-count limits.",
    input_schema={
        "type": "object",
        "properties": {
            "node_id": {"type": "string", "default": ""},
            "max_depth": {"type": "integer", "default": 2, "minimum": 0, "maximum": 10},
            "max_nodes": {"type": "integer", "default": 500, "minimum": 1, "maximum": 5000},
        },
        "additionalProperties": False,
    },
    danger_level="low", requires_connection=False, category="opcua",
)
OPCUA_RESOLVE_TOOL = ToolSpec(
    name="superplc_opcua_resolve",
    description="Resolve an OPC UA browse path below Objects and return the node's current DataValue.",
    input_schema={
        "type": "object",
        "properties": {"browse_path": {"type": "array", "items": {"type": "string"}}},
        "required": ["browse_path"],
        "additionalProperties": False,
    },
    danger_level="low", requires_connection=False, category="opcua",
)
OPCUA_READ_TOOL = ToolSpec(
    name="superplc_opcua_read",
    description="Read one OPC UA DataValue including quality and timestamps.",
    input_schema={
        "type": "object",
        "properties": {"node_id": {"type": "string"}},
        "required": ["node_id"],
        "additionalProperties": False,
    },
    danger_level="low", requires_connection=False, category="opcua",
)
OPCUA_READ_MANY_TOOL = ToolSpec(
    name="superplc_opcua_read_many",
    description="Read up to 500 OPC UA nodes and return per-node success, quality, and timestamps.",
    input_schema={
        "type": "object",
        "properties": {"node_ids": {"type": "array", "items": {"type": "string"}, "maxItems": 500}},
        "required": ["node_ids"],
        "additionalProperties": False,
    },
    danger_level="low", requires_connection=False, category="opcua",
)
OPCUA_SUBSCRIBE_TOOL = ToolSpec(
    name="superplc_opcua_subscribe",
    description="Create a bounded background data-change subscription and return a subscription_id.",
    input_schema={
        "type": "object",
        "properties": {
            "node_ids": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 1000},
            "publishing_interval_ms": {"type": "number", "default": 500, "minimum": 50},
            "sampling_interval_ms": {"type": "number", "default": 500, "minimum": 20},
            "queue_size": {"type": "integer", "default": 10, "minimum": 1, "maximum": 1000},
            "max_events": {"type": "integer", "default": 10000, "minimum": 100, "maximum": 100000},
        },
        "required": ["node_ids"],
        "additionalProperties": False,
    },
    danger_level="low", requires_connection=False, category="opcua",
)
OPCUA_ALARMS_TOOL = ToolSpec(
    name="superplc_opcua_subscribe_alarms",
    description="Subscribe to future OPC UA alarms and events. Use opcua_poll and opcua_unsubscribe. No acknowledgement or condition refresh.",
    input_schema={
        "type": "object", "additionalProperties": False, "required": [],
        "properties": {
            "source_node_id": {"type": "string", "minLength": 1, "default": "i=2253"},
            "publishing_interval_ms": {"type": "number", "minimum": 50, "maximum": 60000, "default": 500},
            "queue_size": {"type": "integer", "minimum": 1, "maximum": 1000, "default": 100},
            "max_events": {"type": "integer", "minimum": 100, "maximum": 100000, "default": 10000},
        },
    }, category="opcua",
)
OPCUA_POLL_TOOL = ToolSpec(
    name="superplc_opcua_poll",
    description="Read buffered subscription events after a sequence number without blocking.",
    input_schema={
        "type": "object",
        "properties": {
            "subscription_id": {"type": "string"},
            "after_sequence": {"type": "integer", "default": 0},
            "limit": {"type": "integer", "default": 1000, "minimum": 1, "maximum": 5000},
        },
        "required": ["subscription_id"],
        "additionalProperties": False,
    },
    danger_level="low", requires_connection=False, category="opcua",
)
OPCUA_UNSUBSCRIBE_TOOL = ToolSpec(
    name="superplc_opcua_unsubscribe",
    description="Delete one OPC UA subscription and its buffered events.",
    input_schema={
        "type": "object",
        "properties": {"subscription_id": {"type": "string"}},
        "required": ["subscription_id"],
        "additionalProperties": False,
    },
    danger_level="low", requires_connection=False, category="opcua",
)
OPCUA_WRITE_PREVIEW_TOOL = ToolSpec(
    name="superplc_opcua_write_preview",
    description="Validate an allowlisted OPC UA write, read the current value, and issue a short-lived one-time token.",
    input_schema={
        "type": "object",
        "properties": {
            "node_id": {"type": "string"},
            "value": {},
            "token_ttl_seconds": {"type": "integer", "default": 60, "minimum": 10, "maximum": 300},
        },
        "required": ["node_id", "value"],
        "additionalProperties": False,
    },
    danger_level="high", requires_connection=False, category="opcua",
)
OPCUA_WRITE_APPLY_TOOL = ToolSpec(
    name="superplc_opcua_write_apply",
    description="Execute one previously previewed OPC UA write after G97 owner confirmation. Token is single-use and never replayed after reconnect.",
    input_schema={
        "type": "object",
        "properties": {
            "write_token": {"type": "string"},
            "confirmation": {"type": "string", "description": "Must equal WRITE_OPCUA_VALUE."},
        },
        "required": ["write_token", "confirmation"],
        "additionalProperties": False,
    },
    danger_level="critical", requires_connection=False, category="opcua",
)

S7_TARGET_SCHEMA = {
    "anyOf": [
        {"type": "string", "description": "Catalog symbol or absolute S7 address."},
        {
            "type": "object",
            "properties": {
                "symbol": {"type": "string"},
                "address": {"type": "string"},
                "area": {"type": "string", "enum": ["I", "Q", "M", "DB"]},
                "db_number": {"type": "integer", "minimum": 0},
                "byte": {"type": "integer", "minimum": 0},
                "bit": {"type": "integer", "minimum": 0, "maximum": 7},
                "data_type": {"type": "string"},
                "size": {"type": "integer", "minimum": 1},
            },
            "additionalProperties": True,
        },
    ]
}

S7_PROBE_TOOL = ToolSpec(
    name="superplc_s7_probe",
    description="Test TCP/102 and optionally an S7 PUT/GET handshake without keeping a session.",
    input_schema={
        "type": "object",
        "properties": {
            "address": {"type": "string"},
            "rack": {"type": "integer", "default": 0},
            "slot": {"type": "integer", "default": 1},
            "tcp_port": {"type": "integer", "default": 102},
            "timeout": {"type": "number", "default": 3},
            "connect_test": {"type": "boolean", "default": True},
        },
        "required": ["address"],
        "additionalProperties": False,
    },
    category="s7",
)
S7_CONNECT_TOOL = ToolSpec(
    name="superplc_s7_connect",
    description="Create the default persistent classic S7 PUT/GET runtime session. Writes remain disabled unless explicitly allowlisted.",
    input_schema={
        "type": "object",
        "properties": {
            "address": {"type": "string"},
            "rack": {"type": "integer", "default": 0},
            "slot": {"type": "integer", "default": 1},
            "tcp_port": {"type": "integer", "default": 102},
            "write_allowlist": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "symbol": {"type": "string"},
                        "address": {"type": "string"},
                        "area": {"type": "string"},
                        "db_number": {"type": "integer"},
                        "byte": {"type": "integer"},
                        "bit": {"type": "integer"},
                        "data_type": {"type": "string"},
                        "min": {"type": "number"},
                        "max": {"type": "number"},
                        "allow_output_write": {"type": "boolean", "default": False},
                    },
                    "additionalProperties": True,
                },
            },
        },
        "required": ["address"],
        "additionalProperties": False,
    },
    danger_level="medium", category="s7",
)
S7_STATUS_TOOL = ToolSpec(
    name="superplc_s7_status",
    description="Check S7 connection. Set include_diagnostics=true for live CPU operating_mode, quality, source, time and identity. Unknown is not RUN.",
    input_schema={
        "type": "object",
        "properties": {"include_diagnostics": {"type": "boolean", "default": False}},
        "additionalProperties": False,
    },
    category="s7",
)
S7_DISCONNECT_TOOL = ToolSpec(
    name="superplc_s7_disconnect",
    description="Disconnect S7 and remove all polling watches.",
    input_schema={"type": "object", "properties": {}, "additionalProperties": False},
    category="s7",
)
S7_CATALOG_BUILD_TOOL = ToolSpec(
    name="superplc_s7_catalog_build",
    description="Build or replace the symbol-to-absolute-address catalog used by S7 runtime tools.",
    input_schema={
        "type": "object",
        "properties": {
            "entries": {
                "type": "array",
                "maxItems": 20000,
                "items": {
                    "type": "object",
                    "properties": {
                        "symbol": {"type": "string"},
                        "address": {"type": "string"},
                        "area": {"type": "string"},
                        "db_number": {"type": "integer"},
                        "byte": {"type": "integer"},
                        "bit": {"type": "integer"},
                        "data_type": {"type": "string"},
                        "size": {"type": "integer"},
                    },
                    "required": ["symbol"],
                    "additionalProperties": True,
                },
            },
            "replace": {"type": "boolean", "default": True},
        },
        "required": ["entries"],
        "additionalProperties": False,
    },
    category="s7",
)
S7_CATALOG_BUILD_PROJECT_TOOL = ToolSpec(
    name="superplc_s7_catalog_build_project",
    description="Build the S7 symbol catalog automatically from all current TIA project PLC tag tables through Openness.",
    input_schema={
        "type": "object",
        "properties": {
            "include_qualified_names": {"type": "boolean", "default": True}
        },
        "additionalProperties": False,
    },
    requires_connection=True,
    category="s7",
)
S7_CATALOG_STATUS_TOOL = ToolSpec(
    name="superplc_s7_catalog_status",
    description="List the current S7 symbol catalog.",
    input_schema={
        "type": "object",
        "properties": {"limit": {"type": "integer", "default": 100, "maximum": 1000}},
        "additionalProperties": False,
    },
    category="s7",
)
S7_RESOLVE_TOOL = ToolSpec(
    name="superplc_s7_resolve",
    description="Resolve a catalog symbol or validate an absolute I/Q/M/DB address.",
    input_schema={
        "type": "object",
        "properties": {"target": S7_TARGET_SCHEMA, "data_type": {"type": "string"}},
        "required": ["target"],
        "additionalProperties": False,
    },
    category="s7",
)
S7_READ_TOOL = ToolSpec(
    name="superplc_s7_read",
    description="Read one catalog symbol or absolute S7 address with decoded type and quality.",
    input_schema=S7_RESOLVE_TOOL.input_schema,
    category="s7",
)
S7_READ_MANY_TOOL = ToolSpec(
    name="superplc_s7_read_many",
    description="Batch up to 1000 S7 targets into contiguous area/DB reads.",
    input_schema={
        "type": "object",
        "properties": {
            "targets": {"type": "array", "items": S7_TARGET_SCHEMA, "maxItems": 1000},
            "max_gap": {"type": "integer", "default": 8, "minimum": 0, "maximum": 256},
            "max_chunk": {"type": "integer", "default": 480, "minimum": 1, "maximum": 8192},
        },
        "required": ["targets"],
        "additionalProperties": False,
    },
    category="s7",
)
S7_WATCH_TOOL = ToolSpec(
    name="superplc_s7_watch",
    description="Start bounded polling for S7 targets; only quality/value changes are queued.",
    input_schema={
        "type": "object",
        "properties": {
            "targets": {"type": "array", "items": S7_TARGET_SCHEMA, "maxItems": 1000},
            "interval_ms": {"type": "integer", "default": 250, "minimum": 50},
            "max_events": {"type": "integer", "default": 10000, "maximum": 100000},
        },
        "required": ["targets"],
        "additionalProperties": False,
    },
    category="s7",
)
S7_POLL_TOOL = ToolSpec(
    name="superplc_s7_poll",
    description="Poll buffered S7 watch change events.",
    input_schema={
        "type": "object",
        "properties": {
            "watch_id": {"type": "string"},
            "after_sequence": {"type": "integer", "default": 0},
            "limit": {"type": "integer", "default": 1000, "maximum": 5000},
        },
        "required": ["watch_id"],
        "additionalProperties": False,
    },
    category="s7",
)
S7_UNWATCH_TOOL = ToolSpec(
    name="superplc_s7_unwatch",
    description="Stop an S7 polling watch and remove its event buffer.",
    input_schema={
        "type": "object",
        "properties": {"watch_id": {"type": "string"}},
        "required": ["watch_id"],
        "additionalProperties": False,
    },
    category="s7",
)
S7_WRITE_PREVIEW_TOOL = ToolSpec(
    name="superplc_s7_write_preview",
    description="Preview an allowlisted S7 write and issue a short-lived single-use compare-and-set token.",
    input_schema={
        "type": "object",
        "properties": {
            "target": S7_TARGET_SCHEMA,
            "value": {},
            "ttl_seconds": {"type": "integer", "default": 30, "minimum": 5, "maximum": 120},
        },
        "required": ["target", "value"],
        "additionalProperties": False,
    },
    danger_level="high", category="s7",
)
S7_WRITE_APPLY_TOOL = ToolSpec(
    name="superplc_s7_write_apply",
    description="Apply and read-back verify one previewed S7 write after G97 owner confirmation. Token is single-use.",
    input_schema={
        "type": "object",
        "properties": {
            "token": {"type": "string"},
            "confirmation": {"type": "string", "description": "Must equal WRITE_S7_VALUE."},
        },
        "required": ["token", "confirmation"],
        "additionalProperties": False,
    },
    danger_level="critical", category="s7",
)

# ----------------------------------------------------------------------------
# Openness manual extensions (src/tia_engineering_ext.py)
# ----------------------------------------------------------------------------
_VCI_WS = {"type": "string", "description": "TIA VCI workspace name (e.g. Workspace_1)."}
_VCI_ROOT = {"type": "string", "description": "Absolute path to the VCI workspace root."}

XREF_TOOL = ToolSpec(
    name="superplc_xref",
    description=(
        "Cross references (Openness CrossReferenceService) for blocks, PLC tags/constants or UDTs. "
        "access_filter='write' includes nested writers. Check truncated and per-object errors before inferring completeness."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "object_names": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 50},
            "object_kind": {"type": "string", "enum": ["auto", "block", "tag", "plc_type"], "default": "auto"},
            "filter": {"type": "string", "enum": ["all", "with_references", "without_references", "unused"], "default": "all"},
            "access_filter": {"type": "string", "enum": ["read", "write", "call", "other"]},
            "max_depth": {"type": "number", "default": 2, "minimum": 0, "maximum": 6},
            "max_locations": {"type": "number", "default": 1000, "minimum": 1, "maximum": 20000},
        },
        "required": ["object_names"], "additionalProperties": False,
    },
    danger_level="low", requires_connection=True, category="read",
)

UNUSED_TAGS_TOOL = ToolSpec(
    name="superplc_unused_tags",
    description="List PLC tags with no cross-reference location (template residue finder). Optional tag_table_names filter.",
    input_schema={
        "type": "object",
        "properties": {
            "tag_table_names": {"type": "array", "items": {"type": "string"}},
            "max_tags": {"type": "number", "default": 2000, "minimum": 1, "maximum": 20000},
        },
        "additionalProperties": False,
    },
    danger_level="low", requires_connection=True, category="read",
)

DB_START_VALUES_TOOL = ToolSpec(
    name="superplc_db_start_values",
    description=(
        "Read or write DB member start values without exporting the DB (Openness 6.4.2.18). "
        "Without values: read (all members or member_paths). With values {path: value}: dry-run plan; "
        "apply needs dry_run=false and confirmation=WRITE_DB_START_VALUES (one undo unit)."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "block_name": {"type": "string"},
            "member_paths": {"type": "array", "items": {"type": "string"}},
            "values": {"type": "object", "additionalProperties": True},
            "dry_run": {"type": "boolean", "default": True},
            "confirmation": {"type": "string"},
            "max_members": {"type": "number", "default": 500},
        },
        "required": ["block_name"], "additionalProperties": False,
    },
    danger_level="high", requires_connection=True, category="write",
)

HW_CHANGE_TYPE_TOOL = ToolSpec(
    name="superplc_hw_change_type",
    description=(
        "Change a device item type, e.g. swap the CPU order number/firmware (DeviceItem.ChangeType, Openness 5.10.10). "
        "No partner list or feedback from Openness: the tool reads the type back. Different module families are rejected. "
        "Defaults to dry-run; apply requires confirmation=CHANGE_DEVICE_TYPE and the PLC offline. Archive the project first."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "device_name": {"type": "string"},
            "type_identifier": {"type": "string", "description": "e.g. OrderNumber:6ES7 513-1AM03-0AB0/V3.1"},
            "device_item_path": {"type": "string", "description": "Optional; default = head module (CPU)."},
            "dry_run": {"type": "boolean", "default": True},
            "confirmation": {"type": "string"},
        },
        "required": ["device_name", "type_identifier"], "additionalProperties": False,
    },
    danger_level="critical", requires_connection=False, category="hardware",
)

VCI_FIX_MAPPINGS_TOOL = ToolSpec(
    name="superplc_vci_fix_mappings",
    description=(
        "Re-point VCI mappings to the right workspace file (WorkspaceMapping.RelativeWorkspacePath, Openness 5.14.12), "
        "or create a missing one, without the TIA VCI editor. Dry-run by default; apply needs confirmation=FIX_VCI_MAPPINGS."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "workspace_name": _VCI_WS,
            "items": {
                "type": "array", "minItems": 1, "maxItems": 200,
                "items": {
                    "type": "object",
                    "properties": {
                        "object_name": {"type": "string"},
                        "relative_path": {"type": "string", "description": "e.g. \\PLC_OP20\\程序块\\0_SystemPiece\\Main.scl"},
                    },
                    "required": ["object_name", "relative_path"], "additionalProperties": False,
                },
            },
            "dry_run": {"type": "boolean", "default": True},
            "confirmation": {"type": "string"},
        },
        "required": ["workspace_name", "items"], "additionalProperties": False,
    },
    danger_level="high", requires_connection=True, category="vci",
)

VCI_INITIALIZE_STATUS_TOOL = ToolSpec(
    name="superplc_vci_initialize_status",
    description=(
        "Set VCI mappings in Unknown ('?') state to Equal (InitializeStatus, Openness 5.14.17). Only valid when neither file nor "
        "object changed since mapping, e.g. right after clone/connect. Dry-run lists Unknown items; apply needs confirmation=INITIALIZE_VCI_STATUS."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "workspace_name": _VCI_WS,
            "local_path": _VCI_ROOT,
            "relative_paths": {"type": "array", "items": {"type": "string"}},
            "dry_run": {"type": "boolean", "default": True},
            "confirmation": {"type": "string"},
        },
        "required": ["workspace_name", "local_path"], "additionalProperties": False,
    },
    danger_level="high", requires_connection=True, category="vci",
)

VCI_REBUILD_WORKSPACE_TOOL = ToolSpec(
    name="superplc_vci_rebuild_workspace",
    description=(
        "After cloning a station: create the VCI workspace (or re-point RootPath), connect every PLC object that has a matching "
        "file, initialize Unknown states, then compare. Replaces rebuilding the workspace in the TIA UI. "
        "Dry-run by default; apply needs confirmation=REBUILD_VCI_WORKSPACE."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "workspace_name": _VCI_WS,
            "local_path": _VCI_ROOT,
            "initialize_unknown": {"type": "boolean", "default": True},
            "dry_run": {"type": "boolean", "default": True},
            "confirmation": {"type": "string"},
        },
        "required": ["workspace_name", "local_path"], "additionalProperties": False,
    },
    danger_level="high", requires_connection=True, category="vci",
)

CHANGE_TRANSACTION_TOOL = ToolSpec(
    name="superplc_change_transaction",
    description=(
        "Sync selected VCI files in one call. Pass workspace_name, absolute local_path, relative_paths "
        "and dry_run=false to apply directly. Checks Offline and conflicts internally. Unchanged files skip "
        "push/compile/save. Optional dry_run=true returns a digest for reviewed changes. "
        "create_blocks=true selects new V20 LAD blocks only, never overwrites."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "workspace_name": _VCI_WS,
            "local_path": _VCI_ROOT,
            "relative_paths": {"type": "array", "items": {"type": "string"}, "minItems": 1},
            "auto_detect": {"type": "boolean", "default": False, "description": "Use the files changed since the local baseline instead of relative_paths."},
            "dry_run": {"type": "boolean", "default": True},
            "confirmation": {"type": "string", "description": "APPLY_CHANGE_TRANSACTION only for implicit scope, force, or disabling transaction/compile."},
            "expected_digest": {"type": "string", "description": "Exact digest of the selected input files and options, as in the transaction preview."},
            "expected_target": {
                "type":"object","description":"Optional guarded one-shot apply. Requires the shared broker target, generation and expected_digest. All paths must be changed.",
                "properties":{"instance":{"type":"string"},"generation":{"type":"integer"},
                              "pid":{"type":"integer"},"project":{"type":"string"},"plc":{"type":"string"}},
                "required":["instance","generation","pid","project","plc"],"additionalProperties":False},
            "require_all_changed":{"type":"boolean","default":False,"description":"Prevent a partial selection when some files already match."},
            "create_blocks":{"type":"boolean","default":False,"description":"Import new V20 LAD XML files only, then verify and map them."},
            "compile": {"type": "boolean", "default": True},
            "backup": {"type": "boolean", "default": False, "description":"Also copy the incoming local files."},
            "use_transaction": {"type": "boolean", "default": True},
            "force": {"type": "boolean", "default": False, "description": "Bypass the VCI conflict guard (forced recovery only)."},
        },
        "required": ["workspace_name", "local_path"], "additionalProperties": False,
    },
    danger_level="high", requires_connection=True, category="vci",
)

IMPORT_BLOCKS_TOOL = ToolSpec(
    name="superplc_import_blocks",
    description="Create new V20 LAD FC/FBs from explicit VCI XML paths. Preview by default. Offline only. Reject existing names, numbers and mappings. Compile, read back, map, save and compare. No download.",
    input_schema={
        "type": "object", "additionalProperties": False,
        "properties": {k: CHANGE_TRANSACTION_TOOL.input_schema["properties"][k] for k in (
            "workspace_name", "local_path", "relative_paths", "dry_run", "expected_digest",
            "expected_target", "backup", "require_all_changed")},
        "required": ["workspace_name", "local_path", "relative_paths"],
    },
    danger_level="high", requires_connection=True, category="vci",
)


def _lad_tool(op, description, fields, required):
    props = {
        "source_path": {"type":"string", "description":"Absolute XML path (.lad for write)."},
        "output_path": {"type":"string", "description":"Absolute .xml path. Only patch may update its input."},
        "drawing": {"type":"string", "description":(
            "Handwritten LAD, e.g. Demo 501 Example\n> Enable\n// Comment\nA ( B | /C ) : =Q\n"
            "Series uses spaces, parallel uses |, / is NC. +Q sets, -Q resets, Dest<1 moves. "
            "Patch takes one > network without a block header. See docs/LAD.md.")},
        "title": {"type":"string"},
        "dry_run": {"type":"boolean", "default":True},
        "expected_digest": {"type":"string", "description":"Output digest from preview."},
        "source_digest": {"type":"string", "description":"Required for in-place patch."},
        "require_xsd": {"type":"boolean", "default":False, "description":"Fail if local V20 XSDs are missing."},
        "network_index": {"type":"integer", "minimum":1},
        "limit": {"type":"integer", "minimum":1, "maximum":50, "default":5},
        "operation": {"type":"string", "enum":["insert", "replace", "delete"]},
        "compare_with": {"type":"string", "description":"Second absolute XML path."},
    }
    return ToolSpec(name="superplc_lad_" + op, description=description + " Local files only, no TIA session.",
                    input_schema={"type":"object", "properties":{k:props[k] for k in fields.split()},
                                  "required":required.split(), "additionalProperties":False},
                    danger_level="medium" if op in {"write", "patch"} else "low", category="lad")


LAD_TOOL_SPECS = [
    _lad_tool("write", "Encode a handwritten V20 LAD FC from drawing or source_path. Preview by default.",
              "source_path drawing title output_path dry_run expected_digest require_xsd", "output_path"),
    _lad_tool("validate", "Check V20 LAD wiring, labels and operands. Validate fragments against local XSDs when present.",
              "source_path require_xsd", "source_path"),
    _lad_tool("read", "Read V20 LAD networks with comments and wired conditions, starting at network 1.",
              "source_path network_index limit", "source_path"),
    _lad_tool("patch", "Insert before, replace or delete one numbered LAD network. Preview by default.",
              "source_path output_path network_index operation drawing source_digest dry_run expected_digest require_xsd",
              "source_path output_path network_index operation"),
    _lad_tool("compare", "Compare decoded V20 LAD connections, action order, declarations and texts ignoring regenerated IDs.",
              "source_path compare_with", "source_path compare_with"),
]

ONLINE_FINGERPRINT_TOOL = ToolSpec(
    name="superplc_online_fingerprint",
    description=(
        "Read the station fingerprints of a reachable PLC (FingerprintDataProvider, Openness 5.11.2.6) for a fast "
        "changed/unchanged check. Optionally save to JSON and compare with a previous file. Read-only; PLCs that "
        "ask for a read password are refused."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "address": {"type": "string", "description": "PLC IP address"},
            "mode_name": {"type": "string", "default": "PN/IE"},
            "pc_interface_name": {"type": "string"},
            "pc_interface_number": {"type": "number", "default": 1},
            "save_path": {"type": "string", "description": "Absolute JSON path to store the fingerprints."},
            "compare_with": {"type": "string", "description": "Absolute JSON path of an earlier capture."},
        },
        "required": ["address"], "additionalProperties": False,
    },
    danger_level="low", requires_connection=False, category="online",
)

VCI_DIRTY_FILES_TOOL = ToolSpec(
    name="superplc_vci_dirty_files",
    description=(
        "List workspace files changed/added/removed since the local sync baseline (local scan, milliseconds, no TIA call). "
        "The baseline is filled automatically by compare/push/pull from files VCI reports Equal or synced."
    ),
    input_schema={
        "type": "object",
        "properties": {"local_path": _VCI_ROOT},
        "required": ["local_path"], "additionalProperties": False,
    },
    danger_level="low", requires_connection=False, category="vci",
)

VCI_PREPARE_EDIT_TOOL = ToolSpec(
    name="superplc_vci_prepare_edit",
    description=(
        "Prepare only changed or not-yet-checked targets before editing. Targeted pull compare: "
        "objects changed in TIA are pulled into the workspace; local edits and conflicts are never overwritten. "
        "Returns absolute file paths with verdict ready / ready_local_edits / conflict / blocked. Writes only workspace files."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "workspace_name": _VCI_WS,
            "local_path": _VCI_ROOT,
            "block_names": {"type": "array", "items": {"type": "string"}, "maxItems": 100, "description": "PLC block / UDT / tag table names, e.g. [\"Lamp\", \"ST2_Seq\"]."},
            "relative_paths": {"type": "array", "items": {"type": "string"}, "maxItems": 100},
            "dry_run": {"type": "boolean", "default": False, "description": "true = only report, do not pull."},
        },
        "required": ["workspace_name", "local_path"], "additionalProperties": False,
    },
    danger_level="medium", requires_connection=True, category="vci",
)

EXTENSION_TOOL_SPECS: List[ToolSpec] = [
    VCI_DIRTY_FILES_TOOL,
    VCI_PREPARE_EDIT_TOOL,
    XREF_TOOL,
    UNUSED_TAGS_TOOL,
    DB_START_VALUES_TOOL,
    HW_CHANGE_TYPE_TOOL,
    VCI_FIX_MAPPINGS_TOOL,
    VCI_INITIALIZE_STATUS_TOOL,
    VCI_REBUILD_WORKSPACE_TOOL,
    CHANGE_TRANSACTION_TOOL,
    IMPORT_BLOCKS_TOOL,
    ONLINE_FINGERPRINT_TOOL,
]

# Slim tool set: connection + VCI sync + inspect + compile + project/hardware P0.
HMI_DEVELOPMENT_TOOLS = [
    ToolSpec(name="superplc_hmi_organize_folders", description="Inspect or create exact relative nested Classic screen/tag folders. Empty paths only lists folders and contained screens or tag tables. Does not move/delete objects. Preview first; apply requires scoped authorization, exact Offline state, and saves each created folder.", input_schema={"type":"object","properties":{"kind":{"type":"string","enum":["screens","tags"],"default":"screens"},"paths":{"type":"array","items":{"type":"string"},"default":[]},"dry_run":{"type":"boolean","default":True}},"additionalProperties":False}, danger_level="high", requires_connection=True, category="hmi"),
    ToolSpec(name="superplc_hmi_replace_screen", description="Preview or replace exactly one existing Classic screen using backup, save, Delete+Import and identity readback. Preserves name/number; optional target_folder_path relocates it to an existing exact relative directory. Otherwise preserves folder. Caller must authorize replacement. Export/compare content and navigation references, then compile/save after apply. Failed TIA sessions may require manual restore from backup.", input_schema={"type":"object","properties":{"screen_name":{"type":"string"},"input_path":{"type":"string"},"backup_path":{"type":"string"},"target_folder_path":{"type":"string","description":"Exact existing path relative to screen root. Empty string selects root; omitted preserves current folder."},"dry_run":{"type":"boolean","default":True}},"required":["screen_name","input_path","backup_path"],"additionalProperties":False}, danger_level="high", requires_connection=True, category="hmi"),
    ToolSpec(name="superplc_hmi_export_connection", description="Export one existing nonintegrated Classic PLC-HMI connection as Simatic ML. Integrated connections cannot be exported by Openness.", input_schema={"type":"object","properties":{"connection_name":{"type":"string"},"output_path":{"type":"string"}},"required":["connection_name","output_path"],"additionalProperties":False}, requires_connection=True, category="hmi"),
    ToolSpec(name="superplc_hmi_import_connection", description="Preview/import a Classic connection XML; dry-run by default. Does not create a connection without a reference XML.", input_schema={"type":"object","properties":{"input_path":{"type":"string"},"dry_run":{"type":"boolean","default":True},"override":{"type":"boolean","default":False}},"required":["input_path"],"additionalProperties":False}, requires_connection=True, danger_level="high", category="hmi"),
    ToolSpec(name="superplc_hmi_generate_layout", description="Offline layout JSON to native Classic screen/tag XML, HTML preview and binding audit. Does not import or control equipment.", input_schema={"type":"object","properties":{"layout_path":{"type":"string"},"output_directory":{"type":"string"}},"required":["layout_path","output_directory"],"additionalProperties":False}, category="hmi"),
    ToolSpec(name="superplc_hmi_save_project", description="Save the attached offline engineering project without closing TIA.", input_schema={"type":"object","properties":{},"additionalProperties":False}, requires_connection=True, category="hmi"),
]

DEFAULT_TOOL_SPECS: List[ToolSpec] = [
    *(ToolSpec(name=name, **spec) for name, spec in WEB_SPECS.items()),
    *LAD_TOOL_SPECS,
    *HMI_DEVELOPMENT_TOOLS,
    STATUS_TOOL,
    SCAN_PROCESS_TOOL,
    CONNECT_TOOL,
    CLONE_PROJECT_TOOL,
    OPEN_PROJECT_TOOL,
    CLOSE_PROJECT_TOOL,
    ARCHIVE_PROJECT_TOOL,
    RETRIEVE_PROJECT_TOOL,
    HW_LIST_TOOL,
    HW_READ_DEVICE_TOOL,
    HW_CATALOG_SEARCH_TOOL,
    HW_CREATE_DEVICE_TOOL,
    HW_SET_ATTRIBUTES_TOOL,
    HW_DELETE_DEVICE_TOOL,
    HW_SET_MODULE_START_ADDRESS_TOOL,
    HW_ASSIGN_IO_SYSTEM_TOOL,
    HW_PLUG_MODULE_TOOL,
    HW_READ_MODULE_ADDRESSES_TOOL,
    HW_LIST_PROFIDRIVE_IDENTIFIERS_TOOL,
    HW_RENAME_GSD_DAP_TOOL,
    PROJECT_TREE_TOOL,
    VCI_STATUS_TOOL,
    ENSURE_VCI_WORKSPACE_TOOL,
    VCI_UPDATE_WORKSPACE_TOOL,
    VCI_PULL_TOOL,
    VCI_PUSH_TOOL,
    VCI_PUSH_WORKSPACE_ALL_TOOL,
    VCI_COMPARE_WORKSPACE_TOOL,
    VCI_PULL_WORKSPACE_CHANGED_TOOL,
    VCI_CONNECT_BLOCKS_TOOL,
    READ_BLOCK_TOOL,
    SET_BLOCK_NUMBERS_TOOL,
    WRITE_SCL_BLOCK_TOOL,
    CREATE_DB_TOOL,
    READ_TAG_TABLE_TOOL,
    SYNC_TAG_TABLE_TOOL,
    DELETE_PLC_OBJECTS_TOOL,
    READ_HMI_TOOL,
    HMI_LIST_TOOL,
    HMI_CONNECT_TOOL,
    HMI_STATUS_TOOL,
    HMI_LIST_SCREENS_TOOL,
    HMI_EXPORT_SCREEN_TOOL,
    HMI_IMPORT_SCREEN_TOOL,
    HMI_LIST_SCREEN_TEMPLATES_TOOL,
    HMI_EXPORT_SCREEN_TEMPLATE_TOOL,
    HMI_IMPORT_SCREEN_TEMPLATE_TOOL,
    HMI_LIST_TAGS_TOOL,
    HMI_LIST_CONNECTIONS_TOOL,
    HMI_EXPORT_TAG_TABLE_TOOL,
    HMI_IMPORT_TAG_TABLE_TOOL,
    HMI_EXPORT_TEXT_LIST_TOOL,
    HMI_COMPILE_TOOL,
    HMI_TRANSFER_CAPABILITIES_TOOL,
    HMI_TRANSFER_PREVIEW_TOOL,
    HMI_TRANSFER_APPLY_TOOL,
    HMI_TRANSFER_STATUS_TOOL,
    HMI_TRANSFER_CANCEL_TOOL,
    HMI_ENSURE_TAG_TOOL,
    HMI_DELETE_TAGS_TOOL,
    HMI_PATCH_ARTIFACTS_TOOL,
    HMI_SETUP_STATION_SCREEN_TOOL,
    HMI_WRITE_STEP_TEXT_LIST_TOOL,
    HMI_IMPORT_TEXT_LIST_TOOL,
    HMI_LIST_TEXT_LISTS_TOOL,
    HMI_READ_TEXT_LIST_TOOL,
    HMI_WRITE_TEXT_LIST_TOOL,
    HMI_SYNC_ALARMS_FROM_PLC_TOOL,
    ONLINE_CONFIGURATION_TOOL,
    ONLINE_STATUS_TOOL,
    ONLINE_CONNECT_TOOL,
    ONLINE_DISCONNECT_TOOL,
    ONLINE_COMPARE_SOFTWARE_TOOL,
    WATCH_TABLE_LIST_TOOL,
    WATCH_TABLE_EXPORT_TOOL,
    WATCH_TABLE_IMPORT_TOOL,
    DOWNLOAD_PREVIEW_TOOL,
    DOWNLOAD_APPLY_TOOL,
    UPLOAD_PREVIEW_TOOL,
    UPLOAD_APPLY_TOOL,
    OPCUA_ENDPOINTS_TOOL,
    OPCUA_TRUST_PREVIEW_TOOL,
    OPCUA_TRUST_APPLY_TOOL,
    OPCUA_CONNECT_TOOL,
    OPCUA_STATUS_TOOL,
    OPCUA_DISCONNECT_TOOL,
    OPCUA_BROWSE_TOOL,
    OPCUA_RESOLVE_TOOL,
    OPCUA_READ_TOOL,
    OPCUA_READ_MANY_TOOL,
    OPCUA_SUBSCRIBE_TOOL,
    OPCUA_ALARMS_TOOL,
    OPCUA_POLL_TOOL,
    OPCUA_UNSUBSCRIBE_TOOL,
    OPCUA_WRITE_PREVIEW_TOOL,
    OPCUA_WRITE_APPLY_TOOL,
    S7_PROBE_TOOL,
    S7_CONNECT_TOOL,
    S7_STATUS_TOOL,
    S7_DISCONNECT_TOOL,
    S7_CATALOG_BUILD_TOOL,
    S7_CATALOG_BUILD_PROJECT_TOOL,
    S7_CATALOG_STATUS_TOOL,
    S7_RESOLVE_TOOL,
    S7_READ_TOOL,
    S7_READ_MANY_TOOL,
    S7_WATCH_TOOL,
    S7_POLL_TOOL,
    S7_UNWATCH_TOOL,
    S7_WRITE_PREVIEW_TOOL,
    S7_WRITE_APPLY_TOOL,
    COMPILE_TOOL,
    *EXTENSION_TOOL_SPECS,
]
