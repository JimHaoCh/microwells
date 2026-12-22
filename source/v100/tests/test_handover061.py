"""End-to-end native Tk handover. All ports are in-memory transports."""
import gc
import tkinter as tk
from tkinter import ttk
import unittest
from unittest.mock import patch
import executor
import test_waste052 as recovery
import test_session060 as sessions
from desktop import application, welcome060, recovery051


def controls(widget):
    for child in widget.winfo_children():
        yield child
        yield from controls(child)


class UnconfirmedHome(unittest.TestCase):
    def setUp(self):
        gc.collect()
        t=self.fixture=recovery.WasteRoute()
        self.addCleanup(t.doCleanups)
        t.setUp()
        self.addCleanup(t.tearDown)
        t.pump.update({3:119,4:120,7:2})
        before=t.incident(port=2,requestedTargetUl=120,requestedRateUlMin=120)
        # Echo the home once, then give the first valve check no reply.
        reply=t.rig.reply
        def silent(port,frame):
            answer=reply(port,frame)
            if t.rig.writes and port=="COM5":
                return b""
            return answer
        with patch.object(t.rig,"reply",silent), self.assertRaises(ValueError):
            t.act("home",before)
        self.assertEqual(t.rig.writes,[recovery.HOME])
        self.assertTrue(t.runner.archive(t.run_id)["recoveryEvents"][-1]["acknowledged"])
        self.assertEqual(recovery051.pending_home_port(t.root),2)
        t.rig.frames.clear()
        self.runner=executor.Runner(storage=t.root,app_version="0.6.1")
        self.gui=tk.Tk()
        self.errors=[]
        self.gui.report_callback_exception=lambda k,e,tb:self.errors.append(repr(e))
        self.app=application.Application(self.gui,t.root,self.runner)
        self.app.project["hardware"]=t.cfg
        self.gui.update()
        self.assertEqual(self.app.active,"gate")

    def tearDown(self):
        self.runner.shutdown()
        for token in self.gui.tk.splitlist(self.gui.tk.call("after","info")):
            self.gui.after_cancel(token)
        self.gui.destroy()
        self.assertEqual(self.errors,[])
        self.assertFalse(self.fixture.rig.writes)

    def test_previous_p2_home_keeps_gate_and_exit_read_only(self):
        a=self.app
        self.assertTrue(a.home_button060.instate(("disabled",)))
        self.assertTrue(a.continue_button060.instate(("disabled",)))
        self.assertTrue(any("P2" in str(w["text"]) for w in controls(a.inner) if isinstance(w,tk.Label)))
        offered=[]
        def dismiss():
            win=next(w for w in self.gui.winfo_children() if isinstance(w,tk.Toplevel))
            offered.extend(str(w["text"]) for w in controls(win) if isinstance(w,ttk.Button))
            win.tk.call(win.protocol("WM_DELETE_WINDOW"))
        self.gui.after(100,dismiss)
        with patch.object(welcome060,"ask_motion") as motion:
            a.close()
            motion.assert_not_called()
        self.assertEqual(offered,["忽略復位並強制關閉","取消"])
        self.assertFalse(a.finished060)
        action=next(w for w in controls(a.inner) if isinstance(w,ttk.Button)
                    and "核對上次復位結果" in str(w["text"]))
        action.invoke()
        self.gui.update()
        self.assertEqual(a.active,"recovery")
        self.assertFalse(self.fixture.rig.frames)
        self.assertIn("唯讀",a.page.retry["text"])
        a.page.retry.invoke()
        sessions.Flow.wait(self)
        self.assertTrue(self.fixture.rig.frames)
        self.assertEqual(a.page.choices,("resolve",))
        self.assertTrue(self.runner.snapshot()["recoveryRequired"])
        self.assertFalse(self.fixture.rig.writes)
