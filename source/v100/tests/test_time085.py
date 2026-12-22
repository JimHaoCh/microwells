"""Communication deadlines on the real worker with in-memory Modbus ports.

Model each seven-request round with 205.8 ms of transport time (the observed
16 P1 probe groups ranged from 201.111 to 210.602 ms). Faults, waits, healthy
replies and recovery after the faults are synthetic. No real port is opened.
"""
import unittest
from unittest.mock import patch

import comm083
import modbus
from test_comm083 import Scenario, STOP, DISPENSE

GROUP = [(port,modbus.read_request(128,reg,n)) for port,reg,n in (
    ('COM5',27,5),('COM5',29,1),('COM5',1,2),
    ('COM4',27,5),('COM4',29,1),('COM4',3,2),('COM4',7,2))]


def scenario(test, *, branch='noecho', drops=(), lag=0., next_ms=205.8,
             deadline=None, after_six=0., conflict=None, onset_ms=205.8, timed_us=None):
    """Schedule delays and simulated read failures. All production checks run."""
    c=Scenario(test,branch)
    t=c.t
    c.read_at=[]
    c.observed=[]
    c.since=None
    c.committed=None
    stop=comm083._stop
    recover=comm083.recover
    proof=comm083._proof
    on_event=t.runner.event
    def time_stop(d,failure,speed,stopped,info):
        stop(d,failure,speed,stopped,info)
        c.since=stopped['reviewStart']
    def with_deadline(w,d,step,failure,speed,end,stopped,**kw):
        # Only ever shorten the active stroke deadline.
        if deadline is not None:
            end=min(end,t.t+deadline)
        return recover(w,d,step,failure,speed,end,stopped,**kw)
    def observe(*args,**kwargs):
        c.watching=True
        t.advance(lag)
        try:
            return proof(*args,**kwargs)
        finally:
            c.watching=False
    def read(port,reg,tx,reply):
        out=c.respond(port,reg,tx,reply)
        if not getattr(c,'watching',False):
            return out
        c.observed.append((port,tx))
        if timed_us is None:
            t.t+=(onset_ms if not c.read_at else next_ms)/7000-.019
        else:
            t.t+=timed_us[len(c.observed)-1]/1000000-.019
        if conflict and t.t-c.since>5:
            if conflict=='cancel':
                t.runner.stop()
            if conflict=='alarm' and port=='COM5' and reg==27:
                return modbus.frame(out[:-4]+b'\0\1')
            if conflict=='motion' and port=='COM4' and reg==7:
                return modbus.frame(out[:-3]+b'\1')
            if conflict=='wrong' and port=='COM5' and reg==1:
                return modbus.frame(bytes.fromhex('80 03 04 00 08 00 08'))
            if conflict=='late_stop':
                return modbus.write_request(128,8,0)
        if (port,tx)==GROUP[-1]:
            c.read_at.append(t.t-c.since)
            if len(c.read_at) in drops:
                return b''
        return out
    def event(*args,**kw):
        if kw.get('kind')=='automatic_comm_review':
            t.advance(after_six)
            c.committed=t.t-c.since
        return on_event(*args,**kw)
    t.rig.filter=read
    with patch.object(comm083,'_stop',time_stop), patch.object(comm083,'_proof',observe), \
         patch.object(comm083,'recover',with_deadline), patch.object(t.runner,'event',event):
        c.run()
    return c


