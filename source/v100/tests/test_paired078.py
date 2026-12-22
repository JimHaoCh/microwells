"""Automatic and diagnostic 1.0.0 paths. All serial replies are synthetic."""
from copy import deepcopy
from threading import Event
import json
import unittest
import executor
import modbus
from desktop import ab078, VERSION, guidance077, timeout078
from test_center074 import SevereCenterRig
import test_zero069 as flow
import test_auto036 as fixture
from test_settled067 import wash, infusion

M,R=flow.MOVING,flow.REST

class Paired078(unittest.TestCase):
    def rig(self):
        c=flow.FastZero()
        self.addCleanup(c.doCleanups)
        c.setUp()
        self.addCleanup(c.tearDown)
        self.assertEqual(c.t.runner.app_version, '1.0.0')
        self.t=c.t
        c.latency=.021
        return c

    def test_routine_reads_across_chip_and_waste(self):
        c=self.rig()
        self.t.project['steps']=[infusion(),dict(wash(100,2,True),id="chip"),wash(100,2)]
        s=c.drive([(4,0,1),(3,0,1),(2,0,1),(1,0,1)]+[M]*4+[R,R])
        data=[(reg,n) for p,reg,n,_,_ in c.readings if p=='COM4' and reg in (3,4,7,8)]
        self.assertEqual(data,[(3,2),(7,2)]*50)
        self.assertEqual(self.t.commands.count(flow.ATTEMPT),5)
        self.assertEqual(s['dispenseDiagnostics']['saved'],5)
        hist=json.loads((self.t.root/'observations'/(s['runId']+'.observe.json')).read_bytes())
        tags=[i[1] for w in hist['payload']['windows'] for i in w.get('comparison',())]
        self.assertEqual(set(tags),{'A'})
        self.assertEqual(len(tags),40)

    def test_no_b_after_32_tags(self):
        c=self.rig()
        s=c.drive([M]*38+[R,R])
        self.assertEqual(s['matchingPumpSamples'],2)
        self.assertFalse(any(p=='COM4' and reg in (3,4,7,8) and n==1 for p,reg,n,i,tt in c.readings))
        self.assertNotIn("pumpReadRetries",s)

    def test_one_zero_reply_timeout_per_discharge(self):
        for missed in (3,7):
            with self.subTest(register=missed):
                c=self.rig()
                self.t.project["steps"]=[wash(100,3)]
                c.on_query=lambda p,r,i,a:b'' if (p,r,i)==('COM4',missed,3) else a
                s=c.drive([M,R,R,R,R])
                self.assertEqual(s['pumpReadRetries'],3)
                self.assertEqual(s['positionReadRetries'],3)
                self.assertEqual(s['lastPumpReadRetry']['reason'],'verified_after_retry')
                self.assertEqual(s['matchingPumpSamples'],2)
                self.assertEqual(self.t.commands.count(flow.ATTEMPT),3)
                self.assertEqual(len(c.rounds),15)

    def test_no_retry_for_crc_partial_wrong_id_or_extra(self):
        for kind in ('partial','extra','crc','id'):
            with self.subTest(kind=kind):
                c=self.rig()
                def damage(p,r,i,a):
                    if (p,r,i)!=('COM4',3,3):return a
                    return {'partial':a[:3],'extra':a+b'!',
                        'crc':a[:-1]+bytes([a[-1]^1]),'id':modbus.frame(bytes([129])+a[1:-2])}[kind]
                c.on_query=damage
                s=c.drive([M,M,R,R],"fault")
                self.assertNotIn('pumpReadRetries',s)
                self.assertFalse(timeout078.candidate(s))

    def test_ambiguity_is_never_automatic_release(self):
        c=self.rig()
        c.on_query=lambda p,r,i,a:b'' if p=='COM4' and (r,i) in ((3,3),(4,4)) else a
        s=c.drive([M]*3+[R,R],'fault')
        self.assertIsNone(s['postStopReadback']['reportedStopped'])
        self.assertEqual(s['faultTransaction']['register'],4)
        self.assertTrue(timeout078.candidate(s))
        self.assertTrue(self.t.runner.record.marker.exists())
        self.assertEqual(s['pumpReadRetries'],1)
        self.assertEqual(self.t.commands[-2:],[flow.ATTEMPT,flow.STOP])

    def test_no_retry_outside_approach(self):
        c=self.rig()
        c.on_query=lambda p,r,i,a:b'' if (p,r,i)==('COM4',3,2) else a
        s=c.drive([(4,0,1),M,R],"fault")
        self.assertNotIn('pumpReadRetries',s)
        self.assertFalse(timeout078.candidate(s))

    def test_recheck_budget_cannot_be_extended_by_slow_valve(self):
        c=self.rig()
        def inject(p,r,i,a):
            if (p,r,i)==('COM4',3,3):return b''
            if (p,r,i)==('COM5',1,4):self.t.t+=.48
            return a
        c.on_query=inject
        s=c.drive([M,M,R,R,R],"fault")
        self.assertEqual(s['pumpReadRetries'],1)
        self.assertEqual(s['pumpEndpointCheck']['reason'],'recheck_failed')
        self.assertNotEqual(s['pumpVerification'],'verified')

    def test_cancel_during_fallback(self):
        c=self.rig()
        def cancel(p,r,i,a):
            if (p,r,i)==('COM4',3,3):return b''
            if (p,r,i)==('COM4',4,4):self.t.runner.stop()
            return a
        c.on_query=cancel
        s=c.drive([M,M,R,R],"stopped")
        self.assertEqual(self.t.commands.count(flow.ATTEMPT),1)
        self.assertFalse(timeout078.candidate(s))


