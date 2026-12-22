"""v0.4 manual panel tests. All exchanges use an in-memory RTU wire."""
from threading import Event
from unittest import TestCase
from unittest.mock import patch

from desktop.manual4guard import inspect
import test_ui036


class ManualPanel(TestCase):
    # Use the same isolated GUI fixture and mock wires, without rediscovering
    # the 0.3.6 tests by subclassing them.
    setUp = test_ui036.OperatorTest.setUp
    tearDown = test_ui036.OperatorTest.tearDown
    wait = test_ui036.OperatorTest.wait
    commands = test_ui036.OperatorTest.commands

    def interrupt(self, *, standalone=False, aligned=False):
        p = self.panel
        if standalone:
            p.mode.current(1)
            p.mode.event_generate("<<ComboboxSelected>>")
            self.root.update()
        p.verify.invoke()
        self.wait()
        p.amount.set("100")
        def freeze(port, register, value, frame):
            if register == 4:
                self.rig.words[port].update({3: 36, 8: 1})
            if register == 8 and aligned:
                self.rig.words[port][4] = 36
            return frame
        self.rig.after_write = freeze
        p.draw.invoke()
        self.wait(lambda: ("COM4",4,100) in self.commands)
        self.app.stop()
        self.wait()
        self.assertEqual(self.commands,[("COM4",7,1),("COM4",4,100),("COM4",8,0)])
        self.assertTrue(p.pump_pending.exists())
        self.assertTrue(p.draw.instate(("disabled",)) and p.push.instate(("disabled",)))
        self.assertTrue(p.switch.instate(("disabled",)))
        self.assertIsNotNone(p.followup)
        self.assertTrue(p.followup.stopped, p.followup.detail)
        self.assertEqual(p.followup.position,36)

    def test_stale_target_in_place(self):
        self.interrupt()
        p = self.panel
        self.assertEqual(self.app.active, "manual")
        self.assertTrue(p.followup.mismatch)
        self.assertIn("36 µL", p.summary["text"])
        self.assertIn("100 µL", p.summary["text"])
        self.assertTrue(p.recheck.winfo_ismapped() and p.recover_btn.winfo_ismapped())
        after = len(self.rig.frames)
        p.recheck.invoke()
        self.wait()
        new_frames = self.rig.frames[after:]
        self.assertTrue(new_frames and all(f[1]==3 for port,f in new_frames))
        self.assertTrue(p.pump_pending.exists())
        self.assertEqual(p.dial.current, 8)
        self.assertIsNone(p.check)
        self.assertEqual(len(self.commands),3)

    def test_aligned_requires_explicit_review(self):
        self.interrupt(aligned=True)
        p = self.panel
        self.assertFalse(p.followup.mismatch)
        self.assertIsNone(p.check)
        self.ask.return_value = False
        p.verify.invoke()
        self.assertTrue(p.pump_pending.exists())
        self.ask.return_value = True
        p.verify.invoke()
        self.wait()
        self.assertFalse(p.pump_pending.exists())
        self.assertEqual(p.check.position,36)
        self.assertEqual(len(self.commands),3)
        self.assertTrue(p.switch.instate(("disabled",)))

    def test_pump_only_followup_does_not_probe_valve(self):
        self.interrupt(standalone=True)
        self.assertEqual({port for port,frame in self.rig.frames},{"COM4"})
        self.assertIsNone(self.panel.followup.port)
        self.assertTrue(self.panel.followup.mismatch)

    def test_alarm_motion_changed_adapter_and_route_fail_closed(self):
        self.interrupt()
        p = self.panel
        def read():
            result = inspect(p.config,p.wiring,p.folder,Event(),"en")
            self.assertFalse(result.stopped)
            self.assertIsNone(result.position)
            self.assertTrue(p.pump_pending.exists())
            self.assertEqual(len(self.commands),3)
        pump, valve = self.rig.words["COM4"],self.rig.words["COM5"]
        with patch.dict(pump, {8:1}): read()
        with patch.dict(pump, {31:1}): read()
        with patch.dict(valve, {1:4,2:4}): read()
        with patch.dict(self.rig.ports[0], serial_number="replacement"): read()
        with patch.dict(pump, {3:251}): read()
        with patch.dict(valve,{1:2,2:2}), patch.dict(pump,{4:36}):
            p.verify.invoke()
            self.wait()
            self.assertTrue(p.pump_pending.exists())

    def test_dial_only_previews_and_inhibits_stroke(self):
        p = self.panel
        p.verify.invoke()
        self.wait()
        p.amount.set("15")
        self.assertTrue(p.draw.instate(("!disabled",)))
        self.assertEqual(p.dial.current,8)
        self.assertTrue(p.dial.find_withtag("port-2"))
        p.dial.choose(2)
        self.root.update()
        self.assertEqual((p.dial.current,p.dial.target),(8,2))
        self.assertTrue(p.draw.instate(("disabled",)))
        self.assertTrue(p.switch.instate(("!disabled",)))
        self.ask.return_value = False
        p.switch.invoke()
        self.assertFalse(self.commands)
        self.assertIn("P2", str(self.ask.call_args))
        p.dial.choose(3)
        self.assertTrue(p.switch.instate(("!disabled",)))
        p.switch.invoke()
        self.assertIn("P3", str(self.ask.call_args))
        p.clear_preview.invoke()
        self.root.update()
        self.assertIsNone(p.dial.target)
        self.assertTrue(p.switch.instate(("disabled",)))
        self.assertTrue(p.draw.instate(("!disabled",)))
        self.assertFalse(self.commands)
