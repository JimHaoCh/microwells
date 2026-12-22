"""Read-only endpoint disclosures in both languages. Tcl only, no hardware."""
from copy import deepcopy
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import modbus
from desktop import history, model, monitor, verify064
from test_headless050 import WidgetRecorder
from test_monitor062 import snapshot
from test_monitor063 import program, zh, en


def advisory():
    return dict(volumeToleranceUl=2, volumeWarningCount=1,
                lastVolumeWarning=dict(stepId="load", strokeIndex=1, port=2, requestedUl=120,
                                       positionUl=118, deltaUl=-2, toleranceUl=2, finalUl=120))


def fault():
    rows = [dict(raw=249, targetRaw=250, motion=0, valvePort=7, valveTarget=7,
                 pumpAt=f"2026-12-21T04:08:55.{i}00+00:00", valveAt=f"2026-12-21T04:08:55.{i}60+00:00")
            for i in (4, 6)]
    return dict(state="fault", stepId="wash", strokeIndex=1,
                requestedTargetUl=250, pumpPositionUl=249, pumpMotion=1, pumpTargetUl=250,
                faultDevice="pump", interruptedMotion="aspirate", interruptedPort=7, recoveryRequired=True,
                faultTransaction=dict(function=3, register=3, count=2, errorClass="NoResponse", noReply=True),
                stopAcknowledged=True, postStopReadback=dict(reportedStopped=True, pumpMotion=0, samples=2),
                postStopPosition=dict(state="observed", samples=2, readings=rows, last=rows[-1].copy(),
                                      port=7, target=250, time="2026-12-21T04:08:55.200+00:00",
                                      elapsedMs=480, budgetMs=750))


