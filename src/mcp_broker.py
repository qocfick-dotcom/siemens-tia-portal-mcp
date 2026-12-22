"""Per-user Windows broker. Only JSON crosses the local named pipe, never CLR objects."""
from __future__ import annotations

import hashlib
import json
import os
import struct
import subprocess
import sys
import threading
import time
import traceback
import uuid
from pathlib import Path

import pywintypes
import win32api
import win32con
import win32file
import win32pipe
import win32security

from src.app_paths import get_user_data_root
from src.mcp_session_guard import CLIENT, SharedSession, atomic_json
from src.mcp_stdio import MCPStdioLoop

MAX_FRAME = 64 * 1024 * 1024
FILE_FLAG_FIRST_PIPE_INSTANCE = 0x80000
HEALTH_TOOL = "superplc_service_health"
HEALTH_SPEC = {
    "name": HEALTH_TOOL,
    "annotations": {"readOnlyHint": True},
    "description": "Live broker PID, active event, last outcome and recovery state. Never calls TIA.",
    "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    "metadata": {"danger_level": "low", "requires_connection": False, "category": "session"},
}


def send_frame(pipe, data):
    payload = json.dumps(data, ensure_ascii=False, default=str).encode("utf-8")
    if len(payload) > MAX_FRAME:
        raise ValueError("SuperPLC frame exceeds 64 MiB")
    frame = struct.pack("<I", len(payload)) + payload
    if win32file.WriteFile(pipe, frame)[1] != len(frame):
        raise IOError("Incomplete pipe write")


def receive_frame(pipe, timeout):
    deadline = time.monotonic() + timeout

    def read_exact(count):
        data = bytearray()
        pause = 0.0005
        while len(data) < count:
            if time.monotonic() >= deadline:
                raise TimeoutError("SuperPLC pipe response deadline exceeded")
            available = win32pipe.PeekNamedPipe(pipe, 0)[1]
            if not available:
                time.sleep(pause)
                pause = min(0.012, pause * 1.6)
                continue
            chunk = win32file.ReadFile(pipe, min(count - len(data), available, 1048576))[1]
            if not chunk:
                raise EOFError("SuperPLC pipe closed")
            data.extend(chunk)
            pause = 0.0005
        return data

    size = struct.unpack("<I", read_exact(4))[0]
    if not 0 < size <= MAX_FRAME:
        raise ValueError("Invalid SuperPLC frame length")
    return json.loads(read_exact(size).decode("utf-8"))


