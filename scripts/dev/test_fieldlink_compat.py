"""Offline checks with a local Skydive FieldLink checkout. No QQ or device traffic."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


@unittest.skipUnless(__name__ == "__main__", "Run this script with the FieldLink checkout path")
class FieldLinkTests(unittest.TestCase):
    def test_reviewed_vci_sync(self):
        from policy import Review
        from test_engineering_ext import _ExtMgr, _FakeVci, TiaEngineeringExtService

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            source = root / "PLC/A.scl"
            source.parent.mkdir()
            source.write_bytes(b'FUNCTION "A" : Void\n// demo\nEND_FUNCTION\n')
            binding = dict(path=str(root / "Demo.ap20"), plc="PLC", pid=101)
            tool = "superplc_change_transaction"
            args = dict(workspace_name="WS", local_path=str(root), relative_paths=[r"\PLC\A.scl"],
                        compile=True, dry_run=True)
            vci = _FakeVci()
            service = TiaEngineeringExtService(_ExtMgr(vci))
            review = Review(root)
            review.observe(dict(tool="superplc_status"), {}, binding, True)
            plan = service.change_transaction(**args)
            self.assertEqual(plan["status"], "dry_run_ok")
            review.observe(dict(tool=tool, arguments=args), plan, binding, True)
            apply = dict(args, dry_run=False, confirmation=plan["required_confirmation"])
            self.assertFalse(review.matches(tool, apply))
            review.observe(dict(tool="superplc_online_status"),
                           dict(online_state="Offline", plc_name="PLC"), binding, True)
            self.assertTrue(review.matches(tool, apply))
            original = source.read_bytes()
            source.write_bytes(original.replace(b"demo", b"other"))
            self.assertFalse(review.matches(tool, apply))
            source.write_bytes(original)
            self.assertTrue(review.matches(tool, apply))
            result = service.change_transaction(**apply)
            self.assertEqual(result["status"], "applied")
            self.assertTrue(result["post_compare"]["verified"])
            self.assertEqual((service.manager.compiled, vci.saved), (1, 1))

    @patch("src.device_guard._backend")
    def test_s7_read_and_reviewed_write(self, backend):
        from src.device_guard import Blocked
        from policy import DIRECT, card, classify
        from test_s7_runtime import FakeTransport, S7RuntimeService

        transport = FakeTransport()
        service = S7RuntimeService(lambda: transport)
        self.addCleanup(service.close)
        target = "M100.0"
        service.connect("192.0.2.1", write_allowlist=[dict(address=target, data_type="Bool")])
        self.assertIn("superplc_s7_read", DIRECT["superplc"])
        self.assertIs(service.read(target)["value"], False)
        preview = service.write_preview(target, True)
        self.assertEqual(transport.write_calls, [])
        name = "superplc_s7_write_apply"
        args = dict(token=preview["token"], confirmation="WRITE_S7_VALUE")
        self.assertNotIn(name, DIRECT["superplc"])
        request = dict(serverName="superplc", _meta=dict(codex_approval_kind="mcp_tool_call",
                                                      tool_name=name, tool_params=args))
        pending = {1: ("superplc", name, args)}
        self.assertEqual(classify(request, pending, Path.cwd(), set())[0], "qq")
        text = card("superplc", name, args, Path.cwd(), None)
        self.assertNotIn(args["token"], text)
        self.assertNotIn(args["confirmation"], text)
        # Simulate an approved call on the memory transport only.
        owner = backend.return_value
        owner.require_owner.return_value = "fieldlink-test"
        self.assertTrue(service.write_apply(**args)["verified"])
        self.assertIs(service.read(target)["value"], True)
        with self.assertRaisesRegex(Blocked, "already used"):
            service.write_apply(**args)
        owner.require_owner.assert_called_once()
        owner.finish.assert_called_once_with("fieldlink-test", "verified",
                                            {"tool": name, "readback": True})
        self.assertEqual(len(transport.write_calls), 1)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Usage: python test_fieldlink_compat.py <skydive-fieldlink checkout>")
    source = Path(sys.argv.pop()).resolve() / "fieldlink/src"
    if not (source / "policy.py").is_file():
        raise SystemExit("Expected fieldlink/src/policy.py in the specified checkout")
    root = Path(__file__).resolve().parents[2]
    sys.path[:0] = [str(root), str(root / "tests"), str(root / "scripts/dev"), str(source)]
    unittest.main(verbosity=2)
