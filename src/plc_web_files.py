"""SIMATIC file tickets. One creation, one binary POST and no automatic replay.

The caller authorizes the exact operation, PLC and path. In particular, backups
lock STOP, a restore may format the load memory, and DownloadAndClear deletes data.
"""

import hashlib
import os
import re
import tempfile
import time
from contextlib import ExitStack
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from src.plc_web_client import PlcWebError
from src.plc_web_reads import _now


DOWNLOAD_METHODS = frozenset({
    "Files.Download", "WebApp.DownloadResource", "PlcProgram.DownloadProfilingData",
    "Modules.DownloadServiceData", "Plc.CreateBackup", "DataLogs.DownloadAndClear",
})
UPLOAD_METHODS = frozenset({"Files.Create", "WebApp.CreateResource", "Plc.RestoreBackup"})
TRANSFER_METHODS = UPLOAD_METHODS | DOWNLOAD_METHODS
_CHUNK = 128 * 1024
_RESTORE = "Plc.RestoreBackup"
_CLEAR = "DataLogs.DownloadAndClear"
_RESTORE_PHASES = {"waiting", "ongoing", "rebooting_format", "rebooting",
                   "failed", "failed_failsafe", "failed_wrong_interface"}


def _params(method, params):
    if method not in TRANSFER_METHODS or not isinstance(params, dict):
        raise ValueError("Specify a ticket-based method and named parameters.")
    required, optional = set(), set()
    if method.startswith("Files.") or method == _CLEAR:
        required = {"resource"}
    elif method.startswith("WebApp."):
        required = {"app_name", "name"}
        if method == "WebApp.CreateResource":
            required.update(("media_type", "last_modified"))
            optional = {"visibility", "etag"}
    elif method == "Modules.DownloadServiceData":
        required = {"hwid"}
    if not required <= params.keys() or params.keys() - required - optional:
        raise ValueError("Unexpected or missing ticket parameters. Do not supply credentials.")
    for key, val in params.items():
        if key == "hwid":
            if type(val) is not int or not 0 <= val <= 65535:
                raise ValueError("Specify the hardware ID as an integer from 0 to 65535.")
        elif (not isinstance(val, str) or (not val.strip() and key != "etag")
              or any(ord(c) < 32 for c in val)):
            raise ValueError("Invalid text in ticket parameters.")
    if method.startswith("WebApp."):
        if not re.fullmatch(r'[A-Za-z0-9_.+"-]{1,100}', params["app_name"]):
            raise ValueError("Invalid WebApp name.")
        if not re.fullmatch(r"""[A-Za-z0-9_.+()/|,*!"'-]{1,200}""", params["name"]):
            raise ValueError("Invalid WebApp resource name.")
    if method == "WebApp.CreateResource":
        if params.get("visibility", "public") not in ("public", "protected"):
            raise ValueError("Invalid resource visibility.")
        if "/" not in params["media_type"] or not datetime.fromisoformat(params["last_modified"]).tzinfo:
            raise ValueError("Specify a media type and an ISO 8601 modification time with offset.")
    if method == _CLEAR:
        name = params["resource"]
        if "/" in name and not name.lower().startswith("/datalogs/"):
            raise ValueError("Supply a DataLog filename or a /datalogs/ path.")


def _local_path(local_path, upload, overwrite):
    path = Path(local_path)
    if (not path.is_absolute() or path.as_posix().startswith("//")
            or not path.name or path.is_symlink()
            or (os.name == "nt" and (":" in str(path)[2:] or
                                     getattr(os.path, "isreserved", lambda p: p.is_reserved())(path)))):
        raise ValueError("Use an absolute local regular-file path.")
    path = path.parent.resolve(strict=True) / path.name
    if path.as_posix().startswith("//") or not path.parent.is_dir():
        raise ValueError("Local parent directory required.")
    if upload:
        if overwrite or not path.is_file():
            raise ValueError("Specify an existing source file. overwrite applies only to local downloads.")
    elif path.exists() and (not overwrite or not path.is_file()):
        raise ValueError("Destination exists. Specify a new local filename or authorize overwrite.")
    return path