class Endpoint:
    def __init__(self):
        self.root = Path(get_user_data_root()) / "broker"
        self.root.mkdir(parents=True, exist_ok=True)
        token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
        try:
            sid = win32security.GetTokenInformation(token, win32security.TokenUser)[0]
        finally:
            token.Close()
        identity = win32security.ConvertSidToStringSid(sid) + str(self.root.resolve()).casefold()
        self.pipe = r"\\.\pipe\SuperPLC-" + hashlib.sha256(identity.encode()).hexdigest()[:32]
        self.owner = self.root / "owner.json"
        acl = win32security.ACL()
        acl.AddAccessAllowedAce(win32security.ACL_REVISION, win32con.GENERIC_ALL, sid)
        self.security = pywintypes.SECURITY_ATTRIBUTES()
        self.security.bInheritHandle = False
        self.security.SECURITY_DESCRIPTOR.SetSecurityDescriptorDacl(1, acl, 0)

    def lock(self, role):
        # Share mode zero. The kernel releases this handle even on a crash.
        try:
            return win32file.CreateFile(str(self.root / (role + ".lock")), win32con.GENERIC_WRITE,
                                        0, self.security, win32con.OPEN_ALWAYS, 0, None)
        except pywintypes.error as exc:
            if exc.winerror == 32:  # ERROR_SHARING_VIOLATION
                return None
            raise

    def listen(self, first=False):
        return win32pipe.CreateNamedPipe(
            self.pipe, win32pipe.PIPE_ACCESS_DUPLEX | (FILE_FLAG_FIRST_PIPE_INSTANCE if first else 0),
            win32pipe.PIPE_TYPE_BYTE | win32pipe.PIPE_WAIT | win32pipe.PIPE_REJECT_REMOTE_CLIENTS,
            win32pipe.PIPE_UNLIMITED_INSTANCES, 65536, 65536, 1000, self.security,
        )

    def _spawn(self):
        # The stdio bridge can go away without owning the broker's standard handles.
        with (self.root / "service.log").open("ab") as log:
            return subprocess.Popen(
                [sys.executable, "-m", "src.mcp_main", "--service"],
                cwd=str(Path(__file__).resolve().parents[1]), stdin=subprocess.DEVNULL,
                stdout=log, stderr=log, close_fds=True,
                creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP,
            )

    def connect(self, start=True):
        deadline = time.monotonic() + (35 if start else 1)
        process = launcher = None
        try:
            while time.monotonic() < deadline:
                try:
                    pipe = win32file.CreateFile(
                        self.pipe, win32con.GENERIC_READ | win32con.GENERIC_WRITE, 0, None,
                        win32con.OPEN_EXISTING, win32con.SECURITY_SQOS_PRESENT, None,
                    )
                except pywintypes.error as exc:
                    if exc.winerror not in (2, 231):  # not found / all instances busy
                        raise
                    if start and exc.winerror == 2 and launcher is None:
                        launcher = self.lock("launch")
                        if launcher is not None:
                            probe = self.lock("service")
                            if probe is not None:
                                probe.Close()
                                process = self._spawn()
                    if process is not None and process.poll() not in (None, 0):
                        raise RuntimeError(f"SuperPLC startup failed. See {self.root / 'service.log'}")
                    time.sleep(0.05)
                    continue
                try:
                    owner = json.loads(self.owner.read_text(encoding="utf-8"))
                    if win32pipe.GetNamedPipeServerProcessId(pipe) != owner["pid"]:
                        raise PermissionError("SuperPLC broker PID mismatch")
                    if owner["root"] != str(Path(__file__).resolve().parents[1]).casefold():
                        raise RuntimeError("Another SuperPLC installation owns this session")
                    return pipe
                except BaseException:
                    pipe.Close()
                    raise
            raise TimeoutError("No responsive SuperPLC broker. Check service.log. No request submitted.")
        finally:
            if launcher is not None:
                launcher.Close()

    def exchange(self, message, *, start=True, timeout=1900):
        # Only connect() may retry. The request is sent once, even on broken pipes.
        pipe = self.connect(start)
        try:
            send_frame(pipe, message)
            return receive_frame(pipe, timeout)
        finally:
            pipe.Close()


class Bridge:
    def __init__(self):
        self.endpoint = Endpoint()
        self.client = uuid.uuid4().hex
        self.subscriptions = set()

    def dispatch(self, request):
        method = request.get("method")
        if method in {"resources/subscribe", "subscribe", "resources/unsubscribe", "unsubscribe"}:
            uri = (request.get("params") or {}).get("uri") or (request.get("params") or {}).get("resource")
            if uri:
                subscribe = method in {"resources/subscribe", "subscribe"}
                (self.subscriptions.add if subscribe else self.subscriptions.discard)(uri)
                return {"jsonrpc": "2.0", "id": request["id"],
                        "result": {"subscribed" if subscribe else "unsubscribed": True, "uri": uri}}
        try:
            return self.endpoint.exchange({"client": self.client, "request": request})
        except Exception as exc:
            return {"jsonrpc": "2.0", "id": request["id"], "error": {
                "code": -32001,
                "message": f"SuperPLC IPC: {exc}. No automatic replay. Check service health and last event.",
            }}


def serve_stdio():
    MCPStdioLoop(None, None, relay=Bridge().dispatch).serve()


