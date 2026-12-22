"""The history writer is observational only. No hardware or GUI needed."""
from hashlib import sha256
import json
from unittest import TestCase
from unittest.mock import patch

import observe068
import stats070
import wire063
import test_zero069 as sim
import test_observe068 as captures

M=sim.MOVING
R=sim.REST
OUT=(26844,0,1)


class Lifetime(TestCase):
    def rig(self):
        c=sim.FastZero()
        self.addCleanup(c.doCleanups)
        c.setUp()
        c.latency=.021
        self.t=c.t
        self.enterContext(patch.object(wire063,'perf_counter_ns',lambda:round(c.t.t*1e9)))
        return c

    def read(self):
        p,=(self.t.root/'statistics').glob('*.stats.json')
        doc=json.loads(p.read_bytes())
        d=doc['payload']
        self.assertEqual(doc['sha256'],sha256(observe068.encoded(d)).hexdigest())
        self.assertEqual(d['version'],self.t.runner.app_version)
        self.assertNotIn('usbPairing',str(d))
        self.assertNotIn('operator',str(d))
        self.assertNotIn('mock-',str(d))
        return d

    def test_complete_across_retention_limit(self):
        c=self.rig()
        self.t.project['steps'][0]['cycles']=25
        c.drive([M,R,R])
        d=self.read()
        self.assertFalse(d['captureIssue'])
        self.assertEqual([w['index'] for w in d['strokes']],list(range(1,51)))
        self.assertEqual(d['state'],'completed')
        self.assertEqual(d['duty']['longestSec'],self.t.runner.status['pumpDuty']['longestSec'])
        for row in d['strokes'][1::2]:
            self.assertEqual(row['A'],[2,0,0])
            self.assertEqual(row['B'],[0,0,0])
            self.assertIsNone(row['postStopZero'])
            self.assertEqual(row['accepted'],0)

    def test_verified_zero_review_counted_once(self):
        c=self.rig()
        c.latency=.012
        c.drive([M,(26844,0,0),R,R,R])
        w=self.read()['strokes'][1]
        self.assertEqual(w['valid'],2)  # no extra credit for the 3 review reads
        self.assertEqual(w['raw26844'],1)
        self.assertEqual(w['A'],[1,1,1])
        self.assertEqual(w['B'],[0,0,0])
        self.assertIsNone(w['stopEcho'])
        self.assertEqual(w['accepted'],0)

    def test_unknown_target_single_hit_and_persistent_bad_post_stop(self):
        c=self.rig()
        self.t.runner.app_version='0.7.7'  # historical singleton replay
        c.drive([M,M,OUT],'fault')
        w=self.read()['strokes'][1]
        self.assertEqual(w['valid'],3)
        self.assertEqual(w['raw26844'],1)
        self.assertEqual(w['A'],[1,0,0])
        self.assertEqual(w['B'],[1,1,1])
        self.assertTrue(w['stopEcho'])
        self.assertIs(w['postStopZero'],False)
        self.assertIsNone(w['accepted'])

    def test_verified_three_post_stop(self):
        trial=captures.Capture('test_moving_26844_keeps_previous_zeros_separate_from_post_stop')
        self.addCleanup(trial.doCleanups)
        trial.test_moving_26844_keeps_previous_zeros_separate_from_post_stop()
        self.t=trial.t
        s=self.read()['strokes'][-1]
        self.assertTrue(s['postStopZero'])
        self.assertEqual(s['raw26844'],1)
        self.assertEqual(s['A'],[2,1,1])
        self.assertEqual(s['B'],[1,0,0])

    def test_no_false_hit_after_missing_reply(self):
        trial=captures.Capture('test_silent_retry_does_not_discard_first_stroke_or_reissue_motion')
        self.addCleanup(trial.doCleanups)
        trial.test_silent_retry_does_not_discard_first_stroke_or_reissue_motion()
        self.t=trial.t
        w=self.read()['strokes'][0]
        self.assertTrue(w['gap'])
        self.assertEqual(w['raw26844'],0)
        self.assertEqual(w['accepted'],120)

    def test_crc_failure_never_yields_position(self):
        c=self.rig()
        c.on_query=lambda p,r,i,a: a[:-1]+bytes([a[-1]^1]) if (p,r,i)==('COM4',3,2) else a
        c.drive([M,OUT],'fault')
        w=self.read()['strokes'][1]
        self.assertEqual(w['valid'],1)
        self.assertTrue(w['gap'])
        self.assertEqual(w['raw26844'],0)
        self.assertEqual(w['A'],[0,0,0])

    def test_disk_failure_after_stop_does_not_change_control(self):
        c=self.rig()
        order=[]
        def blocked(*a):
            order.append(tuple(self.t.commands))
            raise OSError()
        with patch.object(stats070.Counter,'save',blocked):
            c.drive([M,OUT],'fault')
        self.assertEqual(order,[tuple(self.t.commands)])
        self.assertEqual(order[0][-1],sim.STOP)
        self.assertTrue((self.t.root/'interrupted.run').exists())
        self.assertTrue(list((self.t.root/'observations').glob('*.json')))

    def test_stats_failure_does_not_invalidate_windows(self):
        c=self.rig()
        with patch.object(stats070.Counter,'add',side_effect=ValueError):
            c.drive([M,R,R])
        self.assertFalse((self.t.root/'statistics').exists())
        p,=(self.t.root/'observations').glob('*.json')
        self.assertFalse(json.loads(p.read_bytes())['payload']['captureIssue'])

    def test_unknown_when_capture_failed(self):
        c=self.rig()
        with patch.object(observe068,'HEAD',None):
            c.drive([M,R,R])
        self.assertTrue(self.read()['captureIssue'])

    def test_prior_and_current_statistics_match_run_version(self):
        for version in ('0.7.0','0.7.1'):
            with self.subTest(version=version):
                c=self.rig()
                c.t.runner.app_version=version
                c.drive([M,R,R])
                self.assertEqual(self.read()['version'],version)

    def test_older_version_no_migration(self):
        c=self.rig()
        self.t.runner.app_version='0.6.10'
        c.drive([M,R,R])
        self.assertFalse((self.t.root/'statistics').exists())
        self.assertTrue(list((self.t.root/'observations').glob('*.json')))
