"""End-to-end offline tests. Pass --flow and --viewer roots to test extracted payloads."""
from argparse import ArgumentParser
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, main, skipUnless
from unittest.mock import patch
from hashlib import sha256
import importlib.util
import copy
import json
import os
import shutil
import sys
import tkinter

root=Path(__file__).resolve().parents[1]
sibling=root.parent/'v100'
args=ArgumentParser(description=__doc__)
args.add_argument('--flow',type=Path,default=sibling)
args.add_argument('--viewer',type=Path,default=root)
args.add_argument('--tests',type=Path,default=sibling/'tests')
args.add_argument('--archives',type=Path,nargs='*',default=[])
a=args.parse_args()
flow,viewer,tests=[p.resolve() for p in (a.flow,a.viewer,a.tests)]
sys.path[:0]=[str(flow/'payload/app'),str(flow/'payload/vendor'),str(tests),str(viewer/'payload/app')]
import desktop, evidence068 as engine
desktop.__path__.append(str(tests/'fixtures/desktop'))
import test_observe068 as c
import test_headless050 as head
import test_settled067 as dose
import test_auto036, modbus, wire063
import test_zero069 as zero
import compare610, trend070 as trend

assert Path(compare610.__file__).resolve()==viewer/'payload/app/compare610.py'
assert Path(trend.__file__).resolve()==viewer/'payload/app/trend070.py'
assert compare610.VERSION=='1.0.0'
assert Path(engine.__file__).resolve()==viewer/'payload/app/evidence068.py'
assert Path(desktop.__file__).resolve()==flow/'payload/app/desktop/__init__.py'
assert (viewer/'payload/app/desktop/ratepreview068.py').read_bytes()==(flow/'payload/app/desktop/ratepreview068.py').read_bytes()
print('PASS, correct imports and identical converter bytes.',flush=True)
for f in a.archives:
    with TemporaryDirectory() as d:
        doc=engine.read_source(f)
        r,p=engine.make_report(d,f)
        finding=r['findings'][0]
        if r['flow']=='0.6.7':
            assert r['evidence']['retry']==[7,249,250,250,0]
            assert finding['code']=='out_of_range' and finding['anomaly']['position']==26844
            assert finding['stopSeq']==7392 and finding['stopEcho'] and finding['anomaly']['motion']==1
            assert [(x['position'],x['target'],x['motion']) for x in finding['preStop'][-3:]]==[(0,0,1),(0,0,1),(26844,0,1)]
            assert [(x['position'],x['target'],x['motion']) for x in finding['postStop']]==[(0,0,0)]*3
            t=finding['zeroTiming']
            assert (t['elapsedUs'],t['rateUlMin'],t['port'],t['zeroReadings'])==(442400,120,8,2)
        elif r['flow']=='0.6.10':
            assert r['evidence']['retry']==[2,119,120,120,0]
            assert finding['code']=='out_of_range' and finding['anomaly']['position']==26844
            assert finding['stopSeq']==3633 and finding['stopEcho'] and finding['anomaly']['motion']==1
            t=finding['zeroTiming']
            assert (t['elapsedUs'],t['rateUlMin'],t['port'],t['zeroReadings'])==(1091476,60,1,5)
            assert (t['zeroSeq'],t['hitSeq'],t['zeroWords'],t['hitWords'])==(3599,3630,1,2)
            assert t['zeroMethod'] is None and t['hitMethod'] is None
            assert not r['registerComparison']['hits'] and r['state']=='fault'
            assert r['pastReview']['port']==1 and r['pastReview']['time']==doc['recoveryEvents'][-1]['time']
            assert '復原核對通過' in r['notes'][0] and '原流程仍列中斷' in r['notes'][0]
            assert len(doc['summary']['wireTrace'])==128 and not finding['invalid']
        elif r['flow']=='0.6.5':
            assert finding['code']=='still_moving' and not finding['postStop'] and finding['stopSeq']==2486
            assert finding['invalid']==[2484] and finding['preStop'][-1]['position']==249 and finding['preStop'][-1]['target']==250
        elif r['flow']=='0.7.3':
            assert finding['code']=='out_of_range' and finding['anomaly']['position']==26844
            assert finding['stopEcho'] and finding['anomaly']['motion']==1
            assert [(x['position'],x['target'],x['motion']) for x in finding['postStop']]==[(26844,0,0)]
            assert r['state']=='fault' and not r.get('zeroReviewCounts')
            assert any('嚴重異常復原中心' in note for note in r['notes'])
        elif r['flow']=='0.7.5':
            assert finding['code']=='out_of_range' and finding['anomaly']['position']==26844
            assert finding['stopSeq']==11165 and finding['stopEcho'] and finding['anomaly']['motion']==1
            assert [(x['position'],x['target'],x['motion']) for x in finding['postStop']]==[(26844,0,0)]
            t=finding['zeroTiming']
            assert (t['elapsedUs'],t['rateUlMin'],t['port'],t['zeroReadings'])==(1105777,60,1,5)
            assert (t['zeroSeq'],t['hitSeq'],t['zeroWords'],t['hitWords'])==(11131,11162,1,2)
            assert r['state']=='fault' and r['pastReview']==dict(port=8,time=doc['recoveryEvents'][-1]['time'])
            assert 'p8ZeroReview' not in r and len(doc['summary']['wireTrace'])==128 and not finding['invalid']
            assert '原流程仍列中斷' in r['notes'][0]
        elif r['flow']=='0.7.7':
            assert r['state']=='fault' and r['headline']=='排液中斷，STOP 前幫浦讀取逾時'
            assert finding['stopSeq']==3656 and finding['stopEcho'] and not finding['postStop']
            assert finding['invalid']==[3654] and finding['silentBeforeStop']==3654
            assert finding['silentReads']==[dict(seq=3654,register=4,count=1,elapsedUs=109894)]
            assert [(x['position'],x['target'],x['motion']) for x in finding['preStop'][-3:]]==[(0,0,1)]*3
            assert not finding.get('anomaly') and '0x0004' in finding['message']
            assert not r.get('pastReview') and len(doc['summary']['wireTrace'])==128
        elif r['flow']=='0.7.11':
            # One actual P1 incident. The later manual service on P8 can
            # never be counted as in-stroke automatic homing.
            assert finding['code']=='out_of_range' and finding['anomaly']['position']==26844
            assert finding['stopSeq']==1302 and finding['stopEcho'] and not finding['invalid']
            assert [(x['position'],x['target'],x['motion']) for x in finding['preStop'][-6:]]==[(0,0,1)]*5+[(26844,0,1)]
            assert [(x['position'],x['target'],x['motion']) for x in finding['postStop']]==[(26844,0,0)]
            t=finding['zeroTiming']
            assert (t['stroke'],t['port'],t['rateUlMin'],t['zeroReadings'],t['elapsedUs'])==(2,1,60,5,939438)
            assert (t['zeroWords'],t['hitWords'])==(2,2)
            assert r['state']=='fault' and r['pastReview']['port']==8 and not r.get('zeroReviewCounts')
            assert not r.get('autoP8HomeCount') and not r.get('autoP8Monitoring')
        elif r['flow']=='0.7.14':
            assert len(doc['summary']['wireTrace'])==128 and not finding['invalid']
            trace=doc['summary']['wireTrace']
            states=[(x['position'],x['target'],x['motion']) for x in finding['preStop']]
            if finding['stopSeq']==9341:
                assert r['state']=='fault' and finding['code']=='out_of_range'
                assert states==[(0,0,1),(26844,0,1)] and finding['stopSeq']==9341 and finding['stopEcho']
                assert r['zeroReviewCounts']==dict(level1=1,level2=0)
                assert r['p1MonitoringUnconfirmed']['strokeIndex']==6
                assert r['p1MonitoringUnconfirmed']['observations']==16
                assert (doc['summary']['positionAnomaly']['movingAtTargetSamples'],doc['summary']['formalVolumeUl'])==(5,199)
                assert not r.get('pastReview') and not r.get('autoP8HomeCount')
                positions=[(x,y) for x,y in zip(trace,trace[1:]) if x['seq']>9341 and x['txHex']=='80 03 00 03 00 02 2A 1A']
                assert len(positions)==17 and all(x['rxHex']=='80 03 04 68 DC 00 00 B6 A1' and y['rxHex']=='80 03 04 00 01 00 00 3A FB' for x,y in positions)
                home=doc['recoveryEvents'][-1]
                assert home['kind']=='service_readback' and home['valvePort']==8 and home['action']=='home'
                assert home['acknowledged'] and home['matchingSamples']==home['samplesRead']==2
            else:
                assert r['state']=='completed'
                assert states==[(0,0,1)]*5+[(0,0,0)]*3 and finding['stopSeq'] is None
                assert sum(e.get('kind')=='stroke_verified' for e in doc['events'])==6
                assert not doc.get('recoveryEvents') and not r.get('autoP8HomeCount')
        elif r['flow']=='0.8.0':
            assert r['state']=='fault' and r['scheduleOutcome']=='ended_unverified'
            assert finding['anomaly']['position']==26844 and finding['anomaly']['seq']==9358
            assert finding['stopEcho'] and finding['stopSeq']==9361
            assert r['pastReview']['port']==8
            assert r['pastReview']['guidedP8Home']==dict(fromPort=1,toPort=8,acknowledged=True,verifiedSamples=2)
            assert not r.get('autoP8HomeCount') and not r.get('transportReview')
            for i,field,bad in ((1,'fromPort',2),(1,'intentSHA256','a'*64),(2,'operatorConfirmed',False),
                                (3,'verifiedSamples',1),(3,'acknowledged',False),(4,'serviceId',doc['runId']),
                                (4,'physicalStop',False),(5,'operatorConfirmed',False)):
                altered=copy.deepcopy(doc)
                altered['recoveryEvents'][i][field]=bad
                wrong=engine.analyze(altered)
                assert 'guidedP8Home' not in wrong.get('pastReview',{}) and wrong['state']=='fault'
        elif r['flow']=='0.8.1':
            assert r['state']=='fault' and not r.get('scheduleOutcome')
            assert finding['code']=='unknown' and finding['invalid']==[3754,3760,3761]
            assert finding['stopSeq'] is None and finding['stopEcho'] is None and not finding.get('anomaly')
            assert [x['motion'] for x in finding['preStop'][-3:]]==[1]*3 and not finding['postStop']
            assert r['pastReview']['port']==1 and 'guidedP8Home' not in r['pastReview']
            assert r['transportReview']==dict(stopWritePrevented=True,precheckSeq=3761,receivedBytes=3,
                                               readSeq=3760,timeoutMs=7.566)
            assert '未送出 STOP' in r['headline'] and '7.566 ms' in str(r['notes'])
            for flag,value in [('stopWritePrevented',False),('stopAcknowledged',True),('stopAttempted',False)]:
                altered=copy.deepcopy(doc)
                altered['summary'][flag]=value
                assert 'transportReview' not in engine.analyze(altered)
            altered=copy.deepcopy(doc)
            altered['summary']['transactionTrace'][-4]['timeoutMs']=200
            assert 'readSeq' not in engine.analyze(altered)['transportReview']
        elif r['flow']=='0.8.2':
            assert r['state']=='fault' and not r.get('scheduleOutcome')
            assert finding['code']=='at_goal' and finding['invalid']==[1581]
            assert finding['stopSeq']==1589 and finding['stopEcho'] and not finding.get('anomaly')
            assert r['pastReview']['port']==1 and '原流程仍列中斷' in r['notes'][0]
            assert r['transportReview']==dict(withheldReads=1,valveBudget=dict(zeroSeq=1580,
                motionTimeoutSeq=1581,splitMotionSeq=1586,valveIdentitySeq=1587,timeoutMs=29.432,
                txBytes=0,stopEchoSeq=1589))
            assert '閥位查詢時間不足' in r['headline'] and '不能判為閥門無回覆' in str(r['notes'])
            assert 'autoCommResumeCount' not in r
            for change in (dict(txBytes=8),dict(rxBytes=1),dict(port='COM4'),dict(sendOffsetMs=1),
                           dict(register=27),dict(timeoutMs=False),dict(errorClass='NoResponse')):
                altered=copy.deepcopy(doc)
                x,=[x for x in altered['summary']['transactionTrace'] if x.get('errorClass')=='ReadBudgetError']
                x.update(change)
                assert 'valveBudget' not in engine.analyze(altered).get('transportReview',{})
            for seq in (1580,1581,1583,1586,1587,1589):
                altered=copy.deepcopy(doc)
                row,=[x for x in altered['summary']['wireTrace'] if x['seq']==seq]
                row['rxHex']='00'
                assert 'valveBudget' not in engine.analyze(altered).get('transportReview',{})
        elif r['flow']=='0.8.3':
            assert r['state']=='fault' and finding['code']=='out_of_range'
            assert finding['stopSeq']==7436 and finding['stopEcho'] and not finding['invalid']
            assert [(x['position'],x['target'],x['motion']) for x in finding['preStop']]==[(0,0,1),(26844,0,1)]
            assert r['pastReview']['guidedP8Home']==dict(fromPort=1,toPort=8,acknowledged=True,verifiedSamples=2)
            assert r['p1MonitoringUnconfirmed']['observations']==16
            assert not (r.get('autoP8HomeCount') or r.get('autoP1WasteCount') or r.get('autoCommResumeCount'))
            trace=doc['summary']['wireTrace']
            assert len(trace)==128 and all(x['result']=='ok' for x in trace)
            pairs=[(x,y) for x,y in zip(trace,trace[1:]) if x['seq']>7436 and x['txHex']=='80 03 00 03 00 02 2A 1A']
            assert len(pairs)==17 and all(x['rxHex']=='80 03 04 68 DC 00 00 B6 A1' and y['rxHex']=='80 03 04 00 01 00 00 3A FB' for x,y in pairs)
        else:
            raise ValueError('Expected a supported field regression fixture through 0.8.3')
        b=p.read_bytes()
        assert all(x not in b for x in (b'operator', b'chipId',b'usbPairing',b'projectSnapshot',b'notes": "'))
        print('PASS, original V'+r['flow']+' JSON, STOP split and code '+finding['code'],flush=True)


