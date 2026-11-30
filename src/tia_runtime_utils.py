import os
import json
from datetime import datetime

from src.tia_bootstrap import TiaBootstrap


class RuntimeLogger:
    def __init__(self, root_dir: str):
        self.root_dir = root_dir
        self._runtime_log_path = None

    def get_runtime_log_path(self) -> str:
        if self._runtime_log_path:
            return self._runtime_log_path
        base = os.path.join(self.root_dir, "logs")
        os.makedirs(base, exist_ok=True)
        self._runtime_log_path = os.path.join(base, "runtime_debug.log")
        return self._runtime_log_path

    def rtlog(self, message: str, **kv):
        try:
            ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
            extra = ""
            if kv:
                try:
                    extra = " | " + json.dumps(kv, ensure_ascii=False, default=str)
                except Exception:
                    extra = " | " + str(kv)
            line = f"[{ts}] {message}{extra}\n"
            with open(self.get_runtime_log_path(), "a", encoding="utf-8") as f:
                f.write(line)
        except Exception:
            pass
