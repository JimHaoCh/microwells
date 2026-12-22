"""V0.6.1 monitor, using Tk and controlled snapshots. No serial backend."""
from copy import deepcopy
from types import SimpleNamespace
import gc
import tkinter as tk
import unittest
from unittest.mock import Mock

from desktop import model, monitor, widgets
from desktop.errors import message


def recipe():
    p = model.default_project()
    p["steps"][1:] = [
        dict(id="hold", type="wait", durationSec=120, label="停泵靜置"),
        dict(id="rinse", type="chip_rinse", washPort=7, chipPort=1, cycles=1,
             flowUlMin=120, aspirateFlowUlMin=120, volumeUl=60)]
    return p


def interrupted(p):
    return dict(state="fault", mode="hardware-position-derived",
                phase="preparation", stepId=p["steps"][0]["id"],
                faultDevice="pump", interruptedMotion="aspirate", interruptedPort=2,
                valvePort=2, pumpMotion=1, pumpPositionUl=119, pumpTargetUl=120,
                stopAttempted=True, stopAcknowledged=True, physicalStopConfirmed=False,
                formalVolumeUl=0, displacedVolumeUl=0, recoveryRequired=True,
                lastPumpSampleAt="2026-12-18T03:45:58.000+00:00",
                faultTransaction=dict(function=3, register=27, count=5, errorClass="NoResponse"))


class MonitorPolicy(unittest.TestCase):
    def test_chip_rinse_is_distinct_from_bypass_waste(self):
        p = recipe()
        plan = model.plan(p)
        before = deepcopy(p)
        for T, phrase in ((lambda z,e:z, "外部廢液"), (lambda z,e:e, "external waste")):
            review = monitor._review_text(T, "isolated", p, plan)
            self.assertIn("P7 → P1", review)
            self.assertNotIn("P7 → P8", review)
            self.assertIn(phrase, review)
            checks = monitor._checks(T, p, False)
            self.assertEqual([k for k,_ in checks], ["routing", "primed", "pulsed"])
            self.assertIn(phrase, checks[0][1])
            self.assertIn("P1", checks[1][1])
            self.assertIn("P7 → P1", monitor._step_caption(T, p["steps"][-1]))
        self.assertEqual(before, p)
        self.assertEqual(message("zh", "chip_rinse cycle 3 completed"), "第 3 次晶片清洗完成。")

    def test_unacknowledged_or_moving_is_not_a_verified_stop(self):
        en = lambda z,e:e
        state = interrupted(recipe())
        self.assertIn("unverified", monitor._stop_status(en, state))
        state.update(postStopReadback={"reportedStopped":False,"pumpMotion":1})
        self.assertIn("Check immediately", monitor._stop_status(en, state))
        state.update(stopAcknowledged=False, postStopReadback={"reportedStopped":True,"samples":2})
        self.assertIn("reply unconfirmed", monitor._stop_status(en, state))
        self.assertIn("reports stopped", monitor._stop_status(en, state))
        self.assertFalse(state["physicalStopConfirmed"])

    def test_damaged_or_unrelated_archive_does_not_change_prompt(self):
        event = dict(kind="service_unconfirmed", runId="old", action="home", valvePort=2)
        s = dict(recoveryEvents=[event], runId="new")
        self.assertEqual(monitor._service(None, s), {})
        s.update(runId="old", recoveryEventsDamaged=True)
        self.assertEqual(monitor._service(None, s), {})
        s.pop("recoveryEventsDamaged")
        self.assertTrue(monitor._home_pending(monitor._service(None, s)))
        s["recoveryEvents"].append(dict(event, kind="service_operator_review"))
        self.assertFalse(monitor._home_pending(monitor._service(None, s)))

    def test_lock_precedes_rate_correction_and_replay(self):
        T = lambda z,e:e
        p = recipe()
        s = interrupted(p)
        self.assertEqual(monitor._next(T, s, p, True, False, True, "rate error", {})[0], "recovery")
        s.update(faultDevice="valve")
        self.assertEqual(monitor._next(T, s, p, True, False, True, "rate error", {})[1], "Review valve position")
        s.update(state="running")
        self.assertEqual(monitor._next(T, s, p, True, False, True, "rate error", {})[0], "stop")


