# Classic HMI layout styles and folder organization

## Reusable offline presentation styles

Layout JSON accepts a `styles` object and an item-level `style` name. Item values override style values. Styles can only supply font, colors, border, alignment and padding; bindings, enable conditions and actions must remain explicit on each item.

`border_color` writes the native `BorderColor` with a solid edge. Integer `padding` writes the prototype's native margin fields (`TextArea*Margin` for buttons, `*Margin` for text and IO). Font values remain integer native points. HTML and static renders are layout checks, not proof of Runtime font metrics or dynamic text wrapping.

## Folder organization (MCP restart required to load new schemas)

`superplc_hmi_organize_folders(kind="screens", paths=["Diagnostics/IO"], dry_run=true)` inventories relative paths and previews missing folders. With `dry_run=false` it creates parents first and saves each folder. `kind="tags"` inventories/creates tag folders. It does not create tag tables, move tags or delete anything.

Paths are relative to the native root. Empty string means root. Traversal, rooted paths, empty segments and ambiguous paths are rejected. `superplc_hmi_import_screen(screen_folder_name=...)` now requires an exact existing path; a missing folder never silently falls back to root.

`superplc_hmi_replace_screen` accepts optional `target_folder_path`. Omitted preserves the current folder; empty string explicitly selects the root. The target must already exist. The tool keeps its single-screen preview, new backup file, pre-delete save, name/number checks, destination readback and post-import save. On import failure it attempts to restore a missing screen to the original folder. It is not a transaction: if a partially imported object exists or the session is disposed, manual recovery can be necessary.

Before applying relocation, export/backup the screen and inspect all references. After each move, export/compare full screen contents, check incoming navigation references, then compile/save. Validate one sample in the intended TIA/device version before a batch. Unit tests use fakes; native folder relocation has not yet been exercised in this session.

Tag migration is not implemented by these tools. Cross-table same-name import remains rejected. Default-table cleanup must first validate a single tag move and its external references. Equal PLC symbols are not sufficient evidence for merging two HMI tags; tag events, limits, scaling, alarms, recipes and scheduled tasks also matter.
