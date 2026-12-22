"""Insert rest through the Tcl editor; exercise the unchanged wait path on RAM ports."""
from copy import deepcopy
import tkinter as tk
from tkinter import ttk
from unittest import TestCase
from unittest.mock import patch

from desktop import VERSION, editor, model
import test_auto036 as auto
import test_headless050 as headless


class Rest(TestCase):
    def setUp(self):
        ui = headless.HardwareViews()
        ui.setUp()
        self.addCleanup(ui.doCleanups)
        self.addCleanup(ui.tearDown)
        self.widget = ui.widgets
        self.widget.tcl.createcommand("toplevel", self.widget.make)
        self.widget.tcl.createcommand("grab", lambda *args: "")
        self.alert = ui.alert
        self.app = app = ui.app()
        app.go("protocol")
        self.enterContext(patch.object(app, "start", side_effect=AssertionError("Editing cannot start a run")))

    def button(self, zh, en):
        matches = [self.widget.root.nametowidget(path) for path, opts in self.widget.options.items()
                   if opts.get("-text") == self.app.T(zh, en) and opts.get("-command")]
        self.assertEqual(len(matches), 1)
        return matches[0]

    def prompt(self, row=0):
        page = self.app.page
        page.index = row
        page.select()
        self.button("插入休息", "Insert rest").invoke()
        dialog, = [w for w in self.widget.root.winfo_children() if isinstance(w, tk.Toplevel)]
        entry, = [w for w in dialog.winfo_children() if isinstance(w, ttk.Entry)]
        self.assertEqual(entry.get(), "")
        return entry

    def insert(self, row, seconds):
        self.prompt(row).insert(0, str(seconds))
        self.button("插入", "Insert").invoke()
        self.assertEqual(self.widget.errors, [])
        return self.app.project["steps"][row+1]

    def test_cancel_and_close_leave_no_draft_or_undo_entry(self):
        before = deepcopy(self.app.project)
        for lang in ("zh", "en"):
            self.app.set_lang(lang)
            entry = self.prompt(1)
            self.assertIn(self.app.T("第 2 步完成後休息", "Rest after step 2"), self.widget.labels())
            self.assertIn(self.app.T("無法保證馬達降溫", "does not guarantee motor cooling"), self.widget.labels())
            self.assertIn("P7 → P8", self.widget.labels())
            entry.insert(0, "25")
            self.button("取消", "Cancel").invoke()
            self.prompt().master.destroy()
            self.assertEqual(self.app.project, before)
            self.assertFalse(self.app.undo_stack)
        self.alert.assert_not_called()

    def test_invalid_duration_cannot_commit(self):
        before = deepcopy(self.app.project)
        entry = self.prompt()
        for bad in ("", "0", "-1", "inf", "NaN", "1e999", "604800.01", "1e-999", "2 s"):
            with self.subTest(value=bad):
                self.alert.reset_mock()
                entry.delete(0, "end")
                entry.insert(0, bad)
                self.button("插入", "Insert").invoke()
                self.alert.assert_called_once()
                self.assertEqual(self.app.project, before)
                self.assertFalse(self.app.undo_stack)
        self.button("取消", "Cancel").invoke()

    def test_bilingual_exact_duration_roundtrip_and_undo(self):
        app = self.app
        for lang, duration in (("zh", 12.25), ("en", 604800)):
            app.set_lang(lang)
            before = deepcopy(app.project)
            rest = self.insert(1, duration)
            self.assertEqual(rest, dict(type="wait", id=app.selected_step_id,
                                        label=app.T("幫浦休息", "Pump rest"), durationSec=duration))
            self.assertEqual(app.page.index, 2)
            result = deepcopy(app.project)
            self.assertEqual(model.parse(model.serialize(result)), result)
            self.assertEqual(editor.template_steps(result["steps"]), result["steps"])
            self.assertEqual(model.plan(result)["totalSeconds"], model.plan(before)["totalSeconds"]+duration)
            self.assertEqual(app.page.durations[rest["id"]], duration)
            self.assertEqual(result["steps"].pop(2), rest)
            self.assertEqual(result, before)
            app.undo()
            self.assertEqual(app.project, before)
            app.redo()
            self.assertEqual(app.project["steps"][2], rest)
            app.undo()
        self.alert.assert_not_called()

    def test_all_six_examples_unchanged_rest_follows_complete_cycles(self):
        app = self.app
        presets = editor.examples(app.project, app.T)
        original = deepcopy(presets)
        self.assertEqual(len(presets), 6)
        for _, steps in presets:
            draft = editor.import_steps(app.project, steps)
            if draft["steps"][-1]["type"] in ("wash", "chip_rinse"):
                draft["steps"][-1]["cycles"] = 3
            self.assertTrue(app.commit(draft))
            before = model.plan(draft)
            rest = self.insert(len(steps)-1, 30)
            self.assertEqual(app.project["steps"][:-1], draft["steps"])
            after = model.plan(app.project)
            self.assertEqual([a["type"] for a in after["actions"]],
                             [a["type"] for a in before["actions"]] + ["wait"])
            self.assertEqual(after["actions"][-1]["stepId"], rest["id"])
            self.assertEqual(after["totalSeconds"], before["totalSeconds"] + 30)
        self.assertEqual(presets, original)
        self.alert.assert_not_called()

    def test_empty_full_and_active_drafts_cannot_insert(self):
        app = self.app
        for count in (0, 500):
            p = deepcopy(app.project)
            p["steps"] = [editor.example(p, "wait", app.T) for _ in range(count)]
            self.assertTrue(app.commit(p))
            self.assertTrue(app.page.rest_btn.instate(("disabled",)))
            app.page.insert_rest()
            self.assertEqual(len(app.project["steps"]), count)
            app.undo()
        with patch.object(app, "busy", return_value=True):
            app.page.rest_btn.invoke()
        self.assertNotIn("休息時間（秒）", self.widget.labels())
        self.assertFalse(app.undo_stack)

    def test_stale_selection_or_activity_during_prompt_rejects_save(self):
        app = self.app
        before = deepcopy(app.project)
        for busy in (True, False):
            entry = self.prompt()
            entry.insert(0, "60")
            if not busy:
                app.page.index = 1
            with patch.object(app, "busy", return_value=busy):
                self.button("插入", "Insert").invoke()
            self.assertEqual(before, app.project)
            self.assertFalse(app.undo_stack)
        self.assertEqual(self.alert.call_count, 2)

    def run_rest(self, mode):
        rest = self.insert(0, 3.5)
        flow = auto.LinkedFlow()
        flow.setUp()
        self.addCleanup(flow.doCleanups)
        self.addCleanup(flow.tearDown)
        flow.runner.app_version = VERSION
        flow.project["steps"] += [rest, editor.example(flow.project, "wash", self.app.T)]
        ticks, reads = [], []

        def tick(seconds):
            if flow.runner.snapshot()["stepId"] == rest["id"]:
                ticks.append(seconds)
                if mode == "stop":
                    flow.runner.stop()
                if mode == "drift":
                    flow.pump[3] = 1
            flow.advance(seconds)
        def observe(port, reg, frame, reply):
            if flow.runner.status.get("stepId") == rest["id"]:
                reads.append((port, frame[1]))
            return reply
        flow.runner.wait = tick
        flow.rig.filter = observe
        state = flow.execute(state={"ok":"completed", "stop":"stopped", "drift":"fault"}[mode])
        self.assertTrue(ticks)
        if mode == "ok":
            self.assertAlmostEqual(sum(ticks), 3.5)
            self.assertEqual(set(reads), {("COM4", 3), ("COM5", 3)})
            self.assertEqual([v for p, r, v in flow.commands if p == "COM5"], [2, 1, 7, 8])
        else:
            self.assertTrue(state["recoveryRequired"])
            self.assertNotIn(("COM5", 2, 7), flow.commands)

    def test_wait_checks_both_devices_without_writing(self):
        self.run_rest("ok")

    def test_operator_stop_during_rest_blocks_next_move(self):
        self.run_rest("stop")

    def test_position_change_during_rest_blocks_next_move(self):
        self.run_rest("drift")
