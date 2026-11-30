import json
import logging
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from typing import Any

logger = logging.getLogger(__name__)


class _APIHandler(BaseHTTPRequestHandler):
    server_version = "SuperPLCAPI/1.0"

    def _send_json(self, status_code: int, payload: Any):
        body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_GET(self):
        manager = getattr(self.server, "tia_manager", None)
        if self.path in ("/", "/health"):
            payload = {"ok": True, "service": "SuperPLC API", "has_manager": manager is not None}
            if manager is not None:
                try:
                    payload["status"] = manager.api_status()
                except Exception as e:
                    payload["status_error"] = str(e)
            self._send_json(200, payload)
            return
        if self.path == "/status":
            if manager is None:
                self._send_json(503, {"ok": False, "error": "tia_manager unavailable"})
                return
            try:
                self._send_json(200, manager.api_status())
            except Exception as e:
                self._send_json(500, {"ok": False, "error": str(e)})
            return
        self._send_json(404, {"ok": False, "error": "not found"})

    def do_POST(self):
        manager = getattr(self.server, "tia_manager", None)
        if manager is None:
            self._send_json(503, {"ok": False, "error": "tia_manager unavailable"})
            return

        try:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length).decode("utf-8") if length else "{}"
            payload = json.loads(raw or "{}")
        except Exception as e:
            self._send_json(400, {"ok": False, "error": f"invalid json: {e}"})
            return

        action = payload.get("action")
        data = payload.get("payload") or payload.get("data") or payload
        try:
            result = manager.dispatch_api(action, data)
            self._send_json(200, result)
        except Exception as e:
            logger.exception("API request failed")
            self._send_json(500, {"ok": False, "action": action, "error": str(e)})

    def log_message(self, format, *args):
        logger.info("%s - %s", self.address_string(), format % args)


class SuperPLCApiServer:
    def __init__(self, tia_manager, host: str = "127.0.0.1", port: int = 8765):
        self.tia_manager = tia_manager
        self.host = host
        self.port = port
        self._server = None
        self._thread = None

    def start(self):
        if self._server is not None:
            return
        self._server = ThreadingHTTPServer((self.host, self.port), _APIHandler)
        self._server.tia_manager = self.tia_manager
        self._thread = Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        logger.info("SuperPLC API server started at http://%s:%s", self.host, self.port)

    def stop(self):
        if self._server is None:
            return
        try:
            self._server.shutdown()
            self._server.server_close()
        finally:
            self._server = None
            self._thread = None
