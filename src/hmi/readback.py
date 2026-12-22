"""Compare generated Classic HMI XML with a native export; no Openness session."""
from pathlib import Path
import xml.etree.ElementTree as ET


def _key(node):
    return (node.tag, node.get("CompositionName", ""),
            node.findtext("AttributeList/ObjectName", ""),
            node.findtext("AttributeList/Name", ""),
            node.findtext("AttributeList/Culture", ""),
            node.findtext("AttributeList/LowerLimit", ""))


def compare_screen_xml(expected_path, actual_path):
    """Check authored properties, references, text, fonts, actions and animations.

    Native-added default properties are allowed. IDs and TabIndex are generated
    by TIA and ignored. Action order and the set of screen objects are exact.
    This is an engineering roundtrip check, not a runtime or PLC-semantic test.
    """
    expected = ET.parse(Path(expected_path)).getroot().find("Hmi.Screen.Screen")
    actual = ET.parse(Path(actual_path)).getroot().find("Hmi.Screen.Screen")
    if expected is None or actual is None:
        raise ValueError("Both files must contain a Classic HMI screen")
    for root in (expected, actual):
        ids = {n.get("ID"): n for n in root.iter() if n.get("ID") is not None}
        for node in root.iter():
            target = node.get("TargetID", "")
            if target.startswith("#") and target[1:] in ids:
                name = ids[target[1:]].findtext("AttributeList/Name")
                if name is not None:
                    node.set("TargetID", "@OpenLink")
                    ET.SubElement(node, "Name").text = name
    differences = []

    def compare(a, b, path):
        for name, value in a.attrib.items():
            if name != "ID" and b.get(name) != value:
                differences.append({"path": path + "/@" + name, "expected": value, "actual": b.get(name)})
        if not len(a) and (a.text or "").strip() != (b.text or "").strip():
            differences.append({"path": path, "expected": a.text, "actual": b.text})
        if (a.tail or "").strip() != (b.tail or "").strip():
            differences.append({"path": path + "/tail", "expected": a.tail, "actual": b.tail})
        ac = [n for n in a if n.tag != "TabIndex"]
        bc = [n for n in b if n.tag != "TabIndex"]
        # Additional/removed actions, animations or screen objects must not hide
        # behind the tolerance for native-added scalar default attributes.
        for tag in {n.tag for n in ac + bc if n.tag.startswith(("Hmi.Event.", "Hmi.Dynamic.")) or n.get("CompositionName") == "ScreenItems"}:
            ak = [_key(n) for n in ac if n.tag == tag]
            bk = [_key(n) for n in bc if n.tag == tag]
            if tag != "Hmi.Event.FunctionListEntry":
                ak, bk = sorted(ak), sorted(bk)
            if ak != bk:
                differences.append({"path": path + "/" + tag + "/members", "expected": ak, "actual": bk})
        remaining = list(bc)
        for child in ac:
            match = next((n for n in remaining if _key(n) == _key(child)), None)
            label = child.tag + ("[" + ":".join(str(v) for v in _key(child)[1:] if v) + "]" if any(_key(child)[1:]) else "")
            if match is None:
                if child.tag == "ObjectList" and not len(child) and not child.attrib and not (child.text or "").strip():
                    continue
                differences.append({"path": path + "/" + label, "expected": "present", "actual": "missing"})
            else:
                remaining.remove(match)
                compare(child, match, path + "/" + label)

    compare(expected, actual, "Screen")
    return {"screen": expected.findtext("AttributeList/Name"),
            "verified": not differences, "differences": differences,
            "item_count": sum(n.get("CompositionName") == "ScreenItems" for n in expected.iter()),
            "ignored_native_fields": ["ID", "TabIndex"], "runtime_verified": False}
