from __future__ import annotations

import hashlib
from src.device_guard import Blocked, Operation, Unverified, digest
import ipaddress
import json
import os
import secrets
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Optional


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class HmiTransferService:
    """Fail-closed MCP scaffold for a separately validated Siemens V18 helper."""

    REQUIRED_DLLS = (
        "Siemens.Simatic.Hmi.Transfer.DownloadService.dll",
        "Siemens.Simatic.Hmi.Transfer.CETransfer.dll",
        "Siemens.Simatic.Hmi.Transfer.Prosave.dll",
        "Siemens.Simatic.Hmi.Transfer.TransferProxies.dll",
    )
    CONFIRMATION = "TRANSFER_TO_KTP900"

    def __init__(
        self,
        context_provider: Callable[[], Dict[str, Any]],
        compile_provider: Callable[..., Dict[str, Any]],
        data_dir: Optional[str] = None,
    ) -> None:
        root = Path(
            data_dir
            or (Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "SuperPLC")
        )
        self.data_dir = root / "hmi_transfer"
        self.jobs_dir = self.data_dir / "jobs"
        self.jobs_dir.mkdir(parents=True, exist_ok=True)
        self.context_provider = context_provider
        self.compile_provider = compile_provider
        self._tokens: Dict[str, Dict[str, Any]] = {}
        self._jobs: Dict[str, Dict[str, Any]] = {}
        self._lock = threading.RLock()
        self._generation = secrets.token_hex(16)

    @staticmethod
    def _v18_bin() -> Path:
        return Path(
            os.environ.get("SUPERPLC_TIA_V18_BIN")
            or r"C:\Program Files\Siemens\Automation\Portal V18\Bin"
        )

    @staticmethod
    def _helper_path() -> Optional[Path]:
        value = str(os.environ.get("SUPERPLC_HMI_TRANSFER_HELPER") or "").strip()
        return Path(value).resolve() if value else None

    @staticmethod
    def _sha256(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    def capabilities(self) -> Dict[str, Any]:
        context = dict(self.context_provider() or {})
        bin_dir = self._v18_bin()
        dlls = []
        for name in self.REQUIRED_DLLS:
            path = bin_dir / name
            dlls.append(
                {
                    "name": name,
                    "path": str(path),
                    "present": path.is_file(),
                    "size": path.stat().st_size if path.is_file() else None,
                }
            )
        helper = self._helper_path()
        helper_ready = bool(helper and helper.is_file())
        tia_version = str(context.get("tia_version") or "")
        identity = " ".join(
            str(context.get(key) or "")
            for key in ("device_name", "software_name", "type_identifier")
        )
        is_ktp900 = "KTP900" in identity.upper()
        is_classic = str(context.get("hmi_kind") or "").lower() == "classic"
        is_v18 = tia_version.upper().lstrip("V").startswith("18")
        is_connected = bool(
            context.get("hmi_connected", context.get("connected", False))
        )
        component_ready = all(item["present"] for item in dlls)
        return {
            "profile": "tia_v18_ktp900_classic_test",
            "context": context,
            "tia_v18": is_v18,
            "hmi_connected": is_connected,
            "classic_hmi": is_classic,
            "ktp900": is_ktp900,
            "transfer_components_ready": component_ready,
            "components": dlls,
            "helper": {
                "configured": helper is not None,
                "present": helper_ready,
                "path": str(helper) if helper else None,
                "sha256": self._sha256(helper) if helper_ready else None,
                "environment_variable": "SUPERPLC_HMI_TRANSFER_HELPER",
            },
            "apply_ready": bool(
                is_connected
                and is_v18
                and is_classic
                and is_ktp900
                and component_ready
                and helper_ready
            ),
            "supported": {
                "families": ["Basic", "Comfort"],
                "model_contains": "KTP900",
                "transport": ["ethernet"],
                "software_only": True,
                "os_update": False,
                "factory_reset": False,
                "unified": False,
            },
            "note": (
                "The MCP orchestration is ready. Actual transfer remains fail-closed until "
                "a separately validated V18 helper is configured."
            ),
        }

    def preview(
        self,
        *,
        target_ip: str,
        compile_before: bool = True,
        start_runtime_after: bool = True,
        preserve_user_data: bool = True,
        token_ttl_seconds: int = 300,
    ) -> Dict[str, Any]:
        target_ip = str(target_ip or "").strip()
        if not target_ip:
            raise ValueError("target_ip is required.")
        try:
            parsed_ip = ipaddress.ip_address(target_ip)
        except ValueError as exc:
            raise ValueError("target_ip must be a valid IPv4 address.") from exc
        if parsed_ip.version != 4:
            raise ValueError("target_ip must be an IPv4 address.")
        target_ip = str(parsed_ip)
        caps = self.capabilities()
        blockers = []
        for key, label in (
            ("hmi_connected", "no HMI is connected"),
            ("tia_v18", "TIA session is not V18"),
            ("classic_hmi", "connected HMI is not Classic"),
            ("ktp900", "connected HMI is not identified as KTP900"),
            ("transfer_components_ready", "V18 HMI Transfer components are incomplete"),
        ):
            if not caps[key]:
                blockers.append(label)

        compile_result = None
        if compile_before and not blockers:
            compile_result = self.compile_provider(max_messages=200)
            if not bool(compile_result.get("success")):
                blockers.append("HMI compile did not finish with zero errors")

        plan = {
            "profile": "tia_v18_ktp900_classic_test",
            "created_at": _iso_now(),
            "target_ip": target_ip,
            "transport": "ethernet",
            "software_only": True,
            "start_runtime_after": bool(start_runtime_after),
            "preserve_user_data": bool(preserve_user_data),
            "os_update": False,
            "factory_reset": False,
            "context": caps["context"],
            "helper_sha256": caps["helper"]["sha256"],
        }
        token = secrets.token_urlsafe(32)
        expires = time.time() + max(30, min(int(token_ttl_seconds), 900))
        self._tokens[token] = {
            "plan": plan,
            "expires": expires,
            "blockers": list(blockers),
        }
        return {
            "preview": True,
            "plan": plan,
            "compile_result": compile_result,
            "blockers": blockers,
            "can_apply": not blockers and caps["apply_ready"],
            "helper_ready": caps["helper"]["present"],
            "transfer_token": token,
            "expires_at": datetime.fromtimestamp(expires, timezone.utc).isoformat(),
            "confirmation_required": self.CONFIRMATION,
        }

    def apply(
        self, *, transfer_token: str, confirmation: str
    ) -> Dict[str, Any]:
        if confirmation != self.CONFIRMATION:
            raise RuntimeError(
                f"Set confirmation='{self.CONFIRMATION}' to start transfer."
            )
        with self._lock:
            return self._apply_locked(transfer_token)

    def _apply_locked(self, transfer_token):
        pending = self._tokens.get(str(transfer_token or ""))
        if pending is None:
            raise RuntimeError("Unknown or already used HMI transfer token.")
        if time.time() > pending["expires"]:
            raise RuntimeError("HMI transfer token has expired.")
        if pending["blockers"]:
            raise RuntimeError(
                "HMI transfer preview has blockers: " + "; ".join(pending["blockers"])
            )

        caps = self.capabilities()
        if not caps["apply_ready"]:
            raise RuntimeError(
                "HMI transfer helper is not ready. Configure a validated helper in "
                "SUPERPLC_HMI_TRANSFER_HELPER and run preview again."
            )
        if pending["plan"].get("helper_sha256") != caps["helper"]["sha256"]:
            raise RuntimeError("HMI transfer helper changed after preview.")
        current = caps["context"]
        preview_context = pending["plan"]["context"]
        for key in ("device_name", "software_name", "type_identifier", "tia_version",
                    "project_name", "project_path", "binding"):
            if str(current.get(key) or "") != str(preview_context.get(key) or ""):
                raise RuntimeError(f"HMI transfer context changed after preview: {key}")

        plan = pending["plan"]
        target = dict(ip=plan["target_ip"], generation=self._generation,
                      panel=current.get("device_name"), project=current.get("project_name"),
                      binding=current.get("binding"))
        params = dict(software_only=plan["software_only"], start_runtime_after=plan["start_runtime_after"],
                      preserve_user_data=plan["preserve_user_data"], helper_sha256=plan["helper_sha256"],
                      plan_sha256=digest(plan), token_hash=digest(transfer_token), expires_at=pending["expires"])
        with Operation("superplc_hmi_transfer_apply", "transfer", target, params) as op:
            self._tokens.pop(transfer_token)
            if time.time() >= pending["expires"]:
                op.mark("changed", dispatched=False)
                raise Blocked("HMI transfer token expired.")
            try:
                result = self._launch_transfer(pending)
            except Exception as exc:
                raise Unverified("HMI launch unverified. Do not replay.") from exc
            op.mark("accepted_unverified", job_id=result["job_id"])
            return dict(result, owner_event=op.event)

    def _launch_transfer(self, pending):
        job_id = secrets.token_hex(12)
        job_dir = self.jobs_dir / job_id
        job_dir.mkdir(parents=True, exist_ok=False)
        plan_path = job_dir / "plan.json"
        result_path = job_dir / "result.json"
        stdout_path = job_dir / "stdout.log"
        stderr_path = job_dir / "stderr.log"
        plan_path.write_text(
            json.dumps(pending["plan"], ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        helper = self._helper_path()
        stdout = stdout_path.open("wb")
        stderr = stderr_path.open("wb")
        try:
            process = subprocess.Popen(
                [
                    str(helper),
                    "--plan",
                    str(plan_path),
                    "--result",
                    str(result_path),
                ],
                cwd=str(job_dir),
                stdout=stdout,
                stderr=stderr,
                shell=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except Exception:
            stdout.close()
            stderr.close()
            raise
        self._jobs[job_id] = {
            "process": process,
            "stdout_handle": stdout,
            "stderr_handle": stderr,
            "job_dir": job_dir,
            "plan": pending["plan"],
            "started_at": _iso_now(),
        }
        return {
            "started": True,
            "job_id": job_id,
            "pid": process.pid,
            "target_ip": pending["plan"]["target_ip"],
            "status_tool": "superplc_hmi_transfer_status",
        }

    @staticmethod
    def _tail(path: Path, limit: int = 12000) -> str:
        if not path.is_file():
            return ""
        data = path.read_bytes()
        return data[-limit:].decode("utf-8", errors="replace")

    def status(self, job_id: str) -> Dict[str, Any]:
        state = self._jobs.get(str(job_id or ""))
        if state is None:
            job_dir = self.jobs_dir / str(job_id or "")
            if not job_dir.is_dir():
                raise KeyError(f"Unknown HMI transfer job_id: {job_id}")
            process = None
        else:
            job_dir = state["job_dir"]
            process = state["process"]
        return_code = process.poll() if process is not None else None
        if process is not None and return_code is not None:
            for key in ("stdout_handle", "stderr_handle"):
                handle = state.get(key)
                if handle and not handle.closed:
                    handle.close()
        result_path = job_dir / "result.json"
        result = None
        if result_path.is_file():
            try:
                result = json.loads(result_path.read_text(encoding="utf-8"))
            except Exception as exc:
                result = {"ok": False, "error": f"Invalid helper result: {exc}"}
        return {
            "job_id": job_id,
            "running": bool(process is not None and return_code is None),
            "return_code": return_code,
            "result": result,
            "stdout_tail": self._tail(job_dir / "stdout.log"),
            "stderr_tail": self._tail(job_dir / "stderr.log"),
            "job_dir": str(job_dir),
        }

    def cancel(self, job_id: str, confirmation: str) -> Dict[str, Any]:
        if confirmation != "CANCEL_HMI_TRANSFER":
            raise RuntimeError(
                "Set confirmation='CANCEL_HMI_TRANSFER' to cancel transfer."
            )
        with self._lock:
            return self._cancel_locked(job_id)

    def _cancel_locked(self, job_id):
        state = self._jobs.get(str(job_id or ""))
        if state is None:
            raise KeyError(f"Unknown active HMI transfer job_id: {job_id}")
        process = state["process"]
        if process.poll() is not None:
            return {"job_id": job_id, "canceled": False, "already_finished": True}
        target = dict(ip=state["plan"]["target_ip"], job_id=job_id, started_at=state["started_at"],
                      generation=self._generation, pid=process.pid)
        with Operation("superplc_hmi_transfer_cancel", "cancel_transfer", target,
                       dict(plan_sha256=digest(state["plan"]))) as op:
            try:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
                if process.poll() is None:
                    raise RuntimeError("Process did not finish.")
            except Exception as exc:
                raise Unverified("HMI helper termination unverified. Do not replay.") from exc
            op.mark("verified", helper_exit=process.returncode)
            return dict(job_id=job_id, canceled=True, return_code=process.returncode, owner_event=op.event)

    def close(self) -> None:
        for state in list(self._jobs.values()):
            for key in ("stdout_handle", "stderr_handle"):
                handle = state.get(key)
                if handle and not handle.closed:
                    handle.close()
