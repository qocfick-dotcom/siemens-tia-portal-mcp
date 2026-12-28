"""Authenticated SIMATIC Web API transport. No redirects, proxies or retries."""

import hashlib
import hmac
import http.client
import ipaddress
import json
import math
import os
import re
import ssl
import secrets
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path


# Classification for scheduling and reporting only. The CPU checks permissions.
# Unclassified firmware extensions are callable, but never treated as safe reads.
READ_PERMISSIONS = {
    **dict.fromkeys((
        "Api.Browse", "Api.GetPermissions", "Api.Version", "Api.Ping",
        "Api.GetQuantityStructures", "Plc.ReadSystemTime", "Plc.ReadTimeSettings",
        "Plc.ReadCpuType", "Plc.ReadStationName", "Plc.ReadModuleName",
        "Api.GetPasswordPolicy", "Api.GetAuthenticationMode", "Api.GetSessionInfo",
        "Api.GetCertificateUrl", "Api.BrowseTickets", "WebServer.ReadDefaultPage", "WebApp.Browse",
    ), ""),
    "Files.Browse": "read_file",
    "WebApp.BrowseResources": "manage_user_pages",
    "WebServer.ReadResponseHeaders": "change_webserver_response_headers",
    "PlcProgram.Browse": "read_value",
    "PlcProgram.Read": "read_value",
    "Syslog.Browse": "read_syslog",
    **dict.fromkeys((
        "Plc.ReadOperatingMode", "Plc.ReadModeSelectorState", "Plc.ReadRuntimeInformation",
        "Plc.ReadMemoryInformation", "Plc.ReadLoadMemoryInformation", "Project.ReadLanguages",
        "Project.ReadInformation", "Alarms.Browse", "DiagnosticBuffer.Browse",
        "Technology.BrowseObjects", "Technology.Read", "Modules.Browse", "Modules.ReadStatus",
        "Modules.ReadLeds", "Modules.ReadIdentificationMaintenance", "Modules.ReadParameters",
        "Communication.ReadProtocolResources", "Failsafe.ReadRuntimeGroups",
        "Failsafe.ReadParameters", "Redundancy.ReadSystemInformation",
        "Redundancy.ReadSystemState", "Redundancy.ReadSyncupProgress",
    ), "read_diagnostics"),
}
READ_METHODS = frozenset(READ_PERMISSIONS)
_SESSION_METHODS = {"Api.Login", "Api.Logout"}
_BODY_LIMIT = 64 * 1024 - 1  # Common to older and newer S7 firmware.
_REPLY_LIMIT = 4 * 1024 * 1024
_IDLE_SECONDS = 120
_RPC_ERRORS = {
    -32700: "Parse error", -32600: "Invalid request", -32601: "Method not found",
    -32602: "Invalid parameters", -32603: "Internal error", 1: "Internal error",
    2: "Permission denied or session expired", 4: "No resources", 5: "System is read-only",
    6: "Not accepted", 103: "New password does not meet policy",
    100: "Login failed", 101: "Already authenticated", 102: "Password expired",
    105: "Login infrastructure error", 200: "Address does not exist or is inaccessible",
    201: "Invalid address", 202: "Variable is not a structure", 203: "Invalid array index",
    204: "Unsupported address", 800: "Invalid alarm ID", 801: "Invalid alarm parameters",
    400: "Ticket not found", 1000: "Backup in progress", 1001: "Restore in progress",
    1003: "Restore not available through this interface", 1004: "PLC not in STOP",
    1400: "Not a technology object",
}


class PlcWebError(RuntimeError):
    def __init__(self, code, message, state="failed"):
        self.code = code
        self.message = message
        self.state = state
        super().__init__(f"PLC Web API [{code}] {message}")


def _utc():
    return datetime.now(timezone.utc).isoformat()