class Check(TestCase):
    def setUp(self):
        self.base=Path(self.enterContext(TemporaryDirectory()))
        self.target=self.base/'MicrowellFlow'

    def capture(self,method='release_before_switch_preserves_both_targets'):
        test=c.Capture('test_'+method)
        self.addCleanup(test.doCleanups)
        getattr(test,'test_'+method)()
        shutil.copytree(test.t.root,self.target)
        self.side=next((self.target/'observations').glob('*.json'))
        self.doc=engine.read_source(self.side)
        self.data=self.doc['payload']
        self.w=self.data['windows'][0]
        return test.t

    def rehash(self):
        self.doc['sha256']=sha256(engine.encoded(self.data)).hexdigest()
        return engine.analyze(self.doc)

    def test_automatic_no_mutation(self):
        self.capture()
        original={f:f.read_bytes() for f in self.target.rglob('*') if f.is_file()}
        with patch.object(modbus,'_serial_factory',side_effect=AssertionError('unexpected port')) as port:
            result,path=engine.make_report(self.base)
            again,second=engine.make_report(self.base)
            port.assert_not_called()
        self.assertNotEqual(path,second)
        self.assertEqual(engine.parse(path.read_bytes()),result)
        self.assertEqual(result['findings'],again['findings'])
        self.assertEqual([f['code'] for f in result['findings']],['target_changed','at_goal'])
        self.assertEqual(len(result['findings'][0]['evidenceSeq']),4)
        self.assertEqual(original,{f:f.read_bytes() for f in self.target.rglob('*') if f.is_file()})
        self.assertFalse(any(x in str(result) for x in ('chipId','operator','serial_number','experiment')))

    def test_retained_goal(self):
        self.capture('held_target_stops_without_changing_target_or_valve')
        r,p=engine.make_report(self.base)
        self.assertEqual(r['findings'][0]['code'],'held')
        self.assertTrue(r['findings'][0]['stopEcho'])
        self.assertTrue((self.target/'interrupted.run').exists())

    def test_moving_26844(self):
        self.capture('moving_26844_keeps_previous_zeros_separate_from_post_stop')
        r,p=engine.make_report(self.base)
        self.assertEqual(r['findings'][0]['code'],'at_goal')
        fault=r['findings'][1]
        self.assertEqual(fault['code'],'out_of_range')
        self.assertEqual(fault['anomaly']['motion'],1)
        self.assertTrue(fault['stopEcho'])
        self.assertEqual([s['motion'] for s in fault['preStop'][-3:]],[1,1,1])
        self.assertEqual([s['motion'] for s in fault['postStop']],[0,0,0])

    def test_read_review_only_when_receipt_matches_while_preserving_fault(self):
        self.capture('moving_26844_keeps_previous_zeros_separate_from_post_stop')
        log=engine.latest(self.base)
        p=log.with_suffix('.recovery.jsonl')
        state=json.loads(log.read_bytes().splitlines()[-1])['summary']
        row=dict(runId=self.data['runId'], time=state['endedAt'],kind='recovery_verified',
                 operatorConfirmed=True,valvePort=8,pumpPositionUl=0)
        def encode(obj):
            return (json.dumps(obj,ensure_ascii=False)+'\n').encode()
        def seal(record):
            return encode(dict(entry=record,sha256=sha256(encode(record)).hexdigest()))
        raw=seal(row)
        p.write_bytes(raw)
        report,_=engine.make_report(self.base)
        self.assertEqual(report['pastReview'],dict(time=state['endedAt'],port=8))
        self.assertIn('目前鎖定狀態請看 Flow',report['notes'][0])
        self.assertEqual(report['state'],'fault')
        self.assertNotIn('operatorConfirmed',str(report))
        self.assertEqual(report['evidenceSHA256'],self.doc['sha256'])
        self.assertTrue((self.target/'interrupted.run').exists())
        for invalid in (raw[:-1],raw+b'{',raw.replace(b'8,',b'7,'),
                        seal(dict(row,runId='wrong')),seal(dict(row,operatorConfirmed=False)),
                        seal(dict(row,time='2001-01-01T11:00:00+00:00')),
                        raw+seal(dict(row,kind='recovery_failed'))):
            p.write_bytes(invalid)
            self.assertNotIn('pastReview',engine.make_report(self.base)[0])
            self.assertEqual(p.read_bytes(),invalid)
        self.side.unlink()
        p.write_bytes(raw)
        self.assertEqual(engine.make_report(self.base)[0]['pastReview']['port'],8)

    def test_other_volume_and_stop_after_verified_draw(self):
        t=dose.Dose()
        self.addCleanup(t.doCleanups)
        t.setUp()
        t.t.runner.app_version="0.6.8"
        t.on_accept=lambda:t.t.runner.stop()
        t.execute([dose.wash(120)],[-1],'stopped')
        shutil.copytree(t.t.root,self.target)
        r,p=engine.make_report(self.base)
        self.assertEqual(r['findings'][0]['code'],'target_changed')
        self.assertEqual(r['findings'][0]['preStop'][-1]['position'],119)
        self.assertEqual(len(r['additionalStops']),1)
        self.assertTrue(r['additionalStops'][0]['stopEcho'])

    def test_delayed_exact(self):
        self.capture('silent_retry_does_not_discard_first_stroke_or_reissue_motion')
        result,_=engine.make_report(self.base)
        self.assertEqual(result['findings'][0]['code'],'at_goal')
        self.assertEqual(result['findings'][0]['lastNear']['position'],119)
        self.assertEqual(len(result['findings'][0]['invalid']),1)

    def test_fallback_no_sidecar(self):
        self.capture()
        self.side.unlink()
        r,_=engine.make_report(self.base)
        self.assertEqual(r['source'],'既有紀錄末段')
        self.assertNotIn('target_changed',[x['code'] for x in r['findings']])

    def test_do_not_use_old_observation_after_new_unfinished_run(self):
        self.capture()
        latest=engine.latest(self.base)
        latest.write_bytes(latest.read_bytes()+b'{"time":"new"}\n')
        with self.assertRaises(ValueError):
            engine.make_report(self.base)
        self.assertFalse((self.base/'MicrowellCheck').exists())

    def test_checksum_snapshot(self):
        self.capture()
        p=engine.latest(self.base).with_suffix('.snapshot.json')
        p.write_bytes(p.read_bytes()+b' ')
        with self.assertRaises(ValueError):
            engine.make_report(self.base)

    def test_duplicate_keys(self):
        with self.assertRaises(ValueError):
            engine.parse(b'{"schema":1,"schema":2}')

    def test_bad_checksum(self):
        self.capture()
        self.w['valve']=5
        with self.assertRaises(ValueError):
            engine.analyze(self.doc)

    def test_no_observations(self):
        with self.assertRaises(FileNotFoundError):
            engine.make_report(self.base)
        self.assertFalse(self.target.exists())

    def test_stale_gap(self):
        self.capture()
        for f in self.w['tail'][-19:]:
            f['us']+=1000000
        self.assertNotEqual(self.rehash()['findings'][0]['code'],'target_changed')

    def test_crc_and_changed_identity(self):
        self.capture()
        r=next(f for f in self.w['tail'] if f['port']=='COM4' and '03 00 1B' in f['txHex'])
        data=bytearray.fromhex(r['rxHex'])
        data[10]^=4
        for bad in [data,modbus.frame(bytes(data[:-2]))]:
            r['rxHex']=bytes(bad).hex(' ').upper()
            self.data['terminal']=[]
            self.assertNotEqual(self.rehash()['findings'][0]['code'],'target_changed')

    def test_extra_unseen_write(self):
        self.capture()
        self.w['writes'].append(200)
        self.assertNotEqual(self.rehash()['findings'][0]['code'],'target_changed')

    def test_partial_capture(self):
        self.capture()
        self.data['captureIssue']=True
        self.assertNotEqual(self.rehash()['findings'][0]['code'],'target_changed')

    def test_unpaired_out_of_range(self):
        self.capture()
        seq=self.w['head'][0]['seq']
        def make(i,reg,value):
            r=self.w['head'][i].copy()
            r.pop('us')
            r.update(port='COM4',seq=seq+i,txHex=modbus.read_request(128,reg,1).hex(' ').upper(),
                     rxHex=modbus.frame(b'\x80\x03\x02'+value.to_bytes(2,'big')).hex(' ').upper())
            return r
        r=engine.inspect_window(None,[make(0,3,26844),make(1,4,0)],self.data)
        self.assertEqual(r['code'],'out_of_range')
        self.assertIsNone(r['anomaly']['motion'])

    def test_console_without_display(self):
        self.capture()
        spec=importlib.util.spec_from_file_location('offline_ui',viewer/'payload/app/desktop/__main__.py')
        app=importlib.util.module_from_spec(spec)
        spec.loader.exec_module(app)
        gui=head.WidgetRecorder()
        self.addCleanup(gui.root.destroy)
        gui.tcl.createcommand('font',lambda cmd,*args:'TkDefaultFont' if cmd=='names' else '')
        gui.tcl.createcommand('clipboard',lambda *a:'')
        with patch.object(tkinter,'Tk',return_value=gui.root),patch.object(tkinter,'_default_root',gui.root):
            app.run(self.base)
            gui.tcl.call(gui.pending[-1][-1])
            self.assertFalse(gui.errors,gui.errors)
            self.assertIn('目標改為目前位置',gui.labels())
            def click(name):
                key=next(k for k,v in gui.options.items() if v.get('-text')==name)
                gui.tcl.call(key,'invoke')
            click('複製檔案路徑')
            self.assertIn('已複製',gui.labels())
            click('行程統計')
            self.assertIn('自動抽排統計',gui.labels())
            self.assertTrue(list((self.base/'MicrowellCheck'/'Statistics').glob('*.json')))
            click('讀取最新')
            self.assertFalse(gui.errors,gui.errors)
            self.assertEqual(len(list((self.base/'MicrowellCheck'/'Reports').glob('*.json'))),2)


class Endpoints(TestCase):
    """The full Flow reader and offline Check, fed exclusively in-memory RTU."""
    def drive(self, end='ok', *, cycles=1, prefix=None):
        self.base=Path(self.enterContext(TemporaryDirectory()))
        rig=zero.FastZero()
        self.addCleanup(rig.doCleanups)
        rig.setUp()
        self.addCleanup(rig.tearDown)
        # Exercise historical mixed A/B replies only through the legacy fixture.
        rig.t.runner.app_version='0.7.7'
        rig.latency=.026
        rig.t.project['steps'][0]['cycles']=cycles
        if end=='silent':
            rig.on_query=lambda p,r,i,a: b'' if (p,r,i)==('COM4',4,3) else a
        anomaly=(26844,0,1)
        tail={'ok':[zero.MOVING,zero.REST,zero.REST],
              'A':[anomaly], 'B':[zero.MOVING,anomaly], 'laterA':[zero.MOVING]*2+[anomaly],
              'silent':[zero.MOVING]}[end]
        samples=(prefix or [])+[(3,0,1),(2,0,1),(1,0,1)]+tail
        with patch.object(wire063,'perf_counter_ns',lambda:round(rig.t.t*1e9)):
            rig.drive(samples,'completed' if end=='ok' else 'fault')
        target=self.base/'MicrowellFlow'
        shutil.copytree(rig.t.root,target)
        self.source=next((target/'observations').glob('*.json'))
        self.doc=engine.read_source(self.source)
        self.data=self.doc['payload']
        self.w=self.data['windows'][1]
        self.rows={r['seq']:r for r in self.w['head']+self.w['tail']}
        with patch.object(modbus,'_serial_factory',side_effect=AssertionError('unexpected port')) as port:
            result,path=engine.make_report(self.base)
            port.assert_not_called()
        self.assertEqual(result,engine.parse(path.read_bytes()))
        self.assertEqual(result['evidenceSHA256'],self.doc['sha256'])
        self.assertNotIn('comparison',result['findings'][0])
        self.assertEqual(result['analyzer'],'1.0.0')
        self.summary=result['registerComparison']
        self.details=result['findings'][1]['comparison']
        return result

    def analyze(self):
        self.data['terminal']=[]
        self.doc['sha256']=sha256(engine.encoded(self.data)).hexdigest()
        return engine.analyze(self.doc)

    def test_automatic_paired_timing_and_transition(self):
        self.drive()
        self.assertEqual(self.summary['status'],'not_observed_in_marked_reads')
        self.assertEqual(self.summary['hitMethods'],[])
        self.assertFalse(self.summary['simultaneous'])
        self.assertEqual(self.summary['stoppedZeroNeighborCount'],1)
        self.assertEqual([i['method'] for i in self.details['rounds']],list('ABABA'))
        self.assertEqual([i['motionAfterPositionUs'] for i in self.details['rounds']],
                         [26000,78000,26000,78000,26000])
        self.assertEqual([i['context'] for i in self.details['neighbors']],
                         ['moving','moving','motion_transition','two_stopped_zero_reports'])
        for s in self.details['rounds']:
            self.assertEqual((s['firmwareRaw'],s['alarmRaw']),(256,0))
            self.assertEqual((s['target'],s['speed']),(0,2))
            self.assertEqual(s['targetUs']-s['positionUs'],26000 if s['method']=='B' else 0)
        self.assertTrue(all(0<x['positionGapUs']<500000 for x in self.details['neighbors']))

    def stats(self):
        with patch.object(modbus,'_serial_factory',side_effect=AssertionError('unexpected port')) as port:
            report,path=trend.export(self.base)
            port.assert_not_called()
        d=engine.parse(path.read_bytes())
        self.assertNotIn('operator',str(d))
        self.assertNotIn('chipId',str(d))
        self.assertNotIn('usbPairing',str(d))
        self.assertEqual(len(d.pop('history')), report['total']['runs'])
        self.assertEqual(d,report)
        return report

    def test_legacy_marked_comparisons_unchanged(self):
        self.drive('B')
        for version in ('0.6.10','0.7.0','0.7.1','0.7.2','0.7.3','0.7.4','0.7.5','0.7.6','0.7.7'):
            self.data['version']=version
            r=self.analyze()
            self.assertEqual(r['analyzer'],'1.0.0')
            self.assertEqual(r['registerComparison']['hitMethods'],['B'])
            t=r['findings'][1]['zeroTiming']
            self.assertEqual((t['zeroMethod'],t['hitMethod'],t['zeroReadings']),('A','B',1))

    def test_timing_summary_without_double_counting(self):
        report=self.drive('laterA')
        t=report['findings'][1]['zeroTiming']
        self.assertEqual(t['timeBasis'],'monotonic_response_end')
        self.assertEqual((t['stroke'],t['port'],t['rateUlMin'],t['zeroReadings']),(2,8,120,2))
        self.assertEqual((t['zeroMethod'],t['hitMethod']),('A','A'))
        marks=self.details['rounds']
        self.assertEqual(t['elapsedUs'],marks[-1]['positionUs']-marks[-3]['positionUs'])
        self.assertEqual(t['hitSeq'],self.summary['hits'][0]['seq'])
        self.assertEqual(sum('相隔' in s for s in report['notes']),1)
        self.assertEqual(self.stats()['total']['hitStrokes'],1)

    def test_timing_never_uses_post_stop_zero(self):
        r=self.drive('A')
        self.assertFalse(any('zeroTiming' in f for f in r['findings']))
        self.assertIn('無法計算',' '.join(r['notes']))

    def test_timing_does_not_bridge_gap(self):
        self.drive('laterA')
        n=self.details['rounds'][-2]['seq']
        for i,f in self.rows.items():
            if i>=n-1:
                f['us']+=600000
        self.assertNotIn('zeroTiming',self.analyze()['findings'][1])

    def test_timing_uses_retained_suffix_and_skips_corruption(self):
        report=self.drive('laterA',prefix=[(4,0,1)]*90)
        timing=report['findings'][1]['zeroTiming']
        self.assertTrue(timing['retainedSuffixOnly'])
        n=timing['zeroSeq']
        self.rows[n]['result']='NoResponse'
        self.assertNotIn('zeroTiming',self.analyze()['findings'][1])

    def test_trend_version_must_match_snapshot(self):
        self.drive('B')
        p,=(self.base/'MicrowellFlow'/'statistics').glob('*.json')
        d=engine.parse(p.read_bytes())
        self.assertEqual(d['payload']['version'],'0.7.7')
        d['payload']['version']='0.7.0'
        d['sha256']=sha256(engine.encoded(d['payload'])).hexdigest()
        p.write_bytes(engine.encoded(d))
        summary=self.stats()
        self.assertEqual((summary['invalid'],summary['total']['runs']),(1,0))

    def test_trend_does_not_change_or_merge_single_report(self):
        r=self.drive('A')
        self.assertNotIn('history',r)
        root=self.base/'MicrowellFlow'
        before={f:f.read_bytes() for f in root.rglob('*') if f.is_file()}
        report=self.stats()
        g=report['total']
        self.assertEqual(g['runs'],1)
        self.assertEqual(g['attempts'],2)
        self.assertEqual(g['targetEchoes'],2)
        self.assertEqual(g['confirmed'],1)
        self.assertEqual(g['toZero']['percent'],100.)
        self.assertEqual(g['byMethod']['A']['raw26844'],1)
        self.assertEqual(g['byMethod']['B']['raw26844'],0)
        self.assertEqual(g['toZeroByRate']['120']['hitStrokes'],1)
        self.assertIsNone(g['toZeroByRate']['60']['percent'])
        self.assertEqual(g['after26844']['mismatch'],1)
        self.assertEqual(g['after26844']['percent'],0.)
        self.assertEqual(before,{f:f.read_bytes() for f in root.rglob('*') if f.is_file()})
        self.assertEqual(self.stats()['total'],g)

    def test_multiple_runs_include_rate_and_per_run_duty(self):
        self.drive('B')
        child=Check('test_automatic_no_mutation')
        self.addCleanup(child.doCleanups)
        child.setUp()
        child.capture('moving_26844_keeps_previous_zeros_separate_from_post_stop')
        shutil.copytree(child.target,self.base/'MicrowellFlow',dirs_exist_ok=True)
        t=test_auto036.LinkedFlow()
        self.addCleanup(t.doCleanups)
        t.setUp()
        self.addCleanup(t.tearDown)
        t.runner.app_version='0.7.0'
        t.execute()
        shutil.copytree(t.root,self.base/'MicrowellFlow',dirs_exist_ok=True)
        result=self.stats()
        g=result['total']
        self.assertEqual(g['runs'],3)
        self.assertEqual(g['attempts'],6)
        self.assertEqual(g['confirmed'],4)
        self.assertEqual(g['toZero']['hitStrokes'],2)
        self.assertAlmostEqual(g['toZero']['percent'],200/3,places=4)
        self.assertEqual(g['byMethod']['A']['raw26844'],1)
        self.assertEqual(g['byMethod']['B']['raw26844'],1)
        self.assertEqual(g['toZeroByRate']['120']['hitStrokes'],2)
        self.assertEqual(g['toZeroByRate']['60']['percent'],0.)
        self.assertEqual(g['after26844']['percent'],50.)
        self.assertEqual(g['after26844']['verifiedZero'],1)
        self.assertGreater(g['duty']['longestSec'],0.)
        self.assertEqual(sum(v['runs'] for v in result['months'].values()),3)

    def test_failure_and_missing_denominators(self):
        self.drive('silent')
        g=self.stats()['total']
        self.assertEqual(g['toZero']['incomplete'],1)
        self.assertIsNone(g['toZero']['percent'])
        self.assertIsNone(g['after26844']['percent'])
        p,=(self.base/'MicrowellFlow'/'statistics').glob('*.json')
        d=engine.parse(p.read_bytes())
        d['payload']['strokes'][1]['B'][0]+=1
        p.write_bytes(engine.encoded(d))
        t=self.stats()
        self.assertEqual(t['invalid'],1)
        self.assertEqual(t['total']['runs'],0)
        p.unlink()
        t=self.stats()
        self.assertEqual(t['missing'],1)
        self.assertEqual(t['total']['runs'],0)

    def test_exclude_partial_or_extra_fields(self):
        self.drive('A')
        p,=(self.base/'MicrowellFlow'/'statistics').glob('*.json')
        d=engine.parse(p.read_bytes())
        for payload in [dict(d['payload'],captureIssue=True),
                        dict(d['payload'],control='unsafe'),
                        dict(d['payload'],startedAt='2020-01-01T00:00:00+00:00')]:
            bad=dict(d,payload=payload,sha256=sha256(engine.encoded(payload)).hexdigest())
            p.write_bytes(engine.encoded(bad))
            r=self.stats()
            self.assertEqual(r['invalid'],1)
            self.assertEqual(r['total']['runs'],0)

    def test_combined_anomaly(self):
        report=self.drive('A')
        self.assertIn('連讀',report['headline'])
        self.assertEqual(self.summary['hitMethods'],['A'])
        hit,=self.summary['hits']
        self.assertEqual((hit['motion'],hit['target'],hit['speed']),(1,0,2))
        self.assertTrue(hit['complete'] and hit['stopEcho'])
        self.assertLess(hit['seq'],hit['stopSeq'])
        self.assertEqual(self.details['neighbors'][-1]['context'],'out_of_range')
        self.assertIsNone(self.details['neighbors'][-1]['positionDeltaBminusA'])
        self.assertGreaterEqual(self.details['rounds'][-1]['motionToStopRequestUs'],0)

    def test_single_anomaly_no_borrowed_words(self):
        report=self.drive('B')
        self.assertIn('單讀',report['headline'])
        self.assertEqual(self.summary['hitMethods'],['B'])
        self.assertEqual(self.summary['byMethod']['B']['complete'],1)
        hit,=self.summary['hits']
        self.assertFalse(hit['complete'])
        self.assertEqual((hit['motion'],hit['target'],hit['speed']),(None,None,None))
        self.assertLess(hit['seq'],hit['stopSeq'])
        self.assertIsNone(report['findings'][1]['anomaly']['target'])
        self.assertEqual(self.details['rounds'][-1]['position'],26844)
        self.assertFalse(any(p['secondSeq']==hit['seq'] for p in self.details['neighbors']))
        self.assertGreaterEqual(self.details['rounds'][-1]['positionToStopRequestUs'],0)

    def test_partial_target_loss(self):
        result=self.drive('silent')
        final=result['findings'][-1]
        self.assertEqual(result['headline'],'排液中斷，STOP 前幫浦讀取逾時')
        self.assertEqual(final['silentBeforeStop'],final['stopSeq']-2)
        lost,=final['silentReads']
        self.assertEqual((lost['register'],lost['count']),(4,1))
        self.assertEqual(self.summary['status'],'insufficient')
        self.assertEqual(self.summary['neighborCount'],0)
        self.assertEqual(self.summary['byMethod']['B']['complete'],0)
        self.assertIsNone(self.details['rounds'][-1]['motion'])

    def test_no_silent_label_when_record_is_partial_or_unsent(self):
        r=self.drive('silent')
        row=self.rows[r['findings'][-1]['silentBeforeStop']]
        original=copy.deepcopy(row)
        for changed in (dict(rxHex='80'),dict(requestHex=original['txHex'],txHex=None),
                        dict(result='BadCRC'),dict(txHex='80 03 00 04 00 01 00 00')):
            row.clear()
            row.update(original,**changed)
            self.assertNotIn('silentReads',self.analyze()['findings'][-1])

    def test_paired_miss_and_unsupported_stop_association(self):
        r=self.drive('silent')
        n=r['findings'][-1]['silentBeforeStop']
        self.data['version']='0.7.8'
        self.rows[n]['txHex']=modbus.frame(bytes.fromhex('80 03 00 07 00 02')).hex(' ').upper()
        report=self.analyze()
        final=report['findings'][-1]
        missed,=final['silentReads']
        self.assertEqual((missed['register'],missed['count']),(7,2))
        self.assertEqual(final['silentBeforeStop'],n)
        self.assertNotIn('逾時',report['headline'])  # the terminal trace is absent
        self.rows[n+1]['result']='BadCRC'
        self.assertNotIn('silentBeforeStop',self.analyze()['findings'][-1])

    def test_no_cross_stroke_merge(self):
        report=self.drive(cycles=2)
        self.assertEqual(self.summary['evidenceWindows'],2)
        self.assertEqual(self.summary['neighborCount'],8)
        self.assertNotIn('comparison',report['findings'][2])
        for f in report['findings'][1::2]:
            self.assertEqual(len(f['comparison']['neighbors']),4)

    def test_observed_tail_with_ordinary_gap(self):
        self.drive(prefix=[(4,0,1)]*90)
        self.assertGreater(self.w['transactions'],len(self.rows))
        self.assertEqual(self.summary['neighborCount'],4)

    def test_capture_loss_cannot_authorize_comparison(self):
        self.drive('B')
        self.data['captureIssue']=True
        summary=self.analyze()['registerComparison']
        self.assertEqual((summary['hits'],summary['neighborCount']),([],0))

    def test_marker_order_type_and_length(self):
        self.drive()
        n,m=self.w['comparison'][0]
        for tags in ([[n,m],[n,m]],[[True,m]],[[n,'unknown']],[[n,m]]*33,[None],{},'bad'):
            with self.subTest(tags=tags),self.assertRaises(ValueError):
                self.w['comparison']=tags
                self.analyze()

    def test_unmarked_legacy_reads_never_compared(self):
        self.drive('B')
        del self.w['comparison']
        self.assertEqual(self.analyze()['registerComparison']['status'],'insufficient')
        self.data['version']='0.6.9'
        self.assertNotIn('registerComparison',self.analyze())

    def test_suppress_unmarked_poll_in_between(self):
        self.drive()
        del self.w['comparison'][1:3]
        info=self.analyze()['registerComparison']
        self.assertEqual(info['neighborCount'],1)

    def test_partial_marker_wrong_request_width_or_crc(self):
        self.drive('B')
        n,m=self.w['comparison'][-1]
        self.w['comparison'][-1]=[n,'A']
        self.assertEqual(self.analyze()['registerComparison']['hitMethods'],[])
        self.w['comparison'][-1]=[n,m]
        frame=self.rows[n]
        frame['rxHex']=frame['rxHex'][:-2]+'00'
        self.assertEqual(self.analyze()['registerComparison']['hitMethods'],[])

    def test_stale_gap(self):
        self.drive()
        n,m=self.w['comparison'][1]
        for i,f in self.rows.items():
            if i>=n-1:
                f['us']+=510000
        self.assertEqual(self.analyze()['registerComparison']['neighborCount'],3)

    def test_mismatched_identity_blocks_attribution(self):
        self.drive('A')
        n,m=self.w['comparison'][-1]
        f=self.rows[n-1]
        rx=bytearray.fromhex(f['rxHex'])
        rx[10]^=4
        f['rxHex']=modbus.frame(bytes(rx[:-2])).hex(' ').upper()
        self.assertEqual(self.analyze()['registerComparison']['hits'],[])

    def test_stop_after_markers_is_hard_boundary(self):
        self.drive('A')
        stop=self.summary['hits'][0]['stopSeq']
        n=next(i for i,r in self.rows.items() if i>stop and r['txHex'].startswith('80 03 00 03'))
        self.w['comparison'].append([n,'A'])
        details=self.analyze()['findings'][1]['comparison']
        self.assertEqual(details['excluded'],[n])
        self.assertTrue(all(g['seq']<stop for g in details['rounds']))

    def test_unaccounted_write(self):
        self.drive('A')
        self.w['writes'].insert(2,self.w['comparison'][0][0])
        self.assertEqual(self.analyze()['registerComparison']['status'],'insufficient')

    def test_unmarked_anomaly_separate_from_tagged_comparison(self):
        self.drive('A')
        seq,method=self.w['comparison'].pop()
        result=self.analyze()
        summary=result['registerComparison']
        self.assertEqual(summary['hits'],[])
        self.assertEqual(summary['outsideComparison'],[dict(seq=seq,stroke=2)])
        self.assertIn('比較範圍外讀到 26844',' '.join(result['notes']))
        self.assertNotIn('未見 26844',' '.join(result['notes']))


