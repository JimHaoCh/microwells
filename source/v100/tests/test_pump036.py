"""Pump commissioning tests with simulated RTU frames only."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

import hardware
import manual034
import modbus
import pump036
from desktop.model import default_project
from run_record import RunRecord
from test_manual034 import NoDelayEvent, Rig


class PumpRig(Rig):
    """Simulated Type 1 X1 on P8. Pump completes immediately unless overridden."""
    def __init__(self):
        super().__init__()
        self.words["COM5"].update({1: 8, 2: 8})
        self.after_write = lambda port, register, value, frame: frame

    def reply(self, port, frame):
        if frame[1] != 6 or port != "COM4":
            return super().reply(port, frame)
        self.frames.append((port, frame))
        if len(frame) != 8 or modbus.crc16(frame) or frame[0] != 128:
            raise AssertionError("Invalid RTU request")
        register = int.from_bytes(frame[2:4], "big")
        value = int.from_bytes(frame[4:6], "big")
        words = self.words[port]
        if register == 7 and value in (1, 2):
            words[7] = value
        elif register == 4 and 0 <= value <= 250:
            words[3] = words[4] = value
        elif register == 8 and value == 0:
            words[8] = 0
        else:
            raise AssertionError("Unexpected pump write")
        return self.after_write(port, register, value, frame)


class PumpStroke(unittest.TestCase):
    def setUp(self):
        self.rig = PumpRig()
        self.enterContext(patch.object(hardware, "enumerate_ports", lambda: self.rig.ports))
        self.enterContext(patch.object(modbus, "_serial_factory", self.rig.open))
        self.enterContext(patch.object(modbus, "time", SimpleNamespace(monotonic=time.monotonic, sleep=lambda _: None)))
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.marker = self.root / pump036.PENDING
        self.pump, self.valve = self.rig.words.values()
        self.cfg = default_project()["hardware"]
        self.cfg["pump"]["port"], self.cfg["valve"]["port"] = "COM4", "COM5"
        self.cancel = NoDelayEvent()

    def tearDown(self):
        self.assertTrue(all(w.closed for w in self.rig.wires))
        self.assertTrue(all(p == "COM4" for p, frame in self.rig.writes))

    def call(self, wiring="isolated", lang="en", **kwargs):
        return pump036.run(self.cfg, wiring, self.root, self.cancel, lang, **kwargs)

    def verify(self, **kwargs):
        checked = self.call(**kwargs)
        self.assertTrue(checked.passed, checked.summary)
        self.assertFalse(checked.sent)
        return checked.check

    def move(self, previous, action="aspirate", volume=10, rate=60, confirmed=True, **kwargs):
        return self.call(previous=previous, action=action, volume=volume, rate=rate,
                         confirmed=confirmed, **kwargs)

    def writes(self, *pairs):
        self.assertEqual(self.rig.writes, [("COM4", modbus.write_request(128, k, v)) for k, v in pairs])

    def blocked(self, report):
        self.assertFalse(report.passed, report.summary)
        self.assertFalse(report.sent)
        self.assertIsNone(report.check)
        self.assertIsNone(report.stop_acknowledged)
        self.writes()

    def failed_move(self, report, *, target=True, stop=True):
        self.assertFalse(report.passed)
        self.assertTrue(report.sent)
        self.assertEqual(report.target_sent, target)
        self.assertIs(report.stop_acknowledged, stop)
        self.assertTrue(self.marker.exists())
        self.assertIsNone(report.check)

    def interrupt(self, *, paired=True, include_identities=True):
        record = RunRecord(self.root)
        record.acquire()
        try:
            run_id = str(uuid4())
            config = deepcopy(self.cfg)
            if paired:
                config["usbPairing"] = manual034._bindings(config)
            snapshot = {"runId": run_id, "projectSnapshot": {"hardware": config}}
            if include_identities:
                snapshot["deviceIdentities"] = {"pump": [128, 4, 512, 256, 0], "valve": [128, 4, 1, 256, 0]}
            record.prepare(snapshot)
            record.begin(run_id)
        finally:
            record.release()
        return record, run_id

    def test_real_identity_frames_and_readonly_zh_log(self):
        result = self.call(lang="zh")
        self.assertTrue(result.passed)
        self.assertEqual(result.check.position, 0)
        self.assertEqual(result.check.port, 8)
        self.assertEqual(result.check.valve, manual034.TYPE_ONE)
        self.assertIn("P8", result.summary)
        self.assertIn("80 03 0A 00 80 00 04 02 00 01 00 00 00 FD EE", result.text("zh"))
        self.assertIn("80 03 04 00 08 00 08 EB 3F", result.text("zh"))
        self.writes()

    def test_fixed_port_draw_and_dispense_use_absolute_targets(self):
        self.pump[3] = self.pump[4] = 30
        progress = []
        up = self.move(self.verify(), volume=11, progress=progress.append)
        self.assertTrue(up.passed, up.summary)
        self.assertEqual(up.check.position, 41)
        down = self.move(up.check, "dispense", 20, 120, progress=progress.append)
        self.assertTrue(down.passed, down.summary)
        self.assertEqual(down.check.position, 21)
        self.assertEqual(down.check.port, 8)
        self.assertEqual(progress, [41, 21])
        self.assertFalse(self.marker.exists())
        self.writes((7, 1), (4, 41), (7, 2), (4, 21))

    def test_maximum_stroke_and_return_to_zero_with_type_eight(self):
        self.valve[29] = 8
        up = self.move(self.verify(), volume=250)
        self.assertTrue(up.passed, up.summary)
        down = self.move(up.check, "dispense", 250)
        self.assertTrue(down.passed, down.summary)
        self.writes((7, 1), (4, 250), (7, 1), (4, 0))

    def test_standalone_requires_opt_in_and_never_opens_valve(self):
        self.cfg["valve"]["port"] = ""
        self.rig.ports.pop()
        self.blocked(self.call())
        check = self.verify(standalone=True)
        self.assertIsNone(check.port)
        self.assertIsNone(check.valve)
        self.blocked(self.move(check, standalone=False))
        result = self.move(check, standalone=True)
        self.assertTrue(result.passed, result.summary)
        self.writes((7, 1), (4, 10))
        self.assertTrue(all(w.port == "COM4" for w in self.rig.wires))

    def test_standalone_bound_pump_cannot_be_replaced(self):
        self.cfg["usbPairing"] = manual034._bindings(self.cfg)
        check = self.verify(standalone=True)
        self.rig.ports[0]["serial_number"] = "different"
        self.blocked(self.move(check, standalone=True))
        self.blocked(self.call(standalone=True))

    def test_no_confirmation_stale_confirmation_or_invalid_input(self):
        self.cfg["usableCapacityUl"] = 32
        check = self.verify()
        self.blocked(self.move(None))
        for value in (1, "yes", None, False):
            self.blocked(self.move(check, confirmed=value))
        for value in (-1, 0, 33, 251, 2.5, "10", float("inf"), None, True):
            self.blocked(self.move(check, volume=value))
        for rate in (0, 59, 90, 121, "60", float("nan"), None, True):
            self.blocked(self.move(check, rate=rate))
        self.blocked(self.move(check, action="dispense"))
        self.blocked(self.move(check, action="home"))
        self.blocked(self.move(check, standalone=True))
        self.blocked(self.move(check, review=True))
        self.cfg["usableCapacityUl"] = 34
        self.blocked(self.move(check))
        self.assertFalse(self.marker.exists())

    def test_out_of_range_capacity_and_configuration(self):
        for cap in [float("nan"), 0, -1, 251, "100", None, True]:
            with patch.dict(self.cfg, usableCapacityUl=cap):
                self.blocked(self.call())
        for cfg in [dict(pumpModel=""), dict(valveModel=""), dict(capacityUl=500)]:
            with patch.dict(self.cfg, cfg):
                self.blocked(self.call())
        self.blocked(self.call(wiring="shared"))
        self.blocked(self.call(wiring="shared", standalone=True))
        self.blocked(self.call(standalone=1))
        with patch.dict(self.cfg["pump"], port="COM5"):
            self.blocked(self.call())
        with patch.dict(self.cfg["pump"], address=127):
            self.blocked(self.call(standalone=True))

    def test_no_motion_for_alarms_unknown_types_or_unstable_positions(self):
        for role, overrides in [
                ("COM4", {3: 5, 4: 0}), ("COM4", {3: 251, 4: 251}), ("COM4", {8: 1}),
                ("COM4", {31: 1}), ("COM4", {29: 0x300}), ("COM4", {27: 127}),
                ("COM5", {1: 7}), ("COM5", {1: 0, 2: 0}), ("COM5", {1: 9, 2: 9}),
                ("COM5", {29: 2}), ("COM5", {30: 257}), ("COM5", {31: 1}), ("COM5", {28: 3})]:
            with self.subTest(role=role, overrides=overrides), patch.dict(self.rig.words[role], overrides):
                self.blocked(self.call())

    def test_revalidate_route_and_both_devices_before_write(self):
        previous = self.verify()
        for obj, replacement in [(self.pump, {3: 4, 4: 4}), (self.valve, {1: 7, 2: 7}),
                                  (self.pump, {30: 257}), (self.valve, {29: 8}),
                                  (self.rig.ports[1], {"location": "moved"})]:
            with patch.dict(obj, replacement):
                self.blocked(self.move(previous))

    def test_type_one_demands_exact_dual_profile_only(self):
        with patch.dict(self.cfg["pump"], baudrate=19200):
            self.blocked(self.call())
        for register, alternate in [(28, 3), (29, 513), (30, 257)]:
            with self.subTest(register=register), patch.dict(self.pump, {register: alternate}):
                self.blocked(self.call())
                self.verify(standalone=True)
                with patch.dict(self.valve, {29: 8}):
                    self.verify()
        self.writes()

    def test_x1_interrupted_run_cannot_drain_through_different_devices(self):
        self.pump[3] = self.pump[4] = 15
        record, run_id = self.interrupt()
        check = self.verify(recovery=True)
        with patch.dict(self.valve, {29: 8}):
            self.blocked(self.call(recovery=True))
            self.blocked(self.move(check, "dispense", 15, recovery=True))
        with patch.dict(self.pump, {30: 257}):
            self.blocked(self.call(recovery=True))
        self.assertEqual(record.marker.read_text().strip(), run_id)

    def test_legacy_snapshot_without_identity_blocks_type_one_only(self):
        self.pump[3] = self.pump[4] = 15
        self.interrupt(include_identities=False)
        self.blocked(self.call(recovery=True))
        self.valve[29] = 8
        self.assertTrue(self.verify(recovery=True).recovery)
        self.writes()

    def test_valve_pending_automatic_interruption_and_exclusive_lock(self):
        previous = self.verify()
        lock = RunRecord(self.root)
        lock.acquire()
        try:
            self.blocked(self.move(previous))
        finally:
            lock.release()
        pending = self.root / manual034.PENDING
        pending.write_text("{}")
        self.blocked(self.move(previous))
        pending.unlink()
        record, run_id = self.interrupt()
        self.blocked(self.move(previous))
        self.blocked(self.call(recovery=True, standalone=True))
        self.assertEqual(record.marker.read_text().strip(), run_id)

    def test_cancel_before_tx_and_final_rtu_silent_interval(self):
        previous = self.verify()
        self.cancel.set()
        self.blocked(self.move(previous))
        self.cancel.clear()
        with patch.object(modbus.time, "sleep", lambda _: self.cancel.set() if self.marker.exists() else None):
            self.blocked(self.move(previous))
        self.assertFalse(self.marker.exists())

    def test_speed_echo_missing_does_not_start_target(self):
        self.rig.after_write = lambda p, k, v, f: b"" if k == 7 else f
        result = self.move(self.verify())
        self.failed_move(result, target=False)
        self.writes((7, 1), (8, 0))

    def test_speed_readback_must_match_before_target(self):
        def reset_speed(p, k, v, f):
            if k == 7:
                self.pump[7] = 50
            return f
        self.rig.after_write = reset_speed
        result = self.move(self.verify())
        self.failed_move(result, target=False)
        self.writes((7, 1), (8, 0))

    def test_cancel_between_speed_and_target(self):
        def cancel(p, k, v, f):
            if k == 7:
                self.cancel.set()
            return f
        self.rig.after_write = cancel
        result = self.move(self.verify())
        self.failed_move(result, target=False)
        self.writes((7, 1), (8, 0))

    def test_cancel_during_stroke_latches_and_never_resumes(self):
        previous = self.verify()
        result = self.move(previous, progress=lambda _: self.cancel.set())
        self.failed_move(result)
        self.cancel.clear()
        self.assertFalse(self.move(previous).passed)
        self.assertFalse(self.call().passed)
        self.assertFalse(self.call(standalone=True, review=True).passed)
        with patch.dict(self.rig.ports[0], serial_number="changed"):
            self.assertFalse(self.call(review=True).passed)
        with patch.dict(self.pump, {30: 257}):
            self.assertFalse(self.call(review=True).passed)
        self.assertTrue(self.marker.exists())
        fresh = self.verify(review=True)
        self.assertEqual(fresh.position, 10)
        self.assertFalse(self.marker.exists())
        self.writes((7, 1), (4, 10), (8, 0))

    def test_lost_target_echo_and_lost_stop_echo_no_retry(self):
        self.rig.after_write = lambda p, k, v, f: f if k == 7 else b""
        result = self.move(self.verify())
        self.failed_move(result, stop=False)
        self.assertIn("STOP unconfirmed", result.summary)
        self.writes((7, 1), (4, 10), (8, 0))

    def test_corrupt_target_echo_no_retry(self):
        self.rig.after_write = lambda p, k, v, f: f[:-1] + bytes((f[-1] ^ 1,)) if k == 4 else f
        result = self.move(self.verify())
        self.failed_move(result)
        self.writes((7, 1), (4, 10), (8, 0))

    def test_disconnect_valve_during_stroke_pump_stop_still_attempted(self):
        def disconnect(p, k, v, f):
            if k == 4:
                self.rig.ports.pop()
            return f
        self.rig.after_write = disconnect
        result = self.move(self.verify())
        self.failed_move(result)
        self.writes((7, 1), (4, 10), (8, 0))

    def test_changed_pump_usb_never_writes_stop_to_replacement(self):
        def replace(p, k, v, f):
            if k == 4:
                self.rig.ports[0]["serial_number"] = "replacement"
            return f
        self.rig.after_write = replace
        result = self.move(self.verify())
        self.failed_move(result, stop=False)
        self.writes((7, 1), (4, 10))

    def test_valve_changed_during_stroke_stops(self):
        def redirect(p, k, v, f):
            if k == 4:
                self.valve[1] = self.valve[2] = 7
            return f
        self.rig.after_write = redirect
        result = self.move(self.verify())
        self.failed_move(result)
        self.writes((7, 1), (4, 10), (8, 0))

    def test_wrong_valve_before_target_only_writes_speed_and_stop(self):
        def redirect(p, k, v, f):
            if k == 7:
                self.valve[1] = self.valve[2] = 7
            return f
        self.rig.after_write = redirect
        self.failed_move(self.move(self.verify()), target=False)
        self.writes((7, 1), (8, 0))

    def test_alarm_in_motion_attempts_one_stop(self):
        def alarm(p, k, v, f):
            if k == 4:
                self.pump[31] = 1
            return f
        self.rig.after_write = alarm
        self.failed_move(self.move(self.verify()))
        self.assertFalse(self.call(review=True).passed)
        self.assertTrue(self.marker.exists())
        self.writes((7, 1), (4, 10), (8, 0))

    def test_no_reply_during_pump_monitor_does_not_replay(self):
        previous = self.verify()
        reply = self.rig.reply
        def drop(port, frame):
            response = reply(port, frame)
            if self.rig.words["COM4"][4] and frame == modbus.read_request(128, 3, 2):
                return b""
            return response
        self.rig.reply = drop
        self.failed_move(self.move(previous))
        self.writes((7, 1), (4, 10), (8, 0))

    def test_disk_failure_never_starts_stroke_without_marker(self):
        previous = self.verify()
        with patch.object(pump036, "write_new", side_effect=OSError("disk full")):
            self.blocked(self.move(previous))

    def test_motion_and_transient_target_read_require_two_stable_samples(self):
        previous = self.verify()
        positions = iter([(1, 1), (6, 1), (10, 1), (10, 0), (10, 0)])
        samples, updates = [], []
        def scripted_motion(port, register, count):
            if port == "COM4" and register == 3 and self.pump[4] == 10:
                self.pump[3], self.pump[8] = next(positions)
                samples.append((self.pump[3], self.pump[8]))
        self.rig.on_read = scripted_motion
        result = self.move(previous, progress=updates.append)
        self.assertTrue(result.passed, result.summary)
        self.assertEqual(updates, [1, 6, 10])
        self.assertEqual(samples[-2:], [(10, 0), (10, 0)])
        self.writes((7, 1), (4, 10))

    def test_stall_or_motion_bit_prevents_completion_at_target(self):
        def stuck(p, k, v, f):
            if k == 4:
                self.pump[8] = 1
            return f
        self.rig.after_write = stuck
        with patch.object(pump036, "monotonic", side_effect=iter(i/10 for i in range(1000))):
            self.failed_move(self.move(self.verify()))
        self.writes((7, 1), (4, 10), (8, 0))

    def test_lost_target_read_or_reversing_position_triggers_stop(self):
        def reverse(p, k, v, f):
            if k == 4:
                self.pump[3] = 6
            return f
        self.rig.after_write = reverse
        result = self.move(self.verify(), progress=lambda pos: self.pump.update({3: 4}))
        self.failed_move(result)
        self.writes((7, 1), (4, 10), (8, 0))

    def test_recovery_only_verified_pair_and_full_discharge_without_unlock(self):
        self.pump[3] = self.pump[4] = 15
        record, run_id = self.interrupt()
        with patch.dict(self.rig.ports[1], location="moved"):
            self.blocked(self.call(recovery=True))
        original = self.verify(recovery=True)
        self.assertEqual(original.run_id, run_id)
        self.blocked(self.move(original, "aspirate", 10, recovery=True))
        self.blocked(self.move(original, "dispense", 10, recovery=True))
        self.blocked(self.move(original, "dispense", 15))
        success = self.move(original, "dispense", 15, recovery=True)
        self.assertTrue(success.passed, success.summary)
        self.assertEqual(success.check.position, 0)
        self.assertEqual(record.marker.read_text().strip(), run_id)
        self.assertEqual([e["kind"] for e in record._read_recovery(run_id)["recoveryEvents"]],
                         ["drain_intent", "drain_position_confirmed"])
        self.writes((7, 1), (4, 0))

    def test_recovery_preserves_both_latches_when_echo_is_missing(self):
        self.pump[3] = self.pump[4] = 15
        record, run_id = self.interrupt()
        self.rig.after_write = lambda p, k, v, f: b"" if k == 4 else f
        outcome = self.move(self.verify(recovery=True), "dispense", 15, recovery=True)
        self.failed_move(outcome)
        self.assertFalse(self.call(review=True).passed)
        self.assertEqual(self.verify(review=True, recovery=True).position, 0)
        self.assertFalse(self.marker.exists())
        self.assertEqual(record.marker.read_text().strip(), run_id)
        self.assertEqual([e["kind"] for e in record._read_recovery(run_id)["recoveryEvents"]],
                         ["drain_intent", "drain_interrupted"])
        self.writes((7, 1), (4, 0), (8, 0))

    def test_missing_or_damaged_original_cannot_unlock_recovery(self):
        self.blocked(self.call(recovery=True))
        record, run_id = self.interrupt(paired=False)
        self.blocked(self.call(recovery=True))
        (record.runs / (run_id + ".snapshot.json")).write_bytes(b"{}")
        self.blocked(self.call(recovery=True))
        self.assertTrue(record.marker.exists())


if __name__ == "__main__":
    unittest.main()
