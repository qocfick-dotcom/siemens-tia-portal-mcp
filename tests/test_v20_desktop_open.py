"""No real Portal, file association, PLC or broker is used."""
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock, patch

from src.tia_project_lifecycle_service import TiaProjectLifecycleService


class DesktopOpen(TestCase):
    def setUp(self):
        self.path = Path("D:/Work Cell/Cell.ap20")
        self.process = NS(Id=317, ProjectPath=str(self.path))
        self.manager = NS(project=NS(Path=str(self.path)), _current_connect_pid=317,
                          connect=Mock(return_value=(True, "ok")), portal=Mock())
        self.life = TiaProjectLifecycleService(self.manager)
        self.launch = self.life._launch_desktop_project = Mock()
        self.api = NS(TiaPortal=NS(GetProcesses=Mock()))

    def run_open(self, *snapshots):
        self.api.TiaPortal.GetProcesses.side_effect = list(snapshots)
        with patch("src.tia_project_lifecycle_service.time.sleep"):
            return self.life._open_desktop_project(self.api, self.path, "PLC")

    def test_wait_for_exact_project_once(self):
        self.assertEqual(self.run_open([], [NS(ProjectPath=None)], [self.process]), (True, "ok"))
        self.launch.assert_called_once_with(self.path)
        self.manager.connect.assert_called_once_with(target_pid=317, target_plc_name="PLC")

    def test_existing_match_is_reused(self):
        self.run_open([self.process, NS(Id=400, ProjectPath="D:/Other/Cell.ap20")])
        self.launch.assert_not_called()
        self.manager.connect.assert_called_once_with(target_pid=317, target_plc_name="PLC")

    def test_ambiguous_is_not_attached(self):
        with self.assertRaises(RuntimeError):
            self.run_open([self.process, NS(Id=318, ProjectPath=str(self.path))])
        self.manager.connect.assert_not_called()
        self.launch.assert_not_called()

    def test_timeout_never_launches_a_second_instance(self):
        with patch("src.tia_project_lifecycle_service.time.monotonic", side_effect=[0, 96]):
            with self.assertRaises(RuntimeError):
                self.run_open([])
        self.launch.assert_called_once()
        self.manager.connect.assert_not_called()

    def test_retargeted_after_attach_is_released_without_save_or_close(self):
        self.manager.project.Path = "D:/Other/Cell.ap20"
        handle = self.manager.portal
        with self.assertRaises(RuntimeError):
            self.run_open([self.process])
        handle.Dispose.assert_called_once()
        self.assertIsNone(self.manager.project)
