"""P0 return review: Tcl controls, simulated RTU and temporary on-disk records."""
from dataclasses import replace
import unittest
from unittest.mock import patch

import modbus
import test_ui051 as ui
import test_waste052 as frames
from desktop import p0_review062, rc_panel, recovery051 as svc


class ArchiveReplay(unittest.TestCase):
    fixture = frames.WasteRoute
    prepare = ui.RecoveryIntegration.prepare

    def setUp(self):
        ui.RecoveryIntegration.setUp(self)
        self.accept = self.enterContext(patch.object(rc_panel.messagebox, "askokcancel", return_value=False))

    def after_return(self, original=2, current=0, ack=True, anomaly=False):
        t = self.t
        t.pump.update({3:119, 4:120, 7:2})
        start = t.incident(port=original, requestedTargetUl=120, requestedRateUlMin=120)
        self.addCleanup(t.runner.shutdown)
        if anomaly:
            samples = iter(((286, 1), (0, 0), (0, 0)))
            def feed(port, reg, count):
                if port == "COM5" and reg == 27 and frames.HOME in t.rig.writes:
                    raw, motion = next(samples)
                    t.pump.update({3:raw, 4:0, 7:2, 8:motion})
            with patch.object(t.rig, "on_read", feed), self.assertRaises(svc.HomeReviewRequired):
                t.act("home", start)
        elif ack:
            t.act("home", start)
        else:
            t.rig.after_write = lambda *a: b""
            with self.assertRaises(ValueError):
                t.act("home", start)
        self.assertEqual(t.rig.writes, [frames.HOME])
        self.assertEqual(svc.pending_home_port(t.root), original)
        t.valve.update({1:current, 2:current})
        t.restart()
        t.rig.frames.clear()
        return self.prepare()

    def tearDown(self):
        self.assertFalse(self.w.errors)
        self.assertFalse(self.t.rig.writes)
        self.confirm.assert_not_called()

    def test_cancel_then_archive_requires_fresh_reads_and_keeps_interruption(self):
        p, t = self.after_return(), self.t
        self.assertEqual(p.choices, ("archive_p0",), self.w.labels())
        self.assertEqual(p.submit_button["text"], "封存中斷實驗")
        self.assertIn("上次 P2", self.w.labels())
        self.assertIn("P0", self.w.labels())
        self.assertIn("不能排液", self.w.labels())
        self.assertFalse(p.consents or p.selectors or p.maintenance)
        for action in ("home", "unlock", "empty", "resolve", "close_reset", "align"):
            p.submit(action)
        p._run("archive_p0")
        self.accept.assert_not_called()
        t.rig.frames.clear()
        p.submit_button.invoke()
        self.accept.assert_called_once()
        self.assertEqual(self.accept.call_args.kwargs["default"], rc_panel.messagebox.CANCEL)
        for text in ("P2", "P0", "停穩後才斷電", "運動中沒有斷電", "X1", "機械零點有效", "取消", "不續跑"):
            self.assertIn(text, self.accept.call_args.args[1])
        self.assertTrue(t.runner.record.marker.exists() and svc.pending(t.root))
        self.assertFalse(t.rig.frames)
        self.accept.return_value = True
        p.submit_button.invoke()
        self.assertEqual(p.state, "archived", p.outcome)
        self.assertFalse(t.runner.record.marker.exists() or svc.pending(t.root))
        self.assertEqual(self.app.active, "recovery")
        self.assertFalse(self.app.resume_offer060 or self.app.reading060)
        self.assertFalse(p.action or p.choices or p.submit_button or p.reading)
        self.assertIn("回機台狀態確認", self.w.labels())
        self.assertEqual(t.runner.archive(t.run_id)["archiveState"], "incomplete")
        self.assertTrue(all(req[1] == 3 for _, req in t.rig.frames))
        for com, reg in (("COM4", 3), ("COM4", 7), ("COM5", 1)):
            self.assertGreaterEqual(t.rig.frames.count((com, modbus.read_request(128, reg, 2))), 2)

    def test_original_port_preserves_existing_review(self):
        p = self.after_return(current=2)
        self.assertEqual(p.choices, ("resolve",))
        self.assertTrue(p.consents)
        p.submit("archive_p0")
        self.accept.assert_not_called()

    def test_gate_entry_and_return_never_dispatch_without_explicit_recheck(self):
        self.after_return()
        t = self.t
        def click(caption):
            widgets = [self.w.root.nametowidget(path) for path, opts in self.w.options.items()
                       if opts.get("-text") == caption and opts.get("-command")]
            self.assertEqual(len(widgets), 1)
            widgets[0].invoke()
        self.app.back060()
        t.rig.frames.clear()
        click("核對上次復位結果  ›")
        p = self.app.page
        self.assertEqual(self.app.active, "recovery")
        self.assertFalse(t.rig.frames or p.choices)
        click("唯讀核對上次復位")
        self.assertTrue(t.rig.frames)
        self.accept.return_value = True
        click("封存中斷實驗")
        self.assertEqual(p.state, "archived", p.outcome)
        t.rig.frames.clear()
        click("回機台狀態確認")
        self.assertEqual(self.app.active, "gate")
        self.assertFalse(t.rig.frames or self.app.reading060 or self.app.resume_offer060)
        self.assertTrue(self.app.home_button060.instate(("disabled",)))
        self.assertTrue(self.app.continue_button060.instate(("disabled",)))

    def test_out_of_range_raw_sample_kept_separate_from_zero_after_reboot(self):
        p = self.after_return(anomaly=True)
        self.assertEqual(p.action, "archive_p0")
        self.assertIn("286", self.w.labels())
        self.assertNotIn("286 µL", self.w.labels())
        self.assertEqual((p.reading.position, p.reading.target), (0, 0))
        self.assertTrue(self.t.runner.record.marker.exists())
        self.accept.return_value = True
        p.submit_button.invoke()
        self.assertEqual(p.state, "archived", p.outcome)
        log = self.t.runner.archive(self.t.run_id)
        self.assertEqual(log["archiveState"], "incomplete")
        self.assertEqual(log["recoveryEvents"][1]["homeAnomaly"]["first"]["positionRaw"], 286)

    def test_missing_command_ack_prevents_p0_archive(self):
        p = self.after_return(ack=False)
        self.assertFalse(p.choices or p.action or p.submit_button)
        self.assertIn("P0 不可排液", self.w.labels())
        self.assertIn("無法核實", self.w.labels())
        self.assertIn("通訊診斷  ›", self.w.labels())
        self.assertTrue(svc.pending(self.t.root))

    def test_port_change_after_confirmation_retains_lock_and_shows_failure(self):
        p = self.after_return(original=3)
        self.assertEqual(p.action, "archive_p0")
        self.t.valve.update({1:3, 2:3})
        self.accept.return_value = True
        p.submit_button.invoke()
        self.assertEqual(p.state, "failed")
        self.assertIn("P3", self.w.labels())
        self.assertIn(p.outcome, self.w.labels())
        self.assertTrue(svc.pending(self.t.root) and self.t.runner.record.marker.exists())
        self.assertFalse(p.action or p.submit_button or p.reading)


