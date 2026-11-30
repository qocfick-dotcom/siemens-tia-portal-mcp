from __future__ import annotations

from typing import Any

from src.tia_connection_service import TiaConnectionService


class TiaConnectionMixin:
    def _ensure_connection_service(self) -> TiaConnectionService:
        service = getattr(self, "_connection_service", None)
        if service is None:
            service = TiaConnectionService(self)
            self._connection_service = service
        return service

    def connect(self, target_pid=None, target_plc_name=None):
        return self._ensure_connection_service().connect(target_pid=target_pid, target_plc_name=target_plc_name)

    def connect_hmi(self, target_hmi_name=None):
        return self._ensure_connection_service().connect_hmi(target_hmi_name=target_hmi_name)
