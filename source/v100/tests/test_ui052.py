"""Bilingual Tcl controls, including real recovery logic over memory-only RTU."""
from dataclasses import replace
from unittest import TestCase
from unittest.mock import patch

import test_ui051 as ui
import test_waste052 as frames
from desktop import rc_panel, waste052 as waste


class RouteControls(TestCase):
    consent = ui.RecoveryControls.consent
    synchronous = ui.RecoveryControls.synchronous
    tearDown = ui.RecoveryControls.tearDown

    def setUp(self):
        ui.RecoveryControls.setUp(self)
        self.stage = self.enterContext(patch.object(waste, "stage", return_value=""))
        self.choices = self.enterContext(patch.object(waste, "choices", return_value=("p8_empty","p8_home")))
        self.perform = self.enterContext(patch.object(waste, "perform", return_value="P8 verified"))

    def test_bilingual_cancel_and_back_clear_all_consents(self):
        self.confirm.return_value = False
        for lang in ("zh", "en"):
            self.app.set_lang(lang)
            p, T = self.app.page, self.app.T
            p.recheck()
            self.assertEqual(tuple(p.selectors), ("p8_empty","p8_home"))
            self.assertIsNotNone(p.maintenance)
            self.assertIn(T("切至 P8 並排空", "Route to P8 and drain"), self.w.labels())
            self.assertIn(T("切至 P8 並強制復位", "Route to P8 and home"), self.w.labels())
            self.assertIn(T("固定 P1", "stay at P1"), self.w.labels())
            p.selectors["p8_empty"].invoke()
            self.assertIn(T("機械零點有效", "mechanical reference"), self.w.labels())
            self.consent(p)
            p._choose("", p.reading)
            p.selectors["p8_home"].invoke()
            self.assertNotIn(T("機械零點有效", "mechanical reference"), self.w.labels())
            self.assertIn(T("只切閥至 P8", "Valve only to P8"), p.submit_button["text"])
            for term in ("F12", "X1", T("不啟動幫浦", "No pump motion"), T("切換途中", "Transient"),
                         T("無壓", "unpressurized"), T("容量足夠", "ample capacity"),
                         T("未浸液", "above liquid"), T("已充液", "primed")):
                self.assertIn(term, self.w.labels())
            self.consent(p)
            p.submit_button.invoke()
            self.confirm.assert_called_once()
            self.assertEqual(self.confirm.call_args.kwargs["default"], rc_panel.messagebox.NO)
            self.assertIn("P1 → P8", self.confirm.call_args.args[1])
            self.assertIn("F12", self.confirm.call_args.args[1])
            self.assertFalse(p.arm())
            self.assertTrue(all(not item.get() for item in p.consents))
            self.confirm.reset_mock()
        self.perform.assert_not_called()
        self.service.assert_not_called()

    def test_mapping_removed_during_prompt_invalidates_choice(self):
        p = self.page
        p.recheck()
        p.selectors["p8_home"].invoke()
        self.consent()
        def change(*args, **kwargs):
            self.app.project["ports"][7]["role"] = "wash"
            return True
        self.confirm.side_effect = change
        p.submit_button.invoke()
        self.assertEqual(p.state, "held")
        p.recheck()
        self.assertFalse(p.selectors)
        p.maintenance.invoke()
        self.assertEqual(set(p.selectors), {"align", "home"})
        self.perform.assert_not_called()
        self.service.assert_not_called()

    def test_valve_and_pump_use_independent_project_snapshots(self):
        p = self.page
        def arrive(*args, **kw):
            self.assertTrue(all(kw[key] for key in ("confirmed", "pressure_clear", "waste_clear",
                                                     "primed", "zero_known", "allow_x1")))
            self.assertFalse(self.app.pump_active or self.app.homing051)
            self.assertIn("F12", self.w.labels())
            self.assertFalse(p.selectors)
            self.inspect.return_value = replace(self.sample, port=8, original_port=1)
            self.stage.return_value = "empty"
            self.opts.return_value = ("empty",)
            return "P8"
        self.perform.side_effect = arrive
        p.recheck()
        p.selectors["p8_empty"].invoke()
        self.consent()
        p.submit_button.invoke()
        self.perform.assert_called_once()
        self.service.assert_not_called()
        self.assertEqual(p.choices, ("empty",))
        self.assertFalse(p.consents)
        p.selectors["empty"].invoke()
        self.consent()
        p.submit_button.invoke()
        self.service.assert_called_once()
        self.assertEqual(self.service.call_args.kwargs["waste_port"], 8)
        first, second = [fn.call_args.kwargs["project"] for fn in (self.perform, self.service)]
        self.assertEqual(first, self.app.project)
        self.assertEqual(second, self.app.project)
        self.assertIsNot(first["ports"], self.app.project["ports"])
        self.assertIsNot(second["ports"], self.app.project["ports"])
        self.assertIsNot(first["ports"], second["ports"])

    def test_no_other_actions_after_arrival_or_on_ambiguous_options(self):
        p = self.page
        self.inspect.return_value = replace(self.sample, port=8, original_port=1, can_unlock=True)
        self.stage.return_value = "empty"
        with patch.object(rc_panel.rc_steps, "stage", side_effect=AssertionError("legacy path")):
            for options in (("empty","home"), ("home",), ("align","empty"), (), ("resolve",)):
                self.opts.return_value = options
                p.recheck()
                self.assertFalse(p.choices)
                self.assertIsNone(p.submit_button)
            self.opts.return_value = ("align",)
            p.recheck()
            self.assertEqual(p.choices, ("align",))
            self.assertIn("須先取消未完成行程", self.w.labels())
        self.service.assert_not_called()
        self.perform.assert_not_called()


