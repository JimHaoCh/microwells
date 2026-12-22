"""The one-stroke calculator is deliberately separate from hardware settings."""
from copy import deepcopy
from unittest import TestCase
import tkinter as tk
from tkinter import ttk

from desktop import model, ratepreview068 as preview
import test_editor067 as fixture


class Calculations(TestCase):
    def test_table(self):
        self.assertEqual(preview.RATES, tuple(range(60,121,5)))
        for v in range(1,251):
            for q in preview.RATES:
                p = preview.calculate(v,q)
                self.assertEqual(p.steps, 10*v)
                self.assertAlmostEqual(p.steps_s * 6, q)
                self.assertAlmostEqual(p.seconds * q, 60*v)
                if q in (60,120) or v == 1:
                    self.assertIsNone(p.average)
                    self.assertIsNone(p.slow_ul)
                    self.assertIsNone(p.fast_ul)
                    continue
                self.assertTrue(0 < p.slow_ul < v)
                self.assertEqual(p.slow_ul+p.fast_ul, v)
                self.assertEqual(p.moving_s, p.slow_ul + p.fast_ul/2)
                self.assertAlmostEqual(p.average, 60*v/p.moving_s)
                best = min(abs(q-120*v/(v+x)) for x in range(1,v))
                self.assertAlmostEqual(abs(p.average-q), best)

    def test_known_cases(self):
        p = preview.calculate(250,90)
        self.assertEqual((p.steps,p.steps_s), (2500,15))
        self.assertAlmostEqual(p.seconds, 166.6666666667)
        self.assertEqual((p.slow_ul,p.fast_ul,p.moving_s), (83,167,166.5))
        self.assertAlmostEqual(p.average, 90.0900900901)
        self.assertAlmostEqual(preview.calculate(250,65).steps_s, 10+5/6)
        self.assertEqual(preview.calculate(250,60).seconds,250)
        self.assertEqual(preview.calculate(250,120).seconds,125)

    def test_ranges_and_types(self):
        for v in (None, True, -1, 0, 1.5, 251, "250"):
            with self.assertRaises(ValueError):
                preview.calculate(v,90)
        for q in (False, -5, 0, 55, 59, 61, 90.5, 121, 125, "65"):
            with self.assertRaises(ValueError):
                preview.calculate(250,q)
        for s in ("+90", "1e1", "1/2", "90.1", "9"*5000):
            self.assertIsNone(preview._parse(s))

    def test_approved_rates_unchanged(self):
        self.assertEqual(tuple(model.rates_for(model.default_project())), (60,120))
        for q in preview.RATES[1:-1]:
            project = model.default_project()
            project["steps"][0]["aspirateFlowUlMin"] = q
            self.assertIn(1,model.unsupported_rate_steps(project))


class Dialog(TestCase):
    def setUp(self):
        self.f = fixture.ProtocolDialog("test_picker_and_edit_previews_zh_en")
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.addCleanup(self.f.tearDown)
        self.app, self.click = self.f.app, self.f.click
        self.tcl = self.f.tcl

    def load(self):
        self.click("流率換算預覽", "Rate calculator")
        [self.win] = [w for w in self.f.window().winfo_children() if isinstance(w,tk.Toplevel)]
        entry, combo = [w for w in fixture.descendants(self.win) if isinstance(w,ttk.Entry)]
        self.assertEqual(tuple(map(int,self.tcl.splitlist(combo["values"]))),preview.RATES)
        self.assertEqual(combo["state"], "readonly")
        return entry["textvariable"], combo["textvariable"]

    def labels(self):
        return " ".join(w["text"] for w in fixture.descendants(self.win) if isinstance(w,tk.Label))

    def test_open_from_all_fluid_steps_preserves_hardware_choices(self):
        for language in ("zh","en"):
            self.app.set_lang(language)
            for kind in ("infuse","wash","chip_rinse"):
                before = deepcopy(self.app.project)
                self.app.page.edit(kind)
                r = self.f.rates()
                saved = [w.get() for w in r]
                vol, target = self.load()
                self.assertEqual(int(self.tcl.getvar(vol)), {"infuse":120,"wash":100,"chip_rinse":60}[kind])
                self.assertEqual(int(self.tcl.getvar(target)),90)
                self.tcl.setvar(vol,"250")
                self.assertIn("166.667", self.labels())
                self.assertIn("90.09", self.labels())
                self.assertIn(self.app.T("途中會停流", "Interrupted flow"),self.labels())
                for q in preview.RATES:
                    self.tcl.setvar(target,str(q))
                    self.assertIn(f"250 µL  ·  {q} µL/min",self.labels())
                self.click("關閉預覽","Close preview")
                self.assertEqual([w.get() for w in r],saved)
                self.click("取消","Cancel")
                self.assertEqual(self.app.project,before)
        self.f.warning.assert_not_called()

    def test_empty_bad_or_out_of_bounds_clears_old_estimate(self):
        self.app.page.edit("wash")
        vol, rate = self.load()
        self.assertIn("1,000", self.labels())
        for s in ("0", "251", "1.5", ""):
            self.tcl.setvar(vol,s)
            self.assertNotIn("1,000",self.labels())
            self.assertIn("250 µL", self.labels())
        self.tcl.setvar(vol,"1")
        self.assertIn(self.app.T("無法拆成","cannot form"),self.labels())
        self.tcl.setvar(rate, "75")
        self.assertIn("0.800",self.labels())
        self.click("關閉預覽","Close preview")
        self.click("取消","Cancel")

    def test_advanced_does_not_copy_calculation_back_on_apply(self):
        self.app.page.edit("chip_rinse")
        draw, out = self.f.advanced()
        draw.set("60")
        out.set("120")
        vol, rate = self.load()
        self.tcl.setvar(vol,"175")
        self.tcl.setvar(rate,"85")
        self.click("關閉預覽","Close preview")
        self.click("套用","Apply")
        step = self.app.project["steps"][self.app.page.index]
        self.assertEqual((step["volumeUl"],step["aspirateFlowUlMin"],step["flowUlMin"]),(60,60,120))
        self.f.warning.assert_not_called()
