"""Create-only V20 LAD imports on the existing serialized Openness connection."""
from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile

from .graph import inspect, parse, require
from .local import compare, read_bytes, sha, xsd_check


def _key(path):
    return path.replace("/", "\\").lstrip("\\").casefold()


def _path(root, rel, plc):
    normalized = rel.replace("/", "\\").removeprefix("\\")
    parts = normalized.split("\\")
    require(len(parts) >= 3 and parts[0] in {"PLC", plc}
            and parts[1] in {"程序块", "Program blocks", "Blocks"}
            and parts[-1].lower().endswith(".xml"), f"expected a block XML under PLC or {plc}: {rel}")
    for part in parts:
        require(part and part == part.strip() and not part.endswith(".")
                and not any(c in part for c in ':*?"<>|')
                and not (os.path.isreserved(part) if hasattr(os.path, "isreserved") else Path(part).is_reserved()),
                f"invalid path segment {part!r}")
    path = root.joinpath(*parts)
    require(path.resolve(strict=True) == path and path.is_file(), f"unexpected path redirection: {rel}")
    return path, parts[2:-1]


def _inventory(group):
    for block in group.Blocks:
        yield str(block.Name).casefold(), (type(block).__name__.upper(), int(block.Number))
    for child in group.Groups:
        yield from _inventory(child)


def _import_one(group, path):
    from Siemens.Engineering import ImportOptions
    from System.IO import FileInfo
    block, = group.Blocks.Import(FileInfo(str(path)), getattr(ImportOptions, "None"))
    return block


def _export(block, path):
    from Siemens.Engineering import ExportOptions
    from System.IO import FileInfo
    block.Export(FileInfo(str(path)), getattr(ExportOptions, "None"))
    return read_bytes(path)


