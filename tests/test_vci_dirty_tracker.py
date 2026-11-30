from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.tia_vci_service import TiaVciService
from src.vci_dirty_tracker import DirtyTracker, normalize_rel, scan_workspace, synced_paths

A = "\\PLC_OP30\\程序块\\A.scl"
B = "\\PLC_OP30\\PLC 变量\\B.xml"


class TrackerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self._write(A, "a1")
        self._write(B, "<b/>")
        self._write("\\backups\\old\\A.scl", "ignored")
        self._write("\\reports\\x.xml", "<ignored/>")
        self._write("\\PLC_OP30\\readme.txt", "not tracked")
        self._write("\\Vci.db", "tia internal")
        self.t = DirtyTracker(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def _write(self, rel, text):
        p = self.root / rel.lstrip("\\")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return p

    def test_scan_scope(self):
        rels = sorted(v["rel"] for v in scan_workspace(self.root).values())
        self.assertEqual(rels, sorted([A, B]))

    def test_no_baseline_means_fallback(self):
        d = self.t.diff()
        self.assertFalse(d["baseline"])
        self.assertIn("hint", d)

    def test_clean_change_add_remove(self):
        self.t.record([A, B])
        self.assertEqual(self.t.diff()["dirty"], [])
        self._write(A, "a2")
        c = "\\PLC_OP30\\程序块\\C.scl"
        self._write(c, "new")
        (self.root / B.lstrip("\\")).unlink()
        d = self.t.diff()
        self.assertEqual(d["changed"], [A])
        self.assertEqual(d["added"], [c])
        self.assertEqual(d["removed"], [B])
        self.assertEqual(sorted(d["dirty"]), sorted([A, c]))

    def test_touch_only_is_clean_and_remembered(self):
        self.t.record([A])
        p = self.root / A.lstrip("\\")
        st = p.stat()
        os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
        d = self.t.diff()
        self.assertNotIn(A, d["dirty"])
        self.assertEqual(d["touched_only"], 1)
        self.assertEqual(self.t.diff()["touched_only"], 0)  # mtime refreshed in baseline

    def test_same_size_content_change_detected(self):
        self.t.record([A])
        p = self.root / A.lstrip("\\")
        st = p.stat()
        p.write_text("a9", encoding="utf-8")  # same length
        # NTFS keeps mtime in 100 ns ticks; any real save moves it far more than 1 ms.
        os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
        self.assertEqual(self.t.diff()["changed"], [A])

    def test_foreign_baseline_rejected(self):
        self.t.record([A])
        data = json.loads(self.t.path.read_text(encoding="utf-8"))
        data["root"] = r"D:\elsewhere\OP20\Vci"
        self.t.path.write_text(json.dumps(data), encoding="utf-8")
        self.assertFalse(self.t.diff()["baseline"])

    def test_record_missing_file_drops_entry_and_forget(self):
        self.t.record([A, B])
        (self.root / B.lstrip("\\")).unlink()
        self.t.record([B])
        self.assertNotIn(normalize_rel(B).casefold(), self.t.load()["files"])
        self.t.forget([A])
        self.assertEqual(self.t.load()["files"], {})

    def test_synced_paths_rules(self):
        items = [
            {"path": A, "status": "up_to_date", "classification": "equal"},
            {"path": B, "status": "pushed", "classification": "changed"},
            {"path": "\\X.scl", "status": "blocked", "classification": "invalid_scl_encoding"},
        ]
        self.assertEqual(synced_paths(items, {"up_to_date"}), [A])
        self.assertEqual(synced_paths(items, {"up_to_date", "pushed"}), [A, B])


class _NoTiaVci(TiaVciService):
    """push_workspace_all must return before touching TIA when nothing is dirty."""

    def ensure_workspace(self, *a, **k):
        raise AssertionError("TIA must not be touched when nothing changed")


class PushAutoDetectTests(unittest.TestCase):
    def test_nothing_to_push_skips_tia(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            f = root / "PLC_OP30" / "A.scl"
            f.parent.mkdir(parents=True)
            f.write_text("x", encoding="utf-8")
            DirtyTracker(root).record([A.replace("程序块\\", "")])
            svc = _NoTiaVci(manager=None)
            svc._resolve_local_path = lambda p: Path(p)
            result = svc.push_workspace_all("Workspace_1", str(root), auto_detect=True)
            self.assertEqual(result["status"], "nothing_to_push")


if __name__ == "__main__":
    unittest.main()
