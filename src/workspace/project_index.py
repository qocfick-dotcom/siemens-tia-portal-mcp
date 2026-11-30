import json
import os
import re
import xml.etree.ElementTree as ET
from datetime import datetime
from typing import Any, Dict, List, Tuple


INDEX_SCHEMA_VERSION = 2


def _now_iso() -> str:
    return datetime.utcnow().isoformat(timespec="seconds") + "Z"


def _sha1_text(text: str) -> str:
    import hashlib

    return hashlib.sha1(str(text or "").encode("utf-8", errors="ignore")).hexdigest()


def _detect_block_type(raw_xml: str) -> str:
    text = str(raw_xml or "")
    if "SW.Types.UDT" in text:
        return "UDT"
    if "SW.Blocks.GlobalDB" in text:
        return "GlobalDB"
    if "SW.Blocks.InstanceDB" in text:
        return "InstanceDB"
    if "SW.Blocks.OB" in text:
        return "OB"
    if "SW.Blocks.FC" in text:
        return "FC"
    if "SW.Blocks.FB" in text:
        return "FB"
    return "UNKNOWN"


def _strip_default_namespace(raw_xml: str) -> str:
    return re.sub(r'\sxmlns="[^"]+"', '', str(raw_xml or ""), count=1)


def _parse_interface(raw_xml: str) -> List[Dict[str, Any]]:
    try:
        root = ET.fromstring(_strip_default_namespace(raw_xml))
    except Exception:
        return []

    interface_elem = root.find('.//Interface')
    if interface_elem is None:
        return []

    out: List[Dict[str, Any]] = []

    def walk_members(parent, section: str, parent_path: str = "") -> None:
        for member in parent.findall('Member'):
            name = str(member.get('Name') or '')
            datatype = str(member.get('Datatype') or '')
            path = f"{parent_path}.{name}" if parent_path else name
            comment = ""
            comment_elem = member.find('.//Comment/MultiLanguageText')
            if comment_elem is not None and comment_elem.text:
                comment = comment_elem.text.strip()
            out.append({
                "section": section,
                "name": name,
                "path": path,
                "datatype": datatype,
                "comment": comment,
            })
            if datatype.upper() == 'STRUCT':
                walk_members(member, section, path)

    for section_elem in interface_elem.findall('Sections/Section'):
        section_name = str(section_elem.get('Name') or 'VAR')
        walk_members(section_elem, section_name)

    return out


def _parse_networks(raw_xml: str) -> List[Dict[str, Any]]:
    text = str(raw_xml or "")
    if "SW.Blocks.CompileUnit" not in text and "<CompileUnit" not in text:
        return []

    networks: List[Dict[str, Any]] = []
    clean = _strip_default_namespace(text)
    try:
        root = ET.fromstring(clean)
    except Exception:
        return networks

    compile_units = root.findall('.//SW.Blocks.CompileUnit')
    if not compile_units:
        compile_units = root.findall('.//CompileUnit')

    for idx, unit in enumerate(compile_units, start=1):
        xml_text = ET.tostring(unit, encoding='unicode')
        title = ""
        title_elem = unit.find('.//Title/MultilingualTextItem/Text')
        if title_elem is not None and title_elem.text:
            title = title_elem.text.strip()
        networks.append({
            "network": idx,
            "title": title,
            "xml_hash": _sha1_text(xml_text),
            "xml_chars": len(xml_text),
        })
    return networks


def _safe_read_text(path: str) -> Tuple[str, str]:
    for enc in ("utf-8", "utf-8-sig", "gb18030"):
        try:
            with open(path, "r", encoding=enc) as f:
                return f.read(), enc
        except Exception:
            continue
    return "", ""


