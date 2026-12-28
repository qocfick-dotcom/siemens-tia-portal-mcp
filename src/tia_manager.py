from __future__ import annotations

import os

from src.core.app_state import AppState
from src.tia_api import TiaApiFacade
from src.tia_bootstrap import TiaBootstrap
from src.tia_connection_discovery import TiaConnectionDiscovery
from src.tia_connection_state import ConnectionState
from src.tia_connection_service import TiaConnectionService
from src.tia_project_service import TiaProjectService
from src.tia_code_transform_service import TiaCodeTransformService
from src.tia_runtime_utils import RuntimeLogger
from src.tia_hw_service import TiaHwService
from src.tia_hmi_service import TiaHmiService
from src.tia_project_lifecycle_service import TiaProjectLifecycleService
from src.tia_vci_service import TiaVciService
from src.tia_engineering_ext import TiaEngineeringExtService
from src.tia_online_service import TiaOnlineService
from src.opcua_runtime_service import OpcUaRuntimeService
from src.s7_runtime_service import S7RuntimeService
from src.webapi_runtime_service import WebApiRuntimeService
from src.hmi_transfer_service import HmiTransferService


class _BootstrapLoadedVersionProxy:
    def __eq__(self, other):
        return TiaBootstrap._global_dll_loaded_version == other

    def __ne__(self, other):
        return TiaBootstrap._global_dll_loaded_version != other

    def __str__(self):
        return str(TiaBootstrap._global_dll_loaded_version)

    def __repr__(self):
        return repr(TiaBootstrap._global_dll_loaded_version)


