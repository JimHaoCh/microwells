"""Exercise bilingual recovery controls with a Tcl widget recorder. No hardware or display."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import executor
import hardware
import modbus
from desktop import application, rc_panel, rc_recover, recovery051 as svc
from test_headless050 import WidgetRecorder


class RecoveryControls(TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory())) / "MicrowellFlow"
        self.folder.mkdir()
        self.serial = self.enterContext(patch.object(modbus, "_serial_factory", side_effect=AssertionError("serial")))
        self.enterContext(patch.object(hardware, "enumerate_ports", return_value=[]))
        self.w = WidgetRecorder()
        self.addCleanup(self.w.root.destroy)
        self.runner = executor.Runner(storage=self.folder)
        self.addCleanup(self.runner.shutdown)
        self.opts = self.enterContext(patch.object(svc, "options", return_value=("align","home")))
        self.locked = self.enterContext(patch.object(svc, "pending", return_value=False))
        self.service = self.enterContext(patch.object(svc, "perform", return_value="OK"))
        self.sample = rc_recover.Reading("run",113,114,1,0,0,True,"Old mismatch guidance","")
        self.inspect = self.enterContext(patch.object(rc_recover,"inspect",return_value=self.sample))
        self.confirm = self.enterContext(patch.object(rc_panel.messagebox,"askyesno",return_value=True))
        self.app = application.Application(self.w.root,self.folder,self.runner)
        self.io = self.enterContext(patch.object(self.app,"io",side_effect=self.synchronous))
        self.app.go("recovery")
        self.page = self.app.page

    def tearDown(self):
        self.assertEqual(self.w.errors,[])
        self.serial.assert_not_called()

    def synchronous(self, worker, done):
        self.app.pending = True
        self.app.indicate()
        result = worker()
        self.app.pending = False
        done(result)

    def consent(self, panel=None):
        panel = panel or self.page
        self.assertTrue(panel.submit_button.instate(("disabled",)))
        self.assertTrue(panel.consents)
        for item in panel.consents:
            self.assertFalse(item.get())
            self.assertFalse(panel.arm())
            item.set(True)
        self.assertTrue(panel.arm())
        self.assertFalse(panel.submit_button.instate(("disabled",)))

    def test_bilingual_p1_picker_change_clears_checks_and_decline_resets(self):
        for lang in ("zh","en"):
            self.app.set_lang(lang)
            panel, T = self.app.page, self.app.T
            panel.recheck()
            self.assertFalse(panel.selectors)
            panel.maintenance.invoke()
            self.assertEqual(set(panel.selectors),{"align","home"})
            text = self.w.labels()
            self.assertIn(T("P1 仍接晶片","P1 connects to a chip"),text)
            self.assertNotIn("Old mismatch guidance", text)
            self.assertIn(T("強制復位","Hard Return"),text)
            self.assertIn(T("取消未完成行程","Cancel unfinished stroke"),text)
            self.assertIn("F12",text)
            panel.selectors["align"].invoke()
            self.assertIn(T("任一方向","either direction"),self.w.labels())
            self.assertIn(T("廢液","waste"),self.w.labels())
            self.assertIn(T("充液","primed"),self.w.labels())
            self.assertIn("X1",self.w.labels())
            self.consent(panel)
            panel._choose("",panel.reading)
            panel.selectors["home"].invoke()
            self.assertIn(T("無法停止復位","cannot stop homing"),self.w.labels())
            self.confirm.return_value=False
            panel.submit_button.invoke()
            self.confirm.assert_not_called()
            self.consent(panel)
            panel.submit_button.invoke()
            self.confirm.assert_called_once()
            self.assertEqual(self.confirm.call_args.kwargs["default"],rc_panel.messagebox.NO)
            self.assertIn("P1",self.confirm.call_args.args[1])
            self.assertIn("F12",self.confirm.call_args.args[1])
            self.assertFalse(panel.arm())
            self.assertTrue(all(not item.get() for item in panel.consents))
            self.service.assert_not_called()
            self.confirm.reset_mock()

    def test_homing_is_monitor_only_then_verify_is_separately_confirmed(self):
        p = self.page
        inspect = self.inspect
        def call(*args, **kw):
            self.assertTrue(kw["confirmed"] and kw["primed"] and kw["allow_x1"])
            self.assertEqual(kw["waste_port"],1)
            if kw["action"]=="home":
                self.assertTrue(kw["home_understood"])
                self.assertFalse(kw["zero_known"])
                self.assertTrue(self.app.homing051)
                self.assertFalse(self.app.pump_active)
                self.assertIn("取消監看",self.app.stop_btn["text"])
                self.assertIn("無法停止復位",self.w.labels())
                self.assertTrue(p.retry.instate(("disabled",)))
                self.assertFalse(p.selectors)
                self.locked.return_value=True
                self.opts.return_value=("resolve",)
                inspect.return_value=replace(self.sample,position=0,target=0,can_unlock=True)
                return "Hardware goal reached"
            self.assertEqual(kw["action"],"resolve")
            self.assertTrue(kw["zero_known"])
            self.assertFalse(kw["home_understood"])
            self.locked.return_value=False
            self.opts.return_value=("home",)
            inspect.return_value=replace(inspect.return_value,kind="idle",can_unlock=False,detail="")
            return "Verified without motion"
        self.service.side_effect=call
        p.retry.invoke()
        p.maintenance.invoke()
        p.selectors["home"].invoke()
        self.consent()
        p.submit_button.invoke()
        self.assertEqual(self.service.call_count,1)
        self.assertEqual(inspect.call_count,2)
        self.assertFalse(self.app.homing051 or self.app.pump_active or self.app.test_cancel)
        self.assertEqual(p.choices,("resolve",))
        self.assertEqual(p.action,"resolve")
        self.assertIn("Hardware goal reached",self.w.labels())
        self.consent()
        p.submit_button.invoke()
        self.assertEqual(self.service.call_count,2)
        self.assertEqual(inspect.call_count,3)
        self.assertFalse(p.service_lock)
        self.assertIn("Verified without motion",self.w.labels())

    def test_homing_monitor_cancel_never_dispatches_a_stop_or_assumes_arrival(self):
        def abort(*args,**kw):
            self.app.stop()
            self.assertTrue(args[4].is_set())
            self.locked.return_value=True
            raise ValueError("Readback unknown")
        self.service.side_effect=abort
        p=self.page
        p.recheck()
        p.maintenance.invoke()
        p.selectors["home"].invoke()
        self.consent()
        p.submit_button.invoke()
        self.assertEqual(p.state,"failed")
        self.assertIn("無法停止復位",self.w.labels())
        self.assertIsNone(p.submit_button)
        self.assertEqual(self.io.call_count,2)
        self.assertEqual(self.inspect.call_count,1)
        self.assertEqual(self.service.call_count,1)
        self.assertFalse(self.app.homing051)

    def test_stopped_service_allows_only_separate_confirmed_homing(self):
        self.locked.return_value=True
        p = self.page
        for actions in (("home","resolve"),("align",),("empty",),("empty","home"),()):
            self.opts.return_value=actions
            p.recheck()
            self.assertFalse(p.choices)
        self.opts.return_value=("home",)
        p.recheck()
        p.maintenance.invoke()
        self.assertEqual(set(p.selectors),{"home"})
        self.assertIn("前次復原未到位",self.w.labels())
        self.assertIn("不重送",self.w.labels())
        self.assertIn("F12",self.w.labels())
        self.service.assert_not_called()
        p.selectors["home"].invoke()
        self.consent()
        self.confirm.return_value=False
        p.submit_button.invoke()
        self.assertIn("單獨執行強制復位",self.confirm.call_args.args[1])
        self.service.assert_not_called()

    def test_pending_invalid_proof_prevents_motion_and_legacy_unlock(self):
        self.locked.return_value=True
        self.inspect.return_value=replace(self.sample,position=0,target=0,port=8,can_unlock=True)
        self.page.recheck()
        self.assertFalse(self.page.choices)
        self.assertFalse(self.page.selectors)
        self.assertIsNone(self.page.submit_button)
        self.assertIn("勿重送", self.w.labels())
        self.assertNotIn("連動測試", self.w.labels())
        self.page.submit("unlock")
        self.page.submit("home")
        self.service.assert_not_called()
        self.confirm.assert_not_called()

    def test_changed_eligibility_during_confirmation_disarms(self):
        self.page.recheck()
        self.page.maintenance.invoke()
        self.page.selectors["align"].invoke()
        self.consent()
        def lock(*args,**kw):
            self.locked.return_value=True
            return True
        self.confirm.side_effect=lock
        self.page.submit_button.invoke()
        self.assertEqual(self.page.state,"held")
        self.assertFalse(self.page.consents)
        self.service.assert_not_called()

    def test_no_service_at_p0_motion_alarm_or_unresolved_valve(self):
        p=self.page
        self.opts.return_value=("home","empty","align")
        for changed in (dict(port=0),dict(port=None),dict(motion=1),dict(alarm=1),dict(hold=True)):
            with self.subTest(changed=changed):
                if changed.pop("hold",False):
                    (self.folder/"manual-valve.pending").write_bytes(b"test")
                self.inspect.return_value=replace(self.sample,**changed)
                p.recheck()
                self.assertFalse(p.choices)
                self.assertFalse(p.selectors)
                self.assertFalse(p.consents)
                self.service.assert_not_called()

    def test_no_legacy_match_when_service_cancellation_is_available(self):
        with patch.object(rc_panel.rc_steps,"stage",return_value="match_current"):
            self.inspect.return_value=replace(self.sample,kind="manual",port=8,position=34,target=100)
            self.page.recheck()
            self.assertEqual(set(self.page.selectors),{"align","home"})
            self.page.selectors["align"].invoke()
            self.consent()
            self.page.submit_button.invoke()
            self.service.assert_called_once()
            self.assertEqual(self.service.call_args.kwargs["action"],"align")
            self.assertEqual(self.service.call_args.kwargs["waste_port"],8)
            self.assertTrue(self.service.call_args.kwargs["zero_known"])
            self.assertFalse(self.service.call_args.kwargs["home_understood"])

    def test_empty_is_explicit_no_automatic_motion_after_readback(self):
        self.opts.return_value=("empty","home")
        self.inspect.return_value=replace(self.sample,target=113,can_drain=True)
        self.page.recheck()
        self.service.assert_not_called()
        self.page.maintenance.invoke()
        self.page.selectors["empty"].invoke()
        self.assertIn("正常排空",self.w.labels())
        self.assertIn("60 µL/min",self.w.labels())
        self.consent()
        self.page.submit_button.invoke()
        self.service.assert_called_once()
        self.assertEqual(self.service.call_args.kwargs["action"],"empty")
        self.assertTrue(callable(self.service.call_args.kwargs["progress"]))
        self.assertEqual(self.inspect.call_count,2)
        self.assertFalse(self.page.consents)


class RecoveryIntegration(TestCase):
    """Tcl controls, production state machine, persistent markers and in-memory Modbus."""
    def setUp(self):
        from test_recovery051 import RecoveryService
        from test_manual034 import NoDelayEvent
        self.w = WidgetRecorder()
        self.addCleanup(self.w.root.destroy)
        self.enterContext(patch.object(rc_panel, "Event", NoDelayEvent))
        self.confirm = self.enterContext(patch.object(rc_panel.messagebox, "askyesno", return_value=True))
        self.t = getattr(self, "fixture", RecoveryService)()
        self.addCleanup(self.t.doCleanups)
        self.t.setUp()
        self.addCleanup(self.t.tearDown)

    def prepare(self):
        t=self.t
        self.addCleanup(t.runner.shutdown)
        app=self.app=application.Application(self.w.root,t.root,t.runner)
        self.assertEqual(app.active,"gate")
        app.go("recovery")
        app.project["hardware"]=t.cfg
        self.assertEqual(app.active,"recovery")
        p=self.panel=app.page
        self.assertEqual(p.state,"idle")
        def io(worker, done):
            app.pending=True
            app.indicate()
            value=worker()
            app.pending=False
            done(value)
        self.enterContext(patch.object(app,"io",side_effect=io))
        p.retry.invoke()
        self.assertEqual(p.state,"ready",p.outcome)
        self.assertFalse(t.rig.writes)
        return p

    def click(self, key):
        p=self.panel
        if key in p.selectors:
            p.selectors[key].invoke()
        self.assertEqual(p.action,key,(p.choices,p.outcome))
        self.assertFalse(p.arm())
        for b in p.consents:
            b.set(True)
        self.assertTrue(p.arm())
        p.submit_button.invoke()
        self.assertFalse(self.w.errors)
        self.assertEqual(p.state,"ready",p.outcome)

    def test_p1_conflict_align_then_empty_each_has_readonly_close(self):
        t=self.t
        t.incident()
        p=self.prepare()
        p.maintenance.invoke()
        self.assertEqual(set(p.selectors),{"align","home"})
        self.click("align")
        self.assertEqual(len(t.rig.writes),1)
        self.assertTrue(svc.pending(t.root))
        self.assertEqual(p.choices,("resolve",))
        self.click("resolve")
        self.assertTrue(t.runner.record.marker.exists())
        self.assertEqual(len(t.rig.writes),1)
        p.maintenance.invoke()
        self.assertEqual(set(p.selectors),{"empty","home"})
        self.click("empty")
        self.assertTrue(svc.pending(t.root))
        self.assertEqual(len(t.rig.writes),2)
        self.click("resolve")
        self.assertEqual(len(t.rig.writes),2)
        self.assertFalse(svc.pending(t.root))
        self.assertFalse(t.runner.record.marker.exists())
        self.assertFalse(self.app.status["recoveryRequired"])
        self.assertEqual((p.reading.position,p.reading.target),(0,0))

    def test_p0_valve_only_then_p8_home_with_no_replay(self):
        t=self.t
        t.manual()
        p=self.prepare()
        self.assertEqual(p.choices,("route_waste",))
        self.click("route_waste")
        self.assertEqual(t.rig.writes,[("COM5",modbus.write_request(128,2,8))])
        t.rig.frames.clear()
        self.assertEqual(p.reading.port,8)
        self.assertIn("home",p.selectors)
        self.click("home")
        self.assertEqual(p.choices,("resolve",))
        self.assertTrue(t.stroke.exists())
        self.click("resolve")
        self.assertFalse(t.stroke.exists())
        self.assertEqual(t.rig.writes,[("COM4",modbus.write_request(128,4,65535))])
        self.assertFalse(svc.pending(t.root))
        self.assertIn("P7 → P8",self.w.labels())

    def test_failed_empty_then_freshly_approved_home_does_not_replay_empty(self):
        t=self.t
        t.pump.update({3:113,4:113})
        t.incident()
        p=self.prepare()
        def partial(port,reg,value,frame):
            if reg==4:
                t.pump.update({3:82,4:0})
                self.app.test_cancel.set()
            return frame
        t.rig.after_write=partial
        p.maintenance.invoke()
        p.selectors["empty"].invoke()
        for item in p.consents:
            item.set(True)
        self.assertTrue(p.arm())
        p.submit_button.invoke()
        self.assertEqual(p.state,"failed")
        self.assertFalse(p.selectors)
        self.assertEqual([f for _,f in t.rig.writes],[modbus.write_request(128,4,0),modbus.write_request(128,8,0)])
        t.rig.after_write=lambda *a:a[-1]
        p.retry.invoke()
        self.assertEqual(p.choices,("home",))
        self.assertFalse(p.consents)
        self.assertIn("前次復原未到位",self.w.labels())
        p.maintenance.invoke()
        self.click("home")
        self.click("resolve")
        self.assertFalse(svc.pending(t.root))
        self.assertFalse(t.runner.record.marker.exists())
        self.assertEqual([f for _,f in t.rig.writes],[modbus.write_request(128,4,0),modbus.write_request(128,8,0),modbus.write_request(128,4,65535)])
