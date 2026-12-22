"""Check the compact shell with real Tcl commands. Never dispatch device operations."""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch
import tkinter as tk
from tkinter import ttk
from desktop import shell040, history
import test_headless050 as base


class TaskShell(TestCase):
    setUp=base.HardwareViews.setUp
    tearDown=base.HardwareViews.tearDown
    app=base.HardwareViews.app

    def visible(self,parent):
        for w in parent.winfo_children():
            if w.winfo_manager():
                yield w
                yield from self.visible(w)

    def find(self,parent,caption):
        return next(w for w in self.visible(parent) if w.cget("text")==caption)

    def test_file_menu_only_in_editor_holds_same_guards(self):
        app=self.app()
        for lang in ("zh","en"):
            app.set_lang(lang)
            app.go("protocol")
            self.assertEqual(app.file065.winfo_manager(),"pack")
            self.assertFalse(app.editbar.winfo_manager())
            self.assertEqual(len(app.edits),4)
            self.assertTrue(app.edits[app.undo].instate(("disabled",)))
            self.assertTrue(app.edits[app.redo].instate(("disabled",)))
            self.assertFalse(app.edits[app.open].instate(("disabled",)))
            app.pending=True
            app.indicate()
            self.assertTrue(all(w.instate(("disabled",)) for w in app.edits.values()))
            app.pending=False
            app.indicate()
            app.nav["manual"].invoke()
            self.assertFalse(app.file065.winfo_manager())
            self.assertIn(app.T("流程編輯","Protocol"),app.previous061.cget("text"))
            app.previous061.invoke()
            self.assertEqual(app.active,"protocol")
            self.assertTrue(app.file065.winfo_manager())

    def test_one_settings_action_per_destination(self):
        app=self.app()
        for lang in ("zh","en"):
            app.set_lang(lang)
            app.go("settings")
            draft=deepcopy(app.project)
            with patch.object(app,"go") as go:
                for zh,en,target,view in [
                    ("管路配置","Tubing","tubing","route"), ("分段排氣","Priming","tubing","prime"),
                    ("試劑與廢液","Inventory","tools","stock"), ("校正與管路紀錄","Calibration","tools","dead"),
                    ("實驗總覽","Overview","home",None), ("設備與孔位","Devices and ports","setup",None),
                    ("檢查與復原","Check & recover","recovery",None), ("進階診斷","Diagnostics","diagnostics",None),
                    ("驗收紀錄","Device tests","acceptance",None)]:
                    go.reset_mock()
                    self.find(app.inner,app.T(zh,en)).invoke()
                    go.assert_called_once_with(target)
                    if view:
                        self.assertEqual(app.tube_view if target=="tubing" else app.tool_tab,view)
            self.assertEqual(draft,app.project)

    def test_normal_editor_strip_hides_usb_but_live_position_and_stop_stay_visible(self):
        a=self.app()
        a.project["hardware"]["pump"]["port"]="COM4"
        a.project["hardware"]["valve"]["port"]="COM5"
        a.user060="Tester"
        a.go("protocol")
        self.assertEqual(a.stop_btn["style"],"Standby.TButton")
        self.assertIn("Tester",a.strip060["text"])
        self.assertNotIn("COM",a.strip060["text"])
        a.status=dict(state="running",motion="dispense",motionPort=1,valvePort=1,pumpPositionUl=9,
                      valveAgeSeconds=.05,pumpAgeSeconds=.05)
        a.hardware_live=True
        a.indicate()
        self.assertIn("9 µL",a.strip060["text"])
        self.assertTrue(a.stop_btn.winfo_manager())
        self.assertIn("F12",a.stop_btn["text"])
        self.assertEqual(a.stop_btn["style"],"Danger.TButton")
        self.assertEqual(a.previous061["state"],"disabled")
        a.hardware_live=False

    def test_recovery_navigation_remains_visible_while_technical_rows_are_closed(self):
        a=self.app()
        a.go("protocol")
        a.status["recoveryRequired"]=True
        a.indicate()
        self.assertEqual(a.indicator["text"],"待核對")
        self.assertTrue(a.quick.winfo_manager())
        self.assertNotEqual(a.quick["bg"],shell040.NAVY)
        a.guard=lambda:False
        a.quick.invoke()
        self.assertEqual(a.active,"protocol")
        a.guard=None
        a.quick.invoke()
        self.assertEqual(a.active,"recovery")
        self.assertEqual(a.quick["bg"],shell040.ACTIVE)
        self.assertTrue(a.stop_btn.winfo_manager())
        self.assertTrue(a.page.retry.winfo_manager())

    def test_blank_history_one_passive_route(self):
        a=self.app()
        a.go("history")
        self.assertFalse(any(isinstance(w,ttk.Treeview) for w in self.visible(a.inner)))
        self.assertIsNotNone(self.find(a.inner,"尚無實驗紀錄"))
        with patch.object(a,"start",side_effect=AssertionError("no launch")):
            self.find(a.inner,"前往流程編輯").invoke()
            self.assertEqual(a.active,"protocol")

    def test_history_filters_are_independent_of_details(self):
        a=self.app()
        rec=history._summary(dict(runId="idx",mode="hardware",state="fault",name="Device check",
            endedAt="2026-12-18T01:02:03+00:00",error="PLEASE CHECK STOP",events=[dict(message="EVENT READOUT")]))
        a.data["history"]=[rec]
        before=deepcopy(rec)
        with patch.object(history.ttk.Treeview,"selection",return_value=("0",)), \
                patch.object(history.ttk.Treeview,"get_children",return_value=("0",)), \
                patch.object(a,"io",side_effect=AssertionError("no automatic archive operation")):
            for lang in ("zh","en"):
                a.set_lang(lang)
                a.go("history")
                def text():
                    return " ".join(str(w.cget("text")) for w in self.visible(a.inner))
                self.assertIn("PLEASE CHECK STOP",text())
                self.assertNotIn("idx",text())
                self.assertIn(a.T("實機封存 JSON","Hardware JSON"),text())
                self.assertIn(a.T("核對封存","Check archive"),text())
                self.assertNotIn(a.T("事件 CSV","Events CSV"),text())
                self.assertFalse(any(isinstance(w,tk.Text) for w in self.visible(a.inner)))
                self.find(a.inner,a.T("＋  事件與明細","＋  Events & details")).invoke()
                log=next(w for w in self.visible(a.inner) if isinstance(w,tk.Text))
                self.assertIn("EVENT READOUT",self.widgets.options[str(log)]["value"])
                self.assertIn(a.T("事件 CSV","Events CSV"),text())
                self.assertIn("idx",text())
                self.find(a.inner,a.T("−  收合明細","−  Hide details")).invoke()
                self.assertIn("PLEASE CHECK STOP",text())
                self.assertNotIn("idx",text())
                self.assertEqual(rec,before)

    def test_no_cached_zero_or_stale_value_during_monitoring(self):
        a=self.app()
        a.go("run")
        a.hardware_live=True
        for lang in ("zh","en"):
            a.lang=lang
            a.status=dict(state="running",valvePort=1,pumpPositionUl=0,pumpAgeSeconds=.01,
                          valveAgeSeconds=.01,motionPort=1,motion="dispense",pumpVerification="reviewing_zero")
            a.update_strip060()
            self.assertIn(a.T("零點核對中","Checking zero"),a.strip060["text"])
            self.assertNotIn("0 µL",a.strip060["text"])
            a.status.update(pumpVerification="rechecking")
            a.update_strip060()
            self.assertNotIn("0 µL",a.strip060["text"])
            a.status.update(pumpVerification="tracking",pumpAgeSeconds=4,pumpPositionUl=8)
            a.update_strip060()
            self.assertNotIn("8 µL",a.strip060["text"])
            a.status.update(pumpAgeSeconds=.2)
            a.update_strip060()
            self.assertIn("8 µL",a.strip060["text"])
            a.status.update(state="stopping")
            a.update_strip060()
            self.assertIn(a.T("停機待核實","Stop unconfirmed"),a.strip060["text"])
            self.assertNotIn("8 µL",a.strip060["text"])
        a.hardware_live=False

    def test_post_stop_risk_follows_recovery_and_device_pages_before_new_read(self):
        from test_monitor064 import interrupted, report
        a=self.app()
        a.status=interrupted()
        a.status["recoveryRequired"]=True
        a.status["postStopReview"]=report("mismatch",1)
        for lang in ("zh","en"):
            a.lang=lang
            for code in (1,65535):
                a.status["postStopReview"]["last"]["motion"]=code
                for dest in ("recovery","setup"):
                    a.go(dest)
                    text=" ".join(str(w.cget("text")) for w in self.visible(a.inner))
                    self.assertIn(a.T("請立即檢查","Check immediately"),text)
                    self.assertNotIn("26844 µL",text)
                    self.assertTrue(a.status["recoveryRequired"])