class Transport082(TestCase):
    def setUp(self):
        self.link=dict(port='COM4',address=128,baudrate=9600)
        self.query=modbus.read_request(128,7,2).hex(' ').upper()
        self.tx=dict(operation='exchange',address=128,function=3,register=7,count=2,
                     port='COM4',txBytes=0,rxBytes=0,errorClass='ReadBudgetError')
        self.isolation=dict(port='COM4',failedRequestHex=self.query,drainedHex='00 CA FB')
        self.snap=dict(notes=[],evidence=dict(version='0.8.2',links=dict(pump=self.link)))

    def test_withheld_read_and_isolation_are_not_motion_evidence(self):
        stop=dict(operation='verify_and_stop',port='COM4',isolation=self.isolation)
        engine.transport_review(self.snap,dict(transactionTrace=[self.tx,stop]),[])
        self.assertEqual(self.snap['transportReview'],dict(withheldReads=1,isolatedBytes=3))
        self.assertNotIn('00 CA FB',str(self.snap))
        self.assertNotIn('stopAcknowledged',str(self.snap))

    def test_sent_unanswered_or_malformed_inputs_are_not_withheld(self):
        for bad in (dict(txBytes=8),dict(txBytes=False),dict(port='COM5'),dict(rxBytes=1),
                    dict(errorClass='NoResponse'),dict(function=6),dict(address=127)):
            engine.transport_review(self.snap,dict(transactionTrace=[dict(self.tx,**bad)]),[])
            self.assertNotIn('transportReview',self.snap)
        for bad in (dict(drainedHex='00 CA FB 1'),dict(drainedHex='private'),dict(drainedHex=''),
                    dict(port='COM5'),dict(failedRequestHex=self.query[:-2]+'FF')):
            stop=dict(operation='verify_and_stop',port='COM4',isolation=dict(self.isolation,**bad))
            engine.transport_review(self.snap,dict(transactionTrace=[stop]),[])
            self.assertNotIn('transportReview',self.snap)

    def test_blocked_stop_receipt_remains_manual_and_requires_both_checks(self):
        when='2026-12-22T08:15:03+00:00'
        summary=dict(state='fault',stopAttempted=True,stopAcknowledged=False,stopWritePrevented=True,
                     interruptedPort=1,endedAt=when)
        record=dict(verification='timeout-paired',stopWritePrevented=True,operatorConfirmed=True,
                    kind='recovery_verified',pumpPositionUl=0,valvePort=1,runId='run',time=when,
                    preflightRounds=6,inspectionRounds=6)
        doc=dict(summary=summary,startedAt=when,runId='run',recoveryEvents=[record])
        r=engine.verified_review(doc)
        self.assertTrue(r['stopWritePrevented'])
        self.assertNotIn('automatic',r)
        for bad in (dict(preflightRounds=5),dict(inspectionRounds=7),dict(automatic=True),dict(resumed=True),
                    dict(stopWritePrevented=False),dict(operatorConfirmed=False),dict(verification='other'),
                    dict(valvePort=8),dict(runId='wrong'),dict(connectionChanged=True)):
            self.assertIsNone(engine.verified_review(dict(doc,recoveryEvents=[dict(record,**bad)])))
        for bad in (dict(stopAttempted=False),dict(stopAcknowledged=True),dict(stopWritePrevented=False)):
            self.assertIsNone(engine.verified_review(dict(doc,summary=dict(summary,**bad))))


    def test_incident_reports_follow_real_runner_and_local_journal(self):
        from test_recovery082 import Endpoint082
        for case,ack in (('legacy',False),('budget',False),('budget',True),('partial',True),
                         ('protocol',True),('identity',False),('unsettled',False)):
            with self.subTest(case=case,ack=ack):
                harness=Endpoint082()
                try:
                    harness.setUp()
                    harness.check(kind=case,stop_ack=ack)
                    harness.unlock()
                    raw=harness.t.runner.record.read(harness.key)
                    for report in (engine.analyze(raw),engine.make_report(harness.t.root.parent)[0]):
                        self.assertEqual(report['state'],'fault')
                        self.assertNotIn('scheduleOutcome',report)
                        self.assertNotIn('autoP8HomeCount',report)
                        receipt=report['pastReview']
                        self.assertEqual(receipt['port'],1)
                        self.assertNotIn('automatic',receipt)
                        if ack:
                            self.assertNotIn('stopWritePrevented',report.get('transportReview',{}))
                            self.assertIn('已收到 STOP 回覆',report['headline'])
                        else:
                            self.assertTrue(receipt['stopWritePrevented'])
                            self.assertEqual((receipt['inspectionRounds'],receipt['preflightRounds']),(6,6))
                            self.assertTrue(report['transportReview']['stopWritePrevented'])
                            self.assertIn('未送出 STOP',report['headline'])
                        if case=='budget':
                            self.assertEqual(report['transportReview']['withheldReads'],1)
                    if ack:
                        altered=copy.deepcopy(raw)
                        stop=next(x for x in altered['summary']['wireTrace'] if x['txHex']=='80 06 00 08 00 00 16 19')
                        stop['rxHex']=''
                        self.assertNotIn('已收到 STOP 回覆',engine.analyze(altered)['headline'])
                finally:
                    harness.doCleanups()


@skipUnless(desktop.VERSION in ('0.8.3','0.8.4','0.8.5','1.0.0'),'Communication consent and events require Flow 0.8.3')
class Communication083(TestCase):
    """Run the production workflow against the in-memory COM pair only."""
    def scenario(self,branch='ack',**options):
        from test_comm083 import Scenario
        case=Scenario(self,branch=branch,**options)
        status=case.run()
        return case,case.t.runner.archive(status['runId'])

    def test_each_stroke_local_and_export_with_and_without_stop(self):
        for branch,kind in [('ack','acknowledged'),('prevented','prevented')]:
            with self.subTest(branch=branch):
                c,doc=self.scenario(branch,per_stroke=True)
                self.assertEqual(doc['summary']['state'],'completed')
                base=Path(self.enterContext(TemporaryDirectory()))
                target=base/'MicrowellFlow'
                shutil.copytree(c.t.root,target)
                export=base/'run.json'
                export.write_bytes(engine.encoded(doc))
                journal=engine.latest(base)
                old=journal.read_bytes()
                with patch.object(modbus,'_serial_factory',side_effect=AssertionError('unexpected port')):
                    for f in (export,None):
                        report,saved=engine.make_report(base,f)
                        self.assertEqual(report['autoCommResumeCount'],2)
                        self.assertEqual([(x['strokeIndex'],x['phase']) for x in report['commResumes']],
                                         [(2,'delivery'),(4,'chip_rinse')])
                        self.assertEqual(report['state'],'completed')
                        self.assertIn('自動續跑',report['headline'])
                        self.assertIn('到液量仍未核實',str(report['notes']))
                        self.assertNotIn('autoP8HomeCount',report)
                        self.assertNotIn('pastReview',report)
                        for x in report['commResumes']:
                            self.assertEqual(x['stopDisposition'],kind)
                            self.assertIs(x['volumeConfirmed'],False)
                            self.assertEqual(x['zeroChecks'],6)
                        for token in (b'projectSnapshot',b'usbPairing',b'operator',b'stopError'):
                            self.assertNotIn(token,saved.read_bytes())
                self.assertEqual(old,journal.read_bytes())
                side,=(target/'observations').glob('*.observe.json')
                self.assertNotIn('commResumes',engine.make_report(base,side)[0])

    def test_valve_silence_was_sent(self):
        _,doc=self.scenario(fault='valve')
        r=engine.analyze(doc)
        x,=r['commResumes']
        self.assertEqual((x['faultDevice'],x['errorClass']),('valve','NoResponse'))
        self.assertNotIn('valveBudget',r.get('transportReview',{}))

    def test_no_permission_or_confirmation_from_partial_rounds(self):
        for branch in (('alarm','valve','outlier','motion','missing','noecho','halt') if desktop.VERSION=='0.8.3'
                       else ('alarm','valve','position','motion','halt','reject')):
            with self.subTest(branch=branch):
                _,doc=self.scenario(branch)
                r=engine.analyze(doc)
                self.assertIn(r['state'],('fault','stopped'))
                self.assertTrue(r['commReviewFailed'])
                self.assertNotIn('autoCommResumeCount',r)
                self.assertNotIn('commResumes',r)
        _,doc=self.scenario(opt=False)
        r=engine.analyze(doc)
        self.assertEqual(r['state'],'fault')
        self.assertNotIn('commReviewFailed',r)
        self.assertNotIn('commResumes',r)

    def test_bad_six_round_evidence_or_missing_stroke_receipt(self):
        _,doc=self.scenario('prevented',per_stroke=True)
        for key,bad in [('valveTarget',8),('valvePort',2),('motion',1),('targetRaw',1),
                        ('positionRaw',False),('positionRaw',26844),('speedRaw',2),
                        ('pump',[128,4,512,256,1]),('valve',[128,4,1,256,1]),('at',doc['startedAt'])]:
            with self.subTest(field=key,value=bad):
                changed=copy.deepcopy(doc)
                first=next(x for x in changed['events'] if x.get('kind')=='automatic_comm_review')
                first['evidence']['rounds'][4][key]=bad
                r=engine.analyze(changed)
                self.assertTrue(r['commReviewIncomplete'])
                self.assertNotIn('commResumes',r)
        for defect in ('duplicate','missing','consent','short','counter','stop','volume','direction',
                       'phase','summary','role','identity','transaction','stopResult','obsolete'):
            with self.subTest(defect=defect):
                changed=copy.deepcopy(doc)
                events=changed['events']
                proof=next(x for x in events if x.get('kind')=='automatic_comm_review')
                verified=next(x for x in events if x.get('commReviewed'))
                ev=proof['evidence']
                if defect=='duplicate':events.insert(0,proof)
                if defect=='missing':events.remove(verified)
                if defect=='consent':changed['acknowledgements'].pop('autoCommResume')
                if defect=='short':ev['rounds'].pop()
                if defect=='counter':changed['summary']['autoCommResumeCount']=1
                if defect=='stop':ev['stopAcknowledged']=True
                if defect=='volume':verified['volumeConfirmed']=True
                if defect=='direction':verified['direction']='aspirate'
                if defect=='phase':ev['phase']='wash'
                if defect=='summary':changed['summary']['lastCommReview']['rounds'].pop()
                if defect=='role':ev['faultDevice']='valve'
                if defect=='identity':changed['deviceIdentities']['valve'][4]=1
                if defect=='transaction':ev['exchange']['txBytes']=0
                if defect=='stopResult':ev['stopResultAt']=ev['rounds'][3]['at']
                if defect=='obsolete':changed['appVersion']='0.8.2'
                r=engine.analyze(changed)
                self.assertNotIn('commResumes',r)
                self.assertNotIn('autoCommResumeCount',r)
                self.assertNotIn('自動續跑',r['headline'])


