"""P8 self-reported zero via production Tcl controls, in-memory RTU and temporary logs.

Changing simulated registers is not a physical reference or a power measurement.
Only a valve write is permitted after the simulated interruption.
"""
import json
from pathlib import Path
from unittest import TestCase

import modbus
import test_center075 as p8
from desktop import recovery051, waste052
from test_center074 import SevereCenterRig


class P8ZeroCenter(SevereCenterRig, TestCase):
    # Share the real 26844/P1 run and route setup, without collecting the
    # previous release's tests a second time.
    open = p8.P8Center.open
    route = p8.P8Center.route
    confirm = p8.P8Center.confirm
    expect_home = p8.P8Center.expect_home

    def expect_zero(self, c):
        self.assertEqual(c.state, "ready", self.h.w.labels())
        s = c.snapshot
        self.assertEqual((s.action, c.action), ("p8_zero", "p8_zero"), s.note)
        self.assertEqual((s.port, s.position, s.target, s.motion, s.alarm), (8, 0, 0, 0, 0))
        self.assertTrue(s.routed)
        self.assertFalse(s.p8)
        self.assertTrue(Path(s.report).is_file())
        self.assertIsNone(c.fallback_button)
        self.assertIsNone(c.preferred_button)
        self.assertTrue(c.submit_button.instate(("disabled",)))
        self.assertEqual(len(c.consents), 1)
        self.assertFalse(c.consents[0].get())
        self.assertIn("24 V", self.h.w.labels())
        self.assertFalse(recovery051.pending(self.t.root))
        self.check_lock(route=True)

    def zero(self, **kwargs):
        c = self.open(**kwargs)
        self.route(c)
        self.t.pump.update({3: 0, 4: 0, 8: 0})
        c.retry.invoke()
        self.h.ask.assert_called_once()
        self.expect_zero(c)
        return c

    def release(self, c):
        start = len(self.t.rig.frames)
        text = self.confirm(c)
        self.assertIn("24 V", text)
        self.assertEqual(c.state, "released", self.h.w.labels())
        reads = self.t.rig.frames[start:]
        self.assertIn(p8.VALVE, reads)
        self.assertIn(p8.POSITION, reads)
        self.assertIn(("COM4", modbus.read_request(128, 3, 1)), reads)
        self.assertFalse(recovery051.pending(self.t.root))
        self.assertIsNone(c.submit_button)
        self.assertFalse(self.app.homing051)
        self.assertIsNone(self.app.test_cancel)
        self.check_lock(route=True, released=True)
        events = self.t.runner.record.read(self.key)["recoveryEvents"]
        reviews = [e for e in events if e["kind"] == "p8_zero_review"]
        self.assertEqual(len(reviews), 1)
        review = reviews[0]
        self.assertEqual((review["fromPort"], review["toPort"]), (1, 8))
        self.assertEqual((review["deviceWrites"], review["pumpWrites"]), (0, 0))
        self.assertTrue(review["powerContinuous"] and review["referenceConfirmed"])
        self.assertFalse(review["resumed"] or review["volumeConfirmed"])

    def test_first_inspection_after_recorded_arrival_shows_read_only_choice(self):
        c = self.open()
        _, _, arrival = waste052._paths(self.t.root, c.snapshot._reading)
        # Wait for the actual receipt. No zero during the in-flight selection.
        def report_zero(port, register, width):
            if port == "COM4" and arrival.exists():
                self.t.pump.update({3: 0, 4: 0, 8: 0})
        self.t.rig.on_read = report_zero
        self.confirm(c)
        self.assertTrue(arrival.is_file())
        self.expect_zero(c)
        self.assertIn("異常讀值自行恢復", self.h.w.labels())
        self.assertIn("唯讀核對並解鎖", c.submit_button.cget("text"))
        self.assertNotIn("強制復位", c.submit_button.cget("text"))
        c.submit_button.invoke()
        self.h.ask.assert_called_once()
        self.check_lock(route=True)
        self.release(c)

    def test_stable_zero_during_acknowledged_valve_polls_needs_fresh_review(self):
        c = self.open()
        _, _, arrival = waste052._paths(self.t.root, c.snapshot._reading)
        def zero_on_echo(frame):
            self.t.pump.update({3: 0, 4: 0, 8: 0})
            return frame
        self.t.rig.write_reply = zero_on_echo
        self.confirm(c)
        self.expect_zero(c)
        event = json.loads(arrival.read_bytes())
        self.assertFalse(event["pumpUnchanged"])
        self.assertEqual((event["positionRaw"], event["pumpWrites"]), (0, 0))
        frames = self.t.rig.frames[self.before:]
        after = frames[frames.index(p8.ROUTE)+1:]
        self.assertGreaterEqual(after.count(p8.VALVE), 2)
        self.assertGreaterEqual(after.count(p8.POSITION), 2)
        self.h.ask.assert_called_once()
        self.release(c)

    def test_restart_at_p8_requires_new_consent_and_retains_interrupted_run(self):
        c = self.open(version="0.7.5")
        self.route(c)
        self.t.runner.shutdown()
        self.t.pump.update({3: 0, 4: 0, 8: 0})
        self.h.new_runner()
        self.assertTrue(self.t.runner.snapshot()["restarted"])
        self.app = self.h.gate(lang="en")
        self.app.go("recovery")
        self.page = self.app.page
        self.page.center_button074.invoke()
        current = self.page.center074
        self.expect_zero(current)
        self.assertIn("unlock", current.submit_button.cget("text").lower())
        self.assertNotIn("異常讀值自行恢復", self.h.w.labels())
        self.h.ask.assert_called_once()
        self.release(current)

    def test_decline_is_default_and_new_read_discards_all_previous_consent(self):
        c = self.zero()
        before = len(self.t.rig.frames)
        warning = self.confirm(c, yes=False)
        self.assertIn("24 V", warning)
        self.assertIn("零點", warning)
        self.assertIn("其他控制程式", warning)
        self.assertIn("請選「否」", warning)
        self.assertEqual(len(self.t.rig.frames), before)
        self.expect_zero(c)
        report = c.snapshot.report
        self.arm(c)
        c.retry.invoke()
        self.assertNotEqual(c.snapshot.report, report)
        self.expect_zero(c)
        self.assertEqual(self.h.ask.call_count, 2)

    def test_switch_from_armed_home_to_zero_discards_home_permission(self):
        c = self.open()
        self.route(c)
        self.arm(c)
        self.t.pump.update({3: 0, 4: 0, 8: 0})
        c.retry.invoke()
        self.expect_zero(c)
        c.submit()
        self.h.ask.assert_called_once()
        self.check_lock(route=True)

    def test_back_and_standard_recheck_offer_no_bypass_and_require_fresh_consent(self):
        c = self.zero()
        self.arm(c)
        c.back.invoke()
        self.page.retry.invoke()
        self.assertFalse(self.page.choices)
        self.assertIsNone(self.page.advanced)
        self.page.center_button074.invoke()
        fresh = self.page.center074
        self.assertIsNot(fresh, c)
        self.expect_zero(fresh)
        self.assertNotEqual(fresh.snapshot.report, c.snapshot.report)
        c.submit()
        self.h.ask.assert_called_once()
        self.check_lock(route=True)

    def test_new_zero_during_home_confirmation_cannot_reuse_home_approval(self):
        c = self.open()
        self.route(c)
        def changed(*args, **kwargs):
            self.t.pump.update({3: 0, 4: 0, 8: 0})
            return True
        self.h.ask.side_effect = changed
        self.confirm(c)
        self.check_lock(route=True)
        c.retry.invoke()
        self.expect_zero(c)
        self.assertEqual(self.h.ask.call_count, 2)

    def test_f12_during_final_read_cancels_without_any_stop_or_unlock(self):
        c = self.zero()
        seen = []
        def stop(port, register, width):
            if port == "COM4" and register == 3 and not seen:
                seen.append((self.app.read_only071, self.app.homing051))
                self.app.stop()
        self.t.rig.on_read = stop
        self.confirm(c)
        self.assertEqual(seen, [(True, False)])
        self.assertIsNone(self.app.test_cancel)
        self.assertIsNone(c.submit_button)
        self.check_lock(route=True)

    def changed_during_dialog(self, change):
        c = self.zero()
        def approve(*args, **kwargs):
            change()
            return True
        self.h.ask.side_effect = approve
        self.confirm(c)
        self.assertNotEqual(c.state, "released")
        self.assertFalse(recovery051.pending(self.t.root))
        self.check_lock(route=True)

    def test_usb_identity_changed(self):
        self.changed_during_dialog(lambda: self.t.rig.ports[0].update(serial_number="replacement"))

    def test_live_waste_role_changed(self):
        self.changed_during_dialog(lambda: self.app.project["ports"][7].update(role="wash"))

    def test_valve_returned_to_original_port(self):
        self.changed_during_dialog(lambda: self.t.valve.update({1: 1, 2: 1}))

    def test_stale_target_at_zero(self):
        self.changed_during_dialog(lambda: self.t.pump.update({4: 1}))

    def test_return_of_raw_26844_does_not_convert_approval_to_motion(self):
        self.changed_during_dialog(lambda: self.t.pump.update({3: 26844}))

    def test_pump_restarted_at_zero(self):
        self.changed_during_dialog(lambda: self.t.pump.update({8: 1}))

    def test_alarm_at_zero(self):
        self.changed_during_dialog(lambda: self.t.pump.update({31: 1}))

    def test_zero_without_arrival_receipt_stays_locked(self):
        c = self.open()
        def no_ack(frame):
            raise OSError("simulated missing valve echo")
        self.t.rig.write_reply = no_ack
        self.confirm(c)
        self.assertEqual(self.t.valve[1], 8)
        self.t.pump.update({3: 0, 4: 0, 8: 0})
        c.retry.invoke()
        self.assertIsNone(c.submit_button)
        self.h.ask.assert_called_once()
        self.check_lock(route=True)
