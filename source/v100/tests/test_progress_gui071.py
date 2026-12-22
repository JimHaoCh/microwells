"""Offline monitor projections and Tcl controls, with no serial device."""
from copy import deepcopy
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
import desktop
from desktop import monitor, quick070
import modbus
from test_headless050 import WidgetRecorder
from test_monitor063 import en, zh, program
from test_monitor064 import interrupted, checking


def returning(**changes):
    state = dict(state="running", runId="readback", stepId="load", strokeIndex=2,
                 phase="delivery", deliveryStage="formal", valvePort=1, motionPort=1,
                 motion="dispense", requestedTargetUl=0, requestedRateUlMin=60.0,
                 pumpPositionUl=0, pumpTargetUl=0, pumpMotion=1, matchingPumpSamples=0,
                 pumpAgeSeconds=.03, valveAgeSeconds=.07, pumpVerification="confirming",
                 formalVolumeUl=99, displacedVolumeUl=20, sleepProtected=True,
                 stepFraction=.994444, elapsedSeconds=186.6)
    state.update(changes)
    return state


class ZeroReturnMonitor(TestCase):
    def setUp(self):
        self.serial=self.enterContext(patch.object(modbus,"_serial_factory",side_effect=AssertionError("serial")))
        self.w=WidgetRecorder()
        self.addCleanup(self.w.root.destroy)
        self.s={}
        self.app=SimpleNamespace(root=self.w.root, inner=self.w.root, canvas=Mock(),
            lang="zh", T=zh, project=program(), data={}, status=self.s,
            live=lambda:self.s, go=Mock(), start=Mock(), stop=Mock(), confirm_step=Mock(),
            on_tick=lambda fn:setattr(self,"tick",fn))
        self.app.project["hardware"]["pump"]["port"]="COM4"
        self.app.project["hardware"]["valve"]["port"]="COM5"

    def tearDown(self):
        self.serial.assert_not_called()
        self.app.start.assert_not_called()
        self.app.confirm_step.assert_not_called()
        self.app.go.assert_not_called()
        self.assertFalse(self.w.errors, self.w.errors)

    def mount(self,s):
        self.s.update(s)
        return monitor.build(self.app,self.w.root)

    def managed(self,item):
        while item is not self.w.root:
            if not item.winfo_manager():
                return False
            item=item.master
        return True

    def test_zero_while_moving_not_treated_as_stopped_or_missing_one(self):
        ui=self.mount(returning())
        copied=deepcopy(self.s)
        self.assertIn("回零確認中",ui.stage_label["text"])
        self.assertIn("仍回報運動",ui.follow_label["text"])
        self.assertNotIn("下一步",ui.follow_label["text"])
        self.assertEqual(ui.percent_label["text"],"已核實 0 / 5 步")
        self.assertNotIn("99%",ui.progress_label["text"])
        self.assertEqual(ui.direction,0)
        self.assertIsNone(ui.timer)
        self.assertLess(float(ui.progress["value"]),1)
        self.assertFalse(self.managed(ui.detail_log))
        ui.stats.invoke()
        self.assertEqual(ui.metrics[3][1]["text"],"核對中")
        self.assertTrue(self.managed(ui.metrics[3][1]))
        self.assertEqual(ui.metrics[4][1]["text"],"20 µL")
        ui.details.invoke()
        self.assertTrue(self.managed(ui.detail_log))
        self.assertIn("99 µL",ui.detail_log["text"])
        self.assertIn("勿依差值補打",ui.detail_log["text"])
        self.assertEqual(copied,self.s)
        self.app.stop.assert_not_called()
        ui.current_action.invoke()
        self.app.stop.assert_called_once()

    def test_first_sample_precedes_verification_and_motion_can_reappear(self):
        ui=self.mount(returning(pumpVerification="near_target"))
        self.assertIn("回零確認中",ui.stage_label["text"])
        self.assertEqual(ui.direction,0)
        self.s.update(pumpMotion=0,matchingPumpSamples=1,pumpVerification="confirming")
        self.tick()
        self.assertIn("停穩核對 1/2",ui.follow_label["text"])
        self.s["pumpMotion"]=1
        self.tick()
        self.assertNotIn("1/2",ui.follow_label["text"])
        self.assertIn("仍回報運動",ui.follow_label["text"])
        self.s.update(pumpMotion=0,matchingPumpSamples=2)
        self.tick()
        self.assertIn("等待本次核對",ui.follow_label["text"])
        self.assertNotIn("100%",self.w.labels())
        self.s.update(motion=None,formalVolumeUl=100,pumpVerification="verified",
                      lastCompletedStepId="load",stepId="hold",phase="wait",waitRemainingSeconds=10)
        self.tick()
        self.assertNotIn("回零",ui.stage_label["text"])
        self.assertEqual(ui.metrics[3][1]["text"],"100 µL")
        self.assertIn("00:00:10",ui.stage_label["text"])

    def test_last_step_keeps_detail_only_estimate_for_unverified_outflow(self):
        self.app.T,self.app.lang=en,"en"
        ui=self.mount(returning(stepId="delivery",lastCompletedStepId="flush",formalVolumeUl=199))
        self.assertIn("Checking zero return",ui.stage_label["text"])
        self.assertIn("still reports motion",ui.follow_label["text"])
        self.assertNotIn("99%",self.w.labels())
        self.assertIn("4 / 5",ui.percent_label["text"])
        self.s.clear()
        self.s.update(interrupted())
        self.tick()
        self.assertEqual(ui.metrics[3][1]["text"],"Unverified")
        self.assertIn("Actual volume unknown",ui.review_text["text"])
        ui.details.invoke()
        self.assertIn("Last cumulative dose estimate 199 µL",ui.detail_log["text"])

    def test_other_phases_targets_and_stale_status_do_not_claim_a_live_zero(self):
        for bad in (dict(state="stopping"),dict(motion="aspirate"),dict(pumpPositionUl=1),
                    dict(pumpTargetUl=1),dict(requestedTargetUl=120),dict(requestedTargetUl=False),
                    dict(pumpTargetUl=None),dict(pumpVerification="rechecking"),dict(pumpVerification="verified"),
                    dict(error="error"),dict(recoveryRequired=True),dict(checkpoint={"stepId":"ask"})):
            with self.subTest(changes=bad):
                self.assertFalse(monitor._returning(returning(**bad)))
        panel=self.mount(returning(pumpAgeSeconds=.501))
        self.assertIn("等待最新回讀",panel.follow_label["text"])
        self.assertNotIn("仍回報運動",panel.follow_label["text"])
        self.s.update(pumpAgeSeconds=.02,pumpMotion=None)
        self.tick()
        self.assertNotIn("停穩核對",panel.follow_label["text"])
        self.assertEqual(panel.direction,0)

    def test_reviewing_anomaly_keeps_three_round_indicator_and_stop_control(self):
        ui=self.mount(returning(**checking()))
        self.assertIn("唯讀核對零點 1/3",ui.stage_label["text"])
        self.assertIn("不重送",ui.follow_label["text"])
        self.assertEqual(ui.current_action["text"],"停止")
        self.assertNotIn("99%",ui.progress_label["text"])
        self.assertEqual(ui.metrics[3][1]["text"],"核對中")

    def test_only_the_affected_counter_is_held(self):
        ui=self.mount(returning(phase="chip_rinse",chipRinseVolumeUl=39))
        self.assertEqual(ui.metrics[3][1]["text"],"99 µL")
        self.assertEqual(ui.metrics[5][1]["text"],"核對中")
        self.s.update(phase="wash",motionPort=8,valvePort=8)
        self.tick()
        self.assertEqual(ui.metrics[5][1]["text"],"39 µL")
        self.assertIn("P8", ui.stage_label["text"])
        self.assertIn("回零確認中", ui.stage_label["text"])

    def test_footer_consistent_with_monitor_during_return_and_rechecks(self):
        from desktop import session060
        app=self.app
        app.active="run"
        app.hardware_live=True
        app.user060=""
        app.strip060=monitor.tk.Label(self.w.root,text="")
        for T in (zh,en):
            app.T=T
            self.s.clear()
            self.s.update(returning())
            session060.Session.update_strip060(app)
            self.assertIn(T("回零確認中","Checking zero return"),app.strip060["text"])
            self.assertNotIn("0 µL",app.strip060["text"])
            self.s.update(pumpVerification="reviewing_zero")
            session060.Session.update_strip060(app)
            self.assertIn(T("零點核對中","Checking zero"),app.strip060["text"])
            self.s.update(pumpVerification="verified",pumpMotion=0)
            session060.Session.update_strip060(app)
            self.assertIn("0 µL",app.strip060["text"])

    def test_inline_owns_action_until_dismissed_never_hides_active_stop(self):
        api=SimpleNamespace(Inline=Mock(),reason=Mock(return_value="Unavailable"),context=Mock(return_value=True))
        inline=api.Inline.return_value
        inline.update.return_value=True
        self.enterContext(patch.object(desktop,"rapid071",api,create=True))
        self.enterContext(patch.object(quick070,"pending_archive",return_value=True))
        self.enterContext(patch.object(quick070,"related",return_value=True))
        self.enterContext(patch.object(quick070,"level",return_value=quick070.REVIEW))
        self.app.active="run"
        self.app.preview=False
        self.app.io=Mock()
        ui=self.mount(interrupted())
        self.assertIs(ui.inline,inline)
        frame=api.Inline.call_args.args[1]
        self.assertTrue(self.managed(frame))
        for item in (ui.current_action,ui.warning_label,ui.review_text,ui.step_label):
            self.assertFalse(self.managed(item))
        ui.current_action.invoke()
        self.app.go.assert_not_called()
        ui.details.invoke()
        self.assertTrue(self.managed(ui.detail_log))
        self.s.clear()
        self.s.update(state="idle")
        self.tick()
        self.assertTrue(self.managed(frame))
        self.assertFalse(self.managed(ui.current_action))
        self.assertFalse(self.managed(ui.details))
        self.s.update(returning())
        self.tick()
        self.assertFalse(self.managed(frame))
        self.assertTrue(self.managed(ui.current_action))
        self.assertEqual(ui.current_action["text"],"停止")
        ui.current_action.invoke()
        self.app.stop.assert_called_once()
        self.app.io.assert_not_called()
        api.Inline.assert_called_once()

    def test_ineligible_event_gets_concrete_reason(self):
        api=SimpleNamespace(Inline=Mock(),reason=Mock(return_value="無法核實中斷封存"))
        self.enterContext(patch.object(desktop,"rapid071",api,create=True))
        self.app.active="run"
        self.app.io=Mock()
        ui=self.mount(interrupted())
        self.tick()
        self.assertIn("無法核實中斷封存",ui.review_text["text"])
        self.assertIn("勿補打",ui.review_text["text"])
        self.assertTrue(self.managed(ui.current_action))
        api.reason.assert_called_once()
        api.Inline.assert_not_called()
        self.app.io.assert_not_called()


