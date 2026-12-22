"""V0.6.9: verify schedules through complete automatic RTU runs, with no hardware."""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from desktop import VERSION
import executor
import test_auto036 as auto
import test_settled067 as recipes

ATTEMPT = ('COM4',4,0)
STOP = ('COM4',8,0)
MOVING = (0,0,1)
REST = (0,0,0)


class FastZero(TestCase):
    def setUp(self):
        self.t = t = auto.LinkedFlow()
        self.addCleanup(t.doCleanups)
        t.setUp()
        self.addCleanup(t.tearDown)
        self.enterContext(patch.object(executor, 'time', SimpleNamespace(
            monotonic=lambda:t.t, sleep=t.advance)))
        t.runner.app_version = VERSION
        t.project['steps'] = [recipes.wash()]
        self.latency = 0.
        self.rounds = []
        self.pauses = []
        self.readings = []
        self.on_pause = lambda t: None
        self.on_query = lambda p,reg,n,r:r
        self.discharging = False
        self.index = 0
        self.dense_seen = 0

    def drive(self, samples, state='completed', x1=True, stops=None):
        t=self.t
        if not x1:
            t.cfg.pop('usbPairing')
            t.valve[29]=8
        def take(p,r,k):
            if self.discharging and t.runner.status.get('motion') != 'dispense':
                self.discharging=False  # independent end-of-step verification
            if self.discharging and (p,r)==('COM4',3):
                self.index+=1
                pos,goal,motion=samples[min(self.index,len(samples))-1]
                t.pump.update({3:pos,4:goal,8:motion})
                self.rounds.append((t.t,pos,goal,motion))
            t.t+=self.latency
        def respond(p,r,f,a):
            if f[1]==6:
                if p=='COM4' and r==4 and not int.from_bytes(f[4:6],'big'):
                    self.discharging=True
                    self.index=0
                else:
                    self.discharging=False
                return a
            if self.discharging:
                self.readings.append((p,r,f[5],self.index,t.t))
                return self.on_query(p,r,self.index,a)
            return a
        def wait(seconds):
            self.pauses.append((self.discharging,self.index,round(seconds,6)))
            if abs(seconds-.015)<1e-7:
                self.dense_seen+=1
                self.on_pause(t)
            t.advance(seconds)
        t.rig.on_read=take
        t.rig.filter=respond
        t.runner.wait=wait
        result=t.execute(state=state,authorize=x1)
        self.assertFalse(result['physicalStopConfirmed'])
        self.assertEqual(t.commands.count(STOP),int(state!='completed') if stops is None else stops)
        if state=='completed':
            self.assertEqual(result['pumpPositionUl'],0)
            self.assertEqual(result['pumpMotion'],0)
        else:
            self.assertEqual(t.commands[-1],STOP)
            self.assertTrue(result['recoveryRequired'])
        return result

    def test_first_moving_zero_only(self):
        self.drive([(2,0,1),(1,0,1),MOVING,MOVING,REST,REST])
        self.assertEqual([round(b[0]-a[0],4) for a,b in zip(self.rounds,self.rounds[1:])],
                         [.060,.060,.015,.015,.060])
        self.assertFalse(any(not active and dt==.015 for active,i,dt in self.pauses))
        self.assertEqual(self.t.commands, [('COM5',2,7),('COM4',7,2),('COM4',4,250),
                                            ('COM5',2,8),('COM4',7,2),ATTEMPT])

    def test_stopped_first_zero_confirms_twice(self):
        r=self.drive([REST,REST])
        self.assertEqual(r['matchingPumpSamples'],2)
        self.assertEqual(self.dense_seen,1)
        self.assertGreaterEqual(self.rounds[1][0]-self.rounds[0][0],.060-1e-9)

    def test_moving_not_credited_on_a_transient_stop(self):
        r=self.drive([MOVING,REST,MOVING,REST,REST])
        self.assertEqual(len(self.rounds),5)
        self.assertEqual(r['matchingPumpSamples'],2)
        self.assertEqual(self.t.commands.count(ATTEMPT),1)

    def test_cap_is_per_return_and_resets_for_second_cycle(self):
        self.t.project['steps'][0]['cycles']=2
        self.drive([MOVING]*8+[REST,REST])
        self.assertEqual(self.dense_seen,8)
        self.assertEqual([i for active,i,p in self.pauses if active and p==.015],[1,2,3,4]*2)
        self.assertEqual(self.t.commands.count(ATTEMPT),2)

    def test_acceleration_expires_before_four_when_slow(self):
        self.latency=.055
        self.drive([MOVING]*6+[REST,REST])
        self.assertGreater(self.dense_seen,0)
        self.assertLess(self.dense_seen,4)
        self.assertEqual(self.t.commands.count(ATTEMPT),1)

    def test_valve_not_deferred_by_shorter_pause(self):
        self.latency=.031
        self.drive([(1,0,1),MOVING,MOVING,REST,REST])
        # Even when the faster poll would just miss the valve timer, retain
        # the check due on the previous schedule.
        for i in (2,3,4):
            self.assertIn(('COM5',1,2,i),[x[:4] for x in self.readings])
        self.assertAlmostEqual(self.rounds[2][0]-self.rounds[1][0],5*.031+.015)
        self.assertGreaterEqual(self.rounds[-1][0]-self.rounds[-2][0],.060)

    def test_moving_raw_fault_stops_without_an_extra_probe(self):
        r=self.drive([MOVING,MOVING,(26844,0,1)],'fault')
        self.assertEqual(len(self.rounds),3)
        self.assertEqual(r['positionAnomaly']['movingAtTargetSamples'],2)
        self.assertEqual(r['positionAnomaly']['raw'],26844)
        self.assertNotIn('zeroReview',r)
        self.assertEqual(self.t.commands[-2:],[ATTEMPT,STOP])
        self.assertEqual(self.dense_seen,2)

    def test_stationary_raw_fault_uses_unmodified_three_pairs(self):
        r=self.drive([MOVING,(26844,0,0),REST,REST,REST])
        self.assertEqual(r['zeroReview']['state'],'verified')
        self.assertEqual(r['zeroReview']['samples'],3)
        self.assertEqual(self.dense_seen,1)
        self.assertEqual(len(self.rounds),5)
        self.assertEqual(self.t.commands.count(ATTEMPT),1)

    def test_cancel_during_short_pause(self):
        self.on_pause=lambda t:t.runner.stop()
        self.drive([MOVING,REST,REST],'stopped')
        self.assertEqual(len(self.rounds),1)
        self.assertEqual(self.t.commands[-2:],[ATTEMPT,STOP])

    def test_valve_drift(self):
        self.latency=.028
        self.on_pause=lambda t:t.valve.update({1:7,2:7})
        result=self.drive([MOVING,REST,REST],'fault')
        self.assertEqual(result['faultDevice'],'valve')

    def test_no_acceleration_on_priming(self):
        self.t.project['steps']=[dict(id='prime', type='prime',sourcePort=7,wastePort=8,
                                      volumeUl=250,strokeUl=250,flowUlMin=120)]
        self.t.acks=dict(primeRouting=True,primeZero=True,primeWaste=True)
        self.drive([MOVING,REST,REST])
        self.assertEqual(self.dense_seen,0)

    def test_no_acceleration_on_non_x1(self):
        self.drive([MOVING,REST,REST],x1=False)
        self.assertEqual(self.dense_seen,0)

    def test_no_rebase_on_unexpected_motion(self):
        self.drive([MOVING,(1,0,0)],'fault')
        self.assertEqual(self.t.commands[-2:],[ATTEMPT,STOP])

    def test_changed_goal_never_rebased(self):
        self.drive([MOVING,(0,1,0)],'fault')
        self.assertEqual(self.t.commands[-2:],[ATTEMPT,STOP])

    def test_invalid_motion_never_enters_fast_schedule(self):
        self.drive([(0,0,2)],'fault')
        self.assertEqual(self.dense_seen,0)

    def test_speed_change_blocks_next_sample(self):
        self.on_pause=lambda t:t.pump.update({7:1})
        self.drive([MOVING,MOVING,REST],'fault')
        self.assertEqual(self.dense_seen,1)

    def test_alarm_during_fast_poll(self):
        self.on_pause=lambda t:t.valve.update({31:3})
        self.latency=.028
        r=self.drive([MOVING,MOVING,REST],'fault')
        self.assertEqual(r['faultDevice'],'valve')

    def test_silent_read_stays_on_single_retry_policy(self):
        lost=[]
        def silence(p,r,i,a):
            if (p,r,i)==('COM4',3,2) and not lost:
                lost.append(i)
                return b''
            return a
        self.on_query=silence
        status=self.drive([MOVING,MOVING,MOVING,REST,REST])
        self.assertEqual(status['pumpReadRetries'],1)
        self.assertEqual(self.dense_seen,1)
        self.assertEqual(self.t.commands.count(ATTEMPT),1)

    def test_corrupt_reply_never_retried(self):
        self.on_query=lambda p,r,i,a: a[:-1]+bytes([a[-1]^1]) if (p,r,i)==('COM4',3,2) else a
        s=self.drive([MOVING,REST],'fault')
        self.assertNotIn('pumpReadRetries',s)
        self.assertEqual(self.t.commands.count(ATTEMPT),1)
        self.assertEqual(len(self.rounds),2)

    def test_busy_still_times_out_under_original_deadline(self):
        self.t.project['steps'][0]['volumeUl']=2
        r=self.drive([MOVING],'fault')
        self.assertEqual(self.dense_seen,4)
        self.assertLessEqual(self.rounds[-1][0]-self.rounds[0][0],9)
        self.assertEqual(r['pumpEndpointCheck']['reason'],'position_timeout')

    def test_no_credit_after_suspended_worker(self):
        self.on_pause=lambda t:t.advance(.510)
        r=self.drive([REST,REST],'fault')
        self.assertEqual(len(self.rounds),1)
        self.assertFalse(r['matchingPumpSamples']>=2)
        self.assertEqual(r['error'],executor.READ_TIMEOUT)

    def test_slow_valve_cannot_refresh_stale_pump(self):
        self.latency=.031
        def delay(p,r,i,a):
            if (p,r,i)==('COM5',1,1):
                self.t.t+=.50
            return a
        self.on_query=delay
        self.drive([REST,REST],'fault')
        self.assertEqual(len(self.rounds),1)

    def test_full_deadline_not_renewed_by_pauses(self):
        self.t.project['steps'][0]['volumeUl']=2
        self.on_pause=lambda t:t.advance(9.01)
        r=self.drive([MOVING,REST,REST],'fault')
        self.assertEqual(len(self.rounds),1)
        self.assertEqual(r['pumpEndpointCheck']['reason'],'position_timeout')

    def test_infusion_and_chip_rinse_share_automatic_return_schedule(self):
        self.t.project['steps']=[recipes.infusion(),recipes.wash(amount=5,chip=True)]
        r=self.drive([MOVING,REST,REST])
        self.assertEqual(self.t.commands.count(ATTEMPT),2)
        self.assertEqual(self.dense_seen,4)
        self.assertEqual((r['formalVolumeUl'],r['displacedVolumeUl'],r['chipRinseVolumeUl']),(100,20,5))
