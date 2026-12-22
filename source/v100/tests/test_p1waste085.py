"""Mock ports only. Repeat a P1 discharge fault, then verify the next chip rinse."""
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
import json
import executor as ex
import modbus
import service_guard
from desktop import VERSION
import test_loop073 as loops
import test_settled067 as recipes
from test_home079 import HOME

STOP=('COM4',8,0)
SWITCH=('COM5',2,8)
HARD=('COM4',4,65535)
NEXT=('COM5',2,7)

def simulate(test,mode='home',allowed=True,comm=True,*,steps=None,modify=None,timing=.0294):
    c=loops.PerDispense()
    test.addCleanup(c.doCleanups)
    c.setUp()
    c.script=[2,2 if mode=='both' else 0]
    t=c.t
    if comm:t.acks['autoCommResume']=True
    if allowed:t.acks['autoP1WasteRecovery']=True
    t.project['steps']=steps or [dict(recipes.infusion(),volumeUl=250,transitionUl=0,flowUlMin=60),
                      dict(recipes.wash(250,chip=True),flowUlMin=120,cycles=1)]
    c.inject=lambda n,k:t.pump.update({3:26844,4:0,8:0})
    t.homes=[]
    t.switches=[]
    t.checks=[]
    t.post=[]
    t.journal=[]
    original=t.rig.reply
    def reply(p,tx):
        if p=='COM4' and tx==HOME:
            t.rig.frames.append((p,tx))
            meta=json.loads((t.root/service_guard.PENDING).read_bytes())
            t.homes.append((meta['recoveryMode'],t.valve[1],t.valve[2],t.pump[3],t.pump[4],
                t.pump[8],t.pump[31],t.valve[31],meta['strokeIndex']))
            t.pump.update({3:0,4:0,8:0})
            if mode=='home_lost':return b''
            if mode=='cancel_home':t.runner.stop()
            if mode=='post_bad':t.pump[3]=26844
            if mode=='post_alarm':t.pump[31]=1
            return tx
        return original(p,tx)
    t.rig.reply=reply
    def respond(port,reg,req,reply):
        out=c.on_reply(port,reg,req,reply)
        if c.after_hit is not None:
            t.t+=timing
            if req[1]==6 and port=='COM4' and reg==8:
                if mode=='stop_lost':return b''
                if mode=='early_zero':c.inject=lambda n,k:None
            if req[1]==6 and port=='COM5' and reg==2 and req[5]==8:
                t.switches.append(c.number)
                if mode=='zero':t.pump.update({3:0,4:0,8:0})
                if mode=='switch_lost':return b''
                if mode=='switch_wrong':t.valve[2]=7
                if mode=='switch_held':t.valve[1]=1
                if mode=='switch_alarm':t.valve[31]=1
                if mode=='cancel_switch':t.runner.stop()
                if mode=='switch_motion':t.pump[8]=1
            if req[1]==6 and port=='COM5' and reg==2 and req[5]==7:
                t.journal.append([e.get('kind') for e in t.runner.status['events']][-4:])
            if t.switches and port=='COM4' and reg==3 and req[1]==3 and req[5]==2:
                if not t.homes:
                    t.checks.append(1)
                    if mode=='late_zero' and len(t.checks)==6:
                        t.pump[3]=0
                        return modbus.frame(bytes.fromhex('80 03 04 00 00 00 00'))
                elif len(t.homes)==1:
                    t.post.append(1)
                    if mode=='sixth' and len(t.post)==7:return b''
                    if mode=='lost_after' and len(t.post)>2:return b''
            if modify:return modify(t,c,port,reg,req,out)
        return out
    t.rig.filter=respond
    t.runner.start(t.project,t.acks,x1_check=t.check)
    t.runner.thread.join(10)
    test.assertFalse(t.runner.thread.is_alive())
    s=t.runner.snapshot()
    return t,s,t.runner.archive(s['runId'])

