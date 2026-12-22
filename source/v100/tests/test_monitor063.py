"""Automatic monitor, with memory snapshots and Tcl controls. No serial device."""
from copy import deepcopy
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import modbus
from desktop import model, monitor, progress063
from test_headless050 import WidgetRecorder

zh = lambda z, e: z
en = lambda z, e: e


def program():
    p = model.default_project()
    p["steps"] = [dict(p["steps"][0], id="load"),
                  dict(id="hold", type="wait", label="柱泵休息", durationSec=15),
                  dict(id="ask", type="checkpoint", label="Check"),
                  dict(id="flush", type="wash", cycles=2, volumeUl=100,
                       washPort=7, wastePort=8, aspirateFlowUlMin=120, flowUlMin=120),
                  dict(p["steps"][0], id="delivery", sourcePort=3)]
    return p


def incident():
    # Last in-range position was zero while the motion flag remained one.
    return dict(state="fault", phase="delivery", motion=None,
                interruptedMotion="dispense", interruptedPort=1, valvePort=1,
                faultDevice="pump", strokeIndex=6, pumpPositionUl=0, pumpTargetUl=0,
                formalVolumeUl=199, displacedVolumeUl=40, pumpMotion=1,
                stepId="delivery", lastCompletedStepId="flush", stepFraction=.999,
                stopAcknowledged=True, recoveryRequired=True, elapsedSeconds=550,
                postStopReadback=dict(samples=2,reportedStopped=True,pumpMotion=0),
                pumpDuty=dict(totalSec=460.,currentSec=0.,longestSec=120.,percent=83.4,unconfirmed=True),
                positionAnomaly=dict(raw=26844,targetRaw=0,capacityUl=250,lastValidUl=0,
                                     time="2026-12-18T07:42:31.500+00:00",
                                     movingAtTargetSamples=5,strokeIndex=6,stepId="delivery"))


class Estimates(TestCase):
    def setUp(self):
        self.steps = program()["steps"]

    def test_last_step_near_end_is_pending(self):
        s = incident()
        measured = progress063.progress(s,self.steps)
        self.assertGreater(measured.overall,.99)
        self.assertLess(measured.overall,1)
        self.assertEqual(measured.caption(zh),"整體估計 99%")
        self.assertEqual(measured.step(zh),"本步估計 99%")
        self.assertEqual(measured.verified(zh),"已核實 4 / 5 步")
        for state in ("running","stopping","fault","interrupted","stopped"):
            s.update(state=state,stepFraction=1)
            self.assertLess(monitor._progress(s,self.steps)[0],1)
            self.assertNotIn("100%",progress063.progress(s,self.steps).caption(en))
        self.assertEqual(monitor._progress(dict(state="completed"),self.steps),(1,0))

    def test_hold_and_repeated_wash_use_whole_step_fraction(self):
        s = dict(state="running",stepId="hold",lastCompletedStepId="load",stepFraction=.5,
                 elapsedSeconds=9999)
        self.assertEqual(monitor._progress(s,self.steps),(.3,None))
        s.update(stepId="flush",lastCompletedStepId="ask",stepFraction=.75)
        self.assertEqual(monitor._progress(s,self.steps),(.75,None))
        s.update(lastCompletedStepId="flush")
        self.assertEqual(monitor._progress(s,self.steps),(.8,None))

    def test_checkpoint_and_unrelated_ids_cannot_inflate_progress(self):
        s = dict(state="running",stepId="ask",lastCompletedStepId="hold",stepFraction=.8)
        for step in ("ask","delivery","missing","hold",None):
            s["stepId"] = step
            self.assertEqual(monitor._progress(s,self.steps),(.4,None))
        s.update(stepId="flush",lastCompletedStepId="bad")
        self.assertEqual(monitor._progress(s,self.steps),(0,None))

    def test_missing_or_corrupt_estimate_falls_back_to_verified_steps(self):
        s = incident()
        for value in (None,-1,True,{},float("nan"),float("inf"),2):
            s["stepFraction"] = value
            p = progress063.progress(s,self.steps)
            self.assertEqual(p.current,None)
            self.assertEqual(p.overall,.8)
            self.assertIn("4 / 5 steps verified",p.caption(en))
            self.assertIn("80%",p.caption(en))
            self.assertFalse(p.step(en))
        self.assertFalse(progress063.progress(incident(),[]).caption(en))

    def test_prime_not_double_counted(self):
        s = dict(state="running",stepId="a",primeCount=3,primeIndex=2)
        steps = [dict(type="prime",id="a")]
        self.assertEqual(monitor._progress(s,steps),(1/3,None))
        s.update(stepFraction=.57)
        p = progress063.progress(s,steps)
        self.assertEqual(p.overall,.57)
        self.assertEqual(p.verified(zh),"已核實 1 / 3 段")

    def test_operating_interval_is_a_time_estimate_only(self):
        s = incident()
        text = progress063.duty(zh,s)
        for item in ("柱泵運轉估計","累計 00:07:40","本次連續 00:00:00","最長連續 00:02:00","83.4%","待核實"):
            self.assertIn(item,text)
        self.assertNotIn("°",text)
        s["pumpDuty"].update(unconfirmed=False,currentSec=34.3)
        self.assertIn("Current 00:00:34",progress063.duty(en,s))
        self.assertNotIn("unverified",progress063.duty(en,s))
        self.assertFalse(progress063.duty(zh,{}))
        for value in (-1,200,"83",None,False,float("nan"),float("inf")):
            s["pumpDuty"]["percent"] = value
            self.assertFalse(progress063.duty(zh,s))


