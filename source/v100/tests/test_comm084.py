"""V0.8.4 silent STOP and review resets. All transports are in memory."""
from unittest import TestCase
from unittest.mock import patch
import executor as ex
import modbus as mb
import test_loop073 as loops
import test_home079 as optical
import test_manual034 as uart
import test_settled067 as recipe
from test_comm083 import Scenario, STOP, DISPENSE

CMD=mb.write_request(128,8,0)

def outlier(test,kind,port=1,trip=6):
    """Return live test object and archive for independent Check verification."""
    c=loops.PerDispense()
    test.addCleanup(c.doCleanups)
    c.setUp()
    c.script=[1 if kind.startswith("level1") else 2]
    t=c.t
    t.acks["autoCommResume"]=True
    t.project["steps"]=[recipe.infusion() if port==1 else recipe.wash()]
    fired=[]
    def respond(p,reg,tx,reply):
        result=c.on_reply(p,reg,tx,reply)
        if tx==CMD and p=="COM4" and kind in ("noecho","level1-noecho"):
            return b""
        if c.after_hit is not None and tx[1]==3 and not fired:
            if ((kind=="post" and c.stops and p=="COM4" and reg==8)
                or (kind=="level1-noecho" and not c.stops and c.after_hit==1 and reg==7)
                or (kind=="group" and c.stops and c.after_hit==trip and reg==7)):
                fired.append(reg)
                return b""
        return result
    t.rig.filter=respond
    s=t.execute()
    test.assertEqual(t.commands.count(STOP),1)
    test.assertEqual(t.commands.count(DISPENSE),1)
    test.assertNotIn(("COM4",4,65535),t.commands)
    if kind!="noecho":
        test.assertTrue(fired)
    return t,t.runner.archive(s["runId"])