class CompareAtRest(unittest.TestCase):
    def setUp(self):
        t=self.t=fixture.LinkedFlow()
        self.addCleanup(t.doCleanups)
        t.setUp()
        self.addCleanup(t.tearDown)
        t.pump[7]=1
        self.cancel=Event()
        self.original=deepcopy(t.runner.snapshot())

    def compare(self):
        return ab078.compare(self.t.runner,self.t.cfg,"isolated",self.cancel)

    def tearDown(self):
        self.assertEqual(self.t.commands,[])
        self.assertTrue(all(f[1]==3 for _,f in self.t.rig.frames))
        self.assertFalse(self.t.runner.record.marker.exists())

    def test_idle_only_no_control_or_lock_effect(self):
        d=self.compare()
        self.assertTrue(d['matched'])
        self.assertEqual([i['method'] for i in d['readings']],list('ABA'))
        self.assertEqual([(f[3],f[5]) for p,f in self.t.rig.frames if p=='COM4' and f[3]<9],
                         [(3,2),(7,2),(3,1),(4,1),(7,1),(8,1),(3,2),(7,2)])
        self.assertEqual(self.t.runner.snapshot(),self.original)

    def test_active_refused(self):
        self.t.runner.status['state']='running'
        with self.assertRaises(executor.ExecutionError):self.compare()
        self.t.runner.status['state']='idle'
        self.assertFalse(self.t.rig.frames)

    def test_pending_refused(self):
        (self.t.root/executor.PUMP_PENDING).touch()
        with self.assertRaises(executor.ExecutionError):self.compare()
        self.assertFalse(self.t.rig.frames)

    def test_alarms_abort(self):
        self.t.pump[31]=1
        with self.assertRaises(executor.ExecutionError):self.compare()

    def test_motion_refused_before_singles(self):
        self.t.pump[8]=1
        d=self.compare()
        self.assertFalse(d['matched'])
        self.assertEqual(len(d['readings']),1)

    def test_single_timeout_never_retries(self):
        self.t.rig.filter=lambda p,r,q,a: b'' if (p,r)==('COM4',4) else a
        with self.assertRaises(modbus.NoResponse):self.compare()
        self.assertEqual(sum(f[3]==4 for p,f in self.t.rig.frames),1)

    def test_cancel_after_first_pair(self):
        def stop(p,r,k):
            if (p,r)==('COM4',3):self.cancel.set()
        self.t.rig.on_read=stop
        with self.assertRaises(InterruptedError):self.compare()
        self.assertEqual(self.t.rig.frames[-1][1][3],3)


