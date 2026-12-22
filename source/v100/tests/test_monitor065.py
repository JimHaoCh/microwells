"""GUI-only checks on Tcl widget commands. Never opens serial ports or writes a project."""
from copy import deepcopy
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import modbus
from desktop import monitor, model, widgets
from test_headless050 import WidgetRecorder
from test_monitor063 import program, zh, en
from test_monitor064 import interrupted, checking, report, review


class FocusMonitor(TestCase):
    def setUp(self):
        self.serial = self.enterContext(patch.object(modbus,"_serial_factory",side_effect=AssertionError("serial")))
        self.w = WidgetRecorder()
        self.addCleanup(self.w.root.destroy)
        self.s = dict(state="idle")
        self.app = SimpleNamespace(root=self.w.root, inner=self.w.root, canvas=Mock(), T=zh, lang="zh",
                                   project=program(), data={}, status=self.s, live=lambda:self.s,
                                   wiring="isolated", go=Mock(), start=Mock(), stop=Mock(), confirm_step=Mock(),
                                   on_tick=lambda f:setattr(self,"tick",f))
        self.app.project["hardware"]["pump"]["port"]="COM4"
        self.app.project["hardware"]["valve"]["port"]="COM5"

    def tearDown(self):
        self.serial.assert_not_called()
        self.assertFalse(self.w.errors)
        self.app.start.assert_not_called()

    def managed(self, widget):
        # The recorder does not measure pixel layout. Test the entire ancestry,
        # so labels in a collapsed frame do not count as operator-facing text.
        while widget is not self.w.root:
            if not widget.winfo_manager():
                return False
            widget = widget.master
        return True

    def mount(self, **state):
        self.s.update(state)
        return monitor.build(self.app,self.w.root)

    def test_idle_shows_one_review_and_no_empty_instruments(self):
        ui=self.mount()
        self.assertEqual(ui.current_action["text"], "實機核對")
        self.assertIn("共 5 步",ui.step_label["text"])
        self.assertIn("第一步",ui.follow_label["text"])
        self.assertTrue(self.managed(ui.current_action))
        for item in (ui.c, ui.progress, ui.numbers, ui.detail_log, ui.approval, ui.warning_label):
            self.assertFalse(self.managed(item))
        self.assertEqual(ui.stats["text"],"流路圖")
        ui.stats.invoke()
        self.assertTrue(self.managed(ui.c))
        self.assertFalse(self.managed(ui.numbers))
        ui.stats.invoke()
        self.assertFalse(self.managed(ui.c))
        self.app.go.assert_not_called()

    def test_active_route_reveals_one_detail_at_a_time_without_refresh_or_io(self):
        ui=self.mount(state="running",phase="wait",stepId="hold",lastCompletedStepId="load",
                      waitRemainingSeconds=7.2,stepFraction=.5,sleepProtected=True,
                      valveAgeSeconds=.01,pumpAgeSeconds=.02,pumpDuty=interrupted()["pumpDuty"])
        before=deepcopy(self.s)
        self.assertTrue(self.managed(ui.c))
        self.assertTrue(self.managed(ui.progress))
        self.assertIn("00:00:08",ui.stage_label["text"])
        self.assertIn("2 / 5",ui.step_label["text"])
        self.assertNotIn("%",ui.step_label["text"])
        self.assertFalse(self.managed(ui.duty_label))
        self.assertFalse(self.managed(ui.metrics[3][1]))
        with patch.object(self.app,"live",side_effect=AssertionError("unexpected read")):
            ui.stats.invoke()
            self.assertTrue(self.managed(ui.duty_label))
            self.assertTrue(self.managed(ui.age_label))
            self.assertIn("83.4%",ui.duty_label["text"])
            self.assertIn("本步估計 50%",ui.progress_label["text"])
            self.assertEqual(ui.stats["text"],"收合運轉數據")
            ui.details.invoke()
            self.assertTrue(self.managed(ui.detail_log))
            self.assertFalse(self.managed(ui.metrics[0][0]))
            ui.details.invoke()
            self.assertFalse(self.managed(ui.detail_log))
        self.assertEqual(self.s,before)
        self.app.stop.assert_not_called()
        self.app.confirm_step.assert_not_called()
        self.app.go.assert_not_called()

    def test_checkpoint_displaces_details_and_rechecks_identity(self):
        ui=self.mount(state="running",runId="r",stepId="hold",phase="wait",sleepProtected=True)
        ui.stats.invoke()
        self.s.update(stepId="ask",phase="checkpoint",checkpoint={"stepId":"ask","label":"Check now"})
        self.tick()
        self.assertTrue(self.managed(ui.approval))
        self.assertFalse(self.managed(ui.numbers))
        self.assertFalse(self.managed(ui.follow_label))
        self.assertFalse(self.managed(ui.c))
        self.app.canvas.yview_moveto.assert_called_with(0)
        self.s.update(runId="changed")
        ui.approval.invoke()
        self.app.confirm_step.assert_not_called()
        self.tick()
        ui.approval.invoke()
        ui.approval.invoke()
        self.app.confirm_step.assert_called_once()
        self.app.stop.assert_not_called()

    def test_zero_readback_and_failure_use_distinct_surfaces(self):
        ui=self.mount(**checking())
        self.assertIn("唯讀核對零點 1/3",ui.stage_label["text"])
        self.assertEqual(ui.direction,0)
        ui.stats.invoke()
        self.s.clear()
        self.s.update(interrupted(),zeroReview=review("failed",2))
        self.tick()
        for item in (ui.numbers,ui.c,ui.detail_log,ui.approval):
            self.assertFalse(self.managed(item))
        self.assertTrue(self.managed(ui.review_text))
        self.assertTrue(self.managed(ui.warning_label))
        self.assertIn("超出量程",ui.warning_label["text"])
        self.assertNotIn("26844",ui.review_text["text"])
        self.assertIn("零點位置未核實 2/3",ui.review_text["text"])
        self.assertIn("STOP 後位置核對 3/3",ui.review_text["text"])
        self.assertIn("勿補打",ui.review_text["text"])
        ui.details.invoke()
        self.assertIn("26844",ui.detail_log["text"])
        self.assertNotIn("26844 µL",ui.detail_log["text"])
        self.assertTrue(self.managed(ui.warning_label))
        ui.current_action.invoke()
        self.app.go.assert_called_once_with("recovery")
        self.app.stop.assert_not_called()

    def test_new_motion_risk_bumps_previous_readbacks_in_both_languages(self):
        ui=self.mount(**interrupted())
        for lang,T,expected in (("zh",zh,"請立即檢查"),("en",en,"Check immediately")):
            self.app.lang=lang
            if T is en:
                self.s.update(interrupted())
                self.app.T=en
                ui=self.mount()
            ui.details.invoke()
            self.s["postStopReview"]=report("mismatch",1)
            self.s["postStopReview"]["last"]=dict(raw=0,targetRaw=0,motion=1,speed=1)
            self.tick()
            self.assertNotIn("26844",ui.review_text["text"])
            self.assertIn(expected,ui.warning_label["text"])
            self.assertIn(T("歷史紀錄","Historical only"),ui.review_text["text"])
            self.assertFalse(self.managed(ui.detail_log))
            self.assertTrue(self.managed(ui.warning_label))
        self.app.stop.assert_not_called()

    def test_sleep_warning_reaches_operator_while_events_open(self):
        ui=self.mount(state="running",runId="r",stepId="hold",phase="wait",sleepProtected=True)
        ui.details.invoke()
        self.s["sleepProtected"]=False
        self.tick()
        self.assertFalse(self.managed(ui.detail_log))
        self.assertTrue(self.managed(ui.warning_label))
        self.assertIn("休眠防護",ui.warning_label["text"])
        self.app.canvas.yview_moveto.assert_called_with(0)

    def test_stop_fallback_only_when_shell_button_absent(self):
        self.app.T=en
        self.app.lang="en"
        self.app.stop_btn=widgets.button(self.w.root,"Stop F12",self.app.stop)
        self.app.stop_btn.pack()
        ui=self.mount(state="running",runId="r",stepId="load",sleepProtected=True)
        self.assertFalse(self.managed(ui.current_action))
        self.assertEqual(ui.details["text"],"Events and diagnostics")
        ui.details.invoke()
        self.assertTrue(self.managed(self.app.stop_btn))
        self.app.stop_btn.pack_forget()
        self.tick()
        self.assertTrue(self.managed(ui.current_action))
        self.assertEqual(ui.current_action["text"],"Stop")
        ui.current_action.invoke()
        self.app.stop.assert_called_once()
        self.s.update(state="stopping",stopAttempted=True)
        self.tick()
        self.assertTrue(ui.current_action.instate(("disabled",)))
        self.assertFalse(self.managed(ui.detail_log))
        self.assertFalse(self.managed(ui.c))
        self.assertIn("Watch the devices",ui.review_text["text"])

    def test_completed_estimate_caution_and_history(self):
        ui=self.mount(state="completed",stepId="delivery",zeroReview=review("verified",3))
        self.assertIn("零點位置已核實 3/3",ui.follow_label["text"])
        self.assertIn("實際液量仍須另行確認",ui.follow_label["text"])
        self.assertNotIn("26844",ui.follow_label["text"])
        self.assertFalse(self.managed(ui.c))
        ui.details.invoke()
        self.assertIn("26844",ui.detail_log["text"])
        ui.stats.invoke()
        self.assertTrue(self.managed(ui.c))
        self.assertFalse(self.managed(ui.detail_log))
        self.assertEqual(ui.direction,0)

    def test_compact_review_keeps_all_used_ports_totals_and_notes(self):
        p=self.app.project
        p["experiment"]["notes"]="Review the fixture"
        p["steps"].append(dict(id="rinse",type="chip_rinse",washPort=7,chipPort=1,cycles=1,
                                volumeUl=10,aspirateFlowUlMin=120,flowUlMin=60))
        plan=model.plan(p)
        before=deepcopy(p)
        for T in (zh,en):
            text=monitor._review_text(T,"isolated",p,plan,compact=True,current_port=5)
            full=monitor._review_text(T,"isolated",p,plan)
            for phrase in ("COM4","COM5","Review the fixture","P7 → P1","P7 → P8","P2 → P1","P3 → P1",
                           T("晶片出口","chip outlet"),T("外部廢液","external waste"),"P5", "µL/min"):
                self.assertIn(phrase,text)
            for detail in ("P4","P6","9600 Bd","ID 128"):
                self.assertNotIn(detail,text)
                self.assertIn(detail,full)
            self.assertEqual([k for k,v in monitor._checks(T,p,False)],["routing","primed","pulsed"])
        self.assertEqual(p,before)

    def test_full_and_compact_dialog_have_identical_x1_gate(self):
        self.w.tcl.createcommand("toplevel",self.w.make)
        self.w.tcl.createcommand("grab",lambda *a:"")
        seen=[]
        def inspect(dialog):
            options=self.w.options
            def button(text):
                name=next(k for k,v in options.items() if v.get("-text")==text)
                return dialog.nametowidget(name)
            output=next(k for k,v in options.items() if k.endswith(".!text"))
            states=[(k,o["-variable"]) for k,o in options.items() if "-variable" in o]
            self.assertEqual(len(states),0)
            start=button("啟動實機")
            self.assertTrue(start.instate(("disabled",)))
            self.assertIn("HC-JYF-X1",options[output]["value"])
            self.assertNotIn("9600 Bd",options[output]["value"])
            self.assertIn("X1 八通閥",self.w.labels())
            self.assertTrue(start.instate(("disabled",)))
            button("完整明細").invoke()
            self.assertTrue(start.instate(("disabled",)))
            self.assertIn("9600 Bd",options[output]["value"])
            self.assertIn("HC-JYF-X1",options[output]["value"])
            button("一鍵核對").invoke()
            self.assertFalse(start.instate(("disabled",)))
            button("返回重點").invoke()
            self.assertFalse(start.instate(("disabled",)))
            self.assertEqual(options[output]["-state"],"disabled")
            seen.append("reviewed")
            button("取消").invoke()
        p=self.app.project
        with patch.object(monitor.tk.Toplevel,"wait_window",inspect), patch("tkinter.font.Font"):
            self.assertIsNone(monitor.review(self.app,p,model.plan(p),x1_check=SimpleNamespace(position=5)))
        self.assertEqual(seen,["reviewed"])
