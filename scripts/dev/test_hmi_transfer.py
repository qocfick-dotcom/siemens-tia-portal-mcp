import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.device_guard import Blocked
from src.hmi_transfer_service import HmiTransferService


class HmiTransferServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.bin_dir = self.root / "bin"
        self.bin_dir.mkdir()
        for name in HmiTransferService.REQUIRED_DLLS:
            (self.bin_dir / name).write_bytes(b"test")
        self.context = {
            "connected": True,
            "tia_version": "18.0",
            "hmi_kind": "classic",
            "device_name": "KTP900 Basic",
            "software_name": "HMI_RT",
            "type_identifier": "KTP900",
        }
        self.compile_result = {"success": True, "error_count": 0}
        self.env = patch.dict(
            os.environ,
            {"SUPERPLC_TIA_V18_BIN": str(self.bin_dir), "SUPERPLC_HMI_TRANSFER_HELPER": ""},
            clear=False,
        )
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.temp.cleanup()

    def service(self):
        return HmiTransferService(
            lambda: dict(self.context),
            lambda **_: dict(self.compile_result),
            data_dir=str(self.root / "data"),
        )

    def test_preview_is_fail_closed_without_helper(self):
        os.environ.pop("SUPERPLC_HMI_TRANSFER_HELPER", None)
        service = self.service()
        caps = service.capabilities()
        self.assertFalse(caps["apply_ready"])
        preview = service.preview(target_ip="192.0.2.10")
        self.assertEqual([], preview["blockers"])
        self.assertFalse(preview["can_apply"])
        with self.assertRaisesRegex(RuntimeError, "helper is not ready"):
            service.apply(
                transfer_token=preview["transfer_token"],
                confirmation=HmiTransferService.CONFIRMATION,
            )

    def test_invalid_ip_and_confirmation_are_rejected(self):
        service = self.service()
        with self.assertRaisesRegex(ValueError, "IPv4"):
            service.preview(target_ip="panel.local")
        preview = service.preview(target_ip="192.0.2.10")
        with self.assertRaisesRegex(RuntimeError, "TRANSFER_TO_KTP900"):
            service.apply(
                transfer_token=preview["transfer_token"],
                confirmation="yes",
            )

    @patch("src.hmi_transfer_service.subprocess.Popen")
    @patch("src.device_guard._backend")
    def test_configured_executable_launches_as_background_job(self, backend, launch):
        helper = self.bin_dir / "inert-helper.test"
        helper.write_bytes(b"inert")
        os.environ["SUPERPLC_HMI_TRANSFER_HELPER"] = str(helper)
        service = self.service()
        owner = backend.return_value
        owner.require_owner.side_effect = PermissionError("owner denied")
        denied = service.preview(target_ip="192.0.2.10")
        with self.assertRaisesRegex(Blocked, "owner denied"):
            service.apply(transfer_token=denied["transfer_token"], confirmation=HmiTransferService.CONFIRMATION)
        launch.assert_not_called()
        owner.finish.assert_not_called()

        owner.require_owner.side_effect = None
        owner.require_owner.return_value = "local-panel"
        launch.return_value.pid = 123
        launch.return_value.poll.side_effect = [None, 0]
        preview = service.preview(target_ip="192.0.2.10")
        self.assertTrue(preview["can_apply"])
        started = service.apply(
            transfer_token=preview["transfer_token"],
            confirmation=HmiTransferService.CONFIRMATION,
        )
        self.assertTrue(service.status(started["job_id"])["running"])
        status = service.status(started["job_id"])
        self.assertFalse(status["running"])
        self.assertEqual(status["return_code"], 0)
        self.assertEqual(started["owner_event"], "local-panel")
        owner.finish.assert_called_once_with("local-panel", "accepted_unverified",
                                            {"tool": "superplc_hmi_transfer_apply", "job_id": started["job_id"]})
        with self.assertRaisesRegex(RuntimeError, "already used"):
            service.apply(transfer_token=preview["transfer_token"], confirmation=HmiTransferService.CONFIRMATION)
        launch.assert_called_once()
        self.assertEqual(launch.call_args.args[0][0], str(helper))
        self.assertFalse(launch.call_args.kwargs["shell"])
        service.close()


if __name__ == "__main__":
    unittest.main()