@skipUnless(desktop.VERSION in ('0.8.3','0.8.4','0.8.5','1.0.0'),'Requires a Flow communication review harness')
class Receipt084(TestCase):
    """Explicitly synthetic V0.8.4 metadata on top of an in-memory RTU history."""
    def fixture(self):
        from test_comm083 import Scenario
        case=Scenario(self,'ack',per_stroke=True)
        s=case.run()
        self.assertEqual(s['state'],'completed')
        doc=case.t.runner.archive(s['runId'])
        doc['appVersion']='0.8.4'
        for ev in [x['evidence'] for x in doc['events'] if x.get('kind')=='automatic_comm_review']:
            ev.pop('postStopReadback',None)
            ev.update(stopDisposition='sent_no_echo',stopWriteAttempts=1,stopAcknowledged=False,
                     stopWritePrevented=False,stopIsolated=True,stopLateEcho=True,stopError='timeout',
                     stopCommand=dict(function=6,register=8,value=0,txBytes=8,rxBytes=0,errorClass='NoResponse'),
                     reviewResetCount=1,reviewElapsedMs=1754.80,
                     reviewResets=[dict(stage='rounds',device='pump',register=7,count=2,errorClass='NoResponse',
                                        at=ev['stopResultAt'],isolated=True,discarded=5)])
        for tx in doc['summary']['wireTrace']:
            if tx['txHex']=='80 06 00 08 00 00 16 19':
                tx.update(rxHex='',result='NoResponse')
        doc['summary']['lastCommReview']=copy.deepcopy(ev)
        doc['events'][-1]['summary']=copy.deepcopy(doc['summary'])
        return doc

    def test_split_window_limits_and_legacy_compatibility(self):
        doc=self.fixture()
        for first, elapsed, accept in (
                (4459,5789,True),(4999.999,6499.998,True),(245,4999.999,True),
                (5000,5599,False),(4999.999,6499.999,False),(4999.999,6500,False),
                (4459,5959,False),(245,5000,False),(500,499.999,False),
                (False,405,False),(100,True,False),(-1,3333,False),(None,3333,False),
                (200,1200.0001,False),(200.0001,1200,False)):
            with self.subTest(first=first,elapsed=elapsed):
                x=copy.deepcopy(doc)
                x['appVersion']='0.8.5'
                for e in x['events']:
                    if e.get('kind')=='automatic_comm_review':
                        ev=e['evidence']
                        ev.update(firstRoundMs=first,reviewElapsedMs=elapsed)
                        if first is None:ev.pop('firstRoundMs')
                x['summary']['lastCommReview']=copy.deepcopy(ev)
                x['events'][-1]['summary']=copy.deepcopy(x['summary'])
                if not accept:
                    self.reject(x)
                    continue
                report=engine.analyze(x)
                self.assertEqual(report['commResumes'][0]['firstRoundMs'],first)
                self.assertAlmostEqual(report['commResumes'][0]['confirmationMs'],elapsed-first)
                if elapsed>=5000:
                    self.assertIn('1.5 秒',str(report['notes']))
                    x['appVersion']='0.8.4'
                    self.reject(x)

    def test_synthetic_no_echo_and_delayed_evidence(self):
        doc=self.fixture()
        r=engine.analyze(doc)
        self.assertEqual(r['commStopCounts'],dict(sent_no_echo=2,prevented=0,acknowledged=0))
        self.assertEqual(r['commReviewResets'],2)
        self.assertIn("6",str(r['commResumes']))
        self.assertIn("未重送",str(r['notes']))
        self.assertIn("遲到回覆",str(r['notes']))
        self.assertNotIn("stopError",str(r['commResumes']))
        self.assertNotIn('pastReview',r)
        self.assertNotIn('autoP8HomeCount',r)
        self.assertEqual([x['reviewResets'][0]['discarded'] for x in r['commResumes']],[5,5])

    def test_synthetic_invalid_attempt_or_partial_evidence_rejected(self):
        doc=self.fixture()
        for path,edits in (
                ('evidence',dict(stopIsolated=False,stopLateEcho=None,stopAcknowledged=True,
                                 stopWritePrevented=True,stopWriteAttempts=2,reviewElapsedMs=5000.1,
                                 reviewResetCount=0,reviewResets=[],stopDisposition='prevented')),
                ('stopCommand',dict(txBytes=7,rxBytes=1,function=3,register=7,value=1,errorClass='DeviceException')),
                ('reviewResets',dict(isolated=False,discarded=6,stage='post_stop',register=1,count=6,
                                     device='valve',at=doc['startedAt'],errorClass='ProtocolError'))):
            for k,v in edits.items():
                with self.subTest(field=k,path=path):
                    bad=copy.deepcopy(doc)
                    ev=next(y['evidence'] for y in bad['events'] if y.get('kind')=='automatic_comm_review')
                    section=ev if path=='evidence' else ev[path][0] if path=='reviewResets' else ev[path]
                    section[k]=v
                    self.reject(bad)
        for defect in ('late','ambiguous','echo','missing','conflict','two','short'):
            with self.subTest(defect=defect):
                bad=copy.deepcopy(doc)
                ev=next(y['evidence'] for y in bad['events'] if y.get('kind')=='automatic_comm_review')
                if defect=='late':ev['reviewResets'][0]['at']=ev['rounds'][0]['at']
                if defect=='missing':ev.pop('stopCommand')
                if defect=='ambiguous':ev['stopWriteAttempts']=True
                if defect=='short':ev['rounds'].pop()
                if defect=='conflict':
                    bad['events'].insert(0,dict(kind='automatic_zero_review',strokeIndex=2))
                if defect in ('two','echo'):
                    rows=bad['summary']['wireTrace']
                    i=next(i for i,v in enumerate(rows) if v['txHex']=='80 06 00 08 00 00 16 19')
                    if defect=='echo':rows[i].update(result='ok',rxHex=rows[i]['txHex'])
                    else:
                        rows[i+1]=dict(rows[i],seq=rows[i+1]['seq'])
                    bad['events'][-1]['summary']=copy.deepcopy(bad['summary'])
                self.reject(bad)

    def reject(self,doc):
        r=engine.analyze(doc)
        self.assertTrue(r.get('commReviewIncomplete'))
        self.assertNotIn('commResumes',r)
        self.assertNotIn('commStopCounts',r)
        self.assertNotIn('autoCommResumeCount',r)

    def test_synthetic_outlier_and_repeated_stationary_resets(self):
        doc=self.fixture()
        ev=next(y['evidence'] for y in doc['events'] if y.get('kind')=='automatic_comm_review')
        ev.update(faultDevice='pump',faultTransaction=dict(function=3,register=3,count=2,
                                                          errorClass='PositionExcursion',noReply=False),
                  exchange=dict(function=3,register=3,count=2,port='COM4',txBytes=8,rxBytes=9,reply=[26844,0]),
                  anomaly=dict(raw=26844,targetRaw=0,motion=1,speed=1))
        reset=ev['reviewResets'][0]
        reset.update(errorClass='PositionExcursion',register=3,count=2,raw=26844,targetRaw=0,motion=0,speed=1)
        r=engine.analyze(doc)
        self.assertEqual(r['commResumes'][0]['rawPosition'],26844)
        self.assertEqual(r['commResumes'][0]['reviewResets'][0]['rawPosition'],26844)
        self.assertNotIn('autoP8HomeCount',r)
        for key,bad in [('raw',9999),('targetRaw',1),('motion',1),('speed',2),('register',7)]:
            with self.subTest(key=key):
                old=reset[key]
                reset[key]=bad
                self.reject(doc)
                reset[key]=old


@skipUnless(desktop.VERSION in ('0.8.5','1.0.0'),'Flow 0.8.5 time window required')
class Continuation085(TestCase):
    def test_late_first_round_for_each_stop_disposition(self):
        from test_time085 import scenario
        for branch in ('ack','prevented','noecho'):
            with self.subTest(branch=branch):
                c=scenario(self,branch=branch,drops=(5,10,16))
                doc=c.t.runner.archive(c.status['runId'])
                report=engine.analyze(doc)
                self.assertEqual(report['state'],'completed')
                self.assertEqual(report['commReviewResets'],3)
                success,=report['commResumes']
                self.assertEqual([x['discarded'] for x in success['reviewResets']],[4,4,5])
                self.assertTrue(4000<success['firstRoundMs']<5000<success['reviewElapsedMs']<6500)
                self.assertLess(success['confirmationMs'],1500)
                self.assertEqual(success['zeroChecks'],6)
                self.assertIs(success['volumeConfirmed'],False)
                self.assertIn("1.5 秒",str(report['notes']))
                base=Path(self.enterContext(TemporaryDirectory()))
                shutil.copytree(c.t.root,base/'MicrowellFlow')
                local,_=engine.make_report(base)
                self.assertEqual(local['commResumes'],report['commResumes'])

    def test_extended_window_failed_confirmation_never_counts(self):
        from test_time085 import scenario
        for conflict in ('alarm','cancel','wrong','motion'):
            with self.subTest(conflict=conflict):
                c=scenario(self,drops=(5,10,16),conflict=conflict)
                doc=c.t.runner.archive(c.status['runId'])
                report=engine.analyze(doc)
                self.assertIn(report['state'],('fault','stopped'))
                self.assertIn('commReviewFailed',report)
                self.assertNotIn('commResumes',report)
                self.assertNotIn('autoCommResumeCount',report)


    def test_automatic_waste_distinguishes_valve_selection_and_home(self):
        from test_p1waste085 import simulate
        for mode in ('home','zero','both','sixth','late_zero'):
            with self.subTest(mode=mode):
                t,status,doc=simulate(self,mode)
                self.assertEqual(status['state'],'completed')
                base=Path(self.enterContext(TemporaryDirectory()))
                shutil.copytree(t.root,base/'MicrowellFlow')
                export=base/'run.json'
                export.write_bytes(engine.encoded(doc))
                previous=None
                with patch.object(modbus,'_serial_factory',side_effect=AssertionError('unexpected port')):
                    for path in (None,export):
                        report,dest=engine.make_report(base,path)
                        n=1+int(mode=='both')
                        self.assertEqual(report['autoP1WasteCount'],n)
                        self.assertEqual(report['p1WasteHomeCount'],0 if mode in ('zero','late_zero') else n)
                        self.assertEqual(report['zeroReviewCounts']['level2'],n)
                        self.assertNotIn('autoP8HomeCount',report)
                        self.assertNotIn('autoCommResumeCount',report)
                        self.assertNotIn('pastReview',report)
                        self.assertIn('到液量待核實',report['headline'])
                        rows=report['p1WasteRecoveries']
                        self.assertEqual([x['phase'] for x in rows],['delivery','chip_rinse'][:n])
                        for row in rows:
                            self.assertEqual((row['fromPort'],row['toPort'],row['zeroChecks']),(1,8,6))
                            self.assertIs(row['homeSent'],mode not in ('zero','late_zero'))
                            self.assertIs(row['volumeConfirmed'],False)
                            self.assertEqual(row['reviewResetCount'],int(mode=='sixth'))
                        if previous is not None:
                            self.assertEqual(previous,rows)
                        previous=rows
                        self.assertFalse(any(key in dest.read_bytes() for key in
                                   (b'projectSnapshot',b'operator',b'usbPairing',b'homeCommand',b'valveCommand')))
                manifest=engine.latest(base).with_suffix('.manifest.json')
                manifest.unlink()
                bad,_=engine.make_report(base)
                self.assertTrue(bad['p1WasteEvidenceIncomplete'])
                self.assertNotIn('autoP1WasteCount',bad)

    def test_unstable_zero_during_selection_prevents_a_home(self):
        from test_p1waste085 import simulate
        def transient(t,c,port,reg,req,out):
            if t.switches and t.valve[1]==8 and port=='COM4' and reg==3:
                # 0 during selection, a stationary 26844 at arrival with
                # matching singles, then six fresh complete zero groups.
                if len(t.checks)==1 or len(t.checks)>=4:
                    t.pump[3]=0
                    return modbus.frame(bytes.fromhex('80 03 04 00 00 00 00'))
                t.pump[3]=26844
                if req[5]==2:
                    return modbus.frame(bytes.fromhex('80 03 04 68 DC 00 00'))
            return out
        t,s,doc=simulate(self,modify=transient)
        self.assertEqual(s['state'],'completed')
        self.assertEqual(t.homes,[])
        report=engine.analyze(doc)
        r,=report['p1WasteRecoveries']
        self.assertIs(r['arrivalZeroObserved'],True)
        self.assertEqual(report['p1WasteHomeCount'],0)
        self.assertEqual(r['zeroChecks'],6)
        w=next(e['evidence']['p1Waste'] for e in doc['events'] if e.get('kind')=='automatic_zero_review')
        self.assertEqual(w['arrival']['raw'],26844)
        w['arrivalZeroObserved']=False
        self.assertTrue(engine.analyze(doc)['p1WasteEvidenceIncomplete'])

    def test_silence_after_switch_and_home_is_not_an_extra_write(self):
        from test_p1waste085 import simulate
        hit=[]
        def gaps(t,c,port,reg,req,out):
            if t.switches and not hit and port=='COM5' and reg==27:
                hit.append('valve')
                return b''
            if t.homes and len(hit)==1 and port=='COM4' and reg==27:
                hit.append('pump')
                return b''
            return out
        t,s,doc=simulate(self,modify=gaps)
        self.assertEqual(s['state'],'completed')
        report=engine.analyze(doc)
        r,=report['p1WasteRecoveries']
        self.assertEqual(hit,['valve','pump'])
        self.assertEqual((r['selectionGaps'],r['homeGaps']),(1,1))
        self.assertEqual(report['p1WasteHomeCount'],1)
        w=next(e['evidence']['p1Waste'] for e in doc['events'] if e.get('kind')=='automatic_zero_review')
        w['selectionGaps'][0]['isolated']=False
        self.assertTrue(engine.analyze(doc)['p1WasteEvidenceIncomplete'])

    def test_pending_or_unsigned_never_counts_as_waste(self):
        from test_p1waste085 import simulate
        for mode in ('early_zero','home_lost','switch_wrong','cancel_switch','lost_after','post_alarm','cancel_home','stop_lost'):
            with self.subTest(mode=mode):
                t,s,doc=simulate(self,mode)
                summary=engine.analyze(doc)
                base=Path(self.enterContext(TemporaryDirectory()))
                shutil.copytree(t.root,base/'MicrowellFlow')
                local,_=engine.make_report(base)
                for report in summary,local:
                    self.assertNotIn('autoP8HomeCount',report)
                    self.assertNotIn('autoP1WasteCount',report)
                    self.assertNotIn('p1WasteRecoveries',report)
                    self.assertNotIn('autoP8HomeUnconfirmed',report)
                    if mode in ('home_lost','lost_after','post_alarm','cancel_home'):
                        self.assertTrue(report['p1WasteHomeUnconfirmed'])
                    if mode in ('switch_wrong','cancel_switch'):
                        self.assertTrue(report['p1WasteUnconfirmed'])
        t,s,doc=simulate(self,'home',allowed=False)
        self.assertNotIn('autoP1WasteCount',engine.analyze(doc))
        t,s,doc=simulate(self,'home',comm=False)
        self.assertEqual(engine.analyze(doc)['autoP1WasteCount'],1)

    def test_p1_bad_or_stale_receipts_do_not_promote_recovery(self):
        from test_p1waste085 import simulate
        _,_,doc=simulate(self,'home')
        for fault in ('consent','role','missing','repeat','level','origin','units','stop','wrongport','event',
                      'atwrite','intent','pre','service','sixth','duplicate','timing','home','valve','end',
                      'goals','next','count','phase','alarm','id','record','store','wiring','volume','version'):
            with self.subTest(fault=fault):
                x=copy.deepcopy(doc)
                rows=x['events']
                # Keep the independent last line in sync for tests which
                # deliberately change the terminal summary.
                ev=next(e for e in rows if e.get('kind')=='automatic_zero_review')
                w=ev['evidence']['p1Waste']
                i=rows.index(ev)
                stroke=rows[i+1]
                if fault=='consent':x['acknowledgements'].pop('autoP1WasteRecovery')
                if fault=='role':x['projectSnapshot']['ports'][7]['role']='wash'
                if fault=='missing':rows.pop(i-1)
                if fault=='repeat':rows.insert(i,rows[i-1])
                if fault=='level':ev['level']=1
                if fault=='origin':w['fromPort']=2
                if fault=='units':stroke['flowUlMin']=120
                if fault=='stop':ev['evidence']['stopAcknowledged']=False
                if fault=='wrongport':w['rounds'][0]['valvePort']=1
                if fault=='event':rows[i-1]['strokeIndex']=3
                if fault=='atwrite':w['atWrite']['raw']=0
                if fault=='intent':w['homeSent']=False
                if fault=='pre':w['before'][2]['motion']=1
                if fault=='service':rows[i-1]['serviceId']='x'
                if fault=='sixth':w['rounds'].pop()
                if fault=='duplicate':w['rounds'][3]=w['rounds'][2]
                if fault=='timing':w['firstRoundMs']=5000
                if fault=='home':w['homeCommand']['rxBytes']=0
                if fault=='valve':w['valveCommand']['requestedValue']=1
                if fault=='end':stroke['endPort']=1
                if fault=='goals':w['rounds'][1]['targetRaw']=1
                if fault=='next':rows.pop(i+1)
                if fault=='count':x['summary']['autoP1WasteCount']=0
                if fault=='phase':ev['phase']='wash'
                if fault=='alarm':w['rounds'][4]['pumpAlarm']=1
                if fault=='id':w['rounds'][1]['pump'][2]=1
                if fault=='record':w['arrivalZeroObserved']=True
                if fault=='store':x['archiveState']='incomplete'
                if fault=='wiring':x['deviceIdentities']['pump'][2]=1
                if fault=='volume':stroke['volumeConfirmed']=True
                if fault=='version':x['appVersion']='0.8.4'
                rows[-1]['summary']=copy.deepcopy(x['summary'])
                report=engine.analyze(x)
                if fault!='version':
                    self.assertTrue(report.get('p1WasteEvidenceIncomplete'))
                self.assertNotIn('autoP1WasteCount',report)
                self.assertNotIn('p1WasteRecoveries',report)
                self.assertNotIn('autoP8HomeCount',report)

    def test_waste_boundary_retry_requires_confirmed_p8(self):
        from test_p1waste085 import simulate
        _,_,doc=simulate(self)
        mark=next(e for e in doc['events'] if e.get('p1WasteReviewed'))
        x=dict(strokeIndex=mark['strokeIndex'],stepId=mark['stepId'],portId=8,device='pump',register=3,
               count=2,isolated=True,lateBytes=0,result='verified',at=mark['time'])
        for port in (8,1):
            doc['summary']['boundaryReadRetries']=[dict(x,portId=port)]
            doc['events'][-1]['summary']=copy.deepcopy(doc['summary'])
            report=engine.analyze(doc)
            self.assertEqual('boundaryReadRetries' in report,port==8)
            self.assertEqual('boundaryEvidenceIncomplete' in report,port!=8)


