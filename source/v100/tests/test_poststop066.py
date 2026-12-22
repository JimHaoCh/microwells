"""P7 withdrawal, missing FC03, STOP and diagnostic reads. No real ports."""
from copy import deepcopy
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import executor
import poststop066
import test_auto036 as fixture


PUMP = "COM4"
VALVE = "COM5"
BEFORE = [(PUMP,27,5),(PUMP,8,1)] * 2
PAIR = [(PUMP,27,3),(PUMP,30,1),(PUMP,31,1),(PUMP,3,1),(PUMP,4,1),(PUMP,8,1),
        (VALVE,27,5),(VALVE,1,2)]


class StopPosition(TestCase):
    def setUp(self):
        self.t = t = fixture.LinkedFlow()
        self.addCleanup(t.doCleanups)
        t.setUp()
        self.addCleanup(t.tearDown)
        t.runner.app_version = "0.6.6"
        self.enterContext(patch.object(executor, "time", SimpleNamespace(
            monotonic=lambda:t.t, sleep=lambda dt:setattr(t,"t",t.t+dt))))
        t.project["steps"] = [dict(id="wash",type="wash",washPort=7,wastePort=8,
                                   volumeUl=250,cycles=1,aspirateFlowUlMin=120,flowUlMin=120)]
        self.after = []
        self.cut = False
        self.stopped = False
        self.started = False
        self.trigger = 3
        self.position = 249
        self.echo = True
        self.modify = lambda index:None
        self.reply = lambda index,data:data
        self.lost = None

        def read(port,reg,count):
            if self.stopped:
                self.after.append((port,reg,count))
                self.modify(len(self.after))
        def response(port,reg,frame,data):
            if frame[1] == 6 and port == PUMP:
                if reg == 4:
                    self.started = True
                    t.pump.update({3:230,8:1})
                elif reg == 8:
                    self.stopped = True
                    t.pump[3] = self.position
                    if not self.echo:
                        return b""
            elif self.stopped:
                return self.reply(len(self.after),data)
            elif self.started and port == PUMP:
                if self.cut and reg == self.trigger and self.lost is None:
                    self.lost = data
                    return b""
                if reg == 7:
                    self.cut = True
            return data
        t.rig.on_read = read
        t.rig.filter = response

    def case(self):
        s = self.t.execute(state="fault")
        self.assertEqual(s["faultTransaction"]["register"], self.trigger)
        self.assertEqual(s["faultTransaction"]["errorClass"], "NoResponse")
        self.assertEqual(s["pumpPositionUl"],230)
        self.assertEqual(s["pumpMotion"],1)
        self.assertTrue(s["recoveryRequired"])
        self.assertFalse(s["physicalStopConfirmed"])
        self.assertEqual(s["formalVolumeUl"],0)
        self.assertEqual(self.t.commands,[(VALVE,2,7),(PUMP,7,2),(PUMP,4,250),(PUMP,8,0)])
        arc = self.t.runner.archive(s["runId"])
        self.assertEqual(arc["archiveState"],"incomplete")
        self.assertEqual(arc["summary"].get("postStopPosition"),s.get("postStopPosition"))
        before = len(self.t.rig.frames)
        restarted = executor.Runner(storage=self.t.root,app_version="0.6.6")
        self.addCleanup(restarted.shutdown)
        frozen = restarted.snapshot()
        self.assertTrue(frozen["recoveryRequired"])
        self.assertIsNone(frozen["pumpAgeSeconds"])
        self.assertEqual(frozen["pumpPositionUl"],230)
        self.assertEqual(frozen.get("postStopPosition"),s.get("postStopPosition"))
        self.assertEqual(frozen.get("postStopWarning"),s.get("postStopWarning"))
        self.assertEqual(before,len(self.t.rig.frames))
        return s

    def test_position_missing_then_249_250_observed_not_completed(self):
        s = self.case()
        self.assertEqual(self.after, BEFORE+PAIR*2)
        r = s["postStopPosition"]
        self.assertEqual((r["state"],r["samples"]),("observed",2))
        self.assertEqual((r["last"]["raw"],r["last"]["targetRaw"]),(249,250))
        self.assertNotIn("postStopWarning",s)
        self.assertNotIn("postStopReview",s)

    def test_250_after_missing_identity_no_credit(self):
        self.trigger = 27
        self.position = 250
        r = self.case()["postStopPosition"]
        self.assertEqual(self.after, BEFORE+PAIR*2)
        self.assertEqual(r["state"],"observed")
        self.assertEqual(r["last"]["raw"],250)

    def test_missing_motion_no_assumption(self):
        self.trigger = 7
        self.assertEqual(self.case()["postStopPosition"]["state"],"observed")

    def test_missing_stop_echo_no_extra_read(self):
        self.echo = False
        self.assertNotIn("postStopPosition",self.case())
        self.assertFalse(self.after)

    def test_incomplete_first_two_no_position(self):
        self.reply = lambda i,b:b"" if i==4 else b
        self.assertEqual(self.case()["postStopPosition"]["state"],"unavailable")
        self.assertEqual(self.after,BEFORE)

    def test_motion_before_position_blocks_observation(self):
        self.modify = lambda i:self.t.pump.update({8:1}) if i==2 else None
        self.assertEqual(self.case()["postStopPosition"]["state"],"unavailable")
        self.assertEqual(self.after,BEFORE[:2])

    def test_late_position_frame_during_position_rejected_by_length(self):
        self.reply = lambda i,b:self.lost if i==8 else b
        r = self.case()["postStopPosition"]
        self.assertEqual((r["state"],r["errorClass"]),("incomplete","ProtocolError"))
        self.assertNotIn("raw",r["last"])

    def test_late_identity_during_identity_rejected_by_length(self):
        self.trigger = 27
        self.reply = lambda i,b:self.lost if i==5 else b
        r = self.case()["postStopPosition"]
        self.assertEqual((r["state"],r["errorClass"]),("incomplete","ProtocolError"))

    def test_no_retries_after_new_silence(self):
        self.reply = lambda i,b:b"" if i==8 else b
        self.assertEqual(self.case()["postStopPosition"]["state"],"incomplete")
        self.assertEqual(self.after,BEFORE+PAIR[:4])

    def test_position_out_of_range_raw_only(self):
        self.position = 26844
        r = self.case()["postStopPosition"]
        self.assertEqual((r["state"],r["samples"],r["last"]["raw"]),("mismatch",0,26844))

    def test_changed_target(self):
        self.modify = lambda i:self.t.pump.update({4:249}) if i==9 else None
        self.assertEqual(self.case()["postStopPosition"]["state"],"mismatch")

    def test_still_moving_revokes_earlier_stop(self):
        self.modify = lambda i:self.t.pump.update({8:1}) if i==18 else None
        s = self.case()
        self.assertTrue(s["postStopReadback"]["reportedStopped"]) # earlier history
        self.assertEqual(s["postStopWarning"],"moving")
        self.assertTrue(s["pumpDuty"]["unconfirmed"])
        self.assertEqual(s["postStopPosition"]["samples"],1)

    def test_unknown_motion(self):
        self.modify = lambda i:self.t.pump.update({8:42}) if i==10 else None
        self.assertEqual(self.case()["postStopWarning"],"unknown")

    def test_drift_even_if_motion_stopped(self):
        self.modify = lambda i:self.t.pump.update({3:248}) if i==16 else None
        self.assertEqual(self.case()["postStopPosition"]["state"],"mismatch")

    def test_alarm(self):
        self.modify = lambda i:self.t.pump.update({31:1}) if i==7 else None
        self.assertEqual(self.case()["postStopPosition"]["state"],"mismatch")
        self.assertEqual(self.after,BEFORE+PAIR[:3])

    def test_valve_drift(self):
        self.modify = lambda i:self.t.valve.update({2:8}) if i==12 else None
        self.assertEqual(self.case()["postStopPosition"]["state"],"mismatch")

    def test_wrong_firmware(self):
        self.modify = lambda i:self.t.pump.update({30:257}) if i==6 else None
        self.assertEqual(self.case()["postStopPosition"]["state"],"mismatch")

    def test_lost_usb_pairing(self):
        self.modify = lambda i:self.t.rig.ports[0].update(location="replug") if i==12 else None
        self.assertEqual(self.case()["postStopPosition"]["state"],"incomplete")

    def test_freshness_bound(self):
        self.modify = lambda i:setattr(self.t,"t",self.t.t+.064) if i>4 else None
        r = self.case()["postStopPosition"]
        self.assertEqual((r["state"],r["samples"]),("incomplete",0))

    def test_no_new_budget_in_second_pair(self):
        self.modify = lambda i:setattr(self.t,"t",self.t.t+.04 if i<=12 else self.t.t+.048) if i>4 else None
        r = self.case()["postStopPosition"]
        self.assertEqual(r["state"],"incomplete")
        self.assertLessEqual(r["budgetMs"],750)

    def test_corrupt_archive_cannot_claim_observed(self):
        s = self.case()
        for change in (lambda r:r.update(postStopReadback={}),
                       lambda r:r.update(stopAcknowledged=False),
                       lambda r:r.update(interruptedPort=3),
                       lambda r:r.update(requestedTargetUl=False),
                       lambda r:r["postStopPosition"].update(samples=True),
                       lambda r:r["postStopPosition"]["last"].update(raw=26844),
                       lambda r:r["postStopPosition"]["readings"][0].update(motion=1)):
            bad = deepcopy(s)
            change(bad)
            clean = {}
            poststop066.restore(bad, clean)
            self.assertNotIn("postStopPosition",clean)
            self.assertIn("postStopWarning",clean)

    def test_lost_singleton_cannot_verify_stop_from_delayed_zero(self):
        """A delayed split motion reply aliases a fresh one. Preserve STOP, not certainty."""
        t = self.t
        phase, slow, seen = [], [], []

        def intercept(port, reg, frame, reply):
            if port != PUMP:
                return reply
            if frame[1] == 6:
                if reg == 4:
                    phase.append("withdraw")
                    t.pump.update({3:249,8:1})
                if reg == 8:
                    phase.append("stop")
                return reply
            if not phase:
                return reply
            if phase[-1] == "withdraw" and reg == 7:
                phase.append("final")
                t.pump.update({3:250,8:0})
            elif phase[-1] == "final" and reg == 3:
                phase.append("split")
                return b""
            elif phase[-1] == "split" and reg == 8:
                slow.append(reply)
                return b""
            elif phase[-1] == "stop" and reg == 8:
                seen.append(reply)
                if len(seen) == 1:
                    t.pump[8] = 1
                else:
                    # This reply has correct CRC, station, function and length.
                    # The actual second reply is delayed beyond our observation.
                    return slow[0]
            return reply

        t.rig.filter = intercept
        s = t.execute(state="fault")
        self.assertEqual(t.commands,[(VALVE,2,7),(PUMP,7,2),(PUMP,4,250),(PUMP,8,0)])
        self.assertEqual(s["faultTransaction"]["count"], 1)
        self.assertEqual(s["faultTransaction"]["register"], 8)
        self.assertTrue(s["stopAcknowledged"])
        self.assertTrue(s["recoveryRequired"])
        self.assertFalse(s["physicalStopConfirmed"])
        self.assertTrue(slow)
        self.assertEqual(seen[0],slow[0])
        self.assertNotEqual(seen[1],slow[0])
        self.assertIsNot(s["postStopReadback"]["reportedStopped"],True)
        self.assertTrue(s["pumpDuty"]["unconfirmed"])
        self.assertNotIn("postStopPosition",s)

    def test_late_queued_frame_between_post_stop_polls_cannot_be_flushed(self):
        t = self.t
        def delay(dt):
            t.t += dt
            if self.after == BEFORE[:2]:
                bus = next(w for w in t.rig.wires if w.port == PUMP and not w.closed)
                bus.buffer.extend(self.lost)
        with patch.object(executor.time,"sleep",delay):
            s = self.case()
        self.assertEqual(self.after, BEFORE[:2])
        self.assertIsNot(s["postStopReadback"]["reportedStopped"], True)
        self.assertTrue(s["pumpDuty"]["unconfirmed"])
        self.assertEqual(s["postStopPosition"]["state"],"unavailable")
