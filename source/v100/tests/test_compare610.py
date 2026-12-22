"""Historical V0.7.7 comparison replay. Production paired polls are in test_paired078."""
import json
from unittest import TestCase
from unittest.mock import patch
import executor
import modbus
import telemetry063
import wire063
from desktop import VERSION
import test_settled067 as steps
import test_zero069 as sim

M, R = sim.MOVING, sim.REST
PATH = [(3,0,1),(2,0,1),(1,0,1), M, R, R]
A, B = [(3,2),(7,2)], [(3,1),(4,1),(7,1),(8,1)]

class Compare610(TestCase):
    def rig(self):
        case = sim.FastZero()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.addCleanup(case.tearDown)
        self.c=case
        self.t=case.t
        self.t.runner.app_version='0.7.7'
        case.latency=.023
        self.enterContext(patch.object(wire063,'perf_counter_ns',lambda: round(case.t.t*1e9)))
        return case

    def capture(self, status):
        p=self.t.root/'observations'/(status['runId']+'.observe.json')
        obj=json.loads(p.read_bytes())['payload']
        self.assertEqual(obj['version'],'0.7.7')
        self.assertFalse(obj['captureIssue'])
        self.assertEqual(obj['terminal'],status['wireTrace'])
        return obj['windows']

    def check_tags(self,w):
        tags=w['comparison']
        self.assertLessEqual(len(tags),32)
        self.assertGreater(len(tags),0)
        self.assertEqual([m for _,m in tags],['AB'[i%2] for i in range(len(tags))])
        frames={r['seq']:r for r in w['head']+w['tail']}
        for n,m in tags:
            self.assertGreater(n,w['writes'][1])
            if n not in frames:
                self.assertGreater(w['transactions'],240)
                continue
            for i,(reg,k) in enumerate(A if m=='A' else B):
                f=frames[n+i]
                self.assertEqual(f['port'],'COM4')
                q=bytes.fromhex(f['txHex'])
                self.assertEqual(q,modbus.read_request(128,reg,k))
                modbus.decode_response(q,bytes.fromhex(f['rxHex']))
        self.assertEqual(len(w['writes']),2)

    def test_single_and_block_alternate_only_after_fresh_near_read(self):
        c=self.rig()
        status=c.drive([(7,0,1),(5,0,1),(4,0,1)]+PATH)
        draw,w=self.capture(status)
        self.assertNotIn('comparison',draw)
        self.check_tags(w)
        self.assertEqual([m for n,m in w['comparison']],list('ABABA'))
        self.assertEqual([i for p,r,k,i,t in c.readings if (p,r,k)==('COM4',3,1)],[6,8])
        self.assertEqual(self.t.commands.count(sim.ATTEMPT),1)
        self.assertEqual(status['matchingPumpSamples'],2)

    def test_reset_between_p1_rinse_and_waste(self):
        c=self.rig()
        self.t.project['steps']=[steps.infusion(),steps.wash(chip=True,amount=10),
                                  dict(steps.wash(amount=10),id='bypass')]
        win=self.capture(c.drive(PATH))
        self.assertEqual([w['valve'] for w in win if w['goal']==0],[1,1,8])
        for w in win:
            if w['goal']==0:
                self.check_tags(w)
            else:
                self.assertNotIn('comparison',w)
        self.assertEqual(self.t.commands.count(sim.ATTEMPT),3)

    def test_no_single_after_final_confirmation_just_for_comparison(self):
        c=self.rig()
        r=c.drive([R,R])
        self.assertEqual(len(c.rounds),2)
        self.assertEqual([m for n,m in self.capture(r)[1]['comparison']],['A'])

    def test_no_marked_read_in_priming(self):
        c=self.rig()
        self.t.project['steps']=[dict(id='prime',type='prime',sourcePort=7,wastePort=8,
                                      volumeUl=250,strokeUl=250,flowUlMin=120)]
        self.t.acks=dict(primeRouting=True,primeZero=True,primeWaste=True)
        w=self.capture(c.drive(PATH))
        self.assertTrue(all('comparison' not in x for x in w))
        self.assertFalse(any(k==1 and r in (3,4,7,8) and p=='COM4' for p,r,k,i,t in c.readings))

    def test_no_single_mode_on_non_x1(self):
        c=self.rig()
        self.assertTrue(all('comparison' not in w for w in self.capture(c.drive(PATH,x1=False))))

    def test_ab_limit_and_original_deadline(self):
        c=self.rig()
        self.t.project['steps']=[steps.wash(amount=4)]
        s=c.drive([M],'fault')
        w=self.capture(s)[1]
        self.assertEqual(len(w['comparison']),32)
        self.assertEqual(len([x for x in c.readings if x[:3]==('COM4',3,1)]),16)
        # The hard deadline falls inside the last RTU exchange in this profile.
        self.assertEqual(s['error'],executor.READ_TIMEOUT)
        self.assertTrue(9.6 < c.rounds[-1][0]-c.rounds[0][0] <= 10.)
        self.assertEqual(self.t.commands[-2:],[sim.ATTEMPT,sim.STOP])

    def test_single_26844_stops_without_requesting_other_words(self):
        c=self.rig()
        s=c.drive([M,M,(26844,0,1)],'fault')
        w=self.capture(s)[1]
        n,m=w['comparison'][-1]
        self.assertEqual(m,'B')
        self.assertEqual(w['writes'][-1],n+2) # original identity check only
        d=s['positionAnomaly']
        self.assertEqual((d['raw'],d['targetRaw'],d['motion']),(26844,None,None))
        self.assertEqual(d['movingAtTargetSamples'],2)
        self.assertNotIn('zeroReview',s)
        # The test UART deliberately retains 26844 across STOP. A later
        # stopped bit is not a valid new zero. The replay covers recovery.
        self.assertEqual(s['postStopReview']['state'],'mismatch')
        self.assertEqual(s['postStopReview']['samples'],0)
        self.assertEqual(s['postStopReview']['last']['raw'],26844)
        self.assertEqual(self.t.commands[-2:],[sim.ATTEMPT,sim.STOP])
        restored={}
        telemetry063.restore(self.t.runner.archive(s['runId'])['summary'],restored)
        self.assertIsNone(restored['positionAnomaly']['targetRaw'])
        self.assertIsNone(restored['positionAnomaly']['motion'])
        self.assertEqual(restored['positionAnomaly']['raw'],26844)

    def test_abnormal_a_without_confirmation_before_stop(self):
        c=self.rig()
        s=c.drive([M,M,M,(26844,0,1)],'fault')
        w=self.capture(s)[1]
        n,m=w['comparison'][-1]
        self.assertEqual(m,'A')
        self.assertEqual(n+3,w['writes'][-1])
        self.assertEqual(s['positionAnomaly']['motion'],1)
        self.assertNotIn('zeroReview',s)

    def test_only_original_block_exception_can_enter_three_read_review(self):
        c=self.rig()
        s=c.drive([M,M,M,(26844,0,0),R,R,R])
        self.assertEqual(s['zeroReview']['samples'],3)
        self.assertEqual(len(self.capture(s)[1]['comparison']),3)

    def test_single_changed_target(self):
        c=self.rig()
        s=c.drive([M,M,(0,1,1)],'fault')
        self.assertNotIn('pumpReadRetries',s)
        self.assertEqual(self.t.commands[-2:],[sim.ATTEMPT,sim.STOP])

    def test_single_invalid_target(self):
        c=self.rig()
        s=c.drive([M,M,(0,65535,1)],'fault')
        self.assertEqual(s['positionAnomaly']['targetRaw'],65535)
        self.assertIsNone(s['positionAnomaly']['motion'])

    def test_no_reversal_accepted_on_single(self):
        c=self.rig()
        c.drive([M,M,(1,0,1)],'fault')

    def test_invalid_single_motion(self):
        c=self.rig()
        c.drive([M,M,(0,0,2)],'fault')

    def test_single_invalid_speed(self):
        c=self.rig()
        c.on_query=lambda p,r,i,a: modbus.frame(a[:3]+bytes([0,1])) if (p,r,i)==('COM4',7,3) else a
        c.drive([M,M,R],'fault')

    def test_stale_b_cannot_combine_with_later_a_after_short_pauses(self):
        c=self.rig()
        c.latency=0
        before=self.t.advance
        def suspend(dt):
            if c.index==5 and c.discharging and dt==.060:
                dt+=.510
            before(dt)
        self.t.advance=suspend
        c.drive([M]*4+[R,R],'fault')
        self.assertEqual(len(c.rounds),5)

    def test_last_valve_read_after_b_cannot_refresh_expired_position(self):
        c=self.rig()
        def delay(p,r,i,a):
            if (p,r,i)==('COM5',1,3):
                self.t.t+=.520
            return a
        c.on_query=delay
        c.drive([M,R,R],'fault')

    def test_delayed_data_during_last_valve_read_after_b(self):
        c=self.rig()
        def delayed(p,r,i,a):
            if (p,r,i)==('COM5',1,3):
                for w in self.t.rig.wires:
                    if not w.closed and w.port=='COM4':
                        w.buffer.extend(b'x')
            return a
        c.on_query=delayed
        c.drive([M,R,R],'fault')

    def test_single_failure_matrix(self):
        for reg in (3,4,7,8):
            for mode in ('crc','empty','partial','stale','extra','block'):
                with self.subTest(reg=reg,mode=mode):
                    c=self.rig()
                    def damage(p,r,i,a):
                        if (p,r,i)!=('COM4',reg,3):return a
                        if mode=='empty':return b''
                        if mode=='partial':return a[:4]
                        if mode=='crc':return a[:-1]+bytes([a[-1]^1])
                        if mode=='extra':return a+b'X'
                        if mode=='block':return modbus.frame(bytes([128,3,4,0,0,0,0]))
                        self.t.t+=.55
                        return a
                    c.on_query=damage
                    s=c.drive([M,M,M,R,R],'fault')
                    self.assertNotIn('positionAnomaly',s)
                    self.assertNotIn('pumpReadRetries',s)
                    self.assertEqual(self.t.commands[-2:],[sim.ATTEMPT,sim.STOP])
                    self.assertEqual(len(c.rounds),3)
                    self.assertNotEqual(s.get('postStopReadback',{}).get('reportedStopped'),True)

    def test_cancel_between_single_words(self):
        c=self.rig()
        def stop(p,r,i,a):
            if (p,r,i)==('COM4',4,3):self.t.runner.stop()
            return a
        c.on_query=stop
        s=c.drive([M,M,R,R],'stopped')
        self.assertEqual(self.t.commands.count(sim.STOP),1)
        self.assertNotIn('zeroReview',s)
        self.assertFalse(any(x[:4]==('COM4',7,1,3) for x in c.readings))

    def test_silent_a_recheck_singles_are_never_b(self):
        c=self.rig()
        seen=[]
        def skip(p,r,i,a):
            if (p,r,i)==('COM4',3,2) and not seen:
                seen.append(i)
                return b''
            return a
        c.on_query=skip
        s=c.drive([M,M,M,R,R])
        self.assertEqual(s['pumpReadRetries'],1)
        w=self.capture(s)[1]
        self.assertEqual([m for n,m in w['comparison']],['A'])
        self.assertTrue(any(x[:3]==('COM4',3,1) for x in c.readings))
        self.assertEqual(self.t.commands.count(sim.ATTEMPT),1)