@skipUnless(desktop.VERSION in ('0.8.4','0.8.5','1.0.0'),'Requires Flow 0.8.4 automatic communication review')
class Communication084(TestCase):
    """The actual runner uses an in-memory serial factory, no physical I/O."""
    def scenario(self,branch,**kwargs):
        from test_comm083 import Scenario
        c=Scenario(self,branch,**kwargs)
        s=c.run()
        return c,c.t.runner.archive(s['runId'])

    def test_no_echo_repeated_across_strokes_local_export_and_controls(self):
        c,doc=self.scenario('noecho',per_stroke=True)
        self.assertEqual(doc['summary']['state'],'completed')
        base=Path(self.enterContext(TemporaryDirectory()))
        target=base/'MicrowellFlow'
        shutil.copytree(c.t.root,target)
        export=base/'run.json'
        export.write_bytes(engine.encoded(doc))
        journal=engine.latest(base)
        old=journal.read_bytes()
        with patch.object(modbus,'_serial_factory',side_effect=AssertionError('unexpected port')):
            for f in (None,export):
                r,path=engine.make_report(base,f)
                self.assertEqual(r['commStopCounts'],dict(acknowledged=0,prevented=0,sent_no_echo=2))
                self.assertEqual(r['commReviewResets'],0)
                self.assertEqual([x['strokeIndex'] for x in r['commResumes']],[2,4])
                self.assertEqual([x['stopWriteAttempts'] for x in r['commResumes']],[1,1])
                self.assertTrue(all(x['stopIsolated'] and x['zeroChecks']==6 for x in r['commResumes']))
                self.assertIn('未重送',str(r['notes']))
                self.assertFalse(any(k in path.read_bytes() for k in (b'stopError',b'projectSnapshot',b'operator',b'usbPairing')))
        self.assertEqual(journal.read_bytes(),old)
        seal=journal.with_suffix('.manifest.json')
        manifest=engine.parse(seal.read_bytes())
        manifest['eventCount']-=1
        seal.write_bytes(engine.encoded(manifest))
        r,_=engine.make_report(base)
        self.assertTrue(r['commReviewIncomplete'])
        self.assertNotIn('commResumes',r)

    def test_fresh_six_after_recurrent_silence_or_stationary_outlier(self):
        for branch in ('missing','delay','outlier'):
            for trip in (1,6):
                with self.subTest(branch=branch,trip=trip):
                    c,doc=self.scenario(branch,trip=trip)
                    self.assertEqual(doc['summary']['state'],'completed')
                    r=engine.analyze(doc)
                    self.assertEqual(r['commReviewResets'],1)
                    item,=r['commResumes']
                    self.assertEqual(item['reviewResetCount'],1)
                    self.assertEqual(item['zeroChecks'],6)
                    self.assertLessEqual(item['reviewElapsedMs'],5000)
                    reset,=item['reviewResets']
                    self.assertEqual(reset['discarded'],trip-1)
                    if branch=='outlier':
                        self.assertEqual(reset['rawPosition'],26844)
                    self.assertIn('重新計數',str(r['notes']))
                    self.assertNotIn('autoP8HomeCount',r)
                    base=Path(self.enterContext(TemporaryDirectory()))
                    shutil.copytree(c.t.root,base/'MicrowellFlow')
                    local,_=engine.make_report(base)
                    self.assertEqual(local['commResumes'],r['commResumes'])

    def test_outlier_fallback_full_command_or_new_six_both_ports(self):
        from test_comm084 import outlier
        for mode in ('post','group','noecho','level1-noecho'):
            for port in (1,8):
                with self.subTest(mode=mode,port=port):
                    _,doc=outlier(self,mode,port=port,trip=2)
                    r=engine.analyze(doc)
                    row,=r['commResumes']
                    self.assertEqual((row['port'],row['rawPosition'],row['zeroChecks']),(port,26844,6))
                    self.assertEqual(row['stopWriteAttempts'],1)
                    self.assertNotIn('autoP8HomeCount',r)
                    if 'noecho' in mode:
                        self.assertEqual(row['stopDisposition'],'sent_no_echo')
                    else:
                        self.assertEqual(row['reviewResets'][0]['stage'],'post_stop')

    def test_boundary_counts_separate_from_six_checks(self):
        from test_boundary084 import IdleBoundary
        for mode in ('plain','noecho'):
            with self.subTest(mode=mode):
                case=IdleBoundary()
                self.addCleanup(case.doCleanups)
                c,s,_=case.exercise(mode,('COM5',1))
                doc=c.t.runner.archive(s['runId'])
                r=engine.analyze(doc)
                row,=r['boundaryReadRetries']
                self.assertEqual((row['device'],row['strokeIndex']),('valve',2))
                self.assertEqual(r.get('autoCommResumeCount',0),int(mode=='noecho'))
                base=Path(self.enterContext(TemporaryDirectory()))
                shutil.copytree(c.t.root,base/'MicrowellFlow')
                local,_=engine.make_report(base)
                self.assertEqual(local['boundaryReadRetries'],r['boundaryReadRetries'])
                doc['summary']['boundaryReadRetries'][0]['isolated']=False
                doc['events'][-1]['summary']=copy.deepcopy(doc['summary'])
                result=engine.analyze(doc)
                self.assertNotIn('boundaryReadRetries',result)
                self.assertTrue(result['boundaryEvidenceIncomplete'])

    def test_previously_resumed_stroke_does_not_hide_final_no_echo_failure(self):
        from test_comm083 import Scenario
        c=Scenario(self,'noecho',per_stroke=True)
        original=c.respond
        def respond(port,reg,tx,a):
            if c.proving and c.targets==2 and port=='COM5' and reg==27:
                return modbus.frame(a[:-4]+bytes([0,1]))
            return original(port,reg,tx,a)
        c.t.rig.filter=respond
        s=c.run()
        doc=c.t.runner.archive(s['runId'])
        r=engine.analyze(doc)
        self.assertEqual(r['state'],'fault')
        self.assertTrue(r['commReviewFailed'])
        self.assertEqual(r['autoCommResumeCount'],1)
        self.assertEqual(r['commResumes'][0]['strokeIndex'],2)
        self.assertEqual(r['transportReview']['stopDisposition'],'sent_no_echo')
        self.assertNotIn('排程已完成',r['headline'])
        base=Path(self.enterContext(TemporaryDirectory()))
        shutil.copytree(c.t.root,base/'MicrowellFlow')
        local,_=engine.make_report(base)
        self.assertEqual(local['commResumes'],r['commResumes'])
        self.assertEqual(local['transportReview'],r['transportReview'])


class Production078(TestCase):
    def test_paired_timeout_and_repeat_silence(self):
        for reg in (3,7):
            for repeat in (False,True):
                with self.subTest(register=reg,repeat=repeat):
                    rig=zero.FastZero()
                    self.addCleanup(rig.doCleanups)
                    rig.setUp()
                    rig.latency=.022
                    lost=[]
                    def miss(port,register,index,reply):
                        if (not lost and (port,register,index)==('COM4',reg,5)
                                or repeat and len(lost)==1 and (port,register)==('COM4',4)):
                            lost.append(register)
                            return b''
                        return reply
                    rig.on_query=miss
                    state='fault' if repeat else 'completed'
                    rig.drive([(3,0,1),(2,0,1),(1,0,1),zero.MOVING,zero.MOVING,
                               zero.REST,zero.REST],state=state)
                    side,=(rig.t.root/'observations').glob('*.observe.json')
                    docs=(engine.read_source(side),rig.t.runner.record.read(rig.t.runner.status['runId']))
                    for doc in docs:
                        report=engine.analyze(doc)
                        self.assertEqual((report['flow'],report['state']),(desktop.VERSION,state))
                        self.assertEqual(report['registerComparison']['byMethod']['B']['marked'],0)
                        self.assertNotIn('比較資料不足',str(report['notes']))
                        self.assertEqual('STOP 前幫浦讀取逾時' in report['headline'],repeat)
                        final=report['findings'][-1]
                        self.assertEqual(bool(final['stopEcho']),repeat)
                        self.assertEqual('silentBeforeStop' in final,repeat)
                        if repeat or doc['format']=='microwell-observation':
                            self.assertEqual([(x['register'],x['count']) for x in final['silentReads']],
                                             [(reg,2)]+([(4,1)] if repeat else []))


class Auto072(TestCase):
    def test_stop_inside_completed_program(self):
        import test_loop072
        c=test_loop072.Loop()
        self.addCleanup(c.doCleanups)
        c.setUp()
        c.test_next_stroke_normal()
        uid=c.t.runner.status["runId"]
        p,=(c.t.root/"statistics").glob("*.stats.json")
        d=trend.read_stats(p,uid)
        self.assertEqual(d["state"],"completed")
        self.assertTrue(d["strokes"][1]["postStopZero"])
        obs,=(c.t.root/"observations").glob("*.observe.json")
        r=engine.analyze(json.loads(obs.read_bytes()))
        self.assertEqual(r["findings"][1]["anomaly"]["position"],26844)
        self.assertTrue(r["findings"][1]["stopEcho"])


class Auto073(TestCase):
    """Local summaries cover the whole run; comparison packets have a retention limit."""
    def replay(self, levels):
        import test_loop073
        rig=test_loop073.PerDispense()
        self.addCleanup(rig.doCleanups)
        rig.setUp()
        rig.play(list(levels))
        t=rig.t
        self.base=Path(self.enterContext(TemporaryDirectory()))
        target=self.base/'MicrowellFlow'
        shutil.copytree(t.root,target)
        self.statsFile,=(target/'statistics').glob('*.stats.json')
        self.side,=(target/'observations').glob('*.observe.json')
        self.archive=rig.archive
        self.assertEqual(self.archive['archiveState'],'complete')
        with patch.object(modbus,'_serial_factory',side_effect=AssertionError('unexpected port')) as port:
            report,path=engine.make_report(self.base)
            summary,_=trend.export(self.base)
            port.assert_not_called()
        self.assertEqual(report,engine.parse(path.read_bytes()))
        self.assertEqual(report['zeroReviewCounts'],dict(level1=levels.count(1),level2=levels.count(2)))
        self.assertEqual(summary['invalid'],0)
        return report,summary['total']

    def test_two_midrun_stops_and_both_levels(self):
        report,stats=self.replay((1,2,2,1))
        self.assertEqual(report['flow'],desktop.VERSION)
        self.assertEqual(report['registerComparison']['byMethod']['B']['marked'],0)
        self.assertNotIn('比較資料不足',str(report['notes']))
        self.assertIn('26844',report['headline'])
        self.assertEqual((stats['runs'],stats['attempts'],stats['confirmed'],stats['hitStrokes']),(1,8,8,4))
        self.assertEqual(stats['after26844']['verifiedZero'],2)
        self.assertEqual(stats['after26844']['noStop'],2)
        self.assertEqual([r['index'] for r in report['findings'] if r['stopEcho']],[4,6])
        self.assertEqual([h['stroke'] for h in report['registerComparison']['hits']],[2,4,6,8])
        self.assertFalse(report['additionalStops'])
        self.assertNotIn('pastReview',report)
        self.assertEqual(engine.analyze(self.archive)['zeroReviewCounts'],report['zeroReviewCounts'])
        self.assertNotIn('zeroReviewCounts',engine.analyze(engine.read_source(self.side)))

    def test_full_run_totals_outlive_wire_windows(self):
        report,stats=self.replay((2,)+(0,)*23+(2,))
        self.assertEqual(len(report['findings']),48)
        self.assertEqual([r['index'] for r in report['findings'] if r['stopEcho']],[50])
        self.assertEqual((stats['toZero']['hitStrokes'],stats['toZero']['incidenceDenominator']),(2,25))
        self.assertEqual((stats['after26844']['verifiedZero'],stats['after26844']['stops']),(2,2))
        self.assertEqual(len(report['registerComparison']['hits']),1)

    def test_archive_suffix_never_mixes_two_stops(self):
        report,_=self.replay((2,2))
        pairs=list(zip(report['evidence']['windows'][1::2],report['findings'][1::2]))
        # Select two short, ordered fragments from captured replies. The
        # generated suffix has a gap, so no timing inference is permitted.
        rows=[]
        for window,finding in pairs:
            for raw in window['head']+window['tail']:
                if window['writes'][1]<=raw['seq']<=finding['stopSeq']+9:
                    rows.append({key:v for key,v in raw.items() if key!='us'})
        self.archive['summary']['wireTrace']=rows
        findings=engine.analyze(self.archive)['findings']
        self.assertEqual([f['stopSeq'] for f in findings],[f['stopSeq'] for _,f in pairs])
        for result,(_,ref) in zip(findings,pairs):
            self.assertEqual(result['anomaly']['seq'],ref['anomaly']['seq'])
            self.assertEqual(result['postStop'],ref['postStop'][:1])
            self.assertNotIn('zeroTiming',result)

    def test_invalid_review_totals_never_forwarded(self):
        doc=dict(format='microwell-run-archive',appVersion='0.7.3',summary=dict(strokeIndex=10))
        for value in (dict(level1=True,level2=2),dict(level1=1,level2=10),
                      dict(level1=-1,level2=1),dict(level1=1,level2=2,operator='private')):
            doc['summary']['zeroReviewCounts']=value
            self.assertIsNone(engine.review_counts(doc))
        doc['summary']['zeroReviewCounts']=dict(level1=1,level2=1)
        self.assertIsNone(engine.review_counts(doc,8))
        self.assertIsNone(engine.review_counts(dict(doc,appVersion='0.7.2')))

    def test_reject_midrun_stop_without_post_stop_zero(self):
        self.replay((2,0))
        doc=engine.parse(self.statsFile.read_bytes())
        data=doc['payload']
        data['strokes'][1]['postStopZero']=None
        doc['sha256']=sha256(engine.encoded(data)).hexdigest()
        self.statsFile.write_bytes(engine.encoded(doc))
        with self.assertRaises(ValueError):
            trend.read_stats(self.statsFile,data['runId'])


class P1ReadOnly712(TestCase):
    def drive(self, *, opt_in=False, persistent=False):
        import test_loop073
        rig=test_loop073.PerDispense()
        self.addCleanup(rig.doCleanups)
        rig.setUp()
        t=rig.t
        t.acks['autoP8Home']=opt_in
        rig.script=[2]
        t.project['steps']=[dose.infusion()]
        def inject(i,n):
            if persistent or n in (1,2,9):
                t.pump[3]=26844
        rig.inject=inject
        status=t.execute(state='fault' if persistent else 'completed')
        writes=[(port,reg,val) for port,reg,val in t.commands]
        self.assertEqual(writes[-1],('COM4',8,0))
        self.assertEqual(writes.count(('COM4',8,0)),1)
        self.assertNotIn(('COM4',4,65535),writes)
        doc=t.runner.record.read(status['runId'])
        root=Path(self.enterContext(TemporaryDirectory()))
        shutil.copytree(t.root,root/'MicrowellFlow')
        with patch.object(modbus,'_serial_factory',side_effect=AssertionError('unexpected port')):
            local,_=engine.make_report(root)
            arc=engine.analyze(doc)
            side,=(t.root/'observations').glob('*.observe.json')
            self.assertNotIn('autoP1Monitoring',engine.analyze(engine.read_source(side)))
        self.assertEqual(local.get('autoP1Monitoring'),arc.get('autoP1Monitoring'))
        self.assertEqual(local.get('p1MonitoringUnconfirmed'),arc.get('p1MonitoringUnconfirmed'))
        self.assertNotIn('autoP8HomeCount',local)
        self.assertNotIn('autoP8Monitoring',arc)
        return doc,arc

    def test_p1_six_new_checks_without_home_permission(self):
        for opt in (False,True):
            doc,report=self.drive(opt_in=opt)
            lane,=report['autoP1Monitoring']
            self.assertEqual({k:v for k,v in lane.items() if k!='verification'},
                dict(port=1,phase='delivery',strokeIndex=2,windowMs=5000,
                     verificationMs=1500,observations=3,resets=3,zeroChecks=6))
            self.assertEqual(lane['verification']['phase'],'original')
            self.assertLess(lane['verification']['elapsedMs'],1500)
            self.assertEqual(report['zeroReviewCounts'],dict(level1=0,level2=1))
            self.assertNotIn('autoP1Monitoring',engine.analyze(dict(doc,appVersion='0.7.11')))

    def test_p1_holds_on_persistence(self):
        _,report=self.drive(persistent=True)
        self.assertNotIn('autoP1Monitoring',report)
        self.assertEqual(report['p1MonitoringUnconfirmed']['strokeIndex'],2)
        self.assertTrue(0<report['p1MonitoringUnconfirmed']['observations']<=64)
        self.assertEqual(report['state'],'fault')

    def test_p1_and_p8_receipts_do_not_share_confirmation(self):
        import test_loop073
        rig=test_loop073.PerDispense()
        self.addCleanup(rig.doCleanups)
        rig.setUp()
        rig.t.acks['autoP8Home']=True
        rig.inject=lambda i,n: rig.t.pump.update({3:26844}) if n in (1,2) else None
        rig.play([2,2],[dose.infusion(),dose.wash()])
        report=engine.analyze(rig.archive)
        self.assertEqual(report['zeroReviewCounts'],dict(level1=0,level2=2))
        self.assertEqual([item['strokeIndex'] for item in report['autoP1Monitoring']],[2])
        self.assertEqual([item['strokeIndex'] for item in report['autoP8Monitoring']],[4])
        self.assertNotIn('autoP8HomeCount',report)

    def test_p1_with_incomplete_or_inconsistent_data(self):
        original,_=self.drive()
        for key in ('port','valve','speed','motion','zero','late','count','duplicate','home','origin',
                    'wrongVersion','short','goal','observations','end','prefix','step','active'):
            with self.subTest(key=key):
                doc=copy.deepcopy(original)
                row=next(x for x in doc['events'] if x.get('kind')=='automatic_zero_review')
                flow=row['evidence']
                final=flow['finalReview']['readings']
                if key=='port': row['portId']=8
                elif key=='valve': final[1]['valveTarget']=8
                elif key=='speed': final[2]['speed']=2
                elif key=='motion': final[2]['motion']=1
                elif key=='zero': final[1]['raw']=26844
                elif key=='late': flow['anomaly']['p1Endpoint']['ageMs']=501
                elif key=='count': flow['p1Monitoring']['windowMs']=5001
                elif key=='duplicate': doc['events'].append(row)
                elif key=='home': doc['events'].append(dict(kind='automatic_p8_home',strokeIndex=2))
                elif key=='origin': row['phase']='conditioning'
                elif key=='wrongVersion': doc['appVersion']='0.7.11'
                elif key=='short': flow['anomaly']['movingAtTargetSamples']=1
                elif key=='goal': flow['anomaly']['p1Endpoint']['targetUl']=1
                elif key=='observations': flow['p1Monitoring']['observations']=65
                elif key=='end': final.pop()
                elif key=='prefix': flow['firstChipMismatch']['last']['motion']=1
                elif key=='step': row['stepId']='other'
                elif key=='active': flow['postStopReadback']['reportedStopped']=False
                self.assertNotIn('autoP1Monitoring',engine.analyze(doc))


