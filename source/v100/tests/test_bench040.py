"""End-to-end, in-memory serial exercises. Never enumerate a physical port."""
from copy import deepcopy
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event
import time
import unittest
from unittest.mock import patch

import executor
import hardware
import manual034
import modbus
import probe034
import pump036
from desktop import bench040 as bench, model


class TestPreviewBench(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(modbus, "_serial_factory", None))
        self.enterContext(patch.object(hardware, "enumerate_ports", None))
        self.enterContext(patch.object(bench, "_bench", None))
        self.assertIs(bench.install(self.base), bench)
        self.assertTrue(bench.offline_only())
        self.config = bench.configure(model.default_project()["hardware"])
        self.marker = self.base / pump036.PENDING

    def pump(self, cancel=None, **options):
        return pump036.run(self.config, "isolated", self.base, cancel or Event(), "en", **options)

    def valve(self, **options):
        return manual034.run(self.config, "isolated", self.base, Event(), "en", **options)

    def interrupt(self, mode):
        event = Event()
        bench.stop_mode(mode)
        first = self.pump()
        self.assertTrue(first.passed, first.summary)
        report = self.pump(cancel=event, action="aspirate", rate=60, volume=100,
                           confirmed=True, previous=first.check, progress=lambda _: event.set())
        self.assertFalse(report.passed)
        self.assertTrue(report.stop_acknowledged)
        self.assertTrue(self.marker.is_file())
        data = bench.snapshot()
        self.assertEqual(data["writes"], 3)  # Speed, target, exactly one STOP.
        self.assertEqual(data["motion"], 0)
        self.assertTrue(0 < data["position"] < 100)
        return data

    def test_no_real_hardware_and_idempotent_config(self):
        self.assertNotIn("serial", sys.modules)
        cfg = deepcopy(self.config)
        self.assertEqual(cfg, bench.configure(self.config))
        self.assertEqual([a["port"] for a in hardware.enumerate_ports()], ["COM904", "COM905"])
        self.assertEqual(hardware.read_snapshot("COM904", 128, "pump")["values"]["type_raw"], 512)
        self.assertEqual(hardware.read_snapshot("COM905", 128, "valve")["values"]["type_raw"], 1)
        for port, address, rate in [("COM4", 128, 9600), ("COM904", 1, 9600), ("COM905", 128, 19200)]:
            with self.subTest(port=port):
                with self.assertRaises(modbus.ModbusError):
                    hardware.read_snapshot(port, address, "pump", rate)
        self.assertNotIn("serial", sys.modules)

    def test_invalid_state_guard(self):
        with self.assertRaises(ValueError):
            bench.install(self.base / "MicrowellFlow")
        self.assertFalse(bench.offline_only())
        with self.assertRaises(modbus.ModbusError):
            hardware.enumerate_ports()
        with self.assertRaises(modbus.ModbusError):
            hardware.read_snapshot("COM4", 128, "pump")

    def test_reject_unknown_commands(self):
        with modbus.RTUClient("COM904", 128) as client:
            for reg, value in ((8, 1), (4, 65535), (7, 10), (2, 4), (4, 251)):
                with self.assertRaises(modbus.ModbusError):
                    client.write_register(reg, value)
            with self.assertRaises(modbus.ModbusError):
                client.read_registers(60, 5)
        self.assertEqual(bench.snapshot()["writes"], 0)

    def test_diagnostics(self):
        for dev, port, mode in (("valve", "COM905", "compare"), ("pump", "COM904", "addressed")):
            rep = probe034.run(dev, port, 128, 9600, mode, Event())
            self.assertFalse(rep.failure, rep.failure)
            self.assertTrue(rep.rows)
            self.assertEqual(len(rep.plan), len(rep.rows))
            self.assertTrue(all(not row.error and row.values for row in rep.rows))
        self.assertEqual(bench.snapshot()["writes"], 0)

    def test_manual_and_automatic_devices(self):
        original = self.valve()
        self.assertTrue(original.passed, original.summary)
        self.assertEqual(original.check.position, 2)
        selected = self.valve(previous=original.check, target=7, confirmed=True, allow_one=True)
        self.assertTrue(selected.passed, selected.summary)
        self.assertEqual(bench.snapshot()["port"], 7)
        check = self.valve().check
        self.config["usbPairing"] = check.binding
        driver = executor.SerialDriver(self.config, x1_check=check)
        driver.identify()
        driver.move(2, 120, expected=0, route=7)
        time.sleep(0.2)
        self.assertEqual(driver.state("pump"), (2, 2))
        driver.select(8, expected=2, previous=7)
        self.assertEqual(driver.state("valve"), (8, 8))
        driver.move(0, 120, expected=2, route=8)
        time.sleep(0.2)
        self.assertEqual(driver.state("pump"), (0, 0))
        self.assertEqual(bench.snapshot()["writes"], 6)

    def test_interrupted_target_retained_relaunch_manual_review(self):
        data = self.interrupt("stale")
        self.assertEqual(data["target"], 100)
        self.assertEqual(data["scenario"], "stale")
        self.assertFalse(self.pump(review=True).passed)
        self.assertTrue(self.marker.is_file())
        with self.assertRaises(ValueError):
            bench.scenario("normal")
        bench.install(self.base)
        self.assertEqual(bench.snapshot(), data)
        with self.assertRaises(ValueError):
            bench.simulate_cancel(confirmed=1)
        saved = self.marker.read_bytes()
        after = bench.simulate_cancel(confirmed=True)
        self.assertEqual(after["target"], data["position"])
        self.assertEqual(saved, self.marker.read_bytes())
        with self.assertRaises(ValueError):
            bench.simulate_empty(confirmed=True)
        reviewed = self.pump(review=True)
        self.assertTrue(reviewed.passed, reviewed.summary)
        self.assertFalse(self.marker.exists())
        self.assertEqual(bench.snapshot()["writes"], 3)
        self.assertEqual(bench.simulate_empty(confirmed=True)["position"], 0)
        self.assertEqual(bench.snapshot()["port"], 2)

    def test_interruption_position_agrees(self):
        data = self.interrupt("normal")
        self.assertEqual(data["position"], data["target"])
        self.assertFalse(self.pump().passed)
        self.assertTrue(self.marker.is_file())
        reviewed = self.pump(review=True)
        self.assertTrue(reviewed.passed, reviewed.summary)
        self.assertFalse(self.marker.exists())
        self.assertEqual(bench.snapshot()["writes"], 3)

    def test_detached_examples_never_change_live_fixture(self):
        initial = bench.snapshot()
        for case in ("power", "offline", "alarm", "identity", "moving", "stale", "stopped"):
            data = bench.example(case)
            self.assertEqual(data["scenario"], case)
            data["port"] = 6
            self.assertEqual(bench.snapshot(), initial)

    def test_blocked_recovery_actions(self):
        for case in ("offline", "alarm", "identity", "moving"):
            with self.subTest(case=case):
                old = bench.scenario(case)
                self.assertFalse(self.pump().passed)
                for operation in (bench.simulate_empty, bench.simulate_home, bench.simulate_cancel):
                    with self.assertRaises(ValueError):
                        operation(confirmed=True)
                self.assertEqual(bench.snapshot(), old)

    def test_power_interruption_is_not_a_verified_zero(self):
        bad = bench.scenario("power")
        self.assertEqual(bad["position"], bad["target"])
        self.assertFalse(self.pump().passed)
        with self.assertRaises(ValueError):
            bench.simulate_home()
        self.assertTrue(bench.snapshot()["power_loss"])
        self.assertFalse(bench.simulate_home(confirmed=True)["power_loss"])
        self.assertTrue(self.pump().passed)
        self.assertEqual(bench.snapshot()["writes"], 0)

    def test_automatic_marker_preserved(self):
        bench.scenario("stopped")
        marker = self.base / "interrupted.run"
        marker.write_text("mock", encoding="ascii")
        with self.assertRaises(ValueError):
            bench.simulate_empty(confirmed=True)
        with self.assertRaises(ValueError):
            bench.scenario("normal")
        self.assertEqual(marker.read_text(encoding="ascii"), "mock")

    def test_automatic_stop_drain_then_separate_review(self):
        project = model.default_project()
        project["steps"] = [project["steps"][1]]
        project["hardware"] = self.config
        check = self.valve().check
        self.config["usbPairing"] = check.binding
        automatic = executor.Runner(storage=self.base, app_version="0.4.0-preview")
        automatic.start(project, {"routing": True, "primed": True, "pulsed": True}, x1_check=check)
        deadline = time.monotonic() + 6
        try:
            while bench.snapshot()["position"] < 2 and time.monotonic() < deadline:
                time.sleep(0.015)
        finally:
            automatic.stop()
            automatic.thread.join(timeout=5)
        self.assertFalse(automatic.thread.is_alive())
        self.assertTrue(automatic.snapshot()["recoveryRequired"], automatic.snapshot().get("error"))
        self.assertTrue(automatic.snapshot()["stopAcknowledged"])
        self.assertEqual(bench.snapshot()["port"], 7)
        self.assertTrue(0 < bench.snapshot()["position"] < 100)
        marker = self.base / "interrupted.run"
        self.assertTrue(marker.exists())
        self.assertFalse(self.pump().passed)
        check = self.pump(recovery=True)
        self.assertTrue(check.passed, check.summary)
        drained = self.pump(action="dispense", recovery=True, volume=check.check.position,
                            previous=check.check, rate=120, confirmed=True)
        self.assertTrue(drained.passed, drained.summary)
        self.assertTrue(marker.exists())
        self.assertEqual(bench.snapshot()["position"], 0)
        self.assertEqual(bench.snapshot()["port"], 7)
        n = bench.snapshot()["writes"]
        reviewed = automatic.recover(self.config, "isolated", True, allow_x1=True)
        self.assertFalse(reviewed["recoveryRequired"])
        self.assertFalse(marker.exists())
        self.assertEqual(bench.snapshot()["writes"], n)


if __name__ == "__main__":
    unittest.main()