class ProjectIndexer:
    """Builds a lightweight structured index from Antigravity_Workspace.

    This complements Global_Memory.md. It does not replace the current prompt path yet;
    it creates machine-readable project_index.json so a future ContextRetriever can fetch
    relevant blocks, interfaces, networks and HMI summaries without injecting huge markdown.
    """

    def __init__(self, workspace_dir: str):
        self.workspace_dir = os.path.abspath(str(workspace_dir or ""))
        self.index_dir = os.path.join(self.workspace_dir, ".agent_index")

    def build(self) -> Dict[str, Any]:
        os.makedirs(self.index_dir, exist_ok=True)
        plc_root = os.path.join(self.workspace_dir, "PLC")
        hmi_root = os.path.join(self.workspace_dir, "HMI")

        blocks: List[Dict[str, Any]] = []
        interfaces: List[Dict[str, Any]] = []
        networks: List[Dict[str, Any]] = []

        if os.path.isdir(plc_root):
            for root, _, files in os.walk(plc_root):
                for file in files:
                    if not file.lower().endswith(".xml"):
                        continue
                    path = os.path.join(root, file)
                    raw_xml, encoding = _safe_read_text(path)
                    rel_path = os.path.relpath(path, self.workspace_dir).replace('\\', '/')
                    rel_folder = os.path.dirname(os.path.relpath(path, plc_root)).replace('\\', '/')
                    if rel_folder == '.':
                        rel_folder = ''
                    name = os.path.splitext(file)[0]
                    block_type = _detect_block_type(raw_xml)
                    stat = os.stat(path)
                    block_item = {
                        "name": name,
                        "type": block_type,
                        "folder": rel_folder,
                        "path": rel_path,
                        "encoding": encoding,
                        "size": stat.st_size,
                        "mtime": datetime.fromtimestamp(stat.st_mtime).isoformat(timespec="seconds"),
                        "hash": _sha1_text(raw_xml),
                        "keywords": self._derive_keywords(name, rel_folder, block_type, rel_path),
                        "display_name": f"{name} [{block_type}]",
                    }
                    blocks.append(block_item)

                    for member in _parse_interface(raw_xml):
                        interfaces.append({"block": name, "block_type": block_type, **member})

                    for network in _parse_networks(raw_xml):
                        networks.append({"block": name, "block_type": block_type, "path": rel_path, **network})

        hmi: Dict[str, Any] = {"summary_path": "", "summary_chars": 0, "summary_hash": ""}
        hmi_summary = os.path.join(hmi_root, "HMI_Context.md")
        if os.path.isfile(hmi_summary):
            text, _ = _safe_read_text(hmi_summary)
            hmi = {
                "summary_path": os.path.relpath(hmi_summary, self.workspace_dir).replace('\\', '/'),
                "summary_chars": len(text),
                "summary_hash": _sha1_text(text),
            }

        index = {
            "schema_version": INDEX_SCHEMA_VERSION,
            "generated_at": _now_iso(),
            "workspace_dir": self.workspace_dir,
            "counts": {
                "blocks": len(blocks),
                "interfaces": len(interfaces),
                "networks": len(networks),
                "hmi_summary": 1 if hmi.get("summary_path") else 0,
            },
            "blocks": sorted(blocks, key=lambda x: str(x.get("name") or "").lower()),
            "interfaces": interfaces,
            "networks": networks,
            "hmi": hmi,
        }

        self._write_json("project_index.json", index)
        self._write_json("blocks.json", index["blocks"])
        self._write_json("interfaces.json", interfaces)
        self._write_json("networks.json", networks)
        self._write_json("hmi.json", hmi)
        return index

    def _derive_keywords(self, name: str, folder: str, block_type: str, path: str) -> List[str]:
        parts = [name, folder, block_type, path]
        out: List[str] = []
        seen = set()
        for part in parts:
            for token in re.findall(r'[A-Za-z_][A-Za-z0-9_]*|\d+', str(part or "")):
                key = token.lower()
                if key in seen:
                    continue
                seen.add(key)
                out.append(token)
        return out[:24]

    def _write_json(self, filename: str, payload: Any) -> None:
        path = os.path.join(self.index_dir, filename)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)


class ProjectIndexStore:
    def __init__(self, workspace_dir: str):
        self.workspace_dir = os.path.abspath(str(workspace_dir or ""))
        self.index_dir = os.path.join(self.workspace_dir, ".agent_index")

    def load(self) -> Dict[str, Any]:
        path = os.path.join(self.index_dir, "project_index.json")
        if not os.path.isfile(path):
            return {}
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}

    def search_blocks(self, query: str, limit: int = 20) -> List[Dict[str, Any]]:
        q = str(query or "").strip().lower()
        if not q:
            return []
        data = self.load()
        out = []
        for block in data.get("blocks") or []:
            haystack = " ".join([str(block.get("name") or ""), str(block.get("type") or ""), str(block.get("folder") or "")]).lower()
            if q in haystack:
                out.append(block)
            if len(out) >= limit:
                break
        return out