def _target(host, port, timeout):
    if not isinstance(host, str) or not 1 <= len(host) <= 253 or "%" in host:
        raise ValueError("Expected one PLC IP address or DNS hostname.")
    try:
        host = str(ipaddress.ip_address(host))
    except ValueError:
        label = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
        if all(c in "0123456789." for c in host) or not all(
            re.fullmatch(label, part) for part in host.split(".")
        ):
            raise ValueError("Expected one PLC IP address or DNS hostname.") from None
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("Invalid HTTPS port.")
    if type(timeout) not in (int, float) or not 0 < timeout <= 30:
        raise ValueError("HTTPS timeout must be positive and at most 30 seconds.")
    return host


def _context(ca_file="", *, pin_only=False):
    # Explicit trust roots only. Do not inherit SSLKEYLOGFILE or HTTP_PROXY.
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    if pin_only:
        # Preview never sends HTTP. For pinned requests, _HTTPS.connect verifies
        # the exact leaf on this socket before http.client sends any headers.
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    elif ca_file:
        path = Path(ca_file)
        if not path.is_absolute() or path.as_posix().startswith("//"):
            raise ValueError("ca_file must be a local absolute certificate path.")
        try:
            path = path.resolve(strict=True)
            if path.as_posix().startswith("//") or not path.is_file() or path.stat().st_size > 2**20:
                raise ValueError("Invalid local CA certificate.")
            ctx.load_verify_locations(cafile=str(path))
        except (OSError, ValueError):
            raise ValueError("Unable to load local PEM CA certificate.") from None
    else:
        ctx.load_default_certs(ssl.Purpose.SERVER_AUTH)
    return ctx


class _HTTPS(http.client.HTTPSConnection):
    """Verify the same leaf on each socket, including server-initiated reconnects."""

    def __init__(self, *args, fingerprint, **kwargs):
        super().__init__(*args, **kwargs)
        self.fingerprint = fingerprint

    def connect(self):
        super().connect()
        actual = hashlib.sha256(self.sock.getpeercert(binary_form=True)).hexdigest()
        if self.fingerprint and not hmac.compare_digest(self.fingerprint, actual):
            self.close()
            raise PlcWebError("TLS_PIN", "PLC certificate fingerprint mismatch.", "not_sent")
        self.fingerprint = actual


def web_certificate(host, port=443, timeout=8.0):
    """Preview the presented SHA-256 only. Never trust or persist this result."""
    host = _target(host, port, timeout)
    conn = _HTTPS(host, port, context=_context(pin_only=True), fingerprint="", timeout=timeout)
    try:
        conn.connect()
        return dict(host=host, port=port, certificate_sha256=conn.fingerprint,
                    trusted=False, observed_at=_utc())
    except (OSError, http.client.HTTPException):
        raise PlcWebError("TLS", "TLS certificate preview failed.") from None
    finally:
        conn.close()


def _unique_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate JSON key")
    return obj


def _finite(value):
    n = float(value)
    if not math.isfinite(n):
        raise ValueError("Non-finite JSON number")
    return n


def _decode(data, ids, bulk, writing=False):
    malformed = PlcWebError("BAD_RESPONSE", "Malformed or mismatched JSON-RPC response.", "unknown")
    try:
        obj = json.loads(data.decode("utf-8"), object_pairs_hook=_unique_object,
                         parse_float=_finite, parse_constant=_finite)
    except (ValueError, RecursionError):
        raise malformed from None
    rows = obj if bulk else [obj]
    if not isinstance(rows, list) or (not writing and len(rows) != len(ids)):
        raise malformed
    results = {}
    unknown = dict(ok=False, state="unknown",
                   error=dict(code=malformed.code, message=malformed.message))
    for row in rows:
        if not isinstance(row, dict) or type(row.get("id")) is not int or row["id"] not in ids:
            if writing:
                continue
            raise malformed
        if (row.get("jsonrpc") != "2.0" or row["id"] in results
                or ("result" in row) == ("error" in row)
                or ("error" in row and (not isinstance(row["error"], dict)
                                       or type(row["error"].get("code")) is not int))):
            if not writing:
                raise malformed
            results[row["id"]] = unknown
        elif "error" in row:
            # No server text, HTTP reason or echoed request can leak authentication data.
            code = row["error"]["code"]
            results[row["id"]] = dict(ok=False, error=dict(
                code=code, message=_RPC_ERRORS.get(code, "PLC rejected request")))
        else:
            results[row["id"]] = dict(ok=True, result=row["result"])
    if writing:
        for i in ids:
            results.setdefault(i, unknown)
    return results


