"""Checked V20 FlgNet decoding for the supported LAD instruction subset."""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET

BASE = "http://www.siemens.com/automation/Openness/SW/"
FLG = BASE + "NetworkSource/FlgNet/v5"
INTERFACE = BASE + "Interface/v5"
COMPARISONS = dict(Eq="=", Ne="!=", Lt="<", Le="<=", Gt=">", Ge=">=")
COILS = {"Coil", "SCoil", "RCoil"}
# Power input, required data inputs, destinations. ENO and unused timer outputs
# may be either absent or explicitly open after a Portal round trip.
SINKS = {
    "Move": ("en", ["in"], ["out1"]),
    "S_Move": ("en", ["in"], ["out"]),
    "Add": ("en", ["in1", "in2"], ["out"]),
    "Sub": ("en", ["in1", "in2"], ["out"]),
    "Jump": ("in", ["label"], []),
    "LEN": ("en", ["IN"], ["OUT"]),
    "Chars_TO_Strg": ("en", ["Chars", "pChars", "Cnt"], ["Strg"]),
    "TON": ("IN", ["PT"], []),
    "Call": ("en", [], []),
    **{n: ("in", [], ["operand"]) for n in COILS},
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def parse(raw):
    text = raw.decode("utf-8-sig") if isinstance(raw, bytes) else raw
    require(not re.search(r"<!DOCTYPE|<!ENTITY|\x00|\ufffd", text, re.I), "invalid or unsafe XML")
    root = ET.fromstring(text)
    require(root.tag == "Document" and len(root.findall("Engineering")) == 1
            and root.find("Engineering").get("version") == "V20", "expected a V20 SimaticML Document")
    for node in root.iter():
        if node.tag in ("{" + FLG + "}FlgNet", "{" + INTERFACE + "}Sections"):
            ns = node.tag.split("}")[0][1:]
            for elem in node.iter():
                require(elem.tag.startswith("{" + ns + "}"), "mixed XML namespaces")
                elem.tag = elem.tag.split("}")[1]
            node.set("xmlns", ns)
    return root


def encode(root):
    return b'<?xml version="1.0" encoding="utf-8"?>\r\n' + ET.tostring(root, encoding="utf-8").replace(b"\n", b"\r\n")


def symbol(node):
    names = []
    for c in node.findall("Component"):
        part = c.get("Name")
        require(part and not re.search(r"[.#\[\]!()|&/]", part), "ambiguous component")
        indices = c.findall("Access")
        require(len(indices) == len(c) and c.get("AccessModifier") in (None, "Array"),
                f"unsupported component {part}")
        require(bool(indices) == (c.get("AccessModifier") == "Array"), f"invalid index on {part}")
        if indices:
            part += "[" + ",".join(operand(i) for i in indices) + "]"
        if "SliceAccessModifier" in c.attrib:
            part += "!" + c.get("SliceAccessModifier").lower()
        names.append(part)
    require(names, "empty symbol")
    return ".".join(names)


def operand(node):
    scope = node.get("Scope")
    if scope in ("LocalVariable", "GlobalVariable"):
        target = node if node.tag == "Instance" else node.find("Symbol")
        require(target is not None and (node.tag == "Instance" or len(node) == 1)
                and all(c.tag == "Component" for c in target), "missing or ambiguous Symbol")
        return ("#" if scope == "LocalVariable" else "") + symbol(target)
    if scope == "Address":
        a = node.find("Address")
        require(a is not None and a.get("Area") == "Input" and a.get("Type") == "Byte"
                and a.get("BitOffset", "").isdecimal() and int(a.get("BitOffset")) % 8 == 0,
                "only aligned input bytes supported")
        return "%IB" + str(int(a.get("BitOffset")) // 8)
    if scope in ("LiteralConstant", "TypedConstant"):
        value = node.findtext("Constant/ConstantValue")
        require(value, "missing constant")
        return value
    if scope in ("GlobalConstant", "Label"):
        c = node.find("Label" if scope == "Label" else "Constant")
        require(c is not None and c.get("Name"), f"missing {scope} name")
        return ("@" if scope == "GlobalConstant" else "~") + c.get("Name")
    raise ValueError(f"unsupported access scope {scope}")


def texts(obj):
    result = {}
    for item in obj.findall("ObjectList/MultilingualText"):
        role = item.get("CompositionName")
        for attrs in item.findall("ObjectList/MultilingualTextItem/AttributeList"):
            value = attrs.findtext("Text")
            if value:
                language = attrs.findtext("Culture")
                require(role and language and language not in result.setdefault(role, {}), "duplicate or missing text role")
                result[role][language] = value.replace("\r\n", "\n")
    return result


def _canonical(node):
    """Retain interface attributes, initial values and member comments, ignoring indentation."""
    return (node.tag, sorted(node.attrib.items()), node.text if (node.text or "").strip() else "",
            [_canonical(child) for child in node])


def _single(parent, tag):
    matches = parent.findall(tag)
    require(len(matches) == 1, f"expected exactly one {tag}")
    return matches[0]


def decode(unit, variables):
    attrs = _single(unit, "AttributeList")
    require(_single(attrs, "ProgrammingLanguage").text == "LAD", "expected LAD")
    source = _single(attrs, "NetworkSource")
    net = _single(source, "FlgNet")
    require(len(source) == 1 and net.get("xmlns") == FLG, "expected FlgNet/v5")
    _single(net, "Parts")
    wires = _single(net, "Wires")
    require(all(x.tag in {"Parts", "Wires", "Labels"} for x in net)
            and all(w.tag == "Wire" for w in wires), "unknown network element")
    ids = set()
    for elem in net.iter():
        if elem.tag not in ("NameCon", "IdentCon") and "UId" in elem.attrib:
            uid = elem.get("UId")
            require(uid.isdecimal() and str(int(uid)) == uid and uid not in ids, f"invalid or duplicate UId {uid}")
            ids.add(uid)
    nodes, values = {}, {}
    for node in net.findall("Parts/*"):
        uid = node.get("UId")
        require(uid and node.tag in ("Part", "Call", "Access"), f"invalid part {uid}")
        if node.tag == "Access":
            values[uid] = (node.get("Scope"), operand(node))
        else:
            nodes[uid] = node
    for node in net.iter():
        if node.get("Scope") == "LocalVariable":
            local = operand(node)[1:].split(".")[0].split("[")[0].split("!")[0]
            require(local.casefold() in variables, f"undeclared local #{local}")

    # Classify pins before interpreting wires. Every connection has a direction
    # and a kind. Bad pins and dangling operands must not silently become TRUE.
    kinds, instructions, optional = {}, {}, set()
    for uid, part in nodes.items():
        op = "Call" if part.tag == "Call" else part.get("Name")
        templates = {x.get("Name"): x.text for x in part.findall("TemplateValue")}
        require(len(templates) == len(part.findall("TemplateValue")), f"duplicate template at {uid}")
        pins = {}
        if op == "O":
            card = int(templates.get("Card", "0"))
            require(2 <= card <= 1024, f"invalid OR width at {uid}")
            pins = {f"in{i+1}": "enable" for i in range(card)}
            pins["out"] = "source"
        elif op == "Contact":
            pins = dict(operand="data", **{"in":"enable", "out":"source"})
        elif op in COMPARISONS:
            pins = dict(pre="enable", in1="data", in2="data", out="source")
        else:
            require(op in SINKS, f"unsupported instruction {op} at UId {uid}")
            enable, inputs, outputs = SINKS[op]
            pins[enable] = "enable"
            pins.update(dict.fromkeys(inputs, "data"))
            pins.update(dict.fromkeys(outputs, "destination"))
            if enable == "en":
                pins["eno"] = "open"
            if op == "TON":
                pins.update(Q="open", ET="open")
                _single(part, "Instance")
            if op == "Call":
                call = part.find("CallInfo")
                require(call is not None and call.get("Name") and call.get("BlockType") == "FC"
                        and not len(call), "only parameterless FC calls supported")
        if op in COMPARISONS or op in ("Add", "Sub"):
            require(templates.get("SrcType") in {"Int", "UInt", "DInt", "UDInt", "SInt", "USInt",
                    "Real", "LReal", "LInt", "ULInt", "Time"}, f"unsupported SrcType at {uid}")
        if op in ("Move", "Add"):
            require(templates.get("Card") == ("1" if op == "Move" else "2"), f"invalid {op} width")
        if op == "TON":
            require(templates.get("time_type") == "Time", "expected TON Time")
        if op in ("LEN", "Chars_TO_Strg"):
            require(templates.get("str_type") == "String", "expected String")
            if op == "LEN":
                require(templates.get("return_type") == "Int", "expected LEN Int")
            else:
                require(templates.get("ptr_type") == "Variant", "expected Variant")
        negated = [c.get("Name") for c in part.findall("Negated")]
        require(not negated or (op == "Contact" and negated == ["operand"]), f"bad negation at {uid}")
        require(all(c.get("Type") == ("Cardinality" if c.get("Name") == "Card" else "Type")
                    for c in part.findall("TemplateValue")), f"bad template type at {uid}")
        require(not (set(part.attrib) - {"UId", "Name", "DisabledENO", "Version"})
                and (part.find("Instance") is None or op == "TON")
                and (part.find("CallInfo") is None or op == "Call"), f"unexpected part options at {uid}")
        require(all(c.tag in {"TemplateValue","Instance","CallInfo","Negated","Comment"} for c in part),
                f"unsupported instruction attributes at {uid}")
        for pin, kind in pins.items():
            kinds[uid, pin] = kind
            if kind == "open":
                optional.add((uid, pin))
        instructions[uid] = op, templates

    connected, used, inputs, flow = set(), set(), {}, {}
    for wire in net.findall("Wires/Wire"):
        wid = wire.get("UId")
        require(wid and len(wire) >= 2, f"empty wire {wid}")
        drivers, receivers, refs = [], [], []
        for con in wire:
            key = con.get("UId"), con.get("Name")
            if con.tag == "NameCon":
                require(key in kinds and key not in connected, f"unknown or repeated pin {key} on wire {wid}")
                connected.add(key)
                if kinds[key] == "source":
                    drivers.append(key[0])
                else:
                    receivers.append(key)
            elif con.tag == "Powerrail":
                drivers.append("rail")
            elif con.tag == "IdentCon":
                require(key[0] in values, f"unresolved Access {key[0]} on wire {wid}")
                used.add(key[0])
                refs.append(values[key[0]])
            elif con.tag == "OpenCon":
                refs.append(("open", None))
            else:
                raise ValueError(f"unsupported connection {con.tag}")
        if refs:
            require(len(refs) == len(receivers) == 1 and not drivers, f"ambiguous operand wire {wid}")
            key = receivers[0]
            scope, val = refs[0]
            kind = kinds[key]
            require(kind != "enable" and (kind == "open") == (scope == "open"), f"bad connection at {key}")
            require((scope == "Label") == (key[1] == "label"), f"bad jump target at {key}")
            if kind == "destination":
                require(scope in {"LocalVariable", "GlobalVariable"}, f"read-only destination {val}")
            inputs[key] = val
        else:
            require(len(drivers) == 1 and receivers and all(kinds[k] == "enable" for k in receivers),
                    f"invalid power flow on wire {wid}")
            src = drivers[0]
            flow.setdefault(src, []).extend(receivers)
            for key in receivers:
                inputs[key] = src
    missing = kinds.keys() - connected - optional
    require(not missing and used == values.keys(), f"unconnected pins {sorted(missing)} or unused operands")
    require("rail" in flow, "missing power rail")

    # Walk power flow, not Parts order. Flatten cascaded ORs, as TIA does on export.
    visiting, seen, memo, actions = set(), set(), {}, []
    condition_chars = 0

    def trace(uid):
        nonlocal condition_chars
        if uid == "rail":
            return ("TRUE",)
        if uid in memo:
            return memo[uid]
        require(uid not in visiting, f"cycle at {uid}")
        visiting.add(uid)
        op, tpl = instructions[uid]
        if op == "O":
            branches = [trace(inputs[uid, f"in{i+1}"]) for i in range(int(tpl["Card"]))]
            require(sum(map(len, branches)) <= 4096, "excessive OR expansion")
            result = tuple(term for branch in branches for term in branch)
        else:
            if op == "Contact":
                cond = ("/" if nodes[uid].find("Negated") is not None else "") + inputs[uid, "operand"]
                upstream = inputs[uid, "in"]
            else:
                cond = f"{tpl['SrcType']}({inputs[uid,'in1']} {COMPARISONS[op]} {inputs[uid,'in2']})"
                upstream = inputs[uid, "pre"]
            prior = trace(upstream)
            result = (cond if upstream == "rail" else f"({' | '.join(prior)}) & {cond}",)
        condition_chars += sum(map(len, result))
        require(condition_chars <= 4_000_000, "excessive condition expansion")
        visiting.remove(uid)
        memo[uid] = result
        return result

    def traverse(src):
        for uid, pin in flow.get(src, []):
            if uid in seen:
                continue
            seen.add(uid)
            op, tpl = instructions[uid]
            if op not in SINKS:
                trace(uid)
                traverse(uid)
                continue
            _, args, outs = SINKS[op]
            action = dict(when=" | ".join(trace(src)), op=op,
                          inputs={p:inputs[uid, p] for p in args}, outputs={p:inputs[uid, p] for p in outs})
            if tpl:
                action["types"] = tpl
            if nodes[uid].get("DisabledENO") == "true":
                action["disabled_eno"] = True
            if op == "TON":
                action["instance"] = operand(nodes[uid].find("Instance"))
            elif op == "Call":
                action["block"] = nodes[uid].find("CallInfo").get("Name")
            actions.append(action)

    traverse("rail")
    require(seen == nodes.keys() and actions, "unreachable parts or no actions")
    require(all(a["op"] != "Jump" for a in actions[:-1]), "jump must end its network")
    return dict(texts=texts(unit), labels=[l.get("Name") for l in net.findall("Labels/LabelDeclaration/Label")],
                actions=actions)


def block_of(doc):
    blocks = [x for x in doc if x.tag not in {"Engineering", "DocumentInfo"}]
    require(len(blocks) == 1 and blocks[0].tag in ("SW.Blocks.FC", "SW.Blocks.FB"),
            "expected one FC or FB per file")
    return blocks[0]


def inspect(doc):
    block = block_of(doc)
    ids = [e.get("ID") for e in doc.iter() if "ID" in e.attrib]
    require(all(re.fullmatch("[0-9A-Fa-f]+", i) for i in ids)
            and len(ids) == len({int(i, 16) for i in ids}), "bad object IDs")
    require(all(e.get("ID") for e in doc.iter() if e.tag.startswith("SW.Blocks.")
                or e.tag in {"MultilingualText", "MultilingualTextItem"}), "missing object ID")
    objects = _single(block, "ObjectList")
    require(all(e.tag in {"MultilingualText", "SW.Blocks.CompileUnit"} for e in objects)
            and len(doc.findall(".//SW.Blocks.CompileUnit")) == len(objects.findall("SW.Blocks.CompileUnit")),
            "unexpected nested objects")
    header = _single(block, "AttributeList")
    require(_single(header, "ProgrammingLanguage").text == "LAD", "expected LAD")
    name = _single(header, "Name").text
    number = int(_single(header, "Number").text or "0")
    require(name and 0 < number <= 65535, "invalid block name or number")
    sections = _single(_single(header, "Interface"), "Sections")
    require(sections.get("xmlns") == INTERFACE, "expected Interface/v5")
    variables, declarations = set(), []
    for section in sections.findall("Section"):
        for m in section.findall("Member"):
            key = (m.get("Name") or "").casefold()
            require(key and key not in variables and m.get("Datatype"), f"duplicate or invalid member {key}")
            variables.add(key)
            declarations.append((section.get("Name"), m.get("Name"), m.get("Datatype")))
    networks = []
    for i, unit in enumerate(block.findall("ObjectList/SW.Blocks.CompileUnit"), 1):
        try:
            networks.append(decode(unit, variables))
        except (ValueError, RecursionError) as exc:
            raise ValueError(f"{name} network {i}: {exc}") from exc
    require(networks, "no LAD networks")
    labels = [l for n in networks for l in n["labels"]]
    require(all(labels) and len(set(labels)) == len(labels), "empty or duplicate labels")
    for n in networks:
        for a in n["actions"]:
            if a["op"] == "Jump":
                require(a["inputs"]["label"][1:] in labels, "undefined jump label")
    options = {x.tag: x.text or "" for x in header if x.tag in ("Namespace", "AutoNumber", "SetENOAutomatically")}
    return dict(name=name, number=number, kind=block.tag.split(".")[-1], language="LAD",
                options=options, declarations=_canonical(sections),
                layout=header.findtext("MemoryLayout"), interface=declarations, texts=texts(block), networks=networks)
