"""Offline V0.6.6 X1 tests. No physical serial devices or OS time changes."""
from dataclasses import replace
from unittest import TestCase
from unittest.mock import patch
from types import SimpleNamespace

import endpoint066
import executor
import modbus
import test_auto036 as fixture
import test_manual034 as fake


class Endpoint066(TestCase):
    def setUp(self):
        self.t=t=fixture.LinkedFlow()
        self.addCleanup(t.doCleanups)
        t.setUp()
        self.addCleanup(t.tearDown)
        t.runner.app_version='0.6.6'
        t.project["steps"]=[dict(id="p",type="wash",washPort=7,wastePort=8,volumeUl=120,
                                 cycles=1,aspirateFlowUlMin=120,flowUlMin=120)]
        self.enterContext(patch.object(executor,"time",SimpleNamespace(
            monotonic=lambda:t.t,sleep=t.advance)))
        self.stroke=0
        self.trace=[]
        self.mutate=lambda *args:None
        self.effect=lambda p,r,f,a:a
        self.direction="in"
        self.lose=0
        self.dropped=False
        self.samples=[(118,1),(119,0),(120,0),(120,0)]
        self.limit=None

    def run_case(self,expected='completed',*,x1=True):
        t=self.t
        if self.limit is not None:
            t.cfg['volumeToleranceUl']=self.limit
        if not x1:
            t.valve[29]=8
            t.cfg.pop('usbPairing')
        self.n=0
        def ingest(p,r,k):
            if p=='COM4' and r==3 and self.stroke:
                pos,mot=self.samples[min(self.n,len(self.samples)-1)]
                t.pump.update({3:pos,8:mot})
                self.n+=1
        def filter(p,r,f,a):
            if f[1]==6:
                if p=='COM4' and r==4:
                    self.stroke=int(bool(t.pump[4])==(self.direction=="in"))
                    self.n=0
                else:
                    self.stroke=0
            elif self.stroke:
                self.trace.append((p,r,f[5],self.n))
                if p=="COM4" and r==self.lose and self.n==2 and not self.dropped:
                    self.dropped=True
                    return b""
                if p=="COM4":
                    self.mutate(r,f[5])
                return self.effect(p,r,f,a)
            return a
        t.rig.on_read=ingest
        t.rig.filter=filter
        status=t.execute(state=expected,authorize=x1)
        archive=t.runner.archive(status["runId"])
        s=archive["summary"]
        self.assertEqual(s['volumeToleranceUl'],self.limit if self.limit is not None else 2)
        self.assertEqual(s['state'],expected)
        self.assertEqual(s['volumeWarningCount'],status['volumeWarningCount'])
        self.assertFalse(s['physicalStopConfirmed'])
        if expected=="completed":
            self.assertEqual(s["pumpPositionUl"],0)
            self.assertEqual(s["pumpMotion"],0)
            self.assertNotIn(('COM4',8,0),t.commands)
        else:
            self.assertEqual(t.commands.count(('COM4',8,0)),1)
            self.assertTrue(status['recoveryRequired'])
            if self.direction=="in":
                self.assertEqual(t.commands[-2:], [('COM4',4,120),('COM4',8,0)])
        self.events=archive["events"]
        return s

    def verify_delta(self,delta,limit=None):
        self.limit=limit
        self.samples=[(117,1),(120+delta,0),(120,0),(120,0)]
        s=self.run_case()
        w=s["lastVolumeWarning"]
        self.assertEqual((w['positionUl'],w['requestedUl'],w['finalUl'],w['deltaUl'],w['toleranceUl']),
                         (120+delta,120,120,delta,limit or 2))
        self.assertEqual(s["volumeWarningCount"],1)
        self.assertEqual([e["volumeWarnings"] for e in self.events if "volumeWarnings" in e],[[w]])
        self.assertEqual(self.t.commands,[('COM5',2,7),('COM4',7,2),('COM4',4,120),
                                          ('COM5',2,8),('COM4',7,2),('COM4',4,0)])
        for reg in (3,4,7,8):
            self.assertGreaterEqual(sum(p=='COM4' and r==reg and k==1 for p,r,k,n in self.trace),2)

    def test_default_minus_two(self):
        self.verify_delta(-2)

    def test_default_plus_two(self):
        self.verify_delta(+2)

    def test_minus_one(self):
        self.verify_delta(-1)

    def test_positive_one(self):
        self.verify_delta(1)

    def test_minus_three_explicit(self):
        self.verify_delta(-3,3)

    def test_plus_three_explicit(self):
        self.verify_delta(3,3)

    def test_strict_no_tolerated_overread(self):
        self.limit=0
        self.samples=[(119,1),(121,0),(120,0)]
        self.assertNotIn('lastVolumeWarning',self.run_case('fault'))

    def test_plus_three_fails_default(self):
        self.samples=[(119,1),(123,0),(120,0)]
        self.run_case('fault')

    def test_over_usable_capacity(self):
        self.t.cfg["usableCapacityUl"]=120
        self.samples=[(119,1),(121,0),(120,0)]
        self.run_case('fault')

    def test_repeated_overrun(self):
        self.samples=[(119,1),(121,0),(121,0),(120,0)]
        self.run_case('fault')

    def test_motion_returns_during_recheck(self):
        self.samples=[(119,1),(119,0),(120,1),(120,0)]
        self.run_case('fault')

    def test_moving_overshoot_never_relaxed(self):
        self.samples=[(119,1),(121,1),(120,0)]
        self.run_case('fault')

    def test_wrong_target_not_a_permitted_deviation(self):
        def drift(r,k):
            if self.n==1 and r==7:
                self.t.pump[4]=119
        self.mutate=drift
        self.run_case('fault')

    def test_no_previous_near_evidence(self):
        self.samples=[(121,0),(120,0)]
        self.run_case('fault')

    def test_positive_outlier_not_promoted_on_first_match(self):
        self.samples=[(119,1),(121,0),(120,0),(119,0)]
        self.run_case('fault')

    def test_stopped_motionless_persistent_one_short(self):
        self.samples=[(118,1),(119,0)]
        s=self.run_case("fault")
        self.assertEqual(s["pumpEndpointCheck"]["reason"],"stalled_short")
        self.assertEqual(s['volumeWarningCount'],0)
        self.assertNotIn('lastVolumeWarning',s)

    def test_no_volume_permission_on_moving_in_band(self):
        self.samples=[(118,1),(119,1),(120,1),(120,0),(120,0)]
        self.assertEqual(self.run_case()['volumeWarningCount'],0)

    def test_not_for_unpaired(self):
        self.samples=[(118,1),(121,0),(120,0)]
        self.run_case('fault',x1=False)

    def test_no_release_on_operator_stop(self):
        self.mutate=lambda r,k:self.t.runner.stop() if k==1 and r==3 else None
        self.run_case('stopped')

    def test_no_release_on_valve_change(self):
        def change(r,k):
            if k==1:self.t.valve[1]=6
        self.mutate=change
        self.run_case("fault")

    def test_late_position_after_warning_blocked(self):
        def lag(r,k):
            if k==1 and r==3:self.t.t+=.55
        self.mutate=lag
        self.run_case('fault')

    def test_skip_retry_on_partial_frame(self):
        def partial(p,r,f,a):
            return a[:4] if p=='COM4' and r==3 and self.n==2 else a
        self.effect=partial
        self.assertNotIn('pumpReadRetries',self.run_case('fault'))

    def test_position_silence_when_three_away(self):
        self.lose=3
        self.samples=[(117,1),(119,1),(119,1),(120,0)]
        s=self.run_case()
        self.assertEqual(s['positionReadRetries'],1)
        self.assertEqual(s['pumpEndpointCheck']['reason'],'verified_after_retry')
        self.assertEqual(s['pumpEndpointCheck']['register'],3)

    def test_four_away_not_eligible(self):
        self.lose=3
        self.samples=[(116,1),(117,1),(120,0)]
        self.assertNotIn('pumpReadRetries',self.run_case('fault'))

    def test_dispense_one_to_zero_position_loss(self):
        self.direction='out'
        self.lose=3
        self.samples=[(1,1),(0,0),(0,0),(0,0)]
        s=self.run_case()
        self.assertEqual(s['pumpReadRetries'],1)
        self.assertEqual(s['volumeWarningCount'],0)
        self.assertEqual(s['matchingPumpSamples'],2)
        self.assertEqual(self.t.commands.count(('COM4',4,0)),1)

    def test_dispense_second_zero_loss_restarts_confirmation(self):
        # In-window counterpart to the expired transaction in test_live_rates050.
        self.direction='out'
        self.lose=3
        self.samples=[(0,0)]
        s=self.run_case()
        self.assertEqual(s['pumpReadRetries'],1)
        self.assertGreaterEqual(sum(r==3 and k==1 for p,r,k,i in self.trace),2)
        self.assertEqual(s['matchingPumpSamples'],2)

    def test_dispense_must_reach_exact_zero(self):
        self.direction='out'
        self.limit=3
        self.samples=[(1,1),(1,0)]
        s=self.run_case("fault")
        self.assertEqual(s['volumeWarningCount'],0)
        self.assertEqual(s['pumpPositionUl'],1)

    def test_lost_motion_does_not_hide_out_of_range(self):
        self.lose=7
        self.samples=[(119,1),(26844,0),(120,0)]
        self.assertNotIn('pumpReadRetries',self.run_case('fault'))

    def test_lost_motion_does_not_hide_reversal(self):
        self.lose=7
        self.samples=[(119,1),(118,1),(120,0)]
        self.assertNotIn('pumpReadRetries',self.run_case('fault'))

    def test_lost_motion_no_reverse_from_partial_observation(self):
        self.lose=7
        self.samples=[(118,1),(120,1),(119,1),(120,0)]
        self.run_case("fault")

    def test_corrupt_setting_rejected_before_arming(self):
        for wrong in (-1,1,4,True,False,'2',2.0,[],None):
            self.t.cfg['volumeToleranceUl']=wrong
            with self.assertRaises(ValueError):
                self.t.runner.start(self.t.project,self.t.acks,x1_check=self.t.check)
        self.assertFalse(self.t.rig.frames)

    def test_warning_is_recorded_in_each_cycle(self):
        self.t.project['steps'][0]['cycles']=2
        s=self.run_case()
        self.assertEqual(s['volumeWarningCount'],2)
        self.assertEqual([w["strokeIndex"] for e in self.events for w in e.get("volumeWarnings",())],[1,3])

    def test_maintain_displacement_infusion_volume_and_delivery(self):
        self.t.project["steps"]=[dict(id="reagent",type="infuse",sourcePort=2,chipPort=1,wastePort=8,
                transitionUl=20,volumeUl=100,flowUlMin=60,aspirateFlowUlMin=120)]
        s=self.run_case()
        self.assertEqual((s['formalVolumeUl'],s['displacedVolumeUl']),(100,20))
        self.assertEqual([v for p,r,v in self.t.commands if p=='COM4' and r==4],[120,0])

    def test_reverse_stopped_reading_after_movement_still_stops(self):
        self.samples=[(119,1),(118,0),(120,0)]
        self.run_case("fault")

    def test_reading_short_after_first_exact_stopped_is_a_reversal(self):
        self.samples=[(120,0),(119,0),(120,0)]
        self.run_case("fault")

    def test_after_two_short_stops_motion_restarts(self):
        self.samples=[(118,1),(119,0),(119,0),(119,1),(120,0)]
        self.run_case("fault")

    def test_no_stale_final_observation_after_two_short_stops(self):
        self.samples=[(118,1),(119,0),(119,0),(120,0),(120,0)]
        def lag(r,k):
            if self.n==4 and r==8:self.t.t+=.6
        self.mutate=lag
        self.run_case("fault")

    def test_no_stale_second_match_after_position_retry(self):
        self.samples=[(118,1),(119,0),(119,0),(120,0),(120,0)]
        self.lose=3
        def lag(r,k):
            if self.n==5 and r==8:self.t.t+=.6
        self.mutate=lag
        self.run_case("fault")

    def test_both_split_pairs_in_ordinary_response_times(self):
        def wait(p,r,f,a):
            self.t.t+=.034 if r==27 else .030
            return a
        self.effect=wait
        self.verify_delta(2)

    def test_no_tolerance_after_stale_previous_position(self):
        self.samples=[(119,1),(121,0),(120,0)]
        def lag(r,k):
            if self.n==1 and r==7:self.t.t+=.6
        self.mutate=lag
        self.run_case("fault")
