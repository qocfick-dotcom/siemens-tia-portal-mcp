"""Only the fixed local G97 service may authorize a device operation."""
import hashlib
import importlib.util
import json
import sys
from pathlib import Path
from threading import Lock


# The deployment administrator provisions the owner service separately.
# Resolve only the fixed backend in the MCP interpreter's trusted environment.
_PATH = Path(sys.prefix).resolve() / "fieldlink-g97" / "g97.py"
_LOCK = Lock()
_module = None


class Blocked(PermissionError):
    state = "not_sent"
    code = "OWNER_CONFIRMATION"


class Unverified(RuntimeError):
    state = "unknown"
    code = "DEVICE_UNVERIFIED"


class Changed(Unverified):
    state = "changed"
    code = "READBACK_CHANGED"


def _backend():
    global _module
    with _LOCK:
        if not _PATH.is_file():
            raise FileNotFoundError()
        if _module is None:
            spec = importlib.util.spec_from_file_location("_superplc_owner_g97", _PATH)
            mod = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = mod
            try:
                spec.loader.exec_module(mod)
                if not callable(mod.require_owner) or not callable(mod.finish):
                    raise TypeError()
            except Exception:
                sys.modules.pop(spec.name, None)
                raise
            _module = mod
        return _module


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


class Operation:
    """No waiting, fallback, UI or auto-retry. Mark only results actually observed."""

    def __init__(self, tool, action, target, parameters):
        self.descriptor = dict(server="superplc", tool=tool, action=action,
                               target=target, parameters=parameters)
        self.state = "unknown"
        self.detail = {"tool": tool}

    def __enter__(self):
        unavailable = "G97 unavailable. No device request was sent."
        try:
            backend = _backend()
            desc = json.loads(canonical(self.descriptor))
        except Exception:
            raise Blocked(unavailable) from None
        try:
            event = backend.require_owner(desc)
        except PermissionError as exc:
            raise Blocked(str(exc) or "Owner confirmation required.") from None
        except Exception:
            raise Blocked(unavailable) from None
        if not isinstance(event, str) or not event.strip():
            raise Blocked(unavailable)
        self.event = event
        self.backend = backend
        return self

    def mark(self, state, **detail):
        self.state = state
        self.detail = dict(tool=self.descriptor["tool"], **detail)

    def __exit__(self, kind, exc, tb):
        try:
            self.backend.finish(self.event, self.state, self.detail)
        except Exception:
            raise Unverified("G97 receipt unavailable. Review the original event. Do not replay.") from None