class TiaManager:
    """Compatibility façade that keeps mutable state and forwards to dedicated layers."""

    def __init__(self, dll_path: str = None):
        self.portal = None
        self.project = None
        self.plc_software = None
        self.plc_display_name = ""
        self.connected = False
        self.connected_version = None
        self.fallback_dll_path = dll_path
        self.hmi_software = None
        self.hmi_connected = False
        self.hmi_device_name = ""
        self._current_connect_pid = None
        self._connection_mode = None
        self._owned_portal = False
        self.state = AppState()

        self._runtime_logger = RuntimeLogger(os.getcwd())
        self._bootstrap = TiaBootstrap(dll_path)
        self._discovery = TiaConnectionDiscovery()
        self._api = TiaApiFacade(self)
        self._connection_service = TiaConnectionService(self)
        self._project_service = TiaProjectService(self)
        self._transform_service = TiaCodeTransformService(self)
        self._vci_service = TiaVciService(self)
        self._lifecycle_service = TiaProjectLifecycleService(self)
        self._hw_service = TiaHwService(self)
        self._hmi_service = TiaHmiService(self)
        self._online_service = TiaOnlineService(self)
        self._engineering_ext = TiaEngineeringExtService(self)
        self._opcua_service = OpcUaRuntimeService(os.getcwd())
        self._s7_service = S7RuntimeService()
        self._webapi_service = WebApiRuntimeService()
        self._hmi_transfer_service = HmiTransferService(
            self._hmi_transfer_context,
            self.hmi_compile,
        )

    def _hmi_transfer_context(self):
        connected_name = str(
            self.hmi_device_name
            or getattr(self.hmi_software, "Name", "")
            or ""
        )
        rows = self._hmi_service.discover_hmi_devices() if self.project is not None else []
        selected = next(
            (
                row
                for row in rows
                if str(row.get("device_name") or "").casefold()
                == connected_name.casefold()
                or str(row.get("software_name") or "").casefold()
                == connected_name.casefold()
            ),
            {},
        )
        from src.device_guard import digest
        return {
            **selected,
            "binding": digest([getattr(self, "_current_connect_pid", None), id(self.project), id(self.hmi_software),
                               getattr(self, "_device_project_revision", None)]),
            "device_name": selected.get("device_name") or connected_name,
            "software_name": selected.get("software_name")
            or str(getattr(self.hmi_software, "Name", "") or ""),
            "hmi_kind": selected.get("hmi_kind")
            or self._hmi_service._software_kind(self.hmi_software),
            "tia_version": str(self.connected_version or ""),
            "project_name": str(getattr(self.project, "Name", "") or ""),
            "project_path": str(getattr(self.project, "Path", "") or ""),
            "hmi_connected": bool(self.hmi_connected),
        }

    def _get_runtime_log_path(self) -> str:
        return self._runtime_logger.get_runtime_log_path()

    def _rtlog(self, message: str, **kv):
        self._runtime_logger.rtlog(message, **kv)

    def _api_response(self, ok: bool, action: str, **data):
        return self._api._api_response(ok, action, **data)

    def _api_artifact(self, kind: str, text: str, **meta):
        return self._api._api_artifact(kind, text, **meta)

    def _api_lad_analysis(self, block_name: str, raw_text: str, network_index: int = None):
        return self._api._api_lad_analysis(block_name, raw_text, network_index=network_index)

    def get_running_processes(self):
        return self._discovery.get_running_processes()

    def _auto_find_and_load_dll(self, target_version: str):
        return self._bootstrap.auto_find_and_load_dll(target_version)

    def _resolve_plc_display_name(self, software) -> str:
        for attr_name in ("Name", "DisplayName"):
            try:
                value = str(getattr(software, attr_name, "") or "").strip()
                if value:
                    return value
            except Exception:
                pass
        return ""

    def _find_block_recursive(self, group, block_name: str):
        return self._project_service._find_block(block_name)

    def _connection_snapshot(self):
        hmi_label = str(self.hmi_device_name or getattr(self.hmi_software, "Name", "") or "")
        return ConnectionState(
            plc_connected=bool(self.connected),
            hmi_connected=bool(self.hmi_connected),
            version=self.connected_version,
            project_name=str(getattr(self.project, "Name", "") or ""),
            project_path=str(getattr(self.project, "Path", "") or ""),
            plc_name=self.plc_display_name or str(getattr(self.plc_software, "Name", "") or ""),
            hmi_name=hmi_label,
            selected_pid=self._current_connect_pid,
            selected_plc_name=self.plc_display_name or str(getattr(self.plc_software, "Name", "") or ""),
            selected_hmi_name=hmi_label,
        ).to_dict()

    def sync_connection(self, *, online: bool = False) -> None:
        project_name = str(getattr(self.project, "Name", "") or "")
        if not project_name:
            try:
                project_path = str(getattr(self.project, "Path", "") or "")
                if project_path:
                    project_name = os.path.basename(project_path.rstrip("\\/"))
            except Exception:
                project_name = ""
        plc_name = self.plc_display_name or str(getattr(self.plc_software, "Name", "") or "")
        tia_process_name = f"TIA Portal V{self.connected_version}" if self.connected_version else "TIA Portal"
        self.state.set_connection(
            connected=bool(self.connected and self.project and self.plc_software),
            tia_process_name=tia_process_name,
            tia_pid=self._current_connect_pid,
            project_name=project_name,
            plc_name=plc_name,
            online=bool(online or self.connected),
        )

    def connect(self, target_pid=None, target_plc_name=None):
        ok, msg = self._connection_service.connect(target_pid=target_pid, target_plc_name=target_plc_name)
        if ok:
            self.sync_connection(online=True)
        return ok, msg

    def connect_hmi(self, target_hmi_name=None):
        ok, msg = self._connection_service.connect_hmi(target_hmi_name=target_hmi_name)
        if ok:
            self.sync_connection(online=True)
        return ok, msg

    def get_project_tree(self):
        return self._project_service.get_project_tree()

    def read_block(self, target_blocks):
        return self._project_service.read_block(target_blocks)

    def read_tag_table(self, target_tag_tables):
        return self._project_service.read_tag_table(target_tag_tables)

    def read_plc_type(self, target_types):
        return self._project_service.read_plc_type(target_types)

    def read_hmi_element(self, element_type: str, element_name: str):
        return self._hmi_service.read_element(element_type, element_name)

    def hmi_list_devices(self):
        return self._hmi_service.list_devices()

    def hmi_status(self):
        return self._hmi_service.status()

    def hmi_list_screens(self, **kwargs):
        return self._hmi_service.list_screens(**kwargs)

    def hmi_read_screen(self, screen_name: str):
        return self._hmi_service.read_screen(screen_name)

    def hmi_export_screen(self, screen_name: str, output_path: str):
        return self._hmi_service.export_screen(screen_name, output_path)

    def hmi_import_screen(self, input_path: str, **kwargs):
        return self._hmi_service.import_screen(input_path, **kwargs)

    def hmi_list_screen_templates(self, **kwargs):
        return self._hmi_service.list_screen_templates(**kwargs)

    def hmi_export_screen_template(self, template_name: str, output_path: str):
        return self._hmi_service.export_screen_template(template_name, output_path)

    def hmi_import_screen_template(self, input_path: str, **kwargs):
        return self._hmi_service.import_screen_template(input_path, **kwargs)

    def hmi_list_tags(self, **kwargs):
        return self._hmi_service.list_tags(**kwargs)

    def hmi_list_connections(self):
        return self._hmi_service.list_connections()

    def hmi_export_tag_table(self, tag_table_name: str, output_path: str, **kwargs):
        return self._hmi_service.export_tag_table(tag_table_name, output_path, **kwargs)

    def hmi_export_connection(self, **kwargs):
        return self._hmi_service.export_connection(**kwargs)

    def hmi_import_connection(self, **kwargs):
        return self._hmi_service.import_connection(**kwargs)

    def hmi_generate_layout(self, **kwargs):
        from src.hmi.layout import generate_layout
        return generate_layout(**kwargs)

    def hmi_replace_screen(self, **kwargs):
        return self._hmi_service.replace_screen(**kwargs)

    def hmi_organize_folders(self, **kwargs):
        return self._hmi_service.organize_folders(**kwargs)

    def hmi_save_project(self):
        if self.project is None:
            raise RuntimeError("No project is open")
        self.project.Save()
        return {"saved": True, "project_path": str(self.project.Path)}

    def hmi_import_tag_table(self, tag_table_name: str, input_path: str, **kwargs):
        return self._hmi_service.import_tag_table(tag_table_name, input_path, **kwargs)

    def hmi_delete_tags(self, **kwargs):
        return self._hmi_service.delete_tags(**kwargs)

    def hmi_export_text_list(self, text_list_name: str, output_path: str):
        return self._hmi_service.export_text_list(text_list_name, output_path)

    def hmi_compile(self, **kwargs):
        return self._hmi_service.compile_hmi(**kwargs)

    def hmi_transfer_capabilities(self):
        return self._hmi_transfer_service.capabilities()

    def hmi_transfer_preview(self, **kwargs):
        return self._hmi_transfer_service.preview(**kwargs)

    def hmi_transfer_apply(self, **kwargs):
        return self._hmi_transfer_service.apply(**kwargs)

    def hmi_transfer_status(self, **kwargs):
        return self._hmi_transfer_service.status(**kwargs)

    def hmi_transfer_cancel(self, **kwargs):
        return self._hmi_transfer_service.cancel(**kwargs)

    def hmi_ensure_tag(self, tag_name: str, **kwargs):
        return self._hmi_service.ensure_tag(tag_name, **kwargs)

    def hmi_patch_artifacts(self, **kwargs):
        return self._hmi_service.patch_artifacts(**kwargs)

    def hmi_setup_station_screen(self, station: str, **kwargs):
        return self._hmi_service.setup_station_screen(station, **kwargs)

    def hmi_write_step_text_list(self, station: str, entries, output_dir: str, **kwargs):
        return self._hmi_service.write_step_text_list_artifact(station, entries, output_dir, **kwargs)

    def hmi_import_text_list(self, input_path: str, **kwargs):
        return self._hmi_service.import_text_list(input_path, **kwargs)

    def hmi_list_text_lists(self, **kwargs):
        return self._hmi_service.list_text_lists(**kwargs)

    def hmi_read_text_list(self, text_list_name: str, **kwargs):
        return self._hmi_service.read_text_list(text_list_name, **kwargs)

    def hmi_write_text_list(self, text_list_name: str, entries, **kwargs):
        return self._hmi_service.write_text_list(text_list_name, entries, **kwargs)

    def hmi_sync_alarm_text_lists_from_plc(self, **kwargs):
        return self._hmi_service.sync_alarm_text_lists_from_plc(**kwargs)

    def hmi_patch_discrete_alarm_texts(self, patches, **kwargs):
        return self._hmi_service.patch_discrete_alarm_texts(patches, **kwargs)

    def set_block_numbers(self, assignments, dry_run: bool = True, save: bool = True):
        return self._project_service.set_block_numbers(assignments, dry_run=dry_run, save=save)

    def write_scl_block(self, block_name: str, source_path: str, dry_run: bool = True, compile_after: bool = False):
        return self._project_service.write_scl_block(block_name, source_path, dry_run=dry_run, compile_after=compile_after)

    def create_db(self, *args, **kwargs):
        return self._project_service.create_db(*args, **kwargs)

    def write_db_values(self, *args, **kwargs):
        return self._project_service.write_db_values(*args, **kwargs)

    def sync_db(self, *args, **kwargs):
        return self._project_service.sync_db(*args, **kwargs)

    def sync_tag_table(self, *args, **kwargs):
        return self._project_service.sync_tag_table(*args, **kwargs)

    def delete_plc_objects(self, *args, **kwargs):
        return self._project_service.delete_plc_objects(*args, **kwargs)

    def sync_plc_type(self, *args, **kwargs):
        return self._project_service.sync_plc_type(*args, **kwargs)

    def export_workspace(self, output_dir: str = None, include_xml: bool = True, include_sources: bool = True, overwrite: bool = True):
        return self._project_service.export_workspace(output_dir=output_dir, include_xml=include_xml, include_sources=include_sources, overwrite=overwrite)

    def ensure_workspace_current(self, auto_export: bool = True, force_refresh: bool = False):
        return self._project_service.ensure_workspace_current(auto_export=auto_export, force_refresh=force_refresh)

    def vci_status(self, *args, **kwargs):
        return self._vci_service.status(*args, **kwargs)

    def ensure_vci_workspace(self, *args, **kwargs):
        return self._vci_service.ensure_workspace(*args, **kwargs)

    def vci_update_workspace(self, *args, **kwargs):
        return self._vci_service.update_workspace(*args, **kwargs)

    def vci_pull(self, *args, **kwargs):
        return self._vci_service.pull(*args, **kwargs)

    def vci_push(self, *args, **kwargs):
        return self._vci_service.push(*args, **kwargs)

    def patch_lad_network(self, block_name: str, network_index: int, network_xml: str, mode: str = "full_network_replace", intent=None) -> str:
        return self._transform_service.patch_lad_network(block_name, network_index, network_xml, mode=mode, intent=intent)

    def compile_plc(self, **kwargs):
        return self._transform_service.compile_plc(**kwargs)

    def compile_for_transaction(self):
        return self._transform_service.compile_plc(save_project=False, diagnostics_only=True)

    def online_configuration(self):
        return self._online_service.configuration()

    def online_status(self):
        return self._online_service.status()

    def online_connect(self, **kwargs):
        return self._online_service.connect(**kwargs)

    def online_disconnect(self):
        return self._online_service.disconnect()

    def online_compare_software(self):
        return self._online_service.compare_software()

    def watch_table_list(self):
        return self._online_service.watch_table_list()

    def watch_table_export(self, **kwargs):
        return self._online_service.watch_table_export(**kwargs)

    def watch_table_import(self, **kwargs):
        return self._online_service.watch_table_import(**kwargs)

    def download_preview(self, **kwargs):
        return self._online_service.download_preview(**kwargs)

    def download_apply(self, **kwargs):
        return self._online_service.download_apply(**kwargs)

    def upload_preview(self, **kwargs):
        return self._online_service.upload_preview(**kwargs)

    def upload_apply(self, **kwargs):
        return self._online_service.upload_apply(**kwargs)

    def opcua_endpoints(self, **kwargs):
        return self._opcua_service.endpoints(**kwargs)

    def opcua_trust_preview(self, **kwargs):
        return self._opcua_service.trust_preview(**kwargs)

    def opcua_trust_apply(self, **kwargs):
        return self._opcua_service.trust_apply(**kwargs)

    def opcua_connect(self, **kwargs):
        return self._opcua_service.connect(**kwargs)

    def opcua_status(self):
        return self._opcua_service.status()

    def opcua_disconnect(self):
        return self._opcua_service.disconnect()

    def opcua_browse(self, **kwargs):
        return self._opcua_service.browse(**kwargs)

    def opcua_resolve(self, **kwargs):
        return self._opcua_service.resolve(**kwargs)

    def opcua_read(self, **kwargs):
        return self._opcua_service.read(**kwargs)

    def opcua_read_many(self, **kwargs):
        return self._opcua_service.read_many(**kwargs)

    def opcua_subscribe(self, **kwargs):
        return self._opcua_service.subscribe(**kwargs)

    def opcua_subscribe_alarms(self, **kwargs):
        return self._opcua_service.subscribe_alarms(**kwargs)

    def opcua_poll(self, **kwargs):
        return self._opcua_service.poll(**kwargs)

    def opcua_unsubscribe(self, **kwargs):
        return self._opcua_service.unsubscribe(**kwargs)

    def opcua_write_preview(self, **kwargs):
        return self._opcua_service.write_preview(**kwargs)

    def opcua_write_apply(self, **kwargs):
        return self._opcua_service.write_apply(**kwargs)

    def s7_probe(self, **kwargs):
        return self._s7_service.probe(**kwargs)

    def s7_connect(self, **kwargs):
        return self._s7_service.connect(**kwargs)

    def s7_status(self, **kwargs):
        return self._s7_service.status(**kwargs)

    def s7_disconnect(self):
        return self._s7_service.disconnect()

    def s7_catalog_build(self, **kwargs):
        return self._s7_service.catalog_build(**kwargs)

    def s7_catalog_build_project(self, include_qualified_names: bool = True):
        entries = []
        errors = []
        for table, group_path in self._project_service._iter_tag_tables():
            table_name = str(getattr(table, "Name", "") or "")
            try:
                tags = getattr(table, "Tags")
            except Exception as exc:
                errors.append({"table": table_name, "error": str(exc)})
                continue
            for tag in tags:
                try:
                    name = str(getattr(tag, "Name", "") or "").strip()
                    address = str(getattr(tag, "LogicalAddress", "") or "").strip()
                    data_type = str(
                        getattr(tag, "DataTypeName", "")
                        or getattr(tag, "DataType", "")
                        or ""
                    ).strip()
                    if not name or not address:
                        continue
                    base = {
                        "symbol": name,
                        "address": address,
                        "data_type": data_type,
                        "source": "tia_openness_tag_table",
                        "tag_table": table_name,
                        "group_path": group_path,
                    }
                    entries.append(base)
                    if include_qualified_names and table_name:
                        entries.append({**base, "symbol": f"{table_name}.{name}"})
                except Exception as exc:
                    errors.append({"table": table_name, "error": str(exc)})
        result = self._s7_service.catalog_build(entries=entries, replace=True)
        result["source"] = "current_tia_project_tag_tables"
        result["enumeration_errors"] = errors
        result["note"] = (
            "I/Q/M and absolute DB tags are cataloged automatically. Nested DB members "
            "need absolute entries unless their offsets are present in an exported artifact."
        )
        return result

    def s7_catalog_status(self, **kwargs):
        return self._s7_service.catalog_status(**kwargs)

    def s7_resolve(self, **kwargs):
        return self._s7_service.resolve(**kwargs).to_dict()

    def s7_read(self, **kwargs):
        return self._s7_service.read(**kwargs)

    def s7_read_many(self, **kwargs):
        return self._s7_service.read_many(**kwargs)

    def s7_watch(self, **kwargs):
        return self._s7_service.watch(**kwargs)

    def s7_poll(self, **kwargs):
        return self._s7_service.poll(**kwargs)

    def s7_unwatch(self, **kwargs):
        return self._s7_service.unwatch(**kwargs)

    def s7_write_preview(self, **kwargs):
        return self._s7_service.write_preview(**kwargs)

    def s7_write_apply(self, **kwargs):
        return self._s7_service.write_apply(**kwargs)

    def close_runtime(self):
        self._webapi_service.close()
        self._opcua_service.close()
        self._s7_service.close()
        self._hmi_transfer_service.close()

    def clone_project(self, *args, **kwargs):
        return self._lifecycle_service.clone_project(*args, **kwargs)

    def open_project(self, *args, **kwargs):
        return self._lifecycle_service.open_project(*args, **kwargs)

    def close_project(self, *args, **kwargs):
        return self._lifecycle_service.close_project(*args, **kwargs)

    def archive_project(self, *args, **kwargs):
        return self._lifecycle_service.archive_project(*args, **kwargs)

    def retrieve_project(self, *args, **kwargs):
        return self._lifecycle_service.retrieve_project(*args, **kwargs)

    def hw_list(self, *args, **kwargs):
        return self._hw_service.list_hardware(*args, **kwargs)

    def hw_read_device(self, *args, **kwargs):
        return self._hw_service.read_device(*args, **kwargs)

    def hw_catalog_search(self, *args, **kwargs):
        return self._hw_service.catalog_search(*args, **kwargs)

    def hw_create_device(self, *args, **kwargs):
        return self._hw_service.create_device(*args, **kwargs)

    def hw_set_attributes(self, *args, **kwargs):
        return self._hw_service.set_attributes(*args, **kwargs)

    def hw_delete_device(self, *args, **kwargs):
        return self._hw_service.delete_device(*args, **kwargs)

    def hw_set_module_start_address(self, *args, **kwargs):
        return self._hw_service.set_module_start_address(*args, **kwargs)

    def hw_assign_io_system(self, *args, **kwargs):
        return self._hw_service.assign_io_system(*args, **kwargs)

    def hw_plug_module(self, *args, **kwargs):
        return self._hw_service.plug_module(*args, **kwargs)

    def hw_read_module_addresses(self, *args, **kwargs):
        return self._hw_service.read_module_addresses(*args, **kwargs)

    def hw_list_profidrive_identifiers(self, *args, **kwargs):
        return self._hw_service.list_profidrive_identifiers(*args, **kwargs)

    def hw_rename_gsd_dap(self, *args, **kwargs):
        return self._hw_service.rename_gsd_dap(*args, **kwargs)

    def vci_push_workspace_all(self, *args, **kwargs):
        return self._vci_service.push_workspace_all(*args, **kwargs)

    def vci_compare_workspace(self, *args, **kwargs):
        return self._vci_service.compare_workspace(*args, **kwargs)

    def vci_pull_workspace_changed(self, *args, **kwargs):
        return self._vci_service.pull_workspace_changed(*args, **kwargs)

    def vci_connect_blocks(self, *args, **kwargs):
        return self._vci_service.connect_blocks(*args, **kwargs)

    def api_status(self):
        return self._api.api_status()

    def api_connect(self, target_pid=None, target_plc_name=None, target_hmi_name=None, selection_index=None, selection_label=None, project_name=None):
        return self._api.api_connect(
            target_pid=target_pid,
            target_plc_name=target_plc_name,
            target_hmi_name=target_hmi_name,
            selection_index=selection_index,
            selection_label=selection_label,
            project_name=project_name,
        )

    def api_read_block(self, target_blocks):
        return self._api.api_read_block(target_blocks)

    def api_read_tag_table(self, target_tag_tables):
        return self._api.api_read_tag_table(target_tag_tables)

    def api_read_plc_type(self, target_types):
        return self._api.api_read_plc_type(target_types)

    def api_read_hmi(self, element_type: str, element_name: str):
        return self._api.api_read_hmi(element_type, element_name)

    def api_write_scl_block(self, block_name: str, scl_source: str = None, dry_run: bool = True, compile_after: bool = False, source_path: str = None):
        """Compatibility wrapper for the file-only SCL writer.

        Older callers passed the file path through ``scl_source``.  Preserve
        that positional shape, but never forward the removed ``source_path``
        keyword to ``TiaApiFacade.api_write_scl_block``.
        """
        resolved_source_path = source_path or scl_source
        return self._api.api_write_scl_block(
            block_name,
            resolved_source_path,
            dry_run=dry_run,
            compile_after=compile_after,
        )

    def api_export_workspace(self, output_dir: str = None, include_xml: bool = True, include_sources: bool = True, overwrite: bool = True):
        return self._api.api_export_workspace(output_dir=output_dir, include_xml=include_xml, include_sources=include_sources, overwrite=overwrite)

    def api_analyze_block(self, block_name: str, network_index: int = None):
        return self._api.api_analyze_block(block_name, network_index=network_index)

    def api_patch_lad_network(self, block_name: str, network_index: int, network_xml: str, mode: str = "full_network_replace", intent=None):
        return self._api.api_patch_lad_network(block_name, network_index, network_xml, mode=mode, intent=intent)

    def api_compile(self):
        return self._api.api_compile()

    def api_read_analyze_patch_compile(self, block_name: str, network_index: int, network_xml: str, intent=None):
        return self._api.api_read_analyze_patch_compile(block_name, network_index, network_xml, intent=intent)

    def dispatch_api(self, action: str, payload=None):
        return self._api.dispatch_api(action, payload)
