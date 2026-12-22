"""Idle-only checks after a committed stroke, real engine and in-memory RTU."""
from unittest import TestCase
from unittest.mock import patch
import modbus
from test_comm083 import Scenario, DISPENSE, STOP
import test_loop073


class IdleBoundary(TestCase):
    def exercise(self,branch="ack",lost=("COM4",27),fault=None,*,opt=True,idx=2,setup=None):
        c=Scenario(self,branch,opt=opt,setup=setup)
        t=c.t
        seen=[]
        original=c.respond
        def replies(p,r,tx,a):
            state=t.runner.status
            if state.get("motion") is None and state.get("strokeIndex")==idx and tx[1]==3:
                if not seen and (p,r)==lost:
                    seen.append(len(t.rig.frames))
                    if fault=="crc": return a[:-1]+bytes((a[-1]^1,))
                    if fault=="partial": return a[:2]
                    if fault=="marker": t.runner.record.marker.write_bytes(b"changed\n")
                    if fault=="cancel": t.runner.stop()
                    if fault=="too_late": t.t+=1.501
                    if fault=="adapter": t.rig.ports.clear()
                    return b""
                if seen:
                    if fault=="missing": return b""
                    if fault=="wrong" and (p,r)==("COM5",1):return modbus.frame(bytes.fromhex("80 03 04 00 08 00 08"))
                    if fault=="moving" and (p,r)==("COM4",7):return modbus.frame(bytes.fromhex("80 03 04 00 01 00 01"))
                    if fault=="speed" and (p,r)==("COM4",7):return modbus.frame(bytes.fromhex("80 03 04 00 02 00 00"))
                    if fault=="position" and (p,r)==("COM4",3):return modbus.frame(bytes.fromhex("80 03 04 00 01 00 00"))
                    if fault=="alarm" and r==27:return modbus.frame(a[:-4]+b"\x00\x01")
                    if fault=="stale":t.t+=.500
                    if fault=="repeat" and len(t.rig.frames)-seen[0]==9:return b""
            if branch=="plain": return a
            return original(p,r,tx,a)
        t.rig.filter=replies
        s=c.run()
        self.assertEqual(len(seen),1,(s.get("error"),s.get("lastCommFailure")))
        return c,s,t.rig.frames[seen[0]:]

    def test_one_response_lost_after_verified_discharge(self):
        for branch in ("plain","ack","prevented","noecho"):
            for where in (("COM4",27),("COM4",3),("COM4",7),("COM5",27),("COM5",1)):
                with self.subTest(branch=branch,where=where):
                    c,s,frames=self.exercise(branch,where)
                    self.assertEqual(s["state"],"completed",s.get("error"))
                    self.assertEqual(c.t.commands.count(STOP),int(branch in ("ack","noecho")))
                    self.assertEqual(c.t.commands.count(DISPENSE),2)
                    self.assertEqual(s["chipRinseVolumeUl"],60)
                    self.assertTrue(all(tx[1]==3 for _,tx in frames[:7]))
                    fresh=next(tx for p,tx in frames if p==where[0])
                    self.assertNotEqual(fresh[5],5 if where[1]==27 else 2)
                    log=c.t.runner.archive(s["runId"])["summary"]["boundaryReadRetries"]
                    self.assertEqual(len(log),1)
                    self.assertEqual((log[0]["strokeIndex"],log[0]["register"]),(2,where[1]))
                    self.assertTrue(log[0]["isolated"])

    def test_end_of_schedule(self):
        c,s,frames=self.exercise("plain",("COM5",1),idx=4)
        self.assertEqual(s["state"],"completed")
        self.assertEqual(s["lastCompletedStepId"],c.t.project["steps"][-1]["id"])
        self.assertTrue(all(tx[1]==3 for _,tx in frames))
        self.assertFalse(c.t.runner.record.marker.exists())

    def test_failures_do_not_trigger_second_stop(self):
        for fault in ("missing","partial","crc","wrong","moving","position","speed","alarm","cancel",
                      "marker","adapter","stale","too_late","repeat"):
            with self.subTest(fault=fault):
                c,s,frames=self.exercise("noecho",fault=fault)
                self.assertNotEqual(s["state"],"completed")
                self.assertTrue(c.t.runner.record.marker.exists())
                self.assertEqual(c.t.commands.count(STOP),1)
                self.assertEqual(c.t.commands.count(DISPENSE),1)
                self.assertTrue(all(tx[1]==3 for _,tx in frames))

    def test_unauthorized_and_late_alarm(self):
        c,s,_=self.exercise("plain",opt=False)
        self.assertEqual(s["state"],"fault")
        self.assertNotIn("boundaryReadRetries",s)
        late=modbus.frame(bytes.fromhex("80 03 0A 00 80 00 04 02 00 01 00 00 01"))
        with patch.object(modbus.RTUClient,"quarantine",return_value=late):
            c,s,_=self.exercise("plain")
            self.assertEqual(s["state"],"fault")
            self.assertNotIn("boundaryReadRetries",s)

    def test_next_actual_target_independently_arms_stop(self):
        for branch in ("ack","noecho"):
            for lost in (7,4):
                with self.subTest(branch=branch, lost=lost):
                    c=Scenario(self,branch)
                    t=c.t
                    def lost_write(p,r,tx,a):
                        if t.runner.status.get("strokeIndex")==3 and p=="COM4" and r==lost and tx[1]==6:
                            return b""
                        return c.respond(p,r,tx,a)
                    t.rig.filter=lost_write
                    s=c.run()
                    self.assertEqual(s["state"],"fault")
                    self.assertEqual(t.commands.count(STOP),2 if lost==4 else 1)
                    self.assertEqual(t.commands.count(("COM4",4,60)),int(lost==4))

    def test_level_two_receipt_consumes_prior_stop(self):
        c=test_loop073.PerDispense()
        self.addCleanup(c.doCleanups)
        c.setUp()
        c.t.acks["autoCommResume"]=True
        c.script=[2]
        def reply(p,r,tx,a):
            if c.stops and c.t.runner.status.get("motion") is None and tx[1]==3:
                return b""
            return c.on_reply(p,r,tx,a)
        c.t.rig.filter=reply
        s=c.t.execute(state="fault")
        self.assertEqual(s["zeroReviewCounts"]["level2"],1)
        self.assertEqual(c.t.commands.count(STOP),1)
