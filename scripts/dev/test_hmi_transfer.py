import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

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
            {"SUPERPLC_TIA_V18_BIN": str(self.bin_dir)},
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
        preview = service.preview(target_ip="192.168.0.10")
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
        preview = service.preview(target_ip="192.168.0.10")
        with self.assertRaisesRegex(RuntimeError, "TRANSFER_TO_KTP900"):
            service.apply(
                transfer_token=preview["transfer_token"],
                confirmation="yes",
            )

    def test_configured_executable_launches_as_background_job(self):
        os.environ["SUPERPLC_HMI_TRANSFER_HELPER"] = sys.executable
        service = self.service()
        preview = service.preview(target_ip="192.168.0.10")
        self.assertTrue(preview["can_apply"])
        started = service.apply(
            transfer_token=preview["transfer_token"],
            confirmation=HmiTransferService.CONFIRMATION,
        )
        status = service.status(started["job_id"])
        for _ in range(50):
            if not status["running"]:
                break
            time.sleep(0.02)
            status = service.status(started["job_id"])
        self.assertFalse(status["running"])
        self.assertIsNotNone(status["return_code"])
        service.close()


if __name__ == "__main__":
    unittest.main()
