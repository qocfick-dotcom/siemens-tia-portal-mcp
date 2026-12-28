from __future__ import annotations

import re

from src.device_guard import Blocked, Changed, Operation, Unverified, canonical, digest
import secrets
import socket
import struct
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional


_READ_ONLY_SIZES = {
    "LINT": 8, "ULINT": 8, "LWORD": 8, "WCHAR": 2, "LTIME": 8,
    "DATE": 2, "TOD": 4, "DT": 8, "DTL": 12, "LTOD": 8, "LDT": 8,
}
_TYPE_SIZES = {
    **_READ_ONLY_SIZES,
    "BOOL": 1,
    "BYTE": 1,
    "SINT": 1,
    "USINT": 1,
    "CHAR": 1,
    "WORD": 2,
    "INT": 2,
    "UINT": 2,
    "DWORD": 4,
    "DINT": 4,
    "UDINT": 4,
    "REAL": 4,
    "TIME": 4,
    "LREAL": 8,
}


def _read_only(dtype: str) -> bool:
    return dtype in _READ_ONLY_SIZES or dtype.startswith("WSTRING[")


def _decode_extended(dtype: str, data: bytes) -> str:
    # Classic S7 (standard block access) uses big endian. Decimal strings keep
    # 64-bit integers exact when they pass through JavaScript MCP clients.
    if dtype in ("LINT", "ULINT", "LWORD", "LTIME"):
        return str(int.from_bytes(data, "big", signed=dtype in ("LINT", "LTIME")))
    if dtype == "WCHAR":
        return bytes(data).decode("utf-16-be")
    if dtype.startswith("WSTRING["):
        maximum, used = struct.unpack_from(">HH", data)
        if maximum != int(dtype[8:-1]) or used > maximum:
            raise ValueError("WSTRING length or declared capacity does not match its header.")
        return bytes(data[4:4 + used * 2]).decode("utf-16-be")
    if dtype == "DATE":
        day = date(1990, 1, 1) + timedelta(days=int.from_bytes(data, "big"))
        if day.year > 2168:
            raise ValueError("DATE beyond 2168-12-31.")
        return day.isoformat()
    if dtype in ("TOD", "LTOD"):
        digits = 3 if dtype == "TOD" else 9
        seconds, fraction = divmod(int.from_bytes(data, "big"), 10 ** digits)
        if seconds >= 86400:
            raise ValueError(f"Invalid {dtype} time of day.")
        return f"{seconds // 3600:02}:{seconds // 60 % 60:02}:{seconds % 60:02}.{fraction:0{digits}d}"
    if dtype == "DT":
        # The final byte combines the last millisecond digit and the weekday.
        digits = data.hex()
        if not digits.isdigit() or not 1 <= int(digits[-1]) <= 7:
            raise ValueError("Invalid DATE_AND_TIME BCD or weekday.")
        year, month, day, hour, minute, second = (int(digits[i:i + 2]) for i in range(0, 12, 2))
        year += 1900 if year >= 90 else 2000
        return datetime(year, month, day, hour, minute, second).isoformat() + "." + digits[12:15]
    if dtype == "DTL":
        year, month, day, weekday, hour, minute, second, ns = struct.unpack(">H6BI", data)
        stamp = datetime(year, month, day, hour, minute, second)
        if not 1 <= weekday <= 7 or ns >= 10**9 or year < 1970:
            raise ValueError("Invalid DTL field.")
        if (stamp, ns) > (datetime(2262, 4, 11, 23, 47, 16), 854775807):
            raise ValueError("DTL exceeds the S7 time range.")
    elif dtype == "LDT":
        ticks = int.from_bytes(data, "big", signed=True)
        if ticks < 0:
            raise ValueError("Invalid LDT before 1970.")
        seconds, ns = divmod(ticks, 10**9)
        stamp = datetime(1970, 1, 1) + timedelta(seconds=seconds)
    else:
        raise ValueError(f"Unsupported S7 data type: {dtype}")
    return f"{stamp.isoformat()}.{ns:09}"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class S7Address:
    area: str
    db_number: int
    byte: int
    bit: int
    data_type: str
    size: int
    symbol: str = ""

    @property
    def key(self) -> str:
        return (
            f"DB{self.db_number}:{self.byte}.{self.bit}:{self.data_type}"
            if self.area == "DB"
            else f"{self.area}:{self.byte}.{self.bit}:{self.data_type}"
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "symbol": self.symbol,
            "area": self.area,
            "db_number": self.db_number,
            "byte": self.byte,
            "bit": self.bit,
            "data_type": self.data_type,
            "size": self.size,
            "address_key": self.key,
        }


