"""Exercise the real GUI callbacks with memory UARTs and a fresh profile."""
from copy import deepcopy
import gc
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import time
import tkinter as tk
from tkinter import ttk, messagebox
import unittest
from unittest.mock import patch

import executor
import hardware
import manual034
import modbus
import pump036
from desktop import devices, monitor, model
from desktop.application import Application
from desktop.uitest import _widgets, _button
from test_pump036 import PumpRig


class OperatorTest(unittest.TestCase):
    def setUp(self):
        gc.collect()
        self.rig = PumpRig()
        self.enterContext(patch.object(hardware, "enumerate_ports", lambda: self.rig.ports))
        self.enterContext(patch.object(modbus, "_serial_factory", self.rig.open))
        self.ask = self.enterContext(patch.object(messagebox, "askyesno", return_value=True))
        self.enterContext(patch.object(messagebox, "_show", side_effect=AssertionError("Unexpected dialog")))
        self.folder = Path(self.enterContext(TemporaryDirectory())) / "MicrowellFlow"
        self.folder.mkdir()
        self.runner = executor.Runner(storage=self.folder)
        self.root = tk.Tk()
        self.root.geometry("1300x835+0+0")
        self.errors = []
        self.root.report_callback_exception = lambda exc, value, tb: self.errors.append(str(value))
        self.app = Application(self.root, self.folder, self.runner)
        from desktop.uitest import unlock_main
        unlock_main(self.app)
        self.app.error = lambda err:self.errors.append(str(err))
        self.app.project["hardware"]["pump"]["port"] = "COM4"
        self.app.project["hardware"]["valve"]["port"] = "COM5"
        self.app.go("manual")
        self.root.update()
        self.panel = self.app.page
        self.assertFalse(self.rig.frames)

    def tearDown(self):
        if self.app.test_cancel is not None:
            self.app.test_cancel.set()
        self.runner.shutdown()
        for task in self.root.tk.splitlist(self.root.tk.call("after", "info")):
            self.root.after_cancel(task)
        self.root.destroy()
        self.assertFalse(self.errors)
        self.assertTrue(all(w.closed for w in self.rig.wires))

    def wait(self, until=None):
        until = until or (lambda: not self.app.busy())
        timeout = time.monotonic() + 10
        while time.monotonic() < timeout:
            self.root.update()
            if until():
                break
            time.sleep(.008)
        self.assertTrue(until(), self.errors)
        self.assertFalse(self.errors)

    @property
    def commands(self):
        return [(port, int.from_bytes(f[2:4],"big"), int.from_bytes(f[4:6],"big")) for port, f in self.rig.writes]

    def test_manual_strokes_and_cancel(self):
        p = self.panel
        self.assertTrue(p.draw.instate(("disabled",)))
        p.verify.invoke()
        self.wait()
        self.assertEqual(p.check.position, 0)
        for raw in ("", "0", "251", "2.5", "-1", "NaN"):
            p.amount.set(raw)
            self.assertTrue(p.draw.instate(("disabled",)))
        p.amount.set("3")
        self.assertTrue(p.draw.instate(("!disabled",)))
        self.assertTrue(p.push.instate(("disabled",)))
        self.ask.return_value = False
        p.draw.invoke()
        self.assertFalse(self.rig.writes)
        self.ask.return_value = True
        p.draw.invoke()
        self.assertTrue(self.app.pump_active)
        self.assertTrue(p.verify.instate(("disabled",)))
        self.assertTrue(_button(self.app, "核對兩台設備","Verify devices").instate(("disabled",)))
        self.wait()
        self.assertEqual(p.check.position,3)
        p.push.invoke()
        self.wait()
        self.assertEqual(p.check.position,0)
        self.assertEqual(self.commands,[("COM4",7,1),("COM4",4,3),("COM4",7,1),("COM4",4,0)])
        self.assertEqual(len(self.app.test_log),3)
        self.assertFalse(self.app.pump_active)

    def test_english_pump_only_and_invalidated_check(self):
        self.app.project["hardware"]["valve"]["port"] = ""
        self.app.set_lang("en")
        self.root.update()
        p = self.app.page
        p.mode.current(1)
        p.mode.event_generate("<<ComboboxSelected>>")
        self.root.update()
        p.verify.invoke()
        self.wait()
        self.assertTrue(p.check.standalone)
        p.amount.set("2")
        p.rate.current(1)
        p.draw.invoke()
        self.wait()
        self.assertEqual(self.commands,[("COM4",7,2),("COM4",4,2)])
        self.assertEqual({port for port,f in self.rig.frames},{"COM4"})
        p.mode.current(0)
        p.mode.event_generate("<<ComboboxSelected>>")
        self.root.update()
        self.assertIsNone(p.check)
        self.assertTrue(p.push.instate(("disabled",)))

    def test_f12_during_motion_and_review(self):
        p=self.panel
        p.verify.invoke()
        self.wait()
        p.amount.set("2")
        def stall(port,reg,val,frame):
            if reg==4:
                self.rig.words["COM4"].update({3:1,8:1})
            return frame
        self.rig.after_write=stall
        p.draw.invoke()
        self.wait(lambda: ("COM4",4,2) in self.commands)
        self.root.focus_force()
        self.root.update()
        self.root.event_generate("<F12>")
        self.root.update()
        self.assertTrue(self.app.test_cancel.is_set())
        self.app.stop()
        self.wait()
        self.assertEqual(self.commands,[("COM4",7,1),("COM4",4,2),("COM4",8,0)])
        self.assertTrue(p.pump_pending.exists())
        self.assertTrue(p.draw.instate(("disabled",)))
        self.assertTrue(_button(self.app,"核對兩台設備","Verify devices").instate(("disabled",)))
        self.rig.words["COM4"].update({3:1,4:1,8:0})
        self.ask.return_value=False
        p.verify.invoke()
        self.assertTrue(p.pump_pending.exists())
        self.ask.return_value=True
        p.verify.invoke()
        self.wait()
        self.assertFalse(p.pump_pending.exists())
        self.assertEqual(len(self.commands),3)

    def test_manual_pending_blocks_target_and_changed_stop_adapter(self):
        cfg=self.app.project["hardware"]
        previous=manual034.run(cfg,"isolated",self.folder,threading.Event(),"en").check
        import json
        marker=self.folder/pump036.PENDING
        marker.write_text(json.dumps({"binding":previous.binding}))
        result=manual034.run(cfg,"isolated",self.folder,threading.Event(),"en",target=7,previous=previous,
                             confirmed=True,allow_one=True)
        self.assertFalse(result.sent)
        self.assertTrue(marker.exists())
        self.assertEqual(devices.stop_binding(self.app,cfg),previous.binding)
        self.rig.ports[0]["serial_number"]="replacement"
        with self.assertRaises(hardware.HardwareError):
            hardware.stop_pump(**cfg["pump"],usb_pairing=devices.stop_binding(self.app,cfg))
        self.assertFalse(self.commands)

    def test_x1_preflight_cancelled_no_review(self):
        with patch.object(monitor, "review") as dialog:
            self.app.start(self.app.project)
            self.app.stop()
            self.wait()
        dialog.assert_not_called()
        self.assertFalse(self.rig.writes)

    def test_no_profile_flag_in_json_can_authorize(self):
        self.app.project["hardware"]["allow_x1"]=True
        with patch.object(monitor,"review",return_value=None) as dialog:
            self.app.start(self.app.project)
            self.wait()
        self.assertTrue(dialog.call_args.kwargs["x1_check"].compatibility)
        self.assertFalse(self.rig.writes)
        self.assertNotIn("usbPairing", self.app.project["hardware"])

    def test_actual_x1_review_and_linked_cycle(self):
        self.app.project["steps"] = [self.app.project["steps"][1]]
        self.app.project["steps"][0].update(volumeUl=2)
        before=deepcopy(self.app.project)
        state={}
        def inspect(retries=300):
            modal=next((w for w in self.root.winfo_children() if isinstance(w,tk.Toplevel)),None)
            if modal is None or not modal.winfo_viewable():
                if retries: self.root.after(20,inspect,retries-1)
                elif modal: modal.destroy()
                return
            widgets=list(_widgets(modal))
            boxes=[w for w in widgets if isinstance(w,ttk.Checkbutton)]
            start=next((w for w in widgets if isinstance(w,ttk.Button) and w.cget("text")=="啟動實機"),None)
            review=next((w for w in widgets if isinstance(w,ttk.Button) and w.cget("text")=="一鍵核對"),None)
            if any(w.winfo_ismapped() for w in boxes) or start is None or review is None:
                modal.destroy()
                return
            state["blocked"]=start.instate(("disabled",)) and not self.rig.writes
            review.invoke()
            state["ready"]=start.instate(("!disabled",))
            if state["ready"]:start.invoke()
            else:modal.destroy()
        self.root.after(20,inspect)
        self.app.start(self.app.project)
        self.wait()
        self.assertEqual(state,{"blocked":True,"ready":True})
        self.assertEqual(self.app.status["state"],"completed",self.app.status.get("error"))
        self.assertEqual(self.app.project, before)
        self.assertEqual(monitor._comparison_view(self.app,self.app.status),before)
        self.assertTrue(_button(self.app,"實機核對","Review hardware").instate(("!disabled",)))
        self.app.project["hardware"]["usableCapacityUl"] = 100
        self.assertNotEqual(monitor._comparison_view(self.app,self.app.status),self.app.project)
        self.assertEqual(self.commands,[("COM5",2,7),("COM4",7,2),("COM4",4,2),
                                        ("COM5",2,8),("COM4",7,2),("COM4",4,0)])
        self.assertEqual(self.app.status["projectSnapshot"]["hardware"]["usbPairing"]["valve"]["port"],"COM5")

    def test_interrupted_binding_is_not_written_to_draft(self):
        cfg = self.app.project["hardware"]
        original = dict(executor.connection_details(cfg),usbPairing=manual034._bindings(cfg))
        self.app.status.update(recoveryRequired=True, interruptedConnection=original)
        self.assertEqual(devices.recovery_hardware(self.app)["usbPairing"], original["usbPairing"])
        self.assertNotIn("usbPairing", cfg)
        cfg["pump"]["port"]="COM7"
        self.assertNotIn("usbPairing",devices.recovery_hardware(self.app))
        with self.assertRaises(ValueError):
            devices.stop_binding(self.app,cfg)

    def test_interrupted_cycle_then_explicit_drain_and_read_only_unlock(self):
        self.app.project["steps"] = [self.app.project["steps"][1]]
        self.app.project["steps"][0].update(volumeUl=2)
        def lost_echo(frame):
            return b"" if frame[4:6]==b"\0\x08" else frame
        self.rig.write_reply = lost_echo
        with patch.object(monitor,"review",return_value=dict(routing=True, primed=True,pulsed=True,confirmX1=True)):
            self.app.start(self.app.project)
            self.wait()
        self.assertTrue(self.app.status["recoveryRequired"])
        self.assertTrue(self.runner.record.marker.exists())
        self.assertEqual(self.rig.words["COM4"][3],2)
        self.assertEqual(self.commands[-1],("COM4",8,0))
        self.assertEqual(self.commands.count(("COM5",2,8)),1)
        before=len(self.commands)
        self.app.go("manual")
        self.root.update()
        p=self.app.page
        self.assertTrue(p.recovery)
        self.assertTrue(p.mode.instate(("disabled",)))
        p.verify.invoke()
        self.wait()
        self.assertIsNotNone(p.check, self.app.test_log[-1])
        self.assertTrue(p.draw.instate(("disabled",)))
        self.assertTrue(p.volume.instate(("disabled",)))
        self.assertEqual(p.amount.get(),"2")
        self.assertTrue(p.push.instate(("!disabled",)))
        p.push.invoke()
        self.assertEqual(self.app.active,"recovery")
        review=self.app.page
        self.wait(lambda: not self.app.busy() and review.state in ("ready", "failed"))
        self.assertEqual(review.state,"ready",review.outcome)
        self.assertEqual(review.reading.port,8)
        self.assertEqual(review.history["valvePort"],7)
        self.assertEqual(review.history["interruptedPort"],8)
        self.assertEqual(self.commands[before:],[])
        self.assertIn("empty",review.selectors)
        review.selectors["empty"].invoke()
        self.root.update()
        self.assertEqual(review.action,"empty")
        self.assertEqual(self.commands[before:],[])
        self.assertTrue(review.submit_button.instate(("disabled",)))
        checks=[w for w in _widgets(review.body) if isinstance(w,tk.Checkbutton)]
        self.assertEqual(len(checks),1)
        for term in ("監看","停穩","X1","P8","隔離","廢液","未浸液","已充液","無壓","零點"):
            self.assertIn(term, checks[0].cget("text"))
        for check in checks:
            self.assertTrue(review.submit_button.instate(("disabled",)))
            check.invoke()
        self.assertTrue(review.submit_button.instate(("!disabled",)))
        review.submit_button.invoke()
        self.wait()
        self.assertEqual(self.commands[before:],[("COM4",7,1),("COM4",4,0)])
        self.assertTrue(self.runner.record.marker.exists())
        self.app.go("setup")
        self.root.update()
        # The old global confirmation was replaced by a stop, zero and
        # identity review on the dedicated page. Check the actual widgets.
        _button(self.app, "匯出中斷紀錄", "Export interruption")
        _button(self.app, "檢查與復原", "Check & recover").invoke()
        self.assertEqual(self.app.active, "recovery")
        page=self.app.page
        # Reentering an unresolved service visit stays passive until Recheck.
        self.assertEqual(page.state,"idle")
        page.retry.invoke()
        self.wait(lambda: not self.app.busy() and page.state in ("ready", "failed"))
        self.assertEqual(page.state,"ready",page.outcome)
        self.assertEqual(page.choices,("resolve",))
        self.assertEqual(page.action,"resolve")
        self.assertFalse(page.reading.can_drain)
        self.assertIsNone(page.reset_button)
        self.assertEqual(page.reading.position,0)
        self.assertEqual(page.reading.target,0)
        self.assertTrue(page.reading.x1)
        checks=[w for w in _widgets(page.body) if isinstance(w,tk.Checkbutton)]
        self.assertEqual(len(checks),1)
        for word in ("停穩","零點","X1"):
            self.assertTrue(any(word in w.cget("text") for w in checks),word)
        for check in checks:
            self.assertTrue(page.submit_button.instate(("disabled",)))
            self.assertTrue(self.runner.record.marker.exists())
            check.invoke()
        self.assertTrue(page.submit_button.instate(("!disabled",)))
        self.assertEqual(self.commands[before:],[("COM4",7,1),("COM4",4,0)])
        page.submit_button.invoke()
        self.wait()
        self.assertEqual(page.state,"ready",page.outcome)
        self.assertFalse(page.service_lock)
        self.assertFalse(self.runner.record.marker.exists())
        self.assertFalse(self.runner.snapshot()["recoveryRequired"])
        self.assertEqual(self.commands[before:],[("COM4",7,1),("COM4",4,0)])

    def test_p0_no_motion_no_start_dialog(self):
        self.rig.words["COM5"].update({1:0,2:0})
        blocked=[]
        self.app.error=blocked.append
        with patch.object(monitor,"review") as dialog:
            self.app.start(self.app.project)
            self.wait()
        dialog.assert_not_called()
        self.assertIn("P0",str(blocked))
        self.assertFalse(self.rig.writes)

if __name__=="__main__":
    unittest.main()
