"""Production engine, mock COM4/5. No device or operator record is written."""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
import executor as ex
from desktop import VERSION
import modbus as mb
import test_auto036 as wire
from test_field082 import case

STOP=('COM4',8,0)
DISPENSE=('COM4',4,0)

class Scenario:
    """An accepted endpoint, then lost data, or a lost valve check."""
    def __init__(self,test,branch='ack',*,opt=True,per_stroke=False,setup=None,fault='pump',trip=6):
        self.t=t=wire.LinkedFlow()
        test.addCleanup(t.doCleanups)
        t.setUp()
        test.addCleanup(t.tearDown)
        test.enterContext(patch.object(ex,'time',SimpleNamespace(monotonic=lambda:t.t,sleep=t.advance)))
        t.runner.app_version=VERSION
        t.project['steps']=case('0.8.1')['steps']
        if opt:
            t.acks['autoCommResume']=True
        t.rig.filter=self.respond
        self.branch=branch
        self.per_stroke=per_stroke
        self.fault=fault
        self.trip=trip
        self.active=self.arm=self.proving=False
        self.targets=self.lost=self.proof=self.sid=self.split_checks=0
        self.stop_id=mb.read_request(128,27,3)
        self.probes=[]
        if setup: setup(t)

    def run(self):
        t=self.t
        t.runner.start(t.project,t.acks,x1_check=t.check)
        t.runner.thread.join(8)
        assert not t.runner.thread.is_alive()
        self.status=t.runner.snapshot()
        return self.status

    def respond(self,p,reg,tx,a):
        t=self.t
        t.t+=.019
        if tx[1]==6:
            if p=='COM4' and reg==4 and tx[4:6]==bytes(2):
                self.targets+=1
                self.active=self.per_stroke or self.targets==1
                self.proving=self.arm=False
                self.proof=self.lost=0
                if self.branch=='write_lost': return b''
            if p=='COM4' and reg==8:
                if self.branch=='noecho':
                    self.proving=True
                    return b''
                if self.branch=='reject': return mb.frame(bytes.fromhex("80 86 02"))
                self.proving=True
            return a
        if p=='COM4' and tx==self.stop_id:
            self.sid+=1
            self.active=False
            if self.branch in ('prevented','tail','badid','wrong','wrongtail'):
                self.proving=True
                if self.branch=='badid': return mb.frame(bytes.fromhex("80 03 06 00 80 00 04 00 01"))
                if self.branch=='wrong': return mb.frame(bytes.fromhex("81 03 06 00 80 00 04 02 00"))
                if self.branch=='wrongtail': return bytes.fromhex('00 F0 FF')
                if self.branch=='tail': return mb.frame(bytes((128,3,4,0,t.pump[7],0,0)))[-3:]
                return b''
            return a
        if self.active:
            if p=='COM4' and reg==7 and tx[5]==2:
                if self.arm and self.fault in ('pump','split1','split2'):
                    self.lost+=1
                    if self.branch=='exception':return mb.frame(bytes.fromhex('80 83 02'))
                    if self.branch=='crc': return a[:-1]+bytes([a[-1]^1])
                    if self.branch=='fragment':return a[:2]
                    if self.branch=='cancel':
                        t.runner.stop()
                    return b''
                self.arm=True
                return mb.frame(bytes((128,3,4,0,t.pump[7],0,1)))
            if self.lost and self.fault in ('split1','split2') and p=='COM5' and reg==1:
                self.split_checks+=1
                if self.split_checks==int(self.fault[-1]):return b''
            if self.lost and self.fault=='pump' and p=='COM4' and reg==27:
                return b'' # secondary FC03 failure after retry
            if self.arm and self.fault=='valve' and p=='COM5' and reg==1:
                self.lost+=1
                return b''
        if self.proving:
            if p=='COM5' and reg==27:
                self.proof+=1
            if 1<=self.proof<=6:
                self.probes.append((p,reg,tx[5]))
            if self.proof==self.trip:
                if p=='COM5' and reg==27:
                    if self.branch=='delay': t.t+=.58
                    if self.branch=='port_gone':t.rig.ports.clear()
                    if self.branch=='missing':return b''
                    if self.branch=='alarm':return mb.frame(a[:-4]+b'\0\1')
                    if self.branch=='marker': t.runner.record.marker.write_bytes(b'changed\n')
                if p=='COM5' and reg==1 and self.branch=='valve':return mb.frame(bytes.fromhex("80 03 04 00 08 00 08"))
                if p=='COM4' and reg==27 and self.branch=='pump_alarm':return mb.frame(a[:-4]+b'\0\1')
                if p=='COM4' and reg==3 and self.branch in ('position','goal','outlier'):
                    return mb.frame(bytes.fromhex('80 03 04 '+{'position':'00 01 00 00','goal':'00 00 00 01','outlier':'68 DC 00 00'}[self.branch]))
                if p=='COM4' and reg==7:
                    if self.branch=='motion':return mb.frame(bytes.fromhex('80 03 04 00 01 00 01'))
                    if self.branch=='speed':return mb.frame(bytes.fromhex('80 03 04 00 02 00 00'))
                    if self.branch=='halt': t.runner.stop()
                    if self.branch=='storage': t.runner.update(storageError='disk error')
            if self.proof==6 and p=='COM4' and reg==7:
                self.proving=False
        return a

