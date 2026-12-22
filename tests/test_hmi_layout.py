"""Regression checks for native XML constraints observed in TIA V20 imports."""
import json
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from src.hmi.layout import generate_layout
from src.hmi.readback import compare_screen_xml


class ClassicLayoutTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.data = {
            "prototype_path": str(Path(__file__).parent / "fixtures/classic_layout_controls.xml"),
            "screen": {"name": "Manual", "number": 10, "width": 800, "height": 480},
            "connection_name": "Connection_1",
            "tags": [
                {"name": "Page", "type": "Int", "plc_tag": "Data.Page"},
                {"name": "Label", "type": "WString", "length": 100, "plc_tag": "Data.Label"},
                {"name": "Command", "type": "Bool", "plc_tag": "Data.Command"},
            ],
            "items": [
                {"name": "NameField", "kind": "io", "x": 0, "y": 0, "width": 200, "height": 40,
                 "string": True, "length": 20, "tag": "Label"},
                {"name": "PageField", "kind": "io", "x": 200, "y": 0, "width": 50, "height": 40,
                 "format": "9", "tag": "Page"},
                {"name": "Move", "kind": "button", "x": 0, "y": 50, "width": 120, "height": 40,
                 "text": "Move", "events": {"Press": [{"function": "SetBit", "parameters": {"Tag": "Command"}}],
                                             "Release": [{"function": "ResetBit", "parameters": {"Tag": "Command"}}]}},
            ],
        }

    def generate(self):
        layout = self.root / "layout.json"
        layout.write_text(json.dumps(self.data), encoding="utf-8")
        return generate_layout(str(layout), str(self.root / "out"))

    def test_roundtrip_constraints_and_bindings(self):
        result = self.generate()
        self.assertEqual(result["missing_tags"], [])
        tags = ET.parse(self.root / "out/tags.xml").getroot()
        lengths = {t.findtext("AttributeList/Name"): t.findtext("AttributeList/Length")
                   for t in tags.findall("Hmi.Tag.Tag")}
        self.assertEqual(lengths, {"Page": None, "Label": "100", "Command": None})
        screen = ET.parse(self.root / "out/screen.xml").getroot()
        for control in screen.iter("Hmi.Screen.IOField"):
            a = control.find("AttributeList")
            self.assertEqual(int(a.findtext("FieldLength")), len(a.findtext("FormatPattern")))
        ids = [e.get("ID") for e in screen.iter() if "ID" in e.attrib]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(len(list(screen.iter("Hmi.Event.Event"))), 2)

    def test_unknown_event_binding_is_rejected_before_output(self):
        self.data["items"][2]["events"]["Press"][0]["parameters"]["Tag"] = "Missing"
        with self.assertRaisesRegex(ValueError, "Unknown HMI tags"):
            self.generate()
        self.assertFalse((self.root / "out/screen.xml").exists())

    def test_styles_native_margins_and_explicit_font_override(self):
        self.data["styles"] = {"primary": {"font_px": 16, "background": "63, 94, 120",
            "border_width": 1, "border_color": "198, 194, 184", "padding": 3}}
        self.data["items"][2].update(style="primary", font_size=14)
        self.generate()
        node = ET.parse(self.root / "out/screen.xml").find(".//Hmi.Screen.Button")
        self.assertEqual(node.findtext("AttributeList/TextAreaLeftMargin"), "3")
        self.assertEqual(node.findtext("AttributeList/BorderColor"), "198, 194, 184")
        self.assertEqual(node.findtext(".//Hmi.Globalization.FontItem/AttributeList/FontSize"), "14")
        self.assertEqual(len(list(node.iter("Hmi.Event.Event"))), 2)

    def test_styles_cannot_inject_control_semantics(self):
        self.data["styles"] = {"danger": {"enable_tag": "Command"}}
        with self.assertRaisesRegex(ValueError, "Non-presentation"):
            self.generate()
        self.assertFalse((self.root / "out/screen.xml").exists())

    def test_out_of_bounds_and_duplicate_names_rejected(self):
        self.data["items"][0]["x"] = 750
        with self.assertRaisesRegex(ValueError, "outside screen"):
            self.generate()
        self.data["items"][0]["x"] = 0
        self.data["items"][1]["name"] = "NameField"
        with self.assertRaisesRegex(ValueError, "Duplicate object names"):
            self.generate()

    def test_string_length_required(self):
        del self.data["tags"][1]["length"]
        with self.assertRaisesRegex(ValueError, "positive length"):
            self.generate()

    def test_basic_function_limit_rejected_before_output(self):
        self.data["screen"]["events"] = {"GenerateScreen": [
            {"function": "ResetBit", "parameters": {"Tag": "Command"}}
        ] * 17}
        with self.assertRaisesRegex(ValueError, "Basic limit is 16"):
            self.generate()
        self.assertFalse((self.root / "out/screen.xml").exists())

    def test_navigation_uses_native_parameter_names_and_screen_reference(self):
        self.data["items"][2]["events"] = {"Release": [{"function": "ActivateScreen",
            "parameters": {"Screen name": "Home", "Object number": 0}}]}
        result = self.generate()
        self.assertNotIn("Home", result["bindings"])
        screen = ET.parse(self.root / "out/screen.xml")
        params = screen.findall(".//Hmi.Event.FunctionListEntryParameter")
        self.assertEqual([p.findtext("AttributeList/Name") for p in params], ["Screen name", "Object number"])
        self.assertEqual(params[1].find("AttributeList/Value").get("Type"), "System.Int32")

    def test_invalid_system_function_parameters_rejected(self):
        self.data["items"][2]["events"] = {"Release": [{"function": "ActivateScreen",
            "parameters": {"ScreenName": "Home", "ObjectNumber": 0}}]}
        with self.assertRaisesRegex(ValueError, "Invalid parameters"):
            self.generate()

    def test_input_font_and_multiline_native_contract(self):
        self.data["items"][1].update(mode="InOutput", font_px=12, font_family="宋体")
        self.data["items"][2].update(text="First\nSecond", enabled=False)
        result = self.generate()
        doc = ET.parse(self.root / "out/screen.xml")
        fields = doc.findall(".//Hmi.Screen.IOField")
        self.assertEqual(fields[1].findtext("AttributeList/Mode"), "InOutput")
        self.assertEqual(fields[1].findtext(".//Hmi.Globalization.FontItem/AttributeList/FontSize"), "9")
        self.assertIn("PageField", result["input_fields"])
        button = doc.find(".//Hmi.Screen.Button")
        self.assertEqual(button.findtext("AttributeList/Enabled"), "false")
        self.assertEqual(button.find(".//p/br").tail, "Second")

    def test_visibility_range_and_disabled_input(self):
        self.data["items"][1].update(visible_tag="Page", visible_range=[2, 4], mode="InOutput", enabled=False)
        self.generate()
        doc = ET.parse(self.root / "out/screen.xml")
        a = doc.find(".//Hmi.Dynamic.VisibilityAnimation/AttributeList")
        self.assertEqual(a.findtext("RangeStart"), "2")
        self.assertEqual(a.findtext("RangeEnd"), "4")

    def test_symbolic_reference_precedes_object_list(self):
        self.data["prototype_path"] = str(Path(__file__).parent / "fixtures/classic_layout_controls_extended.xml")
        self.data["existing_text_lists"] = ["States"]
        self.data["items"] = [{"name": "State", "kind": "symbolic", "tag": "Page", "text_list": "States", "x": 0, "y": 0, "width": 200, "height": 30}]
        self.generate()
        node = ET.parse(self.root / "out/screen.xml").find(".//Hmi.Screen.SymbolicIOField")
        self.assertEqual([c.tag for c in node], ["AttributeList", "LinkList", "ObjectList"])
        self.assertEqual(node.findtext("LinkList/TextList/Name"), "States")

    def test_word_plc_type_maps_to_unsigned_hmi_representation(self):
        self.data["tags"].append({"name": "Code", "type": "Word", "plc_tag": "Data.Code"})
        self.generate()
        node = ET.parse(self.root / "out/tags.xml").getroot()[-1]
        self.assertEqual(node.findtext("LinkList/DataType/Name"), "Word")
        self.assertEqual(node.findtext("LinkList/HmiDataType/Name"), "UInt")

    def test_native_real_coding_and_byte_representation(self):
        self.data["tags"] += [{"name": "Position", "type": "Real", "plc_tag": "Data.Position"},
                              {"name": "Model", "type": "Byte", "plc_tag": "Data.Model"}]
        self.generate()
        nodes = {n.findtext("AttributeList/Name"): n for n in
                 ET.parse(self.root / "out/tags.xml").getroot().findall("Hmi.Tag.Tag")}
        self.assertEqual(nodes["Position"].findtext("AttributeList/Coding"), "IEEE754Float")
        self.assertEqual(nodes["Position"].findtext("LinkList/HmiDataType/Name"), "Real")
        self.assertEqual(nodes["Model"].findtext("LinkList/DataType/Name"), "Byte")
        self.assertEqual(nodes["Model"].findtext("LinkList/HmiDataType/Name"), "USInt")

    def test_plc_string_uses_native_wstring_representation(self):
        self.data["tags"].append({"name": "ModelName", "type": "String", "length": 20, "plc_tag": "Data.Name"})
        self.generate()
        node = ET.parse(self.root / "out/tags.xml").getroot()[-1]
        self.assertEqual(node.findtext("LinkList/DataType/Name"), "String")
        self.assertEqual(node.findtext("LinkList/HmiDataType/Name"), "WString")
        self.assertEqual(node.findtext("AttributeList/Length"), "20")

    def test_rectangle_has_native_shape_attributes_and_no_text(self):
        self.data["items"] = [{"name": "StatusBackground", "kind": "rectangle",
            "x": 10, "y": 20, "width": 120, "height": 24,
            "visible_tag": "Page", "visible_range": [2, 4]}]
        self.generate()
        doc = ET.parse(self.root / "out/screen.xml")
        node = doc.find(".//Hmi.Screen.Rectangle")
        self.assertIsNotNone(node)
        self.assertEqual(node.findtext("AttributeList/BackFillStyle"), "Solid")
        self.assertEqual(node.findtext("AttributeList/TabIndex"), "-1")
        self.assertIsNone(node.find("AttributeList/ForeColor"))
        self.assertIsNone(node.find(".//Hmi.Globalization.Text"))
        self.assertEqual(node.findtext(".//Hmi.Dynamic.VisibilityAnimation/AttributeList/RangeStart"), "2")

    def test_batch_references_and_global_ids(self):
        p = {"screen": self.data.pop("screen"), "items": self.data.pop("items")}
        q = {"screen": {**p["screen"], "name": "Second", "number": 11}, "items": []}
        self.data["pages"] = [p, q]
        result = self.generate()
        self.assertEqual(result["screen_count"], 2)
        doc = ET.parse(self.root / "out/screens.xml")
        ids = [e.get("ID") for e in doc.iter() if "ID" in e.attrib]
        self.assertEqual(len(ids), len(set(ids)))

    def test_fractional_native_font_rejected(self):
        self.data["items"][0]["font_size"] = 9.75
        with self.assertRaisesRegex(ValueError, "Invalid font size"):
            self.generate()

    def test_suite_groups_complete_native_tag_tables(self):
        p = {"screen": self.data.pop("screen"), "items": self.data.pop("items")}
        self.data["pages"] = [p]
        for i, tag in enumerate(self.data["tags"]):
            tag["table"] = "00_System" if i == 0 else "30_Cylinder"
        result = self.generate()
        self.assertEqual(len(result["tag_tables"]), 2)
        names = []
        for report in result["tag_tables"]:
            doc = ET.parse(self.root / "out" / report["file"])
            table = doc.find("Hmi.Tag.TagTable")
            self.assertEqual(table.findtext("AttributeList/Name"), report["name"])
            for node in table.findall("ObjectList/Hmi.Tag.Tag"):
                self.assertEqual(node.get("CompositionName"), "Tags")
                names.append(node.findtext("AttributeList/Name"))
        self.assertCountEqual(names, [t["name"] for t in self.data["tags"]])

    def test_bad_navigation_does_not_publish_screen(self):
        self.data["existing_screens"] = ["Manual"]
        self.data["items"][2]["events"] = {"Release": [{"function": "ActivateScreen", "parameters": {"Screen name": "Missing", "Object number": 0}}]}
        with self.assertRaisesRegex(ValueError, "Unknown navigation"):
            self.generate()
        self.assertFalse((self.root / "out/screen.xml").exists())

    def test_readback_detects_geometry_binding_and_action_loss(self):
        self.generate()
        expected = self.root / "out/screen.xml"
        actual = self.root / "actual.xml"
        for path, value in [(".//Hmi.Screen.Button/AttributeList/Left", "99"),
                            (".//Tag/Name", "WrongTag"),
                            (".//Hmi.Event.FunctionListEntry/AttributeList/Name", "WrongFunction")]:
            with self.subTest(path=path):
                tree = ET.parse(expected)
                tree.find(path).text = value
                tree.write(actual)
                self.assertFalse(compare_screen_xml(expected, actual)["verified"])
        tree = ET.parse(expected)
        for node in tree.iter():
            if "ID" in node.attrib:
                node.set("ID", "native-" + node.get("ID"))
            if node.tag == "TabIndex":
                node.text = "999"
        tree.write(actual)
        self.assertTrue(compare_screen_xml(expected, actual)["verified"])

    def test_readback_checks_function_order(self):
        self.data["items"][2]["events"]["Press"].append(
            {"function": "ResetBit", "parameters": {"Tag": "Command"}})
        self.generate()
        expected = self.root / "out/screen.xml"
        tree = ET.parse(expected)
        entries = tree.find(".//Hmi.Event.FunctionListEventHandler/ObjectList")
        entries[:] = list(reversed(list(entries)))
        actual = self.root / "actual.xml"
        tree.write(actual)
        self.assertFalse(compare_screen_xml(expected, actual)["verified"])

    def test_readback_resolves_native_local_screen_reference(self):
        self.data["items"][2]["events"] = {"Release": [{"function": "ActivateScreen",
            "parameters": {"Screen name": "Manual", "Object number": 0}}]}
        self.generate()
        expected = self.root / "out/screen.xml"
        tree = ET.parse(expected)
        screen = tree.find("Hmi.Screen.Screen")
        ref = tree.find(".//Hmi.Event.FunctionListEntryParameter/LinkList/Value")
        ref.set("TargetID", "#" + screen.get("ID"))
        ref.remove(ref.find("Name"))
        actual = self.root / "actual.xml"
        tree.write(actual)
        self.assertTrue(compare_screen_xml(expected, actual)["verified"])


if __name__ == "__main__":
    unittest.main()