class Review084(TestCase):
    def test_26844_lost_stop_or_poststop(self):
        for port in (1,8):
            for branch in ("noecho","post","level1-noecho"):
                with self.subTest(port=port,branch=branch):
                    t,arc=outlier(self,branch,port)
                    data=arc['summary']['lastCommReview']
                    self.assertEqual(data['anomaly']['raw'],26844)
                    self.assertEqual(data['stopDisposition'],'acknowledged' if branch=='post' else 'sent_no_echo')
                    self.assertEqual(len(data['rounds']),6)
                    self.assertEqual(data['reviewResetCount'],int(branch=="post"))
                    self.assertEqual(t.commands.count(STOP),1)
    def test_26844_restart_at_each_round(self):
        for trip in range(1,7):
            with self.subTest(trip=trip):
                t,arc=outlier(self,"group",trip=trip)
                data=arc['summary']['lastCommReview']
                self.assertEqual(data['reviewResets'][0]["discarded"],trip-1)
                self.assertEqual(len(data['rounds']),6)
                self.assertEqual(data['stopDisposition'],'acknowledged')
    def test_p8_no_home_replay_after_review_loss(self):
        for trip in range(1,7):
            with self.subTest(trip=trip):
                home=optical.Optical079()
                home.setUp()
                try:
                    t=home.t
                    t.acks["autoCommResume"]=True
                    base=t.rig.filter
                    seen=[]
                    def reply(p,reg,tx,a):
                        out=base(p,reg,tx,a)
                        if home.seen and p=="COM4" and reg==7 and tx[1]==3:
                            seen.append(1)
                            # First sample is still the HOME motion observation.
                            if len(seen)==1+trip:return b""
                        return out
                    t.rig.filter=reply
                    s=home.run_case([2])
                    self.assertEqual(s.get("autoP8HomeCount"),1)
                    self.assertEqual(t.commands.count(STOP),1)
                    self.assertEqual(t.commands.count(("COM4",4,65535)),1)
                    self.assertEqual(len(s['level2Review']['communicationResets']),1)
                    self.assertFalse(t.runner.record.marker.exists())
                finally:home.doCleanups()
    def test_lost_stop_without_consent(self):
        c=Scenario(self,"noecho",opt=False)
        s=c.run()
        self.assertEqual(s["state"],"fault")
        self.assertEqual(c.t.commands.count(STOP),1)
        self.assertNotIn("lastCommReview",s)
    def test_persistent_loss_no_repeat(self):
        for role in ('COM4','COM5'):
            with self.subTest(role=role):
                c=Scenario(self,'noecho')
                def respond(p,reg,tx,reply):
                    out=c.respond(p,reg,tx,reply)
                    return b'' if c.sid and tx!=c.stop_id and p==role and tx[1]==3 else out
                c.t.rig.filter=respond
                s=c.run()
                self.assertEqual(s['state'],'fault')
                self.assertTrue(c.t.runner.record.marker.exists())
                self.assertEqual(c.t.commands.count(STOP),1)
                self.assertEqual(c.t.commands.count(DISPENSE),1)
                self.assertNotIn('lastCommReview',s)
                self.assertLessEqual(s["lastCommFailure"]["reviewResetCount"],64)
                self.assertGreater(s["lastCommFailure"]["reviewResetCount"],1)
    def test_partial_crc_wrong_exception_stop(self):
        for rx in (CMD[:5],CMD[:-1]+b"\x99",mb.write_request(128,7,1),mb.frame(bytes.fromhex('80 86 03'))):
            with self.subTest(rx=rx):
                c=Scenario(self,'noecho')
                def respond(p,reg,tx,reply):
                    out=c.respond(p,reg,tx,reply)
                    return rx if tx==CMD else out
                c.t.rig.filter=respond
                s=c.run()
                self.assertEqual(s['state'],'fault')
                self.assertFalse(s.get("stopWritePrevented"))
                self.assertEqual(c.t.commands.count(STOP),1)
                self.assertEqual(c.t.commands.count(DISPENSE),1)
    def test_partial_stop_transmit(self):
        c=Scenario(self,'noecho')
        write=uart.Wire.write
        def short(bus,data):
            n=write(bus,data)
            return 4 if data==CMD else n
        with patch.object(uart.Wire,"write",short):
            s=c.run()
        self.assertEqual(s['state'],'fault')
        self.assertFalse(s["stopWritePrevented"])
        self.assertEqual(c.t.commands.count(STOP),1)
    def test_quarantine_stop(self):
        for late in (CMD,CMD[:3],CMD+CMD,b'garbage',mb.frame(bytes.fromhex("80 86 02")),None):
            with self.subTest(late=late):
                c=Scenario(self,'noecho')
                quarantine=mb.RTUClient.quarantine
                def inject(bus,already=b''):
                    if late is None: raise mb.LineNotQuiet("noisy")
                    bus._serial.buffer.extend(late)
                    return quarantine(bus,already)
                with patch.object(mb.RTUClient,"quarantine",inject):
                    s=c.run()
                self.assertEqual(c.t.commands.count(STOP),1)
                self.assertEqual(s["state"],"completed" if late==CMD else "fault")
                self.assertFalse(s.get("stopWritePrevented"))
                if late==CMD:
                    self.assertTrue(s["lastCommReview"]["stopLateEcho"])
                    self.assertFalse(s["lastCommReview"]["stopAcknowledged"])
                    self.assertEqual(len(s["lastCommReview"]["rounds"]),6)
    def test_late_alarm_or_incomplete_or_good(self):
        for tail in ("good","alarm","wrong","partial","extra","exception"):
            with self.subTest(tail=tail):
                c=Scenario(self,'missing',trip=2)
                quarantine=mb.RTUClient.quarantine
                def inject(bus,already=b''):
                    msg=bytes.fromhex('80 03 0A 00 80 00 04 00 01 01 00 00 00')
                    frames=dict(good=mb.frame(msg),alarm=mb.frame(msg[:-1]+b'\1'),
                           wrong=mb.frame(msg[:8]+b'\2'+msg[9:]),partial=msg[:3],
                           extra=mb.frame(msg)+b'X',exception=mb.frame(bytes.fromhex('80 83 02')))
                    bus._serial.buffer.extend(frames[tail])
                    return quarantine(bus,already)
                with patch.object(mb.RTUClient,"quarantine",inject): s=c.run()
                self.assertEqual(s["state"],"completed" if tail=="good" else "fault")
                self.assertEqual(c.t.commands.count(STOP),1)
                if tail=="good":
                    self.assertEqual(s["lastCommReview"]["reviewResets"][0]["lateBytes"],15)
    def test_multiple_gaps_and_expiry(self):
        for expire in (True,False):
            with self.subTest(expire=expire):
                c=Scenario(self,'noecho')
                calls=[]
                def respond(p,reg,tx,reply):
                    out=c.respond(p,reg,tx,reply)
                    if c.sid and p=='COM4' and reg==7 and tx[1]==3:
                        calls.append(1)
                        if len(calls) in (2,5,9):
                            if expire: c.t.t+=1.45
                            return b''
                    return out
                c.t.rig.filter=respond
                s=c.run()
                self.assertEqual(s["state"],"fault" if expire else "completed")
                self.assertEqual(c.t.commands.count(STOP),1)
                if not expire:
                    self.assertEqual([r["discarded"] for r in s['lastCommReview']['reviewResets']],[1,2,3])
                    self.assertEqual(len(s["lastCommReview"]["rounds"]),6)
                    self.assertLessEqual(s["lastCommReview"]["reviewElapsedMs"],5000)
    def test_six_round_timeout_must_not_hide_wrong_position(self):
        c=Scenario(self,"noecho")
        def inject(p,reg,tx,reply):
            out=c.respond(p,reg,tx,reply)
            if p=='COM4' and c.proof==4 and reg==3:return mb.frame(bytes.fromhex('80 03 04 00 02 00 00'))
            if p=='COM4' and c.proof==4 and reg==7:return b''
            return out
        c.t.rig.filter=inject
        s=c.run()
        self.assertEqual(s["state"],"fault")
        self.assertEqual(c.t.commands.count(STOP),1)
        self.assertNotIn('autoCommResumeCount',s)
