"""Import guardrails and isolated panel behavior for 0.6.0. Never use real ports."""
from copy import deepcopy
from tkinter import Toplevel, Label, ttk
from unittest import TestCase
from unittest.mock import patch

from desktop import editor, model
from desktop.uitest import _widgets, _button
import test_ui036


def zh(zh, en):
    return zh


def en(zh, en):
    return en


class TemplateImport(TestCase):
    def test_new_blank_preserves_connection_and_operator(self):
        source = model.default_project()
        source["experiment"].update(operator="王小明", chipId="A", notes="example")
        source["hardware"]["pump"]["port"] = "COM4"
        source["hardware"]["tubing"] = model.default_tubing()
        source["inventory"] = {}
        old = deepcopy(source)
        result = editor.blank_project(source, zh)
        model.validate(result, allow_empty=True)
        self.assertFalse(result["steps"])
        self.assertNotIn("inventory", result)
        self.assertEqual(result["hardware"], source["hardware"])
        self.assertEqual(result["ports"], source["ports"])
        self.assertNotEqual(result["experiment"]["id"], source["experiment"]["id"])
        self.assertEqual(result["experiment"]["operator"], "王小明")
        self.assertFalse(result["experiment"]["chipId"] or result["experiment"]["notes"])
        result["ports"][0]["name"] = "new"
        self.assertEqual(old, source)

    def test_six_examples_only_change_steps(self):
        for T in (zh, en):
            source = model.default_project()
            source["ports"][1]["name"] = "Buffer A"
            source["experiment"]["operator"] = "QC"
            source["hardware"]["tubing"] = model.default_tubing()
            old = deepcopy(source)
            choices = editor.examples(source, T)
            self.assertEqual([len(row[1]) for row in choices], [1, 1, 3, 4, 5, 3])
            for title, steps in choices:
                with self.subTest(title=title):
                    steps[0]["hardware"] = {"pump": {"port": "COM32"}}
                    draft = editor.import_steps(source, steps)
                    self.assertEqual(dict(draft, steps=old["steps"]), old)
                    self.assertFalse(set(s["id"] for s in steps) & set(s["id"] for s in draft["steps"]))
                    self.assertNotIn("hardware", draft["steps"][0])
                    self.assertFalse(model.unsupported_rate_steps(draft))
                    self.assertGreater(model.plan(draft)["totalSeconds"], 0)
            self.assertEqual(old, source)

    def test_bad_roles_and_capacity_rejected_without_mutation(self):
        source = editor.blank_project(model.default_project(), zh)
        source["ports"][6]["role"] = "unused"
        old = deepcopy(source)
        with self.assertRaises(ValueError):
            editor.import_steps(source, editor.examples(source, zh)[1][1])
        self.assertEqual(old, source)
        source["hardware"]["usableCapacityUl"] = 75
        with self.assertRaises(ValueError):
            editor.import_steps(source, editor.examples(source, zh)[0][1])
        self.assertEqual(source["steps"], [])


class EditorDesktop(TestCase):
    setUp = test_ui036.OperatorTest.setUp
    tearDown = test_ui036.OperatorTest.tearDown
    wait = test_ui036.OperatorTest.wait
    commands = test_ui036.OperatorTest.commands

    def test_bilingual_preview_then_import_does_not_run(self):
        app = self.app
        app.project["experiment"]["operator"] = "QC"
        app.go("protocol")
        self.root.update()
        with patch.object(app, "start", side_effect=AssertionError("no automatic run")):
            for lang in ("zh", "en"):
                app.set_lang(lang)
                self.root.update()
                _button(app, "空白新實驗", "New blank experiment").invoke()
                self.root.update()
                self.assertEqual(app.project["steps"], [])
                self.assertTrue(app.page.review.instate(("disabled",)))
                blank = deepcopy(app.project)
                previews = [b for b in _widgets(self.root) if isinstance(b, ttk.Button)
                            and b.cget("text") == app.T("預覽", "Preview")]
                self.assertEqual(len(previews), 6)
                previews[4].invoke()
                self.root.update()
                dialog = next(t for t in self.root.winfo_children() if isinstance(t, Toplevel))
                menu = next(c for c in _widgets(dialog) if isinstance(c, ttk.Combobox))
                self.assertEqual(menu.current(), 4)
                self.assertEqual(blank, app.project)
                _button(app, "匯入步驟", "Import steps").invoke()
                self.root.update()
                self.assertEqual(len(app.project["steps"]), 5)
                self.assertEqual(dict(app.project, steps=[]), blank)
                self.assertTrue(app.page.review.instate(("!disabled",)))
                self.assertFalse(self.rig.frames)
                current = deepcopy(app.project)
                self.ask.return_value = False
                app.page.import_button.invoke()
                self.root.update()
                _button(app, "匯入步驟", "Import steps").invoke()
                self.root.update()
                self.assertEqual(app.project, current)
                self.assertFalse(self.rig.frames)
                _button(app, "關閉", "Close").invoke()
                self.ask.return_value = True

    def test_checked_step_banner_and_no_implicit_motion(self):
        app = self.app
        app.resume_source060 = {"next_step": 4}
        for lang in ("zh", "en"):
            app.set_lang(lang)
            app.go("protocol")
            self.root.update()
            labels = [w.cget("text") for w in _widgets(app.inner) if isinstance(w, Label)]
            self.assertTrue(any(app.T("原流程第 4 步", "original step 4") in s for s in labels))
            self.assertTrue(any(app.T("實機前核對", "Hardware review") in s and
                                app.T("啟動實機", "Start hardware") in s for s in labels))
            self.assertFalse(self.rig.frames)

    def test_review_before_naming_never_unlocks_manual_writes(self):
        app = self.app
        app.page060("check", "manual")
        self.root.update()
        p = app.page
        p.verify.invoke()
        self.wait()
        self.assertIsNotNone(p.check)
        p.amount.set("5")
        p.dial.choose(1)
        self.assertTrue(p.draw.instate(("disabled",)) and p.switch.instate(("disabled",)))
        p.move("aspirate")
        p.switch.invoke()
        self.assertFalse(self.commands)

    def test_locked_single_pump_no_valve_widgets_or_packets(self):
        app = self.app
        app.pump_only060 = True
        app.project["hardware"]["valve"]["port"] = ""
        app.page060("single", "manual")
        self.root.update()
        p = app.page
        self.assertTrue(p.standalone)
        self.assertIsNone(p.mode)
        self.assertFalse(hasattr(p, "switch") or hasattr(p, "dial"))
        _button(app, "進階診斷", "Diagnostics").invoke()
        self.root.update()
        captions = [w.cget("text") for w in _widgets(app.inner) if isinstance(w, ttk.Button)]
        self.assertFalse(set(captions) & {"讀取閥", "核對兩台設備", "切換一次", "管路排氣", "檢查與復原", "設備設定"})
        app.resume_source060 = {"next_step": 2}
        p.verify.invoke()
        self.wait()
        self.assertTrue(p.check.standalone)
        self.assertIsNotNone(app.resume_source060)
        p.amount.set("2")
        self.ask.return_value = False
        p.draw.invoke()
        self.assertFalse(self.commands)
        self.assertIsNotNone(app.resume_source060)
        self.ask.return_value = True
        p.draw.invoke()
        self.assertTrue(p.stop.instate(("!disabled",)))
        self.wait()
        self.assertTrue(p.stop.instate(("disabled",)))
        self.assertIsNone(app.resume_source060)
        self.assertEqual(self.commands, [("COM4",7,1), ("COM4",4,2)])
        self.assertEqual({port for port, frame in self.rig.frames}, {"COM4"})
