"""Focused protocol editor. Route, selection and controls use real Tcl callbacks.
The headless widget recorder tracks geometry management, not screen pixels.
"""
from copy import deepcopy
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
import tkinter as tk
from tkinter import ttk

from desktop import editor
import test_headless050 as headless


class FocusedProtocol(TestCase):
    def setUp(self):
        ui = headless.HardwareViews()
        ui.setUp()
        self.addCleanup(ui.doCleanups)
        self.addCleanup(ui.tearDown)
        self.widgets = ui.widgets
        self.widgets.tcl.createcommand("toplevel", self.widgets.make)
        self.widgets.tcl.createcommand("grab", lambda *args: "")
        self.app = ui.app()
        self.app.go("protocol")
        self.enterContext(patch.object(self.app,"start",side_effect=AssertionError("No run from an edit")))
        self.enterContext(patch.object(self.app,"io",side_effect=AssertionError("No serial operations from an edit")))

    @staticmethod
    def select(page, index):
        # The recorder does not implement Tk Treeview selection events.
        page.index = index
        page.select()

    def visible(self, start=None):
        for w in (start or self.app.inner).winfo_children():
            if w.winfo_manager():
                yield w
                yield from self.visible(w)

    def captions(self, start=None):
        return [w.cget("text") for w in self.visible(start) if isinstance(w,(tk.Label,ttk.Button))]

    def find(self, zh, en, start=None):
        caption = self.app.T(zh,en)
        buttons = [w for w in self.visible(start) if isinstance(w,ttk.Button) and w["text"]==caption]
        self.assertEqual(len(buttons),1,caption)
        return buttons[0]

    def test_default_focus_and_explicit_overview_bilingual(self):
        a = self.app
        for lang in ("zh","en"):
            a.set_lang(lang)
            p = a.page
            previous = deepcopy(a.project)
            texts = self.captions()
            self.assertIn(previous["name"],texts)
            self.assertNotIn(previous["experiment"]["id"],texts)
            self.assertIn("00:07:40",p.brief["text"])
            self.assertFalse(p.overview.winfo_manager())
            self.assertFalse(p.ops.winfo_manager())
            self.assertNotIn(a.T("複製","Duplicate"), texts)
            self.assertNotIn(a.T("插入休息","Insert rest"), texts)
            self.assertIn(a.T("編輯步驟參數","Edit parameters"), texts)
            self.assertEqual(str(p.review["style"]),"Primary.TButton")
            self.assertEqual(str(p.import_button["style"]),"TButton")
            self.assertFalse(any("200 µL" in t for t in texts))
            p.overview_btn.invoke()
            self.assertIn(p.canvas,list(self.visible()))
            self.assertTrue(any("200 µL" in t and "40 µL" in t and "100 µL" in t for t in self.captions()))
            p.overview_btn.invoke()
            self.assertNotIn(p.canvas,list(self.visible()))
            self.assertEqual(a.project,previous)
            self.assertEqual(a.undo_stack,[])

    def test_step_actions_follow_latest_selection_and_undo_in_both_languages(self):
        a = self.app
        for lang in ("zh","en"):
            a.set_lang(lang)
            previous = deepcopy(a.project)
            p = a.page
            self.select(p,0)
            p.more.invoke()
            self.assertTrue(self.find("上移","Move up").instate(("disabled",)))
            p.more.invoke()
            self.assertFalse(p.ops.winfo_manager())
            p.more.invoke()
            self.select(p,1)
            self.assertFalse(self.find("上移","Move up").instate(("disabled",)))
            self.assertTrue(any(t.startswith("P7") for t in self.captions(p.fields)))
            self.assertTrue(any(t.startswith("P8") for t in self.captions(p.fields)))
            self.find("複製","Duplicate").invoke()
            copied=deepcopy(a.project["steps"])
            self.assertEqual(len(copied),4)
            self.assertEqual(copied[2]["type"],"wash")
            self.assertNotEqual(copied[2]["id"],copied[1]["id"])
            self.assertEqual(a.page.index,2)
            a.page.more.invoke()
            self.find("下移","Move down").invoke()
            self.assertEqual(a.project["steps"][-1],copied[2])
            a.page.more.invoke()
            self.assertTrue(self.find("下移","Move down").instate(("disabled",)))
            a.undo()
            a.undo()
            self.assertEqual(a.project,previous)

    def test_actions_insert_rest_after_still_selected_step_only(self):
        a = self.app
        p = a.page
        p.more.invoke()
        self.select(p,1)
        self.find("插入休息","Insert rest").invoke()
        win, = [w for w in self.widgets.root.winfo_children() if isinstance(w,tk.Toplevel)]
        field, = [w for w in self.visible(win) if isinstance(w,ttk.Entry)]
        field.insert(0,"75")
        self.find("插入","Insert",win).invoke()
        self.assertEqual(a.project["steps"][2]["durationSec"],75)
        self.assertEqual(a.page.index,2)
        self.assertIn(a.T("不保證","does not guarantee"),a.page.details["text"])
        self.assertFalse(a.page.ops.winfo_manager())

    def test_timeline_follows_this_experiment_only(self):
        a = self.app
        p = a.page
        self.select(p,1)
        p.overview_btn.invoke()
        self.assertNotIn("timeline_experiment065",a.data)
        a.go("recovery")
        a.go("protocol")
        self.assertEqual(a.page.index,1)
        self.assertTrue(a.page.overview.winfo_manager())
        a.set_lang("en")
        self.assertTrue(a.page.overview.winfo_manager())
        updated = deepcopy(a.project)
        updated["experiment"] = editor.fresh_experiment()
        a.commit(updated)
        self.assertFalse(a.page.overview.winfo_manager())

    def test_narrow_selection_preserves_rate_and_time(self):
        p = self.app.page
        self.select(p,1)
        before = deepcopy(self.app.project)
        key = self.app.selected_step_id
        for logical,cols in ((420,4),(550,5),(640,6),(1320,6)):
            width = round(logical*editor.scale_of(p.tree))
            with self.subTest(width=width),patch.object(p.tree,"winfo_width",return_value=width):
                p.fit_headers()
                p.fit_selected(SimpleNamespace(width=width))
                self.assertEqual(p._columns,cols)
                info = " ".join(self.captions(p.fields))
                self.assertIn("P7",info)
                self.assertIn("P8",info)
                self.assertEqual("120 µL/min" in info,cols<5)
                self.assertEqual("00:01:40" in info,cols<6)
                self.assertEqual(self.app.selected_step_id,key)
                self.assertEqual(p.index,1)
                self.assertEqual(self.app.project,before)

    def test_chip_route_and_wait_warnings_stay_outside_disclosures(self):
        a = self.app
        for lang in ("zh","en"):
            a.set_lang(lang)
            preset = editor.examples(a.project,a.T)[5][1]
            a.commit(editor.import_steps(a.project,preset))
            p = a.page
            self.select(p,2)
            self.assertTrue(p.details.winfo_manager())
            self.assertIn(a.T("晶片出口","chip outlet"),p.details["text"])
            self.assertTrue(any(t.startswith("P1") for t in self.captions(p.fields)))
            self.select(p,1)
            self.assertIn(a.T("流路未密封","path stays open"),p.details["text"])
            self.assertFalse(p.overview.winfo_manager())
            self.assertFalse(p.ops.winfo_manager())

    def test_empty_draft_six_previews_and_no_selected_step(self):
        a = self.app
        for lang in ("zh","en"):
            a.set_lang(lang)
            a.commit(editor.blank_project(a.project,a.T))
            p = a.page
            self.assertEqual(self.captions().count(a.T("預覽","Preview")),6)
            self.assertEqual(p.import_button["style"],"Primary.TButton")
            self.assertTrue(p.review.instate(("disabled",)))
            self.assertFalse(p.inspector.winfo_manager())
            self.assertNotIn(p.tree,list(self.visible()))
            self.assertIsNone(p.overview_btn)

    def test_review_block_and_resume_banner_always_visible(self):
        a = self.app
        a.project["steps"][1]["aspirateFlowUlMin"] = 90
        a.resume_source060 = {"next_step":4}
        a.go("protocol")
        p = a.page
        self.select(p,1)
        text = " ".join(self.captions())
        self.assertIn(a.T("原流程第 4 步","original step 4"), text)
        self.assertIn(a.T("第 2 步流率","steps 2."),text)
        self.assertIn(a.T("進階參數","Advanced"),text)
        self.assertTrue(p.review.instate(("disabled",)))
        self.assertEqual(a.project["steps"][1]["aspirateFlowUlMin"],90)
        self.assertFalse(p.ops.winfo_manager())
        self.assertFalse(p.overview.winfo_manager())

    def test_distinct_draw_and_delivery_rates_survive_reflow(self):
        for lang in ("zh","en"):
            a=self.app
            a.set_lang(lang)
            p=a.page
            self.select(p,0)
            before=deepcopy(a.project)
            for logical in (420,550,1100):
                width=round(logical*editor.scale_of(p.tree))
                with patch.object(p.tree,"winfo_width",return_value=width):
                    p.fit_headers()
                    caption=" ".join(self.captions(p.fields))
                    self.assertIn(a.T("抽液 120", "Draw 120"),caption)
                    self.assertIn(a.T("排液 60 µL/min","Deliver 60 µL/min"),caption)
            self.assertEqual(before,a.project)
