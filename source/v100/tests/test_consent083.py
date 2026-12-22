"""Per-run GUI authorization. Tcl controllers only, with serial access blocked."""
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import test_ui079 as fixtures
from test_monitor063 import zh, en
from desktop import application, model, monitor


class CommunicationConsent(TestCase):
    def setUp(self):
        fixture = fixtures.AutoHomeUI()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.ui, self.app, self.w = fixture, fixture.app, fixture.w
        self.check, self.project = fixture.check, fixture.project
        a = self.app
        a.path = Path(self.enterContext(TemporaryDirectory()))/"data"/"draft.json"
        a.consume060 = Mock(return_value=True)
        a.error, a.refresh, a.notify = Mock(), Mock(), Mock()
        a.runner = Mock()
        a.runner.start.return_value = {"runId":"once"}

    def review(self, *, comm=False, home=False, cancel=False, launch=False, offer=True, p8=True):
        a, p = self.app, self.project
        plan = model.plan(p)
        T = a.T
        seen = []

        def inspect(dialog):
            opts = {k:v for k,v in self.w.options.items() if k.startswith(str(dialog)+".")}
            def button(caption):
                return dialog.nametowidget(next(k for k,v in opts.items() if v.get("-text")==caption))
            def select(key, value):
                self.w.root.setvar(opts[key]["-variable"], int(value))
                dialog.nametowidget(key).invoke()
            keys = [k for k,v in opts.items() if "-variable" in v]
            resume = [k for k in keys if "STOP" in opts[k]["-text"]]
            divert = [k for k in keys if "26844" in opts[k]["-text"] and "P1" in opts[k]["-text"]]
            hard = [k for k in keys if "26844" in opts[k]["-text"] and k not in divert]
            for key in divert:
                self.assertEqual(int(self.w.root.getvar(opts[key]["-variable"])), 0)
            self.assertEqual((len(resume), len(hard)), (int(offer), int(p8)))
            req = [k for k in keys if k not in resume+hard+divert]
            self.assertEqual(len(req), 0)
            start = button(T("啟動實機排氣","Start hardware priming") if plan.get("strokes") else
                           T("啟動實機","Start hardware"))
            self.assertTrue(start.instate(("disabled",)))
            if resume:
                caption = opts[resume[0]]["-text"]
                for words in (T("僅本次", "this run"), T("六輪唯讀", "six consecutive read-only"),
                              T("待核實", "unverified"), T("不補液", "No top-up")):
                    self.assertIn(words, caption)
            if resume or hard or divert:
                button(T("自訂復原","Customize recovery")).invoke()
            for key in resume + hard:
                self.assertEqual(int(self.w.root.getvar(opts[key]["-variable"])), 0)
                select(key, comm if key in resume else home)
            self.assertTrue(start.instate(("disabled",)))
            button(T("完整明細", "Full details")).invoke()
            button(T("一鍵核對","Confirm review")).invoke()
            self.assertFalse(start.instate(("disabled",)))
            button(T("返回重點", "Key details")).invoke()
            for key in resume + hard:
                self.assertEqual(int(self.w.root.getvar(opts[key]["-variable"])), int(comm if key in resume else home))
            seen.append(True)
            (button(T("取消", "Cancel")) if cancel else start).invoke()

        with patch.object(monitor.tk.Toplevel, "wait_window", inspect), patch("tkinter.font.Font"):
            if launch:
                result = application.Application._review_start(a, deepcopy(p), plan, self.check, self.check.binding)
            else:
                result = monitor.review(a, p, plan, x1_check=self.check)
        self.assertEqual(seen, [True])
        return result

    def test_off_by_default_independent_and_not_saved(self):
        before = deepcopy(self.project)
        required = dict(primed=True, pulsed=True, routing=True)
        for lang, T in (("zh", zh), ("en", en)):
            self.app.T, self.app.lang = T, lang
            self.assertIsNone(self.review(comm=True, home=True, cancel=True))
            for comm, home in ((False,False),(True,False),(False,True),(True,True),(False,False)):
                self.review(comm=comm, home=home, launch=True)
                self.app.error.assert_not_called()
                args, kw = self.app.runner.start.call_args
                self.assertIs(kw["x1_check"], self.check)
                self.assertEqual(args[1], {**required,
                    **({"autoCommResume":True} if comm else {}), **({"autoP8Home":True} if home else {})})
                self.assertNotIn("autoCommResume", args[0])
                self.assertEqual(self.project, before)
                self.assertNotIn("autoCommResume", self.app.data)
        self.assertEqual(self.app.runner.start.call_count, 10)

    def test_p1_without_waste_and_excluded_runs(self):
        self.project["steps"] = [self.project["steps"][0]]
        self.assertIs(self.review(comm=True, p8=False)["autoCommResume"], True)
        self.app.resume_source060 = {"previous":"run"}
        self.assertNotIn("autoCommResume", self.review(offer=False, p8=False))
        self.app.resume_source060 = None
        self.project["steps"] = [dict(id="prime", type="prime", sourcePort=7, wastePort=8,
                                      volumeUl=253, strokeUl=250, flowUlMin=120)]
        self.assertNotIn("autoCommResume", self.review(offer=False, p8=False))

    def test_recheck_profile_and_destination_before_launch(self):
        p, a, c = self.project, self.app, self.check
        plan = model.plan(p)
        offered = lambda check: monitor.can_offer_auto_comm(a,p,plan,check)
        self.assertTrue(offered(c))
        for bad in (None, replace(c, binding={}), replace(c, position=0), replace(c, pump=(128,4,512,256,1))):
            self.assertFalse(offered(bad))
        a.preview = True
        self.assertFalse(offered(c))
        a.preview, a.wiring = False, "shared"
        self.assertFalse(offered(c))
        a.wiring = "isolated"
        plan["projectSnapshot"]["name"] += " other"
        self.assertFalse(offered(c))
        plan = model.plan(p)
        for x in plan["actions"]:
            if x["type"]=="dispense":
                x["pistonToUl"] = 1
        self.assertFalse(offered(c))
        for value, check in ((True, c), ("true", c), (1, c), (True, None)):
            ack = dict(primed=True,pulsed=True,routing=True,confirmX1=True,autoCommResume=value)
            with patch.object(monitor,"review",return_value=ack):
                application.Application._review_start(a, deepcopy(p), plan if value is True else model.plan(p), check)
        a.consume060.assert_not_called()
        a.runner.start.assert_not_called()
        self.assertEqual(a.error.call_count, 4)

    def test_completed_schedule_only_informs_and_preserves_history(self):
        from desktop import history, quick070, verify064
        for T, language in ((zh, "zh"), (en, "en")):
            self.app.T, self.app.lang = T, language
            s = dict(state="completed", archiveState="complete", recoveryRequired=False,
                     stepId="delivery",lastCompletedStepId="delivery",autoCommResumeCount=2,
                     lastCommReview={"stopDisposition":"prevented"},pumpPositionUl=0)
            ui = self.ui.h.mount(**s)
            self.assertEqual(quick070.level(s), quick070.NORMAL)
            self.assertIn(T("排程完成，2 次排液量待核實", "Schedule complete · unverified discharges: 2"),
                          ui.stage_label["text"])
            self.assertIn(T("請勿依估計量補液", "Do not top up"), ui.follow_label["text"])
            self.assertNotIn("26844", ui.follow_label["text"])
            self.assertFalse(self.ui.h.managed(ui.approval))
            self.assertFalse(self.ui.h.managed(ui.warning_label))
            self.assertEqual(monitor._progress(s, self.project["steps"])[0], 1)
            raw = {"summary":s,"appVersion":"0.8.3","archiveState":"complete"}
            row = history._verified(raw)
            self.assertEqual(row["status"], "completed")
            self.assertNotIn("lastCommReview", row)
            self.assertIn(T("自動續跑 2 次", "faults: 2"), history._review_notes(T, row))
            history._apply_check(row, (dict(status="completed"), None, None))
            self.assertFalse(verify064.comm_note(T,row))
            for x in (False, True, -1, 0, "2", 2.0, 10001):
                self.assertFalse(verify064.comm_note(T,{"autoCommResumeCount":x}))
            self.app.runner.start.assert_not_called()
            self.app.confirm_step.assert_not_called()
            self.app.stop.assert_not_called()

    def test_schedule_receipt_does_not_confirm_liquid_or_replay_permission(self):
        from desktop import plan070, progress070
        p = self.project
        p["steps"] = p["steps"][:1]
        events = []
        for i,a in enumerate((a for a in model.plan(p)["actions"] if a["type"] in ("aspirate","dispense")), 1):
            common = dict(stepId=a["stepId"], portId=a["portId"], phase=a["phase"])
            events.append(dict(common,kind="motion_intent",motion=a["type"],valvePort=a["portId"],
                               pumpPositionUl=a["pistonFromUl"],requestedRateUlMin=a["flowUlMin"],
                               requestedTargetUl=a["pistonToUl"]))
            receipt = dict(common,kind="stroke_verified",strokeIndex=i,direction=a["type"],fromUl=a["pistonFromUl"],
                           positionUl=a["pistonToUl"],requestedUl=a["pistonToUl"],flowUlMin=a["flowUlMin"],
                           reviewedZero=False)
            if a["type"]=="dispense":
                events.append(dict(common,kind="automatic_comm_review",strokeIndex=i,volumeConfirmed=False))
                receipt.update(commReviewed=True,volumeConfirmed=False)
            events.append(receipt)
        events.append(dict(kind="step_completed",stepId=p["steps"][0]["id"]))
        rows,completed,used = progress070._rows(p,events)
        self.assertEqual(completed, 1)
        view = dict(summary=dict(state="completed",autoCommResumeCount=1),completedSeal=True,pending=None,
                    original=p,rows=rows)
        self.assertEqual([row[-1] for row in plan070._display(view,zh)], ["已核實","液量待核實"])
        self.assertIn("液量待核實",plan070._explain(view,None,None,zh)[0])
        self.assertFalse(self.app.data.get("autoCommResume"))
