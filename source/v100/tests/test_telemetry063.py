"""V0.6.3. Integrated stroke, timer, and protocol progress on two memory ports."""
import unittest
from unittest.mock import patch
from copy import deepcopy

import modbus
import wire063
import executor
import telemetry063 as telemetry
import test_auto036 as fixture
from desktop import monitor,progress063,position063

class AutomaticTelemetry(unittest.TestCase):
    def setUp(self):
        self.t=t=fixture.LinkedFlow()
        self.addCleanup(t.doCleanups)
        t.setUp()
        self.addCleanup(t.tearDown)
        t.runner.app_version='0.6.3'

    def example(self):
        t=self.t
        first=t.project['steps'][0]
        first.update(flowUlMin=60,volumeUl=100,transitionUl=20,aspirateFlowUlMin=120)
        t.project['steps'] += [
            dict(id='wait',type='wait',label='Wait',durationSec=60),
            dict(id='check',type='checkpoint',label='Check routing'),
            dict(id='rinse',type='wash',washPort=7,wastePort=8,volumeUl=100,
                 cycles=1,aspirateFlowUlMin=120,flowUlMin=120),
            dict(first,id='last',sourcePort=3)]
        def tick(dt):
            if t.runner.status.get('checkpoint'):
                t.runner.confirm(t.runner.status['runId'],t.runner.status['stepId'])
            t.advance(dt)
        t.runner.wait=tick

    def endpoint(self,word=26844,target=0,*,normal=False,stop_reply=True):
        self.example()
        t=self.t
        positions=[(x,0,1) for x in [2,2,1,1,1,1,0,0,0,0,0]]
        positions.extend([(0,0,0)]*2 if normal else [(word,target,1)])
        def read(port,reg,n):
            s=t.runner.status
            if port=='COM4' and reg==3 and s.get('strokeIndex')==6 and s.get('motion')=='dispense' and t.pump[4]==0 and positions:
                x,y,z=positions.pop(0)
                t.pump.update({3:x,4:y,8:z})
        t.rig.on_read=read
        if not stop_reply:
            t.rig.filter=lambda p,r,f,a: b'' if p=='COM4' and r==8 and f[1]==6 else a
        out=t.execute(state='completed' if normal else 'fault')
        self.assertFalse(positions)
        self.assertEqual(t.commands.count(('COM4',8,0)),int(not normal))
        self.assertEqual([v for p,k,v in t.commands if k==4],[120,0,100,0,120,0])
        return out

    def test_last_12_samples_range_fault_ignores_impossible_volume(self):
        s=self.endpoint()
        a=s['positionAnomaly']
        self.assertEqual((a['raw'],a['targetRaw'],a['lastValidUl'],a['movingAtTargetSamples']),(26844,0,0,5))
        self.assertEqual((a['port'],a['strokeIndex'],a['motion']),(1,6,1))
        self.assertEqual(s['lastPumpSampleAt'],a['lastValidAt'])
        self.assertLessEqual(a['lastValidAt'],a['time'])
        self.assertIsNone(s['pumpAgeSeconds'])
        self.assertEqual((s['formalVolumeUl'],s['displacedVolumeUl'],s['pumpPositionUl']),(199,40,0))
        self.assertEqual((s['matchingPumpSamples'],s['pumpVerification']),(0,'out_of_range'))
        self.assertEqual(s['postStopReadback']['samples'],2)
        self.assertFalse(s['physicalStopConfirmed'])
        self.assertTrue(s['recoveryRequired'])
        self.assertIn('out of range',s['error'])
        self.assertAlmostEqual(s['stepFraction'],179/180)
        p=progress063.progress(s,self.t.project['steps'])
        self.assertEqual((p.done,p.count,int(100*p.overall),int(100*p.current)),(4,5,99,99))
        self.assertNotIn('26844 µL',str(monitor._fault_text(lambda z,e:z,s,'zh',{})))

    def test_control_two_stopped_zero_samples_can_complete(self):
        s=self.endpoint(normal=True)
        self.assertNotIn('positionAnomaly',s)
        self.assertEqual(s['formalVolumeUl'],200)
        self.assertEqual(monitor._progress(s,self.t.project['steps'])[0],1)

    def test_no_position_authority_after_reload(self):
        s=self.endpoint()
        t=self.t
        before=len(t.rig.frames)
        restarted=executor.Runner(storage=t.root,app_version='0.6.3')
        self.addCleanup(restarted.shutdown)
        state=restarted.snapshot()
        self.assertTrue(state['recoveryRequired'])
        for k in ('positionAnomaly','stepFraction','pumpDuty','wireTrace'):
            self.assertEqual(state[k],s[k],k)
        self.assertIsNone(state['pumpAgeSeconds'])
        self.assertEqual(len(t.rig.frames),before)
        self.assertEqual(t.runner.archive(s['runId'])['archiveState'],'incomplete')

    def test_normal_command_cannot_use_home_word_as_target(self):
        s=self.endpoint(word=0,target=65535)
        self.assertEqual(s['positionAnomaly']['targetRaw'],65535)
        self.assertEqual(s['pumpTargetUl'],0)
        self.assertNotIn(('COM4',4,65535),self.t.commands)

    def test_no_stop_echo_means_unconfirmed_time_never_retry(self):
        s=self.endpoint(stop_reply=False)
        self.assertTrue(s['pumpDuty']['unconfirmed'])
        self.assertFalse(s['stopAcknowledged'])
        self.assertNotIn('postStopReadback',s)

    def test_preflight_anomaly_blocks_all_writes_even_first_use(self):
        t=self.t
        t.pump[3]=251
        s=t.execute(state='fault')
        self.assertIsNone(s['positionAnomaly']['lastValidUl'])
        self.assertIsNone(s['pumpPositionUl'])
        self.assertFalse(t.commands)
        self.assertFalse(s['stopAttempted'])
        self.assertEqual(s['pumpDuty']['totalSec'],0)

    def test_position_preserved_if_adjacent_motion_response_is_missing(self):
        t=self.t
        def respond(p,r,f,answer):
            if p=='COM4' and f[1]==3 and ('COM4',4,5) in t.commands:
                if r==3:
                    return modbus.frame(bytes.fromhex("80 03 04 68 DC 00 05"))
                if r==7:
                    return b''
            return answer
        t.rig.filter=respond
        s=t.execute(state='fault')
        self.assertEqual(s['positionAnomaly']['raw'],26844)
        self.assertIsNone(s['positionAnomaly']['motion'])
        self.assertEqual(s['faultTransaction']['register'],7)
        self.assertEqual(t.commands[-1],('COM4',8,0))
        self.assertEqual(s['formalVolumeUl'],0)

    def test_range_fault_after_speed_echo_blocks_first_position_write(self):
        t=self.t
        def change(p,r,n):
            if p=='COM4' and r==3 and ('COM4',7,2) in t.commands:
                t.pump[3]=65535
        t.rig.on_read=change
        s=t.execute(state='fault')
        self.assertFalse(any(k==4 for _,k,_ in t.commands))
        self.assertEqual(s['positionAnomaly']['raw'],65535)
        self.assertEqual(s['pumpDuty']['totalSec'],0)
        self.assertEqual(t.commands.count(('COM4',8,0)),1)

    def test_valid_reversal_remains_a_fault_not_range_exception(self):
        t=self.t
        def change(p,r,n):
            if p=='COM4' and r==3 and ('COM4',4,5) in t.commands:
                t.pump[3]=6
        t.rig.on_read=change
        s=t.execute(state='fault')
        self.assertNotIn('positionAnomaly',s)
        self.assertIn('direction',s['error'])
        self.assertEqual(s['formalVolumeUl'],0)

    def test_recorder_unavailable_does_not_inhibit_stop(self):
        with patch.object(wire063,'start',side_effect=OSError('no diagnostics')):
            s=self.endpoint()
        self.assertNotIn('wireTrace',s)
        self.assertTrue(s['stopAcknowledged'])
        self.assertEqual(s['positionAnomaly']['raw'],26844)

    def test_estimates_cannot_forge_resume_fields(self):
        dst={}
        telemetry.restore(dict(stepFraction=1,pumpDuty=dict(totalSec=True,percent=100),
                               positionAnomaly=dict(capacityUl=99999,raw=42,targetRaw=0)),dst)
        self.assertEqual(dst,{})

    def test_hold_accounted_in_elapsed_not_motion(self):
        t=self.t
        t.project['steps'].append(dict(type='wait',id='cool',durationSec=12,label='Pause'))
        holds=[]
        def tick(dt):
            snap=t.runner.snapshot()
            if snap.get('phase')=='wait':
                holds.append((snap['pumpDuty'],snap['stepFraction']))
            t.advance(dt)
        t.runner.wait=tick
        s=t.execute()
        self.assertTrue(holds)
        self.assertEqual(len(set(h[0]['totalSec'] for h in holds)),1)
        self.assertTrue(all(h[0]['currentSec']==0 for h in holds))
        self.assertLess(holds[-1][0]['percent'],holds[0][0]['percent'])
        self.assertEqual([h[1] for h in holds],sorted(h[1] for h in holds))
        self.assertIn(.5,[h[1] for h in holds])
        self.assertGreater(s['pumpDuty']['totalSec'],0)
        self.assertLess(s['pumpDuty']['totalSec'],s['elapsedSeconds']-11)

    def test_prime_rinse_and_conditioning_include_all_strokes(self):
        self.assertEqual(telemetry.step_seconds(dict(type='prime',volumeUl=253,flowUlMin=120)),253)
        self.assertEqual(telemetry.step_seconds(dict(type='wash',cycles=2,volumeUl=50,flowUlMin=60,aspirateFlowUlMin=120)),150)
        self.assertEqual(telemetry.step_seconds(dict(type='infuse',conditioningCycles=2,conditioningUl=10,
            flowUlMin=60,aspirateFlowUlMin=120,transitionUl=20,volumeUl=100)),200)

    def test_stroke_timer_has_no_valve_or_wait_time(self):
        timer=telemetry.StrokeTimer()
        timer.begin(1)
        self.assertEqual(timer.view(6,6)['currentSec'],5)
        timer.end(8)
        timer.begin(20)
        self.assertEqual(timer.view(25,25)['longestSec'],7)
        timer.end(33)
        self.assertEqual(timer.view(50,50),dict(totalSec=20,currentSec=0,longestSec=13,percent=40,unconfirmed=False))
