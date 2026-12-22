from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

logger = logging.getLogger(__name__)


class TiaHwService:
    """Hardware configuration read/write via TIA Openness."""

    DEVICE_ATTRS = (
        "Name",
        "TypeIdentifier",
        "IsGsd",
        "GsdName",
        "GsdType",
        "GsdId",
        "Comment",
        "Author",
    )

    DEVICE_ITEM_ATTRS = DEVICE_ATTRS + (
        "PositionNumber",
        "BuiltIn",
    )

    NETWORK_ATTRS = (
        "PnDeviceName",
        "PnDeviceNameAutoGeneration",
        "PnDeviceNameSetDirectly",
        "IpAddress",
        "SubnetMask",
        "RouterAddress",
        "UseIpProtocol",
    )

    def __init__(self, manager: Any) -> None:
        self.manager = manager
        self.root = Path.cwd()

    def _project(self) -> Any:
        project = getattr(self.manager, "project", None)
        if project is None:
            raise RuntimeError("No TIA project is open. Run superplc_open_project or superplc_connect first.")
        return project

    def _portal(self) -> Any:
        portal = getattr(self.manager, "portal", None)
        if portal is None:
            raise RuntimeError("Not connected to TIA Portal")
        return portal

    def _safe_str(self, value: Any) -> str:
        if value is None:
            return ""
        try:
            return str(value)
        except Exception:
            return ""

    def _read_attributes(self, obj: Any, names: Iterable[str]) -> Dict[str, Any]:
        result: Dict[str, Any] = {}
        for name in names:
            try:
                if hasattr(obj, "GetAttribute"):
                    result[name] = self._safe_str(obj.GetAttribute(name))
                else:
                    result[name] = self._safe_str(getattr(obj, name, ""))
            except Exception:
                try:
                    result[name] = self._safe_str(getattr(obj, name, ""))
                except Exception:
                    result[name] = ""
        return result

    def _read_network_attributes(self, obj: Any) -> Dict[str, str]:
        network: Dict[str, str] = {}
        for name in self.NETWORK_ATTRS:
            try:
                if hasattr(obj, "GetAttribute"):
                    value = obj.GetAttribute(name)
                    text = self._safe_str(value)
                    if text:
                        network[name] = text
            except Exception:
                continue
        return network

    def _iter_collection(self, value: Any) -> Iterable[Any]:
        if value is None:
            return []
        try:
            return list(value)
        except Exception:
            pass
        for attr in ("Items", "Devices", "Groups", "Subnets"):
            try:
                nested = getattr(value, attr, None)
                if nested is not None:
                    return list(nested)
            except Exception:
                continue
        return []

    def _collect_devices_from_composition(self, composition: Any, *, source: str) -> List[Dict[str, Any]]:
        rows: List[Dict[str, Any]] = []
        for device in self._iter_collection(composition):
            row = self._serialize_device(device, include_device_items=True)
            row["source"] = source
            rows.append(row)
        return rows

    def _collect_device_groups(self, groups: Any, *, parent_path: str = "") -> List[Dict[str, Any]]:
        result: List[Dict[str, Any]] = []
        for group in self._iter_collection(groups):
            name = self._safe_str(getattr(group, "Name", "")) or "unnamed_group"
            path = f"{parent_path}/{name}" if parent_path else name
            devices = self._collect_devices_from_composition(getattr(group, "Devices", None), source=f"device_group:{path}")
            nested = self._collect_device_groups(getattr(group, "Groups", None), parent_path=path)
            result.append(
                {
                    "name": name,
                    "path": path,
                    "device_count": len(devices),
                    "devices": devices,
                    "subgroups": nested,
                }
            )
        return result

    def _enumerate_all_devices(self, project: Any) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
        sections: Dict[str, Any] = {
            "project_devices": self._collect_devices_from_composition(getattr(project, "Devices", None), source="project.Devices"),
            "device_groups": [],
            "ungrouped_devices": [],
        }

        try:
            sections["device_groups"] = self._collect_device_groups(getattr(project, "DeviceGroups", None))
        except Exception as exc:
            sections["device_groups_error"] = str(exc)

        try:
            ungrouped = getattr(project, "UngroupedDevicesGroup", None)
            if ungrouped is not None:
                sections["ungrouped_devices"] = self._collect_devices_from_composition(
                    getattr(ungrouped, "Devices", None),
                    source="project.UngroupedDevicesGroup",
                )
        except Exception as exc:
            sections["ungrouped_devices_error"] = str(exc)

        all_devices: List[Dict[str, Any]] = []
        seen: set[str] = set()

        def add_unique(rows: List[Dict[str, Any]]) -> None:
            for row in rows:
                key = self._safe_str(row.get("Name", ""))
                if not key or key in seen:
                    continue
                seen.add(key)
                all_devices.append(row)

        add_unique(sections["project_devices"])
        add_unique(sections["ungrouped_devices"])

        def walk_groups(groups: List[Dict[str, Any]]) -> None:
            for group in groups:
                add_unique(group.get("devices") or [])
                walk_groups(group.get("subgroups") or [])

        walk_groups(sections.get("device_groups") or [])
        return all_devices, sections

    def _serialize_subnets(self, project: Any) -> List[Dict[str, Any]]:
        subnets: List[Dict[str, Any]] = []
        for subnet in self._iter_collection(getattr(project, "Subnets", None)):
            data = self._read_attributes(subnet, ("Name", "TypeIdentifier", "Comment", "Author"))
            data["object_type"] = self._safe_str(type(subnet))
            subnets.append(data)
        return subnets

    def _export_cax_aml(self, project: Any, output_path: Path) -> Dict[str, Any]:
        from System.IO import FileInfo

        output_path.parent.mkdir(parents=True, exist_ok=True)
        log_path = output_path.with_suffix(f"{output_path.suffix}.log")

        try:
            import Siemens.Engineering.Cax as Cax  # type: ignore

            cax_provider = project.GetService[Cax.CaxProvider]()
        except Exception as exc:
            return {"status": "skipped", "reason": f"CaxProvider not available: {exc}"}

        export_file = FileInfo(str(output_path))
        log_file = FileInfo(str(log_path))

        try:
            try:
                result = cax_provider.Export(project, export_file)
                return {
                    "status": "exported",
                    "aml_path": str(output_path),
                    "log_path": str(log_path),
                    "transfer_state": self._safe_str(getattr(result, "State", "")),
                    "error_count": int(getattr(result, "ErrorCount", 0) or 0),
                    "warning_count": int(getattr(result, "WarningCount", 0) or 0),
                }
            except TypeError:
                ok = bool(cax_provider.Export(project, export_file, log_file))
                return {
                    "status": "exported" if ok else "failed",
                    "aml_path": str(output_path),
                    "log_path": str(log_path),
                    "ok": ok,
                }
        except Exception as exc:
            return {"status": "failed", "error": str(exc), "aml_path": str(output_path), "log_path": str(log_path)}

    def _iter_devices(self, project: Any) -> Iterable[Any]:
        devices, _sections = self._enumerate_all_devices(project)
        for row in devices:
            name = self._safe_str(row.get("Name", ""))
            if not name:
                continue
            try:
                found = project.Devices.Find(name)
                if found is not None:
                    yield found
                    continue
            except Exception:
                pass
            try:
                ungrouped = getattr(project, "UngroupedDevicesGroup", None)
                if ungrouped is not None:
                    found = ungrouped.Devices.Find(name)
                    if found is not None:
                        yield found
            except Exception:
                pass

    def _find_device(self, device_name: str) -> Any:
        name = str(device_name or "").strip()
        if not name:
            raise ValueError("device_name is required")
        project = self._project()
        for device in self._iter_devices(project):
            if self._safe_str(getattr(device, "Name", "")) == name:
                return device
        raise ValueError(f"Device not found: {device_name}")

    def _serialize_device_item(self, item: Any, *, include_children: bool = True) -> Dict[str, Any]:
        data = self._read_attributes(item, self.DEVICE_ITEM_ATTRS)
        network = self._read_network_attributes(item)
        if network:
            data["network"] = network
        data["object_type"] = self._safe_str(type(item))
        if include_children:
            children: List[Dict[str, Any]] = []
            try:
                for child in item.DeviceItems:
                    children.append(self._serialize_device_item(child, include_children=True))
            except Exception:
                logger.debug("[HwService] DeviceItems enumeration failed", exc_info=True)
            data["device_items"] = children
        return data

    def _serialize_device(self, device: Any, *, include_device_items: bool = True) -> Dict[str, Any]:
        data = self._read_attributes(device, self.DEVICE_ATTRS)
        data["object_type"] = self._safe_str(type(device))
        if include_device_items:
            items: List[Dict[str, Any]] = []
            try:
                for item in device.DeviceItems:
                    items.append(self._serialize_device_item(item, include_children=True))
            except Exception:
                logger.debug("[HwService] root DeviceItems enumeration failed", exc_info=True)
            data["device_items"] = items
        return data

    def _write_report(self, name: str, payload: Dict[str, Any]) -> str:
        report_dir = self.root / "05_build" / "hw_reports"
        report_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        path = report_dir / f"{name}_{stamp}.json"
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return str(path)

    # ------------------------------------------------------------------
    # Read
    # ------------------------------------------------------------------
    def list_hardware(
        self,
        include_device_items: bool = True,
        output_path: Optional[str] = None,
        include_subnets: bool = True,
        export_aml: bool = True,
        full: bool = True,
    ) -> Dict[str, Any]:
        project = self._project()
        if full:
            devices, sections = self._enumerate_all_devices(project)
        else:
            devices = self._collect_devices_from_composition(getattr(project, "Devices", None), source="project.Devices")
            sections = {"project_devices": devices}

        if not include_device_items:
            for row in devices:
                row.pop("device_items", None)

        payload: Dict[str, Any] = {
            "project_name": self._safe_str(getattr(project, "Name", "")),
            "project_path": self._safe_str(getattr(project, "Path", "")),
            "device_count": len(devices),
            "devices": devices,
            "enumeration": sections,
            "summary": {
                "total_unique_devices": len(devices),
                "project_devices_count": len(sections.get("project_devices") or []),
                "ungrouped_devices_count": len(sections.get("ungrouped_devices") or []),
                "gsd_devices_count": sum(1 for d in devices if str(d.get("IsGsd", "")).lower() == "true"),
            },
        }

        if include_subnets:
            payload["subnets"] = self._serialize_subnets(project)
            payload["summary"]["subnet_count"] = len(payload["subnets"])

        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        project_slug = self._safe_str(getattr(project, "Name", "tia_project")).replace(" ", "_")
        report_dir = Path(str(output_path)).resolve().parent if output_path else (self.root / "05_build" / "hw_reports")
        report_dir.mkdir(parents=True, exist_ok=True)

        if export_aml:
            aml_path = report_dir / f"{project_slug}_hardware_{stamp}.aml"
            payload["cax_export"] = self._export_cax_aml(project, aml_path)

        if output_path:
            out = Path(str(output_path)).resolve()
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            payload["output_path"] = str(out)
        else:
            payload["report_path"] = self._write_report("hw_list_full", payload)

        return payload

    def read_device(self, device_name: str) -> Dict[str, Any]:
        device = self._find_device(device_name)
        return {
            "device_name": device_name,
            "device": self._serialize_device(device, include_device_items=True),
        }

    def catalog_search(
        self,
        filter_string: str = "",
        parent_type_identifier: Optional[str] = None,
        limit: int = 25,
    ) -> Dict[str, Any]:
        portal = self._portal()
        catalog = portal.HardwareCatalog
        needle = str(filter_string or "").strip()
        parent = str(parent_type_identifier or "").strip() or None

        if parent:
            entries = catalog.Find(needle, parent)
        else:
            entries = catalog.Find(needle)

        results: List[Dict[str, Any]] = []
        count = 0
        for entry in entries:
            if count >= max(1, int(limit)):
                break
            results.append(
                {
                    "type_identifier": self._safe_str(getattr(entry, "TypeIdentifier", "")),
                    "type_identifier_normalized": self._safe_str(getattr(entry, "TypeIdentifierNormalized", "")),
                    "type_name": self._safe_str(getattr(entry, "TypeName", "")),
                    "article_number": self._safe_str(getattr(entry, "ArticleNumber", "")),
                    "version": self._safe_str(getattr(entry, "Version", "")),
                    "catalog_path": self._safe_str(getattr(entry, "CatalogPath", "")),
                    "description": self._safe_str(getattr(entry, "Description", ""))[:500],
                }
            )
            count += 1

        return {
            "filter_string": needle,
            "parent_type_identifier": parent or "",
            "count": len(results),
            "entries": results,
        }

    # ------------------------------------------------------------------
    # Write
    # ------------------------------------------------------------------
    def create_device(
        self,
        type_identifier: str,
        device_item_name: str,
        device_name: str,
        dry_run: bool = False,
    ) -> Dict[str, Any]:
        type_id = str(type_identifier or "").strip()
        item_name = str(device_item_name or "").strip()
        dev_name = str(device_name or "").strip()
        if not type_id or not item_name or not dev_name:
            raise ValueError("type_identifier, device_item_name, and device_name are required")

        if dry_run:
            return {
                "status": "dry_run",
                "type_identifier": type_id,
                "device_item_name": item_name,
                "device_name": dev_name,
            }

        project = self._project()
        device = project.Devices.CreateWithItem(type_id, item_name, dev_name)
        return {
            "status": "created",
            "device_name": self._safe_str(getattr(device, "Name", dev_name)),
            "device": self._serialize_device(device, include_device_items=True),
        }

    def set_attributes(
        self,
        device_name: str,
        attributes: Dict[str, Any],
        device_item_path: Optional[str] = None,
        dry_run: bool = False,
        batch: bool = False,
    ) -> Dict[str, Any]:
        if not attributes:
            raise ValueError("attributes dict is required")

        # Compatibility bridge for clients whose MCP tool list was negotiated before
        # superplc_hw_assign_io_system was introduced.  It deliberately requires an
        # explicit operation marker and routes to the same guarded implementation;
        # it never treats this marker as a TIA hardware attribute.
        operation = str(attributes.get("_mcp_operation", "")).strip()
        if operation:
            if operation == "inspect_network":
                device = self._find_device(device_name)
                require = str(attributes.get("require") or "connector").strip().lower()
                selected_path, item, interface = self._select_network_interface(
                    device, device_item_path, "network", require
                )

                def snapshot(obj: Any) -> Dict[str, Any]:
                    values: Dict[str, Any] = {}
                    infos: List[Dict[str, str]] = []
                    try:
                        for info in obj.GetAttributeInfos():
                            name = self._safe_str(getattr(info, "Name", ""))
                            infos.append({
                                "name": name,
                                "access_mode": self._safe_str(getattr(info, "AccessMode", "")),
                                "type": self._safe_str(getattr(info, "Type", "")),
                            })
                            if name:
                                try:
                                    values[name] = self._safe_str(obj.GetAttribute(name))
                                except Exception as exc:
                                    values[name] = f"<error: {exc}>"
                    except Exception as exc:
                        infos.append({"name": "<GetAttributeInfos failed>", "access_mode": "", "type": str(exc)})
                    return {"type": self._safe_str(type(obj)), "attributes": values, "attribute_infos": infos}

                return {
                    "status": "inspected",
                    "device_name": device_name,
                    "interface_path": selected_path,
                    "item": snapshot(item),
                    "nodes": [snapshot(node) for node in list(getattr(interface, "Nodes", []) or [])],
                    "io_connectors": [snapshot(conn) for conn in list(getattr(interface, "IoConnectors", []) or [])],
                    "io_controllers": [snapshot(ctrl) for ctrl in list(getattr(interface, "IoControllers", []) or [])],
                }
            if operation == "configure_network":
                self._refresh_online_service()
                if not dry_run:
                    self._require_offline()
                device = self._find_device(device_name)
                require = str(attributes.get("require") or "connector").strip().lower()
                selected_path, _item, interface = self._select_network_interface(
                    device, device_item_path, "network", require
                )
                nodes = list(getattr(interface, "Nodes", []) or [])
                if len(nodes) != 1:
                    raise ValueError(f"Expected exactly one network node, got {len(nodes)}")
                node = nodes[0]
                address = str(attributes.get("address") or "").strip()
                pn_device_name = str(attributes.get("pn_device_name") or "").strip().lower()
                auto_pn_device_name = bool(attributes.get("auto_pn_device_name", False))
                connector_number = attributes.get("connector_number")
                if not address:
                    raise ValueError("address is required for configure_network")
                def read_attr(name: str) -> str:
                    try:
                        return self._safe_str(node.GetAttribute(name))
                    except Exception:
                        return ""
                before = {
                    "address": read_attr("Address"),
                    "subnet_mask": read_attr("SubnetMask"),
                    "pn_device_name": read_attr("PnDeviceName"),
                }
                plan = {
                    "status": "dry_run" if dry_run else "configured",
                    "device_name": device_name,
                    "interface_path": selected_path,
                    "before": before,
                    "requested": {
                        "address": address,
                        "pn_device_name": pn_device_name,
                        "auto_pn_device_name": auto_pn_device_name,
                        "connector_number": connector_number,
                    },
                }
                if dry_run:
                    return plan
                applied: List[str] = []
                node.SetAttribute("Address", address)
                applied.append("Address")
                if auto_pn_device_name:
                    try:
                        node.SetAttribute("PnDeviceNameSetDirectly", False)
                        applied.append("PnDeviceNameSetDirectly")
                    except Exception:
                        pass
                    try:
                        node.SetAttribute("PnDeviceNameAutoGeneration", True)
                        applied.append("PnDeviceNameAutoGeneration")
                    except Exception:
                        pass
                if pn_device_name:
                    try:
                        node.SetAttribute("PnDeviceNameAutoGeneration", False)
                        applied.append("PnDeviceNameAutoGeneration")
                    except Exception:
                        pass
                    try:
                        node.SetAttribute("PnDeviceNameSetDirectly", True)
                        applied.append("PnDeviceNameSetDirectly")
                    except Exception:
                        pass
                    node.SetAttribute("PnDeviceName", pn_device_name)
                    applied.append("PnDeviceName")
                if connector_number is not None:
                    connectors = list(getattr(interface, "IoConnectors", []) or [])
                    if not connectors:
                        raise ValueError("connector_number was supplied but no IoConnector exists")
                    requested_number = int(connector_number)
                    try:
                        current_number = int(connectors[0].GetAttribute("PnDeviceNumber"))
                    except Exception:
                        current_number = None
                    if current_number != requested_number:
                        import System

                        connectors[0].SetAttribute("PnDeviceNumber", System.Int32(requested_number))
                        applied.append("PnDeviceNumber")
                plan["applied_keys"] = applied
                plan["after"] = {
                    "address": read_attr("Address"),
                    "subnet_mask": read_attr("SubnetMask"),
                    "pn_device_name": read_attr("PnDeviceName"),
                }
                return plan
            if operation != "assign_io_system":
                raise ValueError(f"Unsupported _mcp_operation: {operation}")
            if str(attributes.get("remote_device_name") or device_name).strip() != str(device_name).strip():
                raise ValueError("remote_device_name must match device_name for assign_io_system")
            return self.assign_io_system(
                controller_device_name=attributes.get("controller_device_name"),
                remote_device_name=device_name,
                subnet_name=attributes.get("subnet_name"),
                io_system_name=attributes.get("io_system_name"),
                controller_interface_path=attributes.get("controller_interface_path"),
                remote_interface_path=attributes.get("remote_interface_path"),
                remote_connector_index=int(attributes.get("remote_connector_index", 0)),
                dry_run=dry_run,
            )

        device = self._find_device(device_name)
        target = device
        path = str(device_item_path or "").strip()
        if path:
            target = self._resolve_device_item_path(device, path)

        normalized = {str(k): v for k, v in attributes.items()}

        if dry_run:
            return {
                "status": "dry_run",
                "device_name": device_name,
                "device_item_path": path,
                "attributes": normalized,
            }

        if batch:
            # One SetAttributes call: TIA orders dependent attributes itself (V19+) and
            # reports each rejected attribute through AttributeDelegate (manual 5.9.11).
            batch_result = self._set_attributes_batch(target, normalized)
            batch_result.update({"device_name": device_name, "device_item_path": path, "attributes": normalized})
            if path:
                batch_result["target"] = self._serialize_device_item(target, include_children=False)
            return batch_result

        # Prefer per-key SetAttribute (rename_gsd_dap path). Batch KeyValuePair[str, object]
        # raises CLR "type(s) expected" under IronPython — use System.Object if batch needed.
        applied: List[str] = []
        errors: List[Dict[str, str]] = []
        for key, value in normalized.items():
            try:
                target.SetAttribute(key, value)
                applied.append(key)
                continue
            except Exception as exc_sa:
                err_sa = str(exc_sa)
            try:
                setattr(target, key, value)
                applied.append(key)
                continue
            except Exception as exc_attr:
                errors.append({"key": key, "set_attribute": err_sa, "setattr": str(exc_attr)})

        if errors and not applied:
            # Last resort: typed KeyValuePair batch with per-attribute error reporting.
            batch_result = self._set_attributes_batch(target, normalized)
            if batch_result["status"] == "failed":
                raise RuntimeError(
                    f"set_attributes failed: {errors}; batch={batch_result.get('error') or batch_result.get('attribute_errors')}"
                )
            applied = batch_result["applied_keys"]
            errors = batch_result["attribute_errors"]

        # Re-resolve device after Name change (lookup key may be stale)
        new_name = self._safe_str(getattr(target if path else device, "Name", device_name))
        if not path and "Name" in normalized:
            try:
                device = self._find_device(str(normalized["Name"]))
                new_name = self._safe_str(getattr(device, "Name", new_name))
            except Exception:
                pass

        if path:
            serialized = self._serialize_device_item(target, include_children=True)
        else:
            try:
                serialized = self._serialize_device(device, include_device_items=False)
            except Exception:
                serialized = {"Name": new_name}

        return {
            "status": "updated" if applied else "failed",
            "device_name": new_name,
            "previous_device_name": device_name,
            "device_item_path": path,
            "attributes": normalized,
            "applied_keys": applied,
            "errors": errors,
            "target": serialized,
        }

    def _set_attributes_batch(self, target: Any, normalized: Dict[str, Any]) -> Dict[str, Any]:
        """SetAttributes(IEnumerable<KeyValuePair<string,object>>, AttributeDelegate) — manual 5.9.11."""
        from System import Object
        from System.Collections.Generic import KeyValuePair, List as ClrList

        kvp_list = ClrList[KeyValuePair[str, Object]]()
        for key, value in normalized.items():
            kvp_list.Add(KeyValuePair[str, Object](key, value))
        attribute_errors: List[Dict[str, str]] = []

        def on_attribute_issue(attribute_configuration) -> None:
            attribute_errors.append({
                "key": self._safe_str(getattr(attribute_configuration, "Name", "")),
                "message": self._safe_str(getattr(attribute_configuration, "Message", "")),
                "selection": self._safe_str(getattr(attribute_configuration, "CurrentSelection", "")),
            })

        try:
            try:
                from Siemens.Engineering import AttributeDelegate  # type: ignore

                target.SetAttributes(kvp_list, AttributeDelegate(on_attribute_issue))
                api = "SetAttributes(attributes, AttributeDelegate)"
            except ImportError:
                target.SetAttributes(kvp_list)
                api = "SetAttributes(attributes)"
        except Exception as exc:
            return {"status": "failed", "error": str(exc), "attribute_errors": attribute_errors, "applied_keys": []}
        failed_keys = {e["key"] for e in attribute_errors}
        applied = [k for k in normalized if k not in failed_keys]
        return {
            "status": "updated" if not attribute_errors else ("partial" if applied else "failed"),
            "api": api,
            "applied_keys": applied,
            "attribute_errors": attribute_errors,
        }

    def _resolve_device_item_path(self, device: Any, path: str) -> Any:
        parts = [p.strip() for p in path.replace("\\", "/").split("/") if p.strip()]
        current = device
        for part in parts:
            found = None
            try:
                found = current.DeviceItems.Find(part)
            except Exception:
                found = None
            if found is None:
                for item in current.DeviceItems:
                    if self._safe_str(getattr(item, "Name", "")) == part:
                        found = item
                        break
            if found is None:
                raise ValueError(f"Device item not found at segment '{part}' in path '{path}'")
            current = found
        return current

    def delete_device(self, device_name: str, dry_run: bool = False) -> Dict[str, Any]:
        device = self._find_device(device_name)
        if dry_run:
            return {"status": "dry_run", "device_name": device_name}
        name = self._safe_str(getattr(device, "Name", device_name))
        device.Delete()
        return {"status": "deleted", "device_name": name}

    # ------------------------------------------------------------------
    # Extended HW helpers (IO addressing, module plug, profidrive IDs)
    # ------------------------------------------------------------------

    def _iter_device_items(self, item: Any, depth: int = 0) -> Iterable[Tuple[Any, int]]:
        yield item, depth
        try:
            for child in item.DeviceItems:
                yield from self._iter_device_items(child, depth + 1)
        except Exception:
            return

    def _find_device_item_by_name(self, device: Any, name: str) -> Any:
        target = str(name or "").strip()
        for item, _ in self._iter_device_items(device):
            if self._safe_str(getattr(item, "Name", "")) == target:
                return item
            # GSD module captions can be localized.  Accepting the stable TypeIdentifier
            # keeps address assignment usable when the MCP transport cannot round-trip a
            # localized caption such as a PROFIdrive telegram name.
            if target.startswith("GSD:") and self._safe_str(getattr(item, "TypeIdentifier", "")) == target:
                return item
        return None

    def _find_rack_item(self, device: Any) -> Any:
        for item, _ in self._iter_device_items(device):
            tid = self._safe_str(getattr(item, "TypeIdentifier", ""))
            if "/R/" in tid:
                return item
        try:
            for item in device.DeviceItems:
                tid = self._safe_str(getattr(item, "TypeIdentifier", ""))
                if "/DAP/" not in tid and "/M/" not in tid:
                    return item
        except Exception:
            pass
        try:
            return device.DeviceItems[0]
        except Exception:
            return None

    def _address_io_matches(self, addr: Any, io_type: str) -> bool:
        target = str(io_type or "").strip().lower()
        try:
            from Siemens.Engineering.HW.Enums import AddressIoType

            want = AddressIoType.Input if target == "input" else AddressIoType.Output
            return getattr(addr, "IoType", None) == want
        except Exception:
            atype = self._safe_str(getattr(addr, "IoType", "")).lower()
            return "diagnosis" not in atype and atype == target

    def _set_io_start_on_item(self, item: Any, io_type: str, start: int) -> tuple[bool, str]:
        import System

        last_err = ""
        for node in (item,):
            try:
                for child in node.DeviceItems:
                    for addr in child.Addresses:
                        if not self._address_io_matches(addr, io_type):
                            continue
                        addr.StartAddress = int(start)
                        return True, ""
            except Exception as exc:
                last_err = str(exc)
            try:
                for addr in node.Addresses:
                    if not self._address_io_matches(addr, io_type):
                        continue
                    addr.StartAddress = int(start)
                    return True, ""
            except Exception as exc:
                last_err = str(exc)
        return False, last_err

    def set_module_start_address(
        self,
        device_name: str,
        module_name: str,
        io_type: str,
        start: int,
        dry_run: bool = False,
    ) -> Dict[str, Any]:
        device = self._find_device(device_name)
        item = self._find_device_item_by_name(device, module_name)
        if item is None:
            raise ValueError(f"Module not found: {device_name}/{module_name}")
        if dry_run:
            return {
                "status": "dry_run",
                "device_name": device_name,
                "module_name": module_name,
                "io_type": io_type,
                "start": int(start),
            }
        ok, err = self._set_io_start_on_item(item, io_type, int(start))
        return {
            "status": "updated" if ok else "failed",
            "device_name": device_name,
            "module_name": module_name,
            "io_type": io_type,
            "start": int(start),
            "ok": ok,
            "error": err,
        }

    # ------------------------------------------------------------------
    # Network / IO-system assignment
    # ------------------------------------------------------------------
    def _network_interface(self, item: Any) -> Any:
        """Return the Openness NetworkInterface service for one DeviceItem."""
        try:
            import Siemens.Engineering.HW.Features as HWFeatures  # type: ignore

            return item.GetService[HWFeatures.NetworkInterface]()
        except Exception:
            return None

    def _network_interface_candidates(self, device: Any, path: Optional[str]) -> List[Tuple[str, Any, Any]]:
        selected_path = str(path or "").strip()
        if selected_path:
            item = self._resolve_device_item_path(device, selected_path)
            interface = self._network_interface(item)
            if interface is None:
                raise ValueError(f"No NetworkInterface service at {device.Name}/{selected_path}")
            return [(selected_path, item, interface)]

        candidates: List[Tuple[str, Any, Any]] = []
        for item, _depth in self._iter_device_items(device):
            interface = self._network_interface(item)
            if interface is not None:
                candidates.append((self._safe_str(getattr(item, "Name", "")), item, interface))
        return candidates

    def _select_network_interface(self, device: Any, path: Optional[str], role: str, require: str) -> Tuple[str, Any, Any]:
        candidates = self._network_interface_candidates(device, path)
        filtered: List[Tuple[str, Any, Any]] = []
        for candidate in candidates:
            interface = candidate[2]
            try:
                if require == "controller" and list(interface.IoControllers):
                    filtered.append(candidate)
                elif require == "connector" and list(interface.IoConnectors):
                    filtered.append(candidate)
            except Exception:
                continue
        if len(filtered) != 1:
            names = [entry[0] for entry in filtered or candidates]
            raise ValueError(
                f"Cannot uniquely select {role} NetworkInterface; candidates={names}. "
                f"Provide the corresponding *_interface_path."
            )
        return filtered[0]

    def _subnet(self, subnet_name: str) -> Any:
        name = str(subnet_name or "").strip()
        if not name:
            raise ValueError("subnet_name is required")
        project = self._project()
        try:
            found = project.Subnets.Find(name)
            if found is not None:
                return found
        except Exception:
            pass
        for subnet in self._iter_collection(getattr(project, "Subnets", None)):
            if self._safe_str(getattr(subnet, "Name", "")) == name:
                return subnet
        raise ValueError(f"Subnet not found: {name}")

    def _connect_interface_to_subnet(self, interface: Any, subnet: Any, dry_run: bool) -> Dict[str, Any]:
        nodes = list(getattr(interface, "Nodes", []) or [])
        if len(nodes) != 1:
            raise ValueError(f"Expected exactly one network node, got {len(nodes)}")
        node = nodes[0]
        current = getattr(node, "ConnectedSubnet", None)
        current_name = self._safe_str(getattr(current, "Name", "")) if current is not None else ""
        wanted_name = self._safe_str(getattr(subnet, "Name", ""))
        if current is not None and current_name != wanted_name:
            raise ValueError(f"Network node already belongs to another subnet: {current_name}")
        if current is None and not dry_run:
            node.ConnectToSubnet(subnet)
        return {"before": current_name, "after": wanted_name, "changed": current is None}

    def _require_offline(self) -> None:
        status = self.manager.online_status()
        state = self._safe_str((status or {}).get("online_state", ""))
        if state != "Offline":
            raise RuntimeError(f"Hardware mutation requires PLC Offline; current state: {state or 'unknown'}")

    def _refresh_online_service(self) -> None:
        """Refresh the online service together with this hot-loaded HW service."""
        import importlib
        import src.tia_online_service as online_mod

        importlib.reload(online_mod)
        self.manager._online_service = online_mod.TiaOnlineService(self.manager)

    def assign_io_system(
        self,
        controller_device_name: str,
        remote_device_name: str,
        subnet_name: str,
        io_system_name: Optional[str] = None,
        controller_interface_path: Optional[str] = None,
        remote_interface_path: Optional[str] = None,
        remote_connector_index: int = 0,
        dry_run: bool = False,
    ) -> Dict[str, Any]:
        """Put a remote IO connector on the PLC IO system through Openness actions."""
        self._refresh_online_service()
        # OnlineProvider access can invalidate previously materialized HW object
        # handles in an attached UI session.  Gate first, then resolve fresh HW
        # objects and perform the structural mutation without another provider call.
        if not dry_run:
            self._require_offline()
        controller = self._find_device(controller_device_name)
        remote = self._find_device(remote_device_name)
        subnet = self._subnet(subnet_name)
        ctrl_path, _ctrl_item, ctrl_interface = self._select_network_interface(
            controller, controller_interface_path, "controller", "controller"
        )
        try:
            remote_path, _remote_item, remote_interface = self._select_network_interface(
                remote, remote_interface_path, "remote device", "connector"
            )
        except ValueError:
            # Devices without IO connectors (HMI panels, PCs) cannot join an IO
            # system; only attach their single network node to the subnet so an
            # HMI connection to the PLC can be configured.
            plain = [
                c for c in self._network_interface_candidates(remote, remote_interface_path)
                if len(list(getattr(c[2], "Nodes", []) or [])) == 1
            ]
            if len(plain) != 1:
                raise
            remote_path, _remote_item, remote_interface = plain[0]
            preview = {
                "mode": "subnet_only",
                "remote_device_name": self._safe_str(getattr(remote, "Name", remote_device_name)),
                "remote_interface_path": remote_path,
                "subnet_name": self._safe_str(getattr(subnet, "Name", subnet_name)),
                "controller_subnet": self._connect_interface_to_subnet(ctrl_interface, subnet, True),
                "remote_subnet": self._connect_interface_to_subnet(remote_interface, subnet, True),
            }
            if dry_run:
                return {"status": "dry_run", "ok": True, "preview": preview}
            self._connect_interface_to_subnet(ctrl_interface, subnet, False)
            self._connect_interface_to_subnet(remote_interface, subnet, False)
            return {"status": "subnet_connected", "ok": True, "result": preview}
        io_controllers = list(ctrl_interface.IoControllers)
        if len(io_controllers) != 1:
            raise ValueError(f"Expected one IO controller, got {len(io_controllers)}")
        connectors = list(remote_interface.IoConnectors)
        connector_index = int(remote_connector_index)
        if not connectors or connector_index < 0 or connector_index >= len(connectors):
            raise ValueError(
                f"remote_connector_index {connector_index} is invalid; connector count={len(connectors)}"
            )
        io_controller = io_controllers[0]
        connector = connectors[connector_index]
        existing_io_system = getattr(io_controller, "IoSystem", None)
        current_assigned = getattr(connector, "ConnectedToIoSystem", None)
        if current_assigned is None:
            current_assigned = getattr(connector, "ConnectedIoSystem", None)
        if current_assigned is not None and existing_io_system is not None and current_assigned != existing_io_system:
            raise ValueError("Remote connector is already assigned to a different IO system")

        preview = {
            "controller_device_name": self._safe_str(getattr(controller, "Name", controller_device_name)),
            "controller_interface_path": ctrl_path,
            "remote_device_name": self._safe_str(getattr(remote, "Name", remote_device_name)),
            "remote_interface_path": remote_path,
            "subnet_name": self._safe_str(getattr(subnet, "Name", subnet_name)),
            "controller_subnet": self._connect_interface_to_subnet(ctrl_interface, subnet, True),
            "remote_subnet": self._connect_interface_to_subnet(remote_interface, subnet, True),
            "io_system_exists": existing_io_system is not None,
            "remote_already_assigned": current_assigned is not None,
            "remote_connector_count": len(connectors),
            "remote_connector_index": connector_index,
        }
        if dry_run:
            return {"status": "dry_run", "ok": True, "preview": preview}

        self._connect_interface_to_subnet(ctrl_interface, subnet, False)
        self._connect_interface_to_subnet(remote_interface, subnet, False)
        io_system = existing_io_system
        if io_system is None:
            name = str(io_system_name or "PNIO_1").strip()
            if not name:
                raise ValueError("io_system_name must not be empty when creating an IO system")
            io_system = io_controller.CreateIoSystem(name)
            preview["io_system_created"] = name
        if current_assigned is None:
            connector.ConnectToIoSystem(io_system)
            preview["assignment_changed"] = True
        else:
            preview["assignment_changed"] = False
        preview["io_system_name"] = self._safe_str(getattr(io_system, "Name", io_system_name or ""))
        return {"status": "assigned", "ok": True, "result": preview}

    def _plug_parents(self, device: Any, parent_path: Optional[str] = None) -> List[Tuple[str, Any]]:
        """Candidates for CanPlugNew/PlugNew: explicit path, rack, DAP, drive modules, device."""
        out: List[Tuple[str, Any]] = []
        seen: set[int] = set()

        def add(label: str, obj: Any) -> None:
            if obj is None:
                return
            oid = id(obj)
            if oid in seen:
                return
            if not hasattr(obj, "CanPlugNew") or not hasattr(obj, "PlugNew"):
                return
            seen.add(oid)
            out.append((label, obj))

        path = str(parent_path or "").strip()
        if path:
            add(path, self._resolve_device_item_path(device, path))
            return out

        add("device", device)
        rack = self._find_rack_item(device)
        add("rack", rack)
        for item, _ in self._iter_device_items(device):
            tid = self._safe_str(getattr(item, "TypeIdentifier", ""))
            name = self._safe_str(getattr(item, "Name", ""))
            if "/DAP/" in tid:
                add(f"dap:{name}", item)
            elif "/M/" in tid:
                add(f"module:{name}", item)
            elif "/R/" in tid:
                add(f"rack:{name}", item)
        return out

    def _try_can_plug(self, parent: Any, type_id: str, mod_name: str, slot: int) -> bool:
        try:
            return bool(parent.CanPlugNew(type_id, mod_name, int(slot)))
        except Exception:
            return False

    def plug_module(
        self,
        device_name: str,
        type_identifier: str,
        module_name: str,
        slot: Optional[int] = None,
        dry_run: bool = False,
        parent_path: Optional[str] = None,
        auto_probe: bool = True,
        slot_range: Optional[List[int]] = None,
    ) -> Dict[str, Any]:
        """Plug module via CanPlugNew/PlugNew.

        V90 telegram (IDS_TEL111) often cannot plug on rack — probe DAP/drive/device.
        S7-1200 OrderNumber modules plug on System rack; use auto_probe + slot_range.
        """
        device = self._find_device(device_name)
        type_id = str(type_identifier or "").strip()
        mod_name = str(module_name or "").strip()
        if not type_id or not mod_name:
            raise ValueError("type_identifier and module_name are required")

        parents = self._plug_parents(device, parent_path)
        if not parents:
            raise RuntimeError(f"No PlugNew-capable parent on device: {device_name}")

        if slot_range:
            slots = [int(s) for s in slot_range]
        elif slot is not None and not auto_probe:
            slots = [int(slot)]
        elif slot is not None and auto_probe:
            # Prefer requested slot, then nearby
            base = int(slot)
            slots = [base] + [s for s in range(0, 16) if s != base]
        else:
            slots = list(range(0, 16))

        probes: List[Dict[str, Any]] = []
        hit: Optional[Tuple[str, Any, int]] = None
        for label, parent in parents:
            for slot_no in slots:
                ok = self._try_can_plug(parent, type_id, mod_name, slot_no)
                probes.append({"parent": label, "slot": slot_no, "can_plug": ok})
                if ok and hit is None:
                    hit = (label, parent, slot_no)
                    if not auto_probe:
                        break
            if hit is not None and (not auto_probe or parent_path):
                break
            if hit is not None and auto_probe:
                # First success wins when auto_probe
                break

        # PROFIdrive telegrams occupy one mutually-exclusive GSD slot.  TIA reports
        # CanPlugNew=false until the previously selected telegram is removed.  Keep
        # this narrowly scoped to a Telegram 111 migration; other module plugs must
        # remain non-destructive.
        replacement = None
        if hit is None and "ID_PROFIdrive_ST111" in type_id:
            for item, _depth in self._iter_device_items(device):
                existing_type = self._safe_str(getattr(item, "TypeIdentifier", ""))
                if "ID_PROFIdrive_ST" in existing_type and "ID_PROFIdrive_ST111" not in existing_type:
                    replacement = item
                    break

        if dry_run:
            return {
                "status": "dry_run",
                "device_name": device_name,
                "type_identifier": type_id,
                "module_name": mod_name,
                "requested_slot": slot,
                "parent_path": parent_path,
                "auto_probe": auto_probe,
                "would_plug": (
                    {"parent": hit[0], "slot": hit[2]} if hit else None
                ),
                "would_replace": {
                    "module_name": self._safe_str(getattr(replacement, "Name", "")),
                    "type_identifier": self._safe_str(getattr(replacement, "TypeIdentifier", "")),
                } if replacement is not None else None,
                "probe_hits": [p for p in probes if p["can_plug"]],
                "probe_count": len(probes),
            }

        if hit is None:
            if replacement is not None:
                old_name = self._safe_str(getattr(replacement, "Name", ""))
                old_type = self._safe_str(getattr(replacement, "TypeIdentifier", ""))
                replacement.Delete()
                for label, parent in parents:
                    for slot_no in slots:
                        ok = self._try_can_plug(parent, type_id, mod_name, slot_no)
                        probes.append({"parent": label, "slot": slot_no, "can_plug": ok})
                        if ok:
                            hit = (label, parent, slot_no)
                            break
                    if hit is not None:
                        break
                if hit is None:
                    raise RuntimeError(
                        f"Removed incompatible telegram {old_name!r} ({old_type}) but could not plug "
                        f"{type_id!r}; project must be restored before continuing."
                    )
            else:
                raise RuntimeError(
                    f"CanPlugNew=false for {type_id!r} name={mod_name!r} on {device_name!r}; "
                    f"probed={len(probes)} parent/slot pairs; "
                    f"sample={probes[:12]}"
                )

        label, parent, slot_no = hit
        mod = parent.PlugNew(type_id, mod_name, slot_no)
        return {
            "status": "plugged",
            "device_name": device_name,
            "module_name": self._safe_str(getattr(mod, "Name", mod_name)),
            "slot": slot_no,
            "parent": label,
            "type_identifier": type_id,
            "replaced_telegram": old_type if replacement is not None else "",
            "probe_hits": [p for p in probes if p["can_plug"]],
        }

    def read_module_addresses(self, device_name: str) -> Dict[str, Any]:
        device = self._find_device(device_name)
        modules: List[Dict[str, Any]] = []
        for item, _ in self._iter_device_items(device):
            tid = self._safe_str(getattr(item, "TypeIdentifier", ""))
            row: Dict[str, Any] = {
                "name": self._safe_str(getattr(item, "Name", "")),
                "type_identifier": tid,
                "position": self._safe_str(getattr(item, "PositionNumber", "")),
                "addresses": [],
            }
            # Siemens system modules use OrderNumber: identifiers rather than the
            # /M/ marker used by GSD modules.  Detect modules from their actual
            # Address collections on the item and its SM child.
            try:
                for addr in item.Addresses:
                    row["addresses"].append({
                        "io_type": self._safe_str(getattr(addr, "IoType", "")),
                        "start": int(getattr(addr, "StartAddress", -1)),
                        "length": int(getattr(addr, "Length", 0)),
                        "on": self._safe_str(getattr(item, "Name", "")),
                    })
            except Exception:
                pass
            try:
                for child in item.DeviceItems:
                    for addr in child.Addresses:
                        row["addresses"].append({
                            "io_type": self._safe_str(getattr(addr, "IoType", "")),
                            "start": int(getattr(addr, "StartAddress", -1)),
                            "length": int(getattr(addr, "Length", 0)),
                            "on": self._safe_str(getattr(child, "Name", "")),
                        })
            except Exception:
                pass
            if row["addresses"]:
                modules.append(row)
        return {"device_name": device_name, "modules": modules}

    def list_profidrive_identifiers(
        self,
        device_name_prefix: str = "SRV_",
        telegram_suffix: str = "~驱动对象_1~标准报文_111_PZD-12_12",
    ) -> Dict[str, Any]:
        """Build Inovance/SV660F SINA_POS_LADDER strings from GSD DAP item names."""
        project = self._project()
        rows: List[Dict[str, Any]] = []
        for device in self._iter_devices(project):
            dev_name = self._safe_str(getattr(device, "Name", ""))
            if device_name_prefix and not dev_name.startswith(device_name_prefix):
                continue
            dap_name = ""
            for item, _ in self._iter_device_items(device):
                tid = self._safe_str(getattr(item, "TypeIdentifier", ""))
                if "/DAP/" in tid:
                    dap_name = self._safe_str(getattr(item, "Name", ""))
                    break
            if not dap_name:
                continue
            hw_id = f"{dap_name}{telegram_suffix}"
            rows.append({
                "device_name": dev_name,
                "dap_name": dap_name,
                "hardware_identifier": hw_id,
                "dap_matches_device": dap_name == dev_name,
            })
        rows.sort(key=lambda r: r["device_name"])
        return {
            "count": len(rows),
            "telegram_suffix": telegram_suffix,
            "servos": rows,
        }

    def rename_gsd_dap(
        self,
        device_name: str,
        dap_name: str | None = None,
        *,
        dry_run: bool = False,
        also_rename_device: bool = True,
    ) -> Dict[str, Any]:
        """Rename GSD DAP item; default dap_name = device_name (02_硬件组态.DapName rule).

        When also_rename_device=True and dap_name is provided (or equals target),
        rename the Device.Name via SetAttribute so DeviceName == DapName.
        """
        device = self._find_device(device_name)
        target = str(dap_name or device_name).strip()
        if not target:
            raise ValueError("dap_name required")
        dap_item = None
        for item, _ in self._iter_device_items(device):
            tid = self._safe_str(getattr(item, "TypeIdentifier", ""))
            if "/DAP/" in tid:
                dap_item = item
                break
        if dap_item is None:
            raise ValueError(f"No DAP item on device {device_name!r}")
        old_dap = self._safe_str(getattr(dap_item, "Name", ""))
        old_dev = self._safe_str(getattr(device, "Name", ""))
        if dry_run:
            return {
                "device_name": device_name,
                "old_dap_name": old_dap,
                "new_dap_name": target,
                "old_device_name": old_dev,
                "new_device_name": target if also_rename_device else old_dev,
                "also_rename_device": also_rename_device,
                "status": "dry_run",
            }
        dap_status = "already_ok"
        if old_dap != target:
            dap_item.SetAttribute("Name", target)
            dap_status = "renamed"
        dev_status = "skipped"
        new_dev = old_dev
        if also_rename_device and old_dev != target:
            try:
                device.SetAttribute("Name", target)
                new_dev = target
                dev_status = "renamed"
            except Exception as exc:
                try:
                    device.Name = target
                    new_dev = target
                    dev_status = "renamed_via_property"
                except Exception as exc2:
                    dev_status = f"failed:{exc};{exc2}"
        elif also_rename_device:
            dev_status = "already_ok"
            new_dev = old_dev
        return {
            "device_name": new_dev,
            "previous_device_name": old_dev,
            "old_dap_name": old_dap,
            "new_dap_name": target,
            "dap_status": dap_status,
            "device_status": dev_status,
            "status": "ok" if "failed" not in str(dev_status) else "partial",
        }
