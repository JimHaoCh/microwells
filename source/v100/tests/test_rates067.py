"""Released rate interlocks and local planning-only limit. No serial device or Tk display."""
from copy import deepcopy
from tkinter import ttk
from unittest import TestCase
from unittest.mock import patch

import executor
from desktop import model, rate_policy, storage
import test_manual065 as base


def zh(a, b):
    return a


class RatePolicy(TestCase):
    def test_planning_note_has_no_authority(self):
        p = model.default_project()
        for obj in (p, p["hardware"]):
            obj.update(plannedRateNote067=240, maxFlowUlMin=240, maxVerifiedFlow=240)
        p["hardware"]["pump"]["port"] = "COM4"
        p["hardware"]["valve"]["port"] = "COM5"
        p["steps"][1].update(flowUlMin=240)
        q = model.parse(model.serialize(p))
        self.assertEqual(model.rates_for(q), (60, 120))
        self.assertEqual(model.unsupported_rate_steps(q), (2,))
        self.assertEqual(model.plan(q)["actions"][7]["deliveryMode"], "unsupported")
        with self.assertRaises(ValueError):
            executor.validate_project(q, dict(routing=True, primed=True, pulsed=True))

    def test_never_round_or_accept_unsupported_rates(self):
        for rate in (59, 59.99, 60.00001, 90, 119.9, 120.01, 180, "120", True, None):
            with self.subTest(rate=rate):
                with self.assertRaises(ValueError):
                    executor.register_rate(rate, "Flow")
                p = model.default_project()
                p["steps"][0]["aspirateFlowUlMin"] = rate
                self.assertEqual(model.unsupported_rate_steps(p), (1,))
                for lang in ("zh", "en"):
                    warning = rate_policy.explain(p, lang)
                    self.assertIn("60", warning)
                    self.assertIn("120", warning)

    def test_limit_note_validity(self):
        for n in (180, 240, 600):
            self.assertEqual(rate_policy.parse_note(str(n), zh), n)
        self.assertIsNone(rate_policy.parse_note(" ", zh))
        for value in (None, True, 180.0, 0, -180, 60, 120, "240", 181, [240], 65536 * 60):
            self.assertEqual(rate_policy.note_text({rate_policy.NOTE_KEY: value}), "")
        for bad in ("-1", "0", "30", "120", "179", "181", "1e5", "180 μL/min", "39200000000000"):
            with self.assertRaisesRegex(ValueError, "60.*120"):
                rate_policy.parse_note(bad, zh)


class LocalPlanning(TestCase):
    setUp = base.FocusedControls.setUp
    tearDown = base.FocusedControls.tearDown
    app = base.FocusedControls.app
    show = base.FocusedControls.show
    visible = base.FocusedControls.visible
    all_widgets = base.FocusedControls.all_widgets
    buttons = base.FocusedControls.buttons
    labels = base.FocusedControls.labels

    def open_details(self):
        self.buttons(self.a.T("展開", "Show"))[0].invoke()
        fields = [w for w in self.all_widgets() if type(w) is ttk.Entry and self.visible(w)]
        self.assertIn(self.a.T("預計流速上限（未啟用）", "Planned limit (inactive)"), self.labels())
        return fields[-1]

    def test_local_only_applied_cleared_and_never_exported(self):
        self.show("setup")
        original = deepcopy(self.a.project)
        self.assertNotIn("預計流速上限", self.labels())
        field = self.open_details()
        self.assertEqual(field.get(), "")
        field.insert(0, "240")
        self.buttons("收合")[0].invoke()
        self.assertIn("未套用", self.labels())
        with patch.object(self.a, "io", side_effect=AssertionError("No I/O")):
            self.buttons("套用設定")[0].invoke()
        saved, data = storage.load(self.a.path)
        self.assertEqual(data[rate_policy.NOTE_KEY], 240)
        self.assertEqual(saved, original)
        self.assertEqual(model.rates_for(saved), (60, 120))
        self.assertNotIn(rate_policy.NOTE_KEY, model.serialize(saved))
        self.a.set_lang("en")
        field = self.open_details()
        self.assertEqual(field.get(), "240")
        field.delete(0, "end")
        self.buttons("Apply settings")[0].invoke()
        self.assertNotIn(rate_policy.NOTE_KEY, storage.load(self.a.path)[1])
        self.assertEqual(self.a.project, original)

    def test_invalid_hidden_note_rejected_without_changing_project(self):
        self.show("setup")
        field = self.open_details()
        field.insert(0, "90")
        self.buttons("收合")[0].invoke()
        with patch.object(self.a, "error") as error, patch.object(self.a, "commit") as commit:
            self.buttons("套用設定")[0].invoke()
            self.assertIn("60", str(error.call_args))
            self.assertIn("120", str(error.call_args))
            commit.assert_not_called()
        self.assertNotIn(rate_policy.NOTE_KEY, self.a.data)

    def test_failed_commit_restores_prior_and_discard_is_safe(self):
        self.show("setup")
        self.a.data[rate_policy.NOTE_KEY] = 180
        self.a.refresh()
        field = self.open_details()
        field.delete(0, "end")
        field.insert(0, "300")
        with patch.object(self.a, "commit", return_value=False):
            self.buttons("套用設定")[0].invoke()
        self.assertEqual(self.a.data[rate_policy.NOTE_KEY], 180)
        self.assertTrue(callable(self.a.guard))
        self.buttons("還原變更")[0].invoke()
        self.assertEqual(self.open_details().get(), "180")
