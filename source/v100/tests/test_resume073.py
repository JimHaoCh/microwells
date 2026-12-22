"""Read-only handoff after independently reviewed strokes on in-memory RTU."""
from copy import deepcopy
import unittest

import executor
from desktop import resume060 as resume
import test_resume067 as fixture


class Boundary073(unittest.TestCase):
    def setUp(self):
        self.flow = fixture.Resume067()
        self.addCleanup(self.flow.doCleanups)
        self.flow.setUp()
        self.t = self.flow.t
        self.t.runner.app_version = "0.7.3"

    def interrupted(self, *deltas):
        t = self.t
        t.project["steps"][0] = fixture.wash(20, len(deltas))
        self.flow.run_prefix(*deltas, review_zero=True)
        t.runner = executor.Runner(storage=t.root, app_version="0.7.3")
        offer = t.preview()
        self.assertTrue(offer["eligible"], offer["reason"])
        self.assertFalse(t.rig.frames)
        t.blocked()
        return offer

    def test_two_zero_reviews_reload_and_manual_approval(self):
        t = self.t
        offer = self.interrupted(-1, 0)
        self.assertEqual(offer["completed"], 1)
        self.assertEqual(offer["next_step"], 2)
        self.assertEqual(offer["port"], 8)
        self.assertEqual([e["strokeIndex"] for e in t.events
                          if e.get("kind") == "automatic_zero_review"], [2, 4])
        with self.assertRaises(ValueError):
            t.approve(offer, confirmed=False)
        t.blocked()
        self.assertFalse(t.rig.frames)
        actual = t.approve(offer)
        self.assertEqual(actual["steps"], t.project["steps"][1:])
        self.assertEqual([actual["inventory"][p]["availableUl"] for p in ("7","8")], [961, 961])
        self.assertFalse(t.rig.writes)
        self.assertEqual(t.runner.snapshot()["state"], "idle")

    def test_invalid_earlier_review_does_not_reuse_a_later_valid_result(self):
        self.interrupted(0, 0)
        t = self.t
        first, second = [i for i,e in enumerate(t.events) if e.get("kind") == "automatic_zero_review"]
        def boundary(rows):
            return resume._boundary(t.project, rows, "0.7.3", run_id=t.run_id)
        self.assertEqual(boundary(t.events)[0], 1)
        for i, change in enumerate((
            lambda e: e.pop(first),
            lambda e: e.insert(first, deepcopy(e[first])),
            lambda e: e[first].update(runId="00000000-0000-0000-0000-000000000000"),
            lambda e: e[first].update(level=2),
            lambda e: e[first].update(level=True),
            lambda e: e[first].update(strokeIndex=4),
            lambda e: e[first].update(volumeConfirmed=True),
            lambda e: e[first].update(evidence=e[second]["evidence"]),
            lambda e: e[first]["evidence"]["readings"][1].update(motion=1),
            lambda e: e[first]["evidence"]["readings"][0].update(valveTarget=1),
            lambda e: e[first]["evidence"]["readings"][0].update(pumpAt=e[second]["time"]),
            lambda e: e[first+1].update(reviewedZero=False),
            lambda e: e[-1]["summary"].update(zeroReviewCounts={"level1": 1, "level2": 1}),
            lambda e: e[-1]["summary"].update(zeroReview=e[first]["evidence"]),
            lambda e: e[-1]["summary"].update(level2Blocked=True),
            lambda e: e[-1]["summary"].update(level2Review=e[first]["evidence"]),
        )):
            rows = deepcopy(t.events)
            change(rows)
            with self.subTest(case=i), self.assertRaises(ValueError):
                boundary(rows)
        t.blocked()
        self.assertFalse(t.rig.frames)

    def test_level_two_then_interruption_requires_original_recovery(self):
        # An earlier automatic STOP does not authorize a new manual draft.
        t = self.t
        pending = []
        def write(port, register, frame, reply):
            if port == "COM4" and frame[1] == 6:
                if register == 4 and t.pump[4] == 0:
                    pending.extend(((1,0,1), (26844,0,1)))
                elif register == 8:
                    t.pump.update({3:0,4:0,8:0})
            return reply
        def read(port, register, count):
            if port == "COM4" and register == 3 and pending:
                t.pump.update(zip((3,4,8), pending.pop(0)))
        t.rig.filter, t.rig.on_read = write, read
        offer = t.interrupt()
        self.assertEqual(t.events[-1]["summary"]["zeroReviewCounts"], {"level1":0,"level2":1})
        self.assertFalse(offer["eligible"])
        self.assertFalse(t.rig.frames)
        t.blocked()
