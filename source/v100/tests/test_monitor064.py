"""Check both operator languages with controller snapshots and a Tcl recorder."""
from copy import deepcopy
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import modbus
from desktop import history, monitor
from test_headless050 import WidgetRecorder
from test_monitor063 import program, incident, zh, en


def report(state, samples):
    rows = [dict(raw=0, targetRaw=0, speed=2, motion=0, valvePort=1, valveTarget=1,
                 pumpAt=f"2026-12-18T07:42:31.{n}00+00:00", valveAt=f"2026-12-18T07:42:31.{n}50+00:00")
            for n in range(6, 6 + samples)]
    return dict(state=state, samples=samples, speed=2, port=1, time="2026-12-18T07:42:31.500+00:00",
                readings=rows, last=dict(rows[-1]) if rows else {}, elapsedMs=400, budgetMs=750)


def review(state="checking", samples=1):
    return dict(report(state, samples), raw=26844, stepId="delivery", strokeIndex=6,
                targetRaw=0, motion=0)


def checking():
    return dict(state="running", phase="delivery", motion="dispense", motionPort=1, valvePort=1,
                strokeIndex=6, stepId="delivery", requestedTargetUl=0, pumpMotion=1, pumpTargetUl=0,
                pumpPositionUl=0, pumpAgeSeconds=.05, valveAgeSeconds=.05, sleepProtected=True,
                pumpVerification="reviewing_zero", zeroReview=review())


def interrupted():
    s = dict(incident(), postStopReview=report("verified", 3))
    s["positionAnomaly"]["motion"] = 1
    return s


