"""Guided consent via Tcl callbacks and real recovery logic on memory-only RTU ports.

This fixture mounts the card inside an embedded Panel, without desktop pixels,
physical measurements, live serial ports or an actual moving mechanism.
"""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from desktop import VERSION, center074, rc_panel, recovery051
from test_center074 import SevereCenterRig


class GuidedCard(SevereCenterRig, TestCase):
    def attach(self, *, lang="zh", version=VERSION):
        self.t.runner.app_version = version
        state = self.h.incident(n=5, persistent=True)
        self.key = state["runId"]
        self.before = len(self.t.rig.frames)
        self.original = self.t.runner.record.read(self.key)["summary"]
        self.app = a = self.h.gate(lang)
        a.active, a.stage060 = "run", "main"
        a.shell()
        a.page = SimpleNamespace(inline=object())
        p = self.page = rc_panel.Panel(a, a.root, embedded=a.page.inline)
        p.on_release077 = Mock()
        p.center074 = c = center074.Guided(p)
        p.paint()
        p._auto()
        self.assertEqual(len(self.t.rig.frames), self.before)
        self.assertEqual(p.state, "idle")
        self.h.untouched()
        return c

    def read(self, **options):
        c = self.attach(**options)
        c.check()
        self.assertEqual((self.page.state, c.state, c.action), ("ready", "ready", "p8"), self.h.w.labels())
        self.assertFalse(self.page.top071.winfo_manager())
        self.assertFalse(c.consents or c.arm())
        self.assertIsNone(c.retry)
        self.assertIn("P8", c.submit_button.cget("text"))
        self.assertNotIn("26844 µL", self.h.w.labels())
        frames = self.t.rig.frames[self.before:]
        self.assertTrue(frames and all(data[1] == 3 for _, data in frames))
        self.h.ask.assert_not_called()
        self.check_lock()
        return c

    def switch(self, c):
        c.submit_button.invoke()
        self.assertEqual((self.page.state, c.action), ("ready", "home"), self.h.w.labels())
        self.assertFalse(c.consents or c.arm())
        self.assertEqual(c.snapshot.port, 8)
        self.h.ask.assert_not_called()
        self.check_lock(route=True)

    def release(self, c, *, home=False, route=True):
        self.assertIn("24 V", self.h.w.labels())
        self.assertFalse(c.arm())
        self.assertFalse(c.consents)
        count = self.h.ask.call_count
        self.page.on_release077.assert_not_called()
        n = len(self.t.rig.frames)
        c.submit_button.invoke()
        self.assertEqual(self.h.ask.call_count, count)
        self.assertEqual((c.state, self.page.state), ("released", "released"), self.h.w.labels())
        self.assertIsNone(c.submit_button)
        self.assertIsNone(c.retry)
        fresh = self.t.rig.frames[n:]
        self.assertTrue(fresh and all(f[1] == 3 for _, f in fresh))
        self.check_lock(route=route, home=home, released=True)
        self.assertFalse(recovery051.pending(self.t.root))
        self.page.paint()
        c.check()
        self.page.on_release077.assert_called_once_with()

    def test_persistent_outlier_takes_three_actions_and_one_warning(self):
        c = self.read()
        self.assertIn("無壓", self.h.w.labels())
        self.assertIn("未浸液", self.h.w.labels())
        self.assertIn("短暫連通", self.h.w.labels())
        self.switch(c)
        self.optical_switch()
        self.h.ask.return_value = True
        c.submit_button.invoke()
        self.h.ask.assert_called_once()
        warning = self.h.ask.call_args
        self.assertEqual(str(warning.kwargs["default"]), "no")
        self.assertIn("無法中斷", warning.args[1])
        self.assertIn("P8", warning.args[1])
        self.assertEqual(c.action, "resolve")
        self.check_lock(route=True, home=True)
        self.release(c, home=True)

    def test_zero_during_valve_echo_takes_two_actions_no_modal_no_pump_command(self):
        c = self.read(version="0.7.5")
        def reset_on_echo(frame):
            self.t.pump.update({3: 0, 4: 0, 8: 0})
            return frame
        self.t.rig.write_reply = reset_on_echo
        c.submit_button.invoke()
        self.assertEqual(c.action, "p8_zero", self.h.w.labels())
        self.assertIn("無須強制復位", self.h.w.labels())
        self.assertIn("機械零點", self.h.w.labels())
        self.assertIn("無其他控制", self.h.w.labels())
        self.check_lock(route=True)
        self.release(c)
        self.h.ask.assert_not_called()
        self.assertIn("p8_zero_review", [e["kind"] for e in self.t.runner.record.read(self.key)["recoveryEvents"]])

    def test_slow_recovery_at_p8_can_be_rechecked_in_english(self):
        c = self.read(lang="en")
        self.switch(c)
        self.t.pump.update({3: 0, 4: 0, 8: 0})
        c.retry.invoke()
        self.assertEqual(c.action, "p8_zero")
        self.assertIn("No Hard Return needed", self.h.w.labels())
        self.assertIn("unlock", c.submit_button.cget("text"))
        self.release(c)
        self.h.ask.assert_not_called()

    def test_declining_warning_never_homes(self):
        c = self.read()
        self.switch(c)
        for reply in (False, None, 1):
            self.h.ask.return_value = reply
            c.submit_button.invoke()
            self.assertEqual(c.state, "ready")
            self.assertEqual(c.action, "home")
            self.assertIsNone(c._pressed)
            self.assertFalse(c.arm())
        self.assertEqual(self.h.ask.call_count, 3)
        self.assertFalse(recovery051.pending(self.t.root))
        self.check_lock(route=True)

    def test_original_port_zero_only_requests_final_verified_release(self):
        c = self.attach(version="0.7.6")
        self.t.pump.update({3: 0, 4: 0, 8: 0})
        c.check()
        self.assertEqual(c.action, "unlock")
        self.assertIn("P1", self.h.w.labels())
        self.check_lock()
        self.release(c, route=False)
        self.h.ask.assert_not_called()

    def test_stale_controls_during_dialog_do_not_allow_home(self):
        c = self.read()
        self.switch(c)
        def stale(*args, **options):
            self.page.paint()
            return True
        self.h.ask.side_effect = stale
        c.submit_button.invoke()
        self.h.ask.assert_called_once()
        self.assertEqual(c.action, "home")
        self.check_lock(route=True)

    def test_no_direct_submission_stale_or_double_activation(self):
        c = self.read()
        n = len(self.t.rig.frames)
        old = c.snapshot, c.action, c._ticket
        c.submit()
        c._run("p8")
        self.page.paint()
        c._activate(*old)
        self.assertEqual(n, len(self.t.rig.frames))
        valid = c.snapshot, c.action, c._ticket
        self.switch(c)
        n = len(self.t.rig.frames)
        c._activate(*valid)
        c.submit()
        c._run("home")
        self.assertEqual(n, len(self.t.rig.frames))
        self.h.ask.assert_not_called()
        self.check_lock(route=True)

    def test_navigation_busy_or_changed_project_blocks_switch(self):
        c = self.read()
        n = len(self.t.rig.frames)
        for obj, name, value in ((self.app, "pending", True), (self.app, "revision061", self.app.revision061+1),
                                 (self.app.page, "inline", object()), (self.app, "preview", True)):
            with patch.object(obj, name, value):
                c.submit_button.invoke()
        self.app.project["name"] += "!"
        c.submit_button.invoke()
        self.assertIsNone(c.submit_button)
        self.assertIn("變更", c.outcome)
        self.assertEqual(n, len(self.t.rig.frames))
        self.check_lock()

    def test_new_manual_marker_disables_switch_and_displays_reason(self):
        c = self.read()
        n = len(self.t.rig.frames)
        with patch.object(self.page, "pending", return_value=True):
            c.submit_button.invoke()
        self.assertIsNone(c.submit_button)
        self.assertIsNone(c.retry)
        self.assertIn("變更", c.outcome)
        self.assertEqual(n, len(self.t.rig.frames))
        self.check_lock()

    def test_p1_unsupported_route_only_offers_read_only_retry(self):
        c = self.attach()
        with patch.object(center074.severe074.bypass075, "offered", return_value=False):
            c.check()
        self.assertEqual(c.snapshot.port, 1)
        self.assertIsNone(c.submit_button)
        self.assertIsNotNone(c.retry)
        self.check_lock()

    def test_alarm_or_motion_in_check_retains_lock(self):
        c = self.attach()
        for moving, alarm in ((1, 0), (0, 1)):
            self.t.pump.update({8: moving, 31: alarm})
            c.check()
            self.assertIsNone(c.submit_button)
            self.assertIsNotNone(c.retry)
            self.check_lock()

    def test_changed_target_on_plateau_does_not_authorize_motion(self):
        c = self.read()
        self.t.pump.update({4: 1})
        c.submit_button.invoke()
        self.assertEqual(c.state, "failed")
        self.assertIsNone(c.submit_button)
        self.h.ask.assert_not_called()
        self.check_lock()

    def test_f12_after_optical_return_only_cancels_monitoring(self):
        c = self.read()
        self.switch(c)
        self.optical_switch(on_send=self.app.stop)
        self.h.ask.return_value = True
        c.submit_button.invoke()
        self.assertEqual(c.state, "failed", self.h.w.labels())
        self.assertTrue(recovery051.pending(self.t.root))
        self.assertIsNone(c.submit_button)
        self.check_lock(route=True, home=True)
        c.retry.invoke()
        self.assertEqual(c.action, "resolve")
        self.release(c, home=True)

    def test_unconfirmed_optical_echo_cannot_trigger_another_return(self):
        c = self.read()
        self.switch(c)
        self.optical_switch(lost=True)
        self.h.ask.return_value = True
        c.submit_button.invoke()
        self.assertIsNone(c.submit_button)
        c.retry.invoke()
        self.assertIsNone(c.submit_button)
        self.assertTrue(recovery051.pending(self.t.root))
        self.check_lock(route=True, home=True)

    def test_lost_valve_reply_allows_only_fresh_p8_confirmation_no_switch_retry(self):
        c = self.read()
        def lose_echo(frame):
            raise OSError("lost simulated valve reply")
        self.t.rig.write_reply = lose_echo
        c.submit_button.invoke()
        self.assertEqual((self.t.valve[1], c.state), (8, "failed"))
        self.assertIsNone(c.submit_button)
        c.retry.invoke()
        self.assertEqual(c.action, "p8_review")
        self.assertIn("唯讀核對", c.submit_button.cget("text"))
        self.check_lock(route=True)
        c.submit_button.invoke()
        self.assertEqual(c.action, "home")
        self.h.ask.assert_not_called()
        self.check_lock(route=True)

    def test_f12_during_valve_reply_does_not_start_home(self):
        c = self.read()
        def stop_on_echo(frame):
            self.app.stop()
            return frame
        self.t.rig.write_reply = stop_on_echo
        c.submit_button.invoke()
        self.assertIsNone(c.submit_button)
        self.assertIsNone(self.app.test_cancel)
        self.assertFalse(self.app.homing051)
        self.check_lock(route=True)

    def test_zero_after_home_offer_rejects_return_permission_and_requires_new_review(self):
        c = self.read()
        self.switch(c)
        def report_zero(*args, **kw):
            self.t.pump.update({3: 0, 4: 0, 8: 0})
            return True
        self.h.ask.side_effect = report_zero
        c.submit_button.invoke()
        self.assertEqual(c.state, "failed")
        self.assertIsNone(c.submit_button)
        self.check_lock(route=True)
        c.retry.invoke()
        self.assertEqual(c.action, "p8_zero")
        self.release(c)
        self.h.ask.assert_called_once()

    def test_fresh_mismatch_before_zero_unlock_never_converts_consent_to_home(self):
        c = self.read()
        self.switch(c)
        self.t.pump.update({3: 0, 4: 0, 8: 0})
        c.retry.invoke()
        self.assertEqual(c.action, "p8_zero")
        self.t.pump[3] = 26844
        c.submit_button.invoke()
        self.assertIsNone(c.submit_button)
        self.h.ask.assert_not_called()
        self.page.on_release077.assert_not_called()
        self.check_lock(route=True)

    def test_asynchronous_action_has_no_second_write_or_early_release(self):
        c = self.read()
        queued = []
        a = self.app
        def queue(work, done):
            a.pending = True
            queued.append((work, done))
        def process():
            worker, done = queued.pop(0)
            result = worker()
            a.pending = False
            done(result)
        with patch.object(a, "io", side_effect=queue):
            stale = c.snapshot, c.action, c._ticket
            c.submit_button.invoke()
            self.assertEqual(self.page.state, "working")
            c._activate(*stale)
            c.check()
            self.assertEqual(len(queued), 1)
            self.check_lock()
            process()
            self.assertEqual(self.page.state, "checking")
            self.assertEqual(len(queued), 1)
            c._activate(*stale)
            c.check()
            process()
            self.assertFalse(queued)
            self.assertEqual((self.page.state, c.action), ("ready", "home"))
        self.h.ask.assert_not_called()
        self.page.on_release077.assert_not_called()
        self.check_lock(route=True)
