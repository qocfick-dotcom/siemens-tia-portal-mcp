from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)


class TiaProjectLifecycleService:
    """Clone, open, close, archive, and retrieve TIA Portal projects via Openness or filesystem."""

    AP_FILE_PATTERN = re.compile(r"^\.ap\d+$", re.IGNORECASE)
    # Official compressed archives: .zap20, .zap15_1, .zap17, ...
    ZAP_FILE_PATTERN = re.compile(r"^\.zap[\w.]+$", re.IGNORECASE)
    ARCHIVATION_MODES = {
        "none": "None",
        "discardrestorabledata": "DiscardRestorableData",
        "compressed": "Compressed",
        "discardrestorabledataandcompressed": "DiscardRestorableDataAndCompressed",
    }

    def __init__(self, manager: Any) -> None:
        self.manager = manager

    # ------------------------------------------------------------------
    # Path / version helpers
    # ------------------------------------------------------------------
    def _resolve_ap_project(self, source_path: str) -> Tuple[Path, Path, str]:
        raw = Path(str(source_path or "").strip())
        if not raw.is_absolute():
            raw = raw.resolve()

        if raw.is_file():
            if not self.AP_FILE_PATTERN.match(raw.suffix):
                raise ValueError(f"Not a TIA project file (.apXX): {raw}")
            return raw.parent, raw, raw.name

        if raw.is_dir():
            ap_files = sorted(
                [p for p in raw.iterdir() if p.is_file() and self.AP_FILE_PATTERN.match(p.suffix)],
                key=lambda p: p.name.lower(),
            )
            if not ap_files:
                raise ValueError(f"No .apXX project file found in directory: {raw}")
            ap_file = ap_files[0]
            return raw, ap_file, ap_file.name

        raise ValueError(f"Source path does not exist: {source_path}")

    def detect_tia_version(self, project_file: Path) -> str:
        match = re.match(r"\.ap(\d+)$", project_file.suffix, re.IGNORECASE)
        if not match:
            raise ValueError(f"Cannot detect TIA version from suffix: {project_file.suffix}")
        major = int(match.group(1))
        return str(major)

    def _rename_project_artifacts(self, project_dir: Path, old_stem: str, new_stem: str) -> Dict[str, str]:
        renamed: Dict[str, str] = {}
        if old_stem == new_stem:
            return renamed

        for path in list(project_dir.iterdir()):
            if not path.is_file():
                continue
            if path.stem == old_stem and self.AP_FILE_PATTERN.match(path.suffix):
                target = path.with_name(f"{new_stem}{path.suffix}")
                path.rename(target)
                renamed[str(path.name)] = target.name
            elif path.name == f"{old_stem}.info":
                target = project_dir / f"{new_stem}.info"
                path.rename(target)
                renamed[path.name] = target.name
        return renamed

    # ------------------------------------------------------------------
    # Clone (filesystem)
    # ------------------------------------------------------------------
    def clone_project(
        self,
        source_path: str,
        target_dir: str,
        new_project_name: Optional[str] = None,
        overwrite: bool = False,
    ) -> Dict[str, Any]:
        source_dir, source_ap, source_ap_name = self._resolve_ap_project(source_path)
        old_stem = source_ap.stem
        new_name = str(new_project_name or old_stem).strip() or old_stem

        target_parent = Path(str(target_dir or "").strip()).resolve()
        target_parent.mkdir(parents=True, exist_ok=True)
        target_root = target_parent / new_name

        if target_root.exists():
            if not overwrite:
                raise ValueError(f"Target already exists: {target_root}. Pass overwrite=true to replace.")
            shutil.rmtree(target_root)

        shutil.copytree(source_dir, target_root)
        renamed = self._rename_project_artifacts(target_root, old_stem, new_name)

        ap_files = sorted(
            [p for p in target_root.iterdir() if p.is_file() and self.AP_FILE_PATTERN.match(p.suffix)],
            key=lambda p: p.name.lower(),
        )
        if not ap_files:
            raise RuntimeError(f"Clone completed but no .apXX file found under {target_root}")

        project_file = ap_files[0]
        return {
            "status": "cloned",
            "source_dir": str(source_dir),
            "target_dir": str(target_root),
            "project_file": str(project_file),
            "project_name": new_name,
            "tia_version": self.detect_tia_version(project_file),
            "renamed_files": renamed,
        }

    # ------------------------------------------------------------------
    # Open / close (Openness)
    # ------------------------------------------------------------------
    def _bind_plc_software(self, target_plc_name: Optional[str] = None) -> Tuple[bool, str]:
        from Siemens.Engineering.HW.Features import SoftwareContainer

        if self.manager.project is None:
            return False, "No TIA project is open"

        available_plcs: List[Any] = []
        for device in self.manager.project.Devices:
            for item in device.DeviceItems:
                try:
                    container = item.GetService[SoftwareContainer]()
                    if container is not None and container.Software is not None:
                        software = container.Software
                        if "PlcSoftware" in str(type(software)):
                            available_plcs.append(software)
                except Exception:
                    logger.debug("[Lifecycle] Skip device item without PlcSoftware", exc_info=True)

        if not available_plcs:
            return False, "Opened project contains no supported PLC node"

        if target_plc_name:
            for software in available_plcs:
                if software.Name == target_plc_name:
                    self.manager.plc_software = software
                    self.manager.plc_display_name = self.manager._resolve_plc_display_name(software)
                    self.manager.connected = True
                    return True, f"Locked PLC [{self.manager.plc_display_name or software.Name}]"

            names = ", ".join(p.Name for p in available_plcs)
            return False, f"PLC '{target_plc_name}' not found. Available: [{names}]"

        if len(available_plcs) == 1:
            self.manager.plc_software = available_plcs[0]
            self.manager.plc_display_name = self.manager._resolve_plc_display_name(available_plcs[0])
            self.manager.connected = True
            return True, f"Locked sole PLC [{self.manager.plc_display_name or available_plcs[0].Name}]"

        names = ",".join(p.Name for p in available_plcs)
        self.manager.plc_display_name = ""
        self.manager.connected = False
        return False, f"MULTIPLE_PLCS:{names}"

    def _ensure_dll(self, tia_version: str) -> Tuple[bool, str]:
        ok, msg = self.manager._auto_find_and_load_dll(tia_version)
        return ok, msg

    def _dispose_portal(self) -> None:
        portal = getattr(self.manager, "portal", None)
        if portal is not None:
            try:
                portal.Dispose()
            except Exception:
                logger.debug("[Lifecycle] portal.Dispose failed", exc_info=True)
        self.manager.portal = None
        self.manager.project = None
        self.manager.plc_software = None
        self.manager.plc_display_name = ""
        self.manager.connected = False
        self.manager.connected_version = None
        self.manager.hmi_connected = False
        self.manager.hmi_software = None
        self.manager.hmi_device_name = ""
        self.manager._current_connect_pid = None
        self.manager._connection_mode = None
        self.manager._owned_portal = False

    @staticmethod
    def _launch_desktop_project(project_file: Path) -> None:
        """Use the installed Portal file association in the Windows desktop session."""
        import ctypes

        command = ctypes.create_unicode_buffer(32768)
        size = ctypes.c_ulong(len(command))
        # ASSOCSTR_EXECUTABLE. Do not dispatch an engineering file to an unrelated app.
        result = ctypes.windll.shlwapi.AssocQueryStringW(
            0, 2, project_file.suffix, None, command, ctypes.byref(size)
        )
        program = Path(command.value)
        if (result or not program.is_file() or program.name.lower() != "siemens.automation.portal.exe"
                or program.parent.parent.name.lower() != "portal v20"):
            raise RuntimeError("Windows 未将 .ap20 关联到博途 V20，未启动工程。")
        subprocess.Popen(
            [str(Path(os.environ["SystemRoot"]) / "explorer.exe"), str(project_file)],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )

    def _open_desktop_project(self, tia, project_file: Path, target_plc_name):
        # V20's S7DOS modules can fail to load in a Portal process started by
        # the broker. Launch once through Explorer, then use the normal attach.
        from src.mcp_handover import matches_project

        def matching():
            return [int(p.Id) for p in tia.TiaPortal.GetProcesses()
                    if matches_project(p.ProjectPath, project_file)]

        ids = matching()
        if not ids:
            self._launch_desktop_project(project_file)
            deadline = time.monotonic() + 95
            while not ids and time.monotonic() < deadline:
                time.sleep(0.5)
                ids = matching()
        if len(ids) != 1:
            raise RuntimeError("无法唯一核实博途已打开的工程。请查看原窗口，未再次启动。")
        bound, message = self.manager.connect(target_pid=ids[0], target_plc_name=target_plc_name)
        if self.manager.project is None:
            raise RuntimeError(message)
        if (self.manager._current_connect_pid != ids[0]
                or Path(str(self.manager.project.Path)) != project_file):
            self._dispose_portal()
            raise RuntimeError("附加后的工程路径或进程已变化，已解除附加。")
        return bound, message

    def open_project(
        self,
        project_path: str,
        mode: str = "open_with_upgrade",
        with_ui: bool = True,
        tia_version: Optional[str] = None,
        target_plc_name: Optional[str] = None,
        force: bool = False,
    ) -> Dict[str, Any]:
        project_file = Path(str(project_path or "").strip()).resolve()
        if not project_file.is_file() or not self.AP_FILE_PATTERN.match(project_file.suffix):
            raise ValueError(f"project_path must be an absolute .apXX file: {project_path}")

        version = str(tia_version or self.detect_tia_version(project_file)).strip()
        ok, msg = self._ensure_dll(version)
        if not ok:
            raise RuntimeError(msg)

        current_mode = getattr(self.manager, "_connection_mode", None)
        if self.manager.connected and current_mode == "attach" and not force:
            raise RuntimeError(
                "Already attached to a running TIA UI session. "
                "Close it or pass force=true to dispose and open the file programmatically."
            )

        if (with_ui and getattr(self.manager, "shared_broker", False)
                and self.manager.portal is None and project_file.suffix.lower() == ".ap20"
                and version in {"20", "20.0"}):
            import Siemens.Engineering as tia

            bound, message = self._open_desktop_project(tia, project_file, target_plc_name)
            return self._open_result(project_file, version, bound, message)

        if self.manager.portal is not None:
            try:
                if self.manager.project is not None:
                    self.manager.project.Close()
            except Exception:
                logger.debug("[Lifecycle] project.Close before reopen failed", exc_info=True)
            if getattr(self.manager, "_owned_portal", False) or force:
                self._dispose_portal()

        import Siemens.Engineering as tia
        from System.IO import FileInfo

        if self.manager.portal is None:
            portal_mode = tia.TiaPortalMode.WithUserInterface if with_ui else tia.TiaPortalMode.WithoutUserInterface
            self.manager.portal = tia.TiaPortal(portal_mode)
            self.manager._owned_portal = True
            self.manager._connection_mode = "open_file"
            self.manager._current_connect_pid = None
        else:
            self.manager._connection_mode = "open_file"

        projects = self.manager.portal.Projects
        file_info = FileInfo(str(project_file))
        open_mode = str(mode or "open_with_upgrade").strip().lower()

        try:
            if open_mode in {"open", "open_direct"}:
                self.manager.project = projects.Open(file_info)
            else:
                self.manager.project = projects.OpenWithUpgrade(file_info)
        except Exception as exc:
            err = str(exc).lower()
            if "rejected" in err or "refused" in err or "whitelist" in err:
                raise RuntimeError(
                    "Openness request rejected by TIA Portal. "
                    "Approve the firewall dialog in TIA if shown."
                ) from exc
            raise

        self.manager.connected_version = version
        plc_ok, plc_msg = self._bind_plc_software(target_plc_name=target_plc_name)
        if plc_ok:
            self.manager.sync_connection(online=True)
        return self._open_result(project_file, version, plc_ok, plc_msg)

    def _open_result(self, project_file, version, plc_ok, plc_msg):
        return {
            "status": "opened",
            "project_path": str(project_file),
            "project_name": str(getattr(self.manager.project, "Name", "") or project_file.stem),
            "tia_version": version,
            "connection_mode": self.manager._connection_mode,
            "owned_portal": bool(getattr(self.manager, "_owned_portal", False)),
            "plc_bound": plc_ok,
            "plc_message": plc_msg,
        }

    def close_project(self, save: bool = True) -> Dict[str, Any]:
        if self.manager.project is None:
            return {"status": "noop", "message": "No project open"}

        project_name = str(getattr(self.manager.project, "Name", "") or "")
        try:
            if save:
                self.manager.project.Save()
            self.manager.project.Close()
        except Exception:
            # Preserve the owned portal and binding until the failed save/close is reconciled.
            logger.exception("[Lifecycle] Save/close failed. Keeping the engineering session.")
            raise
        else:
            owned = bool(getattr(self.manager, "_owned_portal", False))
            if owned:
                self._dispose_portal()
            else:
                self.manager.project = None
                self.manager.plc_software = None
                self.manager.plc_display_name = ""
                self.manager.connected = False
                self.manager.hmi_connected = False
                self.manager.hmi_software = None
                self.manager.hmi_device_name = ""
                self.manager.sync_connection(online=False)

        return {
            "status": "closed",
            "project_name": project_name,
            "saved": bool(save),
            "portal_disposed": owned,
        }

    # ------------------------------------------------------------------
    # Archive / Retrieve (Openness ProjectComposition / Project)
    # Ref: docs.tia.siemens.cloud — Archiving and Retrieving a project
    # ------------------------------------------------------------------
    def _resolve_archivation_mode(self, mode: str):
        import Siemens.Engineering as tia

        key = re.sub(r"[^a-z0-9]", "", str(mode or "Compressed").strip().lower())
        enum_name = self.ARCHIVATION_MODES.get(key)
        if not enum_name:
            raise ValueError(
                "archivation_mode must be one of: None, DiscardRestorableData, "
                "Compressed, DiscardRestorableDataAndCompressed"
            )
        return getattr(tia.ProjectArchivationMode, enum_name)

    def _default_zap_name(self, project_name: str, tia_version: Optional[str] = None) -> str:
        version = str(tia_version or getattr(self.manager, "connected_version", None) or "20").strip()
        major = version.split(".")[0] if version else "20"
        stem = re.sub(r"[\\/:*?\"<>|]+", "_", str(project_name or "Project").strip()) or "Project"
        return f"{stem}.zap{major}"

    def _find_archive_file(self, target_dir: Path, target_name: str, before: set) -> Path:
        expected = target_dir / target_name
        if expected.is_file():
            return expected

        # Extension may be adjusted by TIA; pick newest matching zap in the folder.
        candidates = [
            p for p in target_dir.iterdir()
            if p.is_file() and (p.name not in before) and (
                p.name == target_name
                or p.stem == Path(target_name).stem
                or self.ZAP_FILE_PATTERN.match(p.suffix)
            )
        ]
        if not candidates:
            # Fallback: any file with same stem created/updated
            stem = Path(target_name).stem
            candidates = [
                p for p in target_dir.iterdir()
                if p.is_file() and p.stem == stem and str(p) not in before
            ]
        if not candidates:
            raise RuntimeError(
                f"Archive completed but archive file not found under {target_dir} "
                f"(expected name: {target_name})"
            )
        candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        return candidates[0]

    def _find_retrieved_ap(self, target_dir: Path) -> Path:
        if not target_dir.is_dir():
            raise RuntimeError(f"Retrieve target directory missing: {target_dir}")
        top = sorted(
            [p for p in target_dir.iterdir() if p.is_file() and self.AP_FILE_PATTERN.match(p.suffix)],
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        if top:
            return top[0]
        nested = sorted(
            [p for p in target_dir.rglob("*") if p.is_file() and self.AP_FILE_PATTERN.match(p.suffix)],
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        if not nested:
            raise RuntimeError(f"Retrieve completed but no .apXX found under {target_dir}")
        return nested[0]

    def archive_project(
        self,
        target_directory: str,
        target_name: Optional[str] = None,
        archivation_mode: str = "Compressed",
        save_before: bool = True,
    ) -> Dict[str, Any]:
        """Archive the currently open project (Project.Archive). Requires saved project for Compressed."""
        from System.IO import DirectoryInfo

        if self.manager.project is None:
            raise RuntimeError("No TIA project is open. Connect or open a project first.")

        project = self.manager.project
        project_name = str(getattr(project, "Name", "") or "Project")
        target_dir = Path(str(target_directory or "").strip()).resolve()
        target_dir.mkdir(parents=True, exist_ok=True)

        version = str(getattr(self.manager, "connected_version", None) or "").strip() or None
        name = str(target_name or "").strip() or self._default_zap_name(project_name, version)
        # Ensure retrieve-compatible extension when compressing
        mode_enum = self._resolve_archivation_mode(archivation_mode)
        mode_name = str(mode_enum)
        if "Compressed" in mode_name and not self.ZAP_FILE_PATTERN.match(Path(name).suffix):
            name = self._default_zap_name(Path(name).stem or project_name, version)

        if save_before:
            try:
                project.Save()
            except Exception as exc:
                raise RuntimeError(
                    f"Save before archive failed (Openness requires a saved project): {exc}"
                ) from exc

        before = {p.name for p in target_dir.iterdir() if p.is_file()}
        project.Archive(DirectoryInfo(str(target_dir)), name, mode_enum)
        archive_file = self._find_archive_file(target_dir, name, before)

        return {
            "status": "archived",
            "project_name": project_name,
            "target_directory": str(target_dir),
            "target_name": name,
            "archive_path": str(archive_file),
            "archive_size_bytes": archive_file.stat().st_size if archive_file.is_file() else 0,
            "archivation_mode": mode_name.split(".")[-1] if "." in mode_name else mode_name,
            "saved_before": bool(save_before),
            "note": (
                "Only Compressed / DiscardRestorableDataAndCompressed archives "
                "can be retrieved via Projects.Retrieve*."
            ),
        }

    def retrieve_project(
        self,
        archive_path: str,
        target_directory: str,
        mode: str = "retrieve_with_upgrade",
        with_ui: bool = False,
        tia_version: Optional[str] = None,
        target_plc_name: Optional[str] = None,
        isolate: bool = True,
        close_current: bool = False,
        force: bool = False,
    ) -> Dict[str, Any]:
        """
        Retrieve a compressed .zap* archive via Projects.Retrieve / RetrieveWithUpgrade.

        isolate=True (default): use a temporary portal so an already-open UI project is not closed.
        isolate=False: retrieve into the managed portal (optionally closing the current project).
        """
        import Siemens.Engineering as tia
        from System.IO import DirectoryInfo, FileInfo

        archive_file = Path(str(archive_path or "").strip()).resolve()
        if not archive_file.is_file():
            raise ValueError(f"archive_path does not exist: {archive_path}")
        if not self.ZAP_FILE_PATTERN.match(archive_file.suffix):
            # Openness can retrieve custom extensions created by Archive API; warn but allow.
            logger.warning("Archive suffix %s is not a standard .zap*; Retrieve may still work", archive_file.suffix)

        target_dir = Path(str(target_directory or "").strip()).resolve()
        target_dir.mkdir(parents=True, exist_ok=True)

        version = str(
            tia_version
            or getattr(self.manager, "connected_version", None)
            or "20"
        ).strip()
        ok, msg = self._ensure_dll(version)
        if not ok:
            raise RuntimeError(msg)

        retrieve_mode = str(mode or "retrieve_with_upgrade").strip().lower()
        use_upgrade = retrieve_mode in {
            "retrieve_with_upgrade",
            "upgrade",
            "with_upgrade",
            "open_with_upgrade",
        }

        def _do_retrieve(projects) -> Any:
            src = FileInfo(str(archive_file))
            dst = DirectoryInfo(str(target_dir))
            if use_upgrade:
                return projects.RetrieveWithUpgrade(src, dst)
            return projects.Retrieve(src, dst)

        if isolate:
            portal = tia.TiaPortal(
                tia.TiaPortalMode.WithUserInterface if with_ui else tia.TiaPortalMode.WithoutUserInterface
            )
            project_name = archive_file.stem
            try:
                retrieved = _do_retrieve(portal.Projects)
                project_name = str(getattr(retrieved, "Name", "") or archive_file.stem)
                try:
                    retrieved.Close()
                except Exception:
                    logger.debug("[Lifecycle] close retrieved project in isolate mode failed", exc_info=True)
            except Exception as exc:
                err = str(exc).lower()
                if "rejected" in err or "refused" in err or "whitelist" in err:
                    raise RuntimeError(
                        "Openness request rejected by TIA Portal. "
                        "Approve the firewall dialog in TIA if shown."
                    ) from exc
                raise
            finally:
                try:
                    portal.Dispose()
                except Exception:
                    logger.debug("[Lifecycle] dispose isolate retrieve portal failed", exc_info=True)

            project_file = self._find_retrieved_ap(target_dir)
            return {
                "status": "retrieved",
                "isolate": True,
                "mode": "retrieve_with_upgrade" if use_upgrade else "retrieve",
                "archive_path": str(archive_file),
                "target_directory": str(target_dir),
                "project_file": str(project_file),
                "project_name": project_name or project_file.stem,
                "tia_version": version,
                "bound_to_session": False,
                "note": "Isolated retrieve: original attached/open project was left untouched.",
            }

        # Non-isolate: bind into managed portal session
        current_mode = getattr(self.manager, "_connection_mode", None)
        if self.manager.connected and current_mode == "attach" and not force and not close_current:
            raise RuntimeError(
                "Attached to a running TIA UI session. "
                "Pass isolate=true (default), or close_current=true / force=true to retrieve into this session."
            )

        if self.manager.project is not None and (close_current or force):
            try:
                self.manager.project.Close()
            except Exception:
                logger.debug("[Lifecycle] close before retrieve failed", exc_info=True)
            self.manager.project = None
            self.manager.plc_software = None
            self.manager.connected = False

        if self.manager.portal is None:
            portal_mode = tia.TiaPortalMode.WithUserInterface if with_ui else tia.TiaPortalMode.WithoutUserInterface
            self.manager.portal = tia.TiaPortal(portal_mode)
            self.manager._owned_portal = True
            self.manager._connection_mode = "open_file"
            self.manager._current_connect_pid = None

        try:
            self.manager.project = _do_retrieve(self.manager.portal.Projects)
        except Exception as exc:
            err = str(exc).lower()
            if "rejected" in err or "refused" in err or "whitelist" in err:
                raise RuntimeError(
                    "Openness request rejected by TIA Portal. "
                    "Approve the firewall dialog in TIA if shown."
                ) from exc
            raise

        self.manager.connected_version = version
        plc_ok, plc_msg = self._bind_plc_software(target_plc_name=target_plc_name)
        if plc_ok:
            self.manager.sync_connection(online=True)

        project_file = self._find_retrieved_ap(target_dir)
        return {
            "status": "retrieved",
            "isolate": False,
            "mode": "retrieve_with_upgrade" if use_upgrade else "retrieve",
            "archive_path": str(archive_file),
            "target_directory": str(target_dir),
            "project_file": str(project_file),
            "project_name": str(getattr(self.manager.project, "Name", "") or project_file.stem),
            "tia_version": version,
            "bound_to_session": True,
            "plc_bound": plc_ok,
            "plc_message": plc_msg,
            "connection_mode": self.manager._connection_mode,
        }
