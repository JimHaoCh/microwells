"""Tcl controller tests. The launch dialogs cannot access serial devices here."""
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import manual034
import test_monitor065 as fixture
from desktop import application, guidance077, model, monitor, quick070, rc_panel, session060, shell040
from test_monitor063 import zh, en
from test_monitor064 import interrupted


class AutoHomeUI(TestCase):
    def setUp(self):
        h = self.h = fixture.FocusMonitor()
        self.addCleanup(h.doCleanups)
        h.setUp()
        self.addCleanup(h.tearDown)
        self.app = h.app
        self.w = h.w
        self.w.tcl.createcommand("toplevel", self.w.make)
        self.w.tcl.createcommand("grab", lambda *a: "")
        self.project = self.app.project
        bindings = {role: dict(port=self.project["hardware"][role]["port"], address=128, baudrate=9600)
                    for role in ("pump", "valve")}
        self.check = manual034.Check((128,4,512,256,0), manual034.TYPE_ONE, 1, bindings)

    def dialog(self, select, *, check=True, optional=True, cancel=False, launch=False):
        T = self.app.T
        x1 = self.check if check else None
        p = self.project
        plan = model.plan(p)
        seen = []

        def inspect(dialog):
            opts = {k: v for k, v in self.w.options.items() if k.startswith(str(dialog)+".")}
            def button(text):
                return dialog.nametowidget(next(k for k,v in opts.items() if v.get("-text")==text))
            def mark(key, value):
                self.w.root.setvar(opts[key]["-variable"], int(value))
                dialog.nametowidget(key).invoke()
            # Check the P8 gate without opting in to the separate communication policy.
            keys = [k for k, v in opts.items() if "-variable" in v and "STOP" not in v["-text"]
                    and not ("P1" in v["-text"] and "26844" in v["-text"])]
            home = [k for k in keys if "26844" in opts[k]["-text"]]
            self.assertEqual(len(home), int(optional))
            self.assertEqual(len(keys) - len(home), 0)
            start = button(T("啟動實機排氣","Start hardware priming") if plan.get("strokes") else
                           T("啟動實機", "Start hardware"))
            self.assertTrue(start.instate(("disabled",)))
            if any("-variable" in opt for opt in opts.values()):
                button(T("自訂復原","Customize recovery")).invoke()
            if home:
                warning = opts[home[0]]["-text"]
                for literal in ("P8", T("無法中斷","Cannot be stopped"), T("不補液","No top-up"),
                                T("無壓","unpressurized"), T("開放廢液","vented waste")):
                    self.assertIn(literal, warning)
                self.assertEqual(int(self.w.root.getvar(opts[home[0]]["-variable"])), 0)
                mark(home[0], select)
                self.assertTrue(start.instate(("disabled",)))
            button(T("完整明細","Full details")).invoke()
            button(T("一鍵核對","Confirm review")).invoke()
            self.assertFalse(start.instate(("disabled",)))
            button(T("返回重點","Key details")).invoke()
            if home:
                self.assertEqual(int(self.w.root.getvar(opts[home[0]]["-variable"])), int(select))
            seen.append(True)
            (button(T("取消","Cancel")) if cancel else start).invoke()

        with patch.object(monitor.tk.Toplevel, "wait_window", inspect), patch("tkinter.font.Font"):
            if launch:
                result = application.Application._review_start(self.app, deepcopy(p), plan, x1, x1.binding)
            else:
                result = monitor.review(self.app, p, plan, x1_check=x1)
        self.assertEqual(seen, [True])
        return result

    def test_authorization_only_once_and_only_on_final_start(self):
        original = deepcopy(self.project)
        self.assertIsNone(self.dialog(True, cancel=True))
        required = dict(primed=True, pulsed=True, routing=True, confirmX1=True)
        self.assertEqual(self.dialog(False), required)
        self.assertEqual(self.dialog(True), dict(required, autoP8Home=True))
        self.app.T, self.app.lang = en, "en"
        self.assertEqual(self.dialog(False), required)
        self.assertEqual(self.project, original)

    def test_no_consent_for_prime_p1_no_x1_or_old_resume(self):
        self.assertNotIn("autoP8Home", self.dialog(False, check=False, optional=False))
        self.app.resume_source060 = {"prior": "run"}
        self.assertNotIn("autoP8Home", self.dialog(False, optional=False))
        self.app.resume_source060 = None
        self.project["steps"] = [self.project["steps"][0]]
        self.assertNotIn("autoP8Home", self.dialog(False, optional=False))
        self.project["steps"][0].update(conditioningCycles=1, conditioningUl=10)
        self.assertTrue(self.dialog(True)["autoP8Home"])
        self.project["steps"] = [dict(id="prime", type="prime", sourcePort=7, wastePort=8,
                                      volumeUl=253, strokeUl=250, flowUlMin=120)]
        self.assertNotIn("autoP8Home", self.dialog(False, optional=False))

    def test_changed_profile_pairing_or_snapshot_disables_checkbox(self):
        p, a, c = self.project, self.app, self.check
        plan = model.plan(p)
        allowed = lambda check: monitor.can_offer_auto_home(a,p,plan,check)
        self.assertTrue(allowed(c))
        for bad in (replace(c, binding={}), replace(c, position=0), replace(c, pump=(128,4,512,256,1))):
            self.assertFalse(allowed(bad))
        a.preview = True
        self.assertFalse(allowed(c))
        a.preview, a.wiring = False, "shared"
        self.assertFalse(allowed(c))
        a.wiring = "isolated"
        plan["projectSnapshot"]["name"] += " changed"
        self.assertFalse(allowed(c))
        p["hardware"]["usbPairing"] = deepcopy(c.binding)
        p["hardware"]["usbPairing"]["pump"]["serial_number"] = "other-adapter"
        self.assertFalse(monitor.can_offer_auto_home(a,p,model.plan(p),c))

    def test_fresh_boolean_reaches_runner_without_editing_draft(self):
        a = self.app
        a.path = Path(self.enterContext(TemporaryDirectory()))/"data"/"draft.json"
        a.consume060 = Mock(return_value=True)
        a.error, a.refresh, a.notify = Mock(), Mock(), Mock()
        a.runner = Mock()
        a.runner.start.return_value = {"runId":"once"}
        before = deepcopy(self.project)
        for select in (True, False):
            self.dialog(select, launch=True)
            a.error.assert_not_called()
            args, kw = a.runner.start.call_args
            self.assertIs(kw["x1_check"], self.check)
            self.assertEqual(args[0]["hardware"]["usbPairing"], self.check.binding)
            self.assertNotIn("confirmX1", args[1])
            self.assertEqual(args[1].get("autoP8Home"), True if select else None)
            self.assertEqual("autoP8Home" in args[1], select)
            self.assertEqual(self.project, before)
            self.assertNotIn("autoP8Home", a.data)
        self.assertEqual(a.runner.start.call_count, 2)

    def test_active_return_has_no_cached_flow_and_no_stale_stop_claim(self):
        ui = self.h.mount(state="running", phase="wash", stepId="flush", valvePort=8, motion="dispense",
                          motionPort=8, pumpAgeSeconds=.01, valveAgeSeconds=.01, pumpPositionUl=0,
                          pumpMotion=1, requestedTargetUl=0, autoP8Homing=True, sleepProtected=True)
        self.assertEqual(ui.direction, 0)
        self.assertFalse(self.h.managed(ui.c))
        self.assertIn("P8 自動光電復位",ui.stage_label["text"])
        self.assertIn("F12 僅取消後續流程",ui.follow_label["text"])
        self.assertIn("取消後續",ui.current_action["text"])
        self.h.s.update(state="stopping")
        self.h.tick()
        self.assertIn("無法中斷",ui.follow_label["text"])
        self.h.s.clear()
        self.h.s.update(interrupted(), autoP8HomeUnconfirmed=True)
        self.h.tick()
        self.assertIn("復位結果未核實",ui.warning_label["text"])
        self.assertIn("無法證明",ui.review_text["text"])
        self.assertNotIn("3/3",ui.review_text["text"])
        self.assertIn("核對復位",ui.current_action["text"])
        self.assertEqual(quick070.level(self.h.s), quick070.HOLD)
        self.assertFalse(guidance077.candidate(self.h.s))
        self.assertIsNone(quick070.proof(self.h.s, Mock()))

    def test_cancellation_uses_runner_only_and_close_does_not_interrupt_home(self):
        a = self.app
        a.finished060 = a.dialog060 = a.homing051 = a.closing060 = False
        a.stage060, a.hardware_live = "main", True
        a.test_cancel, a.callback = None, Mock()
        a.runner, a.notify = Mock(), Mock()
        a.status.update(state="running",autoP8Homing=True)
        a.runner.snapshot.return_value = a.status
        a.runner.stop.return_value = dict(a.status,state="stopping")
        session060.Session.close(a)
        self.assertFalse(a.closing060)
        a.runner.stop.assert_not_called()
        a.stop.assert_not_called()
        application.Application.stop(a)
        a.runner.stop.assert_called_once_with()
        self.assertIn("F12 無法中止",a.notify.call_args.args[0])
        self.assertNotIn("STOP",a.notify.call_args.args[0])

    def test_header_strip_and_breadcrumb_hide_previous_motion_during_return(self):
        a = self.app
        a.indicator, a.stop_btn, a.strip060, a.breadcrumb061 = (
            monitor.tk.Label(a.root, text="") for _ in range(4))
        a.previous061 = Mock()
        a.hardware_live, a.active, a.stage060 = True, "run", "main"
        a.edits, a.trail061, a.page_names061, a.user060 = {}, [], {"run":"監控"}, ""
        a.status.update(state="running", phase="wash", motion="dispense", motionPort=8, valvePort=8,
                        stepId="flush", pumpPositionUl=0, pumpAgeSeconds=.01, valveAgeSeconds=.01)
        a.update_strip060 = lambda:session060.Session.update_strip060(a)
        with patch.object(shell040,"update",shell040.location):
            a.status["autoP8Homing"] = True
            application.Application.indicate(a)
            self.assertIn("取消後續",a.stop_btn["text"])
            self.assertIn("光電復位",a.breadcrumb061["text"])
            self.assertIn("光電復位",a.strip060["text"])
            self.assertNotIn("0 µL",a.strip060["text"])
            a.status["autoP8Homing"] = False
            application.Application.indicate(a)
            self.assertIn("停止執行",a.stop_btn["text"])
            self.assertIn("排液",a.breadcrumb061["text"])
        event = "P8 optical return verified at rest. Volume unknown. No discharge repeated."
        s = dict(state="completed", events=[{"message":event}])
        self.assertIn("未重送排液",monitor._diagnostics(zh,"zh",s,{}))
        self.assertIn(event,monitor._diagnostics(en,"en",s,{}))

    def test_manual_closure_is_preserved_but_no_service_retry_uses_prior_stop(self):
        self.app.status.update(state="fault", recoveryRequired=True, autoP8HomeUnconfirmed=True)
        p = SimpleNamespace(app=self.app, reading=None)
        for locked, choices, expected in ((True, ("home",), ()), (True, ("resolve",), ("resolve",)),
                                           (False, ("unlock","home","align"), ("unlock",))):
            p._standard = Mock(return_value=(locked,"",choices,choices))
            route, grade = rc_panel.Panel._routing(p)
            self.assertEqual(route[3], expected)
            self.assertEqual(grade, quick070.NORMAL)