class Broker:
    def __init__(self, endpoint, components, version):
        self.endpoint = endpoint
        core, services, resources, _, protocol = components
        self.manager = core.runtime.get_manager()
        self.session = SharedSession(self.manager, services, endpoint.root)
        self.loop = MCPStdioLoop(
            protocol=protocol, tool_handler=self.session.call, server_version=version,
            resource_handler=lambda uri: {"contents": [{"uri": uri, "text": resources.read(uri) or ""}]},
            prompt_handler=lambda name, params: {"description": name, "messages": [
                {"role": "assistant", "content": {"type": "text", "text": "请先读取 block，再执行分析。"}}]},
            service_health=self.session.health, generation=self.session.generation,
        )
        self.lock = threading.Lock()
        self.clients = 0
        self.stopping = False
        self.done = threading.Event()
        self.slots = threading.BoundedSemaphore(32)

    def control(self, message):
        with self.lock:
            health = self.loop._health_snapshot()
            if message["control"] == "status":
                return health
            if self.stopping or self.clients or health["active_operation"]["active"]:
                return {"ok": False, "reason": "busy"}
            if message["control"] == "resolve":
                return self.session.resolve(message.get("event_id"))
            if message["control"] == "stop":
                if self.session.has_connections():
                    return {"ok": False, "reason": "A project or runtime is connected. No shutdown."}
                self.stopping = True
                return {"ok": True, "stopping": True}
            raise ValueError("Unknown broker command")

    def route(self, message):
        if "control" in message:
            return self.control(message)
        request = message["request"]
        client = uuid.UUID(hex=message["client"]).hex
        with self.lock:
            if self.stopping:
                raise RuntimeError("Service stopping")
            self.clients += 1
        token = CLIENT.set(client)
        try:
            if request.get("method") in ("tools/call", "call_tool") and (
                request.get("params") or {}
            ).get("name") == HEALTH_TOOL:
                snapshot = self.loop._health_snapshot()
                return {"jsonrpc": "2.0", "id": request["id"], "result": {
                    "isError": False, "content": [{"type": "text", "text": json.dumps(snapshot, ensure_ascii=False)}],
                }}
            if request.get("method") in ("tools/call","call_tool"):
                from src.mcp.queries import route_control
                response = route_control(self, request, client)
                if response is not None:
                    return response
            return self.loop._dispatch(request)
        finally:
            CLIENT.reset(token)
            with self.lock:
                self.clients -= 1

    def handle(self, pipe):
        stop = False
        try:
            message = receive_frame(pipe, 20)
            response = self.route(message)
            stop = bool(response and response.get("stopping"))
            send_frame(pipe, response)
            win32file.FlushFileBuffers(pipe)
        except (EOFError, TimeoutError, pywintypes.error):
            # Client closure never cancels, retries or releases the STA job.
            pass
        except Exception:
            traceback.print_exc()
        finally:
            pipe.Close()
            self.slots.release()
            if stop:
                self.done.set()

    def accept(self, pipe):
        try:
            while not self.stopping:
                try:
                    win32pipe.ConnectNamedPipe(pipe, None)
                except pywintypes.error as exc:
                    if exc.winerror == 232:  # peer already closed
                        pipe.Close()
                        pipe = self.endpoint.listen()
                        continue
                    if exc.winerror != 535:  # already connected
                        raise
                self.slots.acquire()
                threading.Thread(target=self.handle, args=(pipe,), daemon=True).start()
                pipe = self.endpoint.listen()
        except Exception:
            traceback.print_exc()
            self.done.set()

    def wait_for_handover(self):
        task = self.session.handover
        token = CLIENT.set("_internal")
        try:
            while task.pending() and not self.done.wait(5):
                if not task.ready():
                    continue
                with self.lock:
                    if self.stopping:
                        return
                    self.clients += 1
                try:
                    # Busy means no attempt was admitted. Once admitted, the
                    # durable state prevents a second attach after interruption.
                    self.loop._handle_tool_call("handover", {"name": "_handover"})
                finally:
                    with self.lock:
                        self.clients -= 1
        except Exception as exc:
            task.finish("failed", type(exc).__name__)
            traceback.print_exc()
        finally:
            CLIENT.reset(token)

    def run(self):
        atomic_json(self.endpoint.owner, {
            "pid": os.getpid(), "root": str(Path(__file__).resolve().parents[1]).casefold(),
        })
        pipe = self.endpoint.listen(first=True)
        threading.Thread(target=self.accept, args=(pipe,), daemon=True).start()
        if self.session.handover.pending():
            threading.Thread(target=self.wait_for_handover, daemon=True).start()
        self.done.wait()
        with self.lock:
            self.stopping = True
        while self.clients:
            time.sleep(0.05)
        self.loop._executor.submit(self.manager.close_runtime).result()
        self.loop.scheduler.close()
        self.loop._executor.shutdown()


def run_service(build, version):
    endpoint = Endpoint()
    owner_lock = endpoint.lock("service")
    if owner_lock is None:
        return 0
    try:
        broker = Broker(endpoint, build(), version)
        broker.run()
        return 0
    finally:
        owner_lock.Close()