class Snap7Transport:
    def __init__(self) -> None:
        import snap7

        self.driver_version = str(getattr(snap7, "__version__", ""))
        self.client = snap7.Client()

    def connect(self, address: str, rack: int, slot: int, tcp_port: int) -> None:
        self.client.connect(address, rack, slot, tcp_port)

    def disconnect(self) -> None:
        self.client.disconnect()

    def connected(self) -> bool:
        return bool(self.client.get_connected())

    @staticmethod
    def _area(area: str):
        from snap7.type import Area

        return {
            "I": Area.PE,
            "Q": Area.PA,
            "M": Area.MK,
            "DB": Area.DB,
        }[area]

    def read(self, area: str, db_number: int, start: int, size: int) -> bytes:
        return bytes(
            self.client.read_area(self._area(area), int(db_number), int(start), int(size))
        )

    def write(self, area: str, db_number: int, start: int, data: bytes) -> None:
        self.client.write_area(
            self._area(area), int(db_number), int(start), bytearray(data)
        )

    def _cpu_mode(self) -> Dict[str, Any]:
        # The driver's get_cpu_state() folds STARTUP, HOLD and DEFECT into STOP.
        # Reuse its parser on a single checked record and preserve the actual mode.
        # https://python-snap7.readthedocs.io/en/3.5.0/API/szl.html
        from snap7.szl import parse_cpu_state_szl

        szl = self.client.read_szl(0x0424, 0)
        if szl.Header.LengthDR != 24 or bytes(szl.Data[:4]) != struct.pack(">HH", 20, 1):
            raise ValueError("Malformed S7 operating mode record (SZL 0x0424).")
        code = szl.Data[7] & 0x0F
        mode = {
            1: "STOP", 2: "STOP", 3: "STOP", 4: "STOP", 5: "STARTUP",
            7: "STARTUP", 8: "RUN", 10: "HOLD", 13: "DEFECT",
        }.get(code)
        if mode is None:
            raise ValueError(f"Unknown S7 operating mode code: {code}.")
        state = parse_cpu_state_szl(szl)
        if state != ("S7CpuStatusRun" if mode == "RUN" else "S7CpuStatusStop"):
            raise ValueError("Inconsistent S7 operating mode.")
        return {
            "cpu_state": state,
            "operating_mode": mode,
            "cpu_state_quality": "Good",
            "cpu_state_collapsed": mode not in ("RUN", "STOP"),
        }

    def diagnostics(self) -> Dict[str, Any]:
        result: Dict[str, Any] = {
            "driver_version": self.driver_version,
            "cpu_state": "S7CpuStatusUnknown",
            "operating_mode": "UNKNOWN",
            "cpu_state_quality": "Bad",
            "cpu_state_source": "S7.SZL.0x0424",
            "identity": {},
        }
        # 3.0.0 unconditionally returned RUN and had unreliable SZL decoders.
        # Do not trust diagnostics from a stale installation or unknown layout.
        match = re.fullmatch(r"3\.(\d+)\.\d+", self.driver_version)
        if not match or int(match[1]) < 9:
            result["cpu_state_error"] = "Unsupported python-snap7. Install the version pinned in requirements.txt."
            result["cpu_state_observed_at"] = None
            result["cpu_state_source"] = None
            return result
        try:
            result.update(self._cpu_mode())
        except Exception as exc:
            result["cpu_state_error"] = str(exc)
        result["cpu_state_observed_at"] = _utc_now()

        def text_field(raw: bytes) -> Optional[str]:
            return raw.decode("latin-1").strip(" \x00") or None

        for key, method_name in (
            ("cpu_info", "get_cpu_info"),
            ("order_code", "get_order_code"),
            ("cp_info", "get_cp_info"),
            ("pdu_length", "get_pdu_length"),
            ("plc_datetime", "get_plc_datetime"),
        ):
            try:
                value = getattr(self.client, method_name)()
                if key == "cpu_info":
                    result["identity"].update(
                        module_type=text_field(value.ModuleTypeName),
                        serial_number=text_field(value.SerialNumber),
                        station_name=text_field(value.ASName),
                        module_name=text_field(value.ModuleName),
                    )
                elif key == "order_code":
                    version = (value.V1, value.V2, value.V3)
                    value = text_field(value.OrderCode)
                    result["identity"].update(
                        order_code=value,
                        firmware_version=".".join(map(str, version)) if any(version) else None,
                    )
                elif key == "cp_info":
                    result["communication"] = {
                        "max_pdu_length": value.MaxPduLength,
                        "max_connections": value.MaxConnections,
                        "max_mpi_rate": value.MaxMpiRate,
                        "max_bus_rate": value.MaxBusRate,
                    }
                elif key == "plc_datetime":
                    # No timezone inference from the engineering PC's locale.
                    value = value.isoformat()
                    result["plc_datetime_observed_at"] = _utc_now()
                result[key] = str(value) if value is not None else None
            except Exception as exc:
                result[key] = {"error": str(exc)}
        return result


class S7RuntimeService:
    """Classic S7 PUT/GET runtime with serialized I/O and fail-closed writes."""

    def __init__(
        self, transport_factory: Optional[Callable[[], Any]] = None
    ) -> None:
        self._transport_factory = transport_factory or Snap7Transport
        self._transport = None
        self._lock = threading.RLock()
        self._connected = False
        self._address = ""
        self._rack = 0
        self._slot = 1
        self._tcp_port = 102
        self._connected_at = ""
        self._last_error = ""
        self._catalog: Dict[str, Dict[str, Any]] = {}
        self._write_allowlist: Dict[str, Dict[str, Any]] = {}
        self._write_tokens: Dict[str, Dict[str, Any]] = {}
        self._generation = ""
        self._watches: Dict[str, Dict[str, Any]] = {}
        self._closed = False

    @staticmethod
    def _socket_probe(address: str, tcp_port: int, timeout: float) -> Dict[str, Any]:
        started = time.monotonic()
        try:
            with socket.create_connection((address, tcp_port), timeout=timeout):
                return {
                    "tcp_reachable": True,
                    "latency_ms": round((time.monotonic() - started) * 1000, 1),
                }
        except Exception as exc:
            return {
                "tcp_reachable": False,
                "latency_ms": round((time.monotonic() - started) * 1000, 1),
                "error": str(exc),
            }

    def probe(
        self,
        address: str,
        rack: int = 0,
        slot: int = 1,
        tcp_port: int = 102,
        timeout: float = 3.0,
        connect_test: bool = True,
    ) -> Dict[str, Any]:
        result = {
            "address": address,
            "rack": rack,
            "slot": slot,
            "tcp_port": tcp_port,
            **self._socket_probe(address, tcp_port, timeout),
        }
        if connect_test and result["tcp_reachable"]:
            candidate = self._transport_factory()
            try:
                candidate.connect(address, rack, slot, tcp_port)
                result["s7_reachable"] = bool(candidate.connected())
                result["diagnostics"] = candidate.diagnostics()
            except Exception as exc:
                result["s7_reachable"] = False
                result["s7_error"] = str(exc)
            finally:
                try:
                    candidate.disconnect()
                except Exception:
                    pass
        return result

    def connect(
        self,
        address: str,
        rack: int = 0,
        slot: int = 1,
        tcp_port: int = 102,
        write_allowlist: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        address = str(address or "").strip()
        if not address:
            raise ValueError("PLC address is required.")
        with self._lock:
            allowlist = {}
            for entry in write_allowlist or []:
                spec = self.resolve(entry.get("symbol") or entry.get("address") or entry)
                declared = self._normalize_type(entry.get("data_type") or spec.data_type)
                if _read_only(spec.data_type) or _read_only(declared):
                    raise PermissionError("Extended S7 types are read-only.")
                allowlist[spec.key] = {**entry, **spec.to_dict()}
            self.disconnect()
            transport = self._transport_factory()
            try:
                transport.connect(address, int(rack), int(slot), int(tcp_port))
                if not transport.connected():
                    raise RuntimeError("S7 client did not report a connected state.")
            except Exception as exc:
                self._last_error = str(exc)
                try:
                    transport.disconnect()
                except Exception:
                    pass
                raise
            self._transport = transport
            self._connected = True
            self._address = address
            self._rack = int(rack)
            self._slot = int(slot)
            self._tcp_port = int(tcp_port)
            self._connected_at = _utc_now()
            self._generation = secrets.token_hex(16)
            self._last_error = ""
            self._write_allowlist = allowlist
            return self.status(include_diagnostics=True)

    def disconnect(self) -> Dict[str, Any]:
        with self._lock:
            for state in self._watches.values():
                state["stop"].set()
            self._watches.clear()
            self._write_tokens.clear()
            self._generation = ""
            if self._transport is not None:
                try:
                    self._transport.disconnect()
                except Exception:
                    pass
            self._transport = None
            self._connected = False
            return self.status()

    def status(self, include_diagnostics: bool = False) -> Dict[str, Any]:
        if not include_diagnostics:
            return self._session_status()
        # Hold the same transport lock as reads and watches for this sample.
        with self._lock:
            result = self._session_status()
            if self._transport is not None:
                result["diagnostics"] = self._transport.diagnostics()
            return result

    def _session_status(self) -> Dict[str, Any]:
        return {
            "connected": bool(self._connected),
            "transport": "classic_s7_put_get",
            "address": self._address,
            "rack": self._rack,
            "slot": self._slot,
            "tcp_port": self._tcp_port,
            "connected_at": self._connected_at or None,
            "last_error": self._last_error,
            "catalog_entries": len(self._catalog),
            "watches": len(self._watches),
            "write_allowlist_entries": len(self._write_allowlist),
            "security_notice": (
                "Classic S7 PUT/GET is not encrypted. Use only on an isolated engineering network."
            ),
        }

    @staticmethod
    def _normalize_type(data_type: str) -> str:
        value = str(data_type or "").strip().upper().replace(" ", "")
        aliases = {"BOOLEAN": "BOOL", "INTEGER": "INT", "DOUBLE": "LREAL",
                   "TIME_OF_DAY": "TOD", "DATE_AND_TIME": "DT", "LTIME_OF_DAY": "LTOD",
                   "DATE_AND_LTIME": "LDT", "WSTRING": "WSTRING[254]"}
        value = aliases.get(value, value)
        if re.fullmatch(r"W?STRING\[[0-9]+\]", value):
            return value
        if value not in _TYPE_SIZES:
            raise ValueError(f"Unsupported S7 data type: {data_type}")
        return value

    @classmethod
    def _size_for_type(cls, data_type: str) -> int:
        normalized = cls._normalize_type(data_type)
        if normalized.startswith("WSTRING["):
            maximum = int(normalized[8:-1])
            if maximum < 1 or maximum > 16382:
                raise ValueError("WSTRING length must be between 1 and 16382.")
            return maximum * 2 + 4
        match = re.fullmatch(r"STRING\[(\d+)\]", normalized)
        if match:
            maximum = int(match.group(1))
            if maximum < 1 or maximum > 254:
                raise ValueError("STRING length must be between 1 and 254.")
            return maximum + 2
        return _TYPE_SIZES[normalized]

    @classmethod
    def parse_address(
        cls, value: Any, data_type: Optional[str] = None, symbol: str = ""
    ) -> S7Address:
        if isinstance(value, dict):
            area = str(value.get("area") or "").upper()
            db_number = int(value.get("db_number") or 0)
            byte = int(value.get("byte") or value.get("start") or 0)
            bit = int(value.get("bit") or 0)
            dtype = cls._normalize_type(value.get("data_type") or data_type or "BYTE")
            size = int(value.get("size") or cls._size_for_type(dtype))
            if _read_only(dtype) and (size != cls._size_for_type(dtype) or bit):
                raise ValueError("Extended S7 types need the declared width and a byte-aligned address.")
            symbol = str(value.get("symbol") or symbol or "")
            if area not in {"I", "Q", "M", "DB"}:
                raise ValueError(f"Unsupported S7 area: {area}")
            if bit < 0 or bit > 7:
                raise ValueError("bit must be between 0 and 7.")
            return S7Address(area, db_number, byte, bit, dtype, size, symbol)

        text = str(value or "").strip().upper().replace(" ", "")
        if text.startswith("%"):
            text = text[1:]
        db = re.fullmatch(r"DB(\d+)\.DB([XBWDL])(\d+)(?:\.(\d+))?", text)
        if db:
            kind = db.group(2)
            inferred = {
                "X": "BOOL",
                "B": "BYTE",
                "W": "WORD",
                "D": "DWORD",
                "L": "LREAL",
            }[kind]
            dtype = cls._normalize_type(data_type or inferred)
            bit = int(db.group(4) or 0)
            if _read_only(dtype) and bit:
                raise ValueError("Extended S7 types require byte-aligned addresses.")
            return S7Address(
                "DB",
                int(db.group(1)),
                int(db.group(3)),
                bit,
                dtype,
                cls._size_for_type(dtype),
                symbol,
            )
        direct = re.fullmatch(r"([IQM])([XBWDL]?)(\d+)(?:\.(\d+))?", text)
        if direct:
            kind = direct.group(2) or ("X" if direct.group(4) is not None else "B")
            inferred = {
                "X": "BOOL",
                "B": "BYTE",
                "W": "WORD",
                "D": "DWORD",
                "L": "LREAL",
            }[kind]
            dtype = cls._normalize_type(data_type or inferred)
            if _read_only(dtype) and int(direct.group(4) or 0):
                raise ValueError("Extended S7 types require byte-aligned addresses.")
            return S7Address(
                direct.group(1),
                0,
                int(direct.group(3)),
                int(direct.group(4) or 0),
                dtype,
                cls._size_for_type(dtype),
                symbol,
            )
        raise ValueError(f"Unsupported S7 address: {value}")

    def catalog_build(
        self, entries: List[Dict[str, Any]], replace: bool = True
    ) -> Dict[str, Any]:
        catalog = {} if replace else dict(self._catalog)
        errors = []
        for entry in entries:
            try:
                symbol = str(entry.get("symbol") or "").strip()
                if not symbol:
                    raise ValueError("symbol is required")
                address = entry.get("address") or entry
                spec = self.parse_address(
                    address, data_type=entry.get("data_type"), symbol=symbol
                )
                catalog[symbol.casefold()] = {**entry, **spec.to_dict()}
            except Exception as exc:
                errors.append({"entry": entry, "error": str(exc)})
        self._catalog = catalog
        return {
            "entries": len(catalog),
            "accepted": len(entries) - len(errors),
            "errors": errors,
            "replace": bool(replace),
        }

    def catalog_status(self, limit: int = 100) -> Dict[str, Any]:
        return {
            "entries": len(self._catalog),
            "items": list(self._catalog.values())[: max(1, min(int(limit), 1000))],
        }

    def resolve(self, target: Any, data_type: Optional[str] = None) -> S7Address:
        if isinstance(target, str):
            item = self._catalog.get(target.strip().casefold())
            if item:
                return self.parse_address(item, symbol=item.get("symbol", target))
        return self.parse_address(target, data_type=data_type)

    @staticmethod
    def _decode(spec: S7Address, data: bytes) -> Any:
        dtype = spec.data_type
        if len(data) != spec.size:
            raise ValueError("Incomplete S7 read.")
        if _read_only(dtype):
            return _decode_extended(dtype, data)
        if dtype == "BOOL":
            return bool(data[0] & (1 << spec.bit))
        formats = {
            "BYTE": ">B",
            "USINT": ">B",
            "CHAR": ">c",
            "SINT": ">b",
            "WORD": ">H",
            "UINT": ">H",
            "INT": ">h",
            "DWORD": ">I",
            "UDINT": ">I",
            "DINT": ">i",
            "REAL": ">f",
            "TIME": ">i",
            "LREAL": ">d",
        }
        if dtype.startswith("STRING["):
            used = min(data[1], data[0], len(data) - 2)
            return bytes(data[2 : 2 + used]).decode("latin-1", errors="replace")
        value = struct.unpack(formats[dtype], bytes(data[: spec.size]))[0]
        return value.decode("latin-1") if isinstance(value, bytes) else value

    @staticmethod
    def _encode(spec: S7Address, value: Any, current: Optional[bytes] = None) -> bytes:
        dtype = spec.data_type
        if _read_only(dtype):
            raise PermissionError("Extended S7 types are read-only.")
        if dtype == "BOOL":
            raw = bytearray(current or b"\x00")
            mask = 1 << spec.bit
            raw[0] = raw[0] | mask if bool(value) else raw[0] & ~mask
            return bytes(raw)
        formats = {
            "BYTE": ">B",
            "USINT": ">B",
            "CHAR": ">c",
            "SINT": ">b",
            "WORD": ">H",
            "UINT": ">H",
            "INT": ">h",
            "DWORD": ">I",
            "UDINT": ">I",
            "DINT": ">i",
            "REAL": ">f",
            "TIME": ">i",
            "LREAL": ">d",
        }
        if dtype.startswith("STRING["):
            encoded = str(value).encode("latin-1")
            maximum = spec.size - 2
            if len(encoded) > maximum:
                raise ValueError(f"STRING value exceeds configured length {maximum}.")
            return bytes([maximum, len(encoded)]) + encoded.ljust(maximum, b"\x00")
        packed_value = value.encode("latin-1") if dtype == "CHAR" else value
        return struct.pack(formats[dtype], packed_value)

    def _require_transport(self):
        if not self._connected or self._transport is None:
            raise RuntimeError("S7 runtime is not connected.")
        return self._transport

    def read(self, target: Any, data_type: Optional[str] = None) -> Dict[str, Any]:
        spec = self.resolve(target, data_type)
        with self._lock:
            try:
                raw = self._require_transport().read(
                    spec.area, spec.db_number, spec.byte, spec.size
                )
                value = self._decode(spec, raw)
                self._last_error = ""
                return {
                    "ok": True,
                    **spec.to_dict(),
                    "value": value,
                    "quality": "Good",
                    "timestamp": _utc_now(),
                }
            except Exception as exc:
                self._last_error = str(exc)
                return {
                    "ok": False,
                    **spec.to_dict(),
                    "quality": "Bad",
                    "error": str(exc),
                    "timestamp": _utc_now(),
                }

    def read_many(
        self, targets: List[Any], max_gap: int = 8, max_chunk: int = 480
    ) -> Dict[str, Any]:
        if len(targets) > 1000:
            raise ValueError("read_many supports at most 1000 targets.")
        specs = [self.resolve(target) for target in targets]
        groups: Dict[tuple, List[S7Address]] = {}
        for spec in specs:
            groups.setdefault((spec.area, spec.db_number), []).append(spec)
        chunks = []
        for (area, db_number), items in groups.items():
            items.sort(key=lambda item: item.byte)
            current: List[S7Address] = []
            start = end = 0
            for spec in items:
                spec_end = spec.byte + spec.size
                if (
                    not current
                    or (spec.byte - end <= max_gap and spec_end - start <= max_chunk)
                ):
                    if not current:
                        start = spec.byte
                    current.append(spec)
                    end = max(end, spec_end)
                else:
                    chunks.append((area, db_number, start, end, current))
                    current = [spec]
                    start, end = spec.byte, spec_end
            if current:
                chunks.append((area, db_number, start, end, current))

        by_key: Dict[str, Dict[str, Any]] = {}
        with self._lock:
            transport = self._require_transport()
            for area, db_number, start, end, items in chunks:
                try:
                    raw = transport.read(area, db_number, start, end - start)
                except Exception as exc:
                    self._last_error = str(exc)
                    for spec in items:
                        by_key[spec.key] = dict(ok=False, **spec.to_dict(), quality="Bad",
                                                error=str(exc), timestamp=_utc_now())
                    continue
                for spec in items:
                    try:
                        offset = spec.byte - start
                        piece = raw[offset : offset + spec.size]
                        by_key[spec.key] = {
                            "ok": True,
                            **spec.to_dict(),
                            "value": self._decode(spec, piece),
                            "quality": "Good",
                            "timestamp": _utc_now(),
                        }
                    except Exception as exc:
                        self._last_error = str(exc)
                        by_key[spec.key] = {
                            "ok": False,
                            **spec.to_dict(),
                            "quality": "Bad",
                            "error": str(exc),
                            "timestamp": _utc_now(),
                        }
        return {
            "items": [by_key[spec.key] for spec in specs],
            "count": len(specs),
            "request_chunks": len(chunks),
        }

    def watch(
        self,
        targets: List[Any],
        interval_ms: int = 250,
        max_events: int = 10000,
    ) -> Dict[str, Any]:
        if not 50 <= int(interval_ms) <= 60000:
            raise ValueError("interval_ms must be between 50 and 60000.")
        watch_id = secrets.token_urlsafe(12)
        state = {
            "targets": list(targets),
            "interval_ms": int(interval_ms),
            "events": deque(maxlen=max(10, min(int(max_events), 100000))),
            "last": {},
            "sequence": 1,
            "dropped": 0,
            "stop": threading.Event(),
        }
        self._watches[watch_id] = state
        thread = threading.Thread(
            target=self._watch_loop,
            args=(watch_id,),
            name=f"superplc-s7-watch-{watch_id[:6]}",
            daemon=True,
        )
        state["thread"] = thread
        thread.start()
        return {
            "watch_id": watch_id,
            "targets": len(targets),
            "interval_ms": interval_ms,
        }

    def _watch_loop(self, watch_id: str) -> None:
        state = self._watches.get(watch_id)
        if state is None:
            return
        while not state["stop"].wait(state["interval_ms"] / 1000.0):
            try:
                result = self.read_many(state["targets"])
                for item in result["items"]:
                    key = item["address_key"]
                    signature = (item.get("quality"), repr(item.get("value")))
                    if state["last"].get(key) == signature:
                        continue
                    state["last"][key] = signature
                    event = {
                        "sequence": state["sequence"],
                        **item,
                    }
                    state["sequence"] += 1
                    if len(state["events"]) == state["events"].maxlen:
                        state["dropped"] += 1
                    state["events"].append(event)
            except Exception as exc:
                self._last_error = str(exc)

    def poll(
        self, watch_id: str, after_sequence: int = 0, limit: int = 1000
    ) -> Dict[str, Any]:
        state = self._watches.get(watch_id)
        if state is None:
            raise KeyError(f"Unknown S7 watch_id: {watch_id}")
        events = [
            event
            for event in list(state["events"])
            if event["sequence"] > int(after_sequence)
        ][: max(1, min(int(limit), 5000))]
        return {
            "watch_id": watch_id,
            "events": events,
            "count": len(events),
            "dropped_events": state["dropped"],
            "next_after_sequence": events[-1]["sequence"] if events else after_sequence,
        }

    def unwatch(self, watch_id: str) -> Dict[str, Any]:
        state = self._watches.pop(watch_id, None)
        if state is None:
            return {"removed": False, "watch_id": watch_id}
        state["stop"].set()
        thread = state.get("thread")
        if thread and thread.is_alive():
            thread.join(timeout=2)
        return {"removed": True, "watch_id": watch_id}

    def write_preview(
        self, target: Any, value: Any, ttl_seconds: int = 30
    ) -> Dict[str, Any]:
        with self._lock:
            return self._preview_locked(target, value, ttl_seconds)

    def _preview_locked(self, target, value, ttl_seconds):
        spec = self.resolve(target)
        if spec.data_type == "BOOL" and type(value) is not bool:
            raise TypeError("S7 BOOL requires a boolean.")
        if _read_only(spec.data_type):
            raise PermissionError("Extended S7 types are read-only.")
        allowed = self._write_allowlist.get(spec.key)
        if allowed is None:
            raise PermissionError("Target is not in the S7 write allowlist.")
        if spec.area == "I":
            raise PermissionError("Writing the PLC input area is always blocked.")
        if spec.area == "Q" and not bool(allowed.get("allow_output_write", False)):
            raise PermissionError("Output writes require allow_output_write=true.")
        minimum, maximum = allowed.get("min"), allowed.get("max")
        if minimum is not None and value < minimum:
            raise ValueError(f"Value is below minimum {minimum}.")
        if maximum is not None and value > maximum:
            raise ValueError(f"Value is above maximum {maximum}.")
        current = self.read(spec.to_dict())
        if not current["ok"]:
            raise RuntimeError(f"Cannot preview write: {current.get('error')}")
        token = secrets.token_urlsafe(24)
        expires = time.time() + max(5, min(int(ttl_seconds), 120))
        self._write_tokens[token] = {
            "spec": spec.to_dict(),
            "value": value,
            "current": current["value"],
            "expires": expires,
            "rule": digest(allowed),
            "generation": self._generation,
        }
        return {
            "preview": True,
            **spec.to_dict(),
            "current_value": current["value"],
            "new_value": value,
            "token": token,
            "expires_at": datetime.fromtimestamp(expires, timezone.utc).isoformat(),
            "confirmation_required": "WRITE_S7_VALUE",
        }

    def write_apply(
        self, token: str, confirmation: str
    ) -> Dict[str, Any]:
        if confirmation != "WRITE_S7_VALUE":
            raise RuntimeError("Set confirmation='WRITE_S7_VALUE' to apply the write.")
        with self._lock:
            pending = self._write_tokens.get(token)
            if not pending:
                raise Blocked("Unknown or already used S7 write token.")
            spec = self.resolve(pending["spec"])
            allowed = self._write_allowlist.get(spec.key)
            if (not self._generation or self._generation != pending["generation"]
                    or not allowed or digest(allowed) != pending["rule"]
                    or spec.area == "I" or (spec.area == "Q" and not allowed.get("allow_output_write"))):
                self._write_tokens.pop(token, None)
                raise Blocked("S7 session or write allowlist changed. Preview again.")
            if time.time() >= pending["expires"]:
                self._write_tokens.pop(token, None)
                raise Blocked("S7 write token has expired.")
            transport = self._require_transport()
            try:
                raw = transport.read(spec.area, spec.db_number, spec.byte, spec.size)
                actual = self._decode(spec, raw)
            except Exception as exc:
                raise Blocked("S7 pre-write sample unavailable. No write sent.") from exc
            if canonical(actual) != canonical(pending["current"]):
                self._write_tokens.pop(token, None)
                raise Blocked("S7 value changed after preview.")
            value = pending["value"]
            encoded = self._encode(spec, value, current=raw)
            target = dict(address=self._address, rack=self._rack, slot=self._slot, port=self._tcp_port,
                          generation=self._generation, point=spec.to_dict())
            params = dict(before=actual, value=value, rule_sha256=pending["rule"],
                          token_hash=digest(token), expires_at=pending["expires"])
            with Operation("superplc_s7_write_apply", "write", target, params) as op:
                self._write_tokens.pop(token)
                if (time.time() >= pending["expires"] or self._transport is not transport
                        or self._generation != pending["generation"]):
                    op.mark("changed", dispatched=False)
                    raise Blocked("S7 preview no longer valid.")
                try:
                    transport.write(spec.area, spec.db_number, spec.byte, encoded)
                    verified = self._decode(spec, transport.read(spec.area, spec.db_number, spec.byte, spec.size))
                except Exception as exc:
                    raise Unverified("S7 write outcome unknown. Do not replay.") from exc
                if verified != value:
                    op.mark("changed", readback=verified)
                    raise Changed("S7 write verification failed. Do not replay.")
                op.mark("verified", readback=verified)
                return dict(written=True, verified=True, **spec.to_dict(), previous_value=actual,
                            value=verified, timestamp=_utc_now(), owner_event=op.event)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.disconnect()
