"""Restart the real runner over RAM-backed Modbus ports. No device access."""
from copy import deepcopy
from hashlib import sha256
import json
import unittest
from unittest.mock import patch

import executor
import manual034
import modbus
import service_guard
from desktop import model, resume060 as resume
from run_record import encoded
import test_auto036 as auto
from test_manual034 import NoDelayEvent


class ResumeTests(unittest.TestCase):
    execute = auto.LinkedFlow.execute
    advance = auto.LinkedFlow.advance
    commands = auto.LinkedFlow.commands

    def setUp(self):
        auto.LinkedFlow.setUp(self)
        self.root = self.root / "MicrowellFlow"
        self.cancel = NoDelayEvent()
        self.project["steps"] += [
            dict(id="break", type="wait", label="Wait", durationSec=120),
            model.default_project("en")["steps"][2],
        ]
        self.project["inventory"] = {
            "2":dict(name="Reagent 1", role="reagent", availableUl=40, reserveUl=5),
            "8":dict(name="Waste", role="waste", availableUl=50, reserveUl=None),
        }
        self.runner = executor.Runner(storage=self.root, clock=lambda: self.t, app_version="0.5.2")

    def tearDown(self):
        auto.LinkedFlow.tearDown(self)
        self.assertFalse(self.rig.writes)

    def interrupt(self, phase="wait", step_id="break"):
        def tick(seconds):
            state = self.runner.snapshot()
            if (state["phase"] == phase and state["stepId"] == step_id
                    and (phase != "delivery" or state["motion"] == "dispense")):
                self.runner.stop()
            self.advance(seconds)
        self.runner.wait = tick
        state = self.execute(state="stopped")
        self.run_id = state["runId"]
        self.log = self.root / "runs" / (self.run_id + ".jsonl")
        self.snapshot = self.log.with_suffix(".snapshot.json")
        self.events = [json.loads(row) for row in self.log.read_bytes().splitlines()]
        self.rig.frames.clear()
        self.runner = executor.Runner(storage=self.root, app_version="0.6.0")
        return self.preview()

    def preview(self):
        return resume.preview(self.runner, self.project, "isolated")

    def approve(self, review, confirmed=True):
        return resume.approve(self.runner, self.project, "isolated", review, self.cancel, confirmed=confirmed)

    def blocked(self):
        self.assertTrue(self.runner.record.marker.exists())
        self.assertTrue(self.runner.snapshot()["recoveryRequired"])

    def test_wait_restart_after_infusion_no_motion_or_duplicate(self):
        original = deepcopy(self.project)
        result = self.interrupt()
        self.assertTrue(result["eligible"], result["reason"])
        self.assertEqual(result["next_step"], 2)
        self.assertEqual(result["port"], 1)
        self.assertIn("等待", result["reason"])
        self.assertFalse(self.rig.frames)
        self.blocked()
        before = self.snapshot.read_bytes(), self.log.read_bytes()
        draft = self.approve(result)
        self.assertIsNot(draft, result["candidate"])
        self.assertEqual(self.project, original)
        self.assertEqual(original["steps"][1:], draft["steps"])
        self.assertEqual(draft["inventory"]["2"]["availableUl"], 35)
        self.assertEqual(self.runner.snapshot()["state"], "idle")
        self.assertFalse(self.runner.record.marker.exists())
        self.assertEqual(before, (self.snapshot.read_bytes(), self.log.read_bytes()))
        self.assertEqual(self.runner.archive(self.run_id)["archiveState"], "incomplete")
        self.assertEqual([r["kind"] for r in self.runner.archive(self.run_id)["recoveryEvents"]],
                         ["remaining_draft_review", "recovery_verified"])
        self.assertGreaterEqual(sum(f == modbus.read_request(128, 3, 2) for dev, f in self.rig.frames), 4)
        self.assertGreaterEqual(sum(f == modbus.read_request(128, 1, 2) for dev, f in self.rig.frames), 4)
        with self.assertRaises(ValueError):
            self.approve(result)

    def test_only_explicit_new_start_runs_suffix_and_previous_dose_is_not_repeated(self):
        result = self.interrupt()
        proposal = self.approve(result)
        self.assertFalse(self.rig.writes)
        self.runner = executor.Runner(storage=self.root, clock=lambda: self.t, app_version="0.6.0")
        self.runner.wait = self.advance
        self.project = proposal
        self.check = manual034.Check(self.check.pump, self.check.valve, result["port"], self.check.binding)
        status = self.execute()
        self.assertNotEqual(status["runId"], self.run_id)
        self.assertEqual([val for dev, reg, val in self.commands if dev=="COM5" and reg==2], [3,1])
        self.assertEqual([val for dev, reg, val in self.commands if dev=="COM4" and reg==4], [120,0])
        self.assertEqual(self.runner.archive(self.run_id)["archiveState"], "incomplete")
        self.assertEqual(self.runner.archive(status["runId"])["archiveState"], "complete")
        self.rig.frames.clear()

    def test_zero_motion_wait_then_checkpoint(self):
        self.project["steps"][:2] = [
            dict(id="a", type="wait", label="Wait", durationSec=1),
            dict(id="break", type="checkpoint", label="Manual")]
        result = self.interrupt("checkpoint")
        self.assertTrue(result["eligible"], result["reason"])
        candidate = self.approve(result)
        self.assertEqual("checkpoint", candidate["steps"][0]["type"])

    def test_checkpoint_restarted_with_transient_pairing(self):
        self.project["steps"][1] = dict(id="break", type="checkpoint", label="Manual")
        self.runner.app_version="0.6.0"
        self.interrupt("checkpoint")
        self.cfg.pop("usbPairing")
        result = self.preview()
        self.assertTrue(result["eligible"], result["reason"])
        candidate = self.approve(result)
        self.assertEqual("checkpoint", candidate["steps"][0]["type"])
        self.assertNotIn("usbPairing", self.cfg)
        self.assertEqual(candidate["hardware"]["usbPairing"], self.check.binding)

    def test_multi_cycle_wash(self):
        self.project["steps"][0] = model.default_project("en")["steps"][1]
        self.project["steps"][0].update(cycles=2, volumeUl=5)
        result = self.interrupt()
        self.assertTrue(result["eligible"], result["reason"])
        self.assertEqual(result["port"], 8)
        self.assertEqual(self.approve(result)["inventory"]["8"]["availableUl"], 40)

    def test_conditioning_and_delivery(self):
        self.project["steps"][0].update(conditioningCycles=2, conditioningUl=3)
        result = self.interrupt()
        self.assertTrue(result["eligible"], result["reason"])
        self.assertEqual(result["port"], 1)
        self.assertEqual(self.approve(result)["inventory"]["8"]["availableUl"], 44)

    def test_first_step_not_finished(self):
        self.project["steps"].pop(0)
        result = self.interrupt()
        self.assertFalse(result["eligible"])
        self.assertEqual(result["original"], self.project)
        self.assertIsNone(result["candidate"])
        self.blocked()

    def test_no_resume_mid_select_or_stroke(self):
        self.project["steps"].pop(1)
        result = self.interrupt("preparation", self.project["steps"][1]["id"])
        self.assertFalse(result["eligible"])
        self.pump.update({3:0,4:0})
        self.assertFalse(self.preview()["eligible"])
        self.blocked()

    def test_no_resume_even_if_dispense_looks_done(self):
        self.project["steps"].pop(1)
        result = self.interrupt("delivery", self.project["steps"][1]["id"])
        self.assertFalse(result["eligible"])
        self.assertEqual((0,0),(self.pump[3], self.pump[4]))
        self.blocked()

    def test_changed_snapshot_corrupt_log_or_no_id(self):
        self.interrupt()
        raw = self.snapshot.read_bytes()
        digest = self.snapshot.with_suffix(".sha256")
        self.snapshot.write_bytes(raw + b" ")
        self.assertIsNone(self.preview()["original"])
        value = json.loads(raw)
        value.pop("deviceIdentities")
        self.snapshot.write_bytes(encoded(value))
        digest.write_bytes(sha256(encoded(value)).hexdigest().encode())
        self.assertFalse(self.preview()["eligible"])
        self.snapshot.write_bytes(raw)
        digest.write_bytes(sha256(raw).hexdigest().encode())
        self.assertTrue(self.preview()["eligible"])
        log = self.log.read_bytes()
        for bad in (log[:-1], b"", log + b"\n", b"{}\n" + log, log*2, log + b'{"x":1}\n'):
            self.log.write_bytes(bad)
            self.assertFalse(self.preview()["eligible"])
        self.blocked()

    def test_log_contradictions(self):
        self.interrupt()
        def changed(fn):
            events = deepcopy(self.events)
            fn(events)
            self.log.write_bytes(b"".join(map(encoded, events)))
            self.assertFalse(self.preview()["eligible"])
        changed(lambda e: e.insert(-2, e[1]))
        changed(lambda e: e.pop(1))
        changed(lambda e: e[1].update(portId=4))
        changed(lambda e: e[1].update(elapsedSeconds=10000))
        changed(lambda e: e[-1]["summary"].update(pumpPositionUl=113, pumpTargetUl=114))
        changed(lambda e: e[-1]["summary"].update(stopAcknowledged=False))
        changed(lambda e: e[-1]["summary"].update(valvePort=8))
        changed(lambda e: e[-1]["summary"].update(formalVolumeUl=0))
        changed(lambda e: e[-1]["summary"].update(interruptedMotion="select"))
        self.blocked()

    def test_reject_stale_draft_and_modified_plan(self):
        p = self.interrupt()
        with patch.dict(self.project["ports"][3], name="wrong reagent"):
            self.assertFalse(self.preview()["eligible"])
        for obj, attrs in ((self.cfg["valve"], {"port": "COM6"}),
                           (self.project["steps"][-1], {"volumeUl":1}),
                           (p["candidate"]["steps"][0], {"durationSec":9}),
                           (p, {"next_step":1})):
            with patch.dict(obj, attrs), self.assertRaises(ValueError):
                self.approve(p)
        self.assertFalse(self.rig.frames)
        self.blocked()

    def test_only_operator_can_change(self):
        candidate = self.interrupt()["candidate"]
        current = deepcopy(candidate)
        current["experiment"]["operator"]="New"
        self.assertTrue(resume.unchanged(candidate,current))
        current["ports"][0]["name"]="Another"
        self.assertFalse(resume.unchanged(candidate,current))
        self.assertFalse(resume.unchanged(None,None))

    def test_requires_explicit_consent_no_previous_lock_or_user_cancellation(self):
        result = self.interrupt()
        for flag in (False, None, 1, "yes"):
            with self.assertRaises(ValueError):
                self.approve(result, flag)
        for filename in (service_guard.PENDING, manual034.PENDING, manual034.PUMP_PENDING):
            file = self.root / filename
            file.write_bytes(b"other")
            with self.assertRaises(ValueError):
                self.approve(result)
            file.unlink()
        self.cancel.set()
        with self.assertRaises((ValueError, InterruptedError)):
            self.approve(result)
        self.assertFalse(self.rig.frames)
        self.blocked()

    def test_motion_alarm_mismatched_port_target_and_pairing_block(self):
        result = self.interrupt()
        for obj, values in ((self.valve,{1:8,2:8}),(self.valve,{1:0,2:0}),
                            (self.pump,{3:113,4:114}),(self.pump,{8:1}), (self.pump,{31:1}),
                            (self.valve,{31:1}), (self.rig.ports[0],{"location":"changed"})):
            with self.subTest(values=values), patch.dict(obj,values), self.assertRaises(Exception):
                self.approve(result)
            self.blocked()

    def test_race_while_holding_control_lock(self):
        result = self.interrupt()
        count = 0
        def change(port,reg,n):
            nonlocal count
            if port=="COM4" and reg==3:
                count += 1
                if count == 3:
                    self.log.write_bytes(self.log.read_bytes() + b"torn")
        self.rig.on_read = change
        with self.assertRaises(ValueError):
            self.approve(result)
        self.assertGreaterEqual(count,3)
        self.blocked()

    def stage(self, transient=False):
        self.interrupt()
        self.path = self.root / "Desktop" / "workspace.json"
        if transient:
            self.cfg.pop("usbPairing")
        self.data = dict(lang="zh", wiring="isolated", operators060=["one", "two"])
        self.project["experiment"]["operator"] = "new"
        resume.storage.save(self.path, self.project, self.data)
        self.offer = self.preview()
        self.staged = resume.stage_draft(self.path, self.project, self.data, self.offer)
        self.assertNotIn("continued060", self.data)
        self.assertEqual(self.staged, resume.storage.load(self.path))
        self.assertFalse(self.rig.frames)

    def restore(self):
        self.runner = executor.Runner(storage=self.root, app_version="0.6.0")
        return resume.restore_draft(self.path, *resume.storage.load(self.path), self.runner)

    def test_staging_before_approval_restores_original(self):
        self.stage(transient=True)
        self.assertEqual(self.restore(), (self.project, self.data, None))
        self.blocked()
        self.assertEqual(self.preview(), self.offer)
        self.assertEqual(self.approve(self.offer), self.staged[0])

    def test_restored_after_approval_no_replay(self):
        self.stage()
        self.approve(self.offer)
        self.rig.frames.clear()
        self.staged[0]["experiment"]["operator"] = "another"
        resume.storage.save(self.path, *self.staged)
        project, data, offer = self.restore()
        self.assertEqual((project, data), self.staged)
        self.assertEqual(offer["candidate"], self.offer["candidate"])
        self.assertEqual(offer["original"], self.offer["original"])
        self.assertEqual(offer["port"], 1)
        self.assertEqual(offer["next_step"], 2)
        self.assertTrue(offer["restored"])
        self.assertFalse(self.rig.frames)

    def test_release_interrupted_after_receipt(self):
        self.stage()
        with patch.object(self.runner.record, "complete", side_effect=OSError):
            with self.assertRaises(executor.ExecutionError):
                self.approve(self.offer)
        self.assertEqual(self.restore(), (self.project, self.data, None))
        self.blocked()
        review = self.preview()
        self.assertTrue(review["eligible"], review["reason"])
        self.approve(review)
        self.assertEqual(self.restore()[2]["next_step"], 2)

    def test_invalid_staging_data_rejected(self):
        self.stage()
        self.approve(self.offer)
        p, data = self.staged
        for obj, changes in ((p["steps"][0], {"durationSec":1}),
                             (p["ports"][1], {"name":"unknown"}),
                             (p["hardware"]["usbPairing"]["valve"], {"location":"changed"}),
                             (data["continued060"], {"port":7}), (data["continued060"], {"step":3}),
                             (data["continued060"], {"candidateSHA256":"bad"}),
                             (data["continued060"], {"run":"../other"})):
            with patch.dict(obj,changes), self.assertRaises(ValueError):
                resume.restore_draft(self.path, p, data, self.runner)
        self.log.write_bytes(self.log.read_bytes()+b"torn")
        with self.assertRaises(ValueError):
            self.restore()

    def test_missing_verified_receipt_and_other_marker_rejected(self):
        self.stage()
        self.approve(self.offer)
        self.runner.record.marker.write_text("12345678-1234-1234-1234-123456789abc\n")
        with self.assertRaises(ValueError):
            self.restore()
        self.runner.record.marker.unlink()
        receipt = self.log.with_suffix(".recovery.jsonl")
        receipt.write_bytes(receipt.read_bytes().splitlines(keepends=True)[0])
        with self.assertRaises(ValueError):
            self.restore()

    def test_atomic_write_failure_leaves_original_locked(self):
        result = self.interrupt()
        path = self.root / "Desktop" / "workspace.json"
        data = {"lang":"zh"}
        resume.storage.save(path,self.project,data)
        self.assertEqual(resume.restore_draft(path,self.project,data,self.runner), (self.project,data,None))
        with patch.object(resume.storage, "_replace", side_effect=OSError), self.assertRaises(OSError):
            resume.stage_draft(path,self.project,data,result)
        self.assertEqual(resume.storage.load(path), (self.project,data))
        self.blocked()
        result["candidate"]["steps"][0]["durationSec"]=5
        with self.assertRaises(ValueError):
            resume.stage_draft(path,self.project,data,result)
        self.assertEqual(resume.storage.load(path), (self.project,data))
        self.assertFalse(self.rig.frames)
        self.blocked()
