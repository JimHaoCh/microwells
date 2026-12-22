"""Additional six checks on a live stroke, using simulated transport and clocks."""
import unittest
import test_loop073 as cycles
import test_settled067 as recipe

BAD = 26844

class LateRetry(unittest.TestCase):
    def prepare(self, disturbance=None):
        case = cycles.PerDispense()
        case.setUp()
        self.addCleanup(case.doCleanups)
        self.probes = {}
        def inject(stroke, n):
            # Each complete sample takes 160 ms on this virtual clock.
            # Post-STOP mismatch = t0, candidate 17*(80+160) = 4080 ms,
            # sixth outlier at 5280 ms, last new check at 6480 ms.
            case.t.t += .160
            self.probes[stroke] = n
            case.t.pump[3] = BAD if n < 18 or n == 24 else 0
            if disturbance:
                disturbance(case, stroke, n)
        case.inject = inject
        return case

    def test_one_fresh_allowance_per_discharge_including_return_to_same_port(self):
        c = self.prepare()
        c.play([2,2,2],[recipe.infusion("first"),recipe.wash(),recipe.infusion("last")])
        self.assertEqual(c.stops,[1,2,3])
        self.assertEqual(self.probes, {1:30,2:30,3:30})
        self.assertEqual([e["portId"] for e in c.events], [1,8,1])
        for event in c.events:
            key="p1Monitoring" if event["portId"]==1 else "portMonitoring"
            m=event["evidence"][key]
            attempt=m["lateRetry"]
            self.assertEqual((attempt["count"],attempt["phase"],attempt["round"]),(1,"original",6))
            for field,expected in (("triggerMs",5280),("initialMs",1200)):
                self.assertLessEqual(abs(attempt[field]-expected),1)
            for field,expected in (("waitMs",4080),("elapsedMs",1200)):
                self.assertLessEqual(abs(m["verification"][field]-expected),1)
            self.assertFalse(event["volumeConfirmed"])

    def test_retry_failure_on_next_stroke_preserves_first_receipt_and_lock(self):
        def interrupt(c, stroke, n):
            if stroke==2 and n==30:
                c.t.pump[3]=BAD
        c=self.prepare(interrupt)
        s=c.play([2,2,0],terminal='fault',blocked=2)
        self.assertEqual(self.probes,{1:30,2:30})
        self.assertEqual(len(c.events),1)
        self.assertTrue(s['recoveryRequired'])
        self.assertEqual(s['portMonitoring']['lateRetry']['count'],1)
        self.assertNotIn('verification',s['portMonitoring'])

    def test_no_retry_for_late_initial_outlier_reply(self):
        def late(c,stroke,n):
            if n==24:
                c.t.t+=.16
        c=self.prepare(late)
        s=c.play([2,0],terminal='fault',blocked=1)
        self.assertNotIn("lateRetry",s.get("portMonitoring",{}))
        self.assertEqual(self.probes,{1:24})

    def test_stop_on_final_new_sample_cannot_advance(self):
        def cancel(c, stroke, n):
            if n==30:
                c.t.runner.stop()
        c=self.prepare(cancel)
        c.play([2,0],terminal='stopped',blocked=1)
        self.assertEqual(self.probes,{1:30})
        self.assertEqual(c.stops,[1])
        self.assertEqual(c.events,[])
