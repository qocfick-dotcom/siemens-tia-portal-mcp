from __future__ import annotations

import os
import secrets
from src.device_guard import Blocked, Operation, Unverified, digest
from typing import Any, Dict, Iterable, List, Optional

from src.mcp.observability import current_event_id, get_event_recorder


from src import download_policy


class DownloadNotDispatched(RuntimeError):
    """Raised only before calling DownloadProvider.Download."""

    def __init__(self, message, code="DOWNLOAD.PREFLIGHT_FAILED"):
        super().__init__(message)
        self.code = code


class DownloadUnverified(RuntimeError):
    """The native call started, so the original event must be reviewed."""

    def __init__(self, message, code):
        super().__init__(message)
        self.code = code


class TiaOnlineService:
    """TIA Portal Openness online engineering operations.

    This service intentionally does not expose runtime tag monitoring, modify, or
    force activation because those operations are not part of the public
    Openness API.
    """

    def __init__(self, manager: Any) -> None:
        self.manager = manager
        self._generation = secrets.token_hex(16)

    def _require_project(self) -> None:
        if self.manager.project is None or self.manager.plc_software is None:
            raise RuntimeError("No PLC project is connected. Run superplc_connect first.")

    def _iter_device_items(self, device) -> Iterable[Any]:
        for item in device.DeviceItems:
            yield item
            for child in self._iter_child_items(item):
                yield child

    def _iter_child_items(self, item) -> Iterable[Any]:
        try:
            children = item.DeviceItems
        except Exception:
            return
        for child in children:
            yield child
            for nested in self._iter_child_items(child):
                yield nested

    def _plc_device_item(self):
        self._require_project()
        from Siemens.Engineering.HW.Features import SoftwareContainer

        for device in self.manager.project.Devices:
            for item in self._iter_device_items(device):
                try:
                    container = item.GetService[SoftwareContainer]()
                    if container is not None and container.Software is not None:
                        candidate = container.Software
                        if (
                            candidate == self.manager.plc_software
                            or (
                                "PlcSoftware" in str(type(candidate))
                                and str(getattr(candidate, "Name", ""))
                                == str(getattr(self.manager.plc_software, "Name", ""))
                            )
                        ):
                            return item
                except Exception:
                    continue
        raise RuntimeError("Cannot resolve the DeviceItem that owns the selected PLC software.")

    @staticmethod
    def _enum_name(value: Any) -> str:
        return str(value) if value is not None else ""

    @staticmethod
    def _collection_items(collection) -> List[Any]:
        return [item for item in collection]

    def _online_provider(self):
        from Siemens.Engineering.Online import OnlineProvider

        provider = self._plc_device_item().GetService[OnlineProvider]()
        if provider is None:
            raise RuntimeError("The selected PLC does not provide OnlineProvider.")
        return provider

    def _download_provider(self):
        from Siemens.Engineering.Download import DownloadProvider

        provider = self._plc_device_item().GetService[DownloadProvider]()
        if provider is None:
            raise RuntimeError("The selected PLC does not provide DownloadProvider.")
        return provider

    def _configuration_snapshot(self, configuration) -> Dict[str, Any]:
        modes = []
        for mode in configuration.Modes:
            interfaces = []
            for pc_interface in mode.PcInterfaces:
                interfaces.append(
                    {
                        "name": str(pc_interface.Name),
                        "number": int(pc_interface.Number),
                        "target_interfaces": [
                            str(target.Name) for target in pc_interface.TargetInterfaces
                        ],
                        "subnets": [
                            {
                                "name": str(subnet.Name),
                                "addresses": [str(address.Name) for address in subnet.Addresses],
                            }
                            for subnet in pc_interface.Subnets
                        ],
                    }
                )
            modes.append({"name": str(mode.Name), "pc_interfaces": interfaces})
        return {
            "is_configured": bool(configuration.IsConfigured),
            "modes": modes,
        }

    def configuration(self) -> Dict[str, Any]:
        provider = self._online_provider()
        return {
            "plc_name": self.manager.plc_display_name,
            "state": self._enum_name(provider.State),
            "configuration": self._configuration_snapshot(provider.Configuration),
        }

    @staticmethod
    def _find_named(collection, name: Optional[str], number: Optional[int] = None):
        if name:
            if number is None:
                found = collection.Find(name)
            else:
                found = collection.Find(name, int(number))
            if found is not None:
                return found
            raise RuntimeError(f"Connection object not found: {name}")
        items = [item for item in collection]
        if len(items) == 1:
            return items[0]
        labels = [str(getattr(item, "Name", "")) for item in items]
        raise RuntimeError(f"Connection selection is ambiguous; choose one of: {labels}")

    def _select_configuration(
        self,
        configuration,
        *,
        mode_name: str = "PN/IE",
        pc_interface_name: Optional[str] = None,
        pc_interface_number: int = 1,
        target_interface_name: Optional[str] = None,
        subnet_name: Optional[str] = None,
        address: Optional[str] = None,
        apply: bool = False,
    ):
        mode = self._find_named(configuration.Modes, mode_name)
        pc_interface = self._find_named(
            mode.PcInterfaces, pc_interface_name, pc_interface_number
        )
        selected = None
        if address:
            if subnet_name:
                subnet = self._find_named(pc_interface.Subnets, subnet_name)
                selected = subnet.Addresses.Find(address)
                if selected is None:
                    raise RuntimeError(
                        f"Address {address} is not projected in subnet {subnet_name}. "
                        "This Addresses collection is read-only for a DeviceItem; use the "
                        "projected address or the Download overload with an onlineAddress."
                    )
            else:
                selected = pc_interface.Addresses.Find(address)
                if selected is None:
                    raise RuntimeError(
                        f"Address {address} is not available on the selected PC interface. "
                        "Do not create an address on this read-only DeviceItem collection."
                    )
        elif subnet_name:
            subnet = self._find_named(pc_interface.Subnets, subnet_name)
            addresses = [item for item in subnet.Addresses]
            if not addresses:
                raise RuntimeError(f"Subnet has no address: {subnet_name}")
            selected = addresses[0]
        else:
            selected = self._find_named(
                pc_interface.TargetInterfaces, target_interface_name
            )
        if apply:
            success = configuration.ApplyConfiguration(selected)
            if success is False:
                raise RuntimeError("TIA Portal rejected the selected online configuration.")
        return selected

    def status(self) -> Dict[str, Any]:
        provider = self._online_provider()
        result = {
            "plc_name": self.manager.plc_display_name,
            "online_state": self._enum_name(provider.State),
        }
        # Mutation guards need only the authoritative State. Reading Configuration
        # can initialize native communication components, and has failed in V20
        # before an import even starts. Inspect it explicitly via configuration().
        result["configured"] = None
        result["configuration_status"] = "not_queried_use_online_configuration"
        return result

    def connect(self, **selection) -> Dict[str, Any]:
        provider = self._online_provider()
        if selection:
            self._select_configuration(provider.Configuration, apply=True, **selection)
        elif not provider.Configuration.IsConfigured:
            raise RuntimeError(
                "Online connection is not configured; provide interface selection parameters."
            )
        state = provider.GoOnline()
        return {"online_state": self._enum_name(state), "plc_name": self.manager.plc_display_name}

    def disconnect(self) -> Dict[str, Any]:
        provider = self._online_provider()
        provider.GoOffline()
        return {
            "online_state": self._enum_name(provider.State),
            "plc_name": self.manager.plc_display_name,
        }

    @staticmethod
    def _compare_element(element) -> Dict[str, Any]:
        children = [TiaOnlineService._compare_element(child) for child in element.Elements]
        return {
            "left_name": str(element.LeftName),
            "result": str(element.ComparisonResult),
            "right_name": str(element.RightName),
            "details": str(element.DetailedInformation),
            "children": children,
        }

    def compare_software(self) -> Dict[str, Any]:
        state = self.status()
        if state["online_state"].lower() != "online":
            raise RuntimeError("PLC must be Online before CompareToOnline.")
        result = self.manager.plc_software.CompareToOnline()
        return {
            "plc_name": self.manager.plc_display_name,
            "comparison": self._compare_element(result.RootElement),
        }

    def watch_table_list(self) -> Dict[str, Any]:
        group = self.manager.plc_software.WatchAndForceTableGroup
        return {
            "watch_tables": [
                {"name": str(table.Name), "consistent": bool(table.IsConsistent)}
                for table in group.WatchTables
            ],
            "force_tables": [
                {"name": str(table.Name), "consistent": bool(table.IsConsistent)}
                for table in group.ForceTables
            ],
        }

    def watch_table_export(
        self, *, table_kind: str, output_path: str, table_name: Optional[str] = None
    ) -> Dict[str, Any]:
        from System.IO import FileInfo
        from Siemens.Engineering import ExportOptions

        output_path = os.path.abspath(output_path)
        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        group = self.manager.plc_software.WatchAndForceTableGroup
        kind = str(table_kind).lower()
        if kind == "watch":
            table = group.WatchTables.Find(table_name)
        elif kind == "force":
            tables = [item for item in group.ForceTables]
            table = group.ForceTables.Find(table_name) if table_name else (tables[0] if tables else None)
        else:
            raise ValueError("table_kind must be 'watch' or 'force'.")
        if table is None:
            raise RuntimeError(f"{table_kind} table not found: {table_name or '<default>'}")
        table.Export(FileInfo(output_path), getattr(ExportOptions, "None"))
        return {"table_kind": kind, "table_name": str(table.Name), "output_path": output_path}

    def watch_table_import(
        self,
        *,
        table_kind: str,
        input_path: str,
        override: bool = False,
        dry_run: bool = True,
        confirm: bool = False,
    ) -> Dict[str, Any]:
        input_path = os.path.abspath(input_path)
        if not os.path.isfile(input_path):
            raise FileNotFoundError(input_path)
        preview = {
            "table_kind": str(table_kind).lower(),
            "input_path": input_path,
            "override": bool(override),
            "dry_run": bool(dry_run),
        }
        if dry_run:
            return preview
        if not confirm:
            raise RuntimeError("Import requires confirm=true after reviewing dry_run output.")
        from System.IO import FileInfo
        from Siemens.Engineering import ImportOptions

        group = self.manager.plc_software.WatchAndForceTableGroup
        kind = str(table_kind).lower()
        target = group.WatchTables if kind == "watch" else group.ForceTables if kind == "force" else None
        if target is None:
            raise ValueError("table_kind must be 'watch' or 'force'.")
        options = ImportOptions.Override if override else getattr(ImportOptions, "None")
        imported = target.Import(FileInfo(input_path), options)
        self.manager.project.Save()
        preview["imported"] = [str(item.Name) for item in imported]
        preview["dry_run"] = False
        return preview

    def _download_plan(self, selection):
        # Resolve the same route and read the actual OnlineProvider on each
        # call. A prior preview or the project version cannot prove Offline.
        provider = self._download_provider()
        target = self._select_configuration(provider.Configuration, apply=False, **selection)
        state = self.status().get("online_state")
        blockers = [] if state == "Offline" else ["PRECONDITION.PLC_NOT_OFFLINE"]
        return provider, target, {
            "plc_name": self.manager.plc_display_name,
            "project_name": str(self.manager.project.Name),
            "online_state": state,
            "can_apply": not blockers,
            "blockers": blockers,
            "target": str(getattr(target, "Name", target)),
        }

    def download_preview(self, **selection) -> Dict[str, Any]:
        provider, _, plan = self._download_plan(selection)
        return {
            **plan,
            "configuration": self._configuration_snapshot(provider.Configuration),
            # TIA supplies the actual choices only inside the download callback.
            "callback_policy": {
                "when_requested": {k: policy[1] for k, policy in download_policy.CALLBACKS.items()
                                   if policy[1] is not None},
                "scope_limits": {k: sorted(v) for k, v in download_policy.LIMITS.items()},
                "on_unknown_or_unverified": "abort; check the original event before any retry",
                "implicit_stop_or_start": False,
            },
            "user_management_policy": {"when_requested": download_policy.KEEP_USERS, "on_failure": "abort"},
        }

    @staticmethod
    def _set_upload_property(obj, property_name: str, candidates: List[str]) -> bool:
        import System

        prop = obj.GetType().GetProperty(property_name)
        if prop is None:
            return False
        enum_type = prop.PropertyType
        available = set(System.Enum.GetNames(enum_type))
        # Only StationUpload uses these alternatives. PLC download never tries a second choice.
        for candidate in candidates:
            if candidate not in available:
                continue
            try:
                prop.SetValue(obj, System.Enum.Parse(enum_type, candidate), None)
                return True
            except Exception:
                continue
        return False

    @staticmethod
    def _record_download_event(stage: str, message: str, data: Dict[str, Any]) -> None:
        get_event_recorder().record(
            f"tia.download.{stage}",
            event_id=current_event_id(),
            tool="superplc_download_apply",
            message=message,
            data=data,
        )

    def download_apply(
        self,
        *,
        download_scope: str,
        confirmation: str,
        stop_before: bool = False,
        start_after: bool = False,
        **selection,
    ) -> Dict[str, Any]:
        if confirmation != "DOWNLOAD_TO_PLC":
            raise DownloadNotDispatched("Set confirmation='DOWNLOAD_TO_PLC' to execute.")
        if type(stop_before) is not bool or type(start_after) is not bool:
            raise DownloadNotDispatched("Expected explicit boolean stop/start options")
        if stop_before or start_after:
            raise DownloadNotDispatched(
                "Combined download and stop/start is disabled. Authorize each operation separately.")
        try:
            from Siemens.Engineering.Download import DownloadConfigurationDelegate, DownloadOptions

            scope = str(download_scope).lower()
            options = download_policy.options_for(DownloadOptions, scope)
            provider, target, plan = self._download_plan(selection)
        except Exception as exc:
            raise DownloadNotDispatched(str(exc)) from exc
        if plan.get("online_state") != "Offline":
            raise DownloadNotDispatched(
                f"Download requires Offline. Current state: {plan.get('online_state') or 'unknown'}.",
                "PRECONDITION.PLC_NOT_OFFLINE",
            )
        if plan.get("can_apply") is not True or plan.get("blockers") != []:
            raise DownloadNotDispatched(f"Download preflight is incomplete or blocked: {plan.get('blockers')}")
        callback_log: List[Dict[str, Any]] = []
        policy_error = None

        def callback(phase, configuration):
            nonlocal policy_error
            if policy_error:
                raise RuntimeError(policy_error)
            entry = dict(phase=phase, type="unknown", scope=scope, handled=False, chosen=None, available=[])
            callback_log.append(entry)
            try:
                download_policy.select(configuration, phase, scope, entry, self._record_download_event)
            except download_policy.Refusal as exc:
                policy_error = str(exc)
            except Exception as exc:
                # Do not copy .NET exception bodies, credential prompts or values to chat.
                policy_error = (f"{entry['type']} requires {entry.get('required', 'a verified choice')}, "
                                f"selection or readback failed ({type(exc).__name__})")
            if policy_error:
                policy_error = f"Download blocked ({phase}, {scope}): {policy_error}"
                entry["policy_error"] = policy_error
            self._record_download_event(
                "pre_callback_done" if phase == "pre" else "post_callback",
                f"download {phase}-callback " + ("blocked" if policy_error else "handled"), entry)
            if policy_error:
                raise RuntimeError(policy_error)

        try:
            pre = DownloadConfigurationDelegate(lambda config: callback("pre", config))
            post = DownloadConfigurationDelegate(lambda config: callback("post", config))
        except Exception as exc:
            raise DownloadNotDispatched(str(exc)) from exc
        descriptor = dict(project=plan.get("project_name"), plc=plan.get("plc_name"),
                          route=plan.get("target"), selection=selection, generation=self._generation,
                          revision=getattr(self.manager, "_device_project_revision", None),
                          binding=digest([id(self.manager.project), id(getattr(self.manager, "plc_software", None)),
                                          getattr(self.manager, "_current_connect_pid", None),
                                          str(getattr(self.manager.project, "Path", ""))]))
        try:
            with Operation("superplc_download_apply", "download", descriptor,
                           dict(scope=scope, before=plan["online_state"])) as op:
                self._record_download_event(
                    "before",
                    "calling DownloadProvider.Download",
                    {"scope": scope, "target": str(getattr(target, "Name", target))},
                )
                try:
                    result = provider.Download(target, pre, post, options)
                    if policy_error:
                        raise RuntimeError(policy_error)
                except Exception as exc:
                    self._record_download_event(
                        "exception",
                        "DownloadProvider.Download raised",
                        {"scope": scope, "error": str(exc), "callbacks": callback_log},
                    )
                    # Openness can replace the callback error with "Error when executing delegate".
                    if policy_error:
                        raise DownloadUnverified(policy_error, "DOWNLOAD.CALLBACK_BLOCKED") from exc
                    # Even an explicit native rejection after the call is not proof
                    # of non-dispatch. Preserve the message and keep the event held.
                    code = ("DOWNLOAD.PROVIDER_ONLINE" if "not permitted in online mode" in str(exc).lower()
                            else "DOWNLOAD.UNVERIFIED")
                    raise DownloadUnverified(str(exc), code) from exc
                self._record_download_event(
                    "finished",
                    "DownloadProvider.Download finished",
                    {
                        "scope": scope,
                        "result_state": str(getattr(result, "State", "")),
                        "callbacks": callback_log,
                    },
                )
                op.mark("accepted_unverified" if str(result.State).lower() in
                        ("success", "warning", "successwithwarnings") else "unknown",
                        provider_state=str(result.State))
                return {
                    "owner_event": op.event,
                    "plc_name": self.manager.plc_display_name,
                    "scope": scope,
                    "result_state": str(result.State),
                    "callbacks": callback_log,
                }

        except Blocked as exc:
            raise DownloadNotDispatched(str(exc), "G97.OWNER_CONFIRMATION") from exc
        except Unverified as exc:
            raise DownloadUnverified(str(exc), "G97.UNVERIFIED") from exc

    def upload_preview(
        self, *, pc_interface_name: str, address: str, mode_name: str = "PN/IE", pc_interface_number: int = 1
    ) -> Dict[str, Any]:
        return {
            "project_name": str(self.manager.project.Name),
            "mode_name": mode_name,
            "pc_interface_name": pc_interface_name,
            "pc_interface_number": int(pc_interface_number),
            "address": address,
            "effect": "StationUpload adds the uploaded station to the open project.",
        }

    def upload_apply(
        self,
        *,
        pc_interface_name: str,
        address: str,
        confirmation: str,
        mode_name: str = "PN/IE",
        pc_interface_number: int = 1,
    ) -> Dict[str, Any]:
        if confirmation != "UPLOAD_STATION_TO_PROJECT":
            raise RuntimeError("Set confirmation='UPLOAD_STATION_TO_PROJECT' to execute.")
        from Siemens.Engineering.Upload import StationUploadProvider, UploadConfigurationDelegate

        provider = self.manager.project.GetService[StationUploadProvider]()
        if provider is None:
            raise RuntimeError("The project does not provide StationUploadProvider.")
        mode = self._find_named(provider.Configuration.Modes, mode_name)
        interface = self._find_named(
            mode.PcInterfaces, pc_interface_name, pc_interface_number
        )
        upload_address = interface.Addresses.Find(address)
        if upload_address is None:
            upload_address = interface.Addresses.Create(address)
        callback_log: List[Dict[str, Any]] = []

        def upload_callback(configuration):
            name = configuration.GetType().Name
            handled = self._set_upload_property(
                configuration, "CurrentSelection", ["Upload", "AcceptAll", "Continue", "NoAction"]
            )
            callback_log.append({"type": name, "handled": handled})
            if not handled:
                raise RuntimeError(f"Unhandled upload configuration: {name}")

        result = provider.StationUpload(
            upload_address, UploadConfigurationDelegate(upload_callback)
        )
        station = result.UploadedStation
        self.manager.project.Save()
        return {
            "uploaded_station": str(getattr(station, "Name", "")),
            "state": str(result.State),
            "warning_count": int(result.WarningCount),
            "callbacks": callback_log,
        }