class NewBlockBatch:
    def __init__(self, service, root, report):
        self.service = service
        self.vci = service._vci
        self.root = root
        self.report = report
        self.workspace = report["workspace_name"]
        self.paths = report["relative_paths"]
        self.items = []
        self.plc = str(service._project_svc._ensure_plc().Name)
        self.project = str(service._project().Path.FullName)

    def _target(self):
        svc = self.service
        plc = svc._project_svc._ensure_plc()
        state = svc.manager.online_status()
        require(str(svc.manager.connected_version).upper().removeprefix("V") in {"20", "20.0"}
                and str(svc._project().Path.FullName) == self.project and str(plc.Name) == self.plc
                and state.get("online_state") == "Offline" and state.get("plc_name") == self.plc,
                "expected the same offline V20 PLC and project")
        return plc

    def _available(self, *, before_import):
        plc = self._target()
        scope = self.vci._existing_scope(self.workspace, self.root, self.paths)
        require(scope, "expected an existing workspace with matching RootPath")
        ws = scope[1]
        mappings = self.vci._workspace_mapping_collection(ws)
        require(mappings is not None and callable(getattr(mappings, "Create", None)),
                "workspace does not support mapping creation")
        selected = {_key(p) for p in self.paths}
        for mapping in self.vci._workspace_sync_collection(ws):
            rel = self.vci._relative_workspace_path(mapping)
            require(rel and _key(rel) not in selected, f"existing or unresolved mapping: {rel}")
        if before_import:
            names, numbers = set(), set()
            for name, number in _inventory(plc.BlockGroup):
                names.add(name)
                numbers.add(number)
            for item in self.items:
                b = item["decoded"]
                key = b["kind"], b["number"]
                require(b["name"].casefold() not in names and key not in numbers,
                        f"duplicate or existing block: {b['name']} {key[0]}{key[1]}")
                names.add(b["name"].casefold())
                numbers.add(key)
        return plc.BlockGroup, mappings

    def _unchanged(self):
        for item in self.items:
            path, _ = _path(self.root, item["rel"], self.plc)
            require(read_bytes(path) == item["raw"], f"workspace changed: {item['rel']}")

    def plan(self, expected_digest, backup):
        self._target()
        plan = self.report["plan_items"] = []
        for rel in self.paths:
            path, folders = _path(self.root, rel, self.plc)
            raw = read_bytes(path)
            doc = parse(raw)
            b = inspect(doc)
            require(b["name"] == path.stem, f"name does not match {rel}")
            require(b["options"].get("AutoNumber") == "false"
                    and not b["options"].get("Namespace"), "import needs fixed numbering and no namespace")
            xsd = xsd_check(doc, required=True)
            plan.append(dict(path=rel, name=b["name"], kind=b["kind"], number=b["number"],
                             networks=len(b["networks"]), status="would_create", xsd=xsd, digest=sha(raw)))
            self.items.append(dict(rel=rel, folders=folders, decoded=b, raw=raw))
        self._available(before_import=True)
        self._unchanged()
        digest = sha(json.dumps(["create_blocks", self.project, self.plc, self.workspace,
                                 str(self.root), backup, plan]).encode())
        self.report.update(create_blocks=True, digest=digest, plc=self.plc, project=self.project)
        require(not expected_digest or digest == expected_digest, "reviewed target, files or options changed")

    def apply(self):
        report = self.report
        tx_info = report["transaction"] = {"used": True, "committed": None}
        try:
            with tempfile.TemporaryDirectory(prefix="superplc-lad-") as tmp:
                with self.service.exclusive_transaction(f"import {len(self.items)} LAD block(s)") as tx:
                    try:
                        root, _ = self._available(before_import=True)
                        self._unchanged()
                        for i, item in enumerate(self.items):
                            group = root
                            for folder in item["folders"]:
                                found = group.Groups.Find(folder)
                                group = found if found is not None else group.Groups.Create(folder)
                            path = Path(tmp) / f"{i}.xml"
                            path.write_bytes(item["raw"])
                            obj = _import_one(group, path)
                            b = item["decoded"]
                            require(str(obj.Name) == b["name"] and int(obj.Number) == b["number"]
                                    and type(obj).__name__.upper() == b["kind"]
                                    and str(obj.ProgrammingLanguage) == "LAD", "unexpected import identity")
                            item["block"] = obj
                        self._target()
                        self._unchanged()
                        tx["commit"] = True
                    except Exception as exc:
                        tx["commit"] = False
                        report["error"] = str(exc)
            tx_info["committed"] = tx["commit"]
            if not tx["commit"]:
                report.update(status="rolled_back", changed=0)
                return False
        except Exception as exc:
            report.update(status="changed_unverified", error=f"Import transaction outcome unknown: {exc}")
            return False
        report.update(changed=len(self.items), created=[i["decoded"]["name"] for i in self.items])
        return True

    def verify_and_map(self):
        # Compilation must be outside the import transaction. Verify every native
        # export before creating any mapping or initializing a new status.
        report = self.report
        report["readback"] = []
        report["mapped"] = []
        with tempfile.TemporaryDirectory(prefix="superplc-verify-") as tmp:
            with self.service.exclusive_transaction("verify imported LAD", use_transaction=False):
                _, mappings = self._available(before_import=False)
                self._unchanged()
                for i, item in enumerate(self.items):
                    actual = _export(item["block"], Path(tmp) / f"{i}.xml")
                    result = compare(item["decoded"], inspect(parse(actual)))
                    report["readback"].append(dict(path=item["rel"], **result))
                    require(result["equal"], f"LAD readback differs: {item['rel']}")
                self._unchanged()
                for item in self.items:
                    rel = self.vci._normalize_relative_workspace_path(item["rel"])
                    mapping = mappings.Create(rel, item["block"])
                    require(_key(self.vci._relative_workspace_path(mapping)) == _key(rel),
                            f"unexpected mapping path: {rel}")
                    report["mapped"].append(rel)
                    ok, svc, error = self.vci._get_individual_status_service(mapping)
                    require(ok and svc is not None, error or "mapping status unavailable")
                    state = self.vci._compare_status_payload(svc)
                    if (state.get("ok") and state.get("compare_state") == "Unknown"
                            and state.get("compare_details") == "None"):
                        self._unchanged()
                        svc.InitializeStatus()
                        state = self.vci._compare_status_payload(svc)
                    require(state.get("ok") and self.vci._compare_is_equal(state),
                            f"unexpected mapping state for {rel}: {state}")
                self._target()
                self._unchanged()