class AlreadyP8(SevereCenterRig,unittest.TestCase):
    """P8 wash, 100 uL at 120 uL/min, two moving 0/0s, persistent outlier."""
    def panel(self,version,spontaneous=False):
        t=self.t
        t.project['steps']=[wash(100)]
        t.runner.app_version=version
        s=self.h.incident(n=2,persistent=True,restart=True)
        self.key=s["runId"]
        self.original=t.runner.record.read(self.key)["summary"]
        self.assertEqual(self.original['positionAnomaly']['movingAtTargetSamples'],2)
        self.assertEqual(self.original['postStopReview']['last']['raw'],26844)
        self.assertEqual(self.original['postStopReview']['last']['motion'],0)
        self.assertEqual(self.original['interruptedPort'],8)
        self.assertFalse(timeout078.candidate(s))
        self.before=len(t.rig.frames)
        if spontaneous:t.pump.update({3:0,4:0,8:0})
        a=self.app=self.h.gate()
        self.assertTrue(guidance077.eligible(a,a.status))
        v=self.v=a.page
        v.inspect()
        c=v.panel.center074
        if spontaneous and version in ('0.8.0','0.8.1','0.8.2','0.8.3','0.8.4','0.8.5','1.0.0'):
            self.assertEqual(c.state,'released')
            self.assertIsNone(c.submit_button)
            self.check_lock(released=True)
        else:
            self.assertEqual(c.action,'unlock' if spontaneous else 'home')
            self.check_lock()
        return c

    def test_zero_no_optical_command(self):
        self.panel(VERSION,True)
        self.app.callback()
        self.check_lock(released=True)
        frames=self.t.rig.frames[self.before:]
        self.assertEqual(len(frames),66)
        self.assertTrue(all(tx[1]==3 for _,tx in frames))
        entry,=self.t.runner.record.read(self.key)['recoveryEvents']
        self.assertEqual((entry['verification'],entry['valvePort'],entry['samples']),
                         ('startup-readonly-6',8,6))
        self.assertIs(entry['operatorConfirmed'],False)
        self.h.ask.assert_not_called()

    def test_older_p8_without_terminal_seal_still_needs_a_click(self):
        c=self.panel('0.7.14',True)
        c.submit_button.invoke()
        self.app.callback()
        self.check_lock(released=True)
        self.h.ask.assert_not_called()

    def test_original_single_report_still_requires_confirmation(self):
        c=self.panel('0.7.7')
        self.assertIsNone(self.original['positionAnomaly']['targetRaw'])
        self.h.ask.return_value=False
        c.submit_button.invoke()
        self.h.ask.assert_called_once()
        self.check_lock()

    def test_confirmed_zero_after_one_return_no_motion_observed(self):
        c=self.panel(VERSION)
        self.optical_switch()
        self.h.ask.return_value=True
        c.submit_button.invoke()
        self.check_lock(home=True)
        self.assertEqual(c.action,'resolve')
        c.submit_button.invoke()
        self.app.callback()
        self.check_lock(home=True,released=True)
        self.h.ask.assert_called_once()

    def test_bad_position_after_ack_no_repeat_no_release(self):
        c=self.panel(VERSION)
        old=self.t.rig.reply
        def ack(p,q):
            if p=='COM4' and q==modbus.write_request(128,4,65535):
                self.t.rig.frames.append((p,q))
                return q
            return old(p,q)
        self.t.rig.reply=ack
        self.h.ask.return_value=True
        c.submit_button.invoke()
        self.check_lock(home=True)
        self.assertNotIn(c.action,('unlock','resolve'))
        self.assertTrue(self.t.runner.record.marker.exists())

class ReadOnlyPanel(SevereCenterRig,unittest.TestCase):
    def test_compare_only_on_click_transient_binding(self):
        t=self.t
        del t.cfg['usbPairing']
        t.pump[7]=2
        a=self.h.gate()
        a.page060('main','setup')
        before=deepcopy(a.project)
        self.assertFalse(t.rig.frames)
        self.h.click('停穩後唯讀比較 A/B')
        self.assertIn('三輪讀值一致',self.h.w.labels())
        self.assertEqual(a.project,before)
        self.assertTrue(t.rig.frames)
        self.assertTrue(all(f[1]==3 for _,f in t.rig.frames))
        self.assertEqual(t.commands,[])
        self.assertIsNone(a.test_cancel)
        self.assertFalse(a.busy())
        self.assertFalse(self.h.w.errors)
