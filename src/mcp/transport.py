from __future__ import annotations

import json
from typing import Any, Dict


class JsonRpcTransport:
    @staticmethod
    def parse(raw: str) -> Dict[str, Any]:
        return json.loads(raw)

    @staticmethod
    def dump(payload: Dict[str, Any]) -> str:
        return json.dumps(payload, ensure_ascii=False)