class LiveMonitorIntegration(TestCase):
    def test_render_while_running_then_stop_and_release_without_leaving_monitor(self):
        from test_quick070 import Recovery070
        c = Recovery070()
        self.addCleanup(c.doCleanups)
        c.setUp()
        a = c.gate()
        a.project = deepcopy(c.t.project)
        a.stage060, a.active = "main", "run"
        a.shell()
        a.status = returning(stepId=a.project["steps"][0]["id"], phase="wash",
                             motionPort=8, valvePort=8, projectSnapshot=deepcopy(a.project))
        a.hardware_live = True
        a.refresh()
        page = a.page
        self.assertIsNone(page.inline)
        self.assertIn("回零確認中", page.stage_label["text"])
        a.status = c.incident(n=5)
        a.hardware_live = False
        a.indicate()
        a.callback()
        self.assertIs(a.page,page)
        self.assertTrue(page.inline.frame.winfo_manager())
        p = page.inline.panel
        p._auto()
        a.callback()
        self.assertEqual(p.state,"ready",p.outcome)
        self.assertIn("解除鎖定", p.submit_button["text"])
        self.assertTrue(page.current_action.instate(("disabled",)))
        self.assertFalse(page.current_action.winfo_manager())
        self.assertFalse(page.warning_label.master.master.winfo_manager())
        c.untouched()
        p.submit_button.invoke()
        a.callback()
        self.assertEqual(p.state,"released",p.outcome)
        self.assertEqual(a.status["state"],"idle")
        self.assertEqual(a.active,"run")
        self.assertIs(a.page,page)
        self.assertTrue(page.inline.frame.winfo_manager())
        self.assertTrue(page.current_action.instate(("disabled",)))
        self.assertFalse(page.current_action.winfo_manager())
        self.assertFalse(page.details.master.winfo_manager())
        c.ask.assert_not_called()
        c.untouched(locked=False)
