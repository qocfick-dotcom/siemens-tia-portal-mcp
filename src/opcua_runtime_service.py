from __future__ import annotations

import asyncio
from urllib.parse import urlsplit

from src.device_guard import Blocked, Changed, Operation, Unverified, canonical, digest
import hashlib
import json
import os
import secrets
import threading
import time
from collections import deque
from concurrent.futures import TimeoutError as FutureTimeoutError
from dataclasses import dataclass, field, fields, is_dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional


def _iso(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.isoformat()
    return str(value)


def _json_value(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, (bytes, bytearray)):
        return {"encoding": "hex", "value": value.hex()}
    if isinstance(value, datetime):
        return _iso(value)
    if isinstance(value, (list, tuple)):
        return [_json_value(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _json_value(item) for key, item in value.items()}
    if is_dataclass(value):
        # asyncua represents decoded UDTs, LocalizedText and ExtensionObjects as
        # dataclasses. Keep opaque bodies as hex rather than guessing a layout.
        return {
            f.name: _json_value(getattr(value, f.name))
            for f in fields(value) if not f.name.startswith("_")
        }
    return str(value)


_EVENT_FIELDS = (
    "EventId", "EventType", "SourceNode", "SourceName", "Time", "ReceiveTime",
    "Message", "Severity", "ConditionName", "Retain", "ActiveState/Id", "AckedState/Id",
)


def _event_filter():
    from asyncua import ua

    # Include simple notifications as well as stateful alarms. A fixed select
    # list avoids recursively browsing every subtype at subscription time.
    result = ua.EventFilter()
    for path in _EVENT_FIELDS:
        item = ua.SimpleAttributeOperand()
        item.TypeDefinitionId = ua.NodeId(ua.ObjectIds.BaseEventType)
        item.AttributeId = ua.AttributeIds.Value
        item.BrowsePath = [ua.QualifiedName(part, 0) for part in path.split("/")]
        result.SelectClauses.append(item)
    return result


def _fingerprint(certificate: bytes) -> str:
    digest = hashlib.sha256(bytes(certificate or b"")).hexdigest().upper()
    return ":".join(digest[index : index + 2] for index in range(0, len(digest), 2))


class _AsyncLoop:
    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(
            target=self._run, name="superplc-opcua-loop", daemon=True
        )
        self.thread.start()

    def _run(self) -> None:
        asyncio.set_event_loop(self.loop)
        try:
            self.loop.run_forever()
        finally:
            self.loop.close()

    def call(self, coroutine, timeout: float = 30.0):
        future = asyncio.run_coroutine_threadsafe(coroutine, self.loop)
        try:
            return future.result(timeout=timeout)
        except FutureTimeoutError:
            future.cancel()
            raise TimeoutError(f"OPC UA operation timed out after {timeout:.1f}s")

    def submit(self, coroutine):
        return asyncio.run_coroutine_threadsafe(coroutine, self.loop)

    def close(self) -> None:
        if self.loop.is_running():
            self.loop.call_soon_threadsafe(self.loop.stop)
        if self.thread.is_alive():
            self.thread.join(timeout=3)


@dataclass
class _SubscriptionState:
    subscription_id: str
    node_ids: List[str]
    publishing_interval_ms: float
    sampling_interval_ms: float
    queue_size: int
    max_events: int
    alarms: bool = False
    subscription: Any = None
    events: deque = field(default_factory=deque)
    next_sequence: int = 1
    dropped_events: int = 0
    created_at: float = field(default_factory=time.time)


class _SubscriptionHandler:
    def __init__(self, service: "OpcUaRuntimeService", subscription_id: str) -> None:
        self.service = service
        self.subscription_id = subscription_id

    def datachange_notification(self, node, value, data) -> None:
        monitored = getattr(data, "monitored_item", None)
        data_value = getattr(monitored, "Value", None)
        status = getattr(data_value, "StatusCode", None)
        good = status is not None and status.is_good()
        self.service._record_event(
            self.subscription_id,
            {
                "node_id": node.nodeid.to_string(),
                "good": good,
                **({"value": _json_value(value)} if good else {}),
                "status": str(status),
                "source_timestamp": _iso(getattr(data_value, "SourceTimestamp", None)),
                "server_timestamp": _iso(getattr(data_value, "ServerTimestamp", None)),
            },
        )

    def event_notification(self, event) -> None:
        self.service._record_event(
            self.subscription_id,
            {
                "event": "opcua_event",
                "fields": {
                    key: _json_value(getattr(event, key, None)) for key in _EVENT_FIELDS
                },
            },
        )

    def status_change_notification(self, status) -> None:
        self.service._record_event(
            self.subscription_id,
            {"event": "status_change", "status": str(status)},
        )


class OpcUaRuntimeService:
    """Persistent OPC UA runtime adapter, independent of TIA Openness."""

    def __init__(self, app_root: Optional[str] = None) -> None:
        local_app_data = os.environ.get("LOCALAPPDATA") or str(Path.home())
        self.data_dir = Path(local_app_data) / "SuperPLC" / "opcua"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.trust_file = self.data_dir / "trusted_servers.json"
        self._loop = _AsyncLoop()
        self._async_connect_lock = asyncio.Lock()
        self._lock = threading.RLock()
        self._client = None
        self._metadata_protocol = None
        self._metadata: Dict[str, tuple] = {}
        self._endpoint_url = ""
        self._connected = False
        self._connecting = False
        self._last_error = ""
        self._last_health_at = 0.0
        self._connected_at = 0.0
        self._subscriptions: Dict[str, _SubscriptionState] = {}
        self._write_allowlist: Dict[str, Dict[str, Any]] = {}
        self._write_tokens: Dict[str, Dict[str, Any]] = {}
        self._generation = ""
        self._connect_options: Dict[str, Any] = {}
        self._supervisor_future = None
        self._closed = False

    def _read_trust(self) -> Dict[str, Any]:
        if not self.trust_file.exists():
            return {"servers": {}}
        try:
            payload = json.loads(self.trust_file.read_text(encoding="utf-8"))
            if isinstance(payload, dict) and isinstance(payload.get("servers"), dict):
                return payload
        except Exception:
            pass
        return {"servers": {}}

    def _write_trust(self, payload: Dict[str, Any]) -> None:
        temporary = self.trust_file.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        os.replace(temporary, self.trust_file)

    async def _discover(self, endpoint_url: str, timeout: float) -> List[Dict[str, Any]]:
        from asyncua import Client

        client = Client(endpoint_url, timeout=timeout)
        endpoints = await client.connect_and_get_server_endpoints()
        results = []
        trusted = self._read_trust().get("servers", {})
        for endpoint in endpoints:
            certificate = bytes(endpoint.ServerCertificate or b"")
            fingerprint = _fingerprint(certificate) if certificate else ""
            results.append(
                {
                    "endpoint_url": str(endpoint.EndpointUrl),
                    "security_policy_uri": str(endpoint.SecurityPolicyUri),
                    "security_mode": str(endpoint.SecurityMode),
                    "security_level": int(endpoint.SecurityLevel),
                    "server_application_uri": str(endpoint.Server.ApplicationUri),
                    "server_product_uri": str(endpoint.Server.ProductUri),
                    "server_name": str(
                        getattr(endpoint.Server.ApplicationName, "Text", "") or ""
                    ),
                    "certificate_sha256": fingerprint,
                    "certificate_bytes": len(certificate),
                    "trusted": bool(fingerprint and fingerprint in trusted),
                    "user_token_types": [
                        str(policy.TokenType) for policy in endpoint.UserIdentityTokens
                    ],
                }
            )
        return sorted(
            results,
            key=lambda item: (item["security_level"], item["security_mode"]),
            reverse=True,
        )

    def endpoints(self, endpoint_url: str, timeout: float = 10.0) -> Dict[str, Any]:
        endpoint_url = str(endpoint_url or "").strip()
        if not endpoint_url.startswith(("opc.tcp://", "https://")):
            raise ValueError("endpoint_url must start with opc.tcp:// or https://")
        return {
            "requested_url": endpoint_url,
            "endpoints": self._loop.call(
                self._discover(endpoint_url, timeout), timeout=timeout + 5
            ),
        }

    def trust_preview(self, endpoint_url: str, timeout: float = 10.0) -> Dict[str, Any]:
        discovered = self.endpoints(endpoint_url, timeout=timeout)
        certificates = {}
        for endpoint in discovered["endpoints"]:
            fingerprint = endpoint["certificate_sha256"]
            if fingerprint:
                certificates[fingerprint] = {
                    key: endpoint[key]
                    for key in (
                        "endpoint_url",
                        "server_application_uri",
                        "server_product_uri",
                        "server_name",
                        "certificate_sha256",
                        "certificate_bytes",
                        "trusted",
                    )
                }
        return {"certificates": list(certificates.values())}

    def trust_apply(
        self, *, endpoint_url: str, fingerprint: str, confirmation: str
    ) -> Dict[str, Any]:
        if confirmation != "TRUST_OPCUA_SERVER_CERTIFICATE":
            raise RuntimeError(
                "Set confirmation='TRUST_OPCUA_SERVER_CERTIFICATE' to trust the certificate."
            )
        normalized = str(fingerprint or "").strip().upper()
        preview = self.trust_preview(endpoint_url)
        match = next(
            (
                certificate
                for certificate in preview["certificates"]
                if certificate["certificate_sha256"].upper() == normalized
            ),
            None,
        )
        if match is None:
            raise RuntimeError(
                "Fingerprint does not match any certificate currently presented by the server."
            )
        payload = self._read_trust()
        payload["servers"][normalized] = {
            **match,
            "trusted_at": datetime.now(timezone.utc).isoformat(),
        }
        self._write_trust(payload)
        return {"trusted": True, **payload["servers"][normalized]}

    @staticmethod
    def _security_policy_class(policy_name: str):
        from asyncua.crypto import security_policies

        normalized = str(policy_name or "").split("#")[-1].replace("-", "")
        candidates = {
            "Basic256Sha256": "SecurityPolicyBasic256Sha256",
            "Aes128Sha256RsaOaep": "SecurityPolicyAes128Sha256RsaOaep",
            "Aes256Sha256RsaPss": "SecurityPolicyAes256Sha256RsaPss",
        }
        class_name = candidates.get(normalized, normalized)
        policy = getattr(security_policies, class_name, None)
        if policy is None:
            raise ValueError(f"Unsupported security policy: {policy_name}")
        return policy

    async def _configure_client(self, options: Dict[str, Any]):
        from asyncua import Client, ua

        client = Client(
            options["endpoint_url"],
            timeout=float(options.get("timeout", 10.0)),
        )
        username = str(options.get("username") or "")
        password_env = str(options.get("password_env") or "")
        if username:
            client.set_user(username)
            if not password_env:
                raise RuntimeError("username authentication requires password_env.")
            password = os.environ.get(password_env)
            if password is None:
                raise RuntimeError(f"Password environment variable is not set: {password_env}")
            client.set_password(password)

        policy_name = str(options.get("security_policy") or "None")
        mode_name = str(options.get("security_mode") or "None")
        if policy_name.lower() != "none" or mode_name.lower() != "none":
            certificate_path = str(options.get("client_certificate_path") or "")
            private_key_path = str(options.get("client_private_key_path") or "")
            if not certificate_path or not private_key_path:
                raise RuntimeError(
                    "Secure OPC UA connection requires client_certificate_path and client_private_key_path."
                )
            for path in (certificate_path, private_key_path):
                if not Path(path).is_file():
                    raise FileNotFoundError(path)
            discovered = await self._discover(
                options["endpoint_url"], float(options.get("timeout", 10.0))
            )
            selected = next(
                (
                    item
                    for item in discovered
                    if item["security_policy_uri"].split("#")[-1] == policy_name.split("#")[-1]
                    and item["security_mode"].lower().endswith(mode_name.lower())
                ),
                None,
            )
            if selected is None:
                raise RuntimeError("Requested security policy/mode is not offered by the server.")
            fingerprint = selected["certificate_sha256"]
            if fingerprint not in self._read_trust().get("servers", {}):
                raise RuntimeError(
                    f"Server certificate is not trusted. Preview and trust fingerprint {fingerprint} first."
                )
            endpoints = await client.connect_and_get_server_endpoints()
            endpoint = next(
                item
                for item in endpoints
                if str(item.SecurityPolicyUri).split("#")[-1] == policy_name.split("#")[-1]
                and str(item.SecurityMode).lower().endswith(mode_name.lower())
            )
            mode = getattr(ua.MessageSecurityMode, mode_name)
            await client.set_security(
                self._security_policy_class(policy_name),
                certificate_path,
                private_key_path,
                server_certificate=bytes(endpoint.ServerCertificate),
                mode=mode,
            )
        elif not bool(options.get("allow_insecure", False)):
            raise RuntimeError(
                "SecurityPolicy None is blocked by default; set allow_insecure=true explicitly for testing."
            )
        return client

    async def _connect(self, options: Dict[str, Any]) -> Dict[str, Any]:
        async with self._async_connect_lock:
            self._connecting = True
            try:
                if self._client is not None:
                    # Explicit endpoint replacement must not carry over old events.
                    await self._disconnect()
                client = await self._configure_client(options)
                await client.connect(
                    auto_reconnect=True,
                    reconnect_max_delay=float(options.get("reconnect_max_delay", 30.0)),
                    reconnect_request_timeout=float(options.get("timeout", 10.0)),
                )
                self._client = client
                self._generation = secrets.token_hex(16)
                self._endpoint_url = options["endpoint_url"]
                self._connect_options = dict(options)
                self._connected = True
                self._last_error = ""
                self._connected_at = time.time()
                self._last_health_at = time.time()
                if self._supervisor_future is None or self._supervisor_future.done():
                    self._supervisor_future = asyncio.create_task(self._supervisor())
                self._connecting = False
                return self._status()
            except Exception as exc:
                self._connected = False
                self._last_error = str(exc)
                raise
            finally:
                self._connecting = False

    def connect(self, **options) -> Dict[str, Any]:
        endpoint_url = str(options.get("endpoint_url") or "").strip()
        if not endpoint_url.startswith(("opc.tcp://", "https://")):
            raise ValueError("endpoint_url must start with opc.tcp:// or https://")
        options["endpoint_url"] = endpoint_url
        allowlist = options.pop("write_allowlist", []) or []
        self._write_allowlist = {
            str(entry["node_id"]): dict(entry)
            for entry in allowlist
            if isinstance(entry, dict) and entry.get("node_id")
        }
        return self._loop.call(
            self._connect(options), timeout=float(options.get("timeout", 10.0)) + 15
        )

    async def _disconnect(self, clear_subscriptions: bool = True) -> None:
        self._write_tokens.clear()
        self._generation = ""
        if self._supervisor_future is not None:
            self._supervisor_future.cancel()
            self._supervisor_future = None
        if self._client is not None:
            try:
                await self._client.disconnect()
            except Exception:
                pass
        self._client = None
        self._connected = False
        self._metadata.clear()
        self._metadata_protocol = None
        if clear_subscriptions:
            self._subscriptions.clear()

    def disconnect(self) -> Dict[str, Any]:
        self._loop.call(self._disconnect(), timeout=15)
        return self._status()

    def _status(self) -> Dict[str, Any]:
        return {
            "connected": bool(self._connected),
            "connecting": bool(self._connecting),
            "endpoint_url": self._endpoint_url,
            "connected_at": _iso(
                datetime.fromtimestamp(self._connected_at, timezone.utc)
            )
            if self._connected_at
            else None,
            "last_health_at": _iso(
                datetime.fromtimestamp(self._last_health_at, timezone.utc)
            )
            if self._last_health_at
            else None,
            "last_error": self._last_error,
            "subscriptions": len(self._subscriptions),
            "monitored_nodes": sum(
                len(subscription.node_ids)
                for subscription in self._subscriptions.values()
            ),
            "write_allowlist_nodes": len(self._write_allowlist),
        }

    def status(self) -> Dict[str, Any]:
        return self._status()

    def _require_client(self):
        if not self._connected or self._client is None:
            raise RuntimeError("OPC UA is not connected.")
        return self._client

    async def _supervisor(self) -> None:
        while not self._closed and self._client is not None:
            await asyncio.sleep(2.0)
            try:
                await self._client.nodes.server_state.read_value()
                self._connected = True
                self._last_health_at = time.time()
                self._last_error = ""
            except asyncio.CancelledError:
                return
            except Exception as exc:
                self._connected = False
                self._last_error = str(exc)

    async def _read_node(self, node_id: str) -> Dict[str, Any]:
        item = (await self._read_many([node_id]))["items"][0]
        if not item.pop("ok"):
            raise RuntimeError(item["error"])
        return item

    def read(self, node_id: str) -> Dict[str, Any]:
        return self._loop.call(self._read_node(node_id), timeout=15)

    async def _read_many(self, node_ids: List[str]) -> Dict[str, Any]:
        from asyncua import ua

        if len(node_ids) > 500:
            raise ValueError("read_many supports at most 500 nodes.")
        client = self._require_client()
        protocol = client.uaclient.protocol
        if self._metadata_protocol is not protocol:
            self._metadata.clear()
            self._metadata_protocol = protocol

        def check_session():
            if (client is not self._client or not self._connected or self._connecting
                    or client.uaclient.protocol is not protocol):
                raise RuntimeError("OPC UA session changed during read. Discarding the batch.")

        async def batch(nodes, attribute):
            check_session()
            results = await client.read_attributes(nodes, attribute)
            check_session()
            if len(results) != len(nodes):
                raise RuntimeError("OPC UA response length mismatch. Discarding the batch.")
            return results

        items = [{"node_id": node_id, "ok": False, "good": False} for node_id in node_ids]
        valid = []
        for item in items:
            try:
                node = client.get_node(item["node_id"])
                item["node_id"] = node.nodeid.to_string()
                valid.append((item, node))
            except Exception as exc:
                item["error"] = str(exc)
        if not valid:
            return {"items": items, "count": len(items)}

        values = await batch([node for _, node in valid], ua.AttributeIds.Value)
        missing, names_by_node = {}, {}
        for (item, node), dv in zip(valid, values):
            key = item["node_id"]
            try:
                item.update(
                    browse_name=None, display_name=None, status=str(dv.StatusCode),
                    variant_type=str(dv.Value.VariantType) if dv.Value is not None else None,
                    source_timestamp=_iso(dv.SourceTimestamp),
                    server_timestamp=_iso(dv.ServerTimestamp),
                )
                if dv.StatusCode is None or not dv.StatusCode.is_good():
                    item["error"] = getattr(dv.StatusCode, "name", "Missing status code")
                    continue
                if dv.Value is None or dv.Value.Value is None:
                    item["error"] = "Missing OPC UA value"
                    continue
                item.update(value=_json_value(dv.Value.Value), ok=True, good=True)
                if key in self._metadata:
                    names_by_node[key] = self._metadata[key]
                else:
                    missing[key] = node
            except Exception as exc:
                item["error"] = str(exc)

        # One Value request per batch. Only names are cached, never process values.
        if missing:
            nodes = list(missing.values())
            names = await batch(nodes, ua.AttributeIds.BrowseName)
            labels = await batch(nodes, ua.AttributeIds.DisplayName)
            if len(self._metadata) + len(missing) > 2048:
                self._metadata.clear()
            for key, name, label in zip(missing, names, labels):
                browse_name = (str(name.Value.Value) if name.StatusCode
                               and name.StatusCode.is_good() and name.Value else None)
                display_name = (getattr(label.Value.Value, "Text", None) if label.StatusCode
                                and label.StatusCode.is_good() and label.Value else None)
                names_by_node[key] = (browse_name, display_name)
                if browse_name is not None and display_name is not None:
                    self._metadata[key] = names_by_node[key]
        for item, _ in valid:
            if item["ok"]:
                item["browse_name"], item["display_name"] = names_by_node[item["node_id"]]
        return {"items": items, "count": len(items)}

    def read_many(self, node_ids: List[str]) -> Dict[str, Any]:
        return self._loop.call(self._read_many(list(node_ids)), timeout=30)

    async def _browse(
        self, node_id: str, max_depth: int, max_nodes: int
    ) -> Dict[str, Any]:
        client = self._require_client()
        root = client.nodes.objects if not node_id else client.get_node(node_id)
        output = []
        queue = [(root, 0)]
        seen = set()
        while queue and len(output) < max_nodes:
            node, depth = queue.pop(0)
            key = node.nodeid.to_string()
            if key in seen:
                continue
            seen.add(key)
            try:
                browse_name = await node.read_browse_name()
                node_class = await node.read_node_class()
                entry = {
                    "node_id": key,
                    "browse_name": str(browse_name),
                    "node_class": str(node_class),
                    "depth": depth,
                }
                output.append(entry)
                if depth < max_depth:
                    for child in await node.get_children():
                        queue.append((child, depth + 1))
            except Exception as exc:
                output.append({"node_id": key, "depth": depth, "error": str(exc)})
        return {
            "root_node_id": root.nodeid.to_string(),
            "nodes": output,
            "count": len(output),
            "truncated": bool(queue),
        }

    def browse(
        self, node_id: str = "", max_depth: int = 2, max_nodes: int = 500
    ) -> Dict[str, Any]:
        if max_depth < 0 or max_depth > 10:
            raise ValueError("max_depth must be between 0 and 10.")
        if max_nodes < 1 or max_nodes > 5000:
            raise ValueError("max_nodes must be between 1 and 5000.")
        return self._loop.call(
            self._browse(node_id, max_depth, max_nodes), timeout=45
        )

    async def _resolve(self, browse_path: List[str]) -> Dict[str, Any]:
        client = self._require_client()
        node = await client.nodes.objects.get_child(browse_path)
        return await self._read_node(node.nodeid.to_string())

    def resolve(self, browse_path: List[str]) -> Dict[str, Any]:
        if not browse_path:
            raise ValueError("browse_path is required.")
        return self._loop.call(self._resolve(list(browse_path)), timeout=20)

    def _record_event(self, subscription_id: str, payload: Dict[str, Any]) -> None:
        with self._lock:
            state = self._subscriptions.get(subscription_id)
            if state is None:
                return
            event = {
                "sequence": state.next_sequence,
                "received_at": datetime.now(timezone.utc).isoformat(),
                **payload,
            }
            state.next_sequence += 1
            if len(state.events) >= state.max_events:
                state.events.popleft()
                state.dropped_events += 1
            state.events.append(event)

    async def _subscribe(self, state: _SubscriptionState) -> Dict[str, Any]:
        client = self._require_client()
        handler = _SubscriptionHandler(self, state.subscription_id)
        nodes = [client.get_node(node_id) for node_id in state.node_ids]
        subscription = await client.create_subscription(
            state.publishing_interval_ms, handler
        )
        try:
            if state.alarms:
                handle = await subscription.subscribe_alarms_and_conditions(
                    sourcenode=nodes[0], evfilter=_event_filter(), queuesize=state.queue_size
                )
                handles = [handle]
            else:
                handles = await subscription.subscribe_data_change(
                    nodes,
                    queuesize=state.queue_size,
                    sampling_interval=state.sampling_interval_ms,
                )
            if client is not self._client or self._subscriptions.get(state.subscription_id) is not state:
                raise RuntimeError("OPC UA session changed while subscribing.")
        except (Exception, asyncio.CancelledError):
            try:
                await subscription.delete()
            except Exception:
                pass
            raise
        state.subscription = subscription
        return {
            "subscription_id": state.subscription_id,
            "node_ids": state.node_ids,
            "handles": [str(handle) for handle in handles],
            "publishing_interval_ms": state.publishing_interval_ms,
            **({"event_fields": list(_EVENT_FIELDS), "future_events_only": True}
               if state.alarms else {"sampling_interval_ms": state.sampling_interval_ms}),
            "max_events": state.max_events,
        }

    def subscribe_alarms(
        self,
        *,
        source_node_id: str = "i=2253",
        publishing_interval_ms: float = 500.0,
        queue_size: int = 100,
        max_events: int = 10000,
    ) -> Dict[str, Any]:
        """Listen for new events only. No ConditionRefresh, acknowledgment or PLC method calls."""
        if not source_node_id.strip():
            raise ValueError("A source_node_id is required.")
        if not 50 <= publishing_interval_ms <= 60000 or not 1 <= queue_size <= 1000:
            raise ValueError("Publishing must be 50..60000 ms and queue_size 1..1000.")
        if not 100 <= max_events <= 100000:
            raise ValueError("max_events must be between 100 and 100000.")
        return self._install_subscription(_SubscriptionState(
            subscription_id=secrets.token_urlsafe(12),
            node_ids=[source_node_id], publishing_interval_ms=float(publishing_interval_ms),
            sampling_interval_ms=0, queue_size=int(queue_size), max_events=int(max_events),
            alarms=True,
        ))

    def subscribe(
        self,
        *,
        node_ids: List[str],
        publishing_interval_ms: float = 500.0,
        sampling_interval_ms: float = 500.0,
        queue_size: int = 10,
        max_events: int = 10000,
    ) -> Dict[str, Any]:
        if not node_ids or len(node_ids) > 1000:
            raise ValueError("node_ids must contain 1 to 1000 nodes.")
        if publishing_interval_ms < 50 or sampling_interval_ms < 20:
            raise ValueError("Publishing must be >=50 ms and sampling >=20 ms.")
        if max_events < 100 or max_events > 100000:
            raise ValueError("max_events must be between 100 and 100000.")
        subscription_id = secrets.token_urlsafe(12)
        state = _SubscriptionState(
            subscription_id=subscription_id,
            node_ids=list(dict.fromkeys(node_ids)),
            publishing_interval_ms=float(publishing_interval_ms),
            sampling_interval_ms=float(sampling_interval_ms),
            queue_size=int(queue_size),
            max_events=int(max_events),
        )
        return self._install_subscription(state)

    def _install_subscription(self, state: _SubscriptionState) -> Dict[str, Any]:
        subscription_id = state.subscription_id
        with self._lock:
            self._subscriptions[subscription_id] = state
        try:
            return self._loop.call(self._subscribe(state), timeout=30)
        except Exception:
            with self._lock:
                self._subscriptions.pop(subscription_id, None)
            raise

    def poll(
        self,
        subscription_id: str,
        after_sequence: int = 0,
        limit: int = 1000,
    ) -> Dict[str, Any]:
        with self._lock:
            state = self._subscriptions.get(subscription_id)
            if state is None:
                raise KeyError(f"Unknown subscription_id: {subscription_id}")
            events = [
                event
                for event in state.events
                if int(event["sequence"]) > int(after_sequence)
            ][:limit]
            return {
                "subscription_id": subscription_id,
                "events": events,
                "count": len(events),
                "last_sequence": events[-1]["sequence"]
                if events
                else int(after_sequence),
                "dropped_events": state.dropped_events,
                "buffered_events": len(state.events),
            }

    async def _unsubscribe(self, subscription_id: str) -> None:
        state = self._subscriptions.get(subscription_id)
        if state is None:
            raise KeyError(f"Unknown subscription_id: {subscription_id}")
        if state.subscription is not None:
            await state.subscription.delete()
        with self._lock:
            self._subscriptions.pop(subscription_id, None)

    def unsubscribe(self, subscription_id: str) -> Dict[str, Any]:
        self._loop.call(self._unsubscribe(subscription_id), timeout=15)
        return {"subscription_id": subscription_id, "removed": True}

    @staticmethod
    def _validate_write_value(rule: Dict[str, Any], value: Any) -> None:
        expected = str(rule.get("data_type") or "").lower()
        if expected:
            if expected in {"bool", "boolean"} and not isinstance(value, bool):
                raise TypeError("Value must be boolean.")
            if expected in {"int", "integer", "int16", "int32", "int64"} and (
                not isinstance(value, int) or isinstance(value, bool)
            ):
                raise TypeError("Value must be integer.")
            if expected in {"float", "double", "real"} and (
                not isinstance(value, (int, float)) or isinstance(value, bool)
            ):
                raise TypeError("Value must be numeric.")
            if expected in {"string", "str"} and not isinstance(value, str):
                raise TypeError("Value must be string.")
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if rule.get("min") is not None and value < rule["min"]:
                raise ValueError(f"Value is below minimum {rule['min']}.")
            if rule.get("max") is not None and value > rule["max"]:
                raise ValueError(f"Value is above maximum {rule['max']}.")

    def write_preview(
        self, *, node_id: str, value: Any, token_ttl_seconds: int = 60
    ) -> Dict[str, Any]:
        rule = self._write_allowlist.get(node_id)
        if rule is None:
            raise PermissionError(f"Node is not in the write allowlist: {node_id}")
        self._validate_write_value(rule, value)
        client = self._require_client()
        protocol = client.uaclient.protocol
        generation = self._generation
        rule_hash = digest(rule)
        current = self.read(node_id)
        if (not generation or self._connecting or self._generation != generation
                or client is not self._client or protocol is not client.uaclient.protocol
                or current.get("good") is not True or digest(self._write_allowlist.get(node_id)) != rule_hash):
            raise Blocked("OPC UA session, rule or sample changed. Preview again.")
        token = secrets.token_urlsafe(24)
        expires_at = time.time() + max(10, min(int(token_ttl_seconds), 300))
        self._write_tokens[token] = {
            "node_id": node_id, "value": json.loads(canonical(value)), "expires_at": expires_at,
            "generation": generation, "protocol": protocol, "rule": rule_hash,
            "before": canonical(current["value"]), "variant": current["variant_type"],
        }
        return {
            "node_id": node_id, "current": current, "proposed_value": _json_value(value),
            "rule": {key: rule.get(key) for key in ("data_type", "min", "max", "description")},
            "write_token": token,
            "expires_at": datetime.fromtimestamp(expires_at, timezone.utc).isoformat(),
        }

    async def _write(self, token):
        pending = self._write_tokens.get(token)
        if not pending:
            raise Blocked("Unknown or already used OPC UA write token.")
        key, value = pending["node_id"], pending["value"]
        client = self._require_client()

        def same_session():
            return (self._connected and not self._connecting and client is self._client
                    and self._generation == pending["generation"] and self._generation
                    and client.uaclient.protocol is pending["protocol"])

        def check():
            rule = self._write_allowlist.get(key)
            if (not same_session() or rule is None or digest(rule) != pending["rule"]
                    or time.time() >= pending["expires_at"] or self._write_tokens.get(token) is not pending):
                self._write_tokens.pop(token, None)
                raise Blocked("OPC UA token expired, consumed or session/allowlist changed.")
            self._validate_write_value(rule, value)

        check()
        try:
            current = await self._read_node(key)
        except Exception as exc:
            raise Blocked("OPC UA pre-write quality or session invalid. No write sent.") from exc
        check()
        if (current.get("good") is not True or pending["before"] != canonical(current["value"])
                or pending["variant"] != current["variant_type"]):
            self._write_tokens.pop(token, None)
            raise Blocked("OPC UA value or quality changed after preview.")
        url = urlsplit(self._endpoint_url)
        if url.username is not None or url.password is not None or url.query or url.fragment:
            raise Blocked("A credential-free OPC UA endpoint is required.")
        node = client.get_node(key)
        target = dict(endpoint=self._endpoint_url, generation=self._generation, node_id=key)
        params = dict(before=current["value"], value=value, variant=pending["variant"],
                      rule_sha256=pending["rule"], token_hash=digest(token),
                      expires_at=pending["expires_at"])
        with Operation("superplc_opcua_write_apply", "write", target, params) as op:
            try:
                check()
            except Exception:
                op.mark("changed", dispatched=False)
                raise
            self._write_tokens.pop(token)
            try:
                await node.write_value(value)
                if not same_session():
                    raise RuntimeError("OPC UA session changed during write.")
                result = await self._read_node(key)
                if not same_session() or result.get("good") is not True:
                    raise RuntimeError("OPC UA readback not trustworthy.")
            except Exception as exc:
                raise Unverified("OPC UA write outcome unknown. Do not replay.") from exc
            if result["variant_type"] != pending["variant"] or canonical(result["value"]) != canonical(value):
                op.mark("changed", readback=result["value"])
                raise Changed("OPC UA write verification failed. Do not replay.")
            op.mark("verified", readback=result["value"])
            return dict(written=True, verified=True, previous_value=current["value"],
                        result=result, owner_event=op.event)

    def write_apply(self, *, write_token: str, confirmation: str) -> Dict[str, Any]:
        if confirmation != "WRITE_OPCUA_VALUE":
            raise RuntimeError("Set confirmation='WRITE_OPCUA_VALUE' to execute.")
        return self._loop.call(self._write(write_token), timeout=15)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._loop.call(self._disconnect(), timeout=10)
        except Exception:
            pass
        self._loop.close()
