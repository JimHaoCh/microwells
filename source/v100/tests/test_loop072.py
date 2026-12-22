"""Real protocol against in-memory adapters, including persistent run markers."""
import unittest
from unittest.mock import patch
import executor
import test_settled067 as plan
import test_zero069 as wire
from desktop import quick070

class Loop(unittest.TestCase):
    def setUp(self):
        self.sim=c=wire.FastZero()
        self.addCleanup(c.doCleanups)
        c.setUp()
        self.addCleanup(c.tearDown)
        self.t=c.t
        self.t.project['steps']=[plan.infusion(),dict(id='wait',type='wait',durationSec=1,label='next')]
        self.after=lambda t:None
        self.poll=0
        self.word=26844

    def play(self,state='completed',stops=1,n=5):
        t=self.t
        original=executor.SerialDriver.stop
        def stop(d):
            reply=original(d)
            t.pump.update({3:0,4:0,8:0})
            self.after(t)
            return reply
        with patch.object(executor.SerialDriver,'stop',stop):
            s=self.sim.drive([(x,0,1) for x in (3,2,1) for i in range(4)]+[wire.MOVING]*n+[(self.word,0,1)],state,stops=stops)
        if state=='completed':
            self.assertFalse(s['recoveryRequired'])
            r=s['level2Review']
            self.assertFalse(r['volumeConfirmed'])
            self.assertEqual(r['finalReview']['samples'],3)
            self.assertEqual(r['postStopReview']['samples'],3)
            self.assertEqual(r['postStopReadback']['samples'],2)
            self.assertEqual(len([e for e in s['events'] if e.get('kind')=='automatic_zero_review']),1)
        else:
            self.assertTrue(s['recoveryRequired'])
        return s

    def test_p1_no_redose(self):
        s=self.play()
        self.assertEqual(s['lastCompletedStepId'],'wait')
        self.assertEqual(self.t.commands.count(wire.ATTEMPT),1)
    def test_p8(self):
        self.t.project['steps']=[plan.wash()]
        self.play()
    def test_second_fault(self):
        # V0.7.2 historical lock semantics, before per-dispense eligibility.
        self.t.runner.app_version='0.7.2'
        self.t.project['steps']=[plan.wash(cycles=2)]
        s=self.play('fault',2)
        self.assertEqual(quick070.level(s),quick070.HOLD)
    def test_still_moving(self):
        self.after=lambda t:t.pump.update({8:1})
        self.play('fault')
    def test_alarm(self):
        self.after=lambda t:t.pump.update({31:1})
        self.play('fault')
    def test_wrong_valve(self):
        self.after=lambda t:t.valve.update({1:8,2:8})
        self.play('fault')
    def test_wrong_target(self):
        self.after=lambda t:t.pump.update({4:1})
        self.play('fault')
    def test_other_overflow(self):
        self.word=26845
        self.play('fault')
    def test_operator_stop(self):
        self.after=lambda t:t.runner.stop()
        self.play('stopped')
    def test_last_pair_drift(self):
        def after(t):
            orig=t.rig.on_read
            def read(p,r,k):
                orig(p,r,k)
                if p=='COM4' and r==3:
                    self.poll+=1
                    if self.poll==6:t.pump[7]=2
            t.rig.on_read=read
        self.after=after
        self.play('fault')
        self.assertEqual(self.poll,6)
    def test_next_stroke_normal(self):
        self.t.project['steps']=[plan.wash(cycles=2)]
        def resume(t):
            self.sim.discharging=False
            t.rig.on_read=lambda *args:None
            t.rig.filter=lambda p,r,f,a:a
        self.after=resume
        s=self.play()
        self.assertEqual(self.t.commands.count(wire.ATTEMPT),2)
        self.assertEqual(s['strokeIndex'],4)
        import json
        p,=(self.t.root/'statistics').glob('*.stats.json')
        d=json.loads(p.read_bytes())['payload']
        self.assertFalse(d['captureIssue'])
        self.assertTrue(d['strokes'][1]['postStopZero'])
        self.assertEqual(d['strokes'][1]['raw26844'],1)
        self.assertEqual(len(d['strokes']),4)
    def test_single_read_outlier(self):
        self.play(n=4)
    def test_unacknowledged(self):
        with patch.object(executor.SerialDriver,'post_stop_zero',side_effect=AssertionError('unexpected read')) as obs:
            old=executor.SerialDriver.stop
            def fail(d):
                old(d)
                return dict(command_acknowledged=False)
            with patch.object(executor.SerialDriver,'stop',fail):
                self.play('fault')
            obs.assert_not_called()
    def test_external_stop_last_pair(self):
        def after(t):
            orig=t.rig.on_read
            def read(p,r,k):
                orig(p,r,k)
                if p=='COM4' and r==3:
                    self.poll+=1
                    if self.poll==6:t.runner.stop()
            t.rig.on_read=read
        self.after=after
        self.play('stopped')
        self.assertEqual(self.poll,6)
    def test_final_sync_failure(self):
        def after(t):
            def fail():raise OSError('storage failed')
            t.runner.record.sync_stroke=fail
        self.after=after
        self.play('fault')
    def test_valve_alarm(self):
        self.after=lambda t:t.valve.update({31:2})
        self.play('fault')
    def test_changed_identity(self):
        self.after=lambda t:t.pump.update({29:513})
        self.play('fault')
    def test_missing_stop_echo(self):
        orig=executor.SerialDriver.stop
        def missed(driver):
            orig(driver)
            raise OSError('lost STOP response')
        with patch.object(executor.SerialDriver,'stop',missed):
            self.play('fault')
    def test_prior_level_one_blocks_level_two(self):
        self.t.runner.app_version='0.7.2'
        def set_prior(t):
            t.runner.status['zeroReview']={'state':'verified'}
        self.after=set_prior
        self.play('fault')
