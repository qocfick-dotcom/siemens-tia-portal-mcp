from __future__ import annotations

from typing import Dict, Tuple


class MCPSafetyGate:
    HIGH_RISK_ACTIONS = {"superplc.patch_lad_network", "superplc.compile", "superplc.pipeline"}

    def allow(self, action: str, payload: Dict) -> Tuple[bool, str]:
        action = str(action or "")
        if action in self.HIGH_RISK_ACTIONS and not payload:
            return False, "high-risk action requires payload"
        return True, "ok"
