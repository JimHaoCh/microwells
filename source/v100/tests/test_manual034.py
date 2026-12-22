"""Offline commissioning regression tests. No serial backend is imported."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import executor
import hardware
import manual034
import modbus
from desktop.model import default_project
from run_record import RunRecord


class NoDelayEvent(threading.Event):
    def wait(self, timeout=None):
        return self.is_set()


class Wire:
    """The production RTU codec reads this simulated UART in short chunks."""
    def __init__(self, rig, port):
        self.rig = rig
        self.port = port
        self.buffer = bytearray()
        self.closed = False

    @property
    def in_waiting(self):
        return len(self.buffer)

    def reset_input_buffer(self):
        self.buffer.clear()

    def write(self, data):
        self.buffer.extend(self.rig.reply(self.port, bytes(data)))
        return len(data)

    def read(self, size):
        size = min(2, size)
        result = bytes(self.buffer[:size])
        del self.buffer[:size]
        return result

    def close(self):
        self.closed = True


class Rig:
    def __init__(self):
        self.ports = [{"port": port, "serial_number": "mock-" + port, "vid": 0x1A86,
                       "pid": 0x7523, "location": str(index), "hardware_id": "USB " + port}
                      for index, port in enumerate(("COM4", "COM5"))]
        self.words = {"COM4": {3: 0, 4: 0, 7: 50, 8: 0, 27: 128, 28: 4, 29: 512, 30: 256, 31: 0},
                      "COM5": {1: 0, 2: 0, 27: 128, 28: 4, 29: 1, 30: 256, 31: 0}}
        self.wires = []
        self.frames = []
        self.write_reply = lambda request: request
        self.on_read = None

    def open(self, *, port, **options):
        wire = Wire(self, port)
        self.wires.append(wire)
        return wire

    @property
    def writes(self):
        return [(port, frame) for port, frame in self.frames if frame[1] != 3]

    def reply(self, port, frame):
        self.frames.append((port, frame))
        if len(frame) != 8 or modbus.crc16(frame) or frame[0] != 128:
            raise AssertionError("Invalid RTU request")
        register = int.from_bytes(frame[2:4], "big")
        value = int.from_bytes(frame[4:6], "big")
        words = self.words[port]
        if frame[1] == 6:
            if port != "COM5" or register != 2 or not 1 <= value <= 8:
                raise AssertionError("Unexpected command")
            words[1] = words[2] = value
            return self.write_reply(frame)
        if frame[1] != 3:
            raise AssertionError("Unexpected function")
        if self.on_read:
            self.on_read(port, register, value)
        payload = b"".join(words[i].to_bytes(2, "big") for i in range(register, register + value))
        return modbus.frame(bytes([128, 3, len(payload)]) + payload)


class ManualSelection(unittest.TestCase):
    def setUp(self):
        self.rig = Rig()
        self.enterContext(patch.object(modbus, "_serial_factory", self.rig.open))
        self.enterContext(patch.object(hardware, "enumerate_ports", lambda: self.rig.ports))
        self.enterContext(patch.object(modbus, "time", SimpleNamespace(monotonic=time.monotonic,
                                                                    sleep=lambda seconds: None)))
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.pending = self.root / manual034.PENDING
        self.cancel = NoDelayEvent()
        self.cfg = {"pumpModel": hardware.PUMP_MODEL, "valveModel": hardware.VALVE_MODEL,
                    "pump": {"port": "COM4", "address": 128, "baudrate": 9600},
                    "valve": {"port": "COM5", "address": 128, "baudrate": 9600}}
        self.valve = self.rig.words["COM5"]
        self.pump = self.rig.words["COM4"]

    def tearDown(self):
        self.assertTrue(all(w.closed for w in self.rig.wires))

    def request(self, *, wiring="isolated", lang="en", **kw):
        return manual034.run(self.cfg, wiring, self.root, self.cancel, lang, **kw)

    def verify(self):
        result = self.request()
        self.assertTrue(result.passed, result.summary)
        self.assertIsNotNone(result.check)
        self.assertFalse(result.sent)
        return result.check

    def select(self, previous, target=8, **kw):
        params = {"confirmed": True, "allow_one": True, **kw}
        return self.request(previous=previous, target=target, **params)

    def assert_blocked(self, report):
        self.assertFalse(report.passed, report.summary)
        self.assertIsNone(report.check)
        self.assertFalse(report.sent)
        self.assertEqual(self.rig.writes, [])
        self.assertFalse(self.pending.exists())

    def test_recorded_type_one_and_p0_are_read_only(self):
        result = self.request(lang="zh")
        self.assertTrue(result.passed, result.summary)
        self.assertEqual(result.check.valve, (128, 4, 1, 256, 0))
        self.assertTrue(result.check.compatibility)
        self.assertEqual(result.check.position, 0)
        self.assertIn("P0", result.summary)
        self.assertIn("80 03 0A 00 80 00 04 00 01 01 00 00 00 C1 CC", result.text("zh"))
        self.assertIn("80 03 02 02 00 85 3A", result.text("zh"))
        self.assertEqual(self.rig.writes, [])

    def test_each_port_sends_one_addressed_target_and_checks_twice(self):
        for target in range(1, 9):
            with self.subTest(target=target):
                self.rig.frames.clear()
                previous = self.verify()
                result = self.select(previous, target)
                self.assertTrue(result.passed, result.summary)
                self.assertTrue(result.sent)
                command = ("COM5", modbus.write_request(128, 2, target))
                self.assertEqual(self.rig.writes, [command])
                after = self.rig.frames[self.rig.frames.index(command) + 1:]
                self.assertGreaterEqual(after.count(("COM5", modbus.read_request(128, 1, 2))), 2)
                self.assertFalse(self.pending.exists())

    def test_type_eight_does_not_require_type_one_confirmation(self):
        self.valve[29] = 8
        previous = self.verify()
        self.assertFalse(previous.compatibility)
        self.assert_blocked(self.select(previous, confirmed=False))
        result = self.select(previous, allow_one=False)
        self.assertTrue(result.passed, result.summary)
        self.assertEqual(self.rig.writes, [("COM5", modbus.write_request(128, 2, 8))])

    def test_confirmation_and_target_guards_are_strict(self):
        previous = self.verify()
        self.assert_blocked(self.select(None))
        for flag in (False, 1, "true"):
            self.assert_blocked(self.select(previous, confirmed=flag))
            self.assert_blocked(self.select(previous, allow_one=flag))
        for target in (-1, 0, 9, 65535, True, 1.0, "1"):
            with self.subTest(target=target):
                self.assert_blocked(self.select(previous, target))
        self.valve[1] = self.valve[2] = 8
        self.assert_blocked(self.select(self.verify(), 8))

    def test_type_one_remains_blocked_in_automatic_driver_and_usb_pairing(self):
        with self.assertRaises(executor.ExecutionError):
            executor.SerialDriver(self.cfg).identify()
        with self.assertRaises(hardware.HardwareError):
            hardware.pair_adapters(self.cfg["pump"], self.cfg["valve"], ["COM4", "COM5"])
        self.assertEqual(self.rig.writes, [])

    def test_interrupted_or_active_automatic_run_blocks_manual_selection(self):
        previous = self.verify()
        record = RunRecord(self.root)
        record.acquire()
        try:
            self.assert_blocked(self.select(previous))
        finally:
            record.release()
        record.marker.write_bytes(b"interrupted")
        self.assert_blocked(self.select(previous))
        self.assertEqual(record.marker.read_bytes(), b"interrupted")

    def test_pending_selection_prevents_starting_automatic_workflow(self):
        self.pending.write_bytes(b"{}")
        runner = executor.Runner(storage=self.root)
        project = default_project()
        project["hardware"].update(self.cfg)
        with patch.object(threading.Thread, "start") as worker:
            with self.assertRaisesRegex(executor.ExecutionError, "pending valve"):
                runner.start(project, {"routing": True, "primed": True, "pulsed": True})
            worker.assert_not_called()
        self.assertTrue(self.pending.exists())
        self.assertEqual(self.rig.frames, [])

    def test_shared_bus_duplicate_ports_broadcast_and_unknown_model_blocked(self):
        self.assert_blocked(self.request(wiring="shared"))
        with patch.dict(self.cfg["valve"], port="com4"):
            self.assert_blocked(self.request())
        with patch.dict(self.cfg["valve"], address=127):
            self.assert_blocked(self.request())
        with patch.dict(self.cfg, valveModel="unknown"):
            self.assert_blocked(self.request())
        self.assertEqual(self.rig.frames, [])

    def test_identity_alarm_and_compatibility_signature_must_match(self):
        for words, register, bad in [(self.pump, 27, 129), (self.pump, 29, 1), (self.pump, 31, 2),
                                     (self.valve, 27, 129), (self.valve, 28, 3), (self.valve, 29, 6),
                                     (self.valve, 30, 257), (self.valve, 31, 0xFFFE)]:
            with self.subTest(register=register, bad=bad), patch.dict(words, {register: bad}):
                self.assert_blocked(self.request())
        with patch.dict(self.cfg["valve"], baudrate=19200):
            self.assert_blocked(self.request())

    def test_pump_nonzero_motion_or_position_and_unstable_valve_block_selection(self):
        previous = self.verify()
        for register in (3, 4, 8):
            with self.subTest(register=register), patch.dict(self.pump, {register: 1}):
                self.assert_blocked(self.select(previous))
        for current, target in ((0, 1), (1, 1), (9, 9)):
            with self.subTest(current=current, target=target), patch.dict(self.valve, {1: current, 2: target}):
                self.assert_blocked(self.select(previous))

    def test_type_single_read_disagrees_with_block(self):
        def change_type(port, register, count):
            if port == "COM5" and register == 29:
                self.valve[29] = 8
        self.rig.on_read = change_type
        self.assert_blocked(self.request())

    def test_compatibility_confirmation_cannot_transfer_between_devices(self):
        self.valve[29] = 8
        previous = self.verify()
        self.valve[29] = 1
        self.assert_blocked(self.select(previous, allow_one=False))
        previous = self.verify()
        self.rig.ports[1]["serial_number"] = "replacement"
        self.assert_blocked(self.select(previous))
        self.rig.ports.pop()
        self.assert_blocked(self.select(previous))

    def test_usb_change_during_final_position_check_blocks_write(self):
        previous = self.verify()
        position_reads = 0

        def replace_adapter(port, register, count):
            nonlocal position_reads
            if port == "COM5" and register == 1:
                position_reads += 1
                if position_reads == 3:
                    self.rig.ports[1]["serial_number"] = "replacement"

        self.rig.on_read = replace_adapter
        self.assert_blocked(self.select(previous))
        self.assertEqual(position_reads, 3)

    def test_cancel_before_or_during_readback_never_writes(self):
        previous = self.verify()
        self.cancel.set()
        self.assert_blocked(self.select(previous))
        self.cancel.clear()
        self.rig.on_read = lambda *args: self.cancel.set()
        self.assert_blocked(self.select(previous))

    def test_cancel_during_last_rtu_silent_interval(self):
        previous = self.verify()
        def cancel_before_send(seconds):
            if self.pending.exists():
                self.cancel.set()
        with patch.object(modbus.time, "sleep", cancel_before_send):
            self.assert_blocked(self.select(previous))
        self.assertTrue(self.cancel.is_set())

    def test_p0_recovery_accepts_only_stable_readings_with_expected_type(self):
        runner = executor.Runner()
        runner.status.update(state="fault", recoveryRequired=True)
        with self.assertRaises(executor.ExecutionError):
            runner.recover(self.cfg, "isolated", True)
        self.assertTrue(runner.snapshot()["recoveryRequired"])
        self.valve[29] = 8
        self.valve[2] = 1
        with self.assertRaises(executor.ExecutionError):
            runner.recover(self.cfg, "isolated", True)
        self.valve[2] = 0
        state = runner.recover(self.cfg, "isolated", True)
        self.assertEqual(state["valvePort"], 0)
        self.assertFalse(state["recoveryRequired"])
        self.assertFalse(self.rig.writes)

    def test_cancel_after_send_preserves_pending(self):
        def cancel_after_send(frame):
            self.cancel.set()
            return frame
        self.rig.write_reply = cancel_after_send
        result = self.select(self.verify())
        self.assertFalse(result.passed)
        self.assertTrue(result.sent)
        self.assertTrue(self.pending.exists())
        self.assertEqual(len(self.rig.writes), 1)

    def test_lost_echo_blocks_retry_until_read_only_review_on_original_adapters(self):
        previous = self.verify()
        self.rig.write_reply = lambda request: b""
        result = self.select(previous)
        self.assertFalse(result.passed)
        self.assertTrue(result.sent)
        marker = json.loads(self.pending.read_bytes())
        self.assertEqual((marker["from"], marker["target"]), (0, 8))
        self.assertFalse(self.select(previous).passed)
        self.assertFalse(self.request().passed)
        with patch.dict(self.rig.ports[1], serial_number="replacement"):
            self.assertFalse(self.request(review=True).passed)
        self.assertTrue(self.pending.exists())
        review = self.request(review=True)
        self.assertTrue(review.passed, review.summary)
        self.assertEqual(review.check.position, 8)
        self.assertFalse(self.pending.exists())
        self.assertEqual(self.rig.writes, [("COM5", modbus.write_request(128, 2, 8))])

    def test_wrong_echo_cannot_count_as_completion(self):
        self.rig.write_reply = lambda request: modbus.write_request(128, 2, 7)
        result = self.select(self.verify())
        self.assertFalse(result.passed)
        self.assertTrue(self.pending.exists())
        self.assertEqual(len(self.rig.writes), 1)

    def test_alarm_after_echo_halts_readback_and_latches(self):
        def alarm(frame):
            self.valve[31] = 0xFFFF
            return frame
        self.rig.write_reply = alarm
        result = self.select(self.verify())
        self.assertFalse(result.passed)
        self.assertTrue(self.pending.exists())
        self.assertEqual(len(self.rig.writes), 1)

    def test_echo_without_arrival_times_out_without_retransmission(self):
        def stationary(frame):
            self.valve[1] = 0
            return frame
        self.rig.write_reply = stationary
        previous = self.verify()
        with patch.object(manual034, "monotonic", side_effect=iter(range(100))):
            result = self.select(previous)
        self.assertFalse(result.passed)
        self.assertIn("8 seconds", result.summary)
        self.assertTrue(self.pending.exists())
        self.assertEqual(len(self.rig.writes), 1)


if __name__ == "__main__":
    unittest.main()
