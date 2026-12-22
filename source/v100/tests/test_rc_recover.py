"""RC1 recovery interlocks. All ports and devices in these tests are fakes."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

import executor
import hardware
import manual034
import modbus
import pump036
from desktop import bench040, rc_recover as rc
from desktop.model import default_project
from run_record import RunRecord
from test_manual034 import NoDelayEvent
from test_pump036 import PumpRig


class RecoveryCase(unittest.TestCase):
    def setUp(self):
        self.rig = PumpRig()
        self.enterContext(patch.object(hardware, "enumerate_ports", lambda: self.rig.ports))
        self.enterContext(patch.object(modbus, "_serial_factory", self.rig.open))
        self.enterContext(patch.object(modbus, "time", SimpleNamespace(monotonic=time.monotonic, sleep=lambda s: None)))
        self.enterContext(patch.object(bench040, "_bench", None))
        self.root = Path(self.enterContext(TemporaryDirectory())) / "MicrowellFlow"
        self.cfg = default_project()["hardware"]
        self.cfg["pump"]["port"], self.cfg["valve"]["port"] = "COM4", "COM5"
        self.cfg["usbPairing"] = manual034._bindings(self.cfg)
        self.pump, self.valve = self.rig.words.values()
        self.pump.update({3:117, 4:117})
        self.valve.update({1:1, 2:1})
        self.runner = executor.Runner(storage=self.root)
        self.cancel = NoDelayEvent()
        self.stroke = self.root / pump036.PENDING
        self.key = str(uuid4())

    def tearDown(self):
        self.assertTrue(all(w.closed for w in self.rig.wires))
        self.assertTrue(all(port == "COM4" for port, frame in self.rig.writes))

    def interrupt(self, *, x1=True):
        record = RunRecord(self.root)
        record.acquire()
        try:
            snapshot = {"runId": self.key, "projectSnapshot":{"hardware":self.cfg}}
            if x1:
                snapshot["deviceIdentities"] = {"pump":list(executor.X1_PUMP),
                                                "valve":list(manual034.TYPE_ONE)}
            record.prepare(snapshot)
            record.begin(self.key)
            record.append({"interrupted":True,"summary":{"state":"stopped","pumpPositionUl":117,
                           "valvePort":1,"phase":"pulse_off","stopAcknowledged":True}})
        finally:
            record.release()
        self.runner = executor.Runner(storage=self.root)

    def pending(self, standalone=False):
        self.root.mkdir(exist_ok=True)
        self.stroke.write_text(json.dumps(dict(run_id=self.runner.status.get("runId"), standalone=standalone,
            start=120, target=0, rate=60, port=None if standalone else 1,
            binding=pump036._bind(self.cfg, standalone),
            identities=[list(executor.X1_PUMP), None if standalone else list(manual034.TYPE_ONE)])), encoding="utf8")

    def args(self):
        return (self.cfg, "isolated", self.root, self.runner, self.cancel, "zh")

    def check(self):
        return rc.inspect(*self.args())

    def dispense(self, previous, **changes):
        options = dict(confirmed=True, zero_known=True, isolated=True, allow_x1=previous.x1)
        return rc.drain(*self.args(), previous, **{**options, **changes})

    def release(self, previous, **changes):
        options = dict(confirmed=True, zero_known=True, allow_x1=previous.x1)
        return rc.unlock(*self.args(), previous, **{**options, **changes})

    def test_p1_117_pulse_off_return_then_unlock(self):
        self.interrupt()
        before = self.check()
        self.assertEqual((before.kind,before.position,before.target,before.port), ("run",117,117,1))
        self.assertTrue(before.can_drain)
        self.assertFalse(before.can_unlock)
        self.assertEqual(self.rig.writes, [])
        with self.assertRaises(ValueError):
            self.release(before)
        result = self.dispense(before)
        self.assertTrue(result.passed, result.summary)
        self.assertTrue(self.runner.snapshot()["recoveryRequired"])
        self.assertEqual(self.runner.snapshot()["pumpPositionUl"], 117)
        zero = self.check()
        self.assertTrue(zero.can_unlock)
        self.assertFalse(zero.can_drain)
        result = self.release(zero)
        self.assertFalse(result["recoveryRequired"])
        self.assertEqual(result["state"], "idle")
        self.assertEqual([f for _,f in self.rig.writes],
                         [modbus.write_request(128,7,1), modbus.write_request(128,4,0)])
        archive = self.runner.archive(self.key)
        self.assertEqual(archive["archiveState"], "incomplete")
        self.assertEqual([e["kind"] for e in archive["recoveryEvents"]],
                         ["drain_intent","drain_position_confirmed","recovery_verified"])

    def test_confirmation_is_mandatory_and_exact(self):
        self.interrupt()
        previous = self.check()
        for key in ["confirmed","isolated","zero_known","allow_x1"]:
            for value in (False, 1, None, "true"):
                with self.subTest(key=key,value=value), self.assertRaises(ValueError):
                    self.dispense(previous, **{key:value})
        self.assertEqual(self.rig.writes, [])

    def test_recheck_rejects_changes_before_drain(self):
        self.interrupt()
        prev = self.check()
        for obj, diff in [(self.pump, {3:116,4:116}), (self.pump, {4:119}), (self.pump,{8:1}),
                          (self.valve,{1:8,2:8}), (self.rig.ports[0],{"location":"elsewhere"}),
                          (self.valve,{31:4}), (self.valve,{29:8}), (self.pump,{30:255})]:
            with self.subTest(diff=diff), patch.dict(obj,diff), self.assertRaises((ValueError,modbus.ModbusError)):
                self.dispense(prev)
        self.assertEqual(self.rig.writes, [])

    def test_read_only_when_target_different_or_moving(self):
        self.interrupt()
        for diff in [{4:120}, {8:1}]:
            with patch.dict(self.pump,diff):
                result=self.check()
                self.assertFalse(result.can_drain or result.can_unlock)
        self.assertEqual(self.rig.writes, [])

    def test_alarm_and_unstable_sensors_keep_lock(self):
        self.interrupt()
        for obj, diff in [(self.valve,{31:1}),(self.pump,{31:1}),(self.valve,{2:8}),
                          (self.pump,{3:251,4:251}),(self.valve,{30:77})]:
            with patch.dict(obj,diff), self.assertRaises(ValueError):
                self.check()
        def drift(port, reg, count):
            if port == "COM4" and reg == 3:
                self.pump[3] -= 1
        self.rig.on_read = drift
        with self.assertRaises(ValueError):
            self.check()
        self.assertEqual(self.rig.writes, [])
        self.assertTrue(self.runner.record.marker.exists())

    def test_unacknowledged_stop_or_power_loss_requires_confirmation(self):
        self.interrupt()
        self.pump.update({3:0,4:0})
        r = self.check()
        for key in ["confirmed", "allow_x1", "zero_known"]:
            with self.assertRaises(ValueError):
                self.release(r, **{key:False})
        self.assertTrue(self.runner.record.marker.exists())
        self.assertEqual(self.rig.writes, [])

    def test_last_moment_route_change_cannot_release(self):
        self.interrupt()
        self.pump.update({3:0,4:0})
        r = self.check()
        def change(cfg):
            self.valve.update({1:8,2:8})
            return executor.SerialDriver(cfg)
        self.runner.driver_factory = change
        with self.assertRaises(ValueError):
            self.release(r)
        self.assertTrue(self.runner.record.marker.exists())
        self.assertEqual(self.rig.writes, [])

    def test_cancel_takes_priority_before_read_and_before_unlock(self):
        self.interrupt()
        self.cancel.set()
        with self.assertRaises(InterruptedError):
            self.check()
        self.assertEqual(self.rig.frames, [])
        self.cancel.clear()
        self.pump.update({3:0,4:0})
        r = self.check()
        def cancel(cfg):
            self.cancel.set()
            return executor.SerialDriver(cfg)
        self.runner.driver_factory = cancel
        with self.assertRaises(InterruptedError):
            self.release(r)
        self.assertTrue(self.runner.record.marker.exists())
        self.assertEqual(self.rig.writes, [])

    def test_cancelled_drain_sends_stop_no_repeat_and_leaves_both_locks(self):
        self.interrupt()
        def halt(port,register,value,frame):
            if register == 4:
                self.cancel.set()
            return frame
        self.rig.after_write = halt
        report = self.dispense(self.check())
        self.assertFalse(report.passed)
        self.assertTrue(report.stop_acknowledged)
        self.assertTrue(self.stroke.exists() and self.runner.record.marker.exists())
        self.assertEqual([f for _,f in self.rig.writes], [modbus.write_request(128,k,v)
                                                         for k,v in [(7,1),(4,0),(8,0)]])

    def test_interrupted_drain_requires_two_different_unlocks(self):
        self.interrupt()
        self.pending()
        self.pump.update({3:0,4:0})
        first = self.check()
        self.assertEqual(first.kind, "drain")
        self.assertTrue(first.can_unlock)
        self.assertTrue(self.release(first)["recoveryRequired"])
        self.assertFalse(self.stroke.exists())
        with self.assertRaises(ValueError):
            self.release(first)
        self.assertFalse(self.release(self.check())["recoveryRequired"])
        self.assertEqual(self.rig.writes, [])

    def test_manual_preserves_position_and_no_resume(self):
        self.pending()
        previous = self.check()
        self.assertEqual(previous.kind, "manual")
        self.assertTrue(previous.can_unlock)
        self.assertFalse(previous.can_drain)
        self.release(previous)
        self.assertFalse(self.stroke.exists())
        self.assertEqual(self.pump[3],117)
        current = self.check()
        self.assertEqual(current.kind, "idle")
        self.assertTrue(current.can_drain)
        self.assertEqual(self.rig.writes, [])

    def test_standalone_never_opens_valve(self):
        self.pending(standalone=True)
        r = self.check()
        self.assertIsNone(r.port)
        self.release(r)
        self.assertTrue(all(w.port=="COM4" for w in self.rig.wires))
        self.assertEqual(self.rig.writes, [])

    def test_pending_changed_or_corrupt_has_no_effect(self):
        self.pending()
        r=self.check()
        for text in [self.stroke.read_text()+" ", "{}", "broken"]:
            self.stroke.write_text(text)
            with self.assertRaises(ValueError):
                self.release(r)
        self.assertTrue(self.stroke.exists())
        self.assertEqual(self.rig.writes, [])

    def test_manual_mismatched_port_fails_at_both_layers(self):
        self.pending()
        self.valve.update({1:4,2:4})
        reading = self.check()
        self.assertEqual((reading.original_port, reading.port), (1, 4))
        self.assertFalse(reading.can_drain or reading.can_unlock or reading.can_close_reset)
        with self.assertRaises(ValueError):
            self.release(reading)
        report=pump036.run(self.cfg,"isolated",self.root,self.cancel,"zh",review=True)
        self.assertFalse(report.passed)
        self.assertTrue(self.stroke.exists())
        self.assertEqual(self.rig.writes, [])

    def test_valve_lock_cannot_be_cleared_here(self):
        self.interrupt()
        (self.root / manual034.PENDING).write_text("pending")
        with self.assertRaises(ValueError):
            self.check()
        self.assertEqual(self.rig.frames, [])

    def test_regular_type_eight_zero_may_unlock_at_p0(self):
        self.valve.update({1:0,2:0,29:8})
        self.pump.update({3:0,4:0})
        self.interrupt(x1=False)
        r=self.check()
        self.assertFalse(r.x1 or r.can_drain)
        self.assertTrue(r.can_unlock)
        self.assertEqual(self.release(r)["valvePort"],0)
        self.assertEqual(self.rig.writes, [])

    def test_inactive_lock_required(self):
        self.runner.status.update(state="running")
        with self.assertRaises(executor.ExecutionError):
            self.check()
        self.assertEqual(self.rig.frames, [])

    def shared_bus(self, *, x1=False):
        self.cfg.pop("usbPairing")
        self.cfg["valve"].update(port="COM4", address=129)
        self.valve.update({27:129,29:8})
        self.interrupt(x1=x1)
        reply = self.rig.reply
        def shared(port, frame):
            self.assertEqual(port, "COM4")
            self.assertEqual(frame[1], 3)
            self.assertEqual(modbus.crc16(frame), 0)
            if frame[0] == 128:
                return reply("COM4", frame)
            self.assertEqual(frame[0], 129)
            response = reply("COM5",modbus.frame(b"\x80"+frame[1:-2]))
            return modbus.frame(b"\x81"+response[1:-2])
        self.rig.reply = shared
        return (self.cfg,"shared",self.root,self.runner,self.cancel,"zh")

    def test_shared_bus_readonly_nonzero_then_zero_unlock(self):
        args = self.shared_bus()
        blocked = rc.inspect(*args)
        self.assertFalse(blocked.can_drain or blocked.can_unlock)
        with self.assertRaises(ValueError):
            rc.drain(*args, blocked, confirmed=True, isolated=True, zero_known=True)
        self.pump.update({3:0,4:0})
        zero = rc.inspect(*args)
        self.assertTrue(zero.can_unlock)
        result = rc.unlock(*args, zero, confirmed=True, zero_known=True)
        self.assertFalse(result["recoveryRequired"])
        self.assertEqual(self.rig.writes, [])

    def test_shared_bus_pending_or_config_change_rejected_before_io(self):
        args = self.shared_bus()
        for changed in ({"address":128},{"address":130},{"port":"COM7"},{"baudrate":19200}):
            with patch.dict(self.cfg["valve"],changed), self.assertRaises(ValueError):
                rc.inspect(*args)
        self.pending()
        with self.assertRaises(ValueError):
            rc.inspect(*args)
        self.assertEqual(self.rig.frames, [])

    def test_shared_bus_x1_record_rejected_before_io(self):
        args = self.shared_bus(x1=True)
        with self.assertRaises(ValueError):
            rc.inspect(*args)
        self.assertEqual(self.rig.frames, [])

    def test_shared_bus_live_type_one_and_usb_swap_rejected(self):
        args = self.shared_bus()
        self.pump.update({3:0,4:0})
        with patch.dict(self.valve,{29:1}), self.assertRaises(executor.ExecutionError):
            rc.inspect(*args)
        reading = rc.inspect(*args)
        with patch.dict(self.rig.ports[0],{"location":"moved"}), self.assertRaises(ValueError):
            rc.unlock(*args, reading, confirmed=True, zero_known=True)
        self.assertTrue(self.runner.record.marker.exists())
        self.assertEqual(self.rig.writes, [])

    def test_modes_are_separate_even_with_same_test_runner(self):
        self.root=self.root.parent / "MicrowellFlowPreview040"
        self.runner=executor.Runner(storage=self.root)
        with self.assertRaises(ValueError):
            self.check()
        b=bench040.install(self.root)
        b.configure(self.cfg)
        self.cfg["usbPairing"]=manual034._bindings(self.cfg)
        sim=b._current()
        sim.reading.update(position=117,target=117,port=1,valve_target=1,scenario="stopped")
        self.interrupt()
        self.assertTrue(self.check().can_drain)
        sim.reading.update(power_loss=True)
        with self.assertRaises(modbus.ModbusError):
            self.check()
        self.root=self.root.parent / "MicrowellFlow"
        self.runner=executor.Runner(storage=self.root)
        with self.assertRaises(ValueError):
            self.check()
        self.assertEqual(self.rig.frames, [])
