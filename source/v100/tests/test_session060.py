"""Native Tk + real controller against two in-memory serial transports."""
from copy import deepcopy
import gc
from pathlib import Path
import time
import tkinter as tk
from tkinter import ttk, messagebox
from unittest import TestCase
from unittest.mock import patch

from desktop import application, storage, welcome060, session060
import test_recovery051 as rig
import test_waste052 as waste
import test_resume060 as continuation


class Flow(TestCase):
    def setUp(self):
        gc.collect()
        rig.RecoveryService.setUp(self)
        self.gui=tk.Tk()
        self.gui.geometry("1190x784+4+4")
        self.errors=[]
        self.gui.report_callback_exception=lambda k,e,tb:self.errors.append(repr(e))
        self.enterContext(patch.object(messagebox,"showerror",side_effect=lambda *a,**kw:self.errors.append(a[-1])))
        self.enterContext(patch.object(session060,"Event",rig.NoDelayEvent))
        self.path=self.root/"Desktop"/"workspace.json"
        self.app=application.Application(self.gui,self.root,self.runner)
        self.app.project["hardware"]=self.cfg
        self.gui.update()

    def tearDown(self):
        self.runner.shutdown()
        if not self.app.finished060:
            for job in self.gui.tk.splitlist(self.gui.tk.call("after","info")):
                self.gui.after_cancel(job)
            self.gui.destroy()
        self.assertEqual(self.errors,[])
        self.assertTrue(all(x.closed for x in self.rig.wires))

    def wait(self):
        limit=time.monotonic()+6
        while not self.app.finished060 and self.app.busy() and time.monotonic()<limit:
            self.gui.update()
            time.sleep(.006)
        if not self.app.finished060:
            self.gui.update()
            self.assertFalse(self.app.busy(),self.errors)

    def ready(self):
        self.pump.update({3:0,4:0})
        self.app.read060()
        self.wait()
        self.assertEqual(self.app.reading060["port"],1,self.errors)
        self.assertFalse(self.rig.writes)

    def confirm(self):
        self.assertEqual(self.app.active,"names",self.errors)
        self.app.page.operator.set("林同學")
        self.app.page.submit.invoke()
        self.gui.update()
        self.assertEqual(self.app.active,"protocol",self.errors)

    def choose(self,action):
        return patch.object(welcome060,"exit_choice",return_value=action)

    def test_gate_shortcut_guard_and_names(self):
        self.assertEqual(self.app.active,"gate")
        self.assertFalse(self.app.nav)
        for page in ("protocol","manual","settings","run","home"):
            self.app.go(page)
            self.assertEqual(self.app.active,"gate")
        self.app.start(self.app.project)
        self.assertFalse(self.rig.frames)
        self.ready()
        self.app.continue_button060.invoke()
        self.wait()
        self.assertEqual(self.app.active,"names")
        self.app.go("protocol")
        self.assertEqual(self.app.active,"names")
        self.confirm()
        self.assertEqual(self.app.project["steps"],[])
        self.assertEqual(self.app.project["experiment"]["operator"],"林同學")
        self.assertEqual(len(self.app.nav),5)
        self.assertFalse(self.rig.writes)
        with self.choose("skip"):
            self.app.close()
        self.assertTrue(self.app.finished060)
        p,d=storage.load(self.path)
        self.assertEqual(d["operators060"][0],"林同學")
        self.assertEqual(d["handover060"]["exit"],"skip")
        self.assertFalse(self.rig.writes)

    def test_warning_rejected_or_closed_no_frame_both_languages(self):
        for lang in ("zh","en"):
            self.app.set_lang(lang)
            for answer in (False,None,"yes"):
                with self.choose("reset"),patch.object(welcome060,"ask_motion",return_value=answer) as ask:
                    self.app.close()
                    self.assertEqual(ask.call_count,1)
                    ask.assert_called_once_with(self.app,True)
                    self.assertFalse(self.app.finished060)
                    self.assertEqual(self.app.active,"gate")
                    self.assertFalse(self.rig.frames)

    def test_real_exit_window_cancel_and_wm_close(self):
        def hit():
            win=next(w for w in self.gui.winfo_children() if isinstance(w,tk.Toplevel))
            win.tk.call(win.protocol("WM_DELETE_WINDOW"))
        self.gui.after(50,hit)
        self.app.close()
        self.assertFalse(self.app.finished060)
        self.assertFalse(self.rig.frames)

    def test_real_exit_window_escape(self):
        def hit():
            win=next(w for w in self.gui.winfo_children() if isinstance(w,tk.Toplevel))
            win.focus_force()
            win.event_generate("<Escape>")
        self.gui.after(50,hit)
        self.gui.after(600,lambda: [w.destroy() for w in self.gui.winfo_children() if isinstance(w,tk.Toplevel)])
        self.app.close()
        self.assertFalse(any(isinstance(w,tk.Toplevel) for w in self.gui.winfo_children()))
        self.assertFalse(self.rig.frames)

    def test_real_exit_button_then_no(self):
        def visit(w):
            for child in w.winfo_children():
                if isinstance(child,ttk.Button) and child.cget("text")=="強制復位並關閉":
                    child.invoke()
                    return True
                if visit(child):
                    return True
        self.gui.after(50,lambda:visit(self.gui))
        with patch.object(welcome060,"ask_motion",return_value=False) as ask:
            self.app.close()
            ask.assert_called_once()
        self.assertFalse(self.rig.frames)
        self.assertFalse(self.app.finished060)

    def test_close_confirmed_orders_and_verifies_before_exit(self):
        with self.choose("reset"),patch.object(welcome060,"ask_motion",return_value=True) as ask:
            self.app.close()
            self.app.close()
            self.app.stop()
            self.wait()
            self.assertEqual(ask.call_count,1)
        self.assertTrue(self.app.finished060,self.errors)
        self.assertEqual(self.rig.writes,[waste.P8,waste.HOME])
        self.assertEqual(storage.load(self.path)[1]["handover060"]["exit"],"clean")

    def test_busy_torn_connection_leaves_review_and_no_retry(self):
        self.rig.write_reply=lambda frame:b""
        with self.choose("reset"),patch.object(welcome060,"ask_motion",return_value=True):
            self.app.close()
            self.wait()
            self.assertFalse(self.app.finished060)
            self.assertEqual(self.app.active,"gate")
            self.assertEqual(self.rig.writes,[waste.P8])
            self.assertTrue(self.errors)
            self.errors.clear()
            self.app.read060()
            self.wait()
            self.assertTrue(self.app.reading060["station_lock"])
            self.assertTrue(self.app.home_button060.instate(("disabled",)))
            with patch.object(messagebox,"askyesno",return_value=True):
                self.app.review_reset060()
            self.wait()
            self.assertFalse(self.app.reading060["station_lock"])
            self.assertEqual(self.rig.writes,[waste.P8])

    def test_zero_exit_rechecks_with_no_motion(self):
        self.ready()
        self.app.continue060()
        self.wait()
        self.confirm()
        previous=len(self.rig.frames)
        with self.choose("zero"):
            self.app.close()
            self.wait()
        self.assertTrue(self.app.finished060,self.errors)
        self.assertGreater(len(self.rig.frames),previous)
        self.assertFalse(self.rig.writes)

    def test_zero_exit_nonzero_cannot_silently_switch_to_home(self):
        self.ready()
        self.app.continue060()
        self.wait()
        self.confirm()
        self.pump.update({3:13,4:13})
        with self.choose("zero"),patch.object(messagebox,"askyesno") as ask:
            self.app.close()
            self.wait()
            ask.assert_not_called()
        self.assertTrue(self.errors)
        self.errors.clear()
        self.assertFalse(self.app.finished060)
        self.assertFalse(self.rig.writes)

    def test_startup_mismatch_continue_block_and_reset(self):
        self.app.read060()
        self.wait()
        self.assertTrue(self.app.continue_button060.instate(("disabled",)))
        with patch.object(welcome060,"ask_motion",return_value=False):
            self.app.home_button060.invoke()
            self.assertFalse(self.rig.writes)
        with patch.object(welcome060,"ask_motion",return_value=True):
            self.app.home_button060.invoke()
            self.wait()
        self.assertEqual(self.rig.writes,[waste.P8,waste.HOME])
        self.confirm()
        self.assertFalse(self.app.project["steps"])

    def test_legacy_confirm_physical_after_motion(self):
        self.project=self.app.project
        self.read=lambda:None
        waste.interrupt(self)
        self.app.runner=self.runner
        self.app.status=self.runner.snapshot()
        self.app.read060()
        self.wait()
        self.assertTrue(self.app.reading060["can_reset"],self.errors)
        seen=[]
        def ask(*args,**kw):
            seen.append(list(self.rig.writes))
            return True
        with patch.object(messagebox,"askyesno",side_effect=ask),patch.object(welcome060,"ask_motion",side_effect=ask):
            self.app.home_button060.invoke()
            self.wait()
        self.assertEqual(seen,[[],[waste.P8,waste.HOME]],self.errors)
        self.confirm()
        self.assertFalse(self.runner.snapshot().get("recoveryRequired"))

    def test_single_pump_test_never_uses_valve(self):
        self.pump.update({3:0,4:0})
        with patch.object(messagebox,"askyesno",return_value=True):
            self.app.single060()
            self.wait()
        self.assertEqual(self.app.active,"manual",self.errors)
        self.assertTrue(self.app.pump_only060)
        self.app.go("protocol")
        self.assertEqual(self.app.active,"manual")
        self.assertTrue(self.rig.frames)
        self.assertTrue(all(p=="COM4" for p,f in self.rig.frames))
        self.assertFalse(self.rig.writes)

    def test_abnormal_thread_start_retains_exit(self):
        with patch("desktop.application.Thread.start",side_effect=RuntimeError("Thread unavailable")),self.choose("reset"),patch.object(welcome060,"ask_motion",return_value=True):
            self.app.close()
        self.assertEqual(self.app.active,"gate")
        self.assertFalse(self.app.finished060)
        self.assertFalse(self.rig.frames)
        self.assertTrue(self.errors)
        self.errors.clear()

    def _modal(self,action):
        controls=[]
        outcome=[]
        def find(parent):
            for child in parent.winfo_children():
                if isinstance(child,(tk.Label,ttk.Button)):
                    controls.append(child)
                find(child)
        def hit():
            win=next(w for w in self.gui.winfo_children() if isinstance(w,tk.Toplevel))
            find(win)
            outcome.append([str(x.cget("text")) for x in controls])
            if action=="close":
                win.tk.call(win.protocol("WM_DELETE_WINDOW"))
            elif action=="escape":
                win.focus_force()
                win.event_generate("<Escape>")
            else:
                caption=self.app.T("否，取消","No, cancel") if action=="no" else self.app.T("是，執行強制復位","Yes, start Hard Return")
                next(b for b in controls if b.cget("text")==caption).invoke()
        def timeout():
            self.errors.append("Warning timeout")
            for win in self.gui.winfo_children():
                if isinstance(win,tk.Toplevel):
                    win.destroy()
        fallback=self.gui.after(1800,timeout)
        self.gui.after(45,hit)
        with self.choose("reset"):
            self.app.close()
        self.gui.after_cancel(fallback)
        self.assertTrue(outcome)
        self.assertTrue(any(self.app.T("無法中斷","cannot be interrupted") in s for s in outcome[0]))

    def test_real_second_dialog_both_languages_cancel_esc_title_close(self):
        for lang in ("zh","en"):
            self.app.set_lang(lang)
            for action in ("no","escape","close"):
                self._modal(action)
                self.assertFalse(self.rig.frames)
                self.assertFalse(self.app.finished060)

    def test_real_second_dialog_yes_first_click(self):
        self._modal("yes")
        self.wait()
        self.assertTrue(self.app.finished060)
        self.assertEqual(self.rig.writes,[waste.P8,waste.HOME])

    def test_changed_adapters_after_startup_blocks_close_home(self):
        self.cfg.pop("usbPairing")
        self.ready()
        self.rig.ports[0]["serial_number"]="unexpected"
        self._modal("yes")
        self.wait()
        self.assertTrue(self.errors)
        self.errors.clear()
        self.assertFalse(self.rig.writes)
        self.assertFalse(self.app.finished060)


