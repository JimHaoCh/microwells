"""Step-boundary handoff over the real Runner and RAM-backed RTU devices."""
from hashlib import sha256
import json
import unittest
from unittest.mock import patch

import executor
from desktop import resume060 as resume
from run_record import encoded, invalidate_drafts
import test_resume067 as fixture


class Boundary070(unittest.TestCase):
    def setUp(self):
        # Resume067 wraps the ResumeTests rig, including the no-writes check
        # after interruption. Only the simulated devices can receive frames.
        self.flow = fixture.Resume067()
        self.addCleanup(self.flow.doCleanups)
        self.flow.setUp()
        self.t = self.flow.t
        self.t.runner.app_version = "0.7.0"

    def interrupt(self, *deltas):
        t = self.t
        version = t.runner.app_version
        self.flow.run_prefix(*deltas)
        self.assertEqual(json.loads(t.snapshot.read_bytes())["appVersion"], version)
        self.seal = t.log.with_suffix(".progress.json")
        # The older fixture restarts a 0.6.0 reader. Exercise the 0.7.0 reader
        # explicitly, including when the records are from an older release.
        t.runner = executor.Runner(storage=t.root, app_version="0.7.0")
        t.blocked()
        offer = t.preview()
        self.assertFalse(t.rig.frames)
        return offer

    def stage(self, offer):
        t = self.t
        self.path = t.root / "Desktop" / "workspace.json"
        self.data = dict(lang="zh", wiring="isolated")
        resume.storage.save(self.path, t.project, self.data)
        resume.stage_draft(self.path, t.project, self.data, offer)

    def restore(self):
        runner = executor.Runner(storage=self.t.root, app_version="0.7.0")
        return resume.restore_draft(self.path, *resume.storage.load(self.path), runner)

    def test_integer_valued_float_volume_at_verified_boundary(self):
        t = self.t
        t.project["steps"][0].update(volumeUl=100.0, transitionUl=20.0)
        offer = self.interrupt(0)
        self.assertTrue(offer["eligible"], offer["reason"])
        self.assertEqual((offer["completed"], offer["next_step"], offer["port"]), (1, 2, 1))
        receipts = [r for r in t.events if r.get("kind") == "stroke_verified"]
        self.assertEqual([(r["fromUl"], r["requestedUl"], r["positionUl"]) for r in receipts],
                         [(0, 120, 120), (120, 0, 0)])
        self.assertTrue(all(type(r["positionUl"]) is int for r in receipts))
        draft = t.approve(offer)
        self.assertEqual(draft["steps"], t.project["steps"][1:])
        self.assertEqual(draft["inventory"]["2"]["availableUl"], 880)
        self.assertEqual(t.runner.archive(t.run_id)["archiveState"], "incomplete")
        self.assertFalse(t.runner.record.marker.exists())

    def test_adjusted_draw_staged_and_reloaded_only_after_review(self):
        t = self.t
        t.project["steps"][0] = fixture.wash(250)
        offer = self.interrupt(-1)
        self.assertTrue(offer["eligible"], offer["reason"])
        self.assertEqual(offer["port"], 8)
        receipts = [r for r in t.events if r.get("kind") == "stroke_verified"]
        self.assertEqual([(r["fromUl"], r["requestedUl"], r["positionUl"]) for r in receipts],
                         [(0, 250, 249), (249, 0, 0)])
        before = t.snapshot.read_bytes(), t.log.read_bytes(), self.seal.read_bytes()
        self.stage(offer)
        self.assertEqual(self.restore(), (t.project, self.data, None))
        t.blocked()
        self.assertFalse(t.rig.frames)
        draft = t.approve(offer)
        self.assertTrue(t.rig.frames)
        self.assertFalse(t.rig.writes)
        t.rig.frames.clear()
        restored, _, after = self.restore()
        self.assertTrue(after["restored"])
        self.assertEqual(restored, draft)
        self.assertEqual(restored["steps"], t.project["steps"][1:])
        self.assertEqual([restored["inventory"][p]["availableUl"] for p in ("7", "8")], [751, 751])
        self.assertEqual(before, (t.snapshot.read_bytes(), t.log.read_bytes(), self.seal.read_bytes()))
        self.assertFalse(t.rig.frames)
        self.seal.unlink()
        with self.assertRaises(ValueError):
            self.restore()
        self.assertFalse(t.rig.frames)

    def test_missing_torn_or_mismatched_seal_blocks_existing_offer(self):
        t = self.t
        offer = self.interrupt(0)
        self.assertTrue(offer["eligible"], offer["reason"])
        original = self.seal.read_bytes()
        wrong = json.loads(original)
        wrong["progress"]["eventsSHA256"] = "0" * 64
        wrong["sha256"] = sha256(encoded(wrong["progress"])).hexdigest()
        for case, content in (("missing", None), ("torn", original[:15]),
                              ("different log", encoded(wrong))):
            with self.subTest(case=case):
                if content is None:
                    self.seal.unlink()
                else:
                    self.seal.write_bytes(content)
                self.assertFalse(t.preview()["eligible"])
                with self.assertRaises(ValueError):
                    t.approve(offer)
                t.blocked()
                self.assertFalse(t.rig.frames)
        self.seal.write_bytes(original)
        self.assertTrue(t.preview()["eligible"])

    def test_failed_seal_preserves_the_interruption(self):
        t = self.t
        with patch.object(t.runner.record, "seal_progress", side_effect=OSError("disk full")) as write:
            offer = self.interrupt(0)
        write.assert_called_once()
        self.assertTrue(t.events[-1]["summary"]["stopAcknowledged"])
        self.assertFalse(self.seal.exists())
        self.assertFalse(offer["eligible"])
        t.blocked()

    def test_previous_service_epoch_must_still_match(self):
        t = self.t
        t.root.mkdir(exist_ok=True)
        epoch = t.root / "recovery051.epoch"
        epoch.write_bytes(encoded(dict(station="first")))
        offer = self.interrupt(0)
        self.assertTrue(offer["eligible"], offer["reason"])
        epoch.write_bytes(encoded(dict(station="second")))
        self.assertFalse(t.preview()["eligible"])
        with self.assertRaises(ValueError):
            t.approve(offer)
        t.blocked()
        self.assertFalse(t.rig.frames)

    def test_new_manual_operation_invalidates_staged_handoff_after_unlock(self):
        t = self.t
        offer = self.interrupt(0)
        self.assertTrue(offer["eligible"], offer["reason"])
        self.stage(offer)
        t.approve(offer)
        self.assertFalse(t.rig.writes)
        t.rig.frames.clear()
        self.assertTrue(self.restore()[2]["restored"])
        record = t.runner.record
        record.acquire()
        try:
            invalidate_drafts(t.root)
        finally:
            record.release()
        with self.assertRaises(ValueError):
            self.restore()
        self.assertFalse(t.rig.frames)

    def test_recheck_seal_before_releasing_marker(self):
        t = self.t
        offer = self.interrupt(0)
        self.assertTrue(offer["eligible"], offer["reason"])

        def lose_seal(port, register, count):
            if port == "COM4" and register == 3 and self.seal.exists():
                self.seal.unlink()

        t.rig.on_read = lose_seal
        with self.assertRaises(ValueError):
            t.approve(offer)
        self.assertFalse(self.seal.exists())
        self.assertFalse(t.rig.writes)
        t.blocked()

    def test_0610_logs_without_seal_or_stroke_receipts_remain_supported(self):
        t = self.t
        t.runner.app_version = "0.6.10"
        offer = self.interrupt(0)
        self.assertFalse(self.seal.exists())
        self.assertFalse(any(r.get("kind") == "stroke_verified" for r in t.events))
        self.assertTrue(offer["eligible"], offer["reason"])
        self.assertEqual(t.approve(offer)["steps"], t.project["steps"][1:])
        self.assertFalse(t.runner.record.marker.exists())