class Exposure(TestCase):
    def test_preflight_uses_the_candidate_no_extra_gate(self):
        p = program()
        for limit in (None, 0, 2, 3):
            if limit is not None:
                p["hardware"]["volumeToleranceUl"] = limit
            before = deepcopy(p)
            for T in (zh, en):
                for compact in (True, False):
                    label = monitor._review_text(T,"isolated",p,model.plan(p),compact=compact)
                    self.assertIn(T("抽液容許誤差","draw tolerance"), label)
                    self.assertIn({None:"±2", 2:"±2", 3:"±3", 0:"0"}[limit]+" µL", label)
                    self.assertEqual(len(monitor._checks(T,p,False)),3)
            self.assertEqual(p, before)
        p["steps"] = [dict(id="p", type="prime", sourcePort=7, wastePort=8,
                           volumeUl=40, strokeUl=40, flowUlMin=60)]
        review = monitor._review_text(zh, "isolated", p, model.plan(p))
        self.assertNotIn("抽液容許誤差",review)

    def test_live_and_diagnostics_name_the_right_query(self):
        for reg, zh_topic, en_topic in ((3,"柱塞位置","piston position"),(7,"速度與運動","speed and motion"),
                                         (27,"識別與警報","identity and alarm")):
            s = snapshot("rechecking", live=True)
            s["pumpEndpointCheck"]["register"] = reg
            s.update(pumpReadRetries=1,lastPumpReadRetry=dict(transaction=dict(function=3,register=reg)))
            for T, lang, topic in ((zh,"zh",zh_topic),(en,"en",en_topic)):
                self.assertIn(topic,monitor._phase(T,s))
                label = monitor._diagnostics(T,lang,s,{})
                self.assertIn(topic,label)
                self.assertIn(f"FC03 0x{reg:04X}",label)
                old = dict(s,lastPumpReadRetry=None)
                self.assertIn(f"FC03 0x{reg:04X}",monitor._diagnostics(T,lang,old,{}))
                stale = dict(s,strokeIndex=9)
                self.assertNotIn(topic,monitor._phase(T,stale))

    def test_stop_readings_cannot_replace_pre_stop_or_confirm_delivery(self):
        s = fault()
        old = deepcopy(s)
        row = history._verified(dict(runId="demo",archiveState="incomplete",summary=s))
        for T, lang in ((zh,"zh"),(en,"en")):
            heading, detail = monitor._fault_text(T,s,lang,{})
            self.assertIn(T("柱塞位置","position"),heading)
            self.assertIn(T("中斷前柱塞回讀","Pre-stop piston reading"),detail)
            self.assertIn(T("當時運動中","Moving then"),detail)
            for txt in (detail,monitor._diagnostics(T,lang,s,{}),history._review_notes(T,row)):
                self.assertIn(T("STOP 後位置觀察 2/2","Post-STOP position observation 2/2"),txt)
                self.assertIn("249 / 250 µL",txt)
                self.assertIn(T("未到位","off target"),txt)
                self.assertIn(T("不自動續跑","No volume credited or automatic resume"),txt)
                self.assertNotIn(T("已核實到位","Target verified"),txt)
        self.assertEqual(s, old)
        history._apply_check(row, (None,None,ValueError()))
        self.assertNotIn("postStopPosition",row)
        self.assertNotIn("requestedTargetUl",row)

    def test_invalid_stop_observations_do_not_confirm_stop(self):
        for change in ({"motion":1},{"motion":True},{"raw":26844},{"targetRaw":249},{"raw":None}):
            s = fault()
            s["postStopPosition"]["last"].update(change)
            row = history._summary(s)
            for body in (monitor._diagnostics(zh,"zh",s,{}), history._review_notes(zh,row)):
                self.assertIn("請立即檢查",body.splitlines()[0])
                self.assertIn("僅為歷史紀錄",body)
                self.assertNotIn("位置觀察 2/2",body)
                self.assertNotIn("柱泵回報停止",body)
                self.assertNotIn("26844 µL",body)

    def test_later_motion_warning_has_priority_over_previous_draw_advisory(self):
        s = dict(fault(), **advisory())
        s["postStopPosition"].update(state="mismatch", samples=0, readings=[],
                                     last=dict(raw=26844,targetRaw=250,motion=1))
        for body in (monitor._diagnostics(zh,"zh",s,{}),history._review_notes(zh,history._summary(s))):
            self.assertIn("末筆仍回報運動",body.splitlines()[0])
            self.assertIn("初讀差 -2 µL",body)
            self.assertIn("26844",body)
            self.assertNotIn("26844 µL",body)

    def test_nonmodal_draw_warning_is_read_only_on_running_and_completion(self):
        w = WidgetRecorder()
        self.addCleanup(w.root.destroy)
        serial = self.enterContext(patch.object(modbus,"_serial_factory",side_effect=AssertionError("serial")))
        s = dict(state="running", phase="wait", stepId="hold", sleepProtected=True)
        app = SimpleNamespace(root=w.root, project=program(), status=s, data={}, lang="zh", T=zh,
                              live=lambda:s, on_tick=lambda f:setattr(self,"tick",f),
                              go=Mock(), start=Mock(), stop=Mock(), confirm_step=Mock())
        app.project["hardware"]["pump"]["port"]="COM4"
        app.project["hardware"]["valve"]["port"]="COM5"
        ui = monitor.build(app,w.root)
        ui.details.invoke()
        s.update(advisory())
        self.tick()
        self.assertTrue(ui.detail_log.winfo_manager())
        self.assertIn("初讀差 -2 µL",ui.warning_label["text"])
        self.assertIn("118 / 120 µL",ui.detail_log["text"])
        self.assertIn("複核位置 120 µL",ui.detail_log["text"])
        s.update(state="completed")
        self.tick()
        self.assertIn("初讀差 -2 µL",ui.warning_label["text"])
        app.start.assert_not_called()
        app.stop.assert_not_called()
        app.confirm_step.assert_not_called()
        serial.assert_not_called()
        self.assertFalse(w.errors)

    def test_deviation_fields_are_validated_and_cleared(self):
        original = dict(state="completed",**advisory())
        row = history._summary(original)
        self.assertIn("initial difference -2 µL",history._review_notes(en,row))
        self.assertIn("Verify actual volume separately",history._review_notes(en,row))
        history._apply_check(row,(dict(status="unknown"),None,None))
        self.assertNotIn("lastVolumeWarning",row)
        self.assertNotIn("volumeWarningCount",row)
        for altered in (dict(deltaUl=-3),dict(positionUl=True),dict(finalUl=118),dict(toleranceUl=0)):
            item = dict(original,lastVolumeWarning=dict(original["lastVolumeWarning"],**altered))
            self.assertFalse(verify064.volume_note(zh,item))

    def test_hardware_archive_selection_discloses_count_and_last_position_only(self):
        data = dict(advisory(), state="completed", volumeWarningCount=2)
        data["lastVolumeWarning"].update(strokeIndex=3,positionUl=121,deltaUl=1)
        raw = dict(summary=data,projectSnapshot=program(),runId="demo",archiveState="complete")
        pristine = deepcopy(raw)
        self.enterContext(patch.object(history.ttk.Treeview, "selection", return_value=("0",)))
        self.enterContext(patch.object(history.ttk.Treeview, "get_children", return_value=("0",)))
        for T in (zh,en):
            w = WidgetRecorder()
            self.addCleanup(w.root.destroy)
            runner = SimpleNamespace(archive=Mock(return_value=raw))
            rec = history._summary(dict(runId="demo",state="fault"))
            app = SimpleNamespace(root=w.root, T=T, data={"history":[rec]}, runner=runner,
                                  error=Mock(), io=lambda work,done:done(work()))
            history.build(app,w.root)
            check = next(k for k,item in w.options.items() if item.get("-text") == T("核對封存","Check archive"))
            w.root.nametowidget(check).invoke()
            text = w.labels()
            self.assertIn(T("柱塞位置偏差 2 次","Piston position deviations on draw (2)"),text)
            self.assertIn(T("行程 3","stroke 3"),text)
            self.assertIn("+1 µL",text)
            self.assertIn(T("實際液量仍須另行確認","Verify actual volume separately"),text)
            self.assertEqual(w.errors,[])
            self.assertEqual(raw,pristine)