def _upload_source(stack, path, expected):
    src = stack.enter_context(path.open("rb"))
    if not expected:
        return src, os.fstat(src.fileno()).st_size
    # Send the exact checked bytes even if the source changes during the request.
    snapshot = stack.enter_context(tempfile.TemporaryFile("w+b"))
    digest = hashlib.sha256()
    while chunk := src.read(_CHUNK):
        digest.update(chunk)
        snapshot.write(chunk)
    if digest.hexdigest() != expected:
        raise ValueError("Upload SHA-256 mismatch. No ticket requested.")
    length = snapshot.tell()
    snapshot.seek(0)
    return snapshot, length


def _publish(temp_path, path, overwrite):
    if overwrite:
        os.replace(temp_path, path)
    elif os.name == "nt":
        os.rename(temp_path, path)  # Windows never replaces an existing target here.
    else:
        os.link(temp_path, path)
        temp_path.unlink()


class WebFiles:
    def __init__(self, client):
        self.client = client

    def _exchange(self, ticket, upload, stream, length, result):
        digest = hashlib.sha256()

        def blocks():
            remaining = length
            while remaining:
                chunk = stream.read(min(_CHUNK, remaining))
                if not chunk:
                    raise OSError("Upload source shortened.")
                remaining -= len(chunk)
                digest.update(chunk)
                yield chunk

        # POST for both directions supports FW 2.9. Never follow a redirect,
        # use a suggested remote filename, or expose the URL in error messages.
        with self.client.ticket_connection() as (http, token):
            headers = {"X-Auth-Token": token, "Content-Type": "application/octet-stream",
                       "Content-Length": str(length)}
            http.request("POST", "/api/ticket?id=" + quote(ticket, safe=""),
                         body=blocks() if upload else b"", headers=headers)
            with http.getresponse() as response:
                result["http_status"] = response.status
                if response.status != (204 if upload else 200):
                    raise RuntimeError("Unexpected ticket HTTP status.")
                if upload:
                    response.read(1)
                else:
                    expected = response.length
                    length = 0
                    while chunk := response.read(_CHUNK):
                        stream.write(chunk)
                        digest.update(chunk)
                        length += len(chunk)
                    if expected is not None and length != expected:
                        raise RuntimeError("Incomplete ticket response.")
        result.update(bytes=length, sha256=digest.hexdigest())

    def _verify(self, method, ref, result):
        # Poll status only, never repeat the ticket method or POST.
        for attempt in range(4):
            if attempt:
                time.sleep(0.25)
            rows = self.client.call("Api.BrowseTickets", ref)["tickets"]
            if (len(rows) != 1 or rows[0].get("id") != ref["id"]
                    or rows[0].get("provider") != method):
                raise RuntimeError("Ticket identification mismatch.")
            state = rows[0].get("state")
            data = rows[0].get("data", {})
            if state not in ("created", "active", "completed", "failed"):
                raise RuntimeError("Unexpected ticket state.")
            result["ticket_state"] = state
            if method == _RESTORE:
                for field in ("state", "status", "phase"):
                    if data.get(field) in _RESTORE_PHASES:
                        result["restore_phase"] = data[field]
                        break
                if result.get("restore_phase", "").startswith(("rebooting", "failed")):
                    return
            if state in ("completed", "failed"):
                if state == "completed" and "bytes_processed" in data:
                    if (type(data["bytes_processed"]) is not int
                            or data["bytes_processed"] != result.get("bytes")):
                        raise RuntimeError("Ticket byte count mismatch.")
                return

    def transfer(self, method, params, local_path, *, overwrite=False, expected_sha256=""):
        """Complete a single ticket transaction. Restore never triggers a second login or upload."""
        _params(method, params)
        if (type(overwrite) is not bool or not isinstance(expected_sha256, str)
                or (expected_sha256 and not re.fullmatch(r"[0-9a-fA-F]{64}", expected_sha256))):
            raise ValueError("Invalid overwrite flag or expected SHA-256.")
        expected = expected_sha256.lower()
        upload = method in UPLOAD_METHODS
        try:
            path = _local_path(local_path, upload, overwrite)
        except OSError:
            raise ValueError("Cannot access the requested local file or its directory.") from None
        result = dict(method=method, local_path=str(path), direction="upload" if upload else "download",
                      ok=False, outcome="unknown", started_at=_now(), ticket_closed=None)
        if method == _RESTORE:
            result.update(requires_verification=True, single_restore_stage=True)
        if method == _CLEAR:
            result["clears_remote_log"] = True
        info = self.client.status()
        if not {"Api.BrowseTickets", "Api.CloseTicket", method} <= set(info["methods"]):
            raise ValueError("CPU does not advertise the required ticket operations.")
        if (method in (_RESTORE, "Plc.CreateBackup")
                and "Plc.ReadOperatingMode" in info.get("authorized_methods", [])):
            if self.client.call("Plc.ReadOperatingMode", {}) != "stop":
                raise ValueError("CPU must be in STOP. No mode change will be requested.")
        tmp = ref = None
        stage = "prepare"
        try:
            with ExitStack() as stack:
                if upload:
                    stream, length = _upload_source(stack, path, expected)
                    if method == _RESTORE and not length:
                        raise ValueError("Backup file is empty.")
                else:
                    stream = stack.enter_context(tempfile.NamedTemporaryFile(
                        mode="wb", dir=path.parent, prefix=".superplc-", suffix=".part", delete=False))
                    tmp, length = Path(stream.name), 0
                stage = "create_ticket"
                ticket = self.client.call(method, params)
                if not isinstance(ticket, str) or not re.fullmatch(r"[!-~]{1,4096}", ticket):
                    raise RuntimeError("Invalid ticket response.")
                ref = {"id": ticket}
                stage = "transfer"
                self._exchange(ticket, upload, stream, length, result)
                if not upload:
                    stream.flush()
                    os.fsync(stream.fileno())
                stage = "verify"
                self._verify(method, ref, result)
            if result.get("ticket_state") == "failed" or result.get("restore_phase", "").startswith("failed"):
                result.update(outcome="failed", error="PLC reported ticket failure.")
            elif method == _RESTORE:
                result["error"] = "Independently verify restore phase and CPU after restart. No replay."
            elif result.get("ticket_state") != "completed":
                result["error"] = "No final ticket status. Verify before any further action."
            elif expected and result["sha256"] != expected:
                result["error"] = "Transferred file SHA-256 mismatch."
            else:
                if not upload:
                    stage = "publish"
                    _publish(tmp, path, overwrite)
                    tmp = None
                    result["local_saved"] = True
                result.update(ok=True, outcome="completed")
        except Exception as exc:
            if stage == "prepare":
                if isinstance(exc, OSError):
                    raise ValueError("Cannot prepare the local file for transfer.") from None
                raise
            # Never propagate exception strings: HTTP clients can include the
            # ticket URL, headers, response body or credentials in their errors.
            result.update(error=f"Transfer could not be verified during {stage}.", stage=stage)
            if isinstance(exc, PlcWebError):
                if type(exc.code) is int:
                    result["rpc_code"] = exc.code
                if stage == "create_ticket" and exc.state in ("failed", "not_sent"):
                    result["outcome"] = "not_sent" if exc.state == "not_sent" else "rejected"
            if stage == "transfer" and method == _RESTORE:
                # First-stage restores can restart after accepting only the header.
                # Recover phase evidence if still reachable, never upload again.
                try:
                    self._verify(method, ref, result)
                except Exception:
                    pass
        finally:
            if ref:
                try:
                    result["ticket_closed"] = self.client.call("Api.CloseTicket", ref) is True
                except Exception:
                    result["ticket_closed"] = False
                if not result["ticket_closed"]:
                    result.update(ok=False, outcome="unknown",
                                  warning="Ticket close unconfirmed. Verify CPU session before continuing.")
            if tmp:
                # Preserve received bytes if the PLC may already have cleared
                # the DataLog, or the complete download could not be published.
                if (method == _CLEAR and ref) or stage == "publish":
                    result["recovery_path"] = str(tmp)
                else:
                    try:
                        tmp.unlink(missing_ok=True)
                    except OSError:
                        result["recovery_path"] = str(tmp)
        result.update(observed_at=_now(), do_not_replay=True)
        return result
