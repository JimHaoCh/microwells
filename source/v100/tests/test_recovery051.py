"""Regression checks for the 0.5.1 service. No real adapters, no GUI or bench imports."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

import executor
import hardware
import manual034
import modbus
import pump036
from desktop import model, rc_recover as rc, rc_route, recovery051 as svc
from run_record import RunRecord
from test_manual034 import NoDelayEvent
from test_pump036 import PumpRig


# Echo from the vendor's Hard Return trace. Ordinary Set Position 0 is distinct.
HOME = bytes.fromhex("80 06 00 04 FF FF D7 AA")
STOP = modbus.write_request(128, 8, 0)
EMPTY = modbus.write_request(128, 4, 0)
ALIGN = modbus.write_request(128, 4, 113)


class ServiceRig(PumpRig):
    def reply(self, port, frame):
        if port == "COM4" and frame == HOME:
            self.frames.append((port, frame))
            self.words[port].update({3: 0, 4: 0, 8: 0})
            return self.after_write(port, 4, 65535, frame)
        return super().reply(port, frame)


class RecoveryService(TestCase):
    def setUp(self):
        self.rig = ServiceRig()
        self.enterContext(patch.object(hardware, "enumerate_ports", lambda: self.rig.ports))
        self.enterContext(patch.object(modbus, "_serial_factory", self.rig.open))
        self.enterContext(patch.object(modbus, "time", SimpleNamespace(monotonic=time.monotonic, sleep=lambda _: None)))
        self.root = Path(self.enterContext(TemporaryDirectory())) / "MicrowellFlow"
        self.cfg = model.default_project()["hardware"]
        self.cfg["pump"]["port"], self.cfg["valve"]["port"] = "COM4", "COM5"
        self.cfg["usbPairing"] = manual034._bindings(self.cfg)
        self.pump, self.valve = self.rig.words.values()
        self.pump.update({3:113, 4:114, 7:1, 8:0})
        self.valve.update({1:1, 2:1})
        self.cancel = NoDelayEvent()
        self.runner = executor.Runner(storage=self.root)
        self.stroke = self.root / pump036.PENDING

    def tearDown(self):
        self.assertTrue(all(w.closed for w in self.rig.wires))
        self.assertTrue(all(port == "COM4" for port, frame in self.rig.writes))

    def incident(self):
        record = RunRecord(self.root)
        self.run_id = str(uuid4())
        record.acquire()
        try:
            record.prepare(dict(runId=self.run_id, projectSnapshot={"hardware":self.cfg},
                deviceIdentities={"pump":list(executor.X1_PUMP),"valve":list(manual034.TYPE_ONE)}))
            record.begin(self.run_id)
            record.append(dict(interrupted=True, summary=dict(state="fault", valvePort=1,
                pumpPositionUl=114, phase="pulse_on", interruptedMotion="dispense",
                interruptedPort=1, faultDevice="pump", stopAcknowledged=True)))
        finally:
            record.release()
        self.runner = executor.Runner(storage=self.root)
        return self.read()

    def manual(self):
        self.root.mkdir(exist_ok=True)
        self.stroke.write_text(json.dumps(dict(run_id=None, standalone=False, start=0,
            target=100, rate=60, port=1, binding=pump036._bind(self.cfg, False),
            identities=[list(executor.X1_PUMP),list(manual034.TYPE_ONE)])),encoding="utf8")
        self.pump.update({3:34, 4:100})
        self.valve.update({1:0, 2:0})
        return self.read()

    def args(self):
        return self.cfg, "isolated", self.root, self.runner, self.cancel, "zh"

    def read(self):
        return rc.inspect(*self.args())

    def options(self, r):
        return svc.options(self.cfg, "isolated", self.root, r)

    def act(self, action, r, **changes):
        kwargs = dict(action=action, confirmed=True, allow_x1=r.x1, waste_port=r.port,
                      primed=True, zero_known=action!="home", home_understood=action=="home")
        return svc.perform(*self.args(), r, **{**kwargs, **changes})

    def assert_writes(self, *commands):
        self.assertEqual(self.rig.writes, [("COM4", frame) for frame in commands])

    def paired_reads_after(self, command):
        tail=self.rig.frames[self.rig.frames.index(("COM4", command))+1:]
        for port, reg in (("COM4",3), ("COM4",7), ("COM5",1)):
            self.assertGreaterEqual(tail.count((port,modbus.read_request(128,reg,2))),2)

    def resolve(self):
        self.assertTrue(svc.pending(self.root))
        r=self.read()
        self.assertIn("resolve",self.options(r))
        writes=self.rig.writes
        self.act("resolve", r)
        self.assertEqual(writes,self.rig.writes)
        self.assertFalse(svc.pending(self.root))

    def test_p1_align_then_independent_empty_no_extra_dose_or_resume(self):
        r=self.incident()
        self.assertEqual((r.kind,r.port,r.position,r.target),("run",1,113,114))
        self.assertIn("align",self.options(r))
        self.assertNotIn("empty",self.options(r))
        self.act("align", r)
        self.assert_writes(ALIGN)
        self.paired_reads_after(ALIGN)
        self.resolve()
        self.assertTrue(self.runner.snapshot()["recoveryRequired"])
        self.assertEqual((self.pump[3],self.pump[4]),(113,113))
        r=self.read()
        self.assertIn("empty",self.options(r))
        self.assertNotIn("align",self.options(r))
        self.act("empty",r)
        self.paired_reads_after(EMPTY)
        self.assertTrue(self.runner.snapshot()["recoveryRequired"])
        self.resolve()
        self.assertFalse(self.runner.snapshot()["recoveryRequired"])
        self.assertEqual(self.runner.archive(self.run_id)["archiveState"],"incomplete")
        commands=[f for _,f in self.rig.writes]
        self.assertIn(commands,([ALIGN,EMPTY],[ALIGN,modbus.write_request(128,7,1),EMPTY]))

    def test_p1_home_intent_synced_before_tx_and_readonly_review_after_restart(self):
        r=self.incident()
        self.assertIn("home",self.options(r))
        def check_intent(port,reg,value,frame):
            self.assertTrue(svc.pending(self.root))
            self.assertTrue(self.runner.record.marker.exists())
            return frame
        self.rig.after_write=check_intent
        self.act("home",r)
        self.paired_reads_after(HOME)
        self.assertTrue(self.runner.record.marker.exists())
        self.runner=executor.Runner(storage=self.root)
        self.resolve()
        self.assertFalse(self.runner.record.marker.exists())
        self.assert_writes(HOME)

    def test_p0_34_100_to_p8_requires_valve_proof_then_can_home(self):
        r=self.manual()
        for action in ("home","align","empty"):
            self.assertNotIn(action,self.options(r))
            with self.assertRaises(ValueError):
                self.act(action,r)
        self.assert_writes()
        rc_route.select_waste(*self.args(),r,confirmed=True,pressure_clear=True,waste_clear=True,allow_x1=True)
        self.assertEqual(self.rig.writes,[("COM5",modbus.write_request(128,2,8))])
        self.rig.frames.clear()
        r=self.read()
        self.assertEqual((r.kind,r.port,r.position,r.target),("manual",8,34,100))
        self.assertIn("home",self.options(r))
        self.act("home",r)
        self.assertTrue(self.stroke.exists())
        self.resolve()
        self.assertFalse(self.stroke.exists())
        self.assert_writes(HOME)

    def test_unconfirmed_change_of_manual_port_must_not_allow_home(self):
        self.manual()
        self.valve.update({1:8,2:8})
        r=self.read()
        self.assertNotIn("home",self.options(r))
        with self.assertRaises(ValueError):
            self.act("home",r)
        self.assert_writes()

    def test_home_no_bypass_for_missing_or_nonboolean_authorization(self):
        r=self.incident()
        for key in ("confirmed","allow_x1","primed","home_understood"):
            for v in (False,None,1,"yes"):
                with self.subTest(key=key,value=v), self.assertRaises(ValueError):
                    self.act("home",r,**{key:v})
        for port in (None,True,0,8,"1"):
            with self.subTest(port=port), self.assertRaises(ValueError):
                self.act("home",r,waste_port=port)
        with self.assertRaises(ValueError):
            self.act("align",r,zero_known=False)
        with self.assertRaises(ValueError):
            self.act("empty",r)
        self.assertFalse(svc.pending(self.root))
        self.assert_writes()

    def test_stale_preflight_rejects_changes_at_worker(self):
        r=self.incident()
        for obj,diff in ((self.pump,{3:112}), (self.pump,{4:115}), (self.pump,{8:1}),
                         (self.valve,{1:8,2:8}), (self.pump,{31:3}), (self.valve,{31:3}),
                         (self.rig.ports[0],{"location":"changed"})):
            with self.subTest(change=diff),patch.dict(obj,diff),self.assertRaises((ValueError,modbus.ModbusError,hardware.HardwareError)):
                self.act("home",r)
        self.assertFalse(svc.pending(self.root))
        self.assert_writes()

    def test_f12_before_home_aborts_without_writing(self):
        r=self.incident()
        self.cancel.set()
        with self.assertRaises((InterruptedError,ValueError)):
            self.act("home",r)
        self.assert_writes()
        self.assertTrue(self.runner.record.marker.exists())

    def test_f12_after_home_stops_monitoring_only(self):
        r=self.incident()
        def cancel(port,reg,value,frame):
            self.cancel.set()
            return frame
        self.rig.after_write=cancel
        with self.assertRaises((InterruptedError,ValueError)):
            self.act("home",r)
        self.assertTrue(svc.pending(self.root))
        self.assertTrue(self.runner.record.marker.exists())
        self.assert_writes(HOME)

    def test_hard_return_lost_ack_no_stop_no_retry_after_restart(self):
        r=self.incident()
        self.rig.after_write=lambda *args:b""
        with self.assertRaises(ValueError):
            self.act("home",r)
        self.assertTrue(svc.pending(self.root))
        self.runner=executor.Runner(storage=self.root)
        with self.assertRaises(ValueError):
            self.act("home",self.read())
        self.assertTrue(self.runner.record.marker.exists())
        self.assert_writes(HOME)

    def test_lost_align_echo_must_stop_once_and_retain_lock(self):
        r=self.incident()
        self.rig.after_write=lambda port,reg,value,frame: b"" if reg==4 else frame
        with self.assertRaises(ValueError):
            self.act("align",r)
        self.assertTrue(svc.pending(self.root))
        self.assertTrue(self.runner.record.marker.exists())
        self.assert_writes(ALIGN,STOP)

    def test_home_cannot_be_replayed_or_unlocked_on_confirmation_alone(self):
        r=self.incident()
        self.act("home",r)
        with self.assertRaises(ValueError):
            self.act("home",r)
        now=self.read()
        for kw in ({"zero_known":False},{"confirmed":False},{"waste_port":8}):
            with self.subTest(kw=kw), self.assertRaises(ValueError):
                self.act("resolve",now,**kw)
        self.assertTrue(self.runner.record.marker.exists())
        self.assertTrue(svc.pending(self.root))
        self.assert_writes(HOME)

    def test_verify_rejects_route_or_position_change(self):
        self.act("home",self.incident())
        now=self.read()
        for obj,diff in ((self.valve,{1:8,2:8}), (self.pump,{3:8,4:8}), (self.pump,{8:1})):
            with self.subTest(change=diff), patch.dict(obj,diff), self.assertRaises(ValueError):
                self.act("resolve",now)
        self.assertTrue(svc.pending(self.root))
        self.assertTrue(self.runner.record.marker.exists())
        self.assert_writes(HOME)

    def test_idle_home_with_zero_readings_still_needs_physical_confirmation(self):
        self.valve.update({1:8,2:8})
        self.pump.update({3:0,4:0})
        r=self.read()
        self.assertEqual(r.kind,"idle")
        self.assertIn("home", self.options(r))
        self.assertNotIn("empty", self.options(r))
        self.act("home",r)
        self.assertTrue(svc.pending(self.root))
        with self.assertRaises(ValueError):
            self.act("resolve", self.read(), zero_known=False)
        self.resolve()
        self.assert_writes(HOME)

    def test_f12_during_normal_empty_uses_stop_and_keeps_service_lock(self):
        self.pump.update({3:113,4:113,7:2})
        r=self.incident()
        def cancel(port,reg,value,frame):
            if reg==4:
                self.cancel.set()
            return frame
        self.rig.after_write=cancel
        with self.assertRaises((InterruptedError,ValueError)):
            self.act("empty",r)
        self.assert_writes(modbus.write_request(128,7,1), EMPTY, STOP)
        self.assertTrue(self.runner.record.marker.exists())
        self.assertTrue(svc.pending(self.root))

    def test_corrupted_service_marker_never_allows_write_or_unlock(self):
        r=self.incident()
        self.act("home",r)
        now=self.read()
        pending=self.root/"recovery051.pending"
        self.assertTrue(pending.is_file())
        pending.write_bytes(b"{")
        for action in ("resolve","home","align","empty"):
            with self.subTest(action=action),self.assertRaises(ValueError):
                self.act(action,now)
        self.assertTrue(svc.pending(self.root))
        self.assertTrue(self.runner.record.marker.exists())
        self.assert_writes(HOME)

    def test_partial_empty_with_verified_stop_can_change_to_home_once(self):
        self.pump.update({3:113,4:113})
        r=self.incident()
        def partial(port,reg,value,frame):
            if reg==4:
                self.pump.update({3:82,4:0})
                self.cancel.set()
            return frame
        self.rig.after_write=partial
        with self.assertRaises(ValueError):
            self.act("empty",r)
        self.assert_writes(EMPTY,STOP)
        self.cancel.clear()
        self.rig.after_write=lambda *a:a[-1]
        self.runner=executor.Runner(storage=self.root)
        r=self.read()
        self.assertEqual(self.options(r),("home",))
        for act in ("empty","align","resolve"):
            with self.assertRaises(ValueError):
                self.act(act,r)
        with self.assertRaises(ValueError):
            self.act("home",r,home_understood=False)
        self.act("home",r)
        with self.assertRaises(ValueError):
            self.act("home",r)
        self.resolve()
        self.assertFalse(self.runner.snapshot()["recoveryRequired"])
        self.assert_writes(EMPTY,STOP,HOME)

    def test_no_new_action_after_unacknowledged_stop_or_uncertain_return(self):
        def failed(*args):
            self.pump.update({3:113,4:114})
            return b""
        self.rig.after_write=failed
        with self.assertRaises(ValueError):
            self.act("align",self.incident())
        r=self.read()
        self.assertFalse(self.options(r))
        self.assert_writes(ALIGN,STOP)
        self.assertTrue(svc.pending(self.root))

    def test_home_that_did_not_return_cannot_be_repeated(self):
        def not_arrived(*args):
            self.pump.update({3:113,4:114})
            return b""
        self.rig.after_write=not_arrived
        with self.assertRaises(ValueError):
            self.act("home",self.incident())
        self.runner=executor.Runner(storage=self.root)
        r=self.read()
        self.assertFalse(self.options(r))
        with self.assertRaises(ValueError):
            self.act("home",r)
        self.assert_writes(HOME)
        self.assertTrue(svc.pending(self.root))

    def test_home_silence_only_repeats_read_and_requires_two_good_readbacks(self):
        old=self.rig.reply
        missed=[]
        def silence(port,frame):
            if (self.rig.writes and port=="COM4" and frame[1]==3
                    and frame[2:4]==b'\0\x03' and len(missed)<2):
                missed.append(frame)
                return b""
            return old(port,frame)
        r=self.incident()
        with patch.object(self.rig,"reply",silence):
            self.act("home",r)
        self.assertEqual(len(missed),2)
        self.paired_reads_after(HOME)
        self.resolve()
        self.assert_writes(HOME)

    def test_damaged_home_reply_requires_readonly_followup(self):
        r=self.incident()
        self.rig.after_write=lambda *a:a[-1][:-2]
        with self.assertRaises(ValueError):
            self.act("home",r)
        self.assertTrue(self.runner.snapshot()["recoveryRequired"])
        self.assertEqual(self.options(self.read()),("resolve",))
        self.resolve()
        self.assert_writes(HOME)

    def test_stale_zero_home_consent_cannot_be_reused_after_resolution(self):
        self.pump.update({3:0,4:0})
        before=self.read()
        self.act("home",before)
        self.resolve()
        with self.assertRaises(ValueError):
            self.act("home",before)
        self.assert_writes(HOME)

    def test_new_port_at_zero_never_arms_automatic_home(self):
        self.incident()
        self.pump.update({3:0,4:114})
        self.valve.update({1:8,2:8})
        r=self.read()
        self.assertEqual(self.options(r),())
        with self.assertRaises(ValueError):
            self.act("home",r)
        self.assert_writes()

    def test_journal_creation_failure_leaves_original_interruption_untouched(self):
        r=self.incident()
        with patch.object(svc,"write_new",side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.act("home",r)
        self.assert_writes()
        self.assertTrue(self.runner.record.marker.exists())

    def test_manual_p8_stopped_target_conflict_with_receipt_is_reconciled(self):
        r=self.manual()
        rc_route.select_waste(*self.args(),r,confirmed=True,pressure_clear=True,waste_clear=True,allow_x1=True)
        self.rig.frames.clear()
        self.act("align",self.read())
        self.resolve()
        self.assertFalse(self.stroke.exists())
        self.assertEqual((self.pump[3],self.pump[4]),(34,34))
        self.assert_writes(modbus.write_request(128,4,34))

    def test_original_run_and_interrupted_drain_after_homing_close_separately(self):
        self.incident()
        self.stroke.write_text(json.dumps(dict(run_id=self.run_id,standalone=False,start=115,
            target=0,rate=60,port=1,binding=self.cfg["usbPairing"],
            identities=[list(executor.X1_PUMP),list(manual034.TYPE_ONE)])))
        self.pump.update({3:72,4:0})
        self.act("home",self.read())
        self.resolve()
        self.assertFalse(self.stroke.exists())
        self.assertFalse(self.runner.record.marker.exists())
        self.assert_writes(HOME)

    def test_outside_original_manual_range_no_align(self):
        self.manual()
        self.valve.update({1:1,2:1})
        self.pump.update({3:234,4:100})
        r=self.read()
        self.assertEqual(self.options(r),("home",))
        with self.assertRaises(ValueError):
            self.act("align",r)
        self.assert_writes()

    def test_saved_different_target_no_align(self):
        self.incident()
        self.runner.status["requestedTargetUl"]=51
        r=self.read()
        self.assertEqual(self.options(r),("home",))
        with self.assertRaises(ValueError):
            self.act("align",r)
        self.assert_writes()

    def test_idle_service_retires_after_review_without_post_release_io(self):
        self.act("home",self.read())
        now=self.read()
        with patch.object(rc,'inspect',side_effect=AssertionError('unexpected later access')):
            self.act("resolve",now)
        self.assertFalse(svc.pending(self.root))
        self.assert_writes(HOME)

    def test_new_position_during_journal_flush_vetoes_command(self):
        r=self.incident()
        original=svc.write_new
        def redirect(path,data):
            original(path,data)
            if path.name=="recovery051.pending":
                self.pump[3]=111
        with patch.object(svc,'write_new',redirect):
            with self.assertRaises(ValueError):
                self.act("home",r)
        self.assertFalse(svc.pending(self.root))
        self.assertTrue(self.runner.record.marker.exists())
        self.assert_writes()
