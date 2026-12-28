"""Offline verification. No real G97 database, client, subprocess, socket or TIA runtime."""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from src import device_guard as guard
from src.hmi_transfer_service import HmiTransferService
from src.opcua_runtime_service import OpcUaRuntimeService
from src.plc_web_client import PlcWebClient
from src.s7_runtime_service import S7RuntimeService
from src.tia_api import TiaApiFacade
from src.tia_online_service import TiaOnlineService
from src.webapi_runtime_service import WebApiRuntimeService
from tests.test_plc_web_files import TicketClient


class Inline:
    def call(self, coroutine, timeout=None):
        try:
            coroutine.send(None)
        except StopIteration as done:
            return done.value
        finally:
            coroutine.close()
        raise AssertionError("Unexpected external I/O")
    def close(self):
        pass


class Unavailable(unittest.TestCase):
    def test_missing_exception_and_invalid_approval(self):
        for bad in (None, "", " ", True, RuntimeError()):
            fake = Mock()
            if isinstance(bad, Exception):
                fake.require_owner.side_effect = bad
            else:
                fake.require_owner.return_value = bad
            with patch.object(guard, "_backend", return_value=fake):
                with self.assertRaises(guard.Blocked):
                    with guard.Operation("superplc_x", "write", {"point": 1}, {}):
                        self.fail("not granted")
                fake.finish.assert_not_called()
        with patch.object(guard, "_PATH", Path("nonexistent-lab-module")):
            with self.assertRaises(guard.Blocked):
                with guard.Operation("superplc_x", "write", {"point": 1}, {}):
                    self.fail("missing gate")


@unittest.skipUnless(guard._PATH.is_file() and guard._PATH.with_name("owner.py").is_file(),
                     "Local G97 source required for the disposable-ledger tests")
