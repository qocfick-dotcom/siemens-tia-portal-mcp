from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

ENTRY_BLOCK_RE = re.compile(
    r"<Hmi\.TextGraphicList\.TextListEntry\b[^>]*>.*?</Hmi\.TextGraphicList\.TextListEntry>",
    re.DOTALL,
)
FROM_RE = re.compile(r"<From>(\d+)</From>")
TO_RE = re.compile(r"<To>(\d+)</To>")
LIST_NAME_RE = re.compile(r"<Name>([^<]+)</Name>")
ID_ATTR_RE = re.compile(r'\bID="([^"]+)"')
# Non-empty: <p>…</p>
ZH_TEXT_RE = re.compile(
    r"(<Culture>zh-CN</Culture>\s*<Text><body><p>)(.*?)(</p></body></Text>)",
    re.DOTALL,
)
# Empty export often uses self-closing <p/> (patch must expand, not skip)
ZH_TEXT_EMPTY_RE = re.compile(
    r"(<Culture>zh-CN</Culture>\s*<Text><body>)<p\s*/>(</body></Text>)",
    re.DOTALL,
)
# Also <p></p>
ZH_TEXT_EMPTY_PAIR_RE = re.compile(
    r"(<Culture>zh-CN</Culture>\s*<Text><body>)<p>\s*</p>(</body></Text>)",
    re.DOTALL,
)


def _collect_ids(xml_text: str) -> set[str]:
    return set(ID_ATTR_RE.findall(xml_text))


def _fresh_id(existing: set[str]) -> str:
    n = len(existing) + 1
    while True:
        candidate = format(n, "X")
        if candidate not in existing:
            existing.add(candidate)
            return candidate
        n += 1


def _reident_block(block: str, existing_ids: set[str]) -> str:
    mapping: Dict[str, str] = {}
    for old_id in ID_ATTR_RE.findall(block):
        if old_id not in mapping:
            mapping[old_id] = _fresh_id(existing_ids)
    for old_id, new_id in mapping.items():
        block = block.replace(f'ID="{old_id}"', f'ID="{new_id}"')
    return block


def extract_list_name(xml_text: str) -> str:
    block = LIST_NAME_RE.search(xml_text)
    return block.group(1).strip() if block else ""


def parse_entries(xml_text: str) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for block in ENTRY_BLOCK_RE.finditer(xml_text):
        body = block.group(0)
        from_m = FROM_RE.search(body)
        if not from_m:
            continue
        value = int(from_m.group(1))
        to_m = TO_RE.search(body)
        to_value = int(to_m.group(1)) if to_m else value
        zh_m = ZH_TEXT_RE.search(body)
        if zh_m:
            text = zh_m.group(2)
        elif ZH_TEXT_EMPTY_RE.search(body) or ZH_TEXT_EMPTY_PAIR_RE.search(body):
            text = ""
        else:
            text = ""
        text = re.sub(r"<[^>]+>", "", text).strip()
        rows.append({"value": value, "to": to_value, "text": text})
    rows.sort(key=lambda row: row["value"])
    return rows


def _set_zh_text(block: str, text: str) -> str:
    safe = (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )
    if ZH_TEXT_EMPTY_RE.search(block):
        return ZH_TEXT_EMPTY_RE.sub(rf"\1<p>{safe}</p>\2", block, count=1)
    if ZH_TEXT_EMPTY_PAIR_RE.search(block):
        return ZH_TEXT_EMPTY_PAIR_RE.sub(rf"\1<p>{safe}</p>\2", block, count=1)
    if ZH_TEXT_RE.search(block):
        return ZH_TEXT_RE.sub(rf"\1{safe}\3", block, count=1)
    return block


def _entry_value(block: str) -> Optional[int]:
    m = FROM_RE.search(block)
    return int(m.group(1)) if m else None


def patch_entries(
    xml_text: str,
    updates: Dict[int, str],
    *,
    add_missing: bool = True,
    remove_values: Optional[List[int]] = None,
) -> Tuple[str, Dict[str, Any]]:
    """Patch zh-CN text for decimal entry values; optionally add/remove entries."""
    remove_set = set(remove_values or [])
    blocks = ENTRY_BLOCK_RE.findall(xml_text)
    if not blocks:
        raise ValueError("text list XML has no TextListEntry blocks")

    value_to_block: Dict[int, str] = {}
    template_block = blocks[0]
    existing_ids = _collect_ids(xml_text)
    for block in blocks:
        value = _entry_value(block)
        if value is None:
            continue
        if value in remove_set:
            continue
        if value in updates:
            block = _set_zh_text(block, updates[value])
        value_to_block[value] = block

    added: List[int] = []
    if add_missing:
        for value, text in sorted(updates.items()):
            if value in value_to_block or value in remove_set:
                continue
            new_block = _reident_block(template_block, existing_ids)
            new_block = FROM_RE.sub(f"<From>{value}</From>", new_block, count=1)
            new_block = TO_RE.sub(f"<To>{value}</To>", new_block, count=1)
            new_block = _set_zh_text(new_block, text)
            value_to_block[value] = new_block
            added.append(value)

    if not value_to_block:
        raise ValueError("text list has no entries after patch")

    ordered_blocks = [value_to_block[v] for v in sorted(value_to_block)]
    first = xml_text.find("<Hmi.TextGraphicList.TextListEntry")
    last_end = xml_text.rfind("</Hmi.TextGraphicList.TextListEntry>")
    if first < 0 or last_end < 0:
        raise ValueError("could not locate TextListEntry region")
    last_end += len("</Hmi.TextGraphicList.TextListEntry>")
    new_section = "\n      ".join(ordered_blocks)
    patched = xml_text[:first] + new_section + xml_text[last_end:]

    removed = sorted(
        remove_set.intersection({int(m.group(1)) for m in FROM_RE.finditer(xml_text)})
    )
    return patched, {
        "updated_values": sorted(updates.keys()),
        "added_values": added,
        "removed_values": removed,
        "entry_count": len(ordered_blocks),
    }


def rename_text_list(xml_text: str, new_name: str) -> str:
    """Rename list inside Simatic ML export (AttributeList Name)."""
    count = 0

    def repl(match: re.Match[str]) -> str:
        nonlocal count
        count += 1
        if count == 2:
            return f"<Name>{new_name}</Name>"
        return match.group(0)

    parts = xml_text.split("<Hmi.TextGraphicList.TextList", 1)
    if len(parts) != 2:
        return LIST_NAME_RE.sub(f"<Name>{new_name}</Name>", xml_text, count=1)
    head, tail = parts
    tail = LIST_NAME_RE.sub(f"<Name>{new_name}</Name>", tail, count=1)
    return head + "<Hmi.TextGraphicList.TextList" + tail
