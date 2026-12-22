"""Exercise the production picker, dialogs and validation against the Tcl recorder."""
from copy import deepcopy
import tkinter as tk
from tkinter import ttk
from unittest import TestCase
from unittest.mock import patch

from desktop import editor, model
import test_headless050 as fixture


def descendants(widget):
    for child in widget.winfo_children():
        yield child
        yield from descendants(child)


class Rates(TestCase):
    def test_no_rounding_or_float_aliases(self):
        choices = model.rates_for(model.default_project())
        for s in ("59.99999999999999999999", "60.00000000000000000001", "119.9999999999999999999",
                  "120.001", "61", "90", "0", "", "-60", "60/120", "100", "NaN", "Inf",
                  "12 0", "1_20", "6e1", "0x3c", "２４０", "1"*10000):
            with self.subTest(s=s[:32]):
                self.assertIsNone(editor._parse_rate(s, choices))

    def test_valid_numbers_and_bounds_are_explicit(self):
        for text, expected in (("60", 60), ("120.0", 120), (" +060.00 ", 60), (" 120 ", 120)):
            self.assertEqual(editor._parse_rate(text, (60, 120)), expected)
        self.assertIsNone(editor._parse_rate("180", (60, 120)))
        self.assertIsNone(editor._parse_rate("0", (0, 60, 120)))
        self.assertIsNone(editor._parse_rate("90", (60, 90, 120)))


