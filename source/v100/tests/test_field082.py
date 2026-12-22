"""Two anonymous operator archives. No devices. Do not invent a field reply.
The incident contains NO final motion reply. Valid new replies, silences and
residuals below are separate simulated branches, not claims about the pump.
"""
import json
from pathlib import Path
from hashlib import sha256
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
import executor
import modbus
import test_field080 as original
import test_auto036 as wire
from desktop import VERSION, guidance077, timeout078

def case(version):
    buf=Path(__file__).with_name('fixtures').joinpath('field082.json').read_bytes().replace(b'\r\n',b'\n')
    if sha256(buf).hexdigest()!='016ad25936d26d13c9ca8c54b9a40194fcd951509acdbf7d9d886001bb4551f8':
        raise ValueError('Changed field data')
    return json.loads(buf)[version]

class Archive082(TestCase):
    def test_p1_outlier_full_tail_then_supervised_p8(self):
        c=original.TailReplay()
        self.addCleanup(c.doCleanups)
        d=case('0.8.0')
        p,s,sm=c.replay(120,recorded=d)
        self.assertEqual(sm['scheduleOutcome'],'ended_unverified')
        self.assertTrue(guidance077.candidate(s))
        self.assertFalse(timeout078.inspectable(s))
        c.manual_service(restart=False)
        saved=c.rig.runner.archive(s['runId'])
        self.assertEqual([e['kind'] for e in saved['recoveryEvents']],d['recovery'])

    def test_original_silent_tail_cannot_prove_rest(self):
        d=case('0.8.1')
        rows=list(original.expand(d))
        self.assertEqual(len(rows),128)
        for i,(a,b,p,tx,rx) in enumerate(rows):
            self.assertEqual(modbus.crc16(tx),0)
            self.assertEqual(tx[1],3)
            if i in (120,126,127):
                with self.assertRaises(modbus.ModbusError):
                    modbus.decode_response(tx,rx)
            else:
                modbus.decode_response(tx,rx)
        for i in (106,111,116,125):
            self.assertEqual(rows[i][3],modbus.read_request(128,3,2))
            self.assertEqual(modbus.decode_response(*rows[i][3:]),[0,0])
            self.assertEqual(rows[i+1][3],modbus.read_request(128,7,2))
            if i!=125:
                self.assertEqual(modbus.decode_response(*rows[i+1][3:]),[2,1])
        self.assertEqual(rows[126][4],b'')
        self.assertEqual(rows[127][4],bytes.fromhex('00 CA FB'))
        self.assertEqual(rows[127][1]-rows[126][0],27734)
        self.assertLess(d['outcome']['remainingMs'],1000*modbus.minimum_read_seconds(9600,2))
        self.assertEqual(d['recovery'],['recovery_verified'])

    def replay_rinse(self, branch):
        """Feed the three moving zeroes through attempted identity recheck.

        The 207 ms silent interval includes 200 ms of allocated wait. Apply
        observed host overhead to the new timeout, or deliberately exhaust it.
        Last motion and every subsequent reply are simulated from scratch.
        """
        d=case('0.8.1')
        rows=list(original.expand(d))[105:127]
        self.assertEqual(rows[0][3],modbus.read_request(128,27,5))
        t=wire.LinkedFlow()
        self.addCleanup(t.doCleanups)
        t.setUp()
        self.addCleanup(t.tearDown)
        t.runner.app_version=VERSION
        t.project['steps']=d['steps']
        self.enterContext(patch.object(executor,'time',SimpleNamespace(monotonic=lambda:t.t,sleep=t.advance)))
        active=False
        epoch=None
        seen=[]
        issues=[]
        budgets=[]
        orig=executor.SerialDriver._check_read
        def capture(driver,bus,reg):
            orig(driver,bus,reg)
            if active and epoch is not None:
                budgets.append((len(seen),bus.port,reg,bus.timeout))
        self.enterContext(patch.object(executor.SerialDriver,'_check_read',capture))

        def respond(port,reg,tx,a):
            nonlocal active,epoch
            if tx[1]==6:
                if branch=='reject_stop' and port=='COM4' and reg==8:
                    active=False
                    return modbus.frame(bytes.fromhex("80 86 02"))
                active=(port=='COM4' and reg==4 and tx[4:6]==bytes(2) and
                        t.runner.status.get('phase')=='chip_rinse')
                return a
            if not active:
                t.t+=.030
                return a
            i=len(seen)
            if epoch is None:
                if port!='COM4':
                    t.t+=.030
                    return a
                epoch=t.t-rows[0][0]/1e6
            if branch=='overrun' and i==21 and port=='COM4' and tx==modbus.read_request(128,27,3):
                # The too-short motion request must be absent. The independent
                # STOP identity check still has to run and pass in full.
                active=False
                return a
            if i>=len(rows):
                t.t+=.029
                return a
            start,end,wanted_p,request,reply=rows[i]
            if (port,tx)!=(wanted_p,request):
                issues.append((i,port,tx.hex(),wanted_p,request.hex()))
                raise AssertionError(issues[-1])
            seen.append((port,tx))
            if i==15:  # #3754, the missing five-word identity
                timeout=budgets[-1][-1]
                if branch!='overrun':
                    epoch+=timeout-d['outcome']['probeMs']/1000
            if i==21:  # #3760 did not produce a usable reply in the field
                t.t+=.027734
                if branch in ('tail','reject_stop'):
                    return bytes.fromhex('00 CA FB')
                if branch=='silent':
                    return b''
                if branch=='moving':
                    return modbus.frame(bytes.fromhex('80 03 04 00 02 00 01'))
                return a
            t.t=epoch+end/1e6
            return reply
        t.rig.filter=respond
        t.runner.start(t.project,t.acks,x1_check=t.check)
        t.runner.thread.join(5)
        s=t.runner.snapshot()
        self.assertEqual(issues,[])
        self.assertFalse(t.runner.thread.is_alive())
        self.assertEqual(t.commands.count(('COM4',4,0)),2)
        self.assertEqual(t.commands.count(('COM4',4,60)),1)
        self.assertNotIn(('COM4',4,65535),t.commands)
        self.assertEqual([v for p,r,v in t.commands if p=='COM5'],[2,1,7,1])
        self.assertEqual(s['pumpReadRetries'],1)
        self.assertEqual([i for i,_,_,_ in budgets if i==15],[15])
        self.assertEqual(s['lastPumpReadRetry']['transaction']['register'],27)
        self.assertLess(s['lastPumpReadRetry']['missedExchange']['timeoutMs'],200)
        if branch in ('fresh','moving'):
            self.assertEqual(len(seen),22)
            self.assertEqual(s['state'],'completed',s.get('error'))
            self.assertEqual(s['matchingPumpSamples'],2)
            self.assertEqual(s['chipRinseVolumeUl'],60)
            self.assertNotIn(('COM4',8,0),t.commands)
            self.assertEqual(s['lastPumpReadRetry']['reason'],'verified_after_retry')
            self.assertFalse(t.runner.record.marker.exists())
            self.assertGreater(next(x[-1] for x in budgets if x[0]==21),.034)
            self.assertGreaterEqual(len([x for x in budgets if x[0]>=22 and x[1:3]==('COM4',7)]),
                                    2 if branch=='moving' else 1)
        else:
            self.assertEqual(s['state'],'fault')
            if branch=='reject_stop':
                self.assertIs(s['stopAcknowledged'],False)
                self.assertIs(s['stopWritePrevented'],False)
                self.assertFalse(guidance077.candidate(s))
                self.assertIn('Modbus exception',s['stopError'])
            else:
                self.assertTrue(s['stopAcknowledged'])
            self.assertEqual(t.commands.count(('COM4',8,0)),1)
            self.assertTrue(t.runner.record.marker.exists())
            self.assertEqual(s['lastPumpReadRetry']['reason'],'recheck_failed')
            self.assertEqual(s['faultTransaction']['errorClass'],dict(
                overrun='ReadBudgetError',tail='ProtocolError',reject_stop='ProtocolError',silent='NoResponse')[branch])
            if branch=='overrun':
                self.assertLess(len(seen),22)
                self.assertTrue(any(x.get('errorClass')=='ReadBudgetError' and x['txBytes']==0
                                    and 'sendOffsetMs' not in x and 'guardOffsetMs' in x
                                    for x in s['transactionTrace']))
        return s,budgets

    def test_rinse_fresh_stop_state_needs_another_match(self):
        self.replay_rinse('fresh')

    def test_rinse_still_moving_requires_two_new_matches(self):
        self.replay_rinse('moving')

    def test_rinse_unexpected_host_overrun_prevents_short_read(self):
        self.replay_rinse('overrun')

    def test_rinse_three_bytes_not_accepted(self):
        self.replay_rinse('tail')

    def test_rinse_second_silence_does_not_repeat(self):
        self.replay_rinse('silent')

    def test_rinse_stop_rejected_is_not_a_prevented_write(self):
        self.replay_rinse('reject_stop')