class PortReadOnly713(TestCase):
    def drive(self,port,phase,*,persist=False,consent=False,retry=0,again=False):
        import test_loop073
        rig=test_loop073.PerDispense()
        self.addCleanup(rig.doCleanups)
        rig.setUp()
        t=rig.t
        t.acks['autoP8Home']=consent
        rig.script=[2]
        ports=t.project['ports']
        origin=1 if phase in ('delivery','chip_rinse') else 8
        a,b=ports[origin-1],ports[port-1]
        a['role'],b['role']=b['role'],a['role']
        if phase=='delivery':
            step=dict(dose.infusion(),chipPort=port,sourcePort=3 if port==2 else 2)
        elif phase=='chip_rinse':
            step=dose.wash(chip=True)
        elif phase=='conditioning':
            step=dict(dose.infusion(),conditioningUl=20,conditioningCycles=1,wastePort=port)
            rig.script.append(0)
        else:
            step=dict(dose.wash(),wastePort=port,washPort=8 if port==7 else 7)
        t.project['steps']=[step]
        def trigger(i,n):
            # Simulated RTU latency puts the next paired read beyond the
            # wait deadline, while preserving all per-sample time limits.
            if retry and n==62:
                t.t+=.32
            if persist or n<61 or (retry and (n==61+retry or (again and n==62+retry))):
                t.pump[3]=26844
        rig.inject=trigger
        state=t.execute(state='fault' if persist or again else 'completed')
        self.assertEqual(t.commands.count(('COM4',8,0)),1)
        self.assertNotIn(('COM4',4,65535),t.commands)
        doc=t.runner.record.read(state['runId'])
        root=Path(self.enterContext(TemporaryDirectory()))
        shutil.copytree(t.root,root/'MicrowellFlow')
        with patch.object(modbus,'_serial_factory',side_effect=AssertionError('unexpected port')):
            report=engine.analyze(doc)
            local,_=engine.make_report(root)
            side,=(t.root/'observations').glob('*.observe.json')
            isolated=engine.analyze(engine.read_source(side))
        for name in ('scheduleOutcome','autoP1Monitoring','autoPortMonitoring','portMonitoringUnconfirmed',
                     'autoP8Monitoring','autoP8HomeCount'):
            self.assertEqual(local.get(name),report.get(name))
            self.assertNotIn(name,isolated)
        self.assertNotIn('autoP8HomeCount',report)
        if not (consent and port==8 and phase in ('wash','conditioning')):
            self.assertNotIn('autoP8Monitoring',report)
        self.base=root
        return doc,report

    def test_end_label_retains_fault_and_separates_equipment(self):
        for port,phase in ((1,'delivery'),(4,'wash'),(8,'wash')):
            with self.subTest(port=port):
                doc,r=self.drive(port,phase,persist=True)
                self.assertEqual(r['scheduleOutcome'],'ended_unverified')
                self.assertEqual(r['headline'],'排程已結束，末次排液量待核實')
                self.assertEqual(r['state'],'fault')
                self.assertNotIn('pastReview',r)
                self.assertNotIn('autoP8HomeCount',r)
                self.assertNotIn('仍列中斷',' '.join(r['notes']))
                self.assertIn('排液結果分開處理',' '.join(r['notes']))
                seal,=(self.base/'MicrowellFlow'/'runs').glob('*.progress.json')
                seal.write_bytes(b'{}')
                damaged,_=engine.make_report(self.base)
                self.assertNotIn('scheduleOutcome',damaged)
                self.assertEqual(damaged['state'],'fault')

    def test_unsupported_or_inconsistent_end_notice_not_promoted(self):
        original,_=self.drive(1,'delivery',persist=True)
        for name in ('header','legacy','state','later','mismatch','active','missing','bad_crc','alarm'):
            with self.subTest(name=name):
                doc=copy.deepcopy(original)
                s=doc['summary']
                if name=='header':doc['archiveState']='complete'
                elif name=='legacy':doc['appVersion']='0.7.14'
                elif name=='state':s['scheduleOutcome']='completed'
                elif name=='later':doc['projectSnapshot']['steps'].append({'id':'extra'})
                elif name=='mismatch':doc['events'][-1]['interrupted']=False
                elif name=='active':s['postStopReadback']['pumpMotion']=1
                elif name=='missing':del s['scheduleOutcome']
                elif name=='bad_crc':
                    x=s['wireTrace'][-1]
                    x['rxHex']=x['rxHex'][:-2]+('01' if x['rxHex'][-2:]=='00' else '00')
                elif name=='alarm':s['postStopWarning']='unverified'
                if name!='mismatch':doc['events'][-1]['summary']=s
                r=engine.analyze(doc)
                self.assertNotIn('scheduleOutcome',r)
                self.assertEqual(r['state'],'fault')

    def startup_receipt(self):
        from datetime import timedelta
        doc,_=self.drive(1,'delivery',persist=True)
        s=doc['summary']
        at=engine.stamp(s['endedAt'])
        ids=doc['deviceIdentities']
        rounds=[dict(at=(at+timedelta(seconds=n)).isoformat(),pump=list(ids['pump']),valve=list(ids['valve']),
                     valvePort=1,valveTarget=1,positionRaw=0,targetRaw=0,motion=0,speedRaw=1,
                     singles=[0,0,1,0]) for n in range(1,7)]
        entry=dict(runId=doc['runId'],kind='recovery_verified',time=(at+timedelta(seconds=7)).isoformat(),
                   operatorConfirmed=False,physicalStopConfirmed=False,automatic=True,deviceWrites=0,
                   pumpPositionUl=0,valvePort=1,verification='startup-readonly-6',samples=6,
                   volumeConfirmed=False,rounds=rounds,appVersion=desktop.VERSION,wiring='isolated',resumed=False,
                   originalAvailable=True,connectionChanged=False,changeConfirmed=False)
        doc['recoveryEvents']=[entry]
        return doc,entry

    def test_startup_six_read_only_receipt_archive_and_local(self):
        doc,r=self.startup_receipt()
        from hashlib import sha256
        raw=(json.dumps(r,ensure_ascii=False)+'\n').encode('utf8')
        path=engine.latest(self.base).with_suffix('.recovery.jsonl')
        path.write_bytes((json.dumps(dict(entry=r,sha256=sha256(raw).hexdigest()),separators=(",",":"))+"\n").encode())
        reports=[engine.analyze(dict(doc,appVersion=ver,recoveryEvents=[dict(r,appVersion=rev)]))
                 for ver in ('0.8.0','0.8.1','0.8.2','0.8.3','0.8.4','0.8.5','1.0.0') for rev in ('0.8.1','0.8.2','0.8.3','0.8.4','0.8.5','1.0.0') if rev>=ver]
        reports.append(engine.make_report(self.base)[0])
        for got in reports:
            self.assertTrue(got['pastReview']['automatic'])
            self.assertEqual(got['pastReview']['samples'],6)
            self.assertFalse(got['pastReview']['physicalStopConfirmed'])
            self.assertIn('啟動唯讀核對 6／6',' '.join(got['notes']))
            self.assertEqual(got['scheduleOutcome'],'ended_unverified')
            self.assertEqual(got['state'],'fault')
            self.assertNotIn('autoP8HomeCount',got)
        path.write_bytes(path.read_bytes().replace(b'"samples":6',b'"samples":5'))
        self.assertNotIn('pastReview',engine.make_report(self.base)[0])

    def test_startup_false_or_partial_receipt_is_not_a_manual_review(self):
        doc,r=self.startup_receipt()
        for k,v in [('samples',5),('rounds',r['rounds'][:5]),('operatorConfirmed',True),
                    ('verification','wrong'),('valvePort',2),('deviceWrites',1),
                    ('physicalStopConfirmed',True),('volumeConfirmed',True),('automatic',False)]:
            with self.subTest(field=k):
                changed=dict(doc,recoveryEvents=[dict(r,**{k:v})])
                self.assertNotIn('pastReview',engine.analyze(changed))
        for k,v in [('valveTarget',8),('valvePort',8),('positionRaw',26844),('targetRaw',1),
                    ('pump',[128,4,512,256,1]),('valve',[128,4,1,256,1]),('singles',[0,0,1,1]),
                    ('speedRaw',2),('motion',1),('positionRaw',False),('at',doc['startedAt'])]:
            with self.subTest(bad_round=k):
                changed=copy.deepcopy(doc)
                changed['recoveryEvents'][0]['rounds'][-1][k]=v
                self.assertNotIn('pastReview',engine.analyze(changed))

    def test_0714_retry_after_any_of_six_readings(self):
        for n in range(1,7):
            with self.subTest(round=n):
                port=n if n<6 else 8
                _,report=self.drive(port,'delivery',retry=n)
                lane,=report['autoP1Monitoring' if port==1 else 'autoPortMonitoring']
                retry,verified=lane['lateRetry'],lane['verification']
                self.assertEqual((lane['zeroChecks'],lane['observations'],lane['resets']),(6,60,60))
                self.assertEqual((retry['phase'],retry['count'],retry['windowMs']),('original',1,1500))
                self.assertEqual((retry['round'],retry['raw'],retry['targetRaw'],retry['speed'],retry['motion']),
                                 (n,26844,0,1,0))
                self.assertTrue(5000<=retry['triggerMs']<6500)
                self.assertIn(retry['triggerMs']-verified['waitMs']-retry['initialMs'],(0,1))
                self.assertTrue(0<verified['elapsedMs']<1500)
                self.assertIn('全新六輪',str(report['notes']))
                self.assertEqual(report['zeroReviewCounts'],dict(level1=0,level2=1))

    def test_0714_original_p8_pre_home_retry_never_counts_as_home(self):
        _,r=self.drive(8,'wash',consent=True,retry=6)
        lane,=r['autoP8Monitoring']
        self.assertEqual(lane['lateRetry']['phase'],'preHome')
        self.assertNotIn('finalAssessment',lane)
        self.assertNotIn('autoP8HomeCount',r)

    def test_0714_repeated_relapse_never_credits_a_retry(self):
        for port in (1,4):
            with self.subTest(port=port):
                doc,r=self.drive(port,'delivery',retry=5,again=True)
                info=doc['summary']['p1Monitoring' if port==1 else 'portMonitoring']
                self.assertIn('lateRetry',info)
                self.assertNotIn('verification',info)
                self.assertEqual(r['state'],'fault')
                self.assertNotIn('autoP1Monitoring',r)
                self.assertNotIn('autoPortMonitoring',r)
                self.assertNotIn('全新六輪',str(r['notes']))

    def test_0714_changed_retry_timing_or_row_blocks_confirmation(self):
        doc,_=self.drive(3,'delivery',retry=6)
        for key,value in [('version','0.7.13'),('phase','preHome'),('count',2),('count',True),
                          ('windowMs',1499),('windowMs',1501),('triggerMs',4419),('triggerMs',6500),
                          ('initialMs',0),('initialMs',1500),('initialMs',False),('round',0),
                          ('round',7),('round',True),('raw',0),('raw',26844.0),('motion',1),
                          ('targetRaw',1),('speed',2),('speed',True),('missing',None),('partial',None)]:
            with self.subTest(key=key,value=value):
                d=copy.deepcopy(doc)
                f=next(e['evidence'] for e in d['events'] if e.get('kind')=='automatic_zero_review')
                retry=f['portMonitoring']['lateRetry']
                if key=='version': d['appVersion']=value
                elif key=='missing': retry.pop('initialMs')
                elif key=='partial': f['postStopReview']['readings'].pop()
                else: retry[key]=value
                report=engine.analyze(d)
                self.assertNotIn('autoPortMonitoring',report)
                self.assertNotIn('全新六輪',str(report['notes']))
        f=next(e['evidence'] for e in doc['events'] if e.get('kind')=='automatic_zero_review')
        f['portMonitoring']['lateRetry']['private']='not-for-export'
        lane,=engine.analyze(doc)['autoPortMonitoring']
        self.assertNotIn('private',lane['lateRetry'])

    def test_0714_last_poll_budget_includes_exact_boundary(self):
        doc,_=self.drive(6,'delivery',retry=6)
        f=next(e['evidence'] for e in doc['events'] if e.get('kind')=='automatic_zero_review')
        m=f['portMonitoring']
        for trigger in (4419,4420,4421,4999,5000,5001,6499,6500):
            with self.subTest(trigger=trigger):
                wait=min(trigger-300,4999)
                initial=min(trigger-wait,1499)
                m['verification']['waitMs']=wait
                m['lateRetry'].update(triggerMs=trigger,initialMs=initial)
                result=engine.analyze(doc)
                self.assertEqual('autoPortMonitoring' in result,4420<=trigger<6500)
                if 'autoPortMonitoring' in result:
                    self.assertEqual(result['autoPortMonitoring'][0]['lateRetry']['triggerMs'],trigger)

    def test_all_eight_ports_wait_then_verify_on_original_route(self):
        for port in range(1,9):
            with self.subTest(port=port):
                _,r=self.drive(port,'delivery')
                lane,=r['autoP1Monitoring' if port==1 else 'autoPortMonitoring']
                self.assertEqual((lane['port'],lane['phase'],lane['zeroChecks']),(port,'delivery',6))
                self.assertEqual((lane['windowMs'],lane['verificationMs']),(5000,1500))
                receipt=lane['verification']
                self.assertEqual(receipt['phase'],'original')
                self.assertTrue(4000<=receipt['waitMs']<5000)
                self.assertTrue(0<receipt['elapsedMs']<1500)
                self.assertGreater(receipt['waitMs']+receipt['elapsedMs'],5000)
                self.assertEqual(r['zeroReviewCounts'],dict(level1=0,level2=1))

    def test_only_role_matched_phase_no_implicit_home(self):
        for port,phase in ((1,'chip_rinse'),(1,'wash'),(7,'wash'),(8,'wash'),(6,'conditioning'),(8,'conditioning')):
            with self.subTest(port=port,phase=phase):
                _,r=self.drive(port,phase,consent=port!=8)
                lane,=r['autoPortMonitoring']
                self.assertEqual((lane['port'],lane['phase'],lane['strokeIndex']),(port,phase,2))
                self.assertEqual(lane['verification']['phase'],'original')
                self.assertNotIn('autoP1Monitoring',r)

    def test_timeout_never_credits_six_checks(self):
        for port in (2,8):
            with self.subTest(port=port):
                _,r=self.drive(port,'wash',persist=True)
                self.assertEqual(r['state'],'fault')
                self.assertNotIn('autoPortMonitoring',r)
                pending=r['portMonitoringUnconfirmed']
                self.assertEqual((pending['port'],pending['verificationMs']),(port,1500))
                self.assertNotIn('verification',pending)

    def test_corrupt_timing_or_routing_is_not_forwarded(self):
        doc,_=self.drive(6,'delivery')
        for key in ('early','late','overrun','deadline','bool','phase','missing','role','port',
                    'unknown','duplicated','six','wrongLane','p8','identity','notCurrent'):
            with self.subTest(key=key):
                d=copy.deepcopy(doc)
                row=next(e for e in d['events'] if e.get('kind')=='automatic_zero_review')
                f=row['evidence']
                mon=f['portMonitoring']
                v=mon['verification']
                if key=='early': v['waitMs']=-1
                elif key=='late': v['waitMs']=5000
                elif key=='overrun': v['elapsedMs']=1500
                elif key=='deadline': mon['verificationMs']=1499
                elif key=='bool': v['elapsedMs']=True
                elif key=='phase': v['phase']='preHome'
                elif key=='missing': del mon['verification']
                elif key=='role': d['projectSnapshot']['ports'][5]['role']='waste'
                elif key=='port': d['projectSnapshot']['steps'][0]['chipPort']=5
                elif key=='unknown': row['phase']='other'
                elif key=='duplicated': f['p1Monitoring']=mon
                elif key=='six': f['finalReview']['readings'][2]['valveTarget']=5
                elif key=='wrongLane': f['p1Monitoring']=f.pop('portMonitoring')
                elif key=='p8': d['events'].append(dict(kind='automatic_p8_home',strokeIndex=2))
                elif key=='identity': f['anomaly']['stepId']='unknown'
                elif key=='notCurrent': d['appVersion']='0.7.12'
                self.assertNotIn('autoPortMonitoring',engine.analyze(d))

    def test_prior_p1_receipt_retains_its_own_fields(self):
        doc,_=self.drive(1,'delivery')
        doc['appVersion']='0.7.12'
        f=next(e for e in doc['events'] if e.get('kind')=='automatic_zero_review')['evidence']
        for key in ('verification','verificationMs'):
            del f['p1Monitoring'][key]
        old=engine.analyze(doc)['autoP1Monitoring']
        self.assertEqual(old,[dict(strokeIndex=2,windowMs=5000,observations=60,resets=60,zeroChecks=6)])
        doc['appVersion']='0.7.13'
        self.assertNotIn('autoP1Monitoring',engine.analyze(doc))


class _SeriousFixture(TestCase):
    """An interrupted stroke is not retrospectively completed by service."""
    infusion=False

    @staticmethod
    def no_moving_zero(rig):
        # Preserve a real intervention case. With no preceding moving
        # zeroes this read-only recovery must stay manual on either port.
        def short(port,reg,width):
            rig.on_read(port,reg,width)
            if (rig.active and rig.number==2 and port=='COM4' and reg==3
                    and rig.after_hit is None and 1<=rig.count<=5):
                rig.t.pump[3]=1
        rig.t.rig.on_read=short

    def setUp(self):
        import test_loop073
        rig=test_loop073.PerDispense()
        self.addCleanup(rig.doCleanups)
        rig.setUp()
        rig.inject=lambda n,i: rig.t.pump.update({3:26844}) if (n,i)==(2,1) else None
        self.no_moving_zero(rig)
        steps=[dose.wash(),dose.infusion()] if self.infusion else None
        rig.play([1,2],steps,terminal='fault',blocked=2)
        self.archive=rig.archive
        self.assertEqual(self.archive['appVersion'],desktop.VERSION)
        self.base=Path(self.enterContext(TemporaryDirectory()))
        self.target=self.base/'MicrowellFlow'
        shutil.copytree(rig.t.root,self.target)
        self.event=dict(runId=self.archive['runId'],kind='recovery_verified',
                        operatorConfirmed=True,valvePort=8,pumpPositionUl=0,
                        time=self.archive['summary']['endedAt'])

    def check(self,r):
        last=r['findings'][-1]
        self.assertEqual(r['state'],'fault')
        self.assertEqual(r['zeroReviewCounts'],dict(level1=1,level2=0))
        self.assertEqual(last['code'],'out_of_range')
        self.assertEqual(last['anomaly']['position'],26844)
        self.assertEqual([(s['position'],s['target'],s['motion']) for s in last['postStop']],
                         [(26844,0,0)])
        self.assertIn('嚴重異常復原中心',' '.join(r['notes']))
        self.assertNotIn('operatorConfirmed',str(r))


