"""Automatic tolerance selection, local storage and Tcl callbacks. No devices."""
from copy import deepcopy
import json
from tkinter import ttk
from unittest import TestCase
from unittest.mock import patch

from desktop import editor, model, storage
from endpoint066 import tolerance
import test_manual065 as base


class ToleranceModel(TestCase):
    def test_old_projects_stay_unchanged(self):
        p = model.default_project()
        p["hardware"].pop("volumeToleranceUl", None)
        original = deepcopy(p)
        self.assertEqual(tolerance(p["hardware"]), 2)
        self.assertEqual(model.parse(model.serialize(p)), original)
        self.assertEqual(p, original)

    def test_all_modes_persist_on_roundtrip_and_step_import(self):
        for n in (0, 2, 3):
            p = model.default_project()
            p["hardware"]["volumeToleranceUl"] = n
            loaded = model.parse(model.serialize(p))
            blank = editor.blank_project(loaded, lambda zh, en: zh)
            imported = editor.import_steps(blank, p["steps"])
            self.assertEqual(imported["hardware"], p["hardware"])

    def test_reject_invalid_mode_in_import_and_export(self):
        p = model.default_project()
        for n in (None, True, False, -2, 1, 4, 2.0, 0.0, "2", {}, []):
            with self.subTest(n=n):
                p["hardware"]["volumeToleranceUl"] = n
                with self.assertRaisesRegex(ValueError, "tolerance"):
                    model.parse(json.dumps(p))
                with self.assertRaisesRegex(ValueError, "tolerance"):
                    model.serialize(p)


class ToleranceControls(TestCase):
    setUp = base.FocusedControls.setUp
    tearDown = base.FocusedControls.tearDown
    app = base.FocusedControls.app
    show = base.FocusedControls.show
    visible = base.FocusedControls.visible
    all_widgets = base.FocusedControls.all_widgets
    buttons = base.FocusedControls.buttons
    labels = base.FocusedControls.labels

    def selector(self):
        return next(w for w in self.all_widgets()
                    if isinstance(w, ttk.Combobox) and "µL" in w.get())

    def test_default_compact_bilingual_readonly(self):
        self.show("setup")
        for lang in ("zh", "en"):
            self.a.set_lang(lang)
            T = self.a.T
            limit = self.selector()
            self.assertFalse(self.visible(limit))
            self.buttons(T("展開", "Show"))[-1].invoke()
            self.assertTrue(self.visible(limit))
            self.assertEqual(limit.cget("state"), "readonly")
            self.assertEqual(limit.current(), 1)
            self.assertIn("±2 µL", limit.get())
            self.assertIn(T("抽液容許誤差", "Aspiration tolerance"), self.labels())

    def test_changes_require_apply_and_persist_without_device_io(self):
        self.show("setup")
        before = deepcopy(self.a.project)
        self.buttons("展開")[-1].invoke()
        self.selector().current(0)
        self.buttons("收合")[-1].invoke()
        self.assertIn("未套用", self.labels())
        self.assertEqual(self.a.project, before)
        with patch.object(self.a, "io") as io, patch.object(self.a, "error") as error:
            self.buttons("讀取")[0].invoke()
            self.assertIn("套用設定", str(error.call_args))
            io.assert_not_called()
        for idx, n in ((0, 0), (2, 3), (1, 2)):
            self.selector().current(idx)
            self.buttons("套用設定")[0].invoke()
            self.assertEqual(self.a.project["hardware"]["volumeToleranceUl"], n)
            loaded, _ = storage.load(self.a.path)
            self.assertEqual(loaded["hardware"]["volumeToleranceUl"], n)
            self.assertEqual(self.selector().current(), idx)
            self.assertEqual(loaded["steps"], before["steps"])
            for role in ("pump", "valve"):
                self.assertEqual(loaded["hardware"][role], before["hardware"][role])

    def test_discard_restores_default(self):
        self.show("setup")
        self.selector().current(2)
        self.buttons("還原變更")[0].invoke()
        self.assertEqual(self.selector().current(), 1)
        self.assertEqual(tolerance(self.a.project["hardware"]), 2)

    def test_unsupported_selection_never_commits(self):
        self.show("setup")
        self.selector().set("±1 µL")
        with patch.object(self.a, "error") as error, patch.object(self.a, "commit") as commit:
            self.buttons("套用設定")[0].invoke()
            self.assertIn("容許誤差", str(error.call_args))
            commit.assert_not_called()