class ZeroDisplay(TestCase):
    def test_while_running_then_verified_and_next_stroke(self):
        s = checking()
        for samples in (0, 1, 2):
            s["zeroReview"] = review(samples=samples)
            self.assertIn(f"唯讀核對零點 {samples}/3", monitor._phase(zh, s))
            self.assertIn(f"{samples}/3", monitor._phase(en, s))
            self.assertNotIn("verified", monitor._phase(en, s))
        s.update(pumpVerification="verified", pumpMotion=0, zeroReview=review("verified", 3))
        self.assertIn("零點位置已核實 3/3", monitor._phase(zh, s))
        s.update(strokeIndex=7, pumpVerification="tracking")
        self.assertNotIn("3/3", monitor._phase(zh, s))
        for T, lang in ((zh, "zh"), (en, "en")):
            notice = monitor._diagnostics(T, lang, s, {})
            self.assertIn("26844", notice)
            self.assertIn("3/3", notice)
            self.assertNotIn("26844 µL", notice)

    def test_monitor_tick_never_sends_a_command_or_uses_a_stale_motion_arrow(self):
        serial = self.enterContext(patch.object(modbus, "_serial_factory", side_effect=AssertionError("serial I/O")))
        w = WidgetRecorder()
        self.addCleanup(w.root.destroy)
        s = checking()
        a = SimpleNamespace(root=w.root, project=program(), status=s, data={}, lang="zh", T=zh,
                            live=lambda: s, on_tick=lambda f: setattr(self, "tick", f), go=Mock(),
                            start=Mock(), stop=Mock(), confirm_step=Mock())
        ui = monitor.build(a, w.root)
        self.assertEqual(ui.direction, 0)
        self.assertEqual(s["pumpAgeSeconds"], .05)
        self.assertIn("1/3", ui.stage_label["text"])
        self.assertIn("不重送", w.labels())
        self.assertIn("26844", w.labels())
        self.assertEqual(ui.current_action["text"], "停止")
        s.update(state="completed", motion=None, zeroReview=review("verified", 3), pumpVerification="verified")
        self.tick()
        self.assertIn("零點位置已核實 3/3", w.labels())
        self.assertIn("實際液量仍須另行確認", w.labels())
        s.clear()
        s.update(interrupted())
        self.tick()
        self.assertIn("超出量程", ui.warning_label["text"])
        self.assertIn("STOP 後位置核對", ui.review_text["text"])
        self.assertNotIn("26844 µL", w.labels())
        self.assertEqual(ui.current_action["text"], "核對柱泵狀態")
        ui.current_action.invoke()
        a.go.assert_called_once_with("recovery")
        a.start.assert_not_called()
        a.stop.assert_not_called()
        a.confirm_step.assert_not_called()
        serial.assert_not_called()
        self.assertEqual(w.errors, [])

    def test_failed_review_is_not_overwritten_by_the_next_read_timeout(self):
        s = dict(interrupted(), zeroReview=review("failed", 2),
                 faultTransaction=dict(function=3, register=27, errorClass="NoResponse"))
        s["positionAnomaly"]["motion"] = 0
        heading, body = monitor._fault_text(zh, s, "zh", {})
        self.assertIn("超出量程", heading)
        self.assertIn("26844", body)
        self.assertIn("2/3", body)
        self.assertIn("未回覆", body)
        self.assertIn("異常當時回報停止（0）", body)
        self.assertLess(body.index("26844"), body.index("STOP 後位置核對"))

    def test_motion_and_position_readbacks_are_separate(self):
        s = interrupted()
        original = deepcopy(s)
        for T, lang, movement, position, caution in (
            (zh, "zh", "STOP 後運動回讀", "STOP 後位置核對", "人工核對"),
            (en, "en", "Post-STOP motion", "Post-STOP position", "manual review")):
            for body in (monitor._fault_text(T, s, lang, {})[1], monitor._diagnostics(T, lang, s, {})):
                self.assertIn("26844", body)
                self.assertIn(caution, body)
                self.assertIn("2/2", body.split(movement)[1].split(position)[0])
                self.assertIn("3/3", body.split(position)[1])
                self.assertNotIn("26844 µL", body)
        self.assertEqual(s, original)
        for state, samples in (("mismatch", 1), ("incomplete", 2), ("unavailable", 0)):
            s["postStopReview"] = report(state, samples)
            s["postStopReview"]["last"]["raw"] = 65535
            body = monitor._fault_text(zh, s, "zh", {})[1]
            self.assertIn(f"{samples}/3", body)
            self.assertNotIn("65535 µL", body)
            self.assertNotIn("位置已核實", body)

    def test_later_motion_or_unknown_code_overrides_two_earlier_stopped_flags(self):
        for value in (1, 2, 65535, "unknown", False, None, -1):
            s = interrupted()
            s["postStopReview"] = report("mismatch", 1)
            s["postStopReview"]["last"] = dict(raw=0, targetRaw=0, speed=2, motion=value)
            row = history._verified(dict(runId="run", summary=s, projectSnapshot={}, archiveState="incomplete"))
            for T, lang in ((zh, "zh"), (en, "en")):
                warning = (T("末筆仍回報運動", "shows motion") if value == 1 else
                           T("末筆運動值無法辨識", "motion value is unknown"))
                for text in ("\n".join(monitor._fault_text(T, s, lang, {})), monitor._stop_status(T, s),
                             monitor._diagnostics(T, lang, s, {}), history._review_notes(T, row)):
                    self.assertIn(warning, text.splitlines()[0])
                    self.assertIn(T("請立即檢查", "Check immediately"), text.splitlines()[0])
                    self.assertIn("2/2", text)
                    self.assertIn(T("僅為歷史紀錄", "Historical only"), text)
                    self.assertNotIn(T("柱泵回報停止", "Pump reports stopped"), text)
                    self.assertNotIn("65535 µL", text)
            history._apply_check(row, (dict(status="fault"), None, None))
            self.assertNotIn("postStopWarning", row)


