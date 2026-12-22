"""V0.7.7 per-dispense diagnostics, memory-only serial fixtures and temp directories."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, current_thread
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

import executor
import modbus
import tails077 as tails
import wire063
import test_auto036 as serial_test
import test_loop073 as loop_test
import test_settled067 as recipe

NS = 1_000_000
STOP = modbus.write_request(128,8,0)
QUERY = modbus.read_request(128,3,2)
ZERO = modbus.frame(bytes.fromhex('80 03 04 00 00 00 00'))


class TailClock(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.rid = str(uuid4())
        self.folder = tails.directory(self.root, self.rid)
        wire063.start()
        self.addCleanup(wire063.finish)
        self.rec = tails.Recorder(self.root, self.rid, '0.7.7')
        wire063.attach_dispenses(self.rec)
        self.index = 0
        self.begin()
        self.tick = 0
        self.wall = 1710000000000000000
        self.enterContext(patch.object(wire063, 'perf_counter_ns', lambda:self.tick))
        self.enterContext(patch.object(wire063, 'time_ns', lambda:self.wall))

    def tearDown(self):
        if self.rec.writer.is_alive():
            self.rec.close('fault')

    def begin(self):
        self.index += 2
        self.rec.begin(dict(phase='delivery', strokeIndex=self.index, stepId='step'),1,120,0,60)

    def add(self, end, request=QUERY, reply=ZERO, length=10, sent=8, result='ok'):
        self.tick = (end-length)*NS
        token = wire063.begin()
        token[2].extend(reply)
        self.tick = end*NS
        self.wall -= 100*NS  # Simulated wall clock adjustment must not clip samples.
        wire063.end(token, 'COM4', request, sent, result)

    def done(self, state='verified', n=2):
        self.rec.finish(state)
        self.counts = self.rec.close('fault')
        return tails.read(self.folder/f'dispense-{n:06d}.json',self.rid)

    def test_every_overlapping_frame_across_clock_change_and_128_frame_limit(self):
        for i in range(301):
            self.add(20*i+10)
        doc = self.done()
        self.assertEqual(doc['windowMs'],5000)
        self.assertFalse(doc['captureIssue'])
        rows = doc['wireTrace']
        self.assertEqual([r['seq'] for r in rows], list(range(51,302)))
        self.assertEqual(rows[0]['endOffsetNs'],-5000*NS)
        self.assertEqual(rows[0]['txOffsetNs'],-5010*NS)
        self.assertEqual(rows[-1]['endOffsetNs'],0)
        self.assertEqual(len(wire063.snapshot()),128)
        self.assertEqual([r['seq'] for r in wire063.snapshot()],list(range(174,302)))
        self.assertTrue(all(r['port']=='COM4' and r['rxHex']==ZERO.hex(' ').upper() for r in rows))

    def test_short_strokes_do_not_inherit_other_exchanges_and_preserve_partial_frames(self):
        self.add(10)
        self.rec.finish('verified')
        self.add(20)
        self.begin()
        self.add(30,reply=b'',sent=None,result='ModbusError')
        self.add(40,reply=ZERO[:3],result='ModbusError')
        doc = self.done('fault',4)
        self.assertEqual(self.counts,dict(attempted=2,saved=2,issues=0))
        row1,row2 = doc['wireTrace']
        self.assertEqual((row1['seq'],row2['seq']),(3,4))
        self.assertEqual((row1['txHex'],row1['requestHex'],row2['rxHex']),
                         (None,QUERY.hex(' ').upper(),'80 03 04'))

    def test_five_seconds_before_stop_retained_in_addition_to_post_stop_checks(self):
        for i in range(6):
            self.add(10+i*1000)
        self.add(5030,STOP,STOP)
        self.add(6040)
        self.add(7040)
        doc = self.done('stopped')
        self.assertEqual([r['seq'] for r in doc['preStopTrace']],[1,2,3])
        self.assertEqual([r['seq'] for r in doc['wireTrace']],list(range(4,10)))
        self.assertEqual(doc['wireTrace'][-3]['txHex'],STOP.hex(' ').upper())

    def test_capture_gap_is_reported_not_fabricated(self):
        self.add(10)
        wire063.missed()
        self.add(20)
        self.assertTrue(self.done()['captureIssue'])
        self.assertEqual(self.counts,dict(attempted=1,saved=1,issues=1))

    def test_no_collision_or_cross_run_import(self):
        self.add(10)
        self.done()
        path = self.folder/'dispense-000002.json'
        with self.assertRaises(ValueError):
            tails.read(path,str(uuid4()))
        with self.assertRaises(ValueError):
            tails.directory(self.root, '../outside', create=True)
        with self.assertRaises(OSError):
            tails._write(self.root,dict(runId=self.rid,strokeIndex=2),[])
        damaged = json.loads(path.read_bytes())
        damaged['wireTrace'][0]['rxHex'] = 'FF'
        path.write_bytes(tails.encoded(damaged))
        with self.assertRaises(ValueError):
            tails.read(path,self.rid)

    def test_directory_symlink_stops_writes(self):
        try:
            (self.root/'Diagnostics').symlink_to(self.root,target_is_directory=True)
        except OSError as exc:
            self.skipTest(str(exc))
        self.add(10)
        self.assertEqual(self.rec.close('fault'),dict(attempted=1,saved=0,issues=1))
        self.assertFalse((self.root/self.rid).exists())


class TailIntegration(TestCase):
    def setUp(self):
        self.fixture = f = loop_test.PerDispense()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.t = f.t
        self.t.runner.app_version = '0.7.7'

    def play(self, script, steps, expected='completed'):
        self.fixture.script = script
        self.t.project['steps'] = steps
        self.status = self.t.execute(state=expected)
        self.rid = self.status['runId']
        self.folder = tails.directory(self.t.root,self.rid)
        self.counts = self.status['dispenseDiagnostics']
        self.docs = [tails.read(path,self.rid) for path in sorted(self.folder.glob('dispense-*.json'))]

    def test_normal_wash_chip_rinse_conditioning_infuse_and_two_review_levels(self):
        steps = [recipe.infusion(condition=10,cycles=1),recipe.wash(cycles=2),
                 dict(recipe.wash(chip=True),id='rinse')]
        self.play([0,1,2,0,0],steps)
        self.assertEqual(self.counts,dict(attempted=5,saved=5,issues=0))
        self.assertEqual([d['phase'] for d in self.docs],['conditioning','delivery','wash','wash','chip_rinse'])
        self.assertEqual([d['portId'] for d in self.docs],[8,1,8,8,1])
        self.assertEqual([d['strokeIndex'] for d in self.docs],[2,4,6,8,10])
        self.assertEqual([d['reviewLevel'] for d in self.docs],[0,1,2,0,0])
        self.assertEqual([d['outcome'] for d in self.docs],['verified','reviewed','reviewed','verified','verified'])
        self.assertEqual(self.fixture.stops,[3])
        for d in self.docs:
            records = d['preStopTrace']+d['wireTrace']
            self.assertEqual({r['port'] for r in records},{'COM4','COM5'})
            self.assertTrue(any('68 DC' in r['rxHex'] for r in records) == bool(d['reviewLevel']))
            self.assertEqual([(r['port'],bytes.fromhex(r['txHex'])) for r in records],
                             self.t.rig.frames[records[0]['seq']-1:records[-1]['seq']])

    def test_stopped_mid_dispense_does_not_repeat_or_drop_tail(self):
        def cancel(n, sample):
            if sample == 1:
                self.t.runner.stop()
        self.fixture.inject = cancel
        self.play([1],[recipe.infusion()], 'stopped')
        self.assertEqual(len(self.docs),1)
        self.assertEqual(self.docs[0]['outcome'],'stopped')
        self.assertEqual(self.t.commands.count(('COM4',8,0)),1)
        self.assertTrue(self.t.runner.record.marker.exists())

    def test_persistent_26844_includes_the_only_stop_and_last_readback(self):
        self.fixture.inject = lambda *a:self.t.pump.update({3:26844})
        self.play([0,2],[recipe.wash(cycles=2)], 'fault')
        self.assertEqual([d['outcome'] for d in self.docs],['verified','fault'])
        rows = self.docs[-1]['wireTrace']
        self.assertEqual(sum(r['txHex']==STOP.hex(' ').upper() for r in rows),1)
        self.assertEqual(rows[-1]['seq'],len(self.t.rig.frames))
        self.assertEqual([r['seq'] for r in rows if '68 DC' in r['rxHex']][-1],rows[-1]['seq']-1)
        self.assertEqual(self.status['postStopReview']['last']['raw'],26844)
        (self.folder/'dispense-000004.json').write_text('{}')
        restored = executor.Runner(storage=self.t.root, app_version='0.7.7')
        self.addCleanup(restored.shutdown)
        self.assertTrue(restored.snapshot()['recoveryRequired'])

    def test_failed_writer_does_not_retry_or_stop_the_run(self):
        with patch.object(tails,'_write',side_effect=OSError('full')):
            self.play([0,0],[recipe.wash(cycles=2)])
        self.assertEqual(self.counts,dict(attempted=2,saved=0,issues=2))
        self.assertFalse(self.docs)
        self.assertEqual(self.fixture.stops,[])
        self.assertEqual(len(self.t.commands),12)
        self.assertEqual(self.status['archiveState'],'complete')

    def test_stalled_writer_does_not_block_following_stroke_or_stop(self):
        release, finished = Event(), []
        original = tails._write
        def defer(*args):
            # On the hardware thread this would block the next stroke.
            ok = release.wait(2)
            finished.append((current_thread() is self.t.runner.thread,ok))
            original(*args)
        def stop(n,k):
            if n == 2:
                self.t.pump.update({3:26844})
        self.fixture.inject = stop
        old = self.t.rig.filter
        def watch(port,reg,frame,reply):
            if frame == STOP:
                release.set()
            return old(port,reg,frame,reply)
        self.t.rig.filter = watch
        with patch.object(tails,'_write',side_effect=defer):
            self.play([0,2],[recipe.wash(cycles=2)],'fault')
        self.assertEqual(finished,[(False, True),(False,True)])
        self.assertEqual(self.counts,dict(attempted=2,saved=2,issues=0))
        self.assertEqual(self.fixture.stops,[2])

    def test_prime_entire_and_short_final_stroke(self):
        self.t.acks = dict.fromkeys(executor.PRIME_ACKS,True)
        self.play([0,0],[dict(id='prime',type='prime',sourcePort=2,wastePort=8,
                              volumeUl=253,strokeUl=250,flowUlMin=120)])
        self.assertEqual([d['fromUl'] for d in self.docs],[250,3])
        self.assertEqual([d['phase'] for d in self.docs],['prime','prime'])

    def test_every_dispense_across_more_than_legacy_48_strokes(self):
        self.play([0]*32,[recipe.wash(amount=10,cycles=32)])
        self.assertEqual([d['strokeIndex'] for d in self.docs],list(range(2,65,2)))
        self.assertEqual(self.counts,dict(attempted=32,saved=32,issues=0))


class AuxiliaryTail(TestCase):
    """Separate namespaces for manual actions and supervised recovery."""
    def fixture(self, variant):
        obj = variant()
        self.addCleanup(obj.doCleanups)
        obj.setUp()
        self.addCleanup(obj.tearDown)
        return obj

    def trace(self, root, action, outcome='readback'):
        group = 'Manual' if action == 'manual_dispense' else 'Service'
        folder = root/'Diagnostics'/group
        path, = folder.glob('*/action.json')
        doc = json.loads(path.read_bytes())
        digest = doc.pop('sha256')
        self.assertEqual(digest,tails.sha256(tails.encoded(doc)).hexdigest())
        self.assertEqual(doc['format'],'microwell-action-tail')
        self.assertEqual(doc['operationId'],path.parent.name)
        self.assertEqual((doc['action'],doc['outcome']),(action,outcome))
        self.assertNotIn('strokeIndex',doc)
        self.assertFalse(doc['captureIssue'])
        self.assertEqual(doc['wireTrace'][-1]['endOffsetNs'],0)
        self.assertFalse(wire063.active())
        return doc

    def test_manual_draw_not_logged_and_no_write_before_consent(self):
        import test_pump036
        t = self.fixture(test_pump036.PumpStroke)
        up = t.move(t.verify(),volume=11)
        self.assertTrue(up.passed)
        refused = t.move(up.check, 'dispense',5,120,confirmed=False)
        self.assertFalse(refused.passed)
        self.assertFalse((t.root/'Diagnostics').exists())
        down = t.move(up.check,'dispense',5,120)
        self.assertTrue(down.passed)
        t.writes((7,1),(4,11),(7,2),(4,6))
        doc = self.trace(t.root,'manual_dispense')
        self.assertEqual((doc['startRaw'],doc['requestedRaw'],doc['flowUlMin']),(11,6,120))
        self.assertEqual({r['port'] for r in doc['wireTrace']},{'COM4','COM5'})

    def test_lost_manual_ack_preserves_stop_and_unconfirmed_status(self):
        import test_pump036
        t = self.fixture(test_pump036.PumpStroke)
        t.pump.update({3:10,4:10})
        t.rig.after_write = lambda port,reg,value,frame:b'' if reg==4 else frame
        result = t.move(t.verify(),'dispense',10)
        t.failed_move(result)
        t.writes((7,1),(4,0),(8,0))
        doc = self.trace(t.root,'manual_dispense','unconfirmed')
        self.assertEqual(sum(r['txHex']==STOP.hex(' ').upper() for r in doc['wireTrace']),1)

    def test_manual_recovery_drain_is_separate_from_experiment(self):
        import test_pump036
        t = self.fixture(test_pump036.PumpStroke)
        t.pump.update({3:15,4:15})
        record,rid = t.interrupt()
        result = t.move(t.verify(recovery=True),'dispense',15,recovery=True)
        self.assertTrue(result.passed)
        doc = self.trace(t.root,'recovery_drain')
        self.assertEqual(doc['originRunId'],rid)
        self.assertFalse((t.root/'Diagnostics'/rid).exists())
        self.assertTrue(record.marker.exists())

    def test_empty_service_no_extra_writes(self):
        import test_recovery051 as svc
        t = self.fixture(svc.RecoveryService)
        t.pump.update({3:113,4:113,7:1})
        r = t.incident()
        t.act('empty',r)
        t.assert_writes(svc.EMPTY)
        doc = self.trace(t.root,'empty')
        self.assertEqual((doc['startRaw'],doc['requestedRaw'],doc['flowUlMin']),(113,0,60))
        self.assertTrue(t.runner.record.marker.exists())

    def test_station_optical_return_no_assumed_volume(self):
        import test_station060 as st
        t = self.fixture(st.Station)
        t.reset(t.read())
        doc = self.trace(t.root,'station_home')
        self.assertEqual((doc['portId'],doc['requestedRaw']),(8,65535))
        self.assertFalse(any('Ul' in k for k in doc))
        self.assertEqual(t.rig.writes,[st.P8,st.HOME])

    def test_missing_home_reply_keeps_interlock_and_never_stops_or_retries(self):
        import test_recovery051 as svc
        t = self.fixture(svc.RecoveryService)
        initial = t.incident()
        t.rig.after_write = lambda *args:b''
        with self.assertRaises(ValueError):
            t.act('home',initial)
        t.assert_writes(svc.HOME)
        doc = self.trace(t.root,'home','unconfirmed')
        self.assertEqual(doc['originRunId'],t.run_id)
        self.assertTrue(t.runner.record.marker.exists())

    def test_p8_after_26844_is_a_separate_service_not_a_new_dose(self):
        import test_severe075 as svc
        c = self.fixture(svc.SevereWasteRecovery)
        initial = c.initial(version='0.7.7')
        original, = (c.t.root/'Diagnostics'/c.run_id).glob('dispense-*.json')
        evidence = original.read_bytes()
        c.route(initial)
        c.service(c.at_waste())
        c.check(svc.P8,svc.old.HOME)
        doc = self.trace(c.t.root,'home')
        self.assertEqual((doc['portId'],doc['startRaw'],doc['requestedRaw']),(8,26844,65535))
        self.assertEqual(doc['originRunId'],c.run_id)
        self.assertFalse(any('Ul' in k for k in doc))
        self.assertEqual(original.read_bytes(),evidence)

    def test_auxiliary_diagnostic_disk_failure_does_not_repeat_or_block(self):
        import test_station060 as st
        t = self.fixture(st.Station)
        with patch.object(tails,'_save',side_effect=OSError('disk unavailable')):
            result = t.reset(t.read())
        self.assertEqual(result['position'],0)
        self.assertEqual(t.rig.writes,[st.P8,st.HOME])
        self.assertFalse(wire063.active())

    def test_auxiliary_cannot_replace_an_existing_capture(self):
        import test_pump036
        t = self.fixture(test_pump036.PumpStroke)
        t.pump.update({3:10,4:10})
        wire063.start()
        self.addCleanup(wire063.finish)
        result = t.move(t.verify(),'dispense',10)
        self.assertTrue(result.passed)
        self.assertTrue(wire063.active())
        self.assertEqual(len(wire063.snapshot()),len(t.rig.frames))
        self.assertFalse((t.root/'Diagnostics').exists())
