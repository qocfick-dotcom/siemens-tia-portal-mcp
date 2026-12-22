"""Hand-authored rung notation to TIA V20 LAD. No SCL translation or Portal calls."""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET

from .graph import FLG, INTERFACE, COMPARISONS

TYPES = dict(i="Int", u="UInt", d="DInt", ud="UDInt", r="Real", l="LReal", a="USInt", s="SInt")
SIGNS = {symbol: name for name, symbol in COMPARISONS.items()}
WORD = r"[^\W\d]\w*"


def child(parent, tag, text=None, **attrs):
    node = ET.SubElement(parent, tag, attrs)
    if text is not None:
        node.text = str(text)
    return node


def components(parent, value):
    pos = 0
    while pos < len(value):
        m = re.compile(fr"({WORD})(?:!([xXbBwWdD]\d+))?(?:\[([^\[\]]+)\])?").match(value, pos)
        if not m:
            raise ValueError(f"invalid symbol {value!r}")
        name, bit, index = m.groups()
        node = child(parent, "Component", Name=name)
        if bit:
            node.set("SliceAccessModifier", bit.lower())
        if index:
            node.set("AccessModifier", "Array")
            node.append(access(index))
        pos = m.end()
        if pos == len(value):
            return
        if value[pos] != "." or pos + 1 == len(value):
            raise ValueError(f"invalid path {value!r}")
        pos += 1
    raise ValueError("empty symbol")


def access(value):
    node = ET.Element("Access")
    if value.startswith("%IB") and value[3:].isdigit():
        node.set("Scope", "Address")
        child(node, "Address", Area="Input", Type="Byte", BitOffset=str(8 * int(value[3:])))
    elif value.startswith("@"):
        node.set("Scope", "GlobalConstant")
        child(node, "Constant", Name=value[1:])
    elif value.startswith("~"):
        node.set("Scope", "Label")
        child(node, "Label", Name=value[1:])
    elif re.fullmatch(r"[\w]+#.+", value):
        node.set("Scope", "TypedConstant")
        child(child(node, "Constant"), "ConstantValue", value)
    elif re.fullmatch(r"-?\d+(\.\d+)?|''", value):
        node.set("Scope", "LiteralConstant")
        c = child(node, "Constant")
        if value == "''":
            kind = "String"
        elif "." in value:
            kind = "Real"
        else:
            number = int(value)
            kind = "Int" if -32768 <= number <= 32767 else "UInt" if 0 <= number <= 65535 else "DInt"
        child(c, "ConstantType", kind)
        child(c, "ConstantValue", value)
    else:
        node.set("Scope", "LocalVariable" if value.startswith("#") else "GlobalVariable")
        components(child(node, "Symbol"), value.removeprefix("#"))
    return node


