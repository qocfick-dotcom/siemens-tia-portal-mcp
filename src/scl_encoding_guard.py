"""Lightweight SCL encoding guards for SuperPLC MCP (no PLC_WorkSpace dependency)."""
from __future__ import annotations

from pathlib import Path

UTF8_BOM = b"\xef\xbb\xbf"
REPL_BYTES = b"\xef\xbf\xbd"


def assert_scl_text_clean(text: str, *, label: str = "SCL") -> None:
    if "\ufffd" in text:
        raise RuntimeError(f"{label}: contains U+FFFD — refuse write/push; restore Chinese first")
    if "\u952f" in text or "锟斤拷" in text:
        raise RuntimeError(f"{label}: contains kunjin garbled text — refuse write/push")
    if any(0xE000 <= ord(c) <= 0xF8FF for c in text):
        raise RuntimeError(f"{label}: contains Private Use Area chars — refuse write/push")


def assert_scl_file_push_ready(path: Path) -> None:
    """VCI push gate: on-disk .scl must be GB18030 without BOM/corruption."""
    data = path.read_bytes()
    label = path.name
    if data.startswith(UTF8_BOM):
        raise RuntimeError(f"{label}: UTF-8 BOM — convert to GB18030 before VCI push")
    if REPL_BYTES in data:
        raise RuntimeError(f"{label}: UTF-8 replacement bytes — refuse push")
    try:
        text = data.decode("gb18030")
    except UnicodeDecodeError as exc:
        # Often means UTF-8 / mixed content
        try:
            as_utf8 = data.decode("utf-8")
            assert_scl_text_clean(as_utf8, label=label)
            raise RuntimeError(
                f"{label}: UTF-8 content (not GB18030) — run plc_tool scl-encode before push"
            ) from exc
        except UnicodeDecodeError:
            raise RuntimeError(f"{label}: not valid GB18030 ({exc})") from exc
    assert_scl_text_clean(text, label=label)
