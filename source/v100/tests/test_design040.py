"""Exercise the editor and live display in isolation. Never create a controller."""
from copy import deepcopy
import gc
import tkinter as tk
from tkinter import ttk
from types import SimpleNamespace
import unittest

from desktop import editor, model, monitor, widgets


def descendants(widget):
    for child in widget.winfo_children():
        yield child
        yield from descendants(child)


def find_button(widget, title):
    return next(w for w in descendants(widget) if isinstance(w, ttk.Button) and w.cget("text") == title)


class Interface040(unittest.TestCase):
    def setUp(self):
        gc.collect()
        root = self.root = tk.Tk()
        root.geometry("1090x665+0+0")
        widgets.theme(root)
        self.errors = []
        root.report_callback_exception = lambda exc, value, trace: self.errors.append(str(value))
        self.parent = tk.Frame(root, bg=widgets.BG)
        self.parent.pack(fill="both", expand=True)
        self.app = SimpleNamespace(root=root, project=model.default_project(), status={}, bench=None, preview=False,
                                   lang="zh", data={}, wiring="isolated", sim_speed=1, sim=None,
                                   T=lambda zh, en: zh, busy=lambda: False,
                                   commit=lambda p: setattr(self.app, "project", p),
                                   go=lambda name: setattr(self.app, "dest", name),
                                   on_tick=lambda fn: setattr(self.app, "refresh", fn),
                                   stop=lambda: None)

    def tearDown(self):
        for token in self.root.tk.splitlist(self.root.tk.call("after","info")):
            self.root.after_cancel(token)
        self.root.destroy()
        self.assertEqual(self.errors, [])

    def test_select_wash_updates_inspector(self):
        ui = editor.build(self.app, self.parent)
        self.root.update()
        ui.focus(1)
        self.root.update()
        self.assertEqual(ui.index, 1)
        self.assertIn("清洗", ui.kind.cget("text"))
        names = [str(w.cget("text")) for w in descendants(ui.fields) if isinstance(w, tk.Label)]
        self.assertTrue(any(t.startswith("P7") for t in names))
        self.assertTrue(any(t.startswith("P8") for t in names))
        self.assertTrue(find_button(self.parent, "實機前核對").winfo_ismapped())

    def test_advanced_toggle_keeps_basic_fields(self):
        original = deepcopy(self.app.project)
        ui = editor.build(self.app, self.parent)
        self.root.update()
        ui.edit()
        self.root.update()
        modal = next(w for w in self.root.winfo_children() if isinstance(w, tk.Toplevel))
        find_button(modal, "進階參數  ＋").invoke()
        self.root.update()
        find_button(modal, "返回基本參數").invoke()
        self.root.update()
        find_button(modal, "套用").invoke()
        self.assertEqual(original, self.app.project)

    def test_no_selection_empty_protocol(self):
        self.app.project["steps"] = []
        ui = editor.build(self.app, self.parent)
        self.root.update()
        self.assertTrue(ui.edit_btn.instate(("disabled",)))
        self.assertTrue(find_button(self.parent, "實機前核對").instate(("disabled",)))
        self.assertFalse(any(w.cget("text") in ("模擬流程", "聯動演練") for w in descendants(self.parent)
                             if isinstance(w, ttk.Button)))

    def test_progress_does_not_claim_completion_while_waiting(self):
        p = self.app.project
        p["steps"].append(editor.example(p, "checkpoint", self.app.T))
        s = dict(state="running", checkpoint={"stepId":p["steps"][-1]["id"]},
                 lastCompletedStepId=p["steps"][-2]["id"], elapsedSeconds=5000)
        self.assertTrue(s.get("checkpoint"))
        self.assertLess(monitor._progress(s,p["steps"])[0], 1)
        s.update(state="completed", checkpoint=None)
        self.assertEqual(monitor._progress(s,p["steps"]), (1,0))

    def test_hardware_elapsed_cannot_establish_delivery(self):
        steps = self.app.project["steps"]
        s = dict(state="running", totalSeconds=100, elapsedSeconds=101, lastCompletedStepId=steps[0]["id"])
        self.assertEqual(monitor._progress(s, steps), (1/len(steps), None))

    def test_stop_removes_motion_and_estimate(self):
        app = self.app
        state = dict(mode="hardware", state="running", phase="preparation", motion="aspirate",
                     valvePort=3, motionPort=3, pumpAgeSeconds=.1, valveAgeSeconds=.1,
                     pumpPositionUl=55, stepId=app.project["steps"][2]["id"],
                     lastCompletedStepId=app.project["steps"][1]["id"])
        app.live = lambda: state
        view = monitor.build(app,self.parent)
        self.root.update()
        self.assertEqual(view.direction,1)
        self.assertGreater(float(view.progress["value"]),0)
        state.update(state="stopped", motion=None)
        app.refresh()
        self.assertEqual(view.direction,0)
        self.assertIsNone(view.timer)
        self.assertNotEqual(view.metrics[1][0].cget("text"),"預估剩餘")

    def test_recovery_link_and_localized_hardware(self):
        app = self.app
        app.T = lambda zh,en: en
        app.lang = "en"
        app.live = lambda: dict(state="fault",recoveryRequired=True)
        monitor.build(app,self.parent)
        self.root.update()
        find_button(self.parent,"Check & recover").invoke()
        self.assertEqual(app.dest,"recovery")
        labels=[w.cget("text") for w in descendants(self.parent) if isinstance(w, tk.Label)]
        self.assertTrue(any("Hardware" in text for text in labels))
        self.assertFalse(any("Rehearsal" in text for text in labels))

    def test_review_preserves_notes_and_reports_both_endpoints(self):
        p = self.app.project
        p["experiment"]["notes"] = "USB prep 2"
        p["hardware"]["pump"]["port"] = "COM4"
        p["hardware"]["valve"]["port"] = "COM5"
        text = monitor._review_text(self.app.T,"isolated",p,model.plan(p))
        self.assertIn("USB prep 2", text)
        self.assertIn("COM4", text)
        self.assertIn("COM5", text)
        self.assertIn("P2 → P1", text)