class Network:
    def __init__(self, title, aliases):
        self.title, self.aliases = title, aliases
        self.comments = []
        self.graph = ET.Element("FlgNet", xmlns=FLG)
        self.parts = child(self.graph, "Parts")
        self.wires = child(self.graph, "Wires")
        self.serial = 20
        self.rail = self.wire(ET.Element("Powerrail"))

    def uid(self):
        self.serial += 1
        return str(self.serial)

    def resolve(self, value):
        if re.match(r"^\w+#", value):
            return value
        for _ in range(16):
            result = re.sub(fr"(?<![\w.#@$!]){WORD}", lambda m: self.aliases.get(m[0], m[0]), value)
            if result == value:
                return result
            if len(result) > 2048:
                break
            value = result
        raise ValueError("cyclic or oversized alias")

    def wire(self, *pins):
        wire = child(self.wires, "Wire", UId=self.uid())
        wire.extend(pins)
        return wire

    @staticmethod
    def pin(part, name):
        return ET.Element("NameCon", UId=part.get("UId"), Name=name)

    def link(self, part, name, value, output=False):
        operand = access(self.resolve(value))
        operand.set("UId", self.uid())
        self.parts.append(operand)
        ident = ET.Element("IdentCon", UId=operand.get("UId"))
        pin = self.pin(part, name)
        self.wire(*((pin, ident) if output else (ident, pin)))

    def part(self, name, **templates):
        p = child(self.parts, "Part", Name=name, UId=self.uid())
        for key, value in templates.items():
            child(p, "TemplateValue", value, Name=key, Type="Cardinality" if key == "Card" else "Type")
        return p

    def condition(self, left, token):
        m = re.fullmatch(r"(?:(\w+)%)?([^!=<>]+)(!=|>=|<=|=|>|<)(.+)", token)
        if m:
            kind, a, op, b = m.groups()
            p = self.part(SIGNS[op], SrcType=TYPES[kind or "i"])
            left.append(self.pin(p, "pre"))
            self.link(p, "in1", a)
            self.link(p, "in2", b)
        else:
            p = self.part("Contact")
            if token.startswith("/"):
                child(p, "Negated", Name="operand")
            left.append(self.pin(p, "in"))
            self.link(p, "operand", token.removeprefix("/"))
        return self.wire(self.pin(p, "out"))

    def parallel(self, start, tokens, nested=False):
        branches = []
        while True:
            left = start
            for token in tokens:
                if token in ("|", ")"):
                    break
                left = self.parallel(left, tokens, True) if token == "(" else self.condition(left, token)
            else:
                token = None
            if left is start:
                raise ValueError("empty ladder branch")
            branches.append(left)
            if token != "|":
                break
        if (token == ")") != nested:
            raise ValueError("unbalanced parentheses")
        if len(branches) == 1:
            return left
        p = self.part("O", Card=len(branches))
        for i, branch in enumerate(branches, 1):
            branch.append(self.pin(p, f"in{i}"))
        return self.wire(self.pin(p, "out"))

    def output(self, left, token):
        op, dst = token[0], token[1:]
        if op in "+-=~":
            p = self.part({"+":"SCoil", "-":"RCoil", "=":"Coil", "~":"Jump"}[op])
            left.append(self.pin(p, "in"))
            self.link(p, "label" if op == "~" else "operand", token if op == "~" else dst, True)
            return
        if op == "!":
            p = child(self.parts, "Call", UId=self.uid())
            child(p, "CallInfo", Name=dst, BlockType="FC")
            left.append(self.pin(p, "en"))
            self.wire(self.pin(p, "eno"), ET.Element("OpenCon", UId=self.uid()))
            return
        inst, *args = token.split(",")
        if inst == "TON":
            timer, preset = args
            p = self.part("TON")
            p.set("Version", "1.0")
            timer = self.resolve(timer)
            scope = "LocalVariable" if timer.startswith("#") else "GlobalVariable"
            components(child(p, "Instance", UId=self.uid(), Scope=scope), timer.removeprefix("#"))
            child(p, "TemplateValue", "Time", Name="time_type", Type="Type")
            left.append(self.pin(p, "IN"))
            self.link(p, "PT", preset)
            for pin in ("Q", "ET"):
                self.wire(self.pin(p, pin), ET.Element("OpenCon", UId=self.uid()))
            return
        if inst in ("ADD", "SUB"):
            kind, a, b, dst = args
            p = self.part("Add", Card=2, SrcType=TYPES[kind]) if inst == "ADD" else self.part("Sub", SrcType=TYPES[kind])
            inputs, out = {"in1": a, "in2": b}, "out"
        elif inst == "LEN":
            value, dst = args
            p = self.part("LEN", str_type="String", return_type="Int")
            inputs, out = {"IN": value}, "OUT"
        elif inst == "CHARS":
            value, count, dst = args
            p = self.part("Chars_TO_Strg", ptr_type="Variant", str_type="String")
            inputs, out = {"Chars": value, "pChars": "0", "Cnt": count}, "Strg"
            self.wire(self.pin(p, "eno"), ET.Element("OpenCon", UId=self.uid()))
        elif not args and token.count("<") == 1:
            dst, value = token.split("<")
            string = value == "''" or dst.startswith("$")
            p = self.part("S_Move") if string else self.part("Move", Card=1)
            inputs, out = {"in": value}, "out" if string else "out1"
            dst = dst.removeprefix("$")
        else:
            raise ValueError(f"unsupported output {token!r}")
        if inst != "CHARS":
            p.set("DisabledENO", "true")
        left.append(self.pin(p, "en"))
        for pin, value in inputs.items():
            self.link(p, pin, value)
        self.link(p, out, dst, True)

    def rung(self, line):
        if line.startswith("//"):
            self.comments.append(line[2:].strip())
        elif line.startswith("[") and line.endswith("]"):
            labels = self.graph.find("Labels")
            if labels is None:
                labels = ET.Element("Labels")
                self.graph.insert(0, labels)
            child(child(labels, "LabelDeclaration", UId=self.uid()), "Label", Name=line[1:-1])
        else:
            expr, outputs = line.split(":")
            tokens = re.findall(r"[()|]|[^\s()|]+", expr)
            left = self.parallel(self.rail, iter(tokens)) if tokens else self.rail
            if not outputs.strip():
                raise ValueError("rung needs an output")
            for token in outputs.split():
                self.output(left, token)

    def finish(self):
        self.parts[:] = sorted(self.parts, key=lambda e: e.tag != "Access")
        return self.graph


