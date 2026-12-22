from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)


class TiaConnectionService:
    def __init__(self, manager: Any) -> None:
        self.manager = manager

    def connect(self, target_pid=None, target_plc_name=None):
        try:
            if self.manager.portal is not None:
                try:
                    self.manager.portal.Dispose()
                except Exception:
                    logger.debug("[TiaManager] 旧 portal 释放失败，继续重连。")
            self.manager.portal = self.manager.project = self.manager.plc_software = None
            self.manager.plc_display_name = ""
            self.manager.connected = False
            self.manager.connected_version = None
            self.manager.hmi_connected = False
            self.manager.hmi_software = None
            self.manager.hmi_device_name = ""

            if target_pid is not None:
                target_pid = int(target_pid)

            procs = self.manager.get_running_processes()
            discovery = getattr(self.manager, "_discovery", None)

            if not target_pid:
                if not procs:
                    return False, "未检测到运行中带有界面的博途项目，请确保博途已打开并加载了工程。"
                # Prefer a process whose title looks like a project path / name,
                # not the empty Portal splash shell.
                titled = [p for p in procs if p.get("has_window_title")]
                valid_procs = [
                    p for p in (titled or procs)
                    if p.get("project") and "TIA Portal" not in str(p.get("project"))
                ]
                best_proc = valid_procs[0] if valid_procs else (titled[0] if titled else procs[0])
                target_pid = best_proc["pid"]
                target_version = best_proc["version"]
                logger.info(f"自动锁定最优进程: PID={target_pid}, 版本=V{target_version}")
            else:
                # Explicit PID: do not fail solely because title-based scan was empty
                # (long-running MCP historically dropped untitled / path-only windows).
                matched = next((p for p in procs if int(p["pid"]) == target_pid), None)
                if matched is None and discovery is not None and hasattr(discovery, "resolve_process"):
                    matched = discovery.resolve_process(target_pid)
                if matched is None:
                    return (
                        False,
                        f"未找到 PID={target_pid} 的 Siemens.Automation.Portal 进程。"
                        f"当前扫描到: {[p.get('pid') for p in procs] or '无'}。"
                        "请确认博图仍在运行，或重启 Cursor 中的 superplc MCP 后再扫。",
                    )
                target_version = matched["version"]

            loaded_version = getattr(getattr(self.manager, "_bootstrap", None), "_global_dll_loaded_version", None)
            if loaded_version is not None and str(loaded_version) != str(target_version):
                return False, f"[NEED_RESTART] ❌ 跨版本致命冲突：\n后台底层引擎已被博途 [V{loaded_version}] 占用，无法直接连接 [V{target_version}]。\n\n👉 这是由于微软底层的限制造成的。\n请重启 MCP/助手进程以清理已加载的 TIA Openness DLL，然后重新连接目标项目。"

            load_success, load_msg = self.manager._auto_find_and_load_dll(target_version)
            if not load_success:
                return False, load_msg

            import Siemens.Engineering as tia
            from Siemens.Engineering.HW.Features import SoftwareContainer

            processes = tia.TiaPortal.GetProcesses()
            if not processes:
                return False, "API 连接失败: 找不到底层的博途进程句柄"

            target_process = None
            for p in processes:
                if p.Id == target_pid:
                    target_process = p
                    break

            if not target_process:
                visible_pids = [str(p.Id) for p in processes]
                return False, f"❌ 进程锁定失败：底层 API (V{target_version}) 无法抓取到您选择的进程 [PID: {target_pid}]。\n当前可见PID: {visible_pids}。\n可能进程已关闭，或者该进程不属于当前版本。"

            if getattr(self.manager, "shared_broker", False):
                from src.mcp_session_guard import foreign_sessions
                handover = getattr(self.manager, "expected_handover", None)
                if handover:
                    from src.mcp_handover import identity, matches_project
                    if (identity(target_pid) != handover["target"] or
                            not matches_project(target_process.ProjectPath, handover["project_file"])):
                        return False, "交接目标已变化，未附加。"
                other_clients = foreign_sessions(target_process)
                if other_clients:
                    return False, (
                        f"TIA PID {target_pid} 已有 Openness 客户端 {other_clients}。"
                        "请先核实原会话任务已结束并释放连接，未重复附加。"
                    )
            try:
                self.manager.portal = target_process.Attach()
                self.manager._current_connect_pid = int(target_process.Id)
                self.manager._connection_mode = "attach"
                self.manager._owned_portal = False
            except Exception as attach_err:
                err_str = str(attach_err).lower()
                if "rejected" in err_str or "refused" in err_str or "whitelist" in err_str or "timeout" in err_str:
                    return False, "🚨 连接被博途拒绝！\n请注意：博途软件弹出了【Openness 授权请求】对话框，请务必点击【是 (Yes)】允许访问！"
                raise attach_err

            if self.manager.portal.Projects.Count == 0:
                self.manager.portal.Dispose()
                return False, f"❌ 连接失败：成功挂载了 V{target_version} 的外壳，但检测不到项目内容。\n可能原因：\n1. 项目确实为空。\n2. 包含 GSD 等报错弹窗导致底层拒绝访问。"

            self.manager.project = self.manager.portal.Projects[0]

            available_plcs = []
            for device in self.manager.project.Devices:
                for item in device.DeviceItems:
                    try:
                        container = item.GetService[SoftwareContainer]()
                        if container is not None and container.Software is not None:
                            software = container.Software
                            if "PlcSoftware" in str(type(software)):
                                available_plcs.append(software)
                    except Exception:
                        logger.debug("[TiaManager] 设备项软件容器读取失败，跳过该项。")

            if not available_plcs:
                return False, "当前博途项目中未找到任何支持的 PLC 节点 (可能项目为空或只有触摸屏)。"

            if target_plc_name:
                for software in available_plcs:
                    if software.Name == target_plc_name:
                        self.manager.plc_software = software
                        self.manager.plc_display_name = self.manager._resolve_plc_display_name(software)
                        self.manager.connected = True
                        self.manager.connected_version = str(target_version)
                        display = self.manager.plc_display_name or self.manager.plc_software.Name
                        return True, f"成功锁定指定 PLC: [{display}]"

                plc_names_str = ", ".join([p.Name for p in available_plcs])
                return False, f"未找到名为 '{target_plc_name}' 的 PLC。当前项目包含: [{plc_names_str}]"

            if len(available_plcs) == 1:
                self.manager.plc_software = available_plcs[0]
                self.manager.plc_display_name = self.manager._resolve_plc_display_name(self.manager.plc_software)
                self.manager.connected = True
                self.manager.connected_version = str(target_version)
                display = self.manager.plc_display_name or self.manager.plc_software.Name
                return True, f"成功锁定项目内唯一的 PLC: [{display}]"
            else:
                plc_names_str = ",".join([p.Name for p in available_plcs])
                self.manager.plc_display_name = ""
                self.manager.connected = False
                self.manager.connected_version = None
                return False, f"MULTIPLE_PLCS:{plc_names_str}"

        except Exception as e:
            return False, f"连接异常: {e}"

    def connect_hmi(self, target_hmi_name=None):
        try:
            if not self.manager.portal or not self.manager.project:
                return False, "前置条件不足：请先连接博途工程。"

            from Siemens.Engineering.HW.Features import SoftwareContainer

            available_hmis = []
            for device in self.manager.project.Devices:
                device_name = str(getattr(device, "Name", "") or "")
                for item in device.DeviceItems:
                    try:
                        container = item.GetService[SoftwareContainer]()
                        if container is not None and container.Software is not None:
                            software = container.Software
                            if "HmiTarget" in str(type(software)) or "HmiSoftware" in str(type(software)):
                                available_hmis.append(
                                    {
                                        "device_name": device_name,
                                        "software": software,
                                        "software_name": str(getattr(software, "Name", "") or ""),
                                    }
                                )
                    except Exception:
                        pass

            if not available_hmis:
                self.manager.hmi_connected = False
                self.manager.hmi_device_name = ""
                return False, "当前博途项目中未检测到任何 HMI 设备。"

            def _hmi_priority(entry) -> int:
                sw = entry["software"]
                t = str(type(sw))
                if "HmiTarget" in t:
                    return 0
                if "HmiSoftware" in t and "HmiUnified" not in t:
                    return 1
                if "Siemens.Engineering.HmiUnified.HmiSoftware" in t:
                    return 99
                return 9

            available_hmis = sorted(available_hmis, key=_hmi_priority)
            classic_hmis = [
                entry
                for entry in available_hmis
                if "HmiTarget" in str(type(entry["software"]))
                or (
                    "HmiSoftware" in str(type(entry["software"]))
                    and "HmiUnified" not in str(type(entry["software"]))
                )
            ]

            def _bind_hmi(entry):
                self.manager.hmi_software = entry["software"]
                self.manager.hmi_device_name = entry.get("device_name") or entry.get("software_name") or ""
                self.manager.hmi_connected = True
                self.manager._rtlog(
                    "HMI connected",
                    device=self.manager.hmi_device_name,
                    name=getattr(self.manager.hmi_software, "Name", None),
                    type=str(type(self.manager.hmi_software)),
                )

            def _matches_target(entry, target: str) -> bool:
                target = str(target or "").strip()
                if not target:
                    return False
                return target in {
                    entry.get("device_name", ""),
                    entry.get("software_name", ""),
                }

            if target_hmi_name:
                for entry in available_hmis:
                    if _matches_target(entry, target_hmi_name):
                        if "HmiUnified" in str(type(entry["software"])):
                            return (
                                False,
                                f"'{target_hmi_name}' 是 WinCC Unified 屏，MCP 已仅支持精简屏/精智屏 (HmiTarget)。",
                            )
                        _bind_hmi(entry)
                        label = self.manager.hmi_device_name or self.manager.hmi_software.Name
                        return True, f"成功锁定 HMI: [{label}] (Classic / 同源验证通过)"

                labels = ", ".join(
                    sorted(
                        {
                            name
                            for entry in available_hmis
                            for name in (entry.get("device_name", ""), entry.get("software_name", ""))
                            if name
                        }
                    )
                )
                return False, f"未找到名为 '{target_hmi_name}' 的 HMI。当前包含: [{labels}]"

            if not classic_hmis:
                return (
                    False,
                    "未找到精简屏/精智屏 (HmiTarget)。WinCC Unified 已从 MCP HMI 自动工作流移除。",
                )

            if len(classic_hmis) == 1:
                _bind_hmi(classic_hmis[0])
                label = self.manager.hmi_device_name or self.manager.hmi_software.Name
                return True, f"成功锁定 Classic HMI: [{label}]"

            labels = ",".join(
                sorted(
                    {
                        name
                        for entry in classic_hmis
                        for name in (entry.get("device_name", ""), entry.get("software_name", ""))
                        if name
                    }
                )
            )
            self.manager.hmi_connected = False
            self.manager.hmi_device_name = ""
            return False, f"MULTIPLE_HMIS:{labels}"

        except Exception as e:
            self.manager._rtlog("HMI connect exception", error=str(e), trace="")
            return False, f"HMI 连接异常: {e}"
