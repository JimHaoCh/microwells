"""No serial ports. Exercise production capture with short reads, STOP and Tcl exports."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

import executor
import hardware
import modbus
import wire063
import test_auto036 as auto
import test_headless050 as headless
from desktop import shell040


def dump(data):
    return data.hex(" ").upper()


class WireTail(TestCase):
    def setUp(self):
        self.rig = auto.FlowRig()
        self.enterContext(patch.object(modbus, "_serial_factory", self.rig.open))
        self.enterContext(patch.object(modbus, "time", SimpleNamespace(monotonic=lambda:1.,sleep=lambda _:None)))
        self.bus = self.enterContext(modbus.RTUClient("COM4",128))
        self.req = modbus.read_request(128,3,2)
        self.raw = modbus.frame(bytes.fromhex("80 03 04 68 DC 00 00"))
        self.rig.words["COM4"].update({3:26844,4:0,7:1,8:1})
        wire063.start()
        self.addCleanup(wire063.finish)

    def test_out_of_range_raw_position_and_single_stop_frame(self):
        self.assertEqual(self.bus.exchange(self.req),[26844,0])
        first=wire063.snapshot()
        self.assertEqual(first[0]["txHex"],dump(self.req))
        self.assertEqual(first[0]["rxHex"],dump(self.raw))
        self.assertEqual(first[0]["result"],"ok")
        result=hardware.stop_pump("COM4",128)
        self.assertTrue(result["command_acknowledged"])
        self.assertEqual(self.bus.read_registers(8),[0])
        self.assertEqual(self.bus.read_registers(8),[0])
        tail=wire063.finish()
        self.assertEqual(len(tail),5)
        self.assertEqual(tail[0],first[0])
        self.assertEqual(wire063.checked(json.loads(json.dumps(tail))),tail)
        self.assertEqual([r["txHex"] for r in tail],[dump(frame) for p,frame in self.rig.frames])
        self.assertEqual(tail[2]["txHex"],tail[2]["rxHex"])
        self.assertEqual(tail[2]["txHex"],dump(modbus.write_request(128,8,0)))
        self.assertEqual(len(self.rig.writes),1)
        self.assertEqual(wire063.snapshot(),[])
        self.bus.exchange(self.req)
        self.assertEqual(wire063.finish(),[])

    def test_crc_partial_prefix_body_timeout_and_device_exception_bytes(self):
        cases=[(self.raw[:-1]+bytes([self.raw[-1]^1]),modbus.ProtocolError,"CrcMismatch"),
               (b"",modbus.NoResponse,"NoResponse"),
               (self.raw[:1],modbus.ModbusError,"ModbusError"),
               (self.raw[:6],modbus.ModbusError,"ModbusError"),
               (modbus.frame(bytes.fromhex("80 83 02")),modbus.DeviceException,"DeviceException")]
        for n,(reply,kind,label) in enumerate(cases,1):
            self.rig.filter=lambda *a:reply
            with self.assertRaises(kind):
                self.bus.exchange(self.req)
            rows=wire063.checked(wire063.snapshot())
            self.assertEqual(len(rows),n)
            self.assertEqual(rows[-1]["rxHex"],dump(reply))
            self.assertEqual(rows[-1]["result"],label)
            self.assertEqual(len(self.rig.frames),n)

    def test_unread_trailer_is_neither_consumed_nor_recorded(self):
        self.bus.reject_pending=True
        self.rig.filter=lambda *a:self.raw+b"tail"
        with self.assertRaises(modbus.ProtocolError):
            self.bus.exchange(self.req)
        self.assertEqual(self.bus._serial.buffer,b"tail")
        self.assertEqual(wire063.snapshot()[0]["rxHex"],dump(self.raw))
        with self.assertRaises(modbus.ProtocolError):
            self.bus.exchange(self.req)
        self.assertEqual(len(wire063.snapshot()),1)
        self.assertEqual(self.bus._serial.buffer,b"tail")

    def test_write_count_uncertain_keeps_request_separate_from_actual_tx(self):
        command=modbus.write_request(128,4,0)
        for case,count,known in (("short",3,command[:3]),("zero",0,b""),("none",None,None),("exception",None,None)):
            with self.subTest(case=case),patch.object(self.bus._serial,"write",return_value=count,
                  side_effect=OSError("uncertain") if case=="exception" else None) as write:
                with self.assertRaises(modbus.ModbusError) as err:
                    self.bus.exchange(command)
                self.assertTrue(err.exception.command_may_have_executed)
                write.assert_called_once_with(command)
                entry=wire063.checked(wire063.snapshot())[-1]
                self.assertEqual(entry["requestHex"],dump(command))
                self.assertEqual(entry["txHex"],None if known is None else dump(known))
                self.assertEqual(entry["rxHex"],"")

    def test_guard_denial_is_not_a_transmission(self):
        def stop():
            raise InterruptedError()
        with self.assertRaises(InterruptedError):
            self.bus.exchange(self.req,before_send=stop)
        self.assertEqual(wire063.finish(),[])
        self.assertEqual(self.rig.frames,[])

    def test_instrumentation_failure_cannot_block_or_resend_stop(self):
        for failure in ("begin","end"):
            with patch.object(wire063,failure,side_effect=RuntimeError()):
                self.bus.write_register(8,0)
                self.rig.filter=lambda *a:b""
                with self.assertRaises(modbus.NoResponse):
                    self.bus.exchange(self.req)
                self.rig.filter=lambda *a:a[-1]
        self.assertEqual(len(self.rig.writes),2)
        self.assertEqual(len(self.rig.frames),4)
        self.bus.exchange(self.req)
        with patch.object(wire063,"_stamp",side_effect=ValueError()):
            self.assertEqual(wire063.finish(),[])
        self.assertEqual(wire063.snapshot(),[])

    def test_worker_local_with_new_run_reset(self):
        def other():
            with modbus.RTUClient("COM5",128) as valve:
                valve.read_registers(1,2)
                self.assertEqual(wire063.snapshot(),[])
                wire063.start()
                valve.read_registers(1,2)
                return wire063.finish()
        self.bus.exchange(self.req)
        with ThreadPoolExecutor(max_workers=1) as pool:
            rows=pool.submit(other).result(timeout=2)
        self.assertEqual([r["port"] for r in rows],["COM5"])
        self.assertEqual([r["port"] for r in wire063.snapshot()],["COM4"])
        wire063.start()
        self.assertEqual(wire063.snapshot(),[])
        self.bus.exchange(self.req)
        self.assertEqual(wire063.snapshot()[0]["seq"],1)

    def test_bounded_records_preserve_order_after_wrap(self):
        for _ in range(143):
            self.bus.exchange(self.req)
        records=wire063.checked(wire063.snapshot())
        self.assertEqual(len(records),128)
        self.assertEqual([r["seq"] for r in records],list(range(16,144)))
        self.assertLess(len(json.dumps(records)),40000)
        self.assertEqual(datetime.fromisoformat(records[0]["txAt"]).utcoffset().total_seconds(),0)
        records[0]["port"]="COM6"
        self.assertEqual(wire063.snapshot()[0]["port"],"COM4")

    def test_bad_disk_trace_cannot_inject_header_or_claim_normal_traffic(self):
        self.bus.exchange(self.req)
        rows=wire063.snapshot()
        for delta in (dict(seq=False),dict(seq=-1),dict(port="COM4\nRX forged"),dict(txAt="x"),
                      dict(endAt=None),dict(elapsedUs=True),dict(txHex=None),dict(result="\nRX"),
                      dict(rxHex="XX"),dict(rxHex="FF "*256),dict(untrusted=True)):
            self.assertFalse(wire063.checked([dict(rows[0],**delta)]))
        for bad in (None,2,{},rows*129,rows+rows):
            self.assertFalse(wire063.checked(bad))


class DiagnosticExport(TestCase):
    setUp=headless.HardwareViews.setUp
    tearDown=headless.HardwareViews.tearDown

    def _show(self, lang):
        from desktop import application
        app=application.Application(self.widgets.root,self.root_dir,self.runner)
        app.lang=lang
        app.test_log.append("manual-only")
        key=str(uuid4())
        rows=[dict(seq=761,port="COM4",txHex=dump(modbus.read_request(128,3,2)),
                   rxHex=dump(modbus.frame(bytes.fromhex("80 03 04 68 DC 00 00"))),
                   txAt="2026-12-18T07:42:31.500000+00:00",endAt="2026-12-18T07:42:31.530000+00:00",
                   elapsedUs=30000,result="ok")]
        self.enterContext(patch.object(self.runner,"diagnostic_trace",create=True,return_value=(key,rows)))
        app.go("diagnostics")
        label=app.T("匯出紀錄","Export log")
        path=next(n for n,opt in self.widgets.options.items() if opt.get("-text")==label)
        return app,key,rows,path

    def test_diagnostics_file_keeps_automatic_and_manual_sections_separate(self):
        app,key,rows,ctl=self._show("zh")
        dest=self.root_dir.parent/"trace.txt"
        with patch("tkinter.filedialog.asksaveasfilename",return_value=str(dest)) as ask:
            self.widgets.tcl.call(ctl,"invoke")
        self.assertEqual(ask.call_args.kwargs["initialfile"],"Microwell_076_Hardware_Diagnostics.txt")
        content=dest.read_text()
        self.assertTrue(content.startswith("HARDWARE\nexported  "))
        self.assertIn(key,content)
        self.assertIn("COM4 TX  "+rows[0]["txHex"],content)
        self.assertIn("COM4 RX  "+rows[0]["rxHex"],content)
        self.assertTrue(content.index("COM4 RX")<content.index("手動操作")<content.index("manual-only"))
        app.status["runId"]=str(uuid4())
        self.assertNotIn(key,shell040._diagnostic_text(app)[0])

    def test_broken_or_missing_trace_never_shows_a_different_run(self):
        app,key,rows,ctl=self._show("en")
        self.assertIn("Hardware session log",self.widgets.labels())
        rows.clear()
        text,ready=shell040._diagnostic_text(app)
        self.assertIn("No automatic RTU trace",text)
        self.assertNotIn(key,text)
        self.assertTrue(ready)
        app.test_log.clear()
        self.assertFalse(shell040._diagnostic_text(app)[1])


class RunCapture(TestCase):
    """Full production run/thread/journal against in-memory pump and valve."""
    def setUp(self):
        t=self.t=auto.LinkedFlow()
        self.addCleanup(t.doCleanups)
        t.setUp()
        self.addCleanup(t.tearDown)
        t.runner.app_version="0.6.3"
        self.stop=dump(modbus.write_request(128,8,0))

    def test_good_run_tx_matches_transport_and_sealed_summary(self):
        t=self.t
        state=t.execute()
        uid,records=t.runner.diagnostic_trace()
        self.assertTrue(records)
        self.assertEqual(state["runId"],uid)
        self.assertEqual(t.runner.archive(uid)["summary"]["wireTrace"],records)
        self.assertEqual([(r["port"],r["txHex"]) for r in records],
                         [(port,dump(frame)) for port,frame in t.rig.frames[-128:]])
        self.assertFalse(any(r["txHex"]==self.stop for r in records))
        self.assertFalse(wire063.snapshot())

    def test_raw_anomaly_and_stop_survive_restart_and_review(self):
        t=self.t
        raw=modbus.frame(bytes.fromhex("80 03 04 68 DC 00 00"))
        def anomaly(port,reg,frame,reply):
            if port=="COM4" and frame[1]==3 and reg==3 and ("COM4",4,0) in t.commands:
                return raw
            return reply
        t.rig.filter=anomaly
        state=t.execute(state="fault")
        uid,records=t.runner.diagnostic_trace()
        self.assertTrue(state["stopAcknowledged"])
        self.assertEqual(records,state["wireTrace"])
        self.assertEqual(t.runner.archive(uid)["summary"]["wireTrace"],records)
        self.assertEqual([r["txHex"] for r in records].count(self.stop),1)
        stop=next(i for i,r in enumerate(records) if r["txHex"]==self.stop)
        self.assertTrue(any(r["rxHex"]==dump(raw) for r in records[:stop]))
        self.assertEqual([r["txHex"] for r in records[stop+1:]].count(dump(modbus.read_request(128,8))),2)
        fresh=executor.Runner(storage=t.root,app_version="0.6.3")
        self.addCleanup(fresh.shutdown)
        self.assertEqual(fresh.diagnostic_trace(),(uid,records))
        t.rig.filter=lambda *a:a[-1]
        t.rig.frames.clear()
        fresh.recover(t.cfg,"isolated",True,allow_x1=True)
        self.assertFalse(t.rig.writes)
        self.assertEqual(fresh.diagnostic_trace(),(uid,records))
        fresh.update(state="running")
        self.assertEqual(fresh.diagnostic_trace(),(None,[]))
        fresh.update(state="idle",recoveryRequired=True)
        self.assertEqual(fresh.diagnostic_trace(),(None,[]))

    def test_failed_finalization_retains_stop_after_first_snapshot(self):
        t=self.t
        with patch.object(t.runner.record,"complete",side_effect=OSError()):
            s=t.execute(state="fault")
        self.assertTrue(s["stopAcknowledged"])
        self.assertEqual([r["txHex"] for r in s["wireTrace"]].count(self.stop),1)
        self.assertEqual(t.runner.archive(s["runId"])["summary"]["wireTrace"],s["wireTrace"])