class Serious074(_SeriousFixture):
    def test_bundled_run_console(self):
        from zipfile import ZipFile
        rid=self.archive['runId']
        bundle=self.target/'Diagnostics'/rid/('Microwell-'+rid+'.zip')
        with ZipFile(bundle) as z:
            raw=z.read('run.json')
            self.assertEqual(json.loads(raw)['runId'],rid)
            self.assertEqual(json.loads(z.read('index.json'))['capturedDispenses'],2)
        extracted=self.base/'run.json'
        extracted.write_bytes(raw)
        spec=importlib.util.spec_from_file_location('offline_ui',viewer/'payload/app/desktop/__main__.py')
        app=importlib.util.module_from_spec(spec)
        spec.loader.exec_module(app)
        gui=head.WidgetRecorder()
        self.addCleanup(gui.root.destroy)
        gui.tcl.createcommand('font',lambda cmd,*args:'TkDefaultFont' if cmd=='names' else '')
        gui.tcl.createcommand('clipboard',lambda *a:'')
        with patch.object(tkinter,'Tk',return_value=gui.root),patch.object(tkinter,'_default_root',gui.root), \
                patch.object(modbus,'_serial_factory',side_effect=AssertionError('unexpected port')) as port:
            report,_=engine.make_report(self.base,extracted)
            self.check(report)
            app.run(self.base)
            gui.tcl.call(gui.pending[-1][-1])
            self.assertFalse(gui.errors,gui.errors)
            self.assertIn('開啟診斷資料夾',gui.labels())
            self.assertIn('5 秒',gui.labels())
            self.assertIn('ZIP',gui.labels())
            self.assertNotIn('只需回傳下列',gui.labels())
            port.assert_not_called()
        self.assertEqual(extracted.read_bytes(),raw)

    def test_service_receipt_does_not_replace_fault(self):
        for version in ('0.7.3','0.7.4','0.7.5','0.7.6','0.7.7','0.7.8','0.7.9','0.7.10','0.7.11','0.7.12','0.7.13','0.7.14','0.8.0','0.8.1','0.8.2','0.8.3','0.8.4','0.8.5','1.0.0'):
            raw=dict(self.archive,appVersion=version)
            baseline=engine.analyze(raw)
            self.check(baseline)
            self.assertNotIn('pastReview',baseline)
            verified=engine.analyze(dict(raw,recoveryEvents=[self.event]))
            self.check(verified)
            self.assertIn('pastReview',verified)
            self.assertIn('原流程仍列中斷',verified['notes'][0])
            self.assertEqual(verified['evidence'],baseline['evidence'])
            self.assertEqual(verified['findings'],baseline['findings'])

    def test_service_and_failure_never_become_auto_release(self):
        for event in (dict(self.event,kind='service_home'),
                      dict(self.event,kind='recovery_failed'),
                      dict(self.event,pumpPositionUl=26844)):
            r=engine.analyze(dict(self.archive,recoveryEvents=[event]))
            self.check(r)
            self.assertNotIn('pastReview',r)

    def test_p8_home_intent_is_not_a_review_or_a_volume(self):
        intent=dict(kind='service_intent',action='home',runId=self.archive['runId'],
                    appVersion='0.7.5',valvePort=8,fromRaw=26844,fromUl=None,
                    oldTargetUl=0,requestedTargetUl=0,time=self.event['time'])
        for rows in ([intent],[intent,dict(self.event,kind='service_operator_review')]):
            result=engine.analyze(dict(self.archive,recoveryEvents=rows))
            self.check(result)
            self.assertNotIn('pastReview',result)
            self.assertNotIn('26844 µL',' '.join(result['notes']))

    def test_p8_review_does_not_move_a_p1_fault_to_waste(self):
        import test_loop073
        rig=test_loop073.PerDispense()
        self.addCleanup(rig.doCleanups)
        rig.setUp()
        rig.inject=lambda n,i: rig.t.pump.update({3:26844}) if (n,i)==(2,1) else None
        self.no_moving_zero(rig)
        rig.play([1,2],[dose.wash(),dose.infusion()],terminal='fault',blocked=2)
        event=dict(self.event,runId=rig.archive['runId'],time=rig.archive['summary']['endedAt'])
        result=engine.analyze(dict(rig.archive,recoveryEvents=[event]))
        self.check(result)
        self.assertEqual(result['evidence']['discharge'],[4,1,60])
        self.assertEqual(result['pastReview']['port'],8)
        self.assertIn('無法據此判定剩餘量、排廢量或原行程的實際輸送量',result['notes'][1])

    def test_recovery_and_trends_independent_of_terminal(self):
        log=engine.latest(self.base)
        def encode(row):
            return (json.dumps(row,ensure_ascii=False)+'\n').encode()
        receipt=encode(dict(entry=self.event,sha256=sha256(encode(self.event)).hexdigest()))
        log.with_suffix('.recovery.jsonl').write_bytes(receipt)
        before={f:f.read_bytes() for f in self.target.rglob('*') if f.is_file()}
        with patch.object(modbus,'_serial_factory',side_effect=AssertionError('unexpected port')) as port:
            report,_=engine.make_report(self.base)
            trends,_=trend.export(self.base)
            port.assert_not_called()
        self.check(report)
        self.assertIn('pastReview',report)
        total=trends['total']
        self.assertEqual((total['attempts'],total['confirmed'],total['hitStrokes']),(4,3,2))
        self.assertEqual(total['after26844']['mismatch'],1)
        self.assertEqual(total['after26844']['verifiedZero'],0)
        self.assertEqual(before,{f:f.read_bytes() for f in self.target.rglob('*') if f.is_file()})

    def test_future_schema_is_not_assumed_compatible(self):
        with self.assertRaises(ValueError):
            engine.analyze(dict(self.archive,appVersion='0.7.15'))


class P8Zero076(_SeriousFixture):
    infusion=True

    def setUp(self):
        super().setUp()
        from desktop import p8zero076
        source=dict(source=1,runId=self.archive['runId'],speed=1)
        self.zero=p8zero076._review(source,engine.encoded(source),'a'*64,self.event['time'])
        self.route=[dict(kind=kind,runId=source['runId'],appVersion='0.7.5',
                         time=self.event['time'],fromPort=1,toPort=8,
                         intentSHA256=self.zero['intentSHA256'])
                    for kind in ('p8_selection_intent','p8_selection_verified')]

    def test_read_only_p8_does_not_replace_original_dispense(self):
        for version in ('0.7.5','0.7.6','0.7.7','0.7.8','0.7.9','0.7.10','0.7.11','0.7.12','0.7.13','0.7.14','0.8.0','0.8.1','0.8.2','0.8.3','0.8.4','0.8.5','1.0.0'):
            doc=dict(self.archive,appVersion=version)
            original=engine.analyze(doc)
            for prefix in ([],self.route):
                rows=prefix+[dict(self.zero,operator='private',message='untrusted')]
                report=engine.analyze(dict(doc,recoveryEvents=rows))
                self.check(report)
                self.assertNotIn('pastReview',report)
                self.assertNotIn('復原核對通過',' '.join(report['notes']))
                self.assertIn('P8',report['notes'][0])
                self.assertNotIn('private',str(report))
                self.assertNotIn('untrusted',str(report))
                self.assertEqual(report['evidence']['discharge'],[4,1,60])
                self.assertEqual(report['evidenceSHA256'],original['evidenceSHA256'])
                self.assertEqual(report['findings'],original['findings'])
                details=report['p8ZeroReview']
                self.assertEqual((details['fromPort'],details['toPort'],details['samples']),(1,8,3))
                self.assertIs(details['resumed'],False)
                self.assertIs(details['volumeConfirmed'],False)

    def test_review_version_compatibility(self):
        for version in ('0.7.6','0.7.7','0.7.8','0.7.9','0.7.10','0.7.11','0.7.12','0.7.13','0.7.14','0.8.0','0.8.1','0.8.2','0.8.3','0.8.4','0.8.5','1.0.0','0.8.6'):
            receipt=dict(self.zero,appVersion=version)
            report=engine.analyze(dict(self.archive,recoveryEvents=self.route+[receipt]))
            self.assertEqual('p8ZeroReview' in report,version in ('0.7.6','0.7.7','0.7.8','0.7.9','0.7.10','0.7.11','0.7.12','0.7.13','0.7.14','0.8.0','0.8.1','0.8.2','0.8.3','0.8.4','0.8.5','1.0.0'))
            self.assertNotIn('pastReview',report)
            self.assertEqual(report['state'],'fault')

    def test_separate_final_receipt_required(self):
        rows=self.route+[self.zero]
        for end,verified in (([self.event],True),([dict(self.event,kind='recovery_failed')],False),
                             ([self.event,dict(self.event,kind='recovery_failed')],False)):
            report=engine.analyze(dict(self.archive,recoveryEvents=rows+end))
            self.check(report)
            self.assertEqual('pastReview' in report,verified)
            self.assertIn('p8ZeroReview',report)
            if verified:
                self.assertEqual(report['pastReview'],dict(time=self.event['time'],port=8))

    def test_malformed_review_is_not_promoted(self):
        changes=dict(appVersion='0.7.5',runId='wrong',fromPort=2,toPort=7,positionRaw=26844,
                     targetRaw=False,motion=1,samples=2,confirmedZero=False,physicalStop=1,
                     referenceConfirmed=False,powerContinuous=False,pumpWrites=1,deviceWrites=1,
                     volumeConfirmed=True,resumed=0,intentSHA256='x'*64,time='2000-01-01T00:00:00+00:00')
        for key,value in changes.items():
            with self.subTest(key=key):
                invalid=dict(self.zero,**{key:value})
                report=engine.analyze(dict(self.archive,recoveryEvents=[invalid]))
                self.assertNotIn('p8ZeroReview',report)
                self.assertNotIn('pastReview',report)
        for invalid in (dict(self.zero,intentSHA256='f'*64),{},None):
            report=engine.analyze(dict(self.archive,recoveryEvents=self.route+[invalid]))
            self.assertNotIn('p8ZeroReview',report)
        damaged=dict(self.archive,recoveryEvents=[self.zero,self.event],recoveryEventsDamaged=True)
        self.assertNotIn('p8ZeroReview',engine.analyze(damaged))
        self.assertNotIn('pastReview',engine.analyze(damaged))

    def test_local_hashed_log_and_archive_are_consistent(self):
        log=engine.latest(self.base)
        receipts=log.with_suffix('.recovery.jsonl')
        def encode(row):
            return (json.dumps(row,ensure_ascii=False)+'\n').encode()
        def seal(row):
            return encode(dict(entry=row,sha256=sha256(encode(row)).hexdigest()))
        with patch.object(modbus,'_serial_factory',side_effect=AssertionError('unexpected port')) as port:
            for end in ([],[self.event]):
                rows=self.route+[self.zero]+end
                raw=b''.join(map(seal,rows))
                receipts.write_bytes(raw)
                report,_=engine.make_report(self.base)
                self.check(report)
                self.assertEqual('pastReview' in report,bool(end))
                exported=engine.analyze(dict(self.archive,recoveryEvents=rows))
                self.assertEqual(report['p8ZeroReview'],exported['p8ZeroReview'])
                self.assertEqual(receipts.read_bytes(),raw)
            trends,_=trend.export(self.base)
            self.assertEqual(trends['total']['confirmed'],3)
            for broken in (raw[:-1],raw.replace(b'p8_zero_review',b'p8_ZERO_review')):
                receipts.write_bytes(broken)
                report,_=engine.make_report(self.base)
                self.assertNotIn('pastReview',report)
                self.assertNotIn('p8ZeroReview',report)
            port.assert_not_called()


class HomeReceipt079(TestCase):
    """Synthetic offline packets. No Flow driver or serial port is opened."""
    def setUp(self):
        self.uid='00000000-0000-0000-0000-000000000079'
        self.at='2026-01-01T00:00:00+00:00'
        self.links={k:dict(port=port,address=128,baudrate=9600) for k,port in
                    (('pump','COM4'),('valve','COM5'))}
        rows=[]
        def packet(reg,words):
            if type(words) is tuple:
                tx=modbus.read_request(128,reg,len(words))
                rx=modbus.frame(bytes((128,3,2*len(words)))+b''.join(x.to_bytes(2,'big') for x in words))
            else:
                tx=rx=modbus.write_request(128,reg,words)
            rows.append(dict(txAt=self.at,endAt=self.at,seq=len(rows)+1,elapsedUs=200,
                port='COM4',txHex=tx.hex(' ').upper(),rxHex=rx.hex(' ').upper(),result='ok'))
        packet(7,1)
        packet(4,0)
        packet(3,(26844,0))
        packet(7,(1,1))
        packet(8,0)
        packet(3,(26844,0))
        packet(7,(1,0))
        packet(4,65535)
        packet(3,(0,0))
        packet(7,(1,0))
        summary=dict(state='completed',wireTrace=rows,strokeIndex=2,
                     zeroReviewCounts=dict(level1=0,level2=1),autoP8HomeCount=1)
        self.events=self.receipts(2)
        self.doc=dict(format='microwell-run-archive',appVersion='0.7.9',runId=self.uid,
                 acknowledgements=dict(autoP8Home=True),startedAt=self.at,
                 projectSnapshot=dict(hardware=self.links),summary=summary,events=self.events)

    def receipts(self,index):
        keys=dict(runId=self.uid,portId=8,phase='wash',strokeIndex=index,stepId='hidden-step')
        home=dict(keys,serviceId='00000000-0000-0000-0000-'+str(index).zfill(12),port=8,raw=26844,volumeConfirmed=False)
        command=dict(port='COM4',address=128,function=6,register=4,requestedValue=65535,
                     reply='echo',txBytes=8,rxBytes=8)
        return [dict(home,kind='automatic_p8_home_intent'),
                dict(home,kind='automatic_p8_home',verified=True,command=command,after=dict(state='verified',samples=3)),
                dict(keys,kind='automatic_zero_review',level=2,raw=26844,volumeConfirmed=False)]

    def test_annotate_without_recounting_or_including_private_data(self):
        d=self.doc
        d['summary'].update(strokeIndex=6,autoP8HomeCount=2,zeroReviewCounts=dict(level1=1,level2=2))
        d['events']+=self.receipts(6)
        r=engine.analyze(d)
        self.assertEqual(r['autoP8HomeCount'],2)
        self.assertEqual(r['autoP8HomeStrokes'],[2,6])
        self.assertEqual(r['zeroReviewCounts'],dict(level1=1,level2=2))
        self.assertNotIn('hidden-step',str(r))
        self.assertNotIn('pastReview',r)
        self.assertIn('實際排液量未知',str(r['notes']))

    def test_stop_home_and_paired_reads_have_distinct_boundaries(self):
        r=engine.analyze(self.doc)
        f,=r['findings']
        self.assertEqual(f['homeWrites'],[dict(seq=8,echo=True)])
        self.assertEqual(f['code'],'out_of_range')
        self.assertEqual([s['seq'] for s in f['preStop']],[3])
        self.assertEqual([s['seq'] for s in f['postStop']],[6])
        self.assertEqual([s['seq'] for s in f['postHome']],[9])
        self.assertEqual(f['postHome'][0]['position'],0)

    def test_079_and_0710_keep_boundaries_but_0710_requires_complete_proof(self):
        for version in ("0.7.9","0.7.10","0.7.11","0.7.12","0.7.13","0.7.14","0.8.0","0.8.1","0.8.2","0.8.3","0.8.4","0.8.5","1.0.0"):
            event=engine.analyze(dict(self.doc,appVersion=version))
            self.assertEqual(event["flow"],version)
            self.assertEqual(event["analyzer"],"1.0.0")
            if version=="0.7.9":
                self.assertEqual(event["autoP8HomeStrokes"],[2])
            else:
                self.assertNotIn("autoP8HomeStrokes",event)
                self.assertIn("無法確認核對次數",str(event["notes"]))
            row,=event["findings"]
            self.assertEqual(row["postStop"][-1]["position"],26844)
            self.assertEqual(row["postHome"][-1]["position"],0)
            self.assertEqual(row["homeWrites"],[dict(seq=8,echo=True)])

    def test_no_auto_home_credit_for_prior_version_or_inconsistent_events(self):
        d=self.doc
        old=engine.analyze(dict(d,appVersion='0.7.8'))
        self.assertNotIn('autoP8HomeCount',old)
        self.assertNotIn('自動光電復位',str(old['notes']))
        for field,value in [('phase','infusion'),('verified',1),('volumeConfirmed',True),
                            ('portId',1),('port',1),('runId','other'),('strokeIndex',1),('command',{}),('after',{}),('serviceId',self.uid)]:
            with self.subTest(field=field):
                events=copy.deepcopy(d['events'])
                events[1][field]=value
                self.assertNotIn('autoP8HomeCount',engine.analyze(dict(d,events=events)))
        for bad in (dict(acknowledgements={}),dict(acknowledgements=dict(autoP8Home=1)),
                    dict(events=self.events*2),dict(events=self.events[1:]),dict(events=self.events[:2]),
                    dict(summary=dict(d['summary'],autoP8HomeCount=True)),
                    dict(summary=dict(d['summary'],autoP8HomeCount=2))):
            r=engine.analyze(dict(d,**bad))
            self.assertNotIn('autoP8HomeCount',r)
            self.assertIn('無法確認核對次數',str(r['notes']))

    def test_intent_does_not_imply_a_completed_home(self):
        d=self.doc
        d['summary'].update(autoP8HomeUnconfirmed=True,autoP8HomeCount=0,state='fault')
        d['summary'].pop('zeroReviewCounts')
        d['events']=self.events[:1]
        r=engine.analyze(d)
        self.assertIs(r['autoP8HomeUnconfirmed'],True)
        self.assertNotIn('autoP8HomeCount',r)
        self.assertNotIn('zeroReviewCounts',r)
        self.assertEqual(r['state'],'fault')
        self.assertIn('未核實',str(r['notes']))

    def test_local_snapshot_and_log_are_joined_without_modification(self):
        root=Path(self.enterContext(TemporaryDirectory()))
        runs=root/'MicrowellFlow'/'runs'
        runs.mkdir(parents=True)
        log=runs/(self.uid+'.jsonl')
        d=self.doc
        raw=engine.encoded({k:v for k,v in d.items() if k not in ('events','summary')})
        log.with_suffix('.snapshot.json').write_bytes(raw)
        log.with_suffix('.snapshot.sha256').write_bytes(sha256(raw).hexdigest().encode())
        contents=b''.join(engine.encoded(e)+b'\n' for e in d['events']+[dict(summary=d['summary'])])
        log.write_bytes(contents)
        r,_=engine.make_report(root)
        self.assertEqual(r['autoP8HomeCount'],1)
        self.assertEqual(log.read_bytes(),contents)
        log.write_bytes(contents.split(b'\n',1)[1])
        r,_=engine.make_report(root)
        self.assertNotIn('autoP8HomeCount',r)


