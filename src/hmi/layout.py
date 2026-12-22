"""Offline, prototype-based Classic HMI layout compiler. No TIA or runtime access."""
from __future__ import annotations

import copy
import html
import json
import xml.etree.ElementTree as ET
from pathlib import Path


def sub(parent, tag, text=None, **attrs):
    element = ET.SubElement(parent, tag, attrs)
    if text is not None:
        element.text = str(text)
    return element


def attrs(parent, values):
    a = sub(parent, "AttributeList")
    for key, value in values.items():
        sub(a, key, str(value).lower() if isinstance(value, bool) else value)
    return a


def obj(parent, kind, composition):
    return sub(parent, kind, ID="pending", CompositionName=composition)


def link(parent, kind, name):
    sub(sub(sub(parent, "LinkList"), kind, TargetID="@OpenLink"), "Name", name)


def event(parent, event_name, actions):
    # KTP Basic V17 compiler: at most 16 functions per event list.
    if len(actions) > 16:
        raise ValueError(f"Event {event_name} has {len(actions)} functions; Basic limit is 16")
    ev = obj(parent, "Hmi.Event.Event", "Events")
    attrs(ev, {"Name": event_name})
    handler = obj(sub(ev, "ObjectList"), "Hmi.Event.FunctionListEventHandler", "EventHandler")
    entries = sub(handler, "ObjectList")
    for action in actions:
        name = action["function"]
        parameter_sets = {"SetBit": {"Tag"}, "ResetBit": {"Tag"},
                          "SetTag": {"Tag", "Value"},
                          "ActivateScreen": {"Screen name", "Object number"}}
        if name not in parameter_sets:
            raise ValueError(f"Unsupported system function: {name}")
        if set(action.get("parameters", {})) != parameter_sets[name]:
            raise ValueError(f"Invalid parameters for {name}: expected {sorted(parameter_sets[name])}")
        entry = obj(entries, "Hmi.Event.FunctionListEntry", "FunctionListEntries")
        attrs(entry, {"Name": name, "Type": "SystemFunction"})
        params = sub(entry, "ObjectList")
        for key, value in action.get("parameters", {}).items():
            param = obj(params, "Hmi.Event.FunctionListEntryParameter", "Parameters")
            a = attrs(param, {"Name": key})
            if key in {"Tag", "Screen name"}:
                link(param, "Value", value)
            else:
                sub(a, "Value", value, Type="System.Int32" if key == "Object number" else "System.Double")


def animation(parent, kind, tag, values):
    anim = obj(parent, "Hmi.Dynamic." + kind, "Animations")
    attrs(anim, {"Name": kind, **values})
    items = sub(anim, "ObjectList")
    comp = {"VisibilityAnimation": "VisibilityTag", "ObjectEnablingAnimation": "ObjectEnablingTag", "RangeAppearanceAnimation": "RangeTag"}[kind]
    trigger = obj(items, "Hmi.Dynamic.TagElementTrigger", comp)
    link(trigger, "Tag", tag)
    return items


