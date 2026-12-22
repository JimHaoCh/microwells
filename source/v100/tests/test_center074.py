"""Headless Tcl interactions backed by production controller code and memory RTU.

The two-port rig simulates a repeated raw position on a stopped P1 dispense.
The optical switch, valve, tubing and actual motion are not physical measurements.
"""
import gc
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import modbus
import test_quick070 as ui
from test_manual034 import NoDelayEvent
from test_settled067 import infusion
from desktop import VERSION, center074, quick070, recovery051


class SevereCenterRig:
    def setUp(self):
        # Dispose Tcl variables on their owning thread before the runner starts.
        gc.collect()
        h = self.h = ui.Recovery070()
        self.addCleanup(h.doCleanups)
        h.setUp()
        self.enterContext(patch.object(center074, "Event", NoDelayEvent))
        self.t = h.t
        self.t.project["steps"] = [infusion()]

    def incident(self, *, version=VERSION, restart=False, lang="zh"):
        t, h = self.t, self.h
        t.runner.app_version = version
        s = h.incident(n=5, persistent=True, restart=restart)
        self.assertEqual(quick070.level(s), quick070.HOLD)
        self.assertEqual(s["postStopReview"]["last"]["raw"], 26844)
        self.assertEqual(s["postStopReview"]["last"]["motion"], 0)
        self.assertEqual((s["valvePort"], s["requestedTargetUl"]), (1, 0))
        self.key = s["runId"]
        self.original = t.runner.record.read(self.key)["summary"]
        self.before = len(t.rig.frames)
        self.app = a = h.gate(lang)
        a.go("recovery")
        p = self.page = a.page
        p.retry.invoke()
        self.assertEqual(p.state, "failed")
        self.assertFalse(p.choices)
        self.assertIsNone(p.advanced)
        self.assertIsNotNone(p.center_button074)
        h.untouched()
        return p

    def open_center(self, **kwargs):
        p = self.incident(**kwargs)
        p.center_button074.invoke()
        c = p.center074
        self.assertEqual(c.state, "ready", self.h.w.labels())
        self.assertEqual(c.snapshot.action, "home", c.snapshot.note)
        self.assertEqual((c.snapshot.position, c.snapshot.port), (26844, 1))
        self.assertTrue(Path(c.snapshot.report).is_file())
        self.assertIn("26844", self.h.w.labels())
        self.assertNotIn("26844 µL", self.h.w.labels())
        self.assertIn("P1", self.h.w.labels())
        self.assertTrue(c.submit_button.instate(("disabled",)))
        self.h.ask.assert_not_called()
        self.h.untouched()
        return c

    def arm(self, c):
        self.assertIsNotNone(c.submit_button)
        self.assertTrue(c.submit_button.instate(("disabled",)))
        self.assertTrue(c.consents)
        for v in c.consents:
            self.assertFalse(v.get())
            v.set(True)
        c.arm()
        self.assertFalse(c.submit_button.instate(("disabled",)))

    def check_lock(self, *, route=False, home=False, released=False):
        t = self.t
        self.assertEqual(self.h.w.errors, [])
        self.assertEqual(t.runner.record.marker.exists(), not released)
        self.assertEqual(t.runner.snapshot()["recoveryRequired"], not released)
        self.assertEqual(t.runner.record.read(self.key)["archiveState"], "incomplete")
        self.assertEqual(t.runner.record.read(self.key)["summary"], self.original)
        writes = [(p, f) for p, f in t.rig.frames[self.before:] if f[1] != 3]
        allowed = [("COM5", modbus.write_request(128, 2, 8))] if route else []
        if home:
            allowed.append(("COM4", modbus.write_request(128, 4, 65535)))
        self.assertEqual(writes, allowed)

    def optical_switch(self, *, lost=False, on_send=None):
        # The standard workflow rig rejects any Hard Return. Only these tests
        # emulate a single supervised return, outside the workflow itself.
        t = self.t
        original = t.rig.reply
        def reply(port, frame):
            if port == "COM4" and frame == modbus.write_request(128, 4, 65535):
                t.rig.frames.append((port, frame))
                self.assertTrue(self.app.homing051)
                self.assertTrue(recovery051.pending(t.root))
                self.assertTrue(t.runner.record.marker.exists())
                if on_send:
                    on_send()
                if lost:
                    raise OSError("simulated missing Hard Return echo")
                t.pump.update({3: 0, 4: 0, 8: 0})
                return frame
            return original(port, frame)
        self.enterContext(patch.object(t.rig, "reply", reply))


