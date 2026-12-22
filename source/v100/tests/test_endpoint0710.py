"""P8-only reference recovery: real controller with a virtual serial backend."""
from unittest import TestCase
from unittest.mock import patch
from desktop import VERSION, quick070, guidance077, severe074, rc_recover, recovery051
import executor
import modbus
import service_guard
import test_home079 as fixtures
import test_settled067 as plan
from test_manual034 import NoDelayEvent


class Endpoint710(TestCase):
    def rig(self, prior=1, stopped=False, delay=0):
        f=fixtures.Optical079()
        self.addCleanup(f.doCleanups)
        f.setUp()
        t=f.t
        original=t.rig.on_read
        def read(port, reg, n):
            original(port,reg,n)
            if port=='COM4' and reg==3 and f.case.active and f.case.script[f.case.number-1]:
                if f.case.after_hit is None:
                    pos=prior[f.case.number-1] if isinstance(prior,list) else prior
                    t.pump[3]=pos
                    t.pump[8]=int(not stopped)
                elif not f.case.after_hit:
                    t.t+=delay
        t.rig.on_read=read
        return f

    def test_wash_then_conditioning_each_has_its_own_receipt(self):
        f=self.rig([0,2,1,2,0])
        s=f.run_case([2,1,1,2,0],[plan.wash(100,3),plan.infusion(condition=50,cycles=1)])
        self.assertEqual(s['autoP8HomeCount'],4)
        self.assertEqual(f.seen,[1,2,3,4])
        self.assertEqual(f.case.stops,f.seen)
        self.assertEqual(s['formalVolumeUl'],100)
        homes=[e for e in f.events if e.get('kind')=='automatic_p8_home']
        self.assertEqual([e['p8Endpoint']['positionUl'] for e in homes],[0,2,1,2])
        for i,e in enumerate(homes,1):
            self.assertEqual(e['p8Endpoint']['strokeIndex'],2*i)
            self.assertEqual(e['p8Endpoint']['targetUl'],0)
            self.assertFalse(e['volumeConfirmed'])
            for k in ('after','finalReview'):
                self.assertEqual(e[k]['state'],'verified')
                self.assertEqual(len(e[k]['readings']),3)

    def test_stopped_shortfall_does_not_replace_fresh_stop_confirmation(self):
        f=self.rig(2,True)
        s=f.run_case()
        self.assertEqual(f.case.stops,[1])
        self.assertEqual(f.seen,[1])
        self.assertEqual(s['level2Review']['postStopReadback']['samples'],2)
        self.assertEqual(s['level2Review']['anomaly']['p8Endpoint']['motion'],0)

    def test_no_progress_at_two_is_not_an_endpoint(self):
        f=self.rig(2)
        f.run_case(steps=[plan.wash(2)],terminal="fault")
        self.assertFalse(f.seen)
        self.assertEqual(f.t.commands[-1],("COM4",8,0))

    def test_no_progress_at_one_not_authorized_by_previous_success(self):
        f=self.rig([0,1])
        s=f.run_case([2,2],[plan.wash(1,2)],terminal="fault")
        self.assertEqual(f.seen,[1])
        self.assertEqual(s['autoP8HomeCount'],1)
        self.assertEqual(f.case.stops,[1,2])

    def test_3_is_not_within_home_window_even_with_draw_tolerance(self):
        f=self.rig(3)
        s=f.run_case(terminal='fault')
        self.assertFalse(f.seen)
        self.assertTrue(s['recoveryRequired'])

    def test_no_expired_pair_authority_on_stopped_branch(self):
        f=self.rig(2,True,.501)
        s=f.run_case(terminal='fault')
        self.assertFalse(f.seen)
        self.assertTrue(s['recoveryRequired'])

    def test_no_authority_after_late_speed_reply(self):
        f=self.rig(1,True)
        prev=f.t.rig.reply
        def delay(port,raw):
            reply=prev(port,raw)
            if f.case.active and f.case.after_hit==0 and port=='COM4' and raw==modbus.read_request(128,7,2):
                f.t.t+=.501
            return reply
        f.t.rig.reply=delay
        f.run_case(terminal='fault')
        self.assertFalse(f.seen)

    def test_late_self_clear_prior_one_and_two(self):
        for prior in (1,2):
            with self.subTest(prior=prior):
                f=self.rig(prior)
                def clear(i):
                    if i==4:
                        f.t.pump[3]=0
                f.pre=clear
                s=f.run_case()
                self.assertFalse(f.seen)
                self.assertEqual(f.case.stops,[1])
                detail=s['level2Review']
                self.assertEqual([e['raw'] for e in detail['p8ReadOnlyChecks']],[26844,26844,0])
                self.assertEqual(detail['finalReview']['samples'],3)
                self.assertFalse(any(e.get('kind')=='automatic_p8_home' for e in f.events))

    def test_earlier_read_fault_cannot_grant_optical_return(self):
        f=self.rig(2)
        orig=f.t.rig.reply
        omitted=[]
        def lose(port,frame):
            reply=orig(port,frame)
            if port=='COM4' and f.case.active and frame==modbus.read_request(128,3,2) and f.case.count==3 and not omitted:
                omitted.append(1)
                return b''
            return reply
        f.t.rig.reply=lose
        f.run_case(terminal='fault')
        self.assertEqual(omitted,[1])
        self.assertFalse(f.seen)

    def test_persistent_bad_pairs_anywhere_keep_the_service_lock(self):
        for failure in range(1,8):
            with self.subTest(postHomeRead=failure):
                f=self.rig(1)
                calls=[]
                def relapse():
                    calls.append(True)
                    if len(calls)==failure:
                        f.t.pump[3]=26844
                f.after=relapse
                s=f.run_case(terminal="fault")
                self.assertGreater(len(calls),failure)
                self.assertLessEqual(len(calls),failure+64)
                self.assertTrue(s["autoP8HomeUnconfirmed"] and service_guard.pending(f.t.root))
                self.assertEqual(f.seen,[1])
                self.assertFalse(s.get('autoP8HomeCount') or s.get('zeroReviewCounts'))
                self.assertFalse(any(e.get('kind') in ('automatic_p8_home','automatic_zero_review') for e in f.events))
                self.assertFalse(guidance077.candidate(s))
                self.assertEqual(quick070.level(s),quick070.HOLD)
                self.assertEqual(f.t.commands[-1],('COM4',4,65535))
                writes=list(f.t.commands)
                restarted=executor.Runner(storage=f.t.root,app_version=VERSION)
                args=(f.t.cfg,'isolated',f.t.root,restarted,NoDelayEvent(),'en')
                self.assertEqual(severe074.inspect(*args,project=f.t.project).action,'hold')
                self.assertFalse(guidance077.candidate(restarted.snapshot()))
                self.assertEqual(writes,list(f.t.commands))
                f.t.pump[3]=0
                reading=rc_recover.inspect(*args)
                self.assertEqual(recovery051.options(f.t.cfg,'isolated',f.t.root,reading),('resolve',))

    def test_lost_last_valve_echo_in_second_group_stays_locked(self):
        f=self.rig(2)
        samples=[]
        f.after=lambda:samples.append(1)
        before=f.t.rig.reply
        def drop(port,frame):
            reply=before(port,frame)
            if port=='COM5' and len(samples)==7 and frame==modbus.read_request(128,1,2):
                return b''
            return reply
        f.t.rig.reply=drop
        s=f.run_case(terminal='fault')
        self.assertEqual(f.seen,[1])
        self.assertFalse(s.get('autoP8HomeCount') or guidance077.candidate(s))
        self.assertTrue(service_guard.pending(f.t.root))

    def test_failed_joint_receipt_holds_original_intent(self):
        f=self.rig(2)
        old=f.t.runner.record.sync_stroke
        def fail():
            if any(e.get('kind')=='automatic_zero_review' for e in f.t.runner.status['events']):
                raise OSError('storage error')
            old()
        with patch.object(f.t.runner.record,'sync_stroke',side_effect=fail):
            s=f.run_case(terminal='fault')
        self.assertTrue(service_guard.pending(f.t.root))
        self.assertFalse(s.get('autoP8HomeCount') or guidance077.candidate(s))
        self.assertEqual(f.seen,[1])
        self.assertTrue(s['autoP8HomeUnconfirmed'])
