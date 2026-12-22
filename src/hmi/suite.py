"""Offline batch assembly of native screens; never attaches to TIA."""
from __future__ import annotations

import copy
import json
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path


def generate_suite(data: dict, out: Path) -> dict:
    from .layout import generate_layout, sub, obj, attrs

    pages = data["pages"]
    names = [p["screen"]["name"] for p in pages]
    numbers = [p["screen"]["number"] for p in pages]
    if not pages or len(set(names)) != len(names) or len(set(numbers)) != len(numbers):
        raise ValueError("Suite requires unique screen names and numbers")
    shared = {k: v for k, v in data.items() if k != "pages"}
    tags = data.get("tags", [])
    grouped = any(t.get("table") for t in tags)
    if grouped and any(not t.get("table", "").strip() for t in tags):
        raise ValueError("Every tag requires a nonempty table when grouped tag tables are used")
    table_reports = []
    lists = data.get("text_lists", [])
    list_names = [entry["name"] for entry in lists]
    if len(list_names) != len(set(list_names)):
        raise ValueError("Duplicate text list names")
    shared["existing_text_lists"] = list_names + data.get("existing_text_lists", [])
    shared["existing_screens"] = names + data.get("existing_screens", [])
    screen_doc = ET.Element("Document")
    ET.SubElement(screen_doc, "Engineering", version="V20")
    reports = []
    out.mkdir(parents=True, exist_ok=True)
    # All pages are validated in staging before publishing any import artifact.
    with tempfile.TemporaryDirectory(prefix="hmi_suite_") as temp:
        stage = Path(temp)
        for index, page in enumerate(pages):
            entry = {**copy.deepcopy(shared), **copy.deepcopy(page)}
            if index:
                entry["existing_tags"] = list(set(entry.get("existing_tags", [])) | {t["name"] for t in shared.get("tags", [])})
                entry["tags"] = []
            source = stage / f"page_{index:03}.json"
            source.write_text(json.dumps(entry, ensure_ascii=False, indent=2), encoding="utf-8")
            dest = stage / f"page_{index:03}"
            reports.append(generate_layout(str(source), str(dest)))
            screen_doc.append(ET.parse(dest / "screen.xml").getroot().find("Hmi.Screen.Screen"))
        for index, element in enumerate(e for e in screen_doc.iter() if "ID" in e.attrib):
            element.set("ID", format(index, "X"))
        text_doc = ET.Element("Document")
        sub(text_doc, "Engineering", version="V20")
        for entry in lists:
            node = obj(text_doc, "Hmi.TextGraphicList.TextList", "TextLists")
            node.attrib.pop("CompositionName")
            attrs(node, {"Name": entry["name"], "ListRange": "Decimal"})
            entries = sub(node, "ObjectList")
            values = [row["value"] for row in entry["entries"]]
            if len(values) != len(set(values)):
                raise ValueError(f"Duplicate text list values: {entry['name']}")
            for row in entry["entries"]:
                item = obj(entries, "Hmi.TextGraphicList.TextListEntry", "Entries")
                attrs(item, {"DefaultEntry": False, "EntryType": "SingleValue", "From": row["value"], "To": row["value"]})
                multi = obj(sub(item, "ObjectList"), "MultilingualText", "Text")
                translations = sub(multi, "ObjectList")
                for culture in ["zh-CN", "en-US"]:
                    tr = obj(translations, "MultilingualTextItem", "Items")
                    a = attrs(tr, {"Culture": culture})
                    sub(sub(sub(a, "Text"), "body"), "p", row["text"])
        for index, element in enumerate(e for e in text_doc.iter() if "ID" in e.attrib):
            element.set("ID", format(index, "X"))
        ET.indent(text_doc)
        ET.ElementTree(text_doc).write(stage / "text-lists.xml", encoding="utf-8", xml_declaration=True)
        ET.indent(screen_doc)
        ET.ElementTree(screen_doc).write(stage / "screens.xml", encoding="utf-8", xml_declaration=True)
        if grouped:
            tag_nodes = {n.findtext("AttributeList/Name"): n for n in
                         ET.parse(stage / "page_000" / "tags.xml").getroot().findall("Hmi.Tag.Tag")}
            groups = {}
            for tag in tags:
                groups.setdefault(tag["table"], []).append(tag["name"])
            for index, (name, members) in enumerate(groups.items()):
                doc = ET.Element("Document")
                sub(doc, "Engineering", version="V20")
                table = sub(doc, "Hmi.Tag.TagTable")
                attrs(table, {"Name": name})
                contents = sub(table, "ObjectList")
                for member in members:
                    node = copy.deepcopy(tag_nodes[member])
                    node.set("CompositionName", "Tags")
                    contents.append(node)
                table.set("ID", "0")
                for uid, element in enumerate(e for e in doc.iter() if "ID" in e.attrib):
                    element.set("ID", format(uid, "X"))
                filename = f"tag-table-{index:02}.xml"
                ET.indent(doc)
                ET.ElementTree(doc).write(stage / filename, encoding="utf-8", xml_declaration=True)
                table_reports.append({"name": name, "file": filename, "count": len(members), "tags": members})
            (stage / "tag-tables.json").write_text(json.dumps(table_reports, ensure_ascii=False, indent=2), encoding="utf-8")
        import shutil
        for path in stage.iterdir():
            target = out / path.name
            if path.is_dir():
                shutil.copytree(path, target, dirs_exist_ok=True)
            else:
                shutil.copyfile(path, target)
        shutil.copyfile(stage / "page_000" / "tags.xml", out / "tags.xml")
    for index, report in enumerate(reports):
        report["output_directory"] = str(out / f"page_{index:03}")
    summary = {"status": "generated", "screen_count": len(pages),
               "item_count": sum(r["item_count"] for r in reports),
               "tag_count": len(data.get("tags", [])), "text_list_count": len(lists), "screens": reports,
               "tag_tables": table_reports,
               "runtime_verified": False, "plc_changes": 0}
    (out / "suite-audit.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary
