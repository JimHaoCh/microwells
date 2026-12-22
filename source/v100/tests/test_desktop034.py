"""End-to-end test of the manual controls with a private workspace and simulated I/O."""
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
import gc
import time
import tkinter as tk
from tkinter import ttk, messagebox, filedialog
import unittest
from unittest.mock import patch

import executor
import hardware
import modbus
from desktop.application import Application
from desktop.uitest import _button, _widgets
from desktop.errors import message
from test_manual034 import Rig
from test_probe034 import Wire, VALVE


class DesktopTest(unittest.TestCase):
    def setUp(self):
        # Dispose of cycles from earlier Tk cases on the main thread, before
        # another worker can become the first thread to run garbage collection.
        gc.collect()
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.rig = Rig()
        self.stack.enter_context(patch.object(hardware, "enumerate_ports", lambda: self.rig.ports))
        self.stack.enter_context(patch.object(modbus, "_serial_factory", self.rig.open))
        self.stack.enter_context(patch.object(messagebox, "_show", side_effect=AssertionError("Unexpected dialog")))
        self.confirm = self.stack.enter_context(patch.object(messagebox, "askyesno", return_value=True))
        self.folder = Path(self.stack.enter_context(TemporaryDirectory()))
        self.root = tk.Tk()
        self.root.geometry("1300x820+0+0")
        self.root.withdraw()
        self.root.report_callback_exception = lambda *args: self.fail(str(args[1]))
        self.addCleanup(self.root.destroy)
        self.addCleanup(self.cancel_timers)
        self.runner = executor.Runner(storage=self.folder / "test")
        self.app = Application(self.root, self.folder / "test", self.runner)
        from desktop.uitest import unlock_main
        unlock_main(self.app)
        self.cfg = self.app.project["hardware"]
        self.cfg["pump"]["port"] = "COM4"
        self.cfg["valve"]["port"] = "COM5"
        self.app.go("manual")
        self.root.deiconify()
        self.root.update()

    def cancel_timers(self):
        for task in self.root.tk.splitlist(self.root.tk.call("after", "info")):
            self.root.after_cancel(task)

    def click(self, zh, en):
        _button(self.app, zh, en).invoke()
        self.root.update()
        end = time.monotonic() + 5
        while self.app.pending and time.monotonic() < end:
            time.sleep(0.01)
            self.root.update()
        self.assertFalse(self.app.pending)
        self.assertIsNone(self.app.test_cancel)

    def test_manual_gate_and_export(self):
        self.assertFalse(self.rig.frames)
        select = _button(self.app, "切換一次", "Select once")
        self.assertTrue(select.instate(("disabled",)))
        self.click("核對兩台設備", "Verify devices")
        self.assertFalse(self.rig.writes)
        target = next(w for w in _widgets(self.app.inner) if isinstance(w, ttk.Combobox))
        self.assertEqual(len(target.cget("values")), 8)
        target.current(7)
        target.event_generate("<<ComboboxSelected>>")
        self.root.update()
        self.assertFalse(self.rig.writes)
        self.assertTrue(select.instate(("!disabled",)))
        self.app.resume_source060 = {"next_step": 3}
        self.confirm.return_value = False
        self.click("切換一次", "Select once")
        self.assertFalse(self.rig.writes)
        self.assertIn("X1", str(self.confirm.call_args))
        self.assertEqual(self.confirm.call_args.kwargs["default"], "no")
        self.assertEqual(self.app.resume_source060, {"next_step": 3})
        self.confirm.return_value = True
        self.click("切換一次", "Select once")
        self.assertIsNone(self.app.resume_source060)
        self.assertEqual(self.rig.writes, [("COM5", modbus.write_request(128, 2, 8))])
        self.assertTrue(select.instate(("disabled",)))
        self.assertTrue(self.app.test_log[-1].count("P8") >= 1)
        self.assertEqual(self.runner.snapshot()["state"], "idle")
        dest = self.folder / "export.txt"
        with patch.object(filedialog, "asksaveasfilename", return_value=str(dest)):
            self.click("匯出全部 (2)", "Export all (2)")
        self.assertIn("COM5 TX  80 06 00 02 00 08", dest.read_text(encoding="utf-8-sig"))
        self.assertIn("COM4 TX", dest.read_text(encoding="utf-8-sig"))
        self.app.set_lang("en")
        self.root.update()
        self.assertTrue(_button(self.app, "切換一次", "Select once").instate(("disabled",)))
        self.click("核對兩台設備", "Verify devices")
        self.assertIn("P8", self.app.test_log[-1])

    def test_compare_and_cancel(self):
        replay = Wire(VALVE)
        self.app.set_lang("en")
        self.root.update()
        self.assertFalse(any(isinstance(w,ttk.Button) and w.cget("text")=="Read valve"
                             for w in _widgets(self.app.inner)))
        _button(self.app, "進階診斷", "Diagnostics").invoke()
        self.root.update()
        mode = next(w for w in _widgets(self.app.inner) if isinstance(w, ttk.Combobox)
                    and "Addressed" in w.cget("values"))
        mode.current(1)
        with patch.object(modbus, "_serial_factory", replay.open):
            self.click("讀取閥", "Read valve")
            self.assertEqual(len(replay.writes), 16)
            self.assertIn("16/16", self.app.test_log[-1])
            self.assertIn("P0", self.app.test_log[-1])
            _button(self.app, "讀取閥", "Read valve").invoke()
            self.assertTrue(self.app.pending)
            self.app.stop()
            self.root.update()
            end = time.monotonic() + 3
            while self.app.pending and time.monotonic() < end:
                time.sleep(0.01)
                self.root.update()
            self.assertIn("cancelled", self.app.test_log[-1])
        self.assertEqual(len(replay.writes), 16)

    def test_auto_still_rejects_type_one(self):
        driver = executor.SerialDriver(self.cfg)
        with self.assertRaises(executor.ExecutionError) as err:
            driver.identify()
        self.assertIn("類型 1", message("zh", err.exception))
        with self.assertRaises(executor.ExecutionError):
            driver.select(8)
        with self.assertRaises(hardware.HardwareError):
            hardware.pair_adapters(self.cfg["pump"], self.cfg["valve"], ["COM4", "COM5"])
        self.assertFalse(self.rig.writes)
        self.rig.words["COM5"][29] = 8
        driver.identify()
        self.assertFalse(self.rig.writes)