class CommTest(TestCase):
    def verified(self,expected='acknowledged',**kwargs):
        c=Scenario(self,**kwargs)
        s=c.run()
        self.assertEqual(s['state'],'completed', (s.get('error'),str(s.get('lastCommFailure'))[-230:]))
        self.assertFalse(c.t.runner.record.marker.exists())
        self.assertNotIn('stopAttempted',s)
        n=2 if c.per_stroke else 1
        self.assertEqual(s.get('autoCommResumeCount'),n)
        self.assertEqual(c.sid,n)
        self.assertEqual(c.t.commands.count(STOP),0 if expected=='prevented' else n)
        self.assertEqual(c.t.commands.count(DISPENSE),2)
        self.assertEqual([v for p,k,v in c.t.commands if p=='COM5'],[2,1,7,1])
        self.assertEqual([v for p,k,v in c.t.commands if p=='COM4' and k==4],[50,0,60,0])
        self.assertEqual(s['chipRinseVolumeUl'],60)
        arc=c.t.runner.archive(s['runId'])
        self.assertEqual(arc['summary']['autoCommResumeCount'],n)
        events=[ev for ev in arc['events'] if ev.get('kind')=='automatic_comm_review']
        self.assertEqual([ev['strokeIndex'] for ev in events],[2,4][:n])
        proof=[('COM5',27,5),('COM5',29,1),('COM5',1,2),('COM4',27,5),('COM4',29,1),('COM4',3,2),('COM4',7,2)]
        self.assertEqual(c.probes,proof*(6*n))
        for ev in events:
            data=ev['evidence']
            self.assertEqual(data['stopDisposition'],expected)
            self.assertIs(data['stopWritePrevented'],expected=='prevented')
            self.assertIs(data['stopAcknowledged'],expected=='acknowledged')
            self.assertIs(ev['volumeConfirmed'],False)
            self.assertEqual(len(data['rounds']),6)
            self.assertTrue(all(row['motion']==row['targetRaw']==row['positionRaw']==0 and
                row['valveTarget']==row['valvePort']==1 for row in data['rounds']))
        verified=[ev for ev in arc['events'] if ev.get('kind')=='stroke_verified' and ev.get('commReviewed')]
        self.assertEqual(len(verified),n)
        self.assertTrue(all(e['volumeConfirmed'] is e['reviewedZero'] is False for e in verified))
        return c
    def test_noecho_per_stroke(self):self.verified("sent_no_echo",branch="noecho",per_stroke=True)
    def test_new_084_recoverable_cases(self):
        for branch in ("delay","missing","outlier"):
            with self.subTest(branch=branch):
                c=Scenario(self,branch)
                s=c.run()
                self.assertEqual(s["state"],"completed",str(s.get('lastCommFailure'))[-220:])
                self.assertEqual(c.t.commands.count(STOP),1)
                self.assertEqual(len(s["lastCommReview"]["rounds"]),6)
                self.assertEqual(s["lastCommReview"]["reviewResetCount"],1)
                self.assertEqual(s["lastCommReview"]["reviewResets"][0]["discarded"],5)
    def test_ack(self):self.verified()
    def test_prevented(self):self.verified('prevented',branch='prevented')
    def test_both_strokes(self):self.verified(per_stroke=True)
    def test_both_prevented(self):self.verified('prevented',per_stroke=True,branch='prevented')
    def test_both_split_rounds(self):
        for mode in ("split1","split2"):
            with self.subTest(mode=mode):self.verified(fault=mode)
    def test_permitted_p8_and_conditioning(self):
        from test_settled067 import wash
        def setup(t):
            t.project["steps"][0].update(conditioningUl=20,conditioningCycles=1)
            t.project["steps"].append(wash(50,cycles=2))
            t.acks["autoP8Home"]=True
        c=Scenario(self,per_stroke=True,branch="prevented",setup=setup)
        s=c.run()
        self.assertEqual(s["state"],"completed",s.get("error"))
        self.assertEqual(s["autoCommResumeCount"],5)
        self.assertEqual(c.t.commands.count(STOP),0)
        self.assertEqual(c.t.commands.count(DISPENSE),5)
        self.assertNotIn(("COM4",4,65535),c.t.commands)
        a=c.t.runner.archive(s["runId"])
        self.assertEqual([(x["phase"],x["portId"]) for x in a["events"] if x.get("kind")=="automatic_comm_review"],
                         [("conditioning",8),("delivery",1),("chip_rinse",1),("wash",8),("wash",8)])
    def test_prior_unresolved_stop_7_8_suffix(self):
        # Lose identity, then 7/8, then receive the 3-byte stationary
        # suffix during STOP ID. Its bytes do not count as one fresh round.
        c=Scenario(self,branch="tail",per_stroke=True)
        orig=c.respond
        def replies(p,reg,tx,a):
            if c.active and c.arm and p=="COM4" and reg==27 and tx[5]==5 and not c.lost:
                c.lost=1
                c.fault="identity"
                return b""
            if c.active and c.lost and p=="COM4" and reg==7 and tx[5]==2:
                return b""
            return orig(p,reg,tx,a)
        c.t.rig.filter=replies
        s=c.run()
        self.assertEqual(s["state"],"completed",(s.get("error"),s.get("stopError")))
        self.assertEqual(c.t.commands.count(STOP),0)
        self.assertEqual(s["autoCommResumeCount"],2)
        self.assertEqual(s["lastCommReview"]["stopDisposition"],"prevented")
        self.assertEqual(len(c.probes),84)
    def test_valve(self):self.verified(fault='valve')
    def test_no_permission(self):
        c=Scenario(self,opt=False)
        self.assertEqual(c.run()['state'],'fault')
        self.assertEqual(c.t.commands.count(STOP),1)
        self.assertNotIn(("COM5",29,1),c.probes) # old manual route retains its own diagnostic reads
        self.assertNotIn("autoCommResumeCount",c.status)
    def test_no_automatic_movement(self):
        for branch in ('write_lost','wrong','wrongtail','badid','exception','crc','fragment','cancel','reject',
                       'alarm','marker','valve','pump_alarm','position','goal','motion',
                       'speed','halt','storage','port_gone'):
            with self.subTest(branch=branch):
                c=Scenario(self,branch)
                s=c.run()
                self.assertNotEqual(s['state'],'completed')
                self.assertTrue(c.t.runner.record.marker.exists())
                self.assertLessEqual(c.t.commands.count(STOP),1)
                self.assertEqual(c.t.commands.count(DISPENSE),1)
                self.assertNotIn('autoCommResumeCount',s)
                self.assertNotIn(('COM5',2,7),c.t.commands)
                self.assertNotIn(('COM4',4,65535),c.t.commands)