def draw(source, *, title=None, fragment=False, start_id=0):
    """Return a Document, or just the network units for a local edit."""
    ids = iter(range(start_id, start_id + 1_000_000))

    def obj(parent, tag, role):
        return child(parent, tag, ID=f"{next(ids):X}", CompositionName=role)

    def text(parent, role, value):
        items = child(obj(parent, "MultilingualText", role), "ObjectList")
        attrs = child(obj(items, "MultilingualTextItem", "Items"), "AttributeList")
        child(attrs, "Culture", "zh-CN")
        child(attrs, "Text", value)

    root = ET.Element("Document")
    lines = source.strip().splitlines()
    if not lines:
        raise ValueError("empty drawing")
    if not fragment:
        head = lines.pop(0).split(maxsplit=2)
        if len(head) < 2 or not head[1].isdecimal():
            raise ValueError("expected FC name, number and optional comment")
        child(root, "Engineering", version="V20")
        block = child(root, "SW.Blocks.FC", ID=f"{next(ids):X}")
        attrs = child(block, "AttributeList")
        child(attrs, "AutoNumber", "false")
        interface = child(child(attrs, "Interface"), "Sections", xmlns=INTERFACE)
        for section in ("Input", "Output", "InOut", "Temp", "Constant", "Return"):
            node = child(interface, "Section", Name=section)
            if section == "Temp":
                temp = node
        child(node, "Member", Name="Ret_Val", Datatype="Void")
        for tag, value in (("MemoryLayout","Optimized"), ("Name",head[0]), ("Namespace",None),
                           ("Number",head[1]), ("ProgrammingLanguage","LAD"), ("SetENOAutomatically","false")):
            child(attrs, tag, value)
        objects = child(block, "ObjectList")
        text(objects, "Comment", head[2] if len(head) == 3 else "")
    else:
        objects = root
    aliases, networks = {}, []
    for lineno, line in enumerate(lines, 1 if fragment else 2):
        line = line.strip()
        if not line:
            continue
        try:
            if line.startswith("@ "):
                for item in line[2:].split():
                    key, value = item.split("=")
                    if not re.fullmatch(WORD, key) or not value or key in aliases:
                        raise ValueError(f"bad or duplicate alias {key!r}")
                    aliases[key] = value
            elif line.startswith("% ") and not fragment:
                kind, *names = line[2:].split()
                if not names:
                    raise ValueError("TEMP declaration missing names")
                for name in names:
                    child(temp, "Member", Name=name, Datatype=kind.replace("_", " "))
            elif line.startswith("> "):
                networks.append(Network(line[2:].strip(), aliases))
            elif networks:
                networks[-1].rung(line)
            else:
                raise ValueError("expected a network title starting with >")
        except (KeyError, ValueError, RecursionError) as exc:
            raise ValueError(f"line {lineno}: {exc}") from exc
    if not networks:
        raise ValueError("missing networks")
    for net in networks:
        unit = obj(objects, "SW.Blocks.CompileUnit", "CompileUnits")
        attrs = child(unit, "AttributeList")
        child(attrs, "NetworkSource").append(net.finish())
        child(attrs, "ProgrammingLanguage", "LAD")
        items = child(unit, "ObjectList")
        text(items, "Comment", "\n".join(net.comments))
        text(items, "Title", net.title)
    if fragment:
        return list(objects)
    text(objects, "Title", head[0] if title is None else title)
    return root
