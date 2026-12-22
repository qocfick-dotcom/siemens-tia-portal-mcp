# Classic HMI layout development

The layout pipeline generates editable native Simatic ML controls. The HTML file is a static design preview, not a WinCC runtime or a communication test.

## Tools

| Tool | Scope |
|---|---|
| `superplc_hmi_generate_layout` | Offline JSON → screen XML, tag XML, HTML preview and binding audit |
| `superplc_hmi_replace_screen` | Preview by default; export backup, save baseline, Delete+Import, read back and save |
| `superplc_hmi_save_project` | Save without closing the attached engineering project |
| `superplc_hmi_export_connection` | Export an existing **nonintegrated** Classic connection |
| `superplc_hmi_import_connection` | Preview/import a supplied nonintegrated connection XML |

Integrated HMI connections are not exposed by the Classic connection export API. An empty `Connections` collection does not prove that the HMI lacks a PLC connection. The new connection tools do not manufacture a connection without a valid source XML.

## Layout format

Use absolute `layout_path`, `output_directory` and `prototype_path`. Supply a native prototype export containing a TextField, Button and IOField.

```json
{
  "prototype_path": "C:/HmiWork/controls.xml",
  "connection_name": "Connection_1",
  "screen": {"name": "Manual", "number": 10, "width": 800, "height": 480},
  "tags": [{"name": "ManualCommand", "type": "Bool", "plc_tag": "Data.Command"}],
  "items": [{
    "name": "Move", "kind": "button", "text": "Move",
    "x": 20, "y": 60, "width": 180, "height": 50,
    "events": {
      "Press": [{"function": "SetBit", "parameters": {"Tag": "ManualCommand"}}],
      "Release": [{"function": "ResetBit", "parameters": {"Tag": "ManualCommand"}}]
    }
  }]
}
```

Supported controls: `text`, `button`, `io`, `symbolic`, `rectangle`. IO modes are `Output` (default), `Input`, and native spelling `InOutput`. Input does not imply range validation: enforce and verify limits separately before commissioning. `enabled=false` disables a control. Dynamic properties: `tag`, `visible_tag`, `enable_tag`, `color_tag`; visibility/enabling accept inclusive `visible_range` / `enable_range`. Layouts can declare `existing_tags` for already imported variables. Screen events use `screen.events`.

Use `rectangle` for solid backgrounds instead of empty text fields. The native shape uses `BackFillStyle=Solid`, `EdgeStyle=Solid`, zero round-corner dimensions and `TabIndex=-1`; it has no text/font properties. Verified by native import, export and compilation on V20 / KTP900 Basic V17. Seven empty-text warnings disappeared in the first screen without new errors.

`font_size` remains an integer native point size; `font_px` converts CSS pixels to the nearest integer point (13px becomes 10pt). `font_family` can be set per document or item. Actual panel font metrics must still be checked. Newline text generates native `br` elements. Symbolic fields require a native `SymbolicIOField` prototype, `text_list`, and its name in `existing_text_lists`.

An internal HMI tag uses `internal=true` and no `plc_tag`. External tags require `plc_tag` and `connection_name`. `hmi_type` distinguishes native HMI representation from PLC datatype. Defaults: Byte→USInt, Word→UInt, DWord→UDInt, String→WString. Real requires explicit `Coding=IEEE754Float`: omitting Coding can still trigger the read-only Coding import error. Byte, Word, String and Real mappings were imported and exported on V20/KTP900 Basic V17; the PLC type remains unchanged.

For purpose-separated tag tables, put `table` on every tag in a suite. Output includes one complete `Hmi.Tag.TagTable` XML per table plus `tag-tables.json`. `superplc_hmi_import_tag_table` accepts either this complete table XML through `TagTables.Import` (creates a missing table), or legacy flat tag XML through an existing table's `Tags.Import`. Chinese table names are supported and verified. A name conflict with a different existing table is rejected before import. Save each successful table and compare the exported PLC symbol, both types, string length and float coding; imports are not atomic.

## Batch format and offline CLI

The same entry point accepts `pages`, with each page containing `screen` and `items`. Common tags, prototype, font and connection stay at the document root. Optional `text_lists` contain `{name, entries:[{value,text}]}`. Navigation must resolve inside the batch or `existing_screens`.

`python -m src.hmi.layout <absolute-layout.json> <absolute-output-directory>` runs the identical offline module without creating an Openness session. Use it while a running MCP still has an older Python module loaded; restart MCP to load upgrades into the tool. Never confuse editing disk source with updating a live process.

Batch output includes `screens.xml`, `tags.xml`, `text-lists.xml`, individual page XML/previews and `suite-audit.json`. All page validation completes in a temporary directory before output publication. The files are not a transactional TIA import: inspect the actual project after any failure, and import only missing or explicitly replaced objects.

Native evidence (V20, KTP900 Basic V17): multi-screen XML resolves reciprocal screen references in one import; integer point fonts, `InOutput`, multiline text, and symbolic text-list bindings import successfully. The symbolic control's `LinkList` MUST precede `ObjectList`; the wrong order can silently discard the text-list binding. Always export/read back rather than relying only on import success.

Supported functions and exact native parameter names:

- `SetBit`, `ResetBit`: `Tag`.
- `SetTag`: `Tag`, `Value`.
- `ActivateScreen`: `Screen name`, `Object number` (normally 0).

Navigation uses a screen open-link, not a tag binding. The target screen must exist before import. `ActivateScreenByNumber` is not supported by this generator.

## Constraints verified with TIA V20 / KTP900 Basic V17

- Each Basic event list has at most 16 functions. The generator rejects longer lists before producing output.
- Fixed-size tag types derive Length from DataType; do not force Int to Length 1. String/WString require a positive explicit character length.
- String IO fields use one `?` per character in FormatPattern. FieldLength must match the format.
- Duplicate objects/tags, out-of-bounds geometry, unknown tag bindings and unsupported function parameters are rejected.
- Classic screens do not expose a public `Number` property. Replacement checks the number through a native XML export.
- Replacement requires one existing screen with the same name and number, a new backup file path, and preserves its folder. It saves before deletion and after success. A failed import attempts restoration only when the screen is absent; a disposed TIA session may prevent restoration. Use the exported backup or the saved baseline. Replacement is **not atomic**.

## Engineering workflow

1. Attach the intended project and Classic HMI. Serialize all operations for its TIA PID.
2. Generate and inspect the artifacts. Import missing tags before their screen.
3. Immediately require authoritative online state `Offline` before a write.
4. For an existing screen, inspect replacement with `dry_run=true`; apply only within user-authorized scope.
5. Compile, save, export the native screen/tags and compare bindings, events and geometry. Archive successful milestones.
6. Separately verify navigation, connection loss, mode changes, paging and real PLC command semantics in an isolated runtime test. Compiler success is not equipment acceptance.

`src.hmi.readback.compare_screen_xml(expected_path, actual_path)` checks authored geometry, text, fonts, references, animation ranges and ordered event functions against an exported screen. It permits additional native defaults, normalizes local ID references, and ignores regenerated IDs/TabIndex. It rejects lost controls, bindings and reordered actions. Run it on every generated page; a successful import alone can miss silently dropped text-list links.

`online_status` reads only `OnlineProvider.State`; optional communication configuration is queried by the dedicated configuration tool. The offline guard never infers Offline from a failed query.

Regression command: `python -m unittest tests.test_hmi_layout tests.test_hmi_replace_screen tests.test_mcp_regressions`.