class OwnerBound(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        src = guard._PATH
        # Copy code only. The G97 database path is relative to the sandbox copy.
        shutil.copyfile(src, self.root/"g97.py")
        shutil.copyfile(src.with_name("owner.py"), self.root/"owner.py")
        for key, value in (("_PATH", self.root/"g97.py"), ("_module", None)):
            p = patch.object(guard, key, value)
            p.start()
            self.addCleanup(p.stop)
        g = self.g = guard._backend()
        self.assertEqual(g._DB.parent.parent, self.root)
        spec = importlib.util.spec_from_file_location("_test_owner", self.root/"owner.py")
        owner = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {"g97": g}):
            spec.loader.exec_module(owner)
        owner.provision()
        pid = os.getpid()
        with g._db() as db:
            now = g._time()
            db.execute("INSERT INTO receiver VALUES(1,?,?,?,?,?,?,?,?)",
                       ("lab", "sim-owner", "sim-chat", pid, g._birth(pid), now, g._tick(), now+60000))

    def pending(self):
        with self.g._db() as db:
            rows = db.execute("SELECT * FROM action WHERE state='pending'").fetchall()
            self.assertEqual(len(rows), 1)
            return dict(rows[0])

    def approve_fixture(self):
        row = self.pending()
        with self.g._db() as db:
            now = self.g._time()
            db.execute("UPDATE action SET state='approved',reply=?,approved=?,sent=? WHERE id=?",
                       (uuid4().hex, now, now, row["id"]))
        return row["id"]

    def state(self, event):
        with self.g._db() as db:
            return db.execute("SELECT state FROM action WHERE id=?", (event,)).fetchone()[0]

    def runtime(self, proto):
        memory = NS(byte=0xA0, writes=0, fault="", quality=True, reads=0)

        def record(byte):
            memory.writes += 1
            if memory.fault != "ignored":
                memory.byte = byte
            if memory.fault == "lost":
                raise ConnectionError("ACK loss")

        if proto == "s7":
            tr = Mock()
            tr.connected.return_value = True
            tr.diagnostics.return_value = {}
            def read(*args):
                memory.reads += 1
                return bytes([memory.byte])
            tr.read.side_effect = read
            tr.write.side_effect = lambda area, db, start, data: record(data[0])
            svc = S7RuntimeService(transport_factory=lambda: tr)
            connect = lambda: svc.connect("lab.invalid", write_allowlist=[dict(address="DB1.DBX0.0")])
            connect()
            token = svc.write_preview("DB1.DBX0.0", True)["token"]
            apply = lambda: svc.write_apply(token, "WRITE_S7_VALUE")
        else:
            from asyncua import ua
            with patch("src.opcua_runtime_service._AsyncLoop", Inline), \
                 patch.dict(os.environ, LOCALAPPDATA=str(self.root)):
                svc = OpcUaRuntimeService()
            async def write(value):
                record(0xA0 | int(value))
            async def attributes(nodes, attr):
                status = ua.StatusCodes.Good
                if attr == ua.AttributeIds.Value:
                    memory.reads += 1
                    v = bool(memory.byte & 1)
                    if not memory.quality or (memory.fault=="bad_verify" and memory.writes):
                        status = ua.StatusCodes.Uncertain
                elif attr == ua.AttributeIds.BrowseName:
                    v = ua.QualifiedName("Lab", 2)
                else:
                    v = ua.LocalizedText("Lab")
                return [ua.DataValue(Value=ua.Variant(v), StatusCode=ua.StatusCode(status))]
            async def noop(**kw):
                pass
            async def configure(options):
                svc._supervisor_future = NS(done=lambda: False, cancel=lambda: None)
                return NS(connect=noop, disconnect=noop, uaclient=NS(protocol=object()),
                          read_attributes=attributes, get_node=lambda key:
                          NS(nodeid=ua.NodeId.from_string(key), write_value=write))
            svc._configure_client = configure
            connect = lambda: svc.connect(endpoint_url="opc.tcp://lab.invalid:4840",
                                          write_allowlist=[dict(node_id="i=12", data_type="bool")])
            connect()
            token = svc.write_preview(node_id="i=12", value=True)["write_token"]
            apply = lambda: svc.write_apply(write_token=token, confirmation="WRITE_OPCUA_VALUE")
        self.addCleanup(svc.close)
        return svc, memory, token, apply, connect

    def test_both_tokens_reserved_until_consumed_and_replay_impossible(self):
        for proto in ("s7", "opcua"):
            svc, mem, token, apply, connect = self.runtime(proto)
            with self.assertRaises(guard.Blocked):
                apply()
            self.assertNotIn(token, self.pending()["descriptor"])
            self.assertIn(token, svc._write_tokens)
            self.assertEqual(mem.writes, 0)
            event = self.approve_fixture()
            self.assertTrue(apply()["verified"])
            self.assertEqual(self.state(event), "verified")
            self.assertEqual(mem.byte, 0xA1)
            self.assertEqual(mem.reads, 4)
            with self.assertRaises(guard.Blocked):
                apply()
            self.assertEqual(mem.writes, 1)

    def test_reconnect_changed_value_and_rule_block_native_token(self):
        for proto in ("s7","opcua"):
            for fault in ("reconnect", "changed", "rule", "expired"):
                svc, mem, token, apply, connect = self.runtime(proto)
                if fault=="reconnect":
                    connect()
                elif fault=="changed":
                    mem.byte |= 1
                elif fault=="rule":
                    next(iter(svc._write_allowlist.values()))["max"] = 0
                else:
                    svc._write_tokens[token]["expires" if proto=="s7" else "expires_at"]=0
                with self.assertRaises(guard.Blocked):
                    apply()
                self.assertEqual(mem.writes, 0)
        svc, mem, _, apply, _ = self.runtime("opcua")
        svc._client.uaclient.protocol = object()
        with self.assertRaises(guard.Blocked):
            apply()
        svc, mem, _, apply, _ = self.runtime("opcua")
        mem.quality=False
        with self.assertRaises(guard.Blocked):
            apply()
        with self.g._db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM action").fetchone()[0], 0)

    def test_failed_reads_ack_loss_and_mismatch_are_not_success(self):
        for proto in ("s7","opcua"):
            faults = ("lost","ignored") if proto=="s7" else ("lost","ignored","bad_verify")
            for fault in faults:
                svc, mem, token, apply, _ = self.runtime(proto)
                with self.assertRaises(guard.Blocked):
                    apply()
                event = self.approve_fixture()
                mem.fault = fault
                with self.assertRaises(guard.Unverified):
                    apply()
                self.assertEqual(self.state(event),"changed" if fault=="ignored" else "unknown")
                self.assertEqual(mem.writes,1)
                self.assertNotIn(token,svc._write_tokens)

    def web(self):
        # Real public client methods with the actual RPC transport replaced.
        client=object.__new__(PlcWebClient)
        client._lock=threading.RLock()
        client._generation=uuid4().hex
        client._token="lab-placeholder"
        client._last_ok=time.monotonic()
        client._methods={"PlcProgram.Write","PlcProgram.Read","Plc.ReadOperatingMode",
                         "Plc.RequestChangeOperatingMode","Alarms.Acknowledge","Plc.SetSystemTime",
                         "Plc.ReadSystemTime","Firmware.Extension"}
        client.status=lambda:dict(connected=True,host="lab.invalid",port=443,connected_at="lab")
        client.writes=[]
        client.value=False
        client.mode="stop"
        def post(data, ids, **kw):
            rows=json.loads(data)
            results={}
            for msg in rows if isinstance(rows,list) else [rows]:
                method=msg["method"]
                if method=="PlcProgram.Read":
                    result=client.value
                elif method=="Plc.ReadOperatingMode":
                    result=client.mode
                elif method=="Plc.ReadSystemTime":
                    result="2026-01-01T00:00:00Z"
                else:
                    client.writes.append(method)
                    if method=="PlcProgram.Write":
                        client.value=msg["params"]["value"]
                    result=True
                results[msg["id"]]=dict(ok=True,result=result)
            return results,1
        client._post=post
        svc=WebApiRuntimeService()
        svc._client=client
        return svc,client

    def test_web_writes_modes_generic_call_and_reads(self):
        svc,client=self.web()
        api=TiaApiFacade(NS(_webapi_service=svc))
        self.assertTrue(api.dispatch_api("superplc_webapi_query",dict(method="Plc.ReadOperatingMode"))["ok"])
        item=dict(target='"Lab".flag',value=True)
        for name,args,state in [
                ("write",item,"verified"),
                ("write_many",dict(items=[item]),"verified"),
                ("db_write",dict(var="Lab",members={"flag":True}),"verified"),
                ("call",dict(method="PlcProgram.Write",params=dict(var='"Lab".flag',value=True)),"verified"),
                ("call",dict(method="Firmware.Extension",params={"x":1}),"accepted_unverified"),
                ("set_mode",dict(mode="run"),"changed"),
                ("set_time",dict(timestamp="2026-01-01T00:00:00Z"),"accepted_unverified"),
                ("acknowledge",dict(id="lab"),"accepted_unverified")]:
            tool="superplc_webapi_"+name
            n=len(client.writes)
            deny=api.dispatch_api(tool,args)
            self.assertFalse(deny["ok"],deny)
            self.assertEqual(deny["error"]["outcome"],"not_sent",deny)
            self.assertEqual(len(client.writes),n)
            event=self.approve_fixture()
            result=api.dispatch_api(tool,args)
            self.assertEqual(result["ok"],state!="changed",result)
            self.assertEqual(self.state(event),state)
            self.assertEqual(len(client.writes),n+1)
            client.value=False

    def web_receipt(self, svc, tool, args):
        name = "superplc_webapi_" + tool
        with self.assertRaises(guard.Blocked):
            svc.dispatch(name, args)
        event = self.approve_fixture()
        result = svc.dispatch(name, args)
        with self.g._db() as db:
            row = db.execute("SELECT state,observation FROM action WHERE id=?", (event,)).fetchone()
        return result, row["state"], json.loads(row["observation"])

    def test_web_readback_preserves_false_and_zero_and_filters_text(self):
        for value in (False, 0, 0.0, "-9223372036854775808", "lab text"):
            svc, client = self.web()
            client.value=True
            result, state, obs = self.web_receipt(svc, "write", dict(target='"Lab".flag',value=value))
            self.assertTrue(result["verified"])
            self.assertEqual(state, "verified")
            if value == "lab text":
                self.assertNotIn("readback", obs)
            else:
                self.assertIs(type(obs["readback"]), type(value))
                self.assertEqual(obs["readback"], value)
        with self.assertRaises(guard.Blocked):
            svc.dispatch("superplc_webapi_write", dict(target='"Lab".Password', value=1))
        self.assertEqual(len(client.writes),1)

    def test_web_batch_receipt_only_verified_points(self):
        svc, client = self.web()
        values = [False,0,True,1]
        reads = [[True,1,False,0], [True,1,False,0], [False,0,None,7]]
        client.batch = Mock(side_effect=[[dict(ok=v is not None,result=v) for v in group] for group in reads])
        args = dict(items=[dict(target='"Lab".Point'+str(i),value=v) for i,v in enumerate(values)])
        result, state, obs = self.web_receipt(svc, "write_many", args)
        self.assertEqual([r["outcome"] for r in result["items"]],
                         ["verified","verified","accepted_unverified","changed"])
        self.assertEqual(state, "changed")
        self.assertEqual(json.dumps(obs["readback"]), "[false, 0]")
        svc, client = self.web()
        client.batch = Mock(side_effect=[[dict(ok=True,result=1),dict(ok=True,result=2)],
                                         [dict(ok=True,result=1),dict(ok=True,result=2)],
                                         [dict(ok=True,result=0),dict(ok=False)]])
        result, state, obs = self.web_receipt(svc, "db_write", dict(var="Lab", members={"X":0,"Y":0}))
        self.assertEqual(state, "accepted_unverified")
        self.assertEqual(obs["readback"], [0])

    def test_web_mode_receipt_mismatch_and_unknown(self):
        for observed, expected in (("stop","changed"),("run","verified"),("unknown","accepted_unverified")):
            svc,client=self.web()
            actual=client._post
            def post(*a,**kw):
                result=actual(*a,**kw)
                if client.writes:
                    client.mode=observed
                return result
            client._post=post
            result,state,obs=self.web_receipt(svc,"set_mode",dict(mode="run"))
            self.assertEqual(state,expected)
            if expected=="accepted_unverified":
                self.assertNotIn("readback",obs)
                self.assertEqual(result["outcome"], "accepted_unverified")
            else:
                self.assertEqual(obs["readback"],observed)
            self.assertEqual(len(client.writes),1)

    def test_unguarded_public_transport_rejects_commands_and_ticket_posts(self):
        svc,client=self.web()
        with self.assertRaises(guard.Blocked):
            client.call("Firmware.Extension",{"x":1})
        with self.assertRaises(guard.Blocked):
            client.write_batch([("PlcProgram.Write",dict(var="x",value=True))])
        with self.assertRaises(guard.Blocked):
            with client.ticket_connection():
                self.fail("unscoped ticket")
        self.assertFalse(client.writes)

    def test_file_download_read_only_and_upload_content_bound(self):
        client=TicketClient()
        client._generation=uuid4().hex
        status=client.status
        client.status=lambda:dict(status(),connected=True,host="lab.invalid",port=443)
        svc=WebApiRuntimeService()
        svc._client=client
        path=self.root/"transfer.bin"
        file=dict(local_path=str(path),params=dict(resource="/UserFiles/lab"))
        tool="superplc_webapi_transfer"
        self.assertTrue(svc.dispatch(tool,dict(file,method="Files.Download"))["ok"])
        self.assertEqual(len(client.posts),1)
        with self.assertRaises(guard.Blocked):
            svc.dispatch(tool,dict(file,method="Files.Create"))
        event=self.approve_fixture()
        path.write_bytes(b"changed")
        with self.assertRaises(guard.Blocked):
            svc.dispatch(tool,dict(file,method="Files.Create"))
        self.assertEqual(len(client.posts),1)
        path.write_bytes(client.data)
        self.assertTrue(svc.dispatch(tool,dict(file,method="Files.Create"))["ok"])
        self.assertEqual(self.state(event),"verified")
        self.assertEqual(len(client.posts),2)

    def test_native_download_preconditions_and_unverified_return(self):
        svc=TiaOnlineService(NS(project=NS(Name="Lab"),plc_display_name="Sim"))
        provider=Mock()
        provider.Download.return_value=NS(State="Success")
        svc._download_provider=lambda:provider
        svc._select_configuration=lambda *a,**kw:"sim-station"
        svc.status=lambda:dict(online_state="Offline")
        sdk=NS(DownloadConfigurationDelegate=lambda f:f,
               DownloadOptions=NS(Software=2,Hardware=1,SoftwareOnlyChanges=4))
        with patch.dict(sys.modules,{"Siemens.Engineering.Download":sdk}):
            api=TiaApiFacade(svc)
            args=dict(download_scope="software",confirmation="DOWNLOAD_TO_PLC")
            denied=api.api_download_apply(**args)
            self.assertEqual(denied["data"]["dispatch"],"not_dispatched")
            provider.Download.assert_not_called()
            event=self.approve_fixture()
            self.assertTrue(api.api_download_apply(**args)["ok"])
            provider.Download.assert_called_once()
            self.assertEqual(self.state(event),"accepted_unverified")
            self.assertFalse(api.api_download_apply(**args)["ok"])
            provider.Download.assert_called_once()

    def test_hmi_apply_and_cancel_are_independent(self):
        h=HmiTransferService(lambda:dict(device_name="KTP900",tia_version="V18",hmi_kind="classic",
                                        hmi_connected=True),lambda **kw:dict(success=True),str(self.root))
        self.addCleanup(h.close)
        h._v18_bin=lambda:self.root
        h._helper_path=lambda:self.root/"inert.txt"
        h._helper_path().write_text("test")
        for f in h.REQUIRED_DLLS:
            (self.root/f).touch()
        p=h.preview(target_ip="192.0.2.1",start_runtime_after=False)
        token=p["transfer_token"]
        process=Mock(pid=1,returncode=0)
        process.poll.return_value=None
        process.terminate.side_effect=lambda:setattr(process.poll,"return_value",0)
        with patch("src.hmi_transfer_service.subprocess",NS(Popen=Mock(return_value=process))) as stub:
            with self.assertRaises(guard.Blocked):
                h.apply(transfer_token=token,confirmation=h.CONFIRMATION)
            self.assertIn(token,h._tokens)
            stub.Popen.assert_not_called()
            event=self.approve_fixture()
            job=h.apply(transfer_token=token,confirmation=h.CONFIRMATION)["job_id"]
            self.assertEqual(self.state(event),"accepted_unverified")
            with self.assertRaises(guard.Blocked):
                h.cancel(job,"CANCEL_HMI_TRANSFER")
            process.terminate.assert_not_called()
            event=self.approve_fixture()
            self.assertTrue(h.cancel(job,"CANCEL_HMI_TRANSFER")["canceled"])
            self.assertEqual(self.state(event),"verified")
            process.terminate.assert_called_once()
