"""Two-step P8 recovery via Tcl controls, real run records and memory RTU.

The simulated valve echoes its write independently from pump motion. Physical
stop, pressure and plumbing must still be confirmed by the operator on site.
"""
from pathlib import Path
from unittest import TestCase

import modbus
from desktop import recovery051
from test_center074 import SevereCenterRig


ROUTE = ("COM5", modbus.write_request(128, 2, 8))
VALVE = ("COM5", modbus.read_request(128, 1, 2))
POSITION = ("COM4", modbus.read_request(128, 3, 2))


class P8Center(SevereCenterRig, TestCase):
    def open(self, **kwargs):
        c = self.open_center(**kwargs)
        self.assertTrue(c.snapshot.p8, c.snapshot.note)
        self.assertFalse(c.snapshot.routed)
        self.assertEqual(c.action, "p8")
        self.assertIn("P8", c.submit_button.cget("text"))
        self.assertIsNotNone(c.fallback_button)
        self.check_lock()
        return c

    def confirm(self, c, *, yes=True):
        self.arm(c)
        self.h.ask.return_value = yes
        count = self.h.ask.call_count
        c.submit_button.invoke()
        self.assertEqual(self.h.ask.call_count, count + 1)
        call = self.h.ask.call_args
        self.assertEqual(str(call.kwargs["default"]), "no")
        self.assertIn("P8", " ".join(call.args))
        self.assertEqual(self.h.w.errors, [])
        return " ".join(call.args)

    def expect_home(self, c):
        self.assertEqual(c.state, "ready", self.h.w.labels())
        self.assertEqual((c.action, c.snapshot.action), ("home", "home"))
        self.assertTrue(c.snapshot.routed)
        self.assertEqual((c.snapshot.port, c.snapshot.position, c.snapshot.target), (8, 26844, 0))
        self.assertIsNone(c.fallback_button)
        self.assertIsNone(c.preferred_button)
        self.assertTrue(c.submit_button.instate(("disabled",)))
        self.assertFalse(any(v.get() for v in c.consents))
        self.assertTrue(Path(c.snapshot.report).is_file())
        self.check_lock(route=True)

    def route(self, c):
        prior = c.snapshot.report
        self.confirm(c)
        self.expect_home(c)
        self.assertNotEqual(prior, c.snapshot.report)
        frames = self.t.rig.frames[self.before:]
        i = frames.index(ROUTE)
        for packet in (VALVE, POSITION):
            self.assertIn(packet, frames[:i])
            self.assertIn(packet, frames[i+1:])

    def test_default_is_valve_only_decline_clears_consent(self):
        c = self.open()
        self.assertIn("只切閥", c.submit_button.cget("text"))
        c.submit_button.invoke()
        self.h.ask.assert_not_called()
        text = self.confirm(c, yes=False)
        self.assertIn("P1", text)
        self.assertIn("廢液", text)
        self.assertIn("壓", text)
        self.assertFalse(any(v.get() for v in c.consents))
        self.assertTrue(c.submit_button.instate(("disabled",)))
        self.check_lock()

    def test_switching_modes_revokes_consent_both_directions_without_io(self):
        c = self.open(lang="en")
        self.assertIn("waste", self.h.w.labels().lower())
        size = len(self.t.rig.frames)
        self.arm(c)
        c.fallback_button.invoke()
        self.assertEqual(c.action, "home")
        self.arm(c)
        c.preferred_button.invoke()
        self.assertEqual(c.action, "p8")
        self.assertTrue(c.submit_button.instate(("disabled",)))
        self.assertFalse(any(v.get() for v in c.consents))
        self.assertEqual(len(self.t.rig.frames), size)
        self.h.ask.assert_not_called()
        self.check_lock()

    def test_v074_restart_valve_then_separate_home_and_release_never_replay(self):
        c = self.open(version="0.7.4", restart=True)
        self.optical_switch()
        self.route(c)
        self.assertFalse(self.app.homing051)
        c.submit_button.invoke()
        self.h.ask.assert_called_once()
        self.check_lock(route=True)
        self.confirm(c)
        self.assertEqual(c.state, "ready", self.h.w.labels())
        self.assertEqual(c.snapshot.action, "resolve", c.snapshot.note)
        self.assertEqual((c.snapshot.port, c.snapshot.position, c.snapshot.target), (8, 0, 0))
        self.assertTrue(recovery051.pending(self.t.root))
        self.check_lock(route=True, home=True)
        self.assertTrue(c.snapshot.home_receipt)
        self.assertFalse(c.consents or c.arm())
        self.assertIn("機械零點", c.submit_button.cget("text"))
        self.assertIn("P8", self.h.w.labels())
        c.submit_button.invoke()
        self.assertEqual(c.state, "released", self.h.w.labels())
        self.assertEqual(self.h.ask.call_count, 2)
        self.assertFalse(recovery051.pending(self.t.root))
        self.check_lock(route=True, home=True, released=True)

    def test_decline_home_then_recheck_does_not_reselect_or_reuse_consent(self):
        c = self.open(lang="en")
        self.route(c)
        text = self.confirm(c, yes=False)
        self.assertIn("F12", text)
        self.assertIn("waste", text.lower())
        self.expect_home(c)
        self.arm(c)
        c.retry.invoke()
        self.expect_home(c)
        self.assertEqual(self.h.ask.call_count, 2)

    def test_reopen_at_p8_rechecks_without_replaying_or_using_stale_controls(self):
        c = self.open()
        self.route(c)
        self.arm(c)
        c.back.invoke()
        self.assertIsNone(self.page.center074)
        self.page.center_button074.invoke()
        reopened = self.page.center074
        self.assertIsNot(reopened, c)
        self.expect_home(reopened)
        self.assertNotEqual(reopened.snapshot.report, c.snapshot.report)
        c.submit()
        self.h.ask.assert_called_once()
        self.check_lock(route=True)

    def test_role_changed_while_valve_confirmation_open_blocks_command(self):
        c = self.open()
        def change(*args, **kwargs):
            self.app.project["ports"][7]["role"] = "reagent"
            return True
        self.h.ask.side_effect = change
        self.confirm(c)
        self.check_lock()

    def test_nonwaste_p8_before_inspection_offers_fixed_port_only(self):
        p = self.incident()
        self.app.project["ports"][7]["role"] = "reagent"
        p.center_button074.invoke()
        c = p.center074
        self.assertEqual(c.state, "ready", self.h.w.labels())
        self.assertFalse(c.snapshot.p8)
        self.assertEqual((c.action, c.snapshot.port), ("home", 1))
        self.assertIsNone(c.fallback_button)
        self.assertIsNone(c.preferred_button)
        self.arm(c)
        c.submit_button.invoke()
        self.h.ask.assert_called_once()
        self.assertIn("P1", str(self.h.ask.call_args))
        self.check_lock()

    def test_p8_role_changed_after_switch_blocks_rearmed_home(self):
        c = self.open()
        self.route(c)
        self.arm(c)
        self.app.project["ports"][7]["role"] = "reagent"
        c.submit()
        self.h.ask.assert_called_once()
        c.retry.invoke()
        self.assertIsNone(c.submit_button)
        self.assertIsNone(c.fallback_button)
        self.check_lock(route=True)

    def test_pump_restarts_while_valve_confirmation_open_blocks_command(self):
        c = self.open()
        def change(*args, **kwargs):
            self.t.pump[8] = 1
            return True
        self.h.ask.side_effect = change
        self.confirm(c)
        self.check_lock()

    def test_valve_drift_during_home_dialog_blocks_pump(self):
        c = self.open()
        self.route(c)
        def change(*args, **kwargs):
            self.t.valve.update({1: 1, 2: 1})
            return True
        self.h.ask.side_effect = change
        self.confirm(c)
        self.check_lock(route=True)

    def test_lost_valve_echo_needs_read_only_attestation_before_home(self):
        c = self.open()
        def lose_echo(frame):
            raise OSError("simulated valve echo lost after switching")
        self.t.rig.write_reply = lose_echo
        self.confirm(c)
        self.assertEqual(self.t.valve[1], 8)
        self.check_lock(route=True)
        for _ in range(2):
            c.retry.invoke()
            self.assertEqual(c.state, "ready", self.h.w.labels())
            self.assertEqual(c.snapshot.action, "p8_review", c.snapshot.note)
            self.assertTrue(c.submit_button.instate(("disabled",)))
            self.check_lock(route=True)
        self.confirm(c, yes=False)
        self.assertEqual(c.snapshot.action, "p8_review")
        self.check_lock(route=True)
        self.confirm(c)
        self.expect_home(c)

    def test_f12_on_valve_send_never_homes_or_sends_stop(self):
        c = self.open()
        def stop_on_echo(frame):
            self.app.stop()
            return frame
        self.t.rig.write_reply = stop_on_echo
        self.confirm(c)
        self.assertIsNone(self.app.test_cancel)
        self.assertFalse(self.app.homing051)
        self.assertIsNone(c.submit_button)
        self.check_lock(route=True)

    def test_undelivered_valve_command_blocks_retries_and_fixed_fallback(self):
        c = self.open()
        def fail(frame):
            self.t.valve.update({1: 1, 2: 1})
            raise OSError("simulated missing valve echo, still on P1")
        self.t.rig.write_reply = fail
        self.confirm(c)
        self.assertEqual(self.t.valve[1], 1)
        for _ in range(2):
            c.retry.invoke()
            self.assertIsNone(c.submit_button)
            self.assertIsNone(c.fallback_button)
            self.check_lock(route=True)