class HomeRunner079(TestCase):
    """Actual Flow runner, in-memory RTU bus and offline Check companion."""
    def drive(self,*,skip=False,lost=False,near=False,first=(1,1),flip=False,after=False,passive=False,oscillating=False,late=False):
        import test_loop073
        rig=test_loop073.PerDispense()
        self.addCleanup(rig.doCleanups)
        rig.setUp()
        t=rig.t
        rig.script=[2,2]
        t.acks['autoP8Home']=True
        t.project['steps']=[dose.wash(cycles=2)]
        assessment_probes=[0,0]
        def inject(i,n):
            # Account for actual RTU response time. With a zero-time bus the
            # extra 5 s can roll the STOP out of the limited observation tail.
            if not (passive or oscillating or flip or skip) and n>=first[i-1]:
                t.t+=.18
            else:
                t.t+=.045
            if oscillating or flip:
                # Alternate for the entire initial window. Once the final
                # assessment is logged it may still settle before any intent.
                assessed=any(e.get('kind')=='automatic_p8_assessment'
                             and e.get('strokeIndex')==2*i for e in t.runner.status['events'])
                if flip:
                    if assessed:
                        assessment_probes[i-1]+=1
                        t.pump[3]=0 if assessment_probes[i-1] in (2,4) else 26844
                    else:
                        t.pump[3]=0 if n in (5,8) else 26844
                else:
                    t.pump[3]=0 if (assessed and passive) or n%2==0 else 26844
                return
            if n<first[i-1] or (passive and n!=first[i-1]):
                return
            if not (skip and i==2 and n>=5):
                t.pump.update({3:26844})
        rig.inject=inject
        if near:
            # The last valid paired sample reads 1/0 and 2/0 respectively.
            # Neither stroke has returned a zero before its outlier.
            def sample(port,reg,width):
                rig.on_read(port,reg,width)
                if (rig.active and port=='COM4' and reg==3
                        and t.runner.status.get('motion')=='dispense'
                        and rig.after_hit is None and 1<=rig.count<=5):
                    t.pump[3]=(10,8,6,4,rig.number)[rig.count-1]
            t.rig.on_read=sample
        home=modbus.write_request(128,4,0xffff)
        previous=t.rig.reply
        if after:
            # Recur on the sixth zero check after the first stationary sample.
            observe=t.rig.on_read
            probes=[0,0]
            def pulse(port,reg,width):
                observe(port,reg,width)
                if (not rig.active and (port,reg)==('COM4',3)
                        and t.runner.status.get('autoP8Homing')):
                    probes[rig.number-1]+=1
                    n=probes[rig.number-1]
                    if late:
                        if n==62:
                            t.t+=.32
                        t.pump[3]=26844 if n<61 or n==67 else 0
                    else:
                        t.pump[3]=26844 if n==7 else 0
            t.rig.on_read=pulse
        def reply(port,req):
            if port=='COM4' and req==home:
                t.rig.frames.append((port,req))
                t.pump.update({3:0,4:0,8:0})
                rig.active=False
                return b'' if lost else req
            return previous(port,req)
        t.rig.reply=reply
        state='fault' if lost else 'completed'
        s=t.execute(state=state)
        self.assertEqual(t.rig.frames.count(('COM4',home)),0 if passive else (1 if skip or lost else 2))
        doc=t.runner.record.read(s['runId'])
        self.doc=doc
        root=Path(self.enterContext(TemporaryDirectory()))
        shutil.copytree(t.root,root/'MicrowellFlow')
        with patch.object(modbus,'_serial_factory',side_effect=AssertionError('unexpected port')) as port:
            archive=engine.analyze(doc)
            local,_=engine.make_report(root)
            obs,=(t.root/'observations').glob('*.observe.json')
            isolated=engine.analyze(engine.parse(obs.read_bytes()))
            self.assertNotIn('autoP8HomeCount',isolated)
            self.assertEqual(local['findings'],isolated['findings'])
            self.assertEqual(local['state'],state)
            self.assertEqual(archive.get('autoP8HomeCount'),local.get('autoP8HomeCount'))
            self.assertEqual(archive.get('autoP8HomeEndpoints'),local.get('autoP8HomeEndpoints'))
            self.assertEqual(archive.get('autoP8Monitoring'),local.get('autoP8Monitoring'))
            self.assertNotIn('autoP8Monitoring',isolated)
            self.assertEqual(archive.get('autoP8HomeUnconfirmed'),local.get('autoP8HomeUnconfirmed'))
            port.assert_not_called()
        return local

    def test_0714_one_retry_after_each_verified_p8_return(self):
        report=self.drive(after=True,late=True)
        self.assertEqual(report['autoP8HomeStrokes'],[2,4])
        self.assertEqual(report['autoP8HomeCount'],2)
        self.assertEqual(report['zeroReviewCounts'],dict(level1=0,level2=2))
        for lane in report['autoP8Monitoring']:
            self.assertEqual(lane['lateRetry']['phase'],'postHome')
            self.assertEqual(lane['lateRetry']['round'],6)
            self.assertEqual(lane['lateRetry']['speed'],2)
        home=next(e for e in self.doc['events'] if e.get('kind')=='automatic_p8_home')
        home['p8Monitoring']['lateRetry']['round']=5
        self.assertNotIn('autoP8HomeCount',engine.analyze(self.doc))

    def test_0714_final_assessment_never_enters_extra_six(self):
        self.drive(oscillating=True,passive=True)
        f=next(e['evidence'] for e in self.doc['events'] if e.get('kind')=='automatic_zero_review')
        f['p8Monitoring']['lateRetry']=dict(phase='finalAssessment',count=1,windowMs=1500,
                     round=6,triggerMs=5000,initialMs=950,raw=26844,targetRaw=0,motion=0,speed=2)
        r=engine.analyze(self.doc)
        self.assertNotIn('autoP8HomeCount',r)
        self.assertNotIn('autoP8Monitoring',r)

    def test_0713_persistent_needs_assessment_and_all_four_probes(self):
        r=self.drive()
        for lane in r['autoP8Monitoring']:
            self.assertEqual(lane['finalAssessment']['mode'],'persistent')
            self.assertGreaterEqual(lane['finalAssessment']['elapsedBeforeMs'],5000)
            self.assertEqual(lane['verification']['phase'],'postHome')
        for key in ('missing','early','mode','zero','time','expiry','phase','authorization','origin'):
            with self.subTest(key=key):
                d=copy.deepcopy(self.doc)
                event=next(e for e in d['events'] if e.get('kind')=='automatic_p8_assessment')
                home=next(e for e in d['events'] if e.get('kind')=='automatic_p8_home')
                flow=next(e for e in d['events'] if e.get('kind')=='automatic_zero_review')['evidence']
                if key=='missing': d['events'].remove(event)
                elif key=='early': event['assessment']['elapsedBeforeMs']=4999
                elif key=='mode': event['assessment']['mode']='oscillation'
                elif key=='zero': home['atWrite'][1]['raw']=0
                elif key=='authorization': d['acknowledgements']['autoP8Home']=False
                elif key=='origin': d['projectSnapshot']['ports'][7]['role']='chip'
                else:
                    for mon in (home['p8Monitoring'],flow['p8Monitoring']):
                        v=mon['verification']
                        if key=='time': v['waitMs']=5000
                        elif key=='expiry': v['elapsedMs']=1500
                        elif key=='phase': v['phase']='preHome'
                out=engine.analyze(d)
                self.assertNotIn('autoP8HomeCount',out)
                self.assertNotIn('autoP8Monitoring',out)

    def test_0713_final_wait_limited_to_assessment(self):
        r=self.drive(oscillating=True,passive=True)
        for lane in r['autoP8Monitoring']:
            self.assertEqual(lane['finalAssessment']['mode'],'oscillation')
            self.assertEqual(lane['verification']['phase'],'finalAssessment')
        f=next(e for e in self.doc['events'] if e.get('kind')=='automatic_zero_review')['evidence']
        f['p8Monitoring']['verification']['waitMs']=3000
        self.assertNotIn('autoP8Monitoring',engine.analyze(self.doc))

    def test_0712_assessment_may_end_without_home_intent(self):
        report=self.drive(oscillating=True,passive=True)
        self.assertNotIn('autoP8HomeCount',report)
        self.assertEqual(len(report['autoP8Monitoring']),2)
        self.assertFalse(any(e.get('kind')=='automatic_p8_home_intent' for e in self.doc['events']))
        for lane in report['autoP8Monitoring']:
            self.assertEqual(lane['finalAssessment']['observations'],2)
            self.assertEqual(lane['finalAssessment']['windowMs'],3000)
            self.assertTrue(lane['finalAssessment']['relapses']>=2)
            self.assertEqual(lane['postHome'],dict(resets=0,observations=0))

    def test_0712_assessment_requires_an_independent_event_and_new_four(self):
        report=self.drive(oscillating=True,after=True)
        self.assertEqual(report['autoP8HomeCount'],2)
        self.assertEqual(len(report['autoP8Monitoring']),2)
        for lane in report['autoP8Monitoring']:
            self.assertTrue(lane['finalAssessment']['observations']>=4)
            self.assertTrue(lane['finalAssessment']['elapsedBeforeMs']>=5000)
            self.assertEqual(lane['postHome']['resets'],1)
        for name in ('legacy','early','missing','repeated','stale','origin','single','last','motion','valve',
                     'alarm','rate','intent','time','word','identity','duplicates','probes','elapsed','count'):
            with self.subTest(name=name):
                d=copy.deepcopy(self.doc)
                start=next(e for e in d['events'] if e.get('kind')=='automatic_p8_assessment')
                h=next(e for e in d['events'] if e.get('kind')=='automatic_p8_home')
                pre=h['atWrite']
                log=next(e for e in d['events'] if e.get('kind')=='automatic_zero_review')['evidence']
                intent=next(e for e in d['events'] if e.get('kind')=='automatic_p8_home_intent')
                if name=='legacy': d['appVersion']='0.7.11'
                elif name=='early': start['assessment']['elapsedBeforeMs']=4980
                elif name=='missing': d['events'].remove(start)
                elif name=='repeated': d['events'].append(start)
                elif name=='stale': start['serviceId']=self.doc['runId']
                elif name=='origin': start['portId']=1
                elif name=='single':
                    for x in pre[:3]: x['raw']=0
                elif name=='last': pre[-1]['raw']=h['before'][-1]['raw']=0
                elif name=='motion': pre[1]['motion']=1
                elif name=='valve': pre[0]['valveTarget']=1
                elif name=='alarm': pre[1]['pumpAlarm']=1
                elif name=='rate': pre[1]['speed']=1
                elif name=='intent':
                    for x in intent['samples']+h['before'][:3]: x['raw']=0
                elif name=='time': pre[1]['time']=pre[0]['time']
                elif name=='word': pre[0]['raw']=1
                elif name=='identity': h['portId']=1
                elif name=='duplicates': d['events'].append(h)
                else:
                    for event in (h,log):
                        a=event['p8Monitoring']['finalAssessment']
                        if name=='probes': a['observations']=17
                        elif name=='elapsed': a['elapsedBeforeMs']=4900
                        else: a['relapses']=1
                result=engine.analyze(d)
                self.assertNotIn('autoP8HomeCount',result)
                self.assertNotIn('autoP8Monitoring',result)

    def test_0711_partial_groups_restart_and_0710_never_inherits_them(self):
        for first in ((1,2),(3,4),(5,6)):
            with self.subTest(first=first):
                report=self.drive(first=first)
                self.assertEqual(report['autoP8HomeStrokes'],[2,4])
                self.assertEqual([e['zeroChecks'] for e in report['autoP8HomeEndpoints']],[6,6])
                samples=[e['evidence']['preHomeReview']['samples'] for e in self.doc['events']
                         if e.get('kind')=='automatic_zero_review']
                self.assertEqual(samples,[(n-1)%3 for n in first])
                legacy=engine.analyze(dict(self.doc,appVersion='0.7.10'))
                self.assertNotIn('autoP8HomeCount',legacy)
                self.assertNotIn('autoP8Monitoring',legacy)

    def test_0711_six_read_only_checks_after_a_recurrence_without_a_write(self):
        report=self.drive(first=(2,6),passive=True)
        self.assertNotIn('autoP8HomeCount',report)
        self.assertEqual(report['zeroReviewCounts'],dict(level1=0,level2=2))
        self.assertEqual([x['strokeIndex'] for x in report['autoP8Monitoring']],[2,4])
        for lane in report['autoP8Monitoring']:
            self.assertEqual(lane['windowMs'],5000)
            self.assertEqual(lane['verificationMs'],1500)
            self.assertEqual(lane['verification']['phase'],'preHome')
            self.assertEqual(lane['preHome'],dict(resets=1,observations=1))
            self.assertEqual(lane['postHome'],dict(resets=0,observations=0))

    def test_0711_new_four_before_write_and_last_six_after_it(self):
        report=self.drive(flip=True,after=True)
        self.assertEqual(report['autoP8HomeStrokes'],[2,4])
        self.assertEqual([x['strokeIndex'] for x in report['autoP8Monitoring']],[2,4])
        for lane in report['autoP8Monitoring']:
            self.assertEqual(lane['windowMs'],5000)
            self.assertEqual(lane['verificationMs'],1500)
            self.assertEqual(lane['verification']['phase'],'postHome')
            self.assertEqual(lane['preHome']['resets'],3)
            self.assertGreater(lane['preHome']['observations'],8)
            self.assertEqual(lane['finalAssessment']['relapses'],2)
            self.assertEqual(lane['finalAssessment']['observations'],5)
            self.assertEqual(lane['postHome'],dict(resets=1,observations=2))
        for item in self.doc['events']:
            if item.get('kind')=='automatic_p8_home':
                self.assertNotEqual(item['before'][:3],item['atWrite'][:3])
                self.assertEqual(item['before'][-1],item['atWrite'][-1])
                self.assertEqual(len(item['atWrite']),4)

    def test_0711_no_credit_for_changed_probe_or_conflicting_counters(self):
        self.drive(flip=True,after=True)
        for key in ('time','raw','valveAlarm','samples','monitor','missing','bound','duplicate'):
            with self.subTest(key=key):
                doc=copy.deepcopy(self.doc)
                home=next(e for e in doc['events'] if e.get('kind')=='automatic_p8_home')
                flow=next(e['evidence'] for e in doc['events'] if e.get('kind')=='automatic_zero_review')
                if key=='time':
                    home['before'][-1]['time']=home['before'][0]['time']
                elif key in ('raw','valveAlarm'):
                    home['atWrite'][1][key]=1
                elif key=='samples':
                    flow['preHomeReview']['samples']=3
                elif key=='monitor':
                    home['p8Monitoring']['postHome']['resets']=0
                elif key=='missing':
                    home.pop('atWrite')
                elif key=='duplicate':
                    home['atWrite'][0]=home['atWrite'][1]
                else:
                    for x in (home,flow):
                        x['p8Monitoring']['preHome']['observations']=65
                report=engine.analyze(doc)
                for f in ('autoP8HomeCount','autoP8HomeStrokes','autoP8Monitoring'):
                    self.assertNotIn(f,report)
                self.assertIn('無法確認核對次數',str(report['notes']))

    def test_two_successful_zero_returns_are_counted_once_each(self):
        r=self.drive()
        self.assertEqual(r['autoP8HomeCount'],2)
        self.assertEqual(r['autoP8HomeStrokes'],[2,4])
        self.assertEqual(r['zeroReviewCounts'],dict(level1=0,level2=2))
        self.assertEqual(len(r['registerComparison']['hits']),2)
        for f in r['findings'][1::2]:
            self.assertEqual(f['port'],8)
            self.assertTrue(f['stopEcho'])
            self.assertTrue(f['homeWrites'][0]['echo'])
            self.assertEqual(f['postStop'][-1]['position'],26844)
            self.assertEqual(f['postHome'][-1]['position'],0)

    def test_no_early_zero_when_waste_strokes_end_at_one_or_two(self):
        r=self.drive(near=True)
        self.assertEqual(r['flow'],desktop.VERSION)
        self.assertEqual(r['autoP8HomeCount'],2)
        self.assertEqual(r['autoP8HomeStrokes'],[2,4])
        self.assertEqual(r['zeroReviewCounts'],dict(level1=0,level2=2))
        self.assertEqual(len(r['findings']),4)
        self.assertEqual(r['autoP8HomeEndpoints'],[dict(strokeIndex=2*i,positionUl=i,targetUl=0,
                       motion=1,speedUlSec=2,zeroChecks=6) for i in (1,2)])
        for i,f in enumerate(r['findings'][1::2],1):
            self.assertTrue(f['stopEcho'])
            self.assertTrue(f['homeWrites'][0]['echo'])
            self.assertEqual([v['position'] for v in f['preStop'][-2:]],[i,26844])
            self.assertTrue(all(v['position'] != 0 for v in f['preStop']))
            self.assertEqual(f['postStop'][-1]['position'],26844)
            self.assertEqual(f['postHome'][-1]['position'],0)

    def test_final_read_and_previous_position_tampering_fail_closed(self):
        r=self.drive(near=True)
        self.assertEqual(r['autoP8HomeCount'],2)
        for key in ('after','finalReview','p8Endpoint','before'):
            with self.subTest(key=key):
                doc=copy.deepcopy(self.doc)
                evt=next(e for e in doc['events'] if e.get('kind')=='automatic_p8_home')
                if key=='p8Endpoint':
                    evt[key]['positionUl']=0
                elif key=='before':
                    evt[key][-1]['valvePort']=1
                else:
                    evt[key]['readings'][-1]['motion']=1
                report=engine.analyze(doc)
                self.assertNotIn('autoP8HomeCount',report)
                self.assertNotIn('autoP8HomeEndpoints',report)
                self.assertIn('無法確認核對次數',str(report['notes']))

    def test_no_credit_for_spontaneous_zero_before_write(self):
        r=self.drive(skip=True)
        self.assertEqual(r['autoP8HomeCount'],1)
        self.assertEqual(r['autoP8HomeStrokes'],[2])
        self.assertEqual(r['zeroReviewCounts'],dict(level1=0,level2=2))
        self.assertNotIn('homeWrites',r['findings'][-1])
        self.assertNotIn('不一致',str(r['notes']))

    def test_missing_echo_retains_fault(self):
        r=self.drive(lost=True)
        self.assertIs(r['autoP8HomeUnconfirmed'],True)
        self.assertNotIn('autoP8HomeCount',r)
        self.assertIs(r['findings'][-1]['homeWrites'][0]['echo'],False)
        self.assertIn('勿重送復位',str(r['notes']))


if __name__=='__main__':
    main(argv=[sys.argv[0]],verbosity=2)