class ArchivePanel(unittest.TestCase):
    synchronous = ui.RecoveryControls.synchronous
    tearDown = ui.RecoveryControls.tearDown

    def setUp(self):
        ui.RecoveryControls.setUp(self)
        self.locked.return_value = True
        self.sample = replace(self.sample, position=0, target=0, port=0)
        self.inspect.return_value = self.sample
        self.port = self.enterContext(patch.object(svc, "pending_home_port", return_value=2))
        self.notice = self.enterContext(patch.object(svc, "pending_home_notice", return_value="raw 286"))
        self.assess = self.enterContext(patch.object(p0_review062, "assess", return_value=(True, "ok")))
        self.close = self.enterContext(patch.object(p0_review062, "close", return_value="closed"))
        self.accept = self.enterContext(patch.object(rc_panel.messagebox, "askokcancel", return_value=False))

    def test_recheck_during_confirmation_never_uses_stale_approval(self):
        p = self.page
        p.retry.invoke()
        def changed(*a, **kw):
            self.assess.return_value = False, "proof changed"
            return True
        self.accept.side_effect = changed
        p.submit_button.invoke()
        self.assertEqual(p.state, "held")
        self.assertIn("proof changed", self.w.labels())
        self.assertFalse(p.choices or p.submit_button)
        self.close.assert_not_called()
        self.service.assert_not_called()
        p.retry.invoke()
        self.assertIn("proof changed", self.w.labels())
        self.assertFalse(p.choices or p.submit_button)

    def test_switching_page_invalidates_confirmation(self):
        p = self.page
        p.retry.invoke()
        def leave(*a, **kw):
            self.app.set_lang("en")
            return True
        self.accept.side_effect = leave
        p.submit_button.invoke()
        self.assertIsNot(self.app.page, p)
        self.close.assert_not_called()
        self.service.assert_not_called()

    def test_no_other_reading_unlocks_p0_or_falls_back_to_motion(self):
        p = self.page
        for change in (dict(position=1), dict(target=1), dict(motion=1), dict(alarm=1),
                       dict(kind="manual"), dict(x1=False), dict(port=3), dict(port=None)):
            with self.subTest(change=change):
                self.inspect.return_value = replace(self.sample, **change)
                p.retry.invoke()
                self.assertFalse(p.choices or p.submit_button or p.consents)
                p.submit("archive_p0")
        self.accept.assert_not_called()
        self.close.assert_not_called()
        self.service.assert_not_called()

    def test_english_archive_preserves_lock_when_close_unverified(self):
        self.app.set_lang("en")
        p = self.app.page
        p.retry.invoke()
        self.assertEqual(p.submit_button["text"], "Archive interrupted run")
        self.accept.return_value = True
        p.submit_button.invoke()
        self.assertIn("Power was not lost during motion", self.accept.call_args.args[1])
        self.assertIn("If unsure, cancel", self.accept.call_args.args[1])
        self.close.assert_called_once()
        self.assertIs(self.close.call_args.args[-1], self.sample)
        self.assertEqual(self.close.call_args.kwargs, dict(confirmed=True, zero_known=True,
            stopped_before_power_off=True, port_confirmed=True, allow_x1=True))
        self.assertEqual(p.state, "failed")
        self.assertIn("Archive not verified", self.w.labels())
        self.assertIn("raw 286", self.w.labels())
        self.assertFalse(p.choices or p.submit_button or p.reading)
        self.service.assert_not_called()

    def test_failed_check_and_gate_show_current_error_before_history(self):
        self.inspect.side_effect = ValueError("COM4 read failed")
        p = self.page
        p.retry.invoke()
        self.assertEqual(p.state, "failed")
        self.assertIn("COM4 read failed", self.w.labels())
        self.assertIn("P2", self.w.labels())
        self.assertIn("raw 286", self.w.labels())
        (self.folder / svc.PENDING).write_bytes(b"history")
        self.app.back060()
        self.app.reading060 = dict(port=0, target=0, position=0, time="10:20", moving=False,
                                   alarm=0, pending=True, can_reset=False)
        self.app.problem060 = "COM5 read failed"
        self.app.refresh()
        text = self.w.labels()
        self.assertIn("COM5 read failed", text)
        self.assertIn("上次 P2 強制復位", text)
        self.assertIn("目前閥回報 P0，不可排液", text)
        self.assertIn("核對上次復位結果", text)
        self.assertIn("raw 286", text)
        self.assertTrue(self.app.home_button060.instate(("disabled",)))
        self.assertTrue(self.app.continue_button060.instate(("disabled",)))
