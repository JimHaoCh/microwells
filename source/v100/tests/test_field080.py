"""Production runner with two de-identified V0.7.14 serial tails.

Only the 128 transactions at the end of each automatic run were recorded
on the wire. Earlier strokes use a memory-only device, reconstructed from
the logged recipe, the P8 review and the count of moving zeros. The later
manual recovery is deliberately outside the automatic run.
"""
import json
import unittest
import time
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from desktop import VERSION, severe074
from test_manual034 import NoDelayEvent
import service_guard
import executor
import modbus
import outcome080
from run_record import encoded, file_sha256
import test_auto036 as wire


def load_case(capacity):
    data = Path(__file__).with_name('fixtures').joinpath('field080.json').read_bytes()
    # Ignore only line-ending differences introduced by Windows checkout.
    data = data.replace(b'\r\n', b'\n')
    if sha256(data).hexdigest() != '0a76c13a86e9c71d852bbe53295c10b32ed2191ec25548136fb2319f9fbae9dd':
        raise ValueError('Recorded tail fixture changed')
    return json.loads(data)[str(capacity)]


def expand(case):
    for start, end, i in case['tailUs']:
        tag, tx, rx = case['frameTable'][i]
        yield start, end, {'P':'COM4','V':'COM5'}[tag], bytes.fromhex(tx), bytes.fromhex(rx)