class ArchivedDisplay(TestCase):
    def test_check_archive_button_displays_the_source_and_both_checks(self):
        self.enterContext(patch.object(modbus, "_serial_factory", side_effect=AssertionError("serial I/O")))
        self.enterContext(patch.object(history.ttk.Treeview, "selection", return_value=("0",)))
        self.enterContext(patch.object(history.ttk.Treeview, "get_children", return_value=("0",)))
        for T in (zh, en):
            w = WidgetRecorder()
            self.addCleanup(w.root.destroy)
            item = dict(runId="demo", projectSnapshot={}, summary=interrupted(), archiveState="complete")
            source = SimpleNamespace(archive=Mock(return_value=item))
            cached = history._summary(dict(runId="demo", state="fault", zeroReview=review("verified", 3)))
            app = SimpleNamespace(root=w.root, T=T, runner=source, error=Mock(),
                                  data={"history": [cached]}, io=lambda call, done: done(call()))
            history.build(app, w.root)
            self.assertIn(T("零點位置已核實", "Zero position verified"), w.labels())
            key = next(k for k, o in w.options.items() if o.get("-text") == T("核對封存", "Check archive"))
            w.root.nametowidget(key).invoke()
            app.error.assert_not_called()
            source.archive.assert_called_once_with("demo")
            self.assertEqual(w.errors, [])
            self.assertIn(T("原始值 26844", "raw 26844"), w.labels())
            self.assertIn(T("異常當時回報運動中", "Moving at the anomalous reading"), w.labels())
            self.assertIn(T("STOP 後運動回讀 2/2", "Post-STOP motion 2/2"), w.labels())
            self.assertIn(T("STOP 後位置核對 3/3", "Post-STOP position 3/3"), w.labels())
            self.assertNotIn(T("零點位置已核實", "Zero position verified"), w.labels())
            self.assertNotIn("26844 µL", w.labels())

    def test_recheck_replaces_cached_fields_without_altering_archive(self):
        s = interrupted()
        original = dict(runId="demo", projectSnapshot={}, summary=s, archiveState="complete")
        before = deepcopy(original)
        row = history._verified(original)
        self.assertEqual(row["status"], "fault")
        self.assertEqual(row["formal"], 199)
        self.assertEqual(row["positionAnomaly"]["raw"], 26844)
        self.assertEqual(row["postStopReview"]["last"]["raw"], 0)
        self.assertEqual(row["postStopReadback"]["samples"], 2)
        self.assertEqual(original, before)
        history._apply_check(row, (dict(status="fault"), None, None))
        for name in ("positionAnomaly", "postStopReview", "postStopReadback"):
            self.assertNotIn(name, row)

    def test_success_and_partial_records_cannot_certify_a_run(self):
        raw = dict(runId="old", projectSnapshot={}, archiveState="incomplete",
                   summary=dict(state="completed", zeroReview=review("verified", 3), formalVolumeUl=200))
        row = history._verified(raw)
        self.assertEqual(row["status"], "unknown")
        self.assertEqual(row["formal"], 200)
        self.assertEqual(row["zeroReview"]["raw"], 26844)
        self.assertNotIn("positionAnomaly", row)
        self.assertNotIn("zeroReview", history._summary(dict(raw, mode="simulation")))
        history._apply_check(row, (None, None, ValueError("missing archive")))
        self.assertNotIn("zeroReview", row)

    def test_invalid_or_contradictory_history_never_claims_success(self):
        for invalid in ("26844 µL", [], None, False, {}, 65536):
            s = interrupted()
            s["postStopReview"]["last"]["raw"] = invalid
            s["zeroReview"] = dict(review("verified", 3), raw=invalid)
            text = history._review_notes(zh, history._summary(s))
            self.assertNotIn("位置已核實", text)
            self.assertNotIn("µL", text)
        for name, value in (("samples", 2), ("state", []), ("samples", 3.0), ("last", None)):
            s = interrupted()
            s["postStopReview"][name] = value
            text = history._review_notes(zh, history._summary(s))
            self.assertNotIn("位置已核實", text)
