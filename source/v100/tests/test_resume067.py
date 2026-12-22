"""Interrupted V0.6.7 runs on RAM-only serial ports. No automatic restart."""
from copy import deepcopy
import unittest
from unittest.mock import patch

import executor
from desktop import resume060 as resume
from run_record import encoded
import test_resume060 as fixture


def wash(amount=250, cycles=1, chip=False):
    return dict(id="chip" if chip else "wash", type="chip_rinse" if chip else "wash",
                washPort=7, volumeUl=amount, cycles=cycles, aspirateFlowUlMin=120,
                flowUlMin=120, **({"chipPort": 1} if chip else {"wastePort": 8}))


class Resume067(unittest.TestCase):
    def setUp(self):
        t = self.t = fixture.ResumeTests()
        self.addCleanup(t.doCleanups)
        t.setUp()
        self.addCleanup(t.tearDown)
        t.runner.app_version = "0.6.7"
        for pid in (2, 7, 8):
            p = t.project["ports"][pid-1]
            t.project["inventory"][str(pid)] = dict(name=p["name"], role=p["role"],
                availableUl=1000, reserveUl=None if pid == 8 else 5)

    def run_prefix(self, *deltas, interrupt="wait", review_zero=False):
        """None is a transient short reading, zero is nominal, others settle."""
        t = self.t
        draws = iter(deltas)
        pending = []

        def on_write(port, register, frame, reply):
            if review_zero and port == "COM4" and register == 4 and frame[1] == 6 and not t.pump[4]:
                pending.extend(((1, 0, 1), (26844, 0, 0), (0, 0, 0)))
            if port == "COM4" and register == 4 and frame[1] == 6 and t.pump[4]:
                target = t.pump[4]
                delta = next(draws)
                if delta != 0:
                    pending.append((max(1, target-3), target, 1))
                    if delta is None:
                        pending.extend(((target-1, target, 0), (target, target, 0)))
                    else:
                        pending.append((target+delta, target+delta, 0))
            return reply

        def on_read(port, register, _):
            if port == "COM4" and register == 3 and pending:
                pos, target, moving = pending.pop(0)
                t.pump.update({3: pos, 4: target, 8: moving})

        t.rig.filter = on_write
        t.rig.on_read = on_read
        return t.interrupt(interrupt, "break" if interrupt == "wait" else t.project["steps"][0]["id"])

    def tampered(self, change):
        t = self.t
        rows = deepcopy(t.events)
        change(rows)
        t.log.write_bytes(b"".join(map(encoded, rows)))
        self.assertFalse(t.preview()["eligible"])
        t.blocked()
        self.assertFalse(t.rig.frames)

    def test_249_wash_reload_approval_read_only(self):
        t = self.t
        t.project["steps"][0] = wash()
        original = deepcopy(t.project)
        offer = self.run_prefix(-1)
        self.assertTrue(offer["eligible"], offer["reason"])
        self.assertFalse(t.rig.frames)
        t.blocked()
        self.assertEqual(offer["port"], 8)
        with self.assertRaises(ValueError):
            t.approve(offer, confirmed=False)
        t.blocked()
        before = t.log.read_bytes()
        draft = t.approve(offer)
        self.assertEqual(draft["steps"], original["steps"][1:])
        self.assertEqual([draft["inventory"][pid]["availableUl"] for pid in ("7", "8")], [751, 751])
        self.assertEqual(t.project, original)
        self.assertEqual(before, t.log.read_bytes())
        self.assertEqual(t.runner.snapshot()["state"], "idle")
        self.assertEqual(t.runner.archive(t.run_id)["archiveState"], "incomplete")
        with self.assertRaises(ValueError):
            t.approve(offer)

    def test_multiple_steps_cycles_and_transient_warnings(self):
        t = self.t
        dose = t.project["steps"][0]
        dose.update(conditioningUl=10, conditioningCycles=2, volumeUl=99, transitionUl=21)
        t.project["steps"][:1] = [wash(25, 2), dose, wash(50, 2, chip=True)]
        offer = self.run_prefix(-2, None, +1, 0, -1, +2, -1)
        self.assertTrue(offer["eligible"], offer["reason"])
        self.assertEqual(offer["completed"], 3)
        summary = t.events[-1]["summary"]
        self.assertEqual([summary[k] for k in ("formalVolumeUl", "displacedVolumeUl", "chipRinseVolumeUl",
                                              "volumeWarningCount", "strokeIndex")], [98, 21, 101, 6, 14])
        actual = t.approve(offer)["inventory"]
        # P2 conditioning (11+10) and delivery 119, P7 wash 48 and rinse 101.
        # Only direct waste cycles consume P8 capacity.
        self.assertEqual([actual[k]["availableUl"] for k in ("2", "7", "8")], [860, 851, 931])

    def test_selected_plus_three_and_unknown_inventory(self):
        t = self.t
        t.cfg["volumeToleranceUl"] = 3
        t.project["inventory"]["2"]["availableUl"] = None
        offer = self.run_prefix(3)
        self.assertTrue(offer["eligible"], offer["reason"])
        self.assertEqual(t.events[-1]["summary"]["formalVolumeUl"], 7)
        self.assertIsNone(t.approve(offer)["inventory"]["2"]["availableUl"])

    def test_exact_and_transient_only_remain_nominal(self):
        t = self.t
        t.project["steps"][0].update(conditioningCycles=1, conditioningUl=6)
        offer = self.run_prefix(0, None)
        self.assertTrue(offer["eligible"], offer["reason"])
        self.assertFalse(any("evidence" in event for event in t.events))
        self.assertEqual(t.approve(offer)["inventory"]["2"]["availableUl"], 989)

    def test_independent_three_sample_zero_review_must_match(self):
        offer = self.run_prefix(-1, review_zero=True)
        self.assertTrue(offer["eligible"], offer["reason"])
        summary = self.t.events[-1]["summary"]
        self.assertEqual(summary["zeroReview"]["samples"], 3)
        self.assertEqual(summary["matchingPumpSamples"], 3)
        self.tampered(lambda rows: rows[-1]["summary"]["zeroReview"]["readings"][1].update(raw=1))
        self.tampered(lambda rows: rows[-1]["summary"]["zeroReview"].update(strokeIndex=1))
        self.tampered(lambda rows: rows[-1]["summary"].pop("zeroReview"))

    def test_staged_draft_restored_only_after_explicit_release(self):
        t = self.t
        offer = self.run_prefix(-1)
        path = t.root / "Desktop" / "workspace.json"
        data = dict(lang="zh", wiring="isolated")
        resume.storage.save(path, t.project, data)
        draft = resume.stage_draft(path, t.project, data, offer)
        self.assertEqual(resume.restore_draft(path, *draft, t.runner), (t.project, data, None))
        t.blocked()
        t.approve(offer)
        t.rig.frames.clear()
        runner = executor.Runner(storage=t.root, app_version="0.6.7")
        restored, _, after = resume.restore_draft(path, *draft, runner)
        self.assertTrue(after["restored"])
        self.assertEqual(restored, offer["candidate"])
        self.assertEqual(restored["inventory"]["2"]["availableUl"], 996)
        self.assertFalse(t.rig.frames)
        self.assertEqual(runner.snapshot()["state"], "idle")

    def test_only_partial_stroke_no_new_draft(self):
        offer = self.run_prefix(-1, interrupt="delivery")
        self.assertFalse(offer["eligible"])
        self.assertTrue(any("evidence" in event for event in self.t.events))
        self.t.blocked()

    def test_zero_or_identity_changed_after_offer(self):
        t = self.t
        offer = self.run_prefix(-1)
        self.assertTrue(offer["eligible"])
        for obj, change in ((t.pump, {4:1}), (t.pump, {8:1}), (t.pump, {31:2}),
                            (t.valve, {1:2, 2:2}), (t.rig.ports[0], {"location":"different"})):
            with self.subTest(change=change), patch.dict(obj, change), self.assertRaises(Exception):
                t.approve(offer)
            t.blocked()
            self.assertFalse(t.rig.writes)

    def test_reconciled_event_and_warning_must_be_unique_in_order(self):
        t = self.t
        t.project["steps"][0] = wash(10, 2)
        self.assertTrue(self.run_prefix(-1, -1)["eligible"])
        first, second = [i for i, e in enumerate(t.events) if "evidence" in e]
        completed = next(i for i, e in enumerate(t.events) if "volumeWarnings" in e)
        for i, change in enumerate((
            lambda e: e.pop(first),
            lambda e: e.insert(first, e[first]),
            lambda e: e.insert(first+1, e.pop(first)),
            lambda e: e[second].update(evidence=e[first]["evidence"]),
            lambda e: e[first].update(phase="preparation"),
            lambda e: e[first].update(portId=2),
            lambda e: e[first].update(stepId="other"),
            lambda e: e[first].update(motion="select"),
            lambda e: e[first+1].update(pumpPositionUl=10),
            lambda e: e[first+3].update(pumpPositionUl=10),
            lambda e: e[first+4].update(volumeUl=10),
            lambda e: e[completed].pop("volumeWarnings"),
            lambda e: e[completed]["volumeWarnings"].reverse(),
            lambda e: e[completed]["volumeWarnings"].append(e[second]["evidence"]),
            lambda e: e.insert(-2, e[first+1]),
        )):
            with self.subTest(case=i):
                self.tampered(change)

    def test_forged_copies_also_fail_semantic_checks(self):
        self.assertTrue(self.run_prefix(-1)["eligible"])
        for delta in (dict(accepted=1), dict(controllerTargetUl=5), dict(strokeIndex=True),
                      dict(port=7), dict(stepId="wrong"), dict(motion=False), dict(motion=1),
                      dict(matchingSamples=2), dict(deltaUl=1), dict(finalUl=5), dict(positionUl=5),
                      dict(requestedUl=4), dict(toleranceUl=3), dict(initialAt="not-a-time"),
                      dict(verifiedAt="2020-01-01T00:00:00+00:00"), dict(extra=0)):
            def change(rows):
                for row in rows:
                    if "evidence" in row:
                        row["evidence"].update(delta)
                    if "volumeWarnings" in row:
                        row["volumeWarnings"][0].update(delta)
                rows[-1]["summary"]["lastVolumeWarning"].update(delta)
            with self.subTest(delta=delta):
                self.tampered(change)

    def test_stale_summary_or_incomplete_stop(self):
        self.assertTrue(self.run_prefix(-1)["eligible"])
        for edit in (dict(volumeWarningCount=True), dict(volumeWarningCount=2), dict(lastVolumeWarning={}),
                     dict(volumeToleranceUl=0), dict(strokeIndex=1), dict(formalVolumeUl=4),
                     dict(displacedVolumeUl=0), dict(chipRinseVolumeUl=1), dict(pumpPositionUl=1),
                     dict(pumpTargetUl=1), dict(requestedTargetUl=1), dict(matchingPumpSamples=1),
                     dict(pumpVerification="unknown"), dict(stopAcknowledged=False), dict(postStopReadback={}),
                     dict(state="fault"), dict(postStopWarning=True), dict(interruptedMotion="dispense")):
            with self.subTest(edit=edit):
                self.tampered(lambda e:e[-1]["summary"].update(edit))

    def test_old_version_never_authorizes_reconciled_position(self):
        t = self.t
        self.assertTrue(self.run_prefix(-1)["eligible"])
        for version in ("0.6.6", "0.6.5", "0.5.2"):
            with self.subTest(version=version), self.assertRaises(ValueError):
                resume._boundary(t.project, t.events, version)

    def test_each_adjustment_must_fit_inventory_before_netting(self):
        t = self.t
        t.project["steps"][0] = wash(10, 2)
        offer = self.run_prefix(2, -2)
        self.assertTrue(offer["eligible"])
        self.assertEqual(offer["candidate"]["inventory"]["8"]["availableUl"], 980)
        for pid, available in (("8", 21), ("7", 26)):
            with patch.dict(t.project["inventory"][pid], availableUl=available), self.assertRaises(ValueError):
                resume._boundary(t.project, t.events, "0.6.7")

    def test_reduced_charge_must_preserve_formal_delivery(self):
        t = self.t
        self.assertTrue(self.run_prefix(-1)["eligible"])
        rows = deepcopy(t.events)
        rows[-1]["summary"].update(formalVolumeUl=0, displacedVolumeUl=4)
        with patch.dict(t.project["steps"][0], transitionUl=4, volumeUl=1), self.assertRaises(ValueError):
            resume._boundary(t.project, rows, "0.6.7")