class SevereCenter(SevereCenterRig, TestCase):
    def open(self, **kwargs):
        # Exercise the original fixed-port operation explicitly, even when a
        # verified P8 waste route is also available in the saved project.
        c = self.open_center(**kwargs)
        self.assertTrue(c.snapshot.p8)
        self.assertEqual(c.action, "p8")
        c.fallback_button.invoke()
        self.assertEqual(c.action, "home")
        self.assertTrue(c.submit_button.instate(("disabled",)))
        self.h.ask.assert_not_called()
        self.h.untouched()
        return c

    def test_prior_version_restart_opens_raw_diagnostic_and_recheck_is_read_only(self):
        c = self.open(version="0.7.3", restart=True)
        self.assertIn("嚴重異常復原中心", self.h.w.labels())
        start = len(self.t.rig.frames)
        old = c.snapshot
        c.retry.invoke()
        self.assertIsNot(old, c.snapshot)
        requests = self.t.rig.frames[start:]
        for width in (1, 2):
            self.assertIn(("COM4", modbus.read_request(128, 3, width)), requests)
        self.assertTrue(c.submit_button.instate(("disabled",)))
        self.h.ask.assert_not_called()
        self.check_lock()

    def test_home_decline_and_unarmed_submit_never_move(self):
        c = self.open()
        c.submit_button.invoke()
        self.h.ask.assert_not_called()
        self.arm(c)
        c.submit_button.invoke()  # default No
        self.h.ask.assert_called_once()
        self.assertEqual(str(self.h.ask.call_args.kwargs["default"]), "no")
        self.assertIn("P1", str(self.h.ask.call_args))
        self.assertFalse(any(v.get() for v in c.consents))
        self.check_lock()

    def test_consent_not_reused_after_new_reading(self):
        c = self.open()
        self.arm(c)
        c.retry.invoke()
        self.assertFalse(any(v.get() for v in c.consents))
        self.assertTrue(c.submit_button.instate(("disabled",)))
        self.h.ask.assert_not_called()
        self.check_lock()

    def test_f12_during_read_only_recheck_cancels_without_a_stop_write(self):
        c = self.open()
        cancelled = []
        def cancel_on_sample(port, register, width):
            if port == "COM4" and register == 3 and not cancelled:
                cancelled.append(width)
                self.app.stop()
        self.t.rig.on_read = cancel_on_sample
        c.retry.invoke()
        self.assertTrue(cancelled)
        self.assertIsNone(c.submit_button)
        self.assertIsNone(self.app.test_cancel)
        self.h.ask.assert_not_called()
        self.check_lock()

    def test_back_drops_stale_controls_without_io(self):
        c = self.open()
        self.arm(c)
        count = len(self.t.rig.frames)
        c.back.invoke()
        self.assertIsNone(self.page.center074)
        c.submit()
        self.assertEqual(count, len(self.t.rig.frames))
        self.h.ask.assert_not_called()
        self.check_lock()

    def test_stale_view_during_confirmation_prevents_home(self):
        c = self.open()
        self.arm(c)
        def changed(*_, **kw):
            self.app.revision061 += 1
            return True
        self.h.ask.side_effect = changed
        c.submit_button.invoke()
        self.h.ask.assert_called_once()
        self.check_lock()

    def test_valve_drift_during_confirmation_prevents_home(self):
        c = self.open()
        self.arm(c)
        def changed(*_, **kw):
            self.t.valve.update({1: 8, 2: 8})
            return True
        self.h.ask.side_effect = changed
        c.submit_button.invoke()
        self.h.ask.assert_called_once()
        self.check_lock()

    def test_home_once_then_separate_zero_review_preserves_incomplete_run(self):
        c = self.open()
        self.optical_switch()
        self.arm(c)
        self.h.ask.return_value = True
        c.submit_button.invoke()
        self.assertEqual(c.state, "ready", self.h.w.labels())
        self.assertEqual(c.snapshot.action, "resolve", c.snapshot.note)
        self.assertTrue(recovery051.pending(self.t.root))
        self.assertFalse(self.app.homing051)
        self.check_lock(home=True)
        self.assertTrue(c.snapshot.home_receipt)
        self.assertFalse(c.consents or c.arm())
        self.assertIn("機械零點", c.submit_button.cget("text"))
        c.submit()
        self.check_lock(home=True)
        c.submit_button.invoke()
        self.assertEqual(self.h.ask.call_count, 1)
        self.assertEqual(c.state, "released", self.h.w.labels())
        self.assertFalse(recovery051.pending(self.t.root))
        self.check_lock(home=True, released=True)

    def test_no_echo_leaves_pending_and_never_repeats_home(self):
        c = self.open()
        self.optical_switch(lost=True)
        self.arm(c)
        self.h.ask.return_value = True
        c.submit_button.invoke()
        self.assertTrue(recovery051.pending(self.t.root))
        self.assertFalse(self.app.homing051)
        self.check_lock(home=True)
        c.retry.invoke()
        self.assertIsNone(c.submit_button)
        self.assertTrue(recovery051.pending(self.t.root))
        self.check_lock(home=True)

    def test_f12_after_send_cancels_monitoring_and_retains_lock_even_at_zero(self):
        c = self.open()
        self.optical_switch(on_send=self.app.stop)
        self.arm(c)
        self.h.ask.return_value = True
        c.submit_button.invoke()
        self.assertEqual(c.state, "failed")
        self.assertIsNone(c.submit_button)
        self.assertIsNone(self.app.test_cancel)
        self.assertTrue(recovery051.pending(self.t.root))
        self.assertFalse(self.app.homing051)
        self.check_lock(home=True)
        c.retry.invoke()
        self.assertEqual(c.snapshot.action, "resolve", c.snapshot.note)
        self.assertTrue(c.submit_button.instate(("disabled",)))
        self.h.ask.assert_called_once()
        self.check_lock(home=True)

    def test_external_recovery_requires_checked_read_only_unlock_in_english(self):
        c = self.open(lang="en")
        self.assertNotIn("嚴重異常復原中心", self.h.w.labels())
        self.assertIn("recovery", self.h.w.labels().lower())
        self.t.pump.update({3: 0, 4: 0, 8: 0})
        c.retry.invoke()
        self.assertEqual(c.snapshot.action, "unlock", c.snapshot.note)
        self.check_lock()
        self.arm(c)
        self.h.ask.return_value = True
        c.submit_button.invoke()
        self.h.ask.assert_called_once()
        self.assertEqual(c.state, "released", self.h.w.labels())
        self.check_lock(released=True)

    def test_alarm_or_motion_blocks_all_actions(self):
        c = self.open()
        for moving, alarm in [(1, 0), (0, 1)]:
            with self.subTest(moving=moving, alarm=alarm):
                self.t.pump.update({8: moving, 31: alarm})
                c.retry.invoke()
                self.assertIsNone(c.submit_button)
                self.h.ask.assert_not_called()
                self.check_lock()

    def test_return_to_standard_recovery_does_not_drain(self):
        c = self.open()
        self.t.pump.update({3: 5, 4: 5, 8: 0})
        c.retry.invoke()
        self.assertEqual(c.snapshot.action, "standard", c.snapshot.note)
        c.submit_button.invoke()
        self.assertEqual(self.page.state, "ready")
        self.assertIsNotNone(self.page.advanced)
        self.h.ask.assert_not_called()
        self.check_lock()