class Waste085(TestCase):
    def test_success(self):
        for mode in ('home','zero','both','late_zero','sixth'):
            with self.subTest(mode=mode):
                t,s,a=simulate(self,mode)
                self.assertEqual(s['state'],'completed',s.get('error'))
                count=1+(mode=='both')
                self.assertEqual(t.commands.count(STOP),count)
                self.assertEqual(t.commands.count(SWITCH),count)
                self.assertEqual(t.commands.count(HARD),0 if mode in ('zero','late_zero') else count)
                self.assertEqual(t.commands.count(('COM4',4,0)),2)
                self.assertEqual(s['autoP1WasteCount'],count)
                self.assertEqual(s['chipRinseVolumeUl'],250)
                self.assertEqual(t.journal[0],['automatic_zero_review','stroke_verified','step_completed','motion_intent'])
                self.assertFalse((t.root/service_guard.PENDING).exists())
                self.assertFalse(t.runner.record.marker.exists())
                self.assertEqual(s['valvePort'],8 if mode=='both' else 1)
                for i,actual in enumerate(t.homes):
                    self.assertEqual(actual,('auto_p1_waste_085',8,8,26844,0,0,0,0,2*i+2))
                reviews=[x['evidence']['p1Waste'] for x in a['events'] if x.get('kind')=='automatic_zero_review']
                self.assertEqual(len(reviews),count)
                for review in reviews:
                    self.assertEqual(len(review['rounds']),6)
                    for row in review['rounds']:
                        self.assertEqual((row['raw'],row['targetRaw'],row['motion'],row['valvePort'],row['valveTarget']),(0,0,0,8,8))
                if mode=='sixth':self.assertEqual(reviews[0]['reviewResets'][0]['discarded'],5)

    def test_independent_authority(self):
        for allowed in (False,True):
            for comm in (False,True):
                with self.subTest(allowed=allowed,comm=comm):
                    t,s,_=simulate(self,allowed=allowed,comm=comm)
                    self.assertEqual(s['state'],'completed' if allowed else 'fault',s.get('error'))
                    self.assertEqual(t.commands.count(HARD),int(allowed))
                    self.assertEqual(t.commands.count(SWITCH),int(allowed))
                    self.assertEqual(t.commands.count(NEXT),int(allowed))

    def test_stops_before_or_after_switch(self):
        for mode in ('stop_lost','switch_lost','switch_wrong','switch_held','switch_alarm',
                     'switch_motion','cancel_switch','home_lost','post_bad','post_alarm','cancel_home','lost_after'):
            with self.subTest(mode=mode):
                t,s,_=simulate(self,mode)
                self.assertIn(s['state'],('fault','stopped','interrupted'))
                self.assertTrue(t.runner.record.marker.exists())
                self.assertEqual(t.commands.count(STOP),1)
                self.assertEqual(t.commands.count(SWITCH),int(mode!='stop_lost'))
                self.assertNotIn(NEXT,t.commands)
                self.assertNotIn('autoP1WasteCount',s)
                home=mode in ('home_lost','post_bad','post_alarm','cancel_home','lost_after')
                self.assertEqual(t.commands.count(HARD),int(home))
                if home:
                    self.assertTrue((t.root/service_guard.PENDING).exists())
                    self.assertTrue(s['autoP8HomeUnconfirmed'])
                    reboot=ex.Runner(storage=t.root,app_version=VERSION)
                    self.assertTrue(reboot.snapshot()['recoveryRequired'])
                    self.assertTrue(reboot.snapshot()['autoP8HomeUnconfirmed'])

    def test_no_need_to_switch(self):
        t,s,_=simulate(self,'early_zero')
        self.assertEqual(s['state'],'completed')
        self.assertNotIn(SWITCH,t.commands)
        self.assertNotIn(HARD,t.commands)
        self.assertIn(NEXT,t.commands)

    def test_status_loss_while_arriving_or_after_home(self):
        for when in ('arrival','home','arrived_zero','flap','target_pending'):
            with self.subTest(when=when):
                fired=[]
                def change(t,c,port,reg,req,out):
                    if not t.switches or req[1]!=3:return out
                    if when=='home':
                        if t.homes and not fired and port=='COM4' and reg==27:
                            fired.append(1)
                            t.t+=.41
                            return b''
                    elif when=='flap' and t.valve[1]==8:
                        if port=='COM4' and reg==3 and req[5]==2:
                            fired.append(1)
                            if len(fired)==1 or len(fired)>=4:
                                t.pump[3]=0
                                return modbus.frame(bytes.fromhex('80 03 04 00 00 00 00'))
                            t.pump[3]=26844
                            return modbus.frame(bytes.fromhex('80 03 04 68 DC 00 00'))
                    elif not fired and port=='COM5' and reg==1:
                        fired.append(1)
                        if when=='target_pending':
                            return modbus.frame(bytes.fromhex('80 03 04 00 01 00 08'))
                        t.t+=.62
                        return b''
                    return out
                t,s,_=simulate(self,'zero' if when in ('arrived_zero','target_pending') else 'home',modify=change)
                self.assertTrue(fired)
                self.assertEqual(s['state'],'completed',s.get('error'))
                self.assertEqual(t.commands.count(SWITCH),1)
                self.assertEqual(t.commands.count(HARD),int(when in ('home','arrival')))
                self.assertEqual(t.commands.count(STOP),1)
                self.assertEqual(t.commands.count(NEXT),1)

    def test_cancel_or_fault_on_first_or_last_zero_row(self):
        for row in (1,6):
            for kind in ('motion','wrong_goal','cancel','alarm','wrong_port'):
                with self.subTest(row=row,kind=kind):
                    fired=[]
                    def change(t,c,port,reg,req,out):
                        if t.homes and req[1]==3 and not fired:
                            if len(t.post)==row and port=='COM5':
                                if kind=='wrong_port' and reg==1:
                                    fired.append(1)
                                    return modbus.frame(bytes.fromhex('80 03 04 00 01 00 01'))
                                if kind=='alarm' and reg==27:
                                    fired.append(1)
                                    return modbus.frame(out[:-4]+b'\0\1')
                            if len(t.post)==row+1 and port=='COM4':
                                if kind=='cancel' and reg==7:
                                    fired.append(1)
                                    t.runner.stop()
                                if (kind,reg) in (('motion',7),('wrong_goal',3)):
                                    fired.append(1)
                                    return modbus.frame(out[:-3]+b'\1')
                        return out
                    t,s,_=simulate(self,modify=change)
                    self.assertTrue(fired)
                    self.assertNotEqual(s['state'],'completed')
                    self.assertEqual(t.commands.count(HARD),1)
                    self.assertEqual(t.commands.count(STOP),1)
                    self.assertNotIn(NEXT,t.commands)

    def test_log_must_be_durable_before_next_action(self):
        for stage in ('automatic_p1_waste_intent','automatic_p1_waste_selected',
                      'automatic_p1_home_intent','automatic_zero_review','stroke_verified'):
            with self.subTest(stage=stage):
                from run_record import RunRecord
                orig=RunRecord.append
                failed=[]
                def append(rec,obj):
                    if obj.get('kind')==stage and obj.get('strokeIndex')==2 and not failed:
                        failed.append(1)
                        raise OSError('Simulated full disk')
                    return orig(rec,obj)
                with patch.object(RunRecord,'append',append):
                    t,s,_=simulate(self)
                self.assertTrue(failed)
                self.assertEqual(s['state'],'fault')
                self.assertNotIn(NEXT,t.commands)
                self.assertEqual(t.commands.count(STOP),1)
                self.assertEqual(t.commands.count(SWITCH),int(stage!='automatic_p1_waste_intent'))
                self.assertEqual(t.commands.count(HARD),int(stage in ('automatic_zero_review','stroke_verified')))
    def test_sixth_loss_after_4s_zero_monitor(self):
        from test_home079 import Optical079
        import p8home079
        for mode in ('delivery','p8','post'):
            with self.subTest(mode=mode):
                f=Optical079()
                self.addCleanup(f.doCleanups)
                f.setUp()
                t=f.t
                t.acks['autoCommResume']=True
                start,failed,calls=[],[],[]
                original=p8home079.EndpointWatch.wait_zero
                def watch(obj,*args):
                    phase,at=args[-2:]
                    if phase=={'delivery':'original','p8':'preHome','post':'postHome'}[mode]:
                        start.append(at)
                    return original(obj,*args)
                base=t.rig.filter
                def resp(p,reg,tx,out):
                    out=base(p,reg,tx,out)
                    if start:
                        t.t+=.0294
                        if p=='COM4' and reg==3 and tx[1]==3 and t.t-start[0]>=3.4:
                            calls.append(t.t-start[0])
                            t.pump[3]=0
                            out=modbus.frame(bytes.fromhex("80 03 04 00 00 00 00"))
                        if p=='COM4' and reg==7 and len(calls)==7 and not failed:
                            failed.append(t.t-start[0])
                            return b''
                    return out
                t.rig.filter=resp
                if mode=='post':
                    def setup():t.pump[3]=26844
                    f.on_send=setup
                steps=[recipes.infusion()] if mode=='delivery' else [recipes.wash(100)]
                with patch.object(p8home079.EndpointWatch,'wait_zero',watch):
                    s=f.run_case([2],steps)
                self.assertTrue(4<failed[0]<5<calls[12]<6.5)
                self.assertEqual(s["level2Review"]["communicationResets"][0]["discarded"],5)
                self.assertEqual(t.commands.count(HARD),int(mode=='post'))
                self.assertEqual(t.commands.count(STOP),1)
