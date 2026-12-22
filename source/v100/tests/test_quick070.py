"""Production RTU, persisted interruption, Tcl UI and no live serial ports."""
from copy import deepcopy
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import executor
import test_zero069 as trace
from test_manual034 import NoDelayEvent
from test_headless050 import WidgetRecorder
from test_monitor063 import zh, en
from desktop import application, monitor, quick070 as quick, rc_panel, plan070, welcome060


class Recovery070(TestCase):
    def setUp(self):
        self.sim = trace.FastZero()
        self.addCleanup(self.sim.doCleanups)
        self.sim.setUp()
        self.addCleanup(self.sim.tearDown)
        self.t = t = self.sim.t
        t.runner.shutdown()
        t.root = t.root / "MicrowellFlow"
        self.new_runner()
        t.runner.app_version="0.7.1"  # historical pending run; viewer stays current
        self.w = WidgetRecorder()
        self.addCleanup(self.w.root.destroy)
        self.enterContext(patch.object(rc_panel,"Event",NoDelayEvent))
        self.ask = self.enterContext(patch.object(rc_panel.messagebox,"askyesno",return_value=False))

    def new_runner(self):
        t = self.t
        t.runner = executor.Runner(storage=t.root,clock=lambda:t.t)
        t.runner.app_version = trace.VERSION
        self.addCleanup(t.runner.shutdown)

    def incident(self, n=1, *, persistent=False, restart=False):
        original = executor.SerialDriver.stop
        def stop(driver):
            response = original(driver)
            if not persistent:
                self.t.pump.update({3:0,4:0,8:0})
            return response
        with patch.object(executor.SerialDriver,"stop",stop):
            event = self.sim.drive([trace.MOVING]*n+[(26844,0,1)],"fault")
        self.writes = tuple(self.t.commands)
        if restart:
            self.t.runner.shutdown()
            self.new_runner()
            event = self.t.runner.snapshot()
        return event

    def untouched(self,locked=True):
        self.assertEqual(self.w.errors,[])
        self.assertEqual(self.writes,tuple(self.t.commands))
        self.assertEqual(self.t.runner.record.marker.exists(),locked)
        self.assertEqual(self.t.runner.snapshot()["recoveryRequired"],locked)

    def gate(self, lang="zh"):
        a = self.app = application.Application(self.w.root,self.t.root,self.t.runner)
        a.project = deepcopy(self.t.project)
        a.project["hardware"] = self.t.cfg
        a.set_lang(lang)
        a.refresh()
        def io(worker, done):
            a.pending=True
            a.indicate()
            value=worker()
            a.pending=False
            done(value)
        self.enterContext(patch.object(a,"io",side_effect=io))
        self.assertEqual(a.active,"gate")
        return a

    def click(self,title):
        keys = [path for path,o in self.w.options.items() if o.get("-text")==title and o.get("-command")]
        self.assertEqual(len(keys),1,(title,keys))
        self.w.tcl.call(keys[0],"invoke")

    def panel(self,lang="zh"):
        a = self.gate(lang)
        # V0.7.1 installs an inline page with no motion or resume controls.
        self.assertIsNone(a.home_button060)
        self.assertIsNone(a.continue_button060)
        a.go("recovery")
        self.assertEqual(a.active,"recovery")
        p=a.page
        p.retry.invoke()
        self.untouched()
        self.assertEqual(p.state,"ready",p.outcome)
        self.assertEqual(p.grade,quick.REVIEW,(p.choices,p.outcome))
        self.assertEqual(p.choices,("unlock",))
        self.assertEqual(p.action,"unlock")
        self.assertEqual(p.selectors,{})
        self.assertFalse(p.arm())
        self.assertFalse(p.consents)
        self.assertIsNotNone(p.ticket071)
        return p

    def consent(self,p):
        self.assertFalse(p.arm())
        self.assertIsNotNone(p.submit_button)
        self.assertFalse(p.submit_button.instate(("disabled",)))
        self.assertFalse(p.consents)
        self.assertIsNone(p._approval)
        self.assertIsNone(p.clicked071)

    def test_no_stop_three_round_notice_only(self):
        z = self.sim.drive([trace.MOVING,(26844,0,0)]+[trace.REST]*3)
        self.assertEqual(quick.level(z),quick.NOTICE)
        self.assertNotIn(trace.STOP,self.t.commands)
        self.assertFalse(z["recoveryRequired"])
        self.assertEqual(quick.level(dict(z,stopAttempted=True)),quick.NORMAL)
        z["zeroReview"]["readings"][0]["raw"]=26844
        self.assertEqual(quick.level(z),quick.NORMAL)

    def test_single_and_pair_pass_after_restart(self):
        z=self.incident(n=2)
        self.assertTrue(z["positionAnomaly"]["singlePositionOnly"])
        self.assertEqual(quick.level(z),quick.REVIEW)
        self.t.runner.shutdown()
        self.new_runner()
        z=self.t.runner.snapshot()
        self.assertTrue(z["restarted"])
        self.assertEqual(quick.level(z),quick.REVIEW)
        self.untouched()

    def test_stop_evidence_and_order_fail_closed(self):
        z=self.incident()
        self.assertEqual(quick.level(z),quick.REVIEW)
        self.assertEqual(quick.level(dict(z,requestedRateUlMin=120.0)),quick.REVIEW)
        for change in (dict(stopAcknowledged=False),dict(stopError="timeout"),dict(stopAttempted=False),
                dict(requestedRateUlMin=120.01),dict(requestedRateUlMin="120"),dict(requestedRateUlMin=True),
                dict(interruptedPort=7),dict(interruptedMotion="aspirate"),dict(valvePort=1),
                dict(stepId="another"),dict(requestedTargetUl=1),dict(faultDevice="valve"),
                dict(faultTransaction={"errorClass":"NoResponse"}),dict(stopResultAt=z["startedAt"]),
                dict(storageError="Disk error"),dict(strokeIndex=True),dict(stopWritePrevented=True),
                dict(state="stopped"),dict(runId=None)):
            with self.subTest(change=change):
                self.assertEqual(quick.level(dict(z,**change)),quick.HOLD)
        for key, change in (("positionAnomaly",dict(raw=65535)),("positionAnomaly",dict(raw=26845)),
                ("positionAnomaly",dict(targetRaw=1)),
                ("postStopReadback",dict(pumpMotion=1)),("postStopReadback",dict(samples=1)),
                ("postStopReadback",dict(error="lost")),("postStopReview",dict(samples=2)),
                ("postStopReview",dict(elapsedMs=751)),("postStopReview",dict(state="incomplete"))):
            self.assertEqual(quick.level(dict(z,**{key:dict(z[key],**change)})),quick.HOLD)
        for change in (dict(raw=1),dict(targetRaw=1),dict(valvePort=1),dict(valveTarget=1),
                       dict(motion=1),dict(speed=1),dict(pumpAt=z["stopRequestedAt"])):
            other=deepcopy(z)
            other["postStopReview"]["readings"][1].update(change)
            self.assertEqual(quick.level(other),quick.HOLD)
        self.untouched()

    def test_two_bad_reads_before_a_clean_stop_still_require_advanced_review(self):
        original=executor.SerialDriver.stop
        def stop(driver):
            ack=original(driver)
            self.t.pump.update({3:0,4:0,8:0})
            return ack
        with patch.object(executor.SerialDriver,"stop",stop):
            s=self.sim.drive([trace.MOVING,(26844,0,0),(26844,0,0)],"fault")
        self.assertEqual(s["zeroReview"]["state"],"failed")
        self.assertEqual(s["postStopReview"]["state"],"verified")
        self.assertEqual(quick.level(s),quick.HOLD)
        self.assertIsNone(quick.proof(s,self.t.runner))

    def test_damaged_or_absent_progress_after_restart(self):
        z=self.incident(restart=True)
        rec=self.t.runner.record
        key=z["runId"]
        seal=rec.runs/(key+".progress.json")
        self.assertTrue(quick.proof(z,self.t.runner))
        seal.write_bytes(b"{}\n")
        self.assertIsNone(quick.proof(z,self.t.runner))
        a=self.gate()
        a.go("recovery")
        p=a.page
        p.retry.invoke()
        self.assertEqual(p.grade,quick.HOLD)
        self.assertFalse(p.choices)
        self.assertIsNotNone(p.advanced)
        seal.unlink()
        self.assertFalse(quick.pending_archive(rec,key))
        self.assertIsNone(quick.proof(z,self.t.runner))
        p.retry.invoke()
        self.assertEqual(p.grade,quick.HOLD)
        self.assertFalse(p.choices)
        self.untouched()

    def test_any_recovery_attempt_damaged_or_failed_blocks_quick_even_after_restart(self):
        z=self.incident()
        rec=self.t.runner.record
        key=z["runId"]
        rec.acquire()
        try:
            rec.record_recovery(key,{"kind":"recovery_failed"})
        finally:
            rec.release()
        self.assertIsNone(quick.proof(z,self.t.runner))
        self.t.runner.shutdown()
        self.new_runner()
        a=self.gate()
        self.assertNotIn("快速復原核對",self.w.labels())
        a.go("recovery")
        p=a.page
        for bad in (None,b'{"entry":',b''):
            if bad is not None:
                (rec.runs/(key+".recovery.jsonl")).write_bytes(bad)
            p.retry.invoke()
            self.assertEqual(p.grade,quick.HOLD)
            self.assertFalse(p.choices)
            self.assertFalse(p.arm())
            self.untouched()

    def test_seal_changes_between_inspection_and_consent(self):
        z=self.incident()
        p=self.panel()
        self.consent(p)
        path=self.t.runner.record.runs/(z["runId"]+".progress.json")
        path.write_bytes(b"{}\n")
        self.ask.return_value=True
        p.submit_button.invoke()
        self.assertEqual(p.state,"failed")
        self.assertEqual(p.grade,quick.HOLD)
        self.assertFalse(p.consents)
        self.untouched()

    def test_seal_loss_on_final_device_read_vetoes_release_and_records_failure(self):
        z=self.incident()
        p=self.panel()
        self.consent(p)
        record=self.t.runner.record
        seal=record.runs/(z["runId"]+".progress.json")
        checks=[]
        def lose_seal(port,register,count):
            if port=="COM4" and register==3:
                checks.append(count)
                if len(checks)==4:
                    seal.unlink()
        self.t.rig.on_read=lose_seal
        self.ask.return_value=True
        p.submit_button.invoke()
        self.assertEqual(len(checks),4)
        self.assertEqual(p.state,"failed")
        self.assertEqual(p.grade,quick.HOLD)
        self.assertEqual([e["kind"] for e in record._read_recovery(z["runId"])["recoveryEvents"]],
                         ["recovery_failed"])
        self.untouched()

    def test_manual_or_service_history_changed_prevents_quick_release(self):
        z=self.incident()
        self.assertTrue(quick.proof(z,self.t.runner))
        for marker in ("manual070.epoch","recovery051.epoch"):
            f=self.t.root/marker
            f.write_bytes(b"A"*32)
            self.assertIsNone(quick.proof(z,self.t.runner))
            f.unlink()
        self.untouched()

    def test_monitor_routes_to_inspection_only(self):
        z = self.incident()
        for T,lang in ((zh,"zh"),(en,"en")):
            app = SimpleNamespace(root=self.w.root,runner=self.t.runner,project=self.t.project,status=z,data={},lang=lang,T=T,
                              live=lambda:z,on_tick=Mock(),go=Mock(),start=Mock(),stop=Mock(),confirm_step=Mock())
            page=monitor.build(app,self.w.root)
            self.assertIn(quick.label(T,quick.REVIEW),page.warning_label["text"])
            self.assertEqual(page.current_action["text"],T("快速復原核對","Quick recovery check"))
            page.current_action.invoke()
            app.go.assert_called_once_with("recovery")
            for f in (app.start,app.stop,app.confirm_step):
                f.assert_not_called()
        self.untouched()

    def test_readonly_release_after_restart_and_explicit_draft_review(self):
        z=self.incident(n=2,restart=True)
        self.enterContext(patch.object(plan070,"offer",return_value=True))
        call=self.enterContext(patch.object(plan070,"open_review"))
        p=self.panel("en")
        for text in ("Level 2","Actual volume","Unknown","Original port","Alarm","no overheating"):
            self.assertIn(text,self.w.labels())
        self.assertNotIn("Review strokes and remaining draft",self.w.labels())
        self.consent(p)
        self.ask.return_value=True
        p.submit_button.invoke()
        self.assertEqual(p.state,"released",p.outcome)
        self.ask.assert_not_called()
        self.untouched(locked=False)
        call.assert_not_called()
        self.click("Review strokes and remaining draft")
        call.assert_called_once_with(self.app,z["runId"])
        self.untouched(locked=False)

    def test_hold_decline_reset_consent_and_disallow_programmatic_submit(self):
        self.incident()
        p=self.panel()
        for text in ("第二級","實際輸送量","原行程閥位","無異常發熱"):
            self.assertIn(text,self.w.labels())
        p._run("unlock")
        p.submit("unlock")
        self.ask.assert_not_called()
        self.assertIsNone(p._approval)
        self.assertFalse(p.arm())
        self.untouched()
        self.consent(p)
        p.hold.invoke()
        self.assertEqual(p.grade,quick.HOLD)
        self.assertEqual(p.choices,())
        self.assertFalse(p.consents)
        self.assertIsNone(p.reading)
        p.retry.invoke()
        self.assertEqual(p.grade,quick.REVIEW)
        self.assertFalse(p.arm())
        self.untouched()

    def test_reread_drift_after_operator_confirms_prevents_release(self):
        self.incident()
        p=self.panel()
        self.consent(p)
        self.t.pump[4]=1
        self.ask.return_value=True
        p.submit_button.invoke()
        self.assertEqual(p.state,"failed",p.outcome)
        self.assertEqual(p.grade,quick.HOLD)
        self.assertFalse(p.consents)
        self.untouched()

    def test_stale_confirmation_does_not_survive_evidence_change(self):
        self.incident()
        p=self.panel()
        self.consent(p)
        self.app.status["postStopReadback"]["samples"]=1
        p.submit_button.invoke()
        self.assertEqual(p.state,"held")
        self.assertFalse(p.consents)
        self.untouched()

    def test_alarm_wrong_port_or_motion_no_quick_unlock(self):
        self.incident()
        p=self.panel()
        for device,changes in ((self.t.valve,{1:1,2:1}),(self.t.pump,{8:1}),(self.t.pump,{7:1}),
                                    (self.t.pump,{31:1}),(self.t.pump,{3:26844})):
            prior=dict(device)
            with self.subTest(changes=changes):
                device.update(changes)
                p.retry.invoke()
                self.assertEqual(p.grade,quick.HOLD)
                self.assertFalse(p.consents)
                self.assertEqual(p.choices,())
                if 8 in changes or 31 in changes or 3 in changes:
                    self.assertIsNone(p.advanced)
                self.untouched()
            device.update(prior)

    def test_persistent_out_of_range_no_automatic_recovery(self):
        z=self.incident(persistent=True)
        self.assertEqual(quick.level(z),quick.HOLD)
        a=self.gate()
        self.assertNotIn("快速復原核對",self.w.labels())
        a.go("recovery")
        p=a.page
        p.retry.invoke()
        self.assertEqual(p.grade,quick.HOLD)
        self.assertFalse(p.choices)
        self.assertIsNone(p.advanced)
        self.assertIn("第三級",self.w.labels())
        self.untouched()
        # Independent readings later become healthy. The old failure remains
        # on record. No direct unlock and advanced controls are opt-in only.
        self.t.pump.update({3:0,4:0,8:0})
        p.retry.invoke()
        self.assertEqual(p.grade,quick.HOLD)
        self.assertFalse(p.choices)
        self.assertIsNotNone(p.advanced)
        p.advanced.invoke()
        self.assertEqual(p.grade,quick.HOLD)
        self.assertFalse(p.choices)
        self.ask.return_value=True
        p.advanced.invoke()
        self.assertEqual(p.grade,quick.NORMAL)
        self.assertTrue(p.choices)
        self.assertFalse(p.arm())
        p.retry.invoke()
        self.assertEqual(p.grade,quick.HOLD)
        self.assertFalse(p.choices)
        self.untouched()

    def test_unresolved_exit_offers_cancel_or_force_exit_only(self):
        self.incident(restart=True)
        a=self.gate()
        self.w.tcl.createcommand("toplevel",self.w.make)
        with patch.object(welcome060,"_show"):
            self.assertEqual(welcome060.exit_choice(a,True),"cancel")
        self.assertIn("忽略復位並強制關閉",self.w.labels())
        self.assertIn("取消",self.w.labels())
        self.assertNotIn("強制復位並關閉",self.w.labels())
        self.assertNotIn("核對 0 µL 後關閉",self.w.labels())
        self.untouched()
