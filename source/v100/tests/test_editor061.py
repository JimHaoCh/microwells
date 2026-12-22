"""Chip exchange, bilingual previews and explicit import on a mock station."""
from copy import deepcopy
import tkinter as tk
from tkinter import ttk
from unittest import TestCase
from unittest.mock import patch

from desktop import editor, model
from desktop.uitest import _widgets, _button
import test_ui036


def zh(zh, en):
    return zh


class ExchangeTemplate(TestCase):
    def test_chip_exchange_fixed_ports_even_if_records_reordered(self):
        p = model.default_project()
        p["ports"].reverse()
        title, steps = editor.examples(p, zh)[5]
        self.assertEqual(title, "晶片換液 · 注入、靜置、清洗")
        self.assertEqual([s["type"] for s in steps], ["infuse", "wait", "chip_rinse"])
        self.assertEqual([editor.describe(s, zh)[0] for s in steps],
                         ["P2 → P1", "停泵靜置", "P7 → P1"])
        self.assertEqual(steps[0]["flowUlMin"], 60)
        self.assertEqual(steps[0]["transitionUl"], 0)
        self.assertEqual(steps[1]["durationSec"], 120)
        self.assertEqual(steps[2]["flowUlMin"], 120)
        self.assertNotIn("wastePort", steps[2])
        self.assertEqual(editor.template_steps(steps), steps)
        draft = editor.import_steps(p, steps)
        self.assertEqual(model.parse(model.serialize(draft)), draft)
        plan = model.plan(draft)
        self.assertEqual((plan["totalSeconds"], plan["totalDoseUl"], plan["totalChipRinseUl"],
                          plan["totalWasteUl"]), (255, 50, 60, 0))
        self.assertEqual([a["portId"] for a in plan["actions"] if a["type"] == "dispense"], [1, 1])
        self.assertEqual([a["portId"] for a in plan["actions"] if a["type"] == "aspirate"], [2, 7])

    def test_incompatible_roles_never_redirect_exchange(self):
        for pid in (1, 2, 7, 8):
            with self.subTest(port=pid):
                p = model.default_project()
                # Even if a spare port takes over that role, the example cannot move.
                p["ports"][4]["role"] = p["ports"][pid-1]["role"]
                p["ports"][pid-1]["role"] = "unused"
                self.assertFalse(any(s["type"] == "chip_rinse"
                                     for _, steps in editor.examples(p, zh) for s in steps))

    def test_bypass_and_through_chip_cannot_be_interchanged(self):
        p = model.default_project()
        wash = editor.example(p, "wash", zh)
        rinse = editor.example(p, "chip_rinse", zh)
        self.assertNotEqual(editor.step_names(zh)["wash"], editor.step_names(zh)["chip_rinse"])
        self.assertEqual(editor.describe(wash, zh)[0], "P7 → P8")
        self.assertEqual(editor.describe(rinse, zh)[0], "P7 → P1")
        for bad in [dict(wash, type="chip_rinse"), dict(rinse, type="wash"),
                    dict(rinse, chipPort=8), dict(rinse, flowUlMin=100)]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                editor.import_steps(p, [bad])


class ExchangeDesktop(TestCase):
    setUp = test_ui036.OperatorTest.setUp
    tearDown = test_ui036.OperatorTest.tearDown

    def test_bilingual_exchange_preview_authorizes_no_motion(self):
        app = self.app
        app.go("protocol")
        with patch.object(app, "start", side_effect=AssertionError("No run during editing")):
            for lang in ("zh", "en"):
                app.set_lang(lang)
                app.commit(editor.blank_project(app.project, app.T))
                self.root.update()
                before = deepcopy(app.project)
                self.assertEqual(app.page.import_button.cget("style"), "Primary.TButton")
                previews = [b for b in _widgets(self.root) if isinstance(b, ttk.Button)
                            and b.cget("text") == app.T("預覽", "Preview")]
                previews[5].invoke()
                self.root.update()
                dialog = next(w for w in self.root.winfo_children() if isinstance(w, tk.Toplevel))
                menu = next(w for w in _widgets(dialog) if isinstance(w, ttk.Combobox))
                listing = next(w for w in _widgets(dialog) if isinstance(w, tk.Listbox))
                self.assertEqual(menu.current(), 5)
                lines = listing.get(0, "end")
                self.assertIn("P2 → P1", lines[0])
                self.assertIn("50 µL", lines[0])
                self.assertIn("60 µL/min", lines[0])
                self.assertIn("120 s", lines[1])
                self.assertIn("P7 → P1", lines[2])
                self.assertIn("60 µL", lines[2])
                note = " ".join(w.cget("text") for w in _widgets(dialog) if isinstance(w, tk.Label))
                self.assertIn("PF102", note)
                self.assertIn(app.T("晶片出口", "chip outlet"), note)
                self.assertEqual(app.project, before)
                _button(app, "匯入步驟", "Import steps").invoke()
                self.root.update()
                self.assertEqual(dict(app.project, steps=[]), before)
                self.assertEqual(app.page.review.cget("style"), "Primary.TButton")
                self.assertEqual(app.page.import_button.cget("style"), "TButton")
                self.assertEqual(app.page.edit_btn.cget("style"), "TButton")
                app.page.focus(2)
                self.root.update()
                self.assertIn(app.T("晶片出口", "chip outlet"), app.page.details.cget("text"))
                app.page.edit_btn.invoke()
                self.root.update()
                _button(app, "套用", "Apply").invoke()
                self.root.update()
                self.assertEqual(app.project["steps"][2]["type"], "chip_rinse")
                self.assertEqual(model.plan(app.project)["totalChipRinseUl"], 60)
                self.assertFalse(self.rig.frames)

    def test_chip_rinse_preview_under_capacity_cannot_import(self):
        app = self.app
        app.project["steps"] = []
        app.project["hardware"]["usableCapacityUl"] = 55
        app.go("protocol")
        self.root.update()
        app.page.templates(5)
        self.root.update()
        action = _button(app, "匯入步驟", "Import steps")
        self.assertTrue(action.instate(("disabled",)))
        action.invoke()
        self.assertEqual(app.project["steps"], [])
        self.assertFalse(self.rig.frames)
