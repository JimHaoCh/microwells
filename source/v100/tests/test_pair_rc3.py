"""Temporary linked check with an in-memory Type 1 pair and a GUI with mocked I/O."""
from copy import deepcopy
import gc
from pathlib import Path
from tempfile import TemporaryDirectory
import tkinter as tk
from tkinter import ttk
import unittest
from unittest.mock import patch

import executor
import hardware
import manual034
import modbus
from desktop import model, monitor, rc_pair
from desktop.application import Application
from desktop.uitest import _widgets
import test_auto036 as fixtures


def en(zh, english):
    return english


class PairTest(unittest.TestCase):
    def setUp(self):
        t = self.rig = fixtures.LinkedFlow()
        self.addCleanup(t.doCleanups)
        t.setUp()
        self.addCleanup(t.tearDown)
        self.draft = deepcopy(t.project)
        t.project = rc_pair.candidate(t.project, "isolated", en)

    def test_draft_preserved_one_cycle_from_p8_and_back(self):
        t = self.rig
        test = rc_pair.candidate(self.draft, "isolated", en)
        self.assertNotEqual(test["experiment"]["id"], t.project["experiment"]["id"])
        self.assertNotEqual(test["experiment"]["id"], self.draft["experiment"]["id"])
        self.assertEqual(self.draft["steps"][0]["type"], "infuse")
        self.assertEqual(test["hardware"], self.draft["hardware"])
        self.assertIsNot(test["hardware"], self.draft["hardware"])
        plan = model.plan(test)
        self.assertEqual(plan["totalSeconds"], 20)
        self.assertEqual(plan["totalWasteUl"], 10)
        self.assertEqual(plan["totalDoseUl"], 0)
        self.assertEqual([(a["type"], a["portId"]) for a in plan["actions"]],
                         [("select", 7), ("aspirate", 7), ("select", 8), ("dispense", 8)])
        status = t.execute()
        self.assertEqual(t.commands, [("COM5", 2, 7), ("COM4", 7, 1), ("COM4", 4, 10),
                                      ("COM5", 2, 8), ("COM4", 7, 1), ("COM4", 4, 0)])
        self.assertEqual((t.pump[3], t.pump[4], t.valve[1], t.valve[2]), (0, 0, 8, 8))
        self.assertFalse(status["recoveryRequired"])

    def test_rejects_wrong_roles_bus_and_capacity(self):
        for port in (7, 8):
            with patch.dict(self.draft["ports"][port-1], role="reagent"), self.assertRaises(ValueError):
                rc_pair.candidate(self.draft, "isolated", en)
        with self.assertRaises(ValueError):
            rc_pair.candidate(self.draft, "shared", en)
        with patch.dict(self.draft["hardware"], usableCapacityUl=9), self.assertRaises(ValueError):
            rc_pair.candidate(self.draft, "isolated", en)
        self.assertFalse(self.rig.rig.frames)

    def test_preserve_stock_and_waste_limits(self):
        self.draft["inventory"] = {str(p["id"]): dict(name=p["name"], role=p["role"], availableUl=9,
                                                      reserveUl=None) for p in self.draft["ports"][6:]}
        test = rc_pair.candidate(self.draft, "isolated", en)
        self.assertEqual(monitor._shortages(test, model.plan(test)), ["P7", "P8"])
        with self.assertRaises(ValueError):
            executor.validate_project(test, self.rig.acks)

    def test_no_motion_without_type_one_confirmation(self):
        self.rig.execute(authorize=False, state="fault")
        self.assertFalse(self.rig.commands)

    def test_rejects_unfinished_target_before_first_selection(self):
        self.rig.pump.update({3:34, 4:100, 8:0})
        self.rig.execute(state="fault")
        self.assertFalse(self.rig.commands)

    def test_fault_at_p0(self):
        self.rig.valve.update({1:0, 2:0})
        self.rig.execute(state="fault")
        self.assertFalse(self.rig.commands)

    def test_no_pump_command_if_port_unconfirmed(self):
        t = self.rig
        def lost(port, reg, frame, response):
            if port == "COM5" and frame[1] == 6:
                t.t += 1
                return b""
            return response
        t.rig.filter = lost
        t.execute(state="fault")
        self.assertEqual(t.commands, [("COM5", 2, 7)])


class PairPreview(unittest.TestCase):
    def setUp(self):
        gc.collect()
        folder = Path(self.enterContext(TemporaryDirectory())) / "MicrowellFlow"
        folder.mkdir()
        self.scan = self.enterContext(patch.object(hardware, "enumerate_ports", side_effect=AssertionError))
        self.io = self.enterContext(patch.object(modbus, "_serial_factory", side_effect=AssertionError))
        self.root = tk.Tk()
        self.errors = []
        self.root.report_callback_exception = lambda cls, err, trace: self.errors.append(str(err))
        a = self.app = Application(self.root, folder, executor.Runner(storage=folder))
        from desktop.uitest import unlock_main
        unlock_main(self.app)
        a.project["hardware"]["pump"]["port"] = "COM4"
        a.project["hardware"]["valve"]["port"] = "COM5"
        a.wiring = "isolated"
        a.go("home")
        self.root.update()
        self.start = self.enterContext(patch.object(a, "start"))

    def tearDown(self):
        self.app.runner.shutdown()
        for job in self.root.tk.splitlist(self.root.tk.call("after", "info")):
            self.root.after_cancel(job)
        self.root.destroy()
        self.assertFalse(self.errors)
        self.scan.assert_not_called()
        self.io.assert_not_called()

    def test_checkboxes_gate_standard_review_without_editing(self):
        a = self.app
        draft = deepcopy(a.project)
        for lang in ("zh", "en"):
            a.set_lang(lang)
            a.go("home")
            self.root.update()
            def exercise(dialog):
                try:
                    dialog.update()
                    checks = [w for w in _widgets(dialog) if isinstance(w, tk.Checkbutton)]
                    review = next(w for w in _widgets(dialog) if isinstance(w, ttk.Button)
                                  and w["text"] == a.T("前往實機核對", "Review hardware"))
                    self.assertEqual(len(checks), 3)
                    self.assertTrue(a.reviewing)
                    for checkbox in checks:
                        self.assertIn("disabled", review.state())
                        checkbox.invoke()
                    self.assertNotIn("disabled", review.state())
                    review.invoke()
                finally:
                    if dialog.winfo_exists():
                        dialog.destroy()
            with patch.object(tk.Toplevel, "wait_window", exercise):
                next(w for w in _widgets(a.inner) if isinstance(w, ttk.Button)
                     and w["text"] == a.T("連動測試", "Pair test")).invoke()
            self.start.assert_called_once()
            self.assertEqual(self.start.call_args.args[0]["steps"][0]["type"], "wash")
            self.start.reset_mock()
            self.assertFalse(a.reviewing)
            self.assertEqual(a.project, draft)

    def test_cancellation_and_changed_lock(self):
        a = self.app
        with patch.object(rc_pair, "_preview", return_value=False):
            rc_pair.launch(a)
        def change(*args):
            (a.path.parent.parent / manual034.PUMP_PENDING).write_text("pending")
            return True
        with patch.object(rc_pair, "_preview", side_effect=change), patch.object(a, "error") as error:
            rc_pair.launch(a)
            error.assert_called_once()
        with patch.object(a, "go") as go:
            rc_pair.launch(a)
            go.assert_called_once_with("recovery")
        self.start.assert_not_called()
