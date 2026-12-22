"""One-click preflight. Real Tcl bindings, recorded widgets, no device I/O."""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch
import test_consent083 as fixtures
from test_monitor063 import zh, en
from desktop import application, monitor, model


CORE = {"routing", "primed", "pulsed", "confirmX1"}
P1, P8, COMM = "autoP1WasteRecovery", "autoP8Home", "autoCommResume"


class Review100(TestCase):
    def setUp(self):
        base = fixtures.CommunicationConsent()
        self.addCleanup(base.doCleanups)
        base.setUp()
        self.app, self.p, self.x, self.w = base.app, base.project, base.check, base.w

    def run_review(self, operate, *, launch=False, x1=True):
        p, app, w = self.p, self.app, self.w
        plan = model.plan(p)
        first_count = app.runner.start.call_count
        visits = []
        T = app.T
        def inspect(dialog):
            controls = {dialog.nametowidget(k): v for k,v in w.options.items() if k.startswith(str(dialog)+".")}
            def find(s):
                return next(c for c,opt in controls.items() if opt.get("-text")==s)
            self.find = find
            self.start = find(T("啟動實機排氣","Start hardware priming") if plan.get("strokes")
                              else T("啟動實機","Start hardware"))
            self.review = find(T("一鍵核對","Confirm review"))
            self.cancel = find(T("取消","Cancel"))
            self.opts = [c for c,opt in controls.items() if "-variable" in opt]
            self.assertTrue(self.start.instate(("disabled",)))
            for c in self.opts:
                self.assertFalse(c.master.master.master.winfo_manager())
                self.assertEqual(int(w.root.getvar(c.cget("variable"))),0)
            self.start.invoke()
            self.assertEqual(app.runner.start.call_count, first_count)
            operate()
            self.assertEqual(app.runner.start.call_count, first_count)
            visits.append(True)

        check = self.x if x1 else None
        with patch.object(monitor.tk.Toplevel, "wait_window", inspect), patch("tkinter.font.Font"):
            if launch:
                result = application.Application._review_start(app,p,plan,check,check.binding)
            else:
                result = monitor.review(app,p,plan,x1_check=check)
        self.assertEqual(visits,[True],str(app.error.call_args))
        self.assertFalse(w.errors,w.errors)
        return result

    def confirm(self):
        self.review.invoke()
        self.assertFalse(self.start.instate(("disabled",)))
        self.start.invoke()

    def test_all_eligible_by_one_explicit_action_both_languages(self):
        for lang,T in (("zh",zh),("en",en)):
            self.app.lang, self.app.T = lang, T
            def operate():
                self.assertEqual(len(self.opts),3)
                visible = [o["-text"] for o in self.w.options.values() if "-variable" not in o]
                for word in ("P8","P1","26844","X1",T("送出後無法中止","Cannot be stopped"),
                             T("不補打","No top-up"),T("全程在場","stay present")):
                    self.assertTrue(any(word in line for line in visible),word)
                self.confirm()
            self.assertEqual(self.run_review(operate),dict.fromkeys(CORE|{P1,P8,COMM},True))

    def test_click_never_starts_device_and_cancel_never_reuses(self):
        def cancel():
            self.review.invoke()
            self.assertFalse(self.start.instate(("disabled",)))
            self.cancel.invoke()
        self.run_review(cancel,launch=True)
        self.app.runner.start.assert_not_called()
        self.run_review(self.confirm,launch=True)
        self.app.runner.start.assert_called_once()
        args, opts = self.app.runner.start.call_args
        self.assertEqual(args[1],dict.fromkeys((CORE-{"confirmX1"})|{P1,P8,COMM},True))
        self.assertIs(opts["x1_check"],self.x)
        self.assertFalse({P1,P8,COMM} & set(self.app.data))

    def test_undo_and_report_never_start(self):
        def operate():
            self.review.invoke()
            self.find("完整明細").invoke()
            self.assertFalse(self.start.instate(("disabled",)))
            self.find("取消核對").invoke()
            self.find("返回重點").invoke()
            self.assertTrue(self.start.instate(("disabled",)))
            self.start.invoke()
            self.cancel.invoke()
        self.assertIsNone(self.run_review(operate))

    def test_editing_permissions_revokes_previous_review(self):
        def operate():
            self.review.invoke()
            self.find("自訂復原").invoke()
            self.assertTrue(self.start.instate(("disabled",)))
            self.review.invoke()
            self.assertFalse(self.start.instate(("disabled",)))
            box = next(c for c in self.opts if "STOP" in c.cget("text"))
            self.w.root.setvar(box.cget("variable"),1)
            box.invoke()
            self.assertTrue(self.start.instate(("disabled",)))
            self.confirm()
        self.assertEqual(self.run_review(operate),dict.fromkeys(CORE|{COMM},True))

    def test_custom_manual_and_switch_back(self):
        def operate():
            self.find("自訂復原").invoke()
            self.confirm()
        self.assertEqual(self.run_review(operate),dict.fromkeys(CORE,True))
        def again():
            self.find("自訂復原").invoke()
            self.review.invoke()
            self.find("返回全部授權").invoke()
            self.assertTrue(self.start.instate(("disabled",)))
            self.confirm()
        self.assertEqual(self.run_review(again),dict.fromkeys(CORE|{P1,P8,COMM},True))

    def test_no_grant_outside_current_route_or_on_reload(self):
        self.p["steps"]=self.p["steps"][:1]
        self.assertEqual(self.run_review(self.confirm),dict.fromkeys(CORE|{P1,COMM},True))
        self.p["steps"]=[dict(id="wash",type="wash",washPort=7,wastePort=8,cycles=2,
                              volumeUl=30,flowUlMin=60,aspirateFlowUlMin=120)]
        self.assertEqual(self.run_review(self.confirm),dict.fromkeys(CORE|{P8,COMM},True))
        self.assertEqual(self.run_review(self.confirm,x1=False),dict.fromkeys(CORE-{"confirmX1"},True))
        self.app.resume_source060={"previous":"run"}
        self.assertEqual(self.run_review(self.confirm),dict.fromkeys(CORE,True))

    def test_priming_keeps_own_contract(self):
        self.p["steps"]=[dict(id="prime",type="prime",sourcePort=7,wastePort=8,
                              volumeUl=253,strokeUl=250,flowUlMin=120)]
        self.assertEqual(self.run_review(self.confirm),
                         dict(primeRouting=True,primeZero=True,primeWaste=True,confirmX1=True))

    def test_insufficient_volume_blocks_even_after_review(self):
        self.p["inventory"]={str(v["id"]):dict(name=v["name"],role=v["role"],availableUl=1,reserveUl=None)
                             for v in self.p["ports"] if v["id"] in (7,8)}
        def operate():
            self.assertTrue(self.review.instate(("disabled",)))
            self.review.invoke()
            self.assertTrue(self.start.instate(("disabled",)))
            self.cancel.invoke()
        self.run_review(operate,launch=True)
        self.app.runner.start.assert_not_called()

    def test_changed_snapshot_after_review_refuses_start(self):
        def operate():
            self.review.invoke()
            self.p["steps"][0]["volumeUl"] += 1
            self.start.invoke()
        self.run_review(operate,launch=True)
        self.app.error.assert_called_once()
        self.app.runner.start.assert_not_called()
