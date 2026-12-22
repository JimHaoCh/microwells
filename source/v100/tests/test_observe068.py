"""V0.6.8 passive capture. Real controller + codec over in-memory ports only."""
import hashlib
import json
from unittest import TestCase
from unittest.mock import patch

import executor
import modbus
import observe068
import wire063
from desktop import VERSION
import test_auto036 as auto
import test_motion061 as motion
import test_settled067 as settled
import test_zero064 as zero


def packet(data):
    return data.hex(" ").upper()


STOP = packet(modbus.write_request(128, 8, 0))


class Capture(TestCase):
    def rig(self, kind=auto.LinkedFlow):
        case = kind()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.addCleanup(case.tearDown)
        self.t = case if kind is auto.LinkedFlow else case.t
        self.t.runner.app_version = VERSION
        self.root = self.t.root / 'observations'
        return case

    def check(self, *, issue=False):
        t = self.t
        status = t.runner.snapshot()
        path = self.root / (status['runId'] + '.observe.json')
        obj = json.loads(path.read_bytes())
        self.assertEqual(obj['format'], 'microwell-observation')
        self.assertEqual(obj['schema'], 1)
        d = obj['payload']
        canonical = json.dumps(d, ensure_ascii=False, sort_keys=True,
                               allow_nan=False, separators=(',', ':')).encode()
        self.assertEqual(obj['sha256'], hashlib.sha256(canonical).hexdigest())
        self.assertEqual(d['version'], t.runner.app_version)
        self.assertEqual(d['runId'], status['runId'])
        self.assertEqual(d['state'], status['state'])
        self.assertIs(d['captureIssue'], issue)
        self.assertEqual(d['terminal'], status['wireTrace'])
        self.assertEqual(d['terminal'], t.runner.archive(d['runId'])['summary']['wireTrace'])
        self.assertEqual(len(d['windows']), min(d['strokes'], observe068.LIMIT))
        for w in d['windows']:
            rows = w['head'] + w['tail']
            if issue:
                continue
            count = w['transactions']
            self.assertEqual(len(rows), min(count, observe068.HEAD + observe068.TAIL))
            self.assertEqual(rows[0]['us'], 0)
            self.assertEqual(rows[-1]['seq'] - rows[0]['seq'] + 1, count)
            self.assertEqual([r['us'] for r in rows], sorted(r['us'] for r in rows))
            for chunk in (w['head'], w['tail']):
                if chunk:
                    self.assertEqual([r['seq'] for r in chunk],
                                     list(range(chunk[0]['seq'], chunk[-1]['seq']+1)))
            sent = t.rig.frames[rows[0]['seq']-1:rows[-1]['seq']]
            self.assertEqual(w['writes'], [i for i, (_, frame) in enumerate(sent, rows[0]['seq'])
                                           if frame[1] != 3])
            for row in rows:
                port, frame = t.rig.frames[row['seq']-1]
                self.assertEqual((row['port'], row['txHex']), (port, packet(frame)))
                if row['result'] == 'ok':
                    modbus.decode_response(frame, bytes.fromhex(row['rxHex']))
        return d

    def test_identical_bus_with_and_without_observer(self):
        a = self.rig()
        a.execute()
        d = self.check()
        self.assertEqual([(w['start'], w['goal'], w['accepted'], w['rate'], w['valve'])
                          for w in d['windows']], [(0,5,5,120,2),(5,0,0,60,1)])
        b = self.rig()
        with patch.object(observe068, 'Observer', side_effect=OSError()):
            b.execute()
        self.assertEqual(a.rig.frames, b.rig.frames)
        self.assertFalse(self.root.exists())
        self.assertEqual(a.t, b.t)

    def test_no_operator_project_chip_or_usb_serial(self):
        t = self.rig()
        t.project['name'] = 'PrivateProject'
        t.project['experiment'].update(operator='PrivateOperator', notes='PrivateNote',
                                       chipId='PrivateChip', id='PrivateId')
        t.execute()
        d = self.check()
        self.assertNotIn('Private', json.dumps(d))
        self.assertNotIn('mock-COM', json.dumps(d))
        self.assertEqual(set(d['links']), {'pump','valve'})
        for values in d['links'].values():
            self.assertEqual(set(values), {'port','address','baudrate'})

    def test_release_before_switch_preserves_both_targets(self):
        c = self.rig(settled.Dose)
        c.waiting = True
        c.latency = .026
        with patch.object(wire063, 'perf_counter_ns', lambda: round(c.t.t * 1e9)):
            c.execute([settled.wash()], [-1])
        a, b = self.check()['windows']
        self.assertEqual((a['goal'], a['accepted'], b['start'], b['goal']), (250,249,249,0))
        self.assertEqual(len(a['writes']), 2)
        self.assertEqual(c.targets, [250,0])
        rows = a['head'] + a['tail']
        pending = next(i for i,r in enumerate(rows) if r['rxHex'].startswith('80 03 04 00 F9 00 FA '))
        self.assertTrue(any(r['rxHex'].startswith('80 03 04 00 F9 00 F9 ') for r in rows[pending+1:]))
        self.assertGreater(rows[-1]['us'], rows[pending]['us'])
        self.assertFalse(any(r['txHex'] == STOP for r in rows))

    def test_held_target_stops_without_changing_target_or_valve(self):
        c = self.rig(settled.Dose)
        c.clear = False
        c.execute([settled.wash()], [-1], 'fault')
        w, = self.check()['windows']
        self.assertIsNone(w['accepted'])
        self.assertEqual(w['goal'], 250)
        self.assertEqual(len(w['writes']), 3)
        stop, = [r for r in w['tail'] if r['txHex'] == STOP]
        self.assertEqual(stop['seq'], w['writes'][-1])
        self.assertEqual(c.targets, [250])
        self.assertEqual([v for p,r,v in self.t.commands if p=='COM5'], [7])

    def test_moving_26844_keeps_previous_zeros_separate_from_post_stop(self):
        c = self.rig(zero.ZeroProof)
        t = self.t
        t.project['steps'] = [dict(settled.wash(), aspirateFlowUlMin=60)]
        c.prev = [(1,0,2,1),(0,0,2,1),(0,0,2,1)]
        self.t.runner.app_version="0.7.1"  # legacy interrupted capture
        c.bad = (26844,0,2,1)
        c.stop_sample = (0,0,2,0)
        s = c.run_stroke(writes=False)
        self.assertEqual(t.commands, [('COM5',2,7),('COM4',7,1),('COM4',4,250),
                                      ('COM5',2,8),('COM4',7,2),('COM4',4,0),zero.STOP])
        self.assertEqual(s['positionAnomaly']['movingAtTargetSamples'],2)
        self.assertEqual(s['postStopReview']['samples'],3)
        self.assertNotIn('zeroReview', s)
        a,b = self.check()['windows']
        self.assertEqual(a['accepted'],250)
        self.assertIsNone(b['accepted'])
        rows = b['head'] + b['tail']
        bad, = [i for i,r in enumerate(rows) if r['rxHex']=='80 03 04 68 DC 00 00 B6 A1']
        stop, = [i for i,r in enumerate(rows) if r['txHex']==STOP]
        self.assertLess(bad+1, stop)
        self.assertEqual(rows[bad+1]['rxHex'], '80 03 04 00 02 00 01 0B 3B')
        self.assertEqual(rows[stop]['rxHex'], STOP)
        # Both moving 0/0 rounds still precede 26844. One is now
        # intentionally made of individual, independently checked words.
        self.assertEqual([m for n,m in b['comparison']],['A','B','A'])
        self.assertEqual(b['comparison'][-1][0],rows[bad]['seq'])
        self.assertEqual(sum(r['rxHex']=='80 03 04 00 00 00 00 6B 3B' for r in rows[:bad]),1)
        i = next(i for i,r in enumerate(rows) if r['seq']==b['comparison'][1][0])
        self.assertLess(i+3,bad)
        for r,reg,v in zip(rows[i:i+4],(3,4,7,8),(0,0,2,1)):
            req=modbus.read_request(128,reg,1)
            self.assertEqual((r['port'],r['txHex']),('COM4',packet(req)))
            self.assertEqual(modbus.decode_response(req,bytes.fromhex(r['rxHex'])),[v])
        self.assertEqual(sum(r['rxHex']=='80 03 04 00 00 00 00 6B 3B' for r in rows[stop+1:]),3)

    def test_silent_retry_does_not_discard_first_stroke_or_reissue_motion(self):
        c = self.rig(motion.Endpoint)
        c.run_case(result='completed')
        a,b = self.check()['windows']
        self.assertEqual((a['errors'],a['accepted'],b['accepted']), (1,120,0))
        self.assertEqual(len(a['head']), observe068.HEAD)
        self.assertEqual(len(a['tail']), observe068.TAIL)
        self.assertGreater(a['tail'][0]['seq'], a['head'][-1]['seq']+1)
        failure, = [r for r in a['tail'] if r['result'] != 'ok']
        self.assertEqual((failure['rxHex'],failure['result']), ('','NoResponse'))
        self.assertEqual(len(a['writes']),2)

    def test_lost_reply_no_retry_beyond_original_window(self):
        c = self.rig(motion.Endpoint)
        c.run_case(response_delay=.75)
        w, = self.check()['windows']
        self.assertIsNone(w['accepted'])
        self.assertEqual(w['errors'],1)
        self.assertEqual(w['tail'][-1]['seq'],len(self.t.rig.frames))
        self.assertEqual([r['txHex'] for r in w['tail']].count(STOP),1)

    def test_crc_error_never_becomes_verified(self):
        c = self.rig(motion.Endpoint)
        c.run_case(fault='crc')
        w, = self.check()['windows']
        self.assertIsNone(w['accepted'])
        crc, = [r for r in w['tail'] if r['result']=='CrcMismatch']
        self.assertNotEqual(modbus.crc16(bytes.fromhex(crc['rxHex'])),0)
        self.assertGreater(w['writes'][-1],crc['seq'])

    def test_end_capture_io_failure_neither_masks_fault_nor_changes_stop(self):
        c = self.rig(zero.ZeroProof)
        self.t.runner.app_version="0.7.1"  # legacy interrupted capture
        c.bad = (26844,0,1,1)
        seen = []
        def disk_failure(*args):
            seen.append((self.t.runner.status['state'],tuple(self.t.commands)))
            raise OSError('unavailable')
        with patch.object(observe068.Observer,'save',disk_failure):
            s = c.run_stroke()
        self.assertEqual(seen,[('fault',tuple(zero.BASE+[zero.STOP]))])
        self.assertTrue(s['stopAcknowledged'])
        self.assertTrue(self.t.runner.record.marker.exists())
        self.assertFalse(self.root.exists())

    def test_diagnostic_write_failure_does_not_undo_successful_run(self):
        t = self.rig()
        self.root.write_bytes(b'keep')
        s = t.execute()
        self.assertEqual(self.root.read_bytes(),b'keep')
        self.assertEqual(s['archiveState'],'complete')
        self.assertFalse(t.runner.record.marker.exists())
        self.assertEqual(t.commands,zero.BASE)

    def test_old_observation_not_overwritten(self):
        t = self.rig()
        self.root.mkdir()
        existing = []
        def reserve(port,reg,n):
            if not existing:
                existing.append(self.root / (t.runner.record.run_id + '.observe.json'))
                existing[0].write_bytes(b'preserve')
        t.rig.on_read = reserve
        t.execute()
        self.assertEqual(existing[0].read_bytes(),b'preserve')
        self.assertEqual(t.commands,zero.BASE)

    def test_saving_or_editing_observation_cannot_change_latch(self):
        c = self.rig(motion.Endpoint)
        c.run_case(fault='partial')
        self.check()
        path, = self.root.glob('*.json')
        path.write_text('{"state":"completed","recoveryRequired":false}')
        count = len(self.t.rig.frames)
        runner = executor.Runner(storage=self.t.root, app_version=VERSION)
        self.addCleanup(runner.shutdown)
        self.assertTrue(runner.snapshot()['recoveryRequired'])
        self.assertEqual(len(self.t.rig.frames), count)

    def test_more_than_limit_keeps_original_stroke_indices(self):
        c = self.rig(settled.Dose)
        c.execute([settled.wash(15,cycles=25)],[0]*25)
        d = self.check()
        self.assertEqual(d['strokes'],50)
        self.assertEqual([w['index'] for w in d['windows']], list(range(3,51)))
        self.assertEqual(len(c.targets),50)

    def test_observer_format_problem_has_no_control_effect(self):
        t = self.rig()
        with patch.object(observe068, 'HEAD', None):
            t.execute()
        self.assertEqual(t.commands,zero.BASE)
        self.assertTrue(self.check(issue=True)['captureIssue'])

    def test_failed_observer_begin_and_finish_are_passive(self):
        for method in ('begin','finish'):
            with self.subTest(method=method):
                t = self.rig()
                with patch.object(observe068.Observer,method,side_effect=RuntimeError()):
                    t.execute()
                self.assertEqual(t.commands,zero.BASE)
                if method == 'finish':
                    self.check(issue=True)
                else:
                    self.assertFalse(self.root.exists())

    def test_missing_one_transaction_marks_capture_incomplete(self):
        for method in ('begin','end'):
            with self.subTest(method=method):
                t = self.rig()
                real = getattr(wire063,method)
                dropped = []
                def fail_once(*args):
                    if not dropped and ('COM4',4,5) in t.commands:
                        dropped.append(True)
                        raise RuntimeError()
                    return real(*args)
                with patch.object(wire063,method,fail_once):
                    t.execute()
                self.assertTrue(dropped)
                self.assertEqual(t.commands,zero.BASE)
                self.check(issue=True)