def _request(number, method, params):
    msg = {"jsonrpc": "2.0", "id": number, "method": method}
    if params is not None and not isinstance(params, dict):
        raise ValueError("Expected named Web API parameters.")
    if params:
        msg["params"] = params
    encoded = json.dumps(msg, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
    if len(encoded) + 2 > _BODY_LIMIT:
        raise ValueError("One Web API request exceeds the 64 KiB limit.")
    return encoded


def _chunks(pending):
    """Group already encoded calls by UTF-8 wire size, including JSON separators."""
    chunk = {}
    size = 1
    for i, encoded in pending.items():
        if size + len(encoded) + 1 > _BODY_LIMIT:
            yield chunk
            chunk, size = {}, 1
        chunk[i] = encoded
        size += len(encoded) + 1
    if chunk:
        yield chunk


def _names(rows):
    if not isinstance(rows, list) or len(rows) > 1024 or not all(
        isinstance(r, dict) and isinstance(r.get("name"), str)
        and re.fullmatch(r"[A-Za-z0-9_.]{1,128}", r["name"]) for r in rows
    ):
        raise PlcWebError("BAD_RESPONSE", "Malformed Web API capabilities.")
    return {r["name"] for r in rows}


def _password(key):
    if not re.fullmatch(r"SUPERPLC_WEBAPI_[A-Z0-9_]{1,100}", key):
        raise ValueError("Use a dedicated SUPERPLC_WEBAPI_ password variable.")
    password = os.environ.get(key)
    if not password:
        raise ValueError("The dedicated Web API password variable is missing or empty.")
    return password


def _public_result(value, token):
    """Scrub authentication material even if a future firmware echoes it."""
    if isinstance(value, dict):
        return {key: _public_result(item, token) for key, item in value.items()
                if key.lower() not in {"token", "x-auth-token", "password", "new_password",
                                       "web_application_cookie", "authorization", "access_token"}
                and (not token or token not in key)}
    if isinstance(value, list):
        return [_public_result(item, token) for item in value]
    if isinstance(value, str) and token:
        return value.replace(token, "[redacted]")
    return value


class PlcWebClient:
    def __init__(self, host: str, port: int = 443, username: str = "", password_env: str = "",
                 ca_file: str = "", certificate_sha256: str = "", timeout: float = 8.0,
                 mode: str = ""):
        self.host = _target(host, port, timeout)
        self.port = port
        self.timeout = timeout
        if not isinstance(username, str) or len(username) > 256 or not all(c.isprintable() for c in username):
            raise ValueError("Invalid Web API username.")
        if password_env and not re.fullmatch(r"SUPERPLC_WEBAPI_[A-Z0-9_]{1,100}", password_env):
            raise ValueError("Use a dedicated SUPERPLC_WEBAPI_ password variable.")
        if bool(password_env) != bool(username and username not in ("Anonymous", "Everybody")):
            raise ValueError("Provide username and password_env together for a named account.")
        self._generation = ""
        self._user = username or "Anonymous"
        self._env = password_env
        if mode not in ("", "static", "local", "disabled", "umc"):
            raise ValueError("Unknown authentication mode.")
        self._mode = mode
        pin = certificate_sha256.replace(":", "").lower()
        if certificate_sha256 and not re.fullmatch(r"[0-9a-f]{64}", pin):
            raise ValueError("Expected one SHA-256 certificate fingerprint.")
        self._http = _HTTPS(self.host, port, timeout=timeout, fingerprint=pin,
                            context=_context(ca_file, pin_only=bool(pin and not ca_file)))
        self._lock = threading.RLock()
        self._token = ""
        self._methods = set()
        self._permissions = set()
        self._session_info = {}
        self._connected_at = self._last_activity = self._error = None
        self._last_ok = 0.0

    def _reset(self, error=None):
        self._generation = ""
        self._token = ""
        self._methods.clear()
        self._permissions.clear()
        self._session_info = {}
        self._error = str(error) if error else None
        self._http.close()

    def _post(self, data, ids, bulk=False, budget=_REPLY_LIMIT, writing=False):
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self._token:
            headers["X-Auth-Token"] = self._token
        try:
            self._http.request("POST", "/api/jsonrpc", body=data, headers=headers)
            with self._http.getresponse() as response:
                if response.status != 200:
                    # Direct, non-proxied endpoint. A 4xx denial is definitive.
                    state = "failed" if 400 <= response.status < 500 and response.status != 408 else "unknown"
                    raise PlcWebError(response.status, "HTTPS request rejected.", state)
                length = response.length
                if length is not None and length > budget:
                    raise PlcWebError("LIMIT", "Web API response exceeds size limit.", "unknown")
                body = response.read(budget + 1)
                if len(body) > budget:
                    raise PlcWebError("LIMIT", "Web API response exceeds size limit.", "unknown")
                if length is not None and len(body) != length:
                    raise PlcWebError("BAD_RESPONSE", "Incomplete HTTPS message.", "unknown")
            result = _decode(body, ids, bulk, writing)
            if self._token:
                for row in result.values():
                    if row["ok"]:
                        row["result"] = _public_result(row["result"], self._token)
        except (OSError, http.client.HTTPException, PlcWebError, RecursionError) as exc:
            if isinstance(exc, PlcWebError):
                error = exc
            elif isinstance(exc, ssl.SSLCertVerificationError):
                error = PlcWebError("TLS_VERIFY", "PLC certificate verification failed.", "not_sent")
            elif isinstance(exc, TimeoutError):
                error = PlcWebError("TIMEOUT", "PLC Web API timed out.", "unknown")
            else:
                error = PlcWebError("TRANSPORT", "PLC HTTPS communication failed.", "unknown")
            if error.state == "failed" and error.code != 401:
                self._http.close()
                self._error = str(error)
            else:
                self._reset(error)
            raise error from None
        if any(row["ok"] for row in result.values()):
            self._last_ok = time.monotonic()
            self._last_activity = _utc()
            self._error = None
        else:
            # Code 2 can be a per-method denial on a perfectly valid session.
            self._error = next(iter(result.values()))["error"]["message"]
        return result, len(body)

    def _single(self, method, params=None):
        try:
            encoded = _request(1, method, params)
        except (ValueError, TypeError, RecursionError):
            raise PlcWebError(-32602, "Invalid or oversized Web API request.", "not_sent") from None
        response, _ = self._post(encoded, {1})
        if not response[1]["ok"]:
            raise PlcWebError(**response[1]["error"])
        return response[1]["result"]

    def _expire(self):
        if self._token and time.monotonic() - self._last_ok >= _IDLE_SECONDS:
            self._reset(PlcWebError("EXPIRED", "Session inactive for 120 seconds. Reconnect explicitly."))

    def discover(self, method):
        """One public metadata request without an authentication token."""
        with self._lock:
            if self._token or method not in {
                "Api.Browse", "Api.GetAuthenticationMode", "Api.GetPasswordPolicy",
                "Api.Ping", "Api.Version", "Api.GetPermissions",
            }:
                raise ValueError("Expected a public metadata method on a separate connection.")
            data = _public_result(self._single(method), "")
            return dict(host=self.host, port=self.port, certificate_sha256=self._http.fingerprint,
                        method=method, result=data, observed_at=_utc())

    def connect(self):
        with self._lock:
            self._expire()
            if self._token:
                return self.status()
            params = {"user": self._user, "password": _password(self._env) if self._env else ""}
            if self._mode:
                params["mode"] = self._mode
            try:
                login = self._single("Api.Login", params)
                token = login.get("token") if isinstance(login, dict) else None
                if not isinstance(token, str) or not re.fullmatch(r"[!-~]{1,4096}", token):
                    raise PlcWebError("LOGIN", "Missing or invalid authentication token.")
                self._token = token
                self._session_info = _public_result({k: login[k] for k in (
                    "password_expiration", "runtime_timeout", "has_no_permissions") if k in login}, token)
                self._methods = _names(self._single("Api.Browse"))
                self._permissions = _names(self._single("Api.GetPermissions"))
                self._connected_at = _utc()
                self._generation = secrets.token_hex(16)
                return self.status()
            except Exception:
                self.close()
                raise

    def status(self):
        with self._lock:
            self._expire()
            reads = self._methods & READ_METHODS
            return dict(
                connected=bool(self._token), host=self.host, port=self.port,
                login_info=self._session_info,
                variable_access=dict(write_method="PlcProgram.Write" in self._methods,
                                     write_value="write_value" in self._permissions,
                                     read_value="read_value" in self._permissions),
                methods=sorted(self._methods), permissions=sorted(self._permissions),
                read_methods=sorted(reads), potential_changes=sorted(self._methods - reads - _SESSION_METHODS),
                session_methods=sorted(self._methods & _SESSION_METHODS),
                authorized_methods=sorted(m for m in reads if not READ_PERMISSIONS[m]
                                          or READ_PERMISSIONS[m] in self._permissions),
                certificate_sha256=self._http.fingerprint, connected_at=self._connected_at,
                last_activity_at=self._last_activity, idle_timeout_seconds=_IDLE_SECONDS,
                last_error=self._error,
            )

    def _require_session(self):
        self._expire()
        if not self._token:
            raise PlcWebError("NOT_CONNECTED", self._error or "Connect to the PLC Web API first.", "not_sent")

    def _check(self, method):
        self._require_session()
        if method in _SESSION_METHODS:
            raise PlcWebError("SESSION", "Use connect or disconnect to manage Web API sessions.", "not_sent")
        if method not in self._methods:
            raise PlcWebError(-32601, "Method unavailable on this CPU.", "not_sent")

    @staticmethod
    def _secret(key):
        try:
            return _password(key)
        except ValueError:
            raise PlcWebError(-32602, "Missing or invalid Web API credential environment key.", "not_sent") from None

    @contextmanager
    def ticket_connection(self):
        """Serialize a ticket transfer on this session's verified PLC endpoint."""
        with self._lock:
            self._require_session()
            from src.web_device_guard import check_command
            check_command(self, "ticket_post")
            try:
                yield self._http, self._token
            except Exception:
                # Discard a potentially incomplete HTTP response. Keep the session
                # available for explicit ticket status and cleanup without replaying.
                self._http.close()
                raise
            else:
                self._last_ok = time.monotonic()
                self._last_activity = _utc()
                self._error = None

    def call(self, method, params=None):
        """One explicitly selected, advertised API call. The PLC enforces user rights."""
        with self._lock:
            self._check(method)
            if method not in READ_METHODS:
                from src.web_device_guard import check_command
                check_command(self, "ticket_close" if method == "Api.CloseTicket" else (method, params or {}))
            if method == "Plc.RestoreBackup":
                if params:
                    raise PlcWebError(-32602, "Restore uses the connected user's credentials.", "not_sent")
                params = {"password": self._secret(self._env) if self._env else ""}
            elif method == "Api.ChangePassword":
                if (not isinstance(params, dict) or not self._env
                        or set(params) - {"new_password_env", "mode"}
                        or params.get("mode", "local") != "local"
                        or not isinstance(params.get("new_password_env"), str)):
                    raise PlcWebError(-32602, "Provide new_password_env for the connected local user.", "not_sent")
                params = dict(username=self._user, password=self._secret(self._env),
                              new_password=self._secret(params["new_password_env"]), mode="local")
            result = self._single(method, params)
            if method in ("PlcProgram.Write", "Api.ChangePassword") and result is not True:
                error = PlcWebError("BAD_RESPONSE", "Operation not confirmed by the PLC.", "unknown")
                self._reset(error)
                raise error
            if method == "Api.ChangePassword":
                self.close()
            elif method == "Api.Browse":
                self._methods = _names(result)
            elif method == "Api.GetPermissions":
                self._permissions = _names(result)
            return result

    def batch(self, calls):
        """The existing bulk-read interface cannot dispatch a command."""
        if not isinstance(calls, list) or not 1 <= len(calls) <= 500:
            raise ValueError("Expected between 1 and 500 Web API reads.")
        with self._lock:
            self._require_session()
            results = {}
            pending = {}
            for i, (method, params) in enumerate(calls, 1):
                if method not in READ_METHODS:
                    raise PlcWebError("READ_ONLY", "Use a dedicated command for this operation.", "not_sent")
                if method not in self._methods:
                    results[i] = dict(ok=False, error=dict(code=-32601, message="Method unavailable on this CPU."))
                else:
                    pending[i] = _request(i, method, params)
            budget = _REPLY_LIMIT
            for chunk in _chunks(pending):
                self._require_session()
                data = b"[" + b",".join(chunk.values()) + b"]"
                rows, used = self._post(data, chunk.keys(), bulk=True, budget=budget)
                budget -= used
                results.update(rows)
            return [results[i] for i in range(1, len(calls) + 1)]

    def write_batch(self, calls):
        """One pass only. Keep confirmed outcomes even when later replies are lost."""
        if not isinstance(calls, list) or not 1 <= len(calls) <= 500:
            raise ValueError("Expected between 1 and 500 Web API writes.")
        with self._lock:
            try:
                self._check("PlcProgram.Write")
                pending = {}
                for i, (method, params) in enumerate(calls, 1):
                    if method != "PlcProgram.Write":
                        raise PlcWebError(-32602, "Only PlcProgram.Write belongs in a variable batch.", "not_sent")
                    if (not isinstance(params, dict) or not isinstance(params.get("var"), str)
                            or not params["var"] or "value" not in params):
                        raise PlcWebError(-32602, "Every write needs a variable and value.", "not_sent")
                    pending[i] = _request(i, method, params)
            except (PlcWebError, ValueError, TypeError, RecursionError) as exc:
                error = (dict(code=exc.code, message=exc.message) if isinstance(exc, PlcWebError)
                         else dict(code=-32602, message="Cannot encode complete batch within the Web API limits."))
                return [dict(ok=False, state="not_sent", error=error) for _ in calls]
            from src.web_device_guard import check_command
            check_command(self, calls)
            results = [dict(ok=False, state="not_sent", error=dict(
                code="STOPPED", message="Earlier batch was not fully confirmed.")) for _ in calls]
            for chunk in _chunks(pending):
                try:
                    self._require_session()
                    body = b"[" + b",".join(chunk.values()) + b"]"
                    rows, _ = self._post(body, chunk.keys(), bulk=True, writing=True)
                except PlcWebError as exc:
                    for i in chunk:
                        results[i - 1] = dict(ok=False, state=exc.state, error=dict(
                            code=exc.code, message=exc.message))
                    break
                for i, row in rows.items():
                    if row.get("result") is True:
                        results[i - 1] = dict(ok=True, state="succeeded", result=True)
                    elif "error" in row:
                        results[i - 1] = dict(ok=False, state=row.get("state", "failed"), error=row["error"])
                    else:
                        results[i - 1] = dict(ok=False, state="unknown", error=dict(
                            code="BAD_RESPONSE", message="Write not confirmed by the PLC."))
                if any(not results[i - 1]["ok"] for i in chunk):
                    break
            return results

    def close(self):
        with self._lock:
            logout = "not_needed"
            try:
                if self._token:
                    logout = "confirmed" if self._single("Api.Logout") is True else "unconfirmed"
            except PlcWebError:
                logout = "unconfirmed"
            finally:
                self._reset()
            return dict(connected=False, logout=logout)