class RestartUI(TestCase):
    wait=Flow.wait
    def test_recovery_approval_relaunch_after_naming_preserves_remainder(self):
        gc.collect()
        t=continuation.ResumeTests()
        self.addCleanup(t.doCleanups)
        t.setUp()
        self.addCleanup(t.tearDown)
        offer=t.interrupt()
        self.assertTrue(offer["eligible"])
        self.runner=t.runner
        self.errors=[]
        self.enterContext(patch.object(messagebox,"askyesno",return_value=True))
        self.enterContext(patch.object(messagebox,"showerror",side_effect=lambda *a,**kw:self.errors.append(a[-1])))
        self.enterContext(patch.object(session060,"Event",rig.NoDelayEvent))
        path=t.root/"Desktop"/"workspace.json"
        storage.save(path,t.project,dict(lang="en",wiring="isolated"))
        for j in range(2):
            self.gui=tk.Tk()
            self.gui.report_callback_exception=lambda k,e,tb:self.errors.append(repr(e))
            self.app=app=application.Application(self.gui,t.root,self.runner)
            self.gui.update()
            if j==0:
                app.read060()
            self.wait()
            self.assertTrue(app.resume_offer060["eligible"],self.errors)
            app.continue_button060.invoke()
            self.wait()
            self.assertEqual(app.active,"names",self.errors)
            self.assertTrue(app.resume060)
            self.assertEqual(app.resume_source060["next_step"],2)
            app.page.operator.set("Jim")
            app.page.submit.invoke()
            self.gui.update()
            self.assertEqual(app.active,"protocol",self.errors)
            self.assertEqual(app.project["steps"],t.project["steps"][1:])
            self.assertFalse(t.rig.writes)
            with patch.object(welcome060,"exit_choice",return_value="skip"):
                app.close()
            self.assertTrue(app.finished060)
            self.assertFalse(self.errors)