class RouteIntegration(TestCase):
    fixture = frames.WasteRoute
    setUp = ui.RecoveryIntegration.setUp
    prepare = ui.RecoveryIntegration.prepare
    click = ui.RecoveryIntegration.click
    consent = ui.RecoveryControls.consent

    def test_113_114_at_p1_valve_then_drain_then_verify(self):
        t = self.t
        t.incident()
        p = self.prepare()
        self.assertEqual(tuple(p.selectors), ("p8_empty","p8_home"))
        self.assertIsNotNone(p.maintenance)
        self.click("p8_empty")
        self.assertEqual(t.rig.writes, [frames.P8])
        self.assertEqual((p.reading.port,p.reading.position,p.reading.target), (8,113,114))
        self.assertEqual(p.choices, ("empty",))
        self.assertFalse(p.consents)
        self.assertNotIn("固定 P1", self.w.labels())
        p.submit("empty")
        self.assertEqual(t.rig.writes, [frames.P8])
        p.selectors["empty"].invoke()
        self.assertIn("60 µL/min", self.w.labels())
        self.assertIn("舊目標 114 µL", self.w.labels())
        self.assertIn("已現場核實閥停在 P8", self.w.labels())
        self.click("empty")
        self.assertEqual(t.rig.writes, [frames.P8,frames.EMPTY])
        self.assertEqual(p.choices, ("resolve",))
        self.assertIn("114 µL", self.confirm.call_args.args[1])
        self.assertTrue(t.runner.record.marker.exists())
        self.click("resolve")
        self.assertFalse(t.runner.record.marker.exists())
        self.assertFalse(self.app.status["recoveryRequired"])
        self.assertEqual(t.rig.writes,[frames.P8,frames.EMPTY])
        self.assertEqual(self.confirm.call_count, 3)

    def test_manual_home_at_p8_requires_own_confirmation_and_mapping(self):
        t = self.t
        t.manual()
        p = self.prepare()
        self.click("p8_home")
        self.assertEqual(t.rig.writes, [frames.P8])
        self.assertEqual(p.choices, ("home",))
        self.assertFalse(p.consents)
        with patch.dict(self.app.project["ports"][7], role="wash"):
            p.recheck()
            self.assertFalse(p.choices)
            self.assertIn("先核對廢液孔", self.w.labels())
        p.recheck()
        p.selectors["home"].invoke()
        self.assertIn("無法停止復位", self.w.labels())
        self.assertIn("已現場核實閥停在 P8", self.w.labels())
        self.assertNotIn("P1 仍接晶片", self.w.labels())
        self.assertEqual(t.rig.writes, [frames.P8])
        self.click("home")
        self.assertEqual(p.choices, ("resolve",))
        self.assertTrue(t.stroke.exists())
        self.click("resolve")
        self.assertFalse(t.stroke.exists())
        self.assertEqual(t.rig.writes,[frames.P8,frames.HOME])

    def check_align_before_empty(self, target, speed):
        t = self.t
        t.pump.update({4:target,7:speed})
        t.incident()
        p = self.prepare()
        self.assertIn("須先取消未完成行程並核對", self.w.labels())
        self.click("p8_empty")
        self.assertEqual(t.rig.writes, [frames.P8])
        self.assertEqual(p.choices, ("align",))
        self.assertIn("須先取消未完成行程", self.w.labels())
        self.click("align")
        expected = [frames.P8, ("COM4", ui.modbus.write_request(128,4,113))]
        self.assertEqual(p.choices, ("resolve",))
        self.assertEqual(t.rig.writes, expected)
        self.click("resolve")
        self.assertEqual(t.rig.writes, expected)
        self.assertEqual(p.choices, ("empty",))
        self.assertTrue(t.runner.record.marker.exists())
        self.click("empty")
        if speed == 2:
            expected.append(("COM4", ui.modbus.write_request(128,7,1)))
        expected.append(frames.EMPTY)
        self.assertEqual(t.rig.writes, expected)
        self.click("resolve")
        self.assertEqual(t.rig.writes, expected)
        self.assertFalse(t.runner.record.marker.exists())
        self.assertEqual(self.confirm.call_count, 5)

    def test_speed_two_requires_align_and_review_before_speed_change(self):
        self.check_align_before_empty(114, 2)

    def test_old_zero_target_requires_align_and_review_before_empty(self):
        self.check_align_before_empty(0, 1)

    def restart_before_close(self, manual):
        t = self.t
        start = t.manual() if manual else t.incident()
        self.addCleanup(t.runner.shutdown)
        t.route("p8_home", start)
        t.act("home", t.read())
        with patch.object(rc_panel.svc, "_finish", side_effect=OSError("archive interrupted")):
            with self.assertRaisesRegex(OSError, "archive interrupted"):
                t.resolve()
        self.assertFalse(rc_panel.svc.pending(t.root))
        self.assertEqual(t.rig.writes, [frames.P8, frames.HOME])
        t.rig.frames.clear()
        t.restart()
        p = self.prepare()
        self.assertTrue(waste.completed(t.root, p.reading))
        self.assertEqual(p.choices, ("close_waste",) if manual else ("unlock",))
        self.assertIn("原行程待結案", self.w.labels())
        self.assertIn("已現場核實閥停在 P8", self.w.labels())
        self.assertFalse(p.arm())
        return p

    def test_restart_after_review_offers_only_read_only_run_unlock(self):
        p = self.restart_before_close(False)
        self.assertTrue(self.t.runner.record.marker.exists())
        self.consent(p)
        p.submit_button.invoke()
        self.assertEqual(p.state, "released", p.outcome)
        self.assertFalse(self.t.runner.record.marker.exists())
        self.assertFalse(self.t.rig.writes)
        self.assertFalse(self.w.errors)

    def test_restart_after_review_offers_only_read_only_manual_archive(self):
        p = self.restart_before_close(True)
        self.assertTrue(self.t.stroke.exists())
        self.consent(p)
        p.submit_button.invoke()
        self.assertEqual(p.state, "released", p.outcome)
        self.assertFalse(self.t.stroke.exists())
        self.assertFalse(self.t.rig.writes)
        self.assertFalse(self.w.errors)

    def test_removing_proof_on_archive_dispatch_leaves_original_marker(self):
        p = self.restart_before_close(True)
        self.consent(p)
        with patch.object(waste, "completed", side_effect=[True, False]):
            p.submit_button.invoke()
        self.assertEqual(p.state, "failed", p.outcome)
        self.assertTrue(self.t.stroke.exists())
        self.assertFalse(self.t.rig.writes)
        self.assertFalse(self.w.errors)

    def interrupt_switch(self, reply):
        t = self.t
        t.incident()
        p = self.prepare()
        t.rig.write_reply = reply
        p.selectors["p8_home"].invoke()
        self.consent(p)
        p.submit_button.invoke()
        self.assertEqual(p.state, "failed")
        self.assertIn("F12", self.w.labels())
        self.assertFalse(p.choices)
        self.assertTrue(t.runner.record.marker.exists())
        self.assertEqual(t.rig.writes,[frames.P8])
        p.retry.invoke()
        self.assertEqual(p.state,"ready",p.outcome)
        self.assertFalse(self.w.errors)
        return p

    def test_missing_echo_at_p8_allows_readonly_review_without_repeat(self):
        p = self.interrupt_switch(lambda frame: b"")
        self.assertEqual(p.choices, ("p8_review",))
        self.assertIn("已現場核實閥停在 P8", self.w.labels())
        self.click("p8_review")
        self.assertEqual(p.choices, ("home",))
        self.assertFalse(p.consents)
        self.assertEqual(self.t.rig.writes,[frames.P8])

    def test_f12_after_transmission_old_port_has_no_retry(self):
        def stop(frame):
            self.app.stop()
            self.t.valve.update({1:1,2:1})
            return frame
        p = self.interrupt_switch(stop)
        self.assertFalse(p.choices)
        self.assertIn("請勿重送", self.w.labels())
        self.assertIsNone(p.submit_button)
        p.recheck()
        p.submit("p8_home")
        self.assertEqual(self.t.rig.writes,[frames.P8])