class RawPosition(TestCase):
    def test_anomaly_and_stop_remain_distinct_in_both_languages(self):
        s = incident()
        original = deepcopy(s)
        for T, lang, heading, last, stop in (
            (zh,"zh","柱塞位置回傳超出量程","上次量程內位置 0 µL","柱泵回報停止"),
            (en,"en","Pump position reading out of range","Last in-range position 0 µL","Pump reports stopped")):
            issue, detail = monitor._fault_text(T,s,lang,{})
            self.assertEqual(issue,heading)
            self.assertIn("26844",detail)
            self.assertIn(".500",detail)
            self.assertIn("5",detail.split(last,1)[1])
            self.assertNotIn("26844 µL",detail)
            self.assertIn(last,detail)
            self.assertIn("STOP",detail)
            self.assertIn(stop,detail)
            self.assertNotIn("26844 µL",monitor._diagnostics(T,lang,s,{}))
        self.assertEqual(original,s)

    def test_old_summary_never_promotes_raw_word_to_volume(self):
        s = incident()
        del s["positionAnomaly"]
        s.update(restarted=True,pumpPositionUl=26844)
        h, body = monitor._fault_text(zh,s,"zh",{})
        self.assertIn("超出量程",h)
        self.assertIn("位置原始值 26844",body)
        self.assertNotIn("26844 µL",body)
        self.assertNotIn("上次量程內位置",body)
        s.update(pumpPositionUl=1,pumpTargetUl=65535)
        h, body = monitor._fault_text(zh,s,"zh",{})
        self.assertIn("目標回傳超出量程",h)
        self.assertNotIn("65535 µL",body)

    def test_stale_anomaly_and_newer_actions(self):
        s = incident()
        s["positionAnomaly"]["strokeIndex"] = 2
        self.assertNotIn("26844",monitor._fault_text(zh,s,"zh",{})[1])
        s = incident()
        service = dict(action="home",kind="service_unconfirmed",valvePort=2)
        heading,body = monitor._fault_text(zh,s,"zh",service)
        self.assertIn("復位",heading)
        self.assertNotIn("26844",body)
        s["faultTransaction"] = {"function":6}
        self.assertIn("勿重送",monitor._fault_text(zh,s,"zh",{})[0])

    def test_stop_not_inferred_from_one_or_contradictory_sample(self):
        s = incident()
        post = s["postStopReadback"]
        post.update(samples=1)
        self.assertIn("停機未核實",monitor._stop_status(zh,s))
        post.update(samples=2,pumpMotion=1)
        self.assertIn("仍回報運動",monitor._stop_status(zh,s))


class MonitorControls(TestCase):
    def test_tick_live_hold_interruption_and_idle(self):
        port = self.enterContext(patch.object(modbus,"_serial_factory",side_effect=AssertionError("serial I/O")))
        w = WidgetRecorder()
        self.addCleanup(w.root.destroy)
        s = dict(state="running",stepId="hold",lastCompletedStepId="load",stepFraction=.5,
                 waitRemainingSeconds=7.5,phase="wait",sleepProtected=True,pumpDuty=incident()["pumpDuty"])
        a = SimpleNamespace(root=w.root,project=program(),status=s,data={},lang="zh",T=zh,
                            live=lambda:s,on_tick=lambda f:setattr(self,"tick",f),go=Mock(),
                            start=Mock(),stop=Mock(),confirm_step=Mock())
        ui = monitor.build(a,w.root)
        self.assertEqual(ui.percent_label["text"],"整體估計 30%")
        self.assertIn("本步估計 50%",ui.progress_label["text"])
        self.assertIn("00:00:08",ui.metrics[1][1]["text"])
        s.clear()
        s.update(incident())
        self.tick()
        self.assertEqual(ui.percent_label["text"],"整體估計 99%")
        self.assertIn("已核實 4 / 5 步",ui.progress_label["text"])
        self.assertIn("83.4%",ui.duty_label["text"])
        self.assertIn("超出量程",ui.warning_label["text"])
        self.assertNotIn("26844 µL",w.labels())
        self.assertEqual(ui.current_action["text"],"核對柱泵狀態")
        ui.current_action.invoke()
        a.go.assert_called_once_with("recovery")
        s.update(restarted=True)
        self.tick()
        self.assertEqual(ui.percent_label["text"],"")
        self.assertNotIn("4 / 5",ui.progress_label["text"])
        s.clear()
        s.update(state="idle")
        self.tick()
        self.assertFalse(ui.duty_label["text"])
        a.start.assert_not_called()
        a.stop.assert_not_called()
        port.assert_not_called()
        self.assertEqual(w.errors,[])
