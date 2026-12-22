"""Failure injection for continuous delivery. Real runner, recorded Modbus frames, no serial."""
from copy import deepcopy
from unittest import TestCase
import executor, modbus
from desktop import model, rate_policy, rc_pair
import test_auto036 as auto


class LiveRateTests(TestCase):
    def setUp(self):
        t = self.t = auto.LinkedFlow()
        self.addCleanup(t.doCleanups)
        t.setUp()
        self.addCleanup(t.tearDown)
        self.project = model.default_project()
        self.project["hardware"] = t.cfg

    def test_rc4_incident_recipe_blocked_before_first_read(self):
        p=self.project
        for i in (0,2):
            p["steps"][i].update(flowUlMin=10,pulseVolumeUl=1,volumeUl=100,transitionUl=20)
        original=deepcopy(p)
        model.validate(p)
        self.assertEqual(model.unsupported_rate_steps(p),(1,3))
        for lang in ("zh","en"):
            for val in ("1","3","60","120"):
                self.assertIn(val,rate_policy.explain(p,lang))
        t=self.t
        t.project=p
        with self.assertRaisesRegex(ValueError,"60.*120"):
            t.execute()
        self.assertFalse(t.rig.frames or t.runner.record.marker.exists())
        test=rc_pair.candidate(p,"isolated",lambda a,b:a)
        self.assertEqual(test["steps"][0]["volumeUl"],10)
        self.assertFalse(rate_policy.explain(test,"en"))
        self.assertEqual(p,original)

    def test_no_silent_conversion_even_if_only_last_step_invalid(self):
        for bad in (0,1,10,59,59.999,61,90,121,True,"60"):
            with self.subTest(rate=bad):
                self.project["steps"][2]["flowUlMin"]=bad
                with self.assertRaises(ValueError):
                    self.t.runner.start(self.project,self.t.acks,x1_check=self.t.check)
                self.assertFalse(self.t.rig.frames)
                self.assertEqual(self.project["steps"][2]["flowUlMin"],bad)

    def test_new_three_step_plan_has_six_strokes_with_no_pulses(self):
        t = self.t
        t.project=self.project
        s=t.execute()
        self.assertEqual([v for _,r,v in t.commands if r==2],[2,1,7,8,3,1])
        self.assertEqual([v for _,r,v in t.commands if r==4],[120,0,100,0,120,0])
        self.assertEqual([v for _,r,v in t.commands if r==7],[2,1,2,2,2,1])
        self.assertEqual((s["formalVolumeUl"],s["displacedVolumeUl"]),(200,40))
        self.assertFalse(any(e.get("phase","").startswith("pulse") for e in t.runner.archive(s["runId"])["events"]))

    def test_10ul_dose_kept_at_120(self):
        t=self.t
        t.project["steps"][0].update(volumeUl=10,transitionUl=0,flowUlMin=120)
        self.assertEqual(t.execute()["formalVolumeUl"],10)
        self.assertEqual([v for _,r,v in t.commands if r==4],[10,0])

    def failed_read(self,reply):
        t=self.t
        seen=0
        def intercept(port,reg,req,answer):
            nonlocal seen
            if port=="COM4" and reg==3 and req[1]==3 and ("COM4",4,0) in t.commands:
                seen+=1
                if seen==2:
                    if not reply:
                        # Expired OS read remains fatal. In-window loss is
                        # covered independently in test_endpoint066.
                        t.t += .750
                    return reply
            return answer
        t.rig.filter=intercept
        s=t.execute(state="fault")
        a=t.runner.archive(s["runId"])
        summary=a["summary"]
        self.assertEqual((summary["faultDevice"],summary["interruptedPort"],summary["phase"]),("pump",1,"delivery"))
        self.assertEqual(summary["requestedTargetUl"],0)
        self.assertEqual(summary["requestedRateUlMin"],60)
        self.assertEqual(summary["pumpTargetUl"],0)
        self.assertEqual(summary["matchingPumpSamples"],1)
        self.assertEqual(summary["formalVolumeUl"],0)
        self.assertTrue(summary["stopAcknowledged"] and s["recoveryRequired"])
        self.assertFalse(summary["physicalStopConfirmed"])
        self.assertEqual(t.commands.count(("COM4",8,0)),1)
        self.assertEqual(t.commands.count(("COM4",4,0)),1)
        self.assertEqual(t.commands[-1],("COM4",8,0))
        last=next(e for e in reversed(a["events"]) if e.get("kind")=="motion_intent")
        self.assertEqual(last["requestedTargetUl"],0)
        x=summary["faultTransaction"]
        self.assertEqual((x["function"],x["register"],x["count"]),(3,3,2))
        self.assertEqual(x["noReply"],not reply)
        # Only two reads in the active stroke. Independent observations
        # after STOP are permitted only on complete silence.
        self.assertEqual(seen,2 if reply else 4)
        if not reply:
            self.assertEqual(summary["postStopPosition"]["samples"],2)
            self.assertEqual(summary["postStopPosition"]["state"],"observed")
            self.assertNotIn("pumpReadRetries", summary)

    def test_silent_position_read_logs_details_and_stops(self):
        self.failed_read(b"")

    def test_partial_frame_not_treated_as_silence(self):
        self.failed_read(bytes.fromhex("80 03 04 00"))

    def test_lost_echo_is_not_retried(self):
        t=self.t
        t.rig.filter=lambda port,reg,req,rep: b"" if port=="COM4" and reg==4 and req[1]==6 else rep
        out=t.execute(state="fault")
        x=t.runner.archive(out["runId"])["summary"]["faultTransaction"]
        self.assertEqual((x["function"],x["register"],x["requestedValue"]),(6,4,5))
        self.assertTrue(x["mayHaveExecuted"])
        self.assertEqual(t.commands,[("COM5",2,2),("COM4",7,2),("COM4",4,5),("COM4",8,0)])


class IncidentReview(TestCase):
    def test_auto_p1_113_114_is_read_only(self):
        import test_rc_recover as rec
        t=rec.RecoveryCase()
        self.addCleanup(t.doCleanups)
        t.setUp()
        self.addCleanup(t.tearDown)
        t.interrupt()
        t.pump.update({3:113,4:114,7:1,8:0})
        t.valve.update({1:1,2:1})
        for n in range(4):
            r=t.check()
            self.assertEqual((r.kind,r.port,r.position,r.target,r.motion,r.alarm),("run",1,113,114,0,0))
            self.assertFalse(r.can_drain or r.can_unlock or r.can_close_reset)
        for action in (t.dispense,t.release):
            with self.assertRaises(ValueError):
                action(r)
        self.assertEqual(t.rig.writes,[])
        self.assertTrue(t.runner.record.marker.exists())