class TailReplay(unittest.TestCase):
    def test_two_original_traces(self):
        for volume in (25, 120):
            with self.subTest(volume=volume):
                rows = list(expand(load_case(volume)))
                self.assertEqual(len(rows), 128)
                last = 0
                samples, stops = [], []
                for i, (start, end, port, tx, rx) in enumerate(rows):
                    self.assertLessEqual(last, start)
                    self.assertGreater(end, start)
                    last = end
                    self.assertEqual((modbus.crc16(tx),modbus.crc16(rx)), (0,0))
                    response = modbus.decode_response(tx,rx)
                    if tx[1] == 6:
                        self.assertEqual((port,tx), ('COM4', modbus.write_request(128,8,0)))
                        stops.append(i)
                    elif port == 'COM4' and tx[3] == 3:
                        # Pair only adjacent FC03s from the same pump.
                        _, _, p, request, reply = rows[i+1]
                        self.assertEqual((p,request),('COM4', modbus.read_request(128,7,2)))
                        samples.append(tuple(response + modbus.decode_response(request,reply)))
                    elif port == 'COM5' and tx[3] == 1:
                        self.assertEqual(response, [1,1])
                    elif tx[3:6] == b'\x1b\x00\x05':
                        self.assertEqual(response[-1], 0)
                if volume == 25:
                    self.assertEqual(stops, [])
                    self.assertEqual(samples[-8:],[(0,0,1,1)]*5+[(0,0,1,0)]*3)
                else:
                    self.assertEqual(stops,[8])
                    self.assertEqual(samples,[(0,0,1,1),(26844,0,1,1)]+[(26844,0,1,0)]*17)
                    self.assertEqual(rows[8][0]-rows[5][1],74326)

    def replay(self, volume, *, extra_step=False, single=False, seal_failure=False, prior_l2=False, recorded=None):
        c = load_case(volume) if recorded is None else recorded
        zeros = c.get('outcome',{}).get('movingZeroes',5)
        rows = list(expand(c))
        t = wire.LinkedFlow()
        self.addCleanup(t.doCleanups)
        t.setUp()
        self.addCleanup(t.tearDown)
        t.runner.shutdown()
        t.root = t.root / 'MicrowellFlow'
        t.runner = executor.Runner(storage=t.root, clock=lambda:t.t, app_version=VERSION)
        t.runner.wait = t.advance
        self.addCleanup(t.runner.shutdown)
        self.rig = t
        self.enterContext(patch.object(executor, 'time', SimpleNamespace(
            monotonic=lambda:t.t, sleep=t.advance)))
        if seal_failure:
            self.enterContext(patch.object(t.runner.record, 'seal_progress',
                                            side_effect=OSError('simulated flush failure')))
        t.acks['autoP8Home'] = not single
        t.project['steps'] = c['steps'][-1:] if single else c['steps']
        final_stroke = 2 if single else 6
        if extra_step:
            t.project['steps'].append(dict(id='later', type='wait', durationSec=10, label='Later'))
        ok = volume == 25
        epoch, cursor, errors = None, 0, []
        stroke = count = 0

        def reading(port, reg, width):
            nonlocal count
            if epoch is not None or (port,reg) != ('COM4',3):
                return
            if t.runner.status.get('motion') != 'dispense':
                return
            count += 1
            # V0.7.14 P8 briefly returned 26844 while stopped. Three fresh
            # pairs followed at zero, without STOP, HOME or a second dose.
            if stroke == 4 and not ok and recorded is None:
                if prior_l2:
                    # Counterfactual: an independent level 2 success on P8.
                    t.pump.update({3:26844 if count==6 else 0,4:0,8:int(count<=6)})
                else:
                    t.pump.update({3:26844 if count==2 else 0,4:0,8:int(count==1)})
            elif stroke == final_stroke:
                # Small case tail opens with a speed/motion reply at the
                # approach. Large tail begins at the fifth moving zero;
                # its four preceding zeros are from the logged counter.
                t.pump.update({3:(6 if count==1 else 5) if ok else int(count==1),4:0,8:1})

        def respond(port, reg, tx, generated):
            nonlocal count, stroke, epoch, cursor
            if epoch is None:
                if tx[1]==6 and (port,reg)==('COM4',4):
                    stroke += 1
                    count = 0
                if stroke==final_stroke and (port,reg,count)==('COM4',7 if ok else 3,2 if ok else zeros+1):
                    epoch = t.t + .005  # synthetic identity to first retained request
                else:
                    t.t += .032
                    return generated
            # A replay mismatch must fail even if the production runner
            # catches and archives the transport exception.
            if cursor >= len(rows):
                errors.append(('extra request',cursor,port,tx.hex()))
                raise AssertionError(errors[0])
            start, end, expected_port, expected_tx, rx = rows[cursor]
            if (port,tx) != (expected_port,expected_tx):
                errors.append(('request mismatch',cursor,port,tx.hex(),expected_port,expected_tx.hex()))
                raise AssertionError(errors[0])
            cursor += 1
            due = epoch + end/1e6
            if t.t > epoch + start/1e6 + 1e-6:
                errors.append(('late request',cursor,t.t-epoch-start/1e6))
                raise AssertionError(errors[0])
            t.t = due
            return rx

        if recorded is not None:
            # Include the final host scheduling interval as captured. Waiting
            # exactly 80 ms here would create a fictitious seventeenth poll.
            def recorded_wait(seconds):
                if cursor == len(rows) and abs(seconds - .080) < 1e-6:
                    seconds = max(seconds,recorded['outcome']['lastGapUs']/1e6)
                t.advance(seconds)
            t.runner.wait = recorded_wait
        t.rig.on_read = reading
        t.rig.filter = respond
        t.runner.start(t.project,t.acks,x1_check=t.check)
        t.runner.thread.join(5)
        status = t.runner.snapshot()
        self.assertEqual(errors,[])
        self.assertEqual(cursor,len(rows),status.get('error'))
        self.assertEqual(status['state'],'completed' if ok else 'fault',status.get('error'))
        self.assertEqual(status['strokeIndex'],final_stroke)
        self.assertIs(status['recoveryRequired'],not ok)
        self.assertIs(status['physicalStopConfirmed'],False)
        self.assertEqual(status['formalVolumeUl'],10 if ok else (99 if single else 199))
        self.assertEqual(status['displacedVolumeUl'],20 if single else 40)
        self.assertEqual(status.get('lastCompletedStepId'),'step3' if ok else (None if single else 'step2'))
        # Assert the complete command stream, not just the last 128 frames.
        expected = []
        for port, speed, target in ((2,2,volume),(1,1,0),(7,2,volume-20),(8,2,0),(3,2,volume),(1,1,0)):
            expected.extend([('COM5',2,port),('COM4',7,speed),('COM4',4,target)])
        if prior_l2:
            expected.insert(12,('COM4',8,0))
        if single:
            expected = expected[-6:]
        if not ok:
            expected.append(('COM4',8,0))
        self.assertEqual(t.commands,expected)
        archive = t.runner.archive(status['runId'])
        summary = archive['summary']
        captured = [(f['port'], bytes.fromhex(f['txHex']), bytes.fromhex(f['rxHex'])) for f in summary['wireTrace']]
        self.assertEqual(captured, [(p,tx,rx) for _,_,p,tx,rx in rows])
        self.assertEqual(archive['archiveState'],'complete' if ok else 'incomplete')
        self.assertEqual(summary['state'],status['state'])
        self.assertEqual(summary,archive['events'][-1]['summary'])
        self.assertEqual(t.runner.record.marker.exists(),not ok)
        self.assertEqual([e['strokeIndex'] for e in archive['events'] if e.get('kind')=='stroke_verified'],
                         list(range(1,final_stroke+int(ok))))
        if not ok:
            self.assertIs(summary['stopAcknowledged'],True)
            self.assertEqual(summary['positionAnomaly']['movingAtTargetSamples'],zeros)
            self.assertEqual(summary['postStopReview']['last'],dict(raw=26844,targetRaw=0,speed=1,motion=0))
            self.assertEqual(summary['p1Monitoring']['observations'],16)
            if recorded is not None:
                self.assertNotIn('zeroReviewCounts',summary)
                self.assertFalse(any(e.get('kind')=='automatic_zero_review' for e in archive['events']))
            elif not single:
                self.assertEqual(summary['zeroReviewCounts'],dict(level1=int(not prior_l2),level2=int(prior_l2)))
                earlier_summary = summary['level2Review']['anomaly'] if prior_l2 else summary['zeroReview']
                self.assertEqual(earlier_summary['strokeIndex'],4)
                earlier, = [e for e in archive['events'] if e.get('kind')=='automatic_zero_review']
                self.assertEqual((earlier['portId'],earlier['level'],earlier['volumeConfirmed']), (8,2 if prior_l2 else 1,False))
            rid = status['runId']
            folder = t.runner.record.runs
            self.assertFalse((folder/(rid+'.manifest.json')).exists())
            seal = folder/(rid+'.progress.json')
            if not seal_failure:
                packet = json.loads(seal.read_bytes())
                self.assertEqual(packet['sha256'],sha256(encoded(packet['progress'])).hexdigest())
                self.assertEqual(packet['progress']['eventsSHA256'],file_sha256(folder/(rid+'.jsonl')))
                self.assertEqual(packet['progress']['snapshotSHA256'],file_sha256(folder/(rid+'.snapshot.json')))
                self.assertEqual(packet['progress']['eventCount'],len(archive['events']))
            else:
                self.assertFalse(seal.exists())
            before = list(t.rig.frames)
            cold = executor.Runner(storage=t.root,clock=lambda:t.t,app_version=VERSION)
            self.cold = cold
            self.addCleanup(cold.shutdown)
            self.assertTrue(cold.snapshot()['recoveryRequired'])
            self.assertFalse(outcome080.saved(cold.snapshot()))
            self.assertEqual(cold.archive(rid)['summary'], summary)
            with self.assertRaises(executor.ExecutionError):
                cold.start(t.project,t.acks,x1_check=t.check)
            self.assertEqual(before,t.rig.frames)
        return t.project,status,summary

    def test_25ul_all_six_receipts_no_stop_no_home(self):
        p,s,sm = self.replay(25)
        self.assertEqual(outcome080.classify(p,s),'completed')
        self.assertEqual(outcome080.classify(p,sm),'completed')
        self.assertFalse(outcome080.saved(s))
        self.assertFalse(s.get('stopAttempted'))

    def test_120ul_save_once_keep_hardware_lock_no_extra_write(self):
        p,s,sm = self.replay(120)
        for recorded in (sm,s):
            self.assertEqual(outcome080.classify(p,recorded),'ended_unverified')
            self.assertEqual(recorded['scheduleOutcome'],'ended_unverified')
            self.assertEqual(recorded['pumpMotion'],1)  # pre-STOP sample
            self.assertEqual(recorded['postStopReadback']['pumpMotion'],0)
            self.assertEqual(recorded['postStopReview']['last']['raw'],26844)
        self.assertTrue(outcome080.saved(s))
        self.assertFalse(outcome080.saved(sm))

    def test_same_tail_with_only_one_p1_step(self):
        p,s,sm = self.replay(120,single=True)
        self.assertEqual(outcome080.classify(p,sm),'ended_unverified')
        self.assertTrue(outcome080.saved(s))

    def test_same_tail_before_hold_is_not_final(self):
        p,s,sm = self.replay(120,extra_step=True)
        self.assertIsNone(outcome080.classify(p,sm))
        self.assertNotIn('scheduleOutcome',s)
        self.assertFalse(outcome080.saved(s))

    def test_seal_error_cannot_claim_saved(self):
        _,s,_ = self.replay(120,seal_failure=True)
        self.assertTrue(s['storageError'])
        self.assertIsNone(s.get('scheduleSaved'))
        self.assertFalse(outcome080.saved(s))

    def test_no_end_card_from_old_zero_wrong_valve_or_failed_stop(self):
        p,_,sm = self.replay(120)
        for field, key, value in [
            ('postStopReadback','pumpMotion',1),
            ('postStopReadback','samples',1),
            ('postStopReview','port',8),
            ('postStopReview.last','motion',1),
            ('positionAnomaly','strokeIndex',4),
            ('positionAnomaly.p1Endpoint','strokeIndex',4),
            ('positionAnomaly.p1Endpoint','sampleAt',sm['zeroReview']['time']),
            ('p1Monitoring','observations',0),
            ('','stopAcknowledged',False),
            ('','faultDevice','valve'),
            ('','state','stopped'),
        ]:
            with self.subTest(field=field,key=key,value=value):
                changed = deepcopy(sm)
                target = changed
                for item in field.split('.') if field else ():
                    target = target[item]
                target[key] = value
                self.assertIsNone(outcome080.classify(p,changed))

    def manual_service(self, *, restart):
        # No application service actions occurred inside the recorded tail.
        # Model the subsequent on-site consent, route switch and optical
        # return with separate simulated registers and fresh samples.
        t = self.rig
        from desktop import finish080
        runner = self.cold if restart else t.runner
        for_check = runner.snapshot()
        self.assertEqual(finish080.sealed(runner.record,for_check),not restart)
        rid = for_check['runId']
        original = runner.archive(rid)
        baseline = list(t.rig.writes)
        self.enterContext(patch.object(modbus,'time',SimpleNamespace(
            monotonic=time.monotonic, sleep=lambda _:None)))
        t.rig.on_read = None
        t.rig.filter = lambda p,r,q,a:a
        t.pump.update({3:26844,4:0,7:1,8:0})
        self.assertEqual((t.valve[1],t.valve[2]),(1,1))
        valve = ('COM5',modbus.write_request(128,2,8))
        home = ('COM4',modbus.write_request(128,4,0xFFFF))
        normal = t.rig.reply
        def reply(port, request):
            if (port,request) != home:
                return normal(port,request)
            t.rig.frames.append((port,request))
            self.assertTrue(runner.record.marker.exists() and service_guard.pending(t.root))
            self.assertEqual((t.valve[1],t.valve[2]),(8,8))
            t.pump.update({3:0,4:0,8:0})
            return request
        t.rig.reply = reply
        args = (t.cfg,'isolated',t.root,runner,NoDelayEvent(),'en')
        now = severe074.inspect(*args,project=t.project)
        self.assertTrue(now.p8)
        self.assertEqual(t.rig.writes,baseline)
        user = dict(project=t.project,confirmed=True,physical_stop=True)
        ready = dict(pressure_clear=True,primed=True,waste_clear=True)
        severe074.act(*args,now,action='p8',**user,**ready)
        at_waste = severe074.inspect(*args,project=t.project)
        self.assertEqual((at_waste.action,at_waste.port,at_waste.routed),('home',8,True))
        self.assertEqual(t.rig.writes,baseline+[valve])
        receipt = severe074.act(*args,at_waste,action='home',waste_isolated=True,
                                understood=True,prepare_home=True,**user,**ready)
        self.assertEqual((receipt.action,receipt.position,receipt.target),('resolve',0,0))
        self.assertTrue(receipt.home_receipt)
        self.assertTrue(runner.snapshot()['recoveryRequired'])
        self.assertEqual(t.rig.writes,baseline+[valve,home])
        # The confirmed receipt skips a separate inspection. The human
        # reference check and live read-only release guards still apply.
        severe074.act(*args,receipt,action='resolve',zero_verified=True,waste_isolated=True,**user)
        self.assertFalse(runner.snapshot()['recoveryRequired'])
        self.assertFalse(finish080.sealed(runner.record,for_check))
        self.assertFalse(service_guard.pending(t.root) or runner.record.marker.exists())
        self.assertEqual(t.rig.writes,baseline+[valve,home])
        archived = runner.archive(rid)
        self.assertEqual(archived['archiveState'],'incomplete')
        self.assertEqual(archived['summary'],original['summary'])
        self.assertEqual(archived['events'],original['events'])
        self.assertEqual([e['kind'] for e in archived['recoveryEvents']],
                         ['p8_selection_intent','p8_selection_verified','service_intent',
                          'service_readback','service_operator_review','recovery_verified'])

    def test_l1_then_p1_manual_recovery_does_not_convert_the_run_to_success(self):
        self.replay(120)
        self.manual_service(restart=False)

    def test_prior_l2_does_not_block_final_label_or_service(self):
        for restart in (False,True):
            with self.subTest(restart=restart):
                p,s,sm = self.replay(120,prior_l2=True)
                self.manual_service(restart=restart)
                self.assertTrue(outcome080.saved(s))
                self.assertEqual(outcome080.classify(p,sm),'ended_unverified')
                for bad_idx in (6,8,None):
                    changed = deepcopy(sm)
                    changed['level2Review']['anomaly']['strokeIndex'] = bad_idx
                    self.assertIsNone(outcome080.classify(p,changed))
                changed = deepcopy(sm)
                changed['level2Review']['finalReview']['state'] = 'mismatch'
                self.assertIsNone(outcome080.classify(p,changed))