class Time085(unittest.TestCase):
    def success(self,c):
        s=c.status
        self.assertEqual(s['state'],'completed',(s.get('error'),s.get('lastCommFailure',{}).get('detail')))
        self.assertFalse(c.t.runner.record.marker.exists())
        self.assertEqual(c.t.commands.count(STOP),int(c.branch!='prevented'))
        self.assertEqual(c.t.commands.count(DISPENSE),2)
        self.assertNotIn(('COM4',4,65535),c.t.commands)
        self.assertEqual(s['chipRinseVolumeUl'],60)
        proof=s['lastCommReview']
        self.assertFalse(proof['volumeConfirmed'])
        self.assertEqual(len(proof['rounds']),6)
        self.assertEqual(c.observed[-42:],6*GROUP)
        self.assertAlmostEqual(proof['firstRoundMs'],1000*c.read_at[-6],delta=.0011)
        self.assertAlmostEqual(proof['reviewElapsedMs'],1000*c.read_at[-1],delta=.0011)
        self.assertLess(proof['firstRoundMs'],5000)
        self.assertLess(proof['reviewElapsedMs'],max(5000,proof['firstRoundMs']+1500))
        self.assertLess(c.committed,6.5)
        return proof

    def blocked(self,c):
        s=c.status
        self.assertNotEqual(s['state'],'completed')
        self.assertTrue(c.t.runner.record.marker.exists())
        self.assertEqual(c.t.commands.count(STOP),int(c.branch!='prevented'))
        self.assertEqual(c.t.commands.count(DISPENSE),1)
        self.assertNotIn(('COM5',2,7),c.t.commands)
        self.assertNotIn(('COM4',4,65535),c.t.commands)
        self.assertNotIn('autoCommResumeCount',s)

    def test_four_second_sixth_round_gap(self):
        for branch in ('ack','prevented','noecho'):
            with self.subTest(branch=branch):
                c=scenario(self,branch=branch,drops=(5,10,16))
                proof=self.success(c)
                self.assertEqual(len(c.read_at),22)
                self.assertTrue(4<c.read_at[15]<5<c.read_at[-1])
                self.assertEqual([x['discarded'] for x in proof['reviewResets']],[4,4,5])
                if branch=='noecho':
                    self.assertAlmostEqual(c.read_at[15],4.1928)
                    self.assertAlmostEqual(c.read_at[16],4.4586)
                    self.assertAlmostEqual(c.read_at[-1],5.7876)

    def test_best_case_needs_no_added_wait(self):
        c=scenario(self)
        proof=self.success(c)
        self.assertEqual(proof['reviewResetCount'],0)
        self.assertEqual(len(c.observed),42)
        self.assertAlmostEqual(c.committed,1.5348)

    def test_original_deadline_only_gates_admission(self):
        for branch in ('ack','prevented','noecho'):
            with self.subTest(branch=branch):
                self.success(scenario(self,branch=branch,deadline=.040,drops=(5,10,16)))
        for deadline in (0,-.001):
            with self.subTest(deadline=deadline):
                c=scenario(self,deadline=deadline)
                self.blocked(c)
                self.assertEqual(c.observed,[])

    def test_first_round_must_be_wholly_in_window(self):
        # Lengthen the final query to allow time for the RTU minimum budget.
        c=scenario(self,lag=4.719,onset_ms=280.)
        self.success(c)
        self.assertAlmostEqual(c.read_at[0],4.999)
        for lag in (4.721,4.75,5.,5.01):
            with self.subTest(lag=lag):
                c=scenario(self,lag=lag,onset_ms=280.)
                self.blocked(c)
                self.assertIsNone(c.committed)

    def test_grace_duration_and_no_truncation_of_early_success(self):
        self.success(scenario(self,lag=4.1,next_ms=239.8))
        self.blocked(scenario(self,lag=4.1,next_ms=240.2))
        # A 1.501 s tail that fits in the original 5 s must still work.
        self.success(scenario(self,next_ms=240.2))

    def test_new_gap_must_not_renew_five_second_limit(self):
        # First good group arrived before five seconds. Round six (or two)
        # then fails after that deadline. No new blocks can be started.
        for lag,trip in ((4.1,6),(4.7,2)):
            with self.subTest(lag=lag):
                c=scenario(self,lag=lag,drops=(trip,))
                self.blocked(c)
                self.assertGreater(c.read_at[-1],5.)
                self.assertEqual(len(c.observed),7*trip)
                self.assertEqual(c.status['lastCommFailure']['rounds'],[])
                self.assertNotIn('firstRoundMs',c.status['lastCommFailure'])

    def test_late_conflicts_always_block(self):
        for fault in ('cancel','alarm','motion','wrong','late_stop'):
            with self.subTest(fault=fault):
                c=scenario(self,lag=4.1,conflict=fault)
                self.blocked(c)
                self.assertIsNone(c.committed)

    def test_commit_has_total_and_freshness_limits(self):
        # The six rounds complete in time. Flush time may use the remaining
        # budget, but cannot make old samples fresh or exceed 6.5 s.
        self.success(scenario(self,lag=4.1,next_ms=239.8,after_six=.050))
        self.blocked(scenario(self,lag=4.1,after_six=.510))
        c=scenario(self,lag=4.719,onset_ms=280.,after_six=.200)
        self.blocked(c)
        self.assertGreater(c.committed,6.5)
