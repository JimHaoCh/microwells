"""Simulation reset stays local, keeps evidence and never contacts hardware."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import time
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

import executor
import hardware
import manual034
import modbus
import pump036
from desktop import bench040 as bench, model, rc_reset
from run_record import RunRecord, encoded


class ResetTests(TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory())) / "MicrowellFlowPreview040"
        for obj, attr in ((bench, "_bench"), (modbus, "_serial_factory"), (hardware, "enumerate_ports")):
            self.enterContext(patch.object(obj, attr, None))
        bench.install(self.folder)
        self.rig = bench._current()
        self.runner = executor.Runner(storage=self.folder)
        self.cfg = bench.configure(model.default_project()["hardware"])
        self.cfg["usbPairing"] = manual034._bindings(self.cfg)
        self.pump = self.folder / manual034.PUMP_PENDING
        self.valve = self.folder / manual034.PENDING
        self.run = self.folder / "interrupted.run"

    def call(self, **kwargs):
        args = dict(confirmed=True, bench=bench)
        args.update(kwargs)
        return rc_reset.reset(self.folder, self.runner, **args)

    def at_p1(self):
        self.rig.reading.update(position=117, target=117, port=1, valve_target=1,
                                scenario="stopped", writes=12)
        self.rig.save()
        rid = str(uuid4())
        rec = self.runner.record
        rec.acquire()
        try:
            rec.prepare({"runId": rid, "projectSnapshot": {"hardware": self.cfg},
                         "appVersion": "0.4.0 Preview",
                         "deviceIdentities": {"pump": [128, 4, 512, 256, 0], "valve": [128, 4, 1, 256, 0]}})
            rec.begin(rid)
            rec.append({"interrupted": True, "summary": {"state": "stopped", "valvePort": 1,
                        "pumpPositionUl": 117, "physicalStopConfirmed": False, "phase": "pulse_off"}})
        finally:
            rec.release()
        self.runner = executor.Runner(storage=self.folder)
        return rid

    def test_preview_interrupted_117_relaunch(self):
        rid = self.at_p1()
        draft = self.folder / "Desktop" / "workspace.json"
        draft.parent.mkdir()
        draft.write_bytes(b'{"draft":true}')
        with patch.object(bench._Bench, "reply", side_effect=AssertionError("No RTU frames")):
            result = self.call()
        self.assertEqual(result["state"], "idle")
        self.assertFalse(result["recoveryRequired"])
        self.assertFalse(result["physicalStopConfirmed"])
        self.assertEqual(draft.read_bytes(), b'{"draft":true}')
        self.assertFalse(self.run.exists())
        self.assertEqual(bench.snapshot()["writes"], 12)
        bench.install(self.folder)
        self.assertEqual((bench.snapshot()["port"], bench.snapshot()["position"], bench.snapshot()["target"]), (2, 0, 0))
        self.assertFalse(executor.Runner(storage=self.folder).snapshot()["recoveryRequired"])
        archive = self.runner.archive(rid)
        self.assertEqual(archive["archiveState"], "incomplete")
        self.assertEqual(archive["summary"]["pumpPositionUl"], 117)
        self.assertEqual(archive["summary"]["phase"], "pulse_off")
        self.assertEqual([v["kind"] for v in archive["recoveryEvents"]], ["simulation_reset_requested"])
        self.assertTrue(archive["recoveryEvents"][0]["simulationOnly"])
        self.assertEqual(next((self.folder / "simulation-resets").glob("*/interrupted.run")).read_text().strip(), rid)

    def test_active_and_then_interrupted_run(self):
        project = model.default_project()
        project["steps"] = [project["steps"][1]]
        project["hardware"] = self.cfg
        check = manual034.run(self.cfg, "isolated", self.folder, Event(), "en").check
        self.runner.start(project, dict(routing=True, primed=True, pulsed=True), x1_check=check)
        try:
            deadline = time.monotonic() + 6
            while bench.snapshot()["position"] < 2 and time.monotonic() < deadline:
                time.sleep(.02)
            self.assertGreaterEqual(bench.snapshot()["position"], 2)
            with self.assertRaises(ValueError):
                self.call()
        finally:
            self.runner.stop()
            self.runner.thread.join(timeout=6)
        self.assertTrue(self.runner.snapshot()["recoveryRequired"])
        self.assertEqual(self.call()["state"], "idle")

    def test_manual_stale_pump_archive(self):
        stop = Event()
        check = pump036.run(self.cfg, "isolated", self.folder, stop, "zh").check
        report = pump036.run(self.cfg, "isolated", self.folder, stop, "zh", previous=check, confirmed=True,
                             action="aspirate", rate=60, volume=100, progress=lambda _:stop.set())
        self.assertFalse(report.passed)
        raw = self.pump.read_bytes()
        self.assertNotEqual(bench.snapshot()["position"], bench.snapshot()["target"])
        self.call()
        self.assertFalse(self.pump.exists())
        self.assertEqual(next((self.folder / "simulation-resets").glob("*/manual-pump.pending")).read_bytes(), raw)
        self.assertEqual(bench.snapshot()["target"], 0)

    def test_pending_valve(self):
        self.valve.write_bytes(encoded({"binding": self.cfg["usbPairing"], "from": 2, "target": 4}))
        self.call()
        self.assertFalse(self.valve.exists())
        self.assertTrue(list((self.folder / "simulation-resets").glob("*/manual-valve.pending")))

    def test_reset_requires_exact_confirmation_and_original_bench(self):
        self.at_p1()
        initial = bench.snapshot()
        for args in ({"confirmed": 1}, {"confirmed": False}, {"bench": None}, {"bench": object()}):
            with self.assertRaises(ValueError):
                self.call(**args)
        with patch.object(modbus, "_serial_factory", side_effect=AssertionError()) as driver:
            with self.assertRaises(ValueError):
                self.call()
            driver.assert_not_called()
        self.assertTrue(self.run.exists())
        self.assertEqual(bench.snapshot(), initial)

    def test_wrong_workspace_or_other_owner(self):
        self.at_p1()
        foreign = self.folder.parent / "MicrowellFlow"
        with self.assertRaises(ValueError):
            rc_reset.reset(foreign, self.runner, bench=bench, confirmed=True)
        owner = RunRecord(self.folder)
        owner.acquire()
        try:
            with self.assertRaises(ValueError):
                self.call()
        finally:
            owner.release()
        self.assertTrue(self.run.exists())
        self.assertFalse(foreign.exists())

    def test_foreign_binding_is_never_archived(self):
        self.cfg["usbPairing"]["pump"]["hardware_id"] = "OTHER"
        self.at_p1()
        with self.assertRaises(ValueError):
            self.call()
        self.assertTrue(self.run.exists())
        self.assertEqual(bench.snapshot()["position"], 117)

    def test_malformed_and_replaced_hold(self):
        self.at_p1()
        self.run.write_text(str(uuid4()), encoding="ascii")
        with self.assertRaises(ValueError):
            self.call()
        self.assertTrue(self.run.exists())
        self.assertTrue(self.runner.snapshot()["recoveryRequired"])

    def test_pending_drain_failed_commit_keeps_both_locks(self):
        rid = self.at_p1()
        self.pump.write_bytes(encoded(dict(binding=self.cfg["usbPairing"], standalone=False, run_id=rid,
                                          identities=[[128,4,512,256,0], [128,4,1,256,0]], port=1,
                                          start=117, target=0, rate=60)))
        before = json.loads(self.rig.path.read_bytes())
        rename = Path.rename
        def fail_last(path, dest):
            if path == self.run:
                raise OSError("No marker access")
            return rename(path, dest)
        with patch.object(Path, "rename", fail_last):
            with self.assertRaises(ValueError):
                self.call()
        self.assertTrue(self.pump.exists())
        self.assertTrue(self.run.exists())
        self.assertEqual(json.loads(self.rig.path.read_bytes()), before)
        self.assertEqual(bench.snapshot(), before["reading"])
        self.call()
        self.assertFalse(self.run.exists())
        self.assertFalse(self.pump.exists())

    def test_storage_failure_keeps_latch(self):
        self.at_p1()
        with patch.object(RunRecord, "record_recovery", side_effect=OSError("Full disk")):
            with self.assertRaises(ValueError):
                self.call()
        self.assertTrue(self.run.exists())
        self.assertTrue(self.runner.snapshot()["recoveryRequired"])
        self.assertEqual(bench.snapshot()["position"], 117)
        self.call()

    def test_stale_memory_rejected(self):
        self.at_p1()
        self.rig.reading.update(position=12)
        with self.assertRaises(ValueError):
            self.call()
        self.assertEqual(json.loads(self.rig.path.read_bytes())["reading"]["position"], 117)

    def test_dialog_does_not_authorize_corrupt_manual_marker(self):
        self.pump.write_bytes(b"{}")
        with self.assertRaises(ValueError):
            self.call()
        self.assertEqual(self.pump.read_bytes(), b"{}")