def generate_layout(layout_path: str, output_directory: str):
    source, out = Path(layout_path), Path(output_directory)
    if not source.is_absolute() or not out.is_absolute():
        raise ValueError("Paths must be absolute")
    data = json.loads(source.read_text(encoding="utf-8-sig"))
    if "pages" in data:
        from .suite import generate_suite
        return generate_suite(data, out)
    if not Path(data["prototype_path"]).is_absolute():
        raise ValueError("prototype_path must be absolute")
    screen = data["screen"]
    width, height = int(screen["width"]), int(screen["height"])
    prototypes = ET.parse(data["prototype_path"]).getroot()
    kinds = {"text": "TextField", "button": "Button", "io": "IOField", "symbolic": "SymbolicIOField", "rectangle": "Rectangle"}
    tags = data.get("tags", [])
    tag_names = [t["name"] for t in tags]
    if len(tag_names) != len(set(tag_names)):
        raise ValueError("Duplicate tag names")
    allowed_tags = set(tag_names) | set(data.get("existing_tags", []))
    # Styles contain presentation only. They must never inject bindings/actions.
    style_keys = {"font_size", "font_px", "font_family", "bold", "background",
                  "foreground", "border_width", "border_color", "align", "padding"}
    styles = data.get("styles", {})
    for name, style in styles.items():
        if set(style) - style_keys:
            raise ValueError(f"Non-presentation properties in style: {name}")
    items = []
    for original in data["items"]:
        role = original.get("style")
        if role is not None and role not in styles:
            raise ValueError(f"Unknown style: {role}")
        item = {**styles.get(role, {}), **original}
        if "font_size" in original and "font_px" not in original:
            item.pop("font_px", None)
        items.append(item)
    names = [i["name"] for i in items]
    if len(names) != len(set(names)):
        raise ValueError("Duplicate object names")
    doc = ET.Element("Document")
    sub(doc, "Engineering", version="V20")
    native = sub(doc, "Hmi.Screen.Screen", ID="pending")
    attrs(native, {"ActiveLayer": 0, "BackColor": screen.get("background", "241, 245, 249"), "GridColor": "0, 0, 0", "Height": height, "Name": screen["name"], "Number": screen["number"], "Visible": True, "Width": width})
    objects = sub(native, "ObjectList")
    for name, actions in screen.get("events", {}).items():
        event(objects, name, actions)
    layer = obj(objects, "Hmi.Screen.ScreenLayer", "Layers")
    attrs(layer, {"Index": 0, "Name": "", "VisibleES": True})
    controls = sub(layer, "ObjectList")
    preview = []
    for item in items:
        x, y, w, h = [int(item[k]) for k in ("x", "y", "width", "height")]
        if min(x, y) < 0 or min(w, h) <= 0 or x+w > width or y+h > height:
            raise ValueError(f"Control outside screen: {item['name']}")
        kind = item["kind"]
        prototype = prototypes.find(".//Hmi.Screen." + kinds[kind])
        if kind == "rectangle" and prototype is None:
            # Native rectangle attributes from a V20 Classic screen export.
            prototype = ET.Element("Hmi.Screen.Rectangle")
            attrs(prototype, {"BackFillStyle": "Solid", "BorderColor": "24, 28, 49",
                              "EdgeStyle": "Solid", "Flashing": "None", "RoundCornerHeight": 0,
                              "RoundCornerWidth": 0, "TabIndex": -1})
        if prototype is None:
            raise ValueError(f"Missing prototype: {kind}")
        control = copy.deepcopy(prototype)
        control.attrib = {"ID": "pending", "CompositionName": "ScreenItems"}
        for child in list(control):
            if child.tag == "LinkList":
                control.remove(child)
        a = control.find("AttributeList")
        # Classic FontSize is an integer point value (9.75 is rejected by V20).
        font_size = int(float(item["font_px"]) * 0.75 + 0.5) if "font_px" in item else float(item.get("font_size", 13))
        if font_size <= 0 or font_size > 96 or int(font_size) != font_size:
            raise ValueError(f"Invalid font size: {item['name']}")
        font_family = item.get("font_family", data.get("font_family", "宋体"))
        updates = {"ObjectName": item["name"], "Left": x, "Top": y, "Width": w, "Height": h, "BackColor": item.get("background", "255, 255, 255"), "ForeColor": item.get("foreground", "30, 41, 59"), "BackFillStyle": "Solid", "BorderWidth": item.get("border_width", 0), "FitToLargest": "false", "HorizontalAlignment": item.get("align", "Center"), "UseDesignColorSchema": "false"}
        if "border_color" in item:
            updates["BorderColor"] = item["border_color"]
            updates["EdgeStyle"] = "Solid"
        padding = item.get("padding")
        if padding is not None and kind != "rectangle":
            if not isinstance(padding, int) or padding < 0 or padding * 2 >= min(w, h):
                raise ValueError(f"Invalid padding: {item['name']}")
            prefix = "TextArea" if kind == "button" else ""
            for side in ("Left", "Right", "Top", "Bottom"):
                updates[prefix + side + "Margin"] = padding
        if kind == "rectangle":
            for key in ("ForeColor", "FitToLargest", "HorizontalAlignment"):
                updates.pop(key)
        if kind == "button":
            updates.update(Mode="Text", Enabled=str(item.get("enabled", True)).lower(), UseTwoHandOperation="false")
        if kind in {"io", "symbolic"}:
            mode = item.get("mode", "Output")
            if mode not in {"Output", "Input", "InOutput"}:
                raise ValueError(f"Invalid IO mode: {mode}")
            if mode != "Output" and not item.get("tag"):
                raise ValueError("Input field requires a tag")
            updates.update(Mode=mode, Enabled=str(item.get("enabled", True)).lower())
            if kind == "io":
                pattern = "?" * int(item.get("length", 30)) if item.get("string") else item.get("format", "999")
                updates.update(DataFormat="String" if item.get("string") else "Decimal", FormatPattern=pattern, FieldLength=len(pattern))
            else:
                if item.get("text_list") not in data.get("existing_text_lists", []):
                    raise ValueError(f"Unknown text list: {item.get('text_list')}")
                link(control, "TextList", item["text_list"])
                # Native order is AttributeList, LinkList, ObjectList. A late
                # LinkList is silently ignored by the Classic importer.
                refs = control.find("LinkList")
                control.remove(refs)
                control.insert(1, refs)
                updates.update(ShowDropDownButton=str(mode != "Output").lower(), ShowDropDownList=str(mode != "Output").lower())
        for key, value in updates.items():
            e = a.find(key)
            if e is None:
                e = sub(a, key)
            e.text = str(value)
        content = control.find("ObjectList")
        if content is None:
            content = sub(control, "ObjectList")
        for child in list(content):
            if child.tag != "Hmi.Globalization.MultiLingualFont":
                content.remove(child)
        for font in content.findall(".//Hmi.Globalization.FontItem/AttributeList"):
            font.find("FontFamily").text = font_family
            font.find("FontSize").text = f"{font_size:g}"
            font.find("FontStyle").text = "Bold" if item.get("bold") else "Regular"
        if kind in {"button", "text"}:
            for comp in (["TextOff", "TextOn"] if kind == "button" else ["Text"]):
                multi = obj(content, "MultilingualText", comp)
                translations = sub(multi, "ObjectList")
                for culture in ["zh-CN", "en-US"]:
                    tr = obj(translations, "MultilingualTextItem", "Items")
                    ta = attrs(tr, {"Culture": culture})
                    lines = item.get("text", "").split("\n")
                    p = sub(sub(sub(ta, "Text"), "body"), "p", lines[0])
                    for line_text in lines[1:]:
                        sub(p, "br").tail = line_text
        if item.get("tag"):
            prop = obj(content, "Hmi.Screen.Property", "Properties")
            attrs(prop, {"Name": "ProcessValue"})
            dyn = obj(sub(prop, "ObjectList"), "Hmi.Dynamic.TagConnectionDynamic", "Dynamic")
            attrs(dyn, {"Indirect": False})
            link(dyn, "Tag", item["tag"])
        if item.get("visible_tag"):
            start, end = item.get("visible_range", [1, 1])
            if start > end:
                raise ValueError("Invalid visible_range")
            animation(content, "VisibilityAnimation", item["visible_tag"], {"RangeStart": start, "RangeEnd": end, "Visible": item.get("visible_inside", True)})
        if item.get("enable_tag"):
            start, end = item.get("enable_range", [1, 1])
            if start > end:
                raise ValueError("Invalid enable_range")
            animation(content, "ObjectEnablingAnimation", item["enable_tag"], {"RangeStart": start, "RangeEnd": end, "ObjectEnabled": True})
        if item.get("color_tag"):
            ranges = animation(content, "RangeAppearanceAnimation", item["color_tag"], {})
            for value, color in [(0, item.get("background", "226, 232, 240")), (1, item.get("active_color", "22, 163, 74"))]:
                r = obj(ranges, "Hmi.Dynamic.Range", "RangeValues")
                attrs(r, {"BackColor": color, "ForeColor": "255, 255, 255" if value else item.get("foreground", "30, 41, 59"), "FlashingType": "No", "LowerLimit": value, "UpperLimit": value})
        for name, actions in item.get("events", {}).items():
            event(content, name, actions)
        controls.append(control)
        text = item.get("preview_text", item.get("text", "—"))
        title = html.escape(item.get("tag", item.get("color_tag", item["name"])))
        justify = {"Left": "flex-start", "Right": "flex-end", "Center": "center"}.get(item.get("align", "Center"), "center")
        border = f'border:{item.get("border_width",0)}px solid rgb({item.get("border_color", "198, 194, 184")});padding:{padding or 0}px;'
        preview.append(f'<div title="{title}" style="left:{x}px;top:{y}px;width:{w}px;height:{h}px;{border}background:rgb({updates["BackColor"]});color:rgb({updates.get("ForeColor", "0, 0, 0")});font-family:{html.escape(font_family, quote=True)};font-size:{font_size*4/3:g}px;text-align:{item.get("align","Center").lower()};justify-content:{justify};font-weight:{700 if item.get("bold") else 400}">{html.escape(text)}</div>')
    bindings = []
    screen_links = {id(p.find("LinkList/Value")) for p in doc.iter("Hmi.Event.FunctionListEntryParameter")
                    if p.findtext("AttributeList/Name") == "Screen name"}
    for element in doc.iter():
        if element.tag in {"Tag", "Value"} and element.get("TargetID") == "@OpenLink" and id(element) not in screen_links:
            bindings.append(element.findtext("Name"))
    missing = sorted(set(bindings) - allowed_tags)
    if missing:
        raise ValueError(f"Unknown HMI tags: {missing}")
    for index, e in enumerate(e for e in doc.iter() if "ID" in e.attrib):
        e.set("ID", format(index, "X"))
    tag_doc = ET.Element("Document")
    sub(tag_doc, "Engineering", version="V20")
    for index, tag in enumerate(tags):
        node = sub(tag_doc, "Hmi.Tag.Tag", ID=format(index, "X"))
        values = {"Name": tag["name"], "AddressAccessMode": "Symbolic", "AcquisitionTriggerMode": tag.get("acquisition", "Visible")}
        # The importer defaults omitted Coding to Binary even for Real and then
        # rejects that read-only representation. Match a native Real export.
        if tag["type"] == "Real":
            values["Coding"] = "IEEE754Float"
        if tag.get("internal") and tag.get("plc_tag"):
            raise ValueError("Internal tag cannot have a PLC binding")
        # Fixed-width types derive their length from DataType in Openness.
        # Length is a character count only for String/WString tags.
        if tag["type"] in {"String", "WString"}:
            length = int(tag.get("length", 0))
            if length <= 0:
                raise ValueError(f"String tag requires a positive length: {tag['name']}")
            values["Length"] = length
        attrs(node, values)
        links = sub(node, "LinkList")
        hmi_type = tag.get("hmi_type", {"Byte": "USInt", "Word": "UInt", "DWord": "UDInt", "String": "WString"}.get(tag["type"], tag["type"]))
        pairs = [("AcquisitionCycle", data.get("cycle", "100 ms")), ("DataType", tag["type"]), ("HmiDataType", hmi_type)]
        if not tag.get("internal"):
            pairs += [("Connection", data["connection_name"]), ("ControllerTag", tag["plc_tag"])]
        for key, value in pairs:
            sub(sub(links, key, TargetID="@OpenLink"), "Name", value)
    navigation = sorted({p.findtext("LinkList/Value/Name") for p in doc.iter("Hmi.Event.FunctionListEntryParameter") if p.findtext("AttributeList/Name") == "Screen name"})
    if "existing_screens" in data and set(navigation) - set(data["existing_screens"]):
        raise ValueError(f"Unknown navigation screens: {set(navigation) - set(data['existing_screens'])}")
    out.mkdir(parents=True, exist_ok=True)
    for name, tree in [("screen.xml", doc), ("tags.xml", tag_doc)]:
        ET.indent(tree)
        ET.ElementTree(tree).write(out/name, encoding="utf-8", xml_declaration=True)
    (out/"preview.html").write_text('<!doctype html><meta charset="utf-8"><title>'+html.escape(screen["name"])+f'</title><style>body{{background:#cbd5e1;font-family:SimSun,sans-serif}}main{{position:relative;width:{width}px;height:{height}px;margin:30px auto;background:rgb({screen.get("background","241, 245, 249")})}}main div{{position:absolute;box-sizing:border-box;display:flex;align-items:center;justify-content:center;white-space:pre-wrap;overflow:hidden}}p{{text-align:center}}</style><p>布局预览 · 示例文字/静态状态 · 运行时数据由 PLC 提供</p><main>'+''.join(preview)+'</main>',encoding="utf-8")
    audit = {"screen": screen["name"], "screen_number": screen["number"], "item_count": len(items), "tag_count": len(tags), "bindings": sorted(set(bindings)), "navigation": navigation, "input_fields": [i["name"] for i in items if i.get("mode", "Output") != "Output"], "missing_tags": missing, "plc_changes": 0, "runtime_verified": False}
    (out/"audit.json").write_text(json.dumps(audit, ensure_ascii=False, indent=2),encoding="utf-8")
    return {"status": "generated", "output_directory": str(out), **audit}


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("layout_path")
    parser.add_argument("output_directory")
    args = parser.parse_args()
    result = generate_layout(args.layout_path, args.output_directory)
    print(json.dumps({k: v for k, v in result.items() if k != "screens"}, ensure_ascii=True))
