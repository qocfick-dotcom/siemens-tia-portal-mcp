from __future__ import annotations

import contextlib
import contextvars
import json
import os
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, Optional


EVENT_SCHEMA_VERSION = 1
_CURRENT_EVENT_ID: contextvars.ContextVar[str] = contextvars.ContextVar(
    "superplc_event_id", default=""
)
_RECORDER = None
_RECORDER_LOCK = threading.Lock()


def current_event_id() -> str:
    return _CURRENT_EVENT_ID.get()


@contextlib.contextmanager
def bind_event(event_id: str) -> Iterator[None]:
    token = _CURRENT_EVENT_ID.set(str(event_id or ""))
    try:
        yield
    finally:
        _CURRENT_EVENT_ID.reset(token)


class EventRecorder:
    """Best-effort bounded JSONL event recorder for cross-agent MCP diagnostics."""

    _SENSITIVE_KEYS = {
        "password",
        "password_env_value",
        "secret",
        "token",
        "authorization",
        "credential",
        "api_key",
        "private_key",
        "write_token",
        "transfer_token",
        "confirmation",
    }

    def __init__(
        self,
        log_dir: Optional[Path] = None,
        *,
        enabled: Optional[bool] = None,
        max_bytes: Optional[int] = None,
        backup_count: Optional[int] = None,
        server_version: str = "",
    ) -> None:
        env_enabled = os.environ.get("SUPERPLC_EVENT_LOG_ENABLED", "1").strip().lower()
        self.enabled = (env_enabled not in {"0", "false", "no", "off"}) if enabled is None else bool(enabled)
        configured_dir = os.environ.get("SUPERPLC_EVENT_LOG_DIR", "").strip()
        self.log_dir = Path(log_dir or configured_dir or (Path.cwd() / "logs"))
        self.path = self.log_dir / "mcp_events.jsonl"
        self.max_bytes = int(max_bytes or os.environ.get("SUPERPLC_EVENT_LOG_MAX_BYTES", "10485760"))
        self.backup_count = int(backup_count or os.environ.get("SUPERPLC_EVENT_LOG_BACKUPS", "5"))
        self.server_version = str(server_version or "")
        self._lock = threading.Lock()
        self._last_error = ""
        self._events_written = 0

    @staticmethod
    def new_event_id() -> str:
        return "evt_" + uuid.uuid4().hex

    @classmethod
    def _is_sensitive_key(cls, key: str) -> bool:
        normalized = str(key or "").strip().lower()
        return (
            normalized in cls._SENSITIVE_KEYS
            or normalized.endswith("_password")
            or normalized.endswith("_secret")
            or normalized.endswith("_token")
        )

    @classmethod
    def sanitize(cls, value: Any, *, key: str = "", depth: int = 0) -> Any:
        if cls._is_sensitive_key(key):
            return "<redacted>"
        if depth >= 8:
            return "<max-depth>"
        if value is None or isinstance(value, (bool, int, float)):
            return value
        if isinstance(value, str):
            return value if len(value) <= 1000 else value[:1000] + "<truncated>"
        if isinstance(value, bytes):
            return f"<bytes:{len(value)}>"
        if isinstance(value, dict):
            items = list(value.items())
            sanitized = {
                str(item_key): cls.sanitize(item_value, key=str(item_key), depth=depth + 1)
                for item_key, item_value in items[:100]
            }
            if len(items) > 100:
                sanitized["_truncated_items"] = len(items) - 100
            return sanitized
        if isinstance(value, (list, tuple, set)):
            items = list(value)
            sanitized = [cls.sanitize(item, depth=depth + 1) for item in items[:100]]
            if len(items) > 100:
                sanitized.append(f"<truncated:{len(items) - 100}>")
            return sanitized
        try:
            return cls.sanitize(str(value), key=key, depth=depth + 1)
        except Exception:
            return "<unserializable>"

    def _rotate_if_needed(self, incoming_bytes: int) -> None:
        if self.max_bytes <= 0 or not self.path.exists():
            return
        if self.path.stat().st_size + incoming_bytes <= self.max_bytes:
            return
        if self.backup_count <= 0:
            self.path.unlink(missing_ok=True)
            return
        oldest = self.path.with_name(f"{self.path.name}.{self.backup_count}")
        oldest.unlink(missing_ok=True)
        for index in range(self.backup_count - 1, 0, -1):
            source = self.path.with_name(f"{self.path.name}.{index}")
            if source.exists():
                source.replace(self.path.with_name(f"{self.path.name}.{index + 1}"))
        self.path.replace(self.path.with_name(f"{self.path.name}.1"))

    def record(
        self,
        event_type: str,
        *,
        event_id: str = "",
        tool: str = "",
        **data: Any,
    ) -> None:
        if not self.enabled:
            return
        payload: Dict[str, Any] = {
            "schema_version": EVENT_SCHEMA_VERSION,
            "timestamp": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "event_type": str(event_type or "event"),
            "event_id": str(event_id or current_event_id() or self.new_event_id()),
        }
        if tool:
            payload["tool"] = str(tool)
        if self.server_version:
            payload["server_version"] = self.server_version
        payload.update(self.sanitize(data))
        line = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str) + "\n"
        encoded_length = len(line.encode("utf-8"))
        try:
            with self._lock:
                self.log_dir.mkdir(parents=True, exist_ok=True)
                self._rotate_if_needed(encoded_length)
                with self.path.open("a", encoding="utf-8", newline="\n") as handle:
                    handle.write(line)
                    handle.flush()
                self._events_written += 1
                self._last_error = ""
        except Exception as exc:
            self._last_error = f"{type(exc).__name__}: {exc}"

    def health(self) -> Dict[str, Any]:
        size_bytes = 0
        if self.enabled:
            try:
                size_bytes = self.path.stat().st_size if self.path.exists() else 0
            except Exception:
                size_bytes = 0
        return {
            "enabled": self.enabled,
            "path": str(self.path) if self.enabled else "",
            "size_bytes": size_bytes,
            "max_bytes": self.max_bytes,
            "backup_count": self.backup_count,
            "events_written": self._events_written,
            "last_error": self._last_error,
        }


def get_event_recorder(*, server_version: str = "") -> EventRecorder:
    global _RECORDER
    with _RECORDER_LOCK:
        if _RECORDER is None:
            _RECORDER = EventRecorder(server_version=server_version)
        elif server_version and not _RECORDER.server_version:
            _RECORDER.server_version = str(server_version)
        return _RECORDER