class MonitorWindow(unittest.TestCase):
    def setUp(self):
        gc.collect()
        self.root = root = tk.Tk()
        root.geometry("720x655+0+0")
        self.errors = []
        root.report_callback_exception = lambda exc,val,tb: self.errors.append(str(val))
        self.size = widgets.theme(root)
        self.parent = tk.Frame(root, bg=widgets.BG, padx=15, pady=15)
        self.parent.pack(fill="both", expand=True)
        self.state = {}
        self.app = SimpleNamespace(root=root, project=recipe(), status=self.state, data={}, lang="zh",
                                   T=lambda z,e:z, go=Mock(), start=Mock(), stop=Mock(), confirm_step=Mock(),
                                   live=lambda:self.state, on_tick=lambda f:setattr(self, "tick", f))

    def tearDown(self):
        for token in self.root.tk.splitlist(self.root.tk.call("after","info")):
            self.root.after_cancel(token)
        self.root.destroy()
        self.assertEqual(self.errors, [])
        self.app.start.assert_not_called()
        self.app.stop.assert_not_called()

    def show(self):
        panel = monitor.build(self.app,self.parent)
        self.root.update()
        return panel

    def test_missed_identity_and_acknowledged_stop_show_one_read_only_action(self):
        self.state.update(interrupted(self.app.project))
        panel = self.show()
        self.assertIn("P2", panel.stage_label["text"])
        self.assertIn("識別與警報", panel.warning_label["text"])
        self.assertIn("119 µL", panel.review_text["text"])
        self.assertIn("120 µL", panel.review_text["text"])
        self.assertIn("STOP 已回覆", panel.review_text["text"])
        self.assertIn("未核實", panel.review_text["text"])
        self.assertEqual(panel.current_action["text"], "核對柱泵狀態")
        self.assertFalse(panel.detail_log.winfo_ismapped())
        panel.details.invoke()
        self.assertIn("0x001B", panel.detail_log["text"])
        panel.current_action.invoke()
        self.app.go.assert_called_once_with("recovery")

    def test_latest_home_overrides_older_aspiration_failure(self):
        self.state.update(interrupted(self.app.project),restarted=True,
                          recoveryEvents=[dict(action="home",kind="service_unconfirmed",
                                               acknowledged=True, valvePort=2)])
        self.size.choose(150)
        panel = self.show()
        self.assertIn("P2",panel.warning_label["text"])
        self.assertIn("零點",panel.review_text["text"])
        self.assertIn("勿切閥",panel.review_text["text"])
        self.assertIn("復位結果",panel.current_action["text"])
        self.assertTrue(panel.current_action.winfo_ismapped())
        self.assertFalse(panel.c.winfo_ismapped())
        self.assertEqual(panel.metrics[2][1]["text"], "—")
        panel.current_action.invoke()
        self.app.go.assert_called_once_with("recovery")

    def test_missing_setup_and_invalid_step_take_user_to_correct_destination(self):
        self.state.update(state="idle")
        panel = self.show()
        panel.current_action.invoke()
        self.app.go.assert_called_once_with("setup")
        self.app.project["steps"][0]["flowUlMin"] = 10
        self.tick()
        panel.current_action.invoke()
        self.app.go.assert_called_with("protocol")
        self.assertEqual(self.app.selected_step_id, self.app.project["steps"][0]["id"])

    def test_hold_countdown_then_chip_rinse_metrics_and_narrow_reflow(self):
        self.state.update(state="running", stepId="hold", phase="wait", pumpAgeSeconds=.1,
                          valveAgeSeconds=.1, waitRemainingSeconds=100.75, sleepProtected=True,
                          valvePort=1, pumpPositionUl=0, formalVolumeUl=50, chipRinseVolumeUl=0)
        panel = self.show()
        self.assertEqual(panel.metrics[1][1]["text"], "00:01:41")
        self.assertEqual(panel.direction,0)
        small = panel.scale
        self.root.geometry("1366x768+0+0")
        self.state.update(stepId="rinse", phase="chip_rinse", valvePort=7,
                          pumpPositionUl=59, pumpVerification="near_target", motion="aspirate",
                          requestedRateUlMin=120, motionPort=7)
        self.tick()
        self.root.update()
        self.assertGreater(panel.scale, small)
        self.assertIn("P7",panel.stage_label["text"])
        self.assertIn("接近目標",panel.stage_label["text"])
        self.assertEqual(panel.direction,1)
        self.assertEqual(panel.metrics[1][1]["text"], "120 µL/min")
        self.state.update(state="completed",chipRinseVolumeUl=60)
        self.tick()
        self.assertEqual(panel.direction,0)
        self.assertEqual(panel.metrics[3][1]["text"],"50 µL")
        self.assertEqual(panel.metrics[5][1]["text"],"60 µL")

    def test_silent_query_and_arrival_are_not_displayed_as_flow(self):
        self.state.update(state="running",stepId="rinse",phase="chip_rinse",valvePort=7,
                          pumpAgeSeconds=.1,valveAgeSeconds=.1,pumpPositionUl=59,
                          motion="aspirate",motionPort=7,pumpVerification="rechecking")
        panel = self.show()
        self.assertEqual(panel.direction,0)
        self.assertIsNone(panel.timer)
        self.assertIn("重新讀取", panel.stage_label["text"])
        self.state.update(pumpVerification="confirming",pumpPositionUl=60,pumpMotion=0,
                          requestedTargetUl=60,matchingPumpSamples=1)
        self.tick()
        self.assertEqual(panel.direction,0)
        self.assertFalse(panel.c.find_withtag("flow-arrow"))
        self.assertIn("核對到位",panel.stage_label["text"])

    def test_resize_cannot_revive_stale_reading(self):
        self.state.update(state="running",stepId="rinse",phase="chip_rinse",valvePort=7,
                          pumpAgeSeconds=.1,valveAgeSeconds=.1,pumpPositionUl=59,
                          motion="aspirate",motionPort=7)
        panel = self.show()
        self.assertEqual(panel.direction,1)
        panel.observed_at -= 10
        self.root.geometry("1100x680+0+0")
        self.root.update()
        self.assertEqual(panel.direction,0)
        self.assertIsNone(panel.timer)
