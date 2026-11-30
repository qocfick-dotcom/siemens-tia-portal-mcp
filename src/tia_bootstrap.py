from __future__ import annotations

import logging
import os
import re
import sys
from typing import Iterable, List, Tuple

logger = logging.getLogger(__name__)


class TiaBootstrap:
    _global_dll_loaded_version = None

    def __init__(self, fallback_dll_path: str = None) -> None:
        self.fallback_dll_path = fallback_dll_path

    @staticmethod
    def normalize_version(target_version: str) -> str:
        """Map 20.0 -> 20 so paths match Portal V20/PublicAPI/V20."""
        v = str(target_version or "").strip()
        if re.fullmatch(r"\d+\.0", v):
            return v.split(".", 1)[0]
        return v

    @staticmethod
    def version_candidates(target_version: str) -> List[str]:
        v = str(target_version or "").strip()
        out: List[str] = []
        for cand in (v, TiaBootstrap.normalize_version(v)):
            if cand and cand not in out:
                out.append(cand)
        if v.isdigit() and f"{v}.0" not in out:
            out.append(f"{v}.0")
        return out

    @staticmethod
    def portal_folder_names(version: str) -> List[str]:
        names: List[str] = []
        for cand in TiaBootstrap.version_candidates(version):
            dotted = cand.replace(".", "_")
            for folder in (f"Portal V{dotted}", f"Portal V{cand}"):
                if folder not in names:
                    names.append(folder)
        return names

    def _iter_dll_candidates(self, target_version: str) -> Iterable[str]:
        drives = ["C:\\", "D:\\", "E:\\", "F:\\"]
        base_paths = ["Program Files\\Siemens\\Automation", "Program Files (x86)\\Siemens\\Automation"]
        for ver in self.version_candidates(target_version):
            for portal_folder in self.portal_folder_names(ver):
                for drive in drives:
                    for base in base_paths:
                        path = os.path.join(
                            drive,
                            base,
                            portal_folder,
                            "PublicAPI",
                            f"V{ver}",
                            "Siemens.Engineering.dll",
                        )
                        if os.path.exists(path):
                            yield path

    def auto_find_and_load_dll(self, target_version: str) -> Tuple[bool, str]:
        target_version = self.normalize_version(target_version)
        if TiaBootstrap._global_dll_loaded_version == target_version:
            return True, "API 已加载"

        if TiaBootstrap._global_dll_loaded_version is not None and TiaBootstrap._global_dll_loaded_version != target_version:
            err_msg = (
                f"⚠️ 底层 API 版本冲突！\n"
                f"助手后台当前已经死死锁定了博途 [V{TiaBootstrap._global_dll_loaded_version}] 的接口，无法直接去连接 [V{target_version}] 的项目。\n"
                f"👉 解决办法：请彻底关闭当前的 TIA-Copilot 助手软件，重新启动助手后，再连接 V{target_version}！"
            )
            logger.error(err_msg)
            return False, err_msg

        import clr
        import System
        import System.Reflection

        target_dll_path = None
        for candidate in self._iter_dll_candidates(target_version):
            target_dll_path = candidate
            break

        if not target_dll_path and self.fallback_dll_path and os.path.exists(self.fallback_dll_path):
            if any(f"V{ver}" in self.fallback_dll_path for ver in self.version_candidates(target_version)):
                target_dll_path = self.fallback_dll_path

        if not target_dll_path:
            logger.error(f"[TiaBootstrap] 未在电脑上扫描到博途 V{target_version} 的 Openness 接口文件！")
            return False, f"未找到博途 V{target_version} 的 Openness API 依赖库。"

        try:
            logger.info(f"[TiaBootstrap] 开始挂载 V{target_version} 核心依赖...")
            dll_dir = os.path.dirname(target_dll_path)
            portal_dir = os.path.dirname(os.path.dirname(dll_dir))
            bin_dir = os.path.join(portal_dir, "Bin")

            if bin_dir not in os.environ.get("PATH", ""):
                os.environ["PATH"] = bin_dir + os.pathsep + os.environ.get("PATH", "")

            if dll_dir not in sys.path:
                sys.path.append(dll_dir)
            if bin_dir not in sys.path:
                sys.path.append(bin_dir)

            contract_name = "Siemens.Engineering.Contract.dll"
            contract_loaded = False
            possible_contract_paths = [os.path.join(bin_dir, contract_name), os.path.join(dll_dir, contract_name)]
            for cp in possible_contract_paths:
                if os.path.exists(cp):
                    try:
                        System.Reflection.Assembly.LoadFrom(cp)
                        contract_loaded = True
                        break
                    except Exception:
                        logger.debug("[TiaBootstrap] Contract DLL 加载失败，继续尝试其他路径。")

            if not contract_loaded:
                for root, dirs, files in os.walk(portal_dir):
                    if contract_name in files:
                        try:
                            System.Reflection.Assembly.LoadFrom(os.path.join(root, contract_name))
                        except Exception:
                            logger.debug("[TiaBootstrap] Contract DLL 递归加载失败，继续扫描。")
                        break

            System.Reflection.Assembly.LoadFrom(target_dll_path)
            clr.AddReference("Siemens.Engineering")

            TiaBootstrap._global_dll_loaded_version = target_version
            return True, "API 挂载成功"
        except Exception as e:
            logger.error(f"[TiaBootstrap] 动态加载 V{target_version} DLL 失败: {e}")
            return False, f"动态加载 V{target_version} API 发生崩溃: {str(e)}"