class ProtocolDialog(TestCase):
    def setUp(self):
        t = self.t = fixture.HardwareViews()
        t.setUp()
        self.addCleanup(t.doCleanups)
        self.addCleanup(t.tearDown)
        self.tcl = t.widgets.tcl
        self.tcl.createcommand("toplevel", t.widgets.make)
        self.tcl.createcommand("grab", lambda *args: "")
        self.app = t.app()
        self.app.go("protocol")
        self.enterContext(patch.object(self.app, "io", side_effect=AssertionError("No I/O")))
        self.enterContext(patch.object(self.app, "start", side_effect=AssertionError("No start")))
        self.warning = self.enterContext(patch.object(editor.messagebox, "showwarning"))
        self.focus = ""
        self.tcl.createcommand("focus", lambda *args: self.focus)
        self.events = {}
        original = ttk.Combobox.bind

        def record(field, sequence=None, func=None, add=None):
            self.events[field, sequence] = func
            return original(field, sequence, func, add)

        self.enterContext(patch.object(ttk.Combobox, "bind", record))

    def window(self):
        windows = [w for w in self.app.root.winfo_children() if isinstance(w, tk.Toplevel)]
        self.assertEqual(len(windows), 1)
        return windows[0]

    def click(self, zh, en):
        s = self.app.T(zh, en)
        candidates = [w for w in descendants(self.window()) if isinstance(w, ttk.Button) and w["text"] == s]
        self.assertEqual(len(candidates), 1, s)
        candidates[0].invoke()

    def rates(self):
        result = [w for w in descendants(self.window()) if isinstance(w, ttk.Combobox)
                  and tuple(self.tcl.splitlist(w["values"])) == ("60", "120")]
        self.assertEqual(len(result), 2)
        return result

    def paths(self):
        return [w for w in descendants(self.window()) if isinstance(w, tk.Canvas) and hasattr(w, "refresh")]

    def advanced(self):
        self.click("進階參數  ＋", "Advanced  +")
        fields = self.rates()
        for field in fields:
            self.assertEqual(field["state"], "normal")
        return fields

    def test_picker_and_edit_previews_zh_en(self):
        for lang in ("zh", "en"):
            self.app.set_lang(lang)
            initial = deepcopy(self.app.project)
            for kind, caption in self.app.page.names.items():
                self.app.page.choose_step()
                self.assertEqual(len(self.paths()), 3)
                self.click(caption, caption)
                self.assertEqual(len(self.paths()), int(kind in editor.TRANSFERS))
                if kind in editor.TRANSFERS:
                    self.assertTrue(all(f["state"] == "readonly" for f in self.rates()))
                    self.advanced()
                    self.paths()[0].refresh()
                self.click("取消", "Cancel")
                self.assertEqual(self.app.project, initial)
        self.warning.assert_not_called()

    def test_missing_chip_rinse_role_keeps_picker_disabled(self):
        self.app.project["ports"][6]["role"] = "unused"
        self.app.page.choose_step()
        self.assertEqual(len(self.paths()), 2)
        original = self.window()
        self.click("晶片清洗", "Chip rinse")
        self.assertIs(original, self.window())
        self.click("取消", "Cancel")

    def test_rate_pair_survives_back_apply_and_undo(self):
        for kind in editor.TRANSFERS:
            before = deepcopy(self.app.project)
            self.app.page.edit(kind)
            draw, out = self.advanced()
            draw.set("60.00")
            out.set("120")
            self.click("返回基本參數", "Back to basic")
            self.assertTrue(all(f["state"] == "readonly" for f in self.rates()))
            self.assertEqual([f.get() for f in self.rates()], ["60.00", "120"])
            self.click("套用", "Apply")
            p = self.app.project
            s = p["steps"][self.app.page.index]
            self.assertEqual((s["type"], s["aspirateFlowUlMin"], s["flowUlMin"]), (kind, 60, 120))
            self.assertFalse(model.unsupported_rate_steps(p))
            self.app.undo()
            self.assertEqual(before, self.app.project)
        self.warning.assert_not_called()

    def test_invalid_return_then_apply_only_warns_once(self):
        for lang in ("zh", "en"):
            self.app.set_lang(lang)
            before = deepcopy(self.app.project)
            self.app.page.edit()
            fields = self.advanced()
            for field, bad in zip(fields, ("59", "121")):
                self.warning.reset_mock()
                field.set(bad)
                self.assertEqual(self.events[field, "<Return>"](None), "break")
                self.click("套用", "Apply")
                self.warning.assert_called_once()
                msg = self.warning.call_args.args[1]
                for val in (bad, "60", "120", "µL/min", self.app.T("最低", "Min"), self.app.T("最高", "max")):
                    self.assertIn(val, msg)
                self.assertEqual(field.get(), bad)
                self.assertEqual(self.app.project, before)
                field.set("120")
            self.click("取消", "Cancel")

    def test_blur_on_other_field_but_not_dropdown(self):
        self.app.page.edit("wash")
        draw, out = self.advanced()
        draw.set("90")
        for focus, count in ((str(draw)+".popdown", 0), ("", 0), (str(out), 1), (str(out), 1)):
            self.focus = focus
            self.events[draw, "<FocusOut>"](None)
            command = self.t.widgets.pending[-1][-1]
            self.tcl.call(command)
            self.assertEqual(self.warning.call_count, count)
        self.click("返回基本參數", "Back to basic")
        self.assertEqual(draw["state"], "normal")
        self.warning.assert_called_once()
        draw.set("60")
        self.click("返回基本參數", "Back to basic")
        self.assertEqual(draw["state"], "readonly")

    def test_invalid_legacy_step_retained_until_user_corrects(self):
        a = self.app
        a.project["steps"][0]["flowUlMin"] = 59.9999
        a.go("protocol")
        original = deepcopy(a.project)
        a.page.edit()
        out = self.rates()[1]
        self.assertEqual(out.get(), "59.9999")
        self.click("套用", "Apply")
        self.assertEqual(a.project, original)
        self.warning.assert_called_once()
        out.set("60")
        self.click("套用", "Apply")
        self.assertEqual(a.project["steps"][0]["flowUlMin"], 60)
        self.assertFalse(model.unsupported_rate_steps(a.project))

    def test_apply_checks_unfocused_fields(self):
        before = deepcopy(self.app.project)
        self.app.page.edit("chip_rinse")
        d, o = self.advanced()
        o.set("120.000000000000000000001")
        self.click("套用", "Apply")
        self.warning.assert_called_once()
        self.assertEqual(before, self.app.project)
        self.click("取消", "Cancel")
