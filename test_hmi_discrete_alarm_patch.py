from __future__ import annotations

import unittest

from src.tia_hmi_classic_service import TiaHmiClassicService


class TextItem:
    def __init__(self, text: str) -> None:
        self.Culture = "zh-CN"
        self.Text = text


class DotNetCollectionFake(list):
    def __bool__(self) -> bool:
        raise TypeError(".NET collection truthiness is undefined")


class AlarmText:
    def __init__(self, text: str) -> None:
        self.Items = DotNetCollectionFake([TextItem(text)])


class Alarm:
    def __init__(self, alarm_id: int, text: str) -> None:
        self.ID = alarm_id
        self.AlarmText = AlarmText(text)


class HmiTargetFake:
    def __init__(self) -> None:
        self.DiscreteAlarms = [Alarm(100, "旧文本")]


class Project:
    def __init__(self) -> None:
        self.saved = False

    def Save(self) -> None:
        self.saved = True


class Manager:
    def __init__(self) -> None:
        self.hmi_connected = True
        self.hmi_software = HmiTargetFake()
        self.project = Project()


class DiscreteAlarmPatchTests(unittest.TestCase):
    def test_dry_run_does_not_write(self) -> None:
        manager = Manager()
        result = TiaHmiClassicService(manager).patch_discrete_alarm_texts({"100": "新文本"})
        self.assertEqual("dry_run", result["status"])
        self.assertEqual("旧文本", manager.hmi_software.DiscreteAlarms[0].AlarmText.Items[0].Text)
        self.assertFalse(manager.project.saved)

    def test_apply_requires_confirmation_and_saves(self) -> None:
        manager = Manager()
        service = TiaHmiClassicService(manager)
        with self.assertRaisesRegex(ValueError, "confirmation"):
            service.patch_discrete_alarm_texts({"100": "新文本"}, dry_run=False)
        result = service.patch_discrete_alarm_texts(
            {"100": "新文本"},
            dry_run=False,
            confirmation="PATCH_HMI_DISCRETE_ALARM_TEXTS",
        )
        self.assertEqual("applied", result["status"])
        self.assertEqual("新文本", manager.hmi_software.DiscreteAlarms[0].AlarmText.Items[0].Text)
        self.assertTrue(manager.project.saved)


if __name__ == "__main__":
    unittest.main()
