"""Dual-USB X1 production runner and codec, no devices. Tests never use a physical port."""
from copy import deepcopy
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
import executor
import modbus
import zero064
import test_auto036 as fixture


STOP = ("COM4", 8, 0)
OUT = ("COM4", 4, 0)
BASE = [("COM5",2,2),("COM4",7,2),("COM4",4,5),("COM5",2,1),("COM4",7,1),OUT]
ROUND = [("COM4",27),("COM4",3),("COM4",7),("COM5",27),("COM5",1)]


class ZeroProof(TestCase):
    def setUp(self):
        self.t = t = fixture.LinkedFlow()
        self.addCleanup(t.doCleanups)
        t.setUp()
        self.addCleanup(t.tearDown)
        t.runner.app_version = "0.6.4"
        self.enterContext(patch.object(executor,"time", SimpleNamespace(
            sleep=lambda dt:setattr(t,"t",t.t+dt), monotonic=lambda:t.t)))
        self.active, self.stopped = [], []
        self.after = False
        self.prev = [(1,0,1,1)]
        self.bad = (26844,0,1,0)
        self.back = [(0,0,1,0)]*3
        self.stop_sample = (0,0,1,0)
        self.response = lambda port,reg,frame,answer: answer
        self.delay = 0.
        self.count = 0
        self.side_effect = lambda idx: None
        def consume(port, reg, n):
            if self.after:
                self.stopped.append((port,reg))
            elif t.commands and t.commands[-1] == OUT:
                reviewing = (t.runner.status.get("zeroReview") or {}).get("state") == "checking"
                if reviewing:
                    self.active.append((port,reg))
                    t.t += self.delay
                    self.side_effect(len(self.active))
                if port == "COM4" and reg == 3:
                    seq = self.prev+[self.bad]+self.back
                    v = seq[self.count] if self.count < len(seq) else (0,0,1,0)
                    self.count += 1
                    t.pump.update(dict(zip((3,4,7,8), v)))
        def reply(port,reg,frame,answer):
            if frame[1]==6 and port=="COM4" and reg==8:
                self.after = True
                t.pump.update(dict(zip((3,4,7,8), self.stop_sample)))
            return self.response(port,reg,frame,answer)
        t.rig.filter, t.rig.on_read = reply, consume

    def run_stroke(self, expected="fault", *, writes=True):
        t = self.t
        s = t.execute(state=expected)
        if writes:
            self.assertEqual(t.commands, BASE+([] if expected=="completed" else [STOP]))
        self.assertFalse(s["physicalStopConfirmed"])
        self.assertEqual(s["recoveryRequired"], expected!="completed")
        self.assertEqual(t.runner.archive(s["runId"])["summary"].get("zeroReview"),s.get("zeroReview"))
        if expected!="completed":
            self.assertLess(s["formalVolumeUl"], 4)
            self.assertEqual(s["positionAnomaly"]["raw"],self.bad[0])
            self.assertEqual(s["positionAnomaly"]["lastValidAt"],s["lastPumpSampleAt"])
            self.assertIsNone(s["pumpAgeSeconds"])
        return s

    def test_exact_three_rounds_follow_one_moving_at_one(self):
        s = self.run_stroke("completed")
        self.assertEqual(s["formalVolumeUl"],4)
        self.assertNotIn("positionAnomaly",s)
        self.assertEqual(self.active,ROUND*3)
        self.assertEqual(s["zeroReview"]["samples"],3)
        self.assertEqual(s["zeroReview"]["state"],"verified")
        self.assertNotIn("postStopReview",s)

    def test_prior_zero_stopped_does_not_count_toward_three(self):
        self.prev=[(0,0,1,0)]
        self.run_stroke("completed")
        self.assertEqual(self.active,ROUND*3)

    def test_moving_anomaly_stops_before_review_even_with_previous_zeros(self):
        self.prev+=[(0,0,1,1)]*5
        self.bad=(26844,0,1,1)
        s=self.run_stroke()
        self.assertNotIn("zeroReview",s)
        self.assertEqual(self.active,[])
        self.assertEqual(s["positionAnomaly"]["movingAtTargetSamples"],5)
        self.assertEqual(s["postStopReview"]["state"],"verified")
        self.assertEqual(self.stopped,[("COM4",27),("COM4",8)]*2 + ROUND*3)
        self.assertEqual(s["formalVolumeUl"],3)

    def test_first_in_stroke_position_anomalous(self):
        self.prev=[]
        self.assertNotIn("zeroReview",self.run_stroke())

    def test_previously_stalled_one_short_is_not_near(self):
        self.prev=[(1,0,1,0)]
        self.assertNotIn("zeroReview",self.run_stroke())

    def test_previous_two_moving_not_eligible(self):
        self.prev=[(2,0,1,1)]
        self.assertNotIn("zeroReview",self.run_stroke())

    def test_wrong_rate_before_review(self):
        self.bad=(26844,0,2,0)
        self.assertNotIn("zeroReview",self.run_stroke())

    def test_wrong_target_before_review(self):
        self.bad=(26844,1,1,0)
        self.assertNotIn("zeroReview",self.run_stroke())

    def test_home_target_not_eligible(self):
        self.bad=(26844,65535,1,0)
        self.assertNotIn("zeroReview",self.run_stroke())

    def test_reserved_position_word_not_eligible(self):
        self.bad=(32767,0,1,0)
        self.assertNotIn("zeroReview",self.run_stroke())

    def test_full_unsigned_position_not_eligible(self):
        self.bad=(65535,0,1,0)
        self.assertNotIn("zeroReview",self.run_stroke())

    def test_motion_other_than_stopped_is_never_eligible(self):
        self.bad=(26844,0,1,2)
        self.assertNotIn("zeroReview",self.run_stroke())

    def test_recurrence_keeps_original_and_last_valid_after_two_partial_rounds(self):
        self.back[-1]=(32600,0,1,0)
        s=self.run_stroke()
        self.assertEqual(s["pumpPositionUl"],1)
        self.assertEqual(s["zeroReview"]["last"]["raw"],32600)
        self.assertEqual(s["zeroReview"]["samples"],2)
        self.assertEqual(self.active, ROUND*2+ROUND[:2])
        self.assertEqual(s["matchingPumpSamples"],0)
        self.assertEqual(s["formalVolumeUl"],3)
        self.assertEqual(s["postStopReview"]["state"],"verified")

    def test_motion_reappears(self):
        self.back[1]=(0,0,1,1)
        self.assertEqual(self.run_stroke()["zeroReview"]["samples"],1)
        self.assertEqual(self.active, ROUND+ROUND[:3])

    def test_one_is_not_zero(self):
        self.back[1]=(1,0,1,0)
        self.assertEqual(self.run_stroke()["zeroReview"]["samples"],1)

    def test_speed_changes(self):
        self.back[0]=(0,0,2,0)
        self.assertEqual(self.run_stroke()["zeroReview"]["samples"],0)

    def test_lost_target(self):
        self.back[-1]=(0,1,1,0)
        self.assertEqual(self.run_stroke()["zeroReview"]["samples"],2)

    def test_alarm_on_pump(self):
        self.side_effect=lambda i:self.t.pump.update({31:2}) if i==6 else None
        s=self.run_stroke(writes=False)
        self.assertEqual(s["zeroReview"]["samples"],1)
        self.assertTrue(s["stopAttempted"])
        self.assertIn(self.t.commands,[BASE,BASE+[STOP]])

    def test_changed_valve_target(self):
        self.side_effect=lambda i:self.t.valve.update({2:2}) if i==10 else None
        s=self.run_stroke()
        self.assertEqual(s["zeroReview"]["samples"],1)
        self.assertEqual(s["valvePort"],1)
        self.assertEqual(s["faultDevice"],"valve")
        self.assertEqual(s["postStopReview"]["state"],"mismatch")

    def test_valve_new_identity(self):
        self.side_effect=lambda i:self.t.valve.update({30:257}) if i==4 else None
        self.assertEqual(self.run_stroke()["zeroReview"]["samples"],0)

    def test_no_frame_not_retried_during_review(self):
        self.response=lambda p,r,f,a:b"" if r==27 and f[5]==5 and not self.after and len(self.active)==6 else a
        s=self.run_stroke()
        self.assertEqual(s.get("pumpReadRetries",0),0)
        self.assertEqual(s["zeroReview"]["samples"],1)
        self.assertEqual(self.active,ROUND+ROUND[:1])

    def test_crc_not_retried(self):
        self.response=lambda p,r,f,a:a[:-1]+bytes([a[-1]^1]) if r==7 and not self.after and len(self.active)==8 else a
        self.assertEqual(self.run_stroke()["zeroReview"]["samples"],1)
        self.assertEqual(self.active,ROUND+ROUND[:3])

    def test_cancellation_on_first_review_read(self):
        self.side_effect=lambda i:self.t.runner.stop() if i==1 else None
        s=self.run_stroke("stopped")
        self.assertEqual(s["zeroReview"]["state"],"failed")
        self.assertEqual(self.active,ROUND[:1])

    def test_original_combined_window(self):
        self.delay=.045
        s=self.run_stroke()
        self.assertEqual(s["zeroReview"]["budgetMs"],750)
        self.assertEqual(s["zeroReview"]["state"],"failed")
        self.assertEqual(s["zeroReview"]["samples"],2)

    def late(self, change):
        t=self.t
        before=t.runner._before_motion
        def check():
            before()
            if t.runner.status.get("zeroReview",{}).get("samples")==3:
                change(t)
        t.runner._before_motion=check

    def test_buffer_late_before_commit(self):
        self.late(lambda t:next(w for w in t.rig.wires if not w.closed and w.port=="COM4").buffer.extend(b"late"))
        self.assertEqual(self.run_stroke()["zeroReview"]["state"],"failed")

    def test_valve_buffer_late_before_commit(self):
        self.late(lambda t:next(w for w in t.rig.wires if not w.closed and w.port=="COM5").buffer.extend(b"late"))
        self.assertEqual(self.run_stroke()["zeroReview"]["state"],"failed")

    def test_changed_usb_after_third_read(self):
        self.late(lambda t:t.rig.ports[1].update(location="changed"))
        s=self.run_stroke(writes=False)
        self.assertEqual(s["zeroReview"]["state"],"failed")
        self.assertTrue(s["stopAttempted"])
        self.assertIn(self.t.commands,[BASE,BASE+[STOP]])

    def test_deadline_while_finishing(self):
        self.late(lambda t:setattr(t,"t",t.t+.64))
        self.assertEqual(self.run_stroke()["zeroReview"]["state"],"failed")

    def test_post_stop_missing_echo_never_queries(self):
        self.bad=(26844,0,1,1)
        self.response=lambda p,r,f,a:b"" if self.after and f[1]==6 and r==8 else a
        s=self.run_stroke()
        self.assertFalse(s["stopAcknowledged"])
        self.assertNotIn("postStopReview",s)
        self.assertFalse(self.stopped)

    def test_post_stop_motion_blocks_extra_observations(self):
        self.bad=(26844,0,1,1)
        self.stop_sample=(0,0,1,1)
        s=self.run_stroke()
        self.assertTrue(s["stopAcknowledged"])
        self.assertFalse(s["postStopReadback"]["reportedStopped"])
        self.assertEqual(s["postStopReview"]["state"],"unavailable")
        self.assertEqual(self.stopped,[("COM4",27),("COM4",8)])

    def test_post_stop_nonzero_separate_from_fault(self):
        self.bad=(26844,0,1,1)
        self.stop_sample=(15,0,1,0)
        s=self.run_stroke()
        self.assertEqual(s["postStopReview"]["last"]["raw"],15)
        self.assertEqual(s["postStopReview"]["state"],"mismatch")
        self.assertEqual(s["pumpPositionUl"],1)
        self.assertEqual(s["positionAnomaly"]["motion"],1)

    def test_post_stop_link_error_does_not_undo_echo(self):
        self.bad=(26844,0,1,1)
        self.response=lambda p,r,f,a:b"" if self.after and len(self.stopped)==7 else a
        s=self.run_stroke()
        self.assertTrue(s["stopAcknowledged"])
        self.assertEqual(s["postStopReview"]["state"],"incomplete")
        self.assertIn("out of range",s["error"])

    def test_failed_review_restart_display_only(self):
        self.back[1]=(0,0,1,1)
        s=self.run_stroke()
        n=len(self.t.rig.frames)
        reboot=executor.Runner(storage=self.t.root,app_version="0.6.4")
        self.addCleanup(reboot.shutdown)
        out=reboot.snapshot()
        self.assertTrue(out["recoveryRequired"])
        for k in ("zeroReview","postStopReview","positionAnomaly"):
            self.assertEqual(s[k],out[k])
        self.assertIsNone(out["pumpAgeSeconds"])
        self.assertEqual(len(self.t.rig.frames),n)

    def test_historical_data_requires_three_complete_pairs(self):
        self.back[2]=(0,0,1,1)
        s=self.run_stroke()
        for k,v in (("samples",True),("last",{}),("readings",[]),("port",2),("elapsedMs",751)):
            with self.subTest(k=k):
                damaged=deepcopy(s)
                damaged["postStopReview"][k]=v
                result={}
                zero064.restore(damaged,result)
                self.assertNotIn("postStopReview",result)

    def test_diagnostic_motion_contradicts_older_stop_words(self):
        self.bad=(26844,0,1,1)
        self.response=lambda p,r,f,a:modbus.frame(bytes.fromhex("80 03 04 00 01 00 01")) if self.after and r==7 else a
        s=self.run_stroke()
        self.assertTrue(s["stopAcknowledged"])
        self.assertTrue(s["postStopReadback"]["reportedStopped"])
        self.assertEqual(s["postStopReview"]["last"]["motion"],1)
        self.assertEqual(s["postStopReview"]["state"],"mismatch")
        self.assertTrue(s["pumpDuty"]["unconfirmed"])

    def test_unknown_motion_after_stop_also_uncertain(self):
        self.bad=(26844,0,1,1)
        self.response=lambda p,r,f,a:modbus.frame(bytes.fromhex("80 03 04 00 01 FF FF")) if self.after and r==7 else a
        s=self.run_stroke()
        self.assertEqual(s["postStopReview"]["last"]["motion"],65535)
        self.assertTrue(s["pumpDuty"]["unconfirmed"])

    def test_only_one_anomaly_per_run_even_across_separate_steps(self):
        t=self.t
        t.project["steps"].append(dict(t.project["steps"][0],id="next"))
        orig=t.rig.on_read
        def two(p,r,n):
            if t.runner.status.get("strokeIndex")==4 and t.commands[-1]==OUT:
                if self.count>=5:
                    self.count=0
                    self.bad=(26555,0,1,0)
            orig(p,r,n)
        t.rig.on_read=two
        s=t.execute(state="fault")
        self.assertEqual(t.commands,BASE*2+[STOP])
        self.assertEqual(s["zeroReview"]["state"],"verified")
        self.assertEqual(s["zeroReview"]["strokeIndex"],2)
        self.assertEqual(s["positionAnomaly"]["raw"],26555)
        self.assertEqual(s["positionAnomaly"]["strokeIndex"],4)
        self.assertEqual(s["formalVolumeUl"],7)
        self.assertEqual(self.active,ROUND*3)
        reboot=executor.Runner(storage=t.root,app_version="0.6.4")
        self.addCleanup(reboot.shutdown)
        out=reboot.snapshot()
        self.assertEqual(out["zeroReview"],s["zeroReview"])
        self.assertEqual(out["positionAnomaly"],s["positionAnomaly"])
        self.assertTrue(out["recoveryRequired"])

    def test_timing_representative_with_14ms_usb_check(self):
        self.timed(.014, "completed")

    def test_timing_slow_usb_check_cannot_extend_750ms(self):
        self.timed(.016, "fault")

    def timed(self,usb,outcome):
        t=self.t
        original=executor.hardware.verify_pairing
        def pair(cfg):
            if (t.runner.status.get("zeroReview") or {}).get("state")=="checking":
                t.t+=usb
            return original(cfg)
        self.enterContext(patch.object(executor.hardware,"verify_pairing",pair))
        def delay(p,r,f,a):
            t.t+= {("COM4",27):.03673, ("COM4",3):.03030, ("COM4",7):.03053,
                    ("COM5",27):.03271, ("COM5",1):.02654}.get((p,r),.020)
            return a
        self.response=delay
        s=self.run_stroke(outcome)
        review=s["zeroReview"]
        self.assertAlmostEqual(review["elapsedMs"],687.99+4*usb*1000,places=2)
        self.assertEqual(review["state"],"verified" if outcome=="completed" else "failed")

    def test_post_stop_motion_is_read_even_with_bad_position(self):
        self.bad=(26844,0,1,1)
        self.stop_sample=(26845,0,1,0)
        self.response=lambda p,r,f,a:modbus.frame(bytes.fromhex("80 03 04 00 01 00 01")) if self.after and r==7 else a
        s=self.run_stroke()
        self.assertTrue(s["stopAcknowledged"])
        self.assertEqual(s["postStopReview"]["state"],"mismatch")
        self.assertEqual(s["postStopReview"]["last"]["motion"],1)
        self.assertEqual(s["postStopReview"]["last"]["raw"],26845)
        self.assertTrue(s["pumpDuty"]["unconfirmed"])
