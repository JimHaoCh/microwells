"""Pure draft/plan checks. No serial I/O or controller construction."""
from copy import deepcopy
from unittest import TestCase

from desktop import editor, model


def zh(a,b):
    return a


class ContinuousEditor(TestCase):
    def test_new_recipes_and_templates_are_continuous(self):
        for lang in ("zh", "en"):
            draft = model.default_project(lang)
            self.assertEqual(model.unsupported_rate_steps(draft), ())
            self.assertEqual([s["flowUlMin"] for s in draft["steps"]], [60,120,60])
            self.assertEqual(model.plan(draft)["totalSeconds"], 460)
            for source in (0,1):
                step = editor.example(draft, "infuse", zh, source)
                self.assertEqual(step["flowUlMin"], 60)
                self.assertNotIn("pulseVolumeUl", step)
            self.assertNotIn("pulseVolumeUl", editor.FIELDS["infuse"])
            self.assertNotIn("pulseVolumeUl", editor.ADVANCED["infuse"])

    def test_saved_10_rate_survives_plan_roundtrip_and_template(self):
        draft = model.default_project()
        for i in (0,2):
            draft["steps"][i].update(flowUlMin=10, pulseVolumeUl=1)
        before = deepcopy(draft)
        self.assertEqual(model.unsupported_rate_steps(draft), (1,3))
        self.assertEqual(model.parse(model.serialize(draft)),before)
        plan = model.plan(draft)
        self.assertEqual(plan["projectSnapshot"],before)
        self.assertEqual([a["deliveryMode"] for a in plan["actions"] if a["type"]=="dispense"],
                         ["unsupported","continuous","unsupported"])
        self.assertTrue(all("pulse" not in action for action in plan["actions"]))
        self.assertEqual(editor.template_steps(draft["steps"]),before["steps"])
        self.assertEqual(draft,before)
        # One deliberate edit leaves the other unsupported step untouched.
        draft, _ = editor.change_step(draft, 0, "edit", dict(draft["steps"][0],flowUlMin=60))
        self.assertEqual(model.unsupported_rate_steps(draft),(3,))
        self.assertEqual(draft["steps"][2]["flowUlMin"],10)
        draft, _ = editor.change_step(draft,2,"delete")
        self.assertEqual(model.unsupported_rate_steps(draft),())

    def test_incompatible_wash_and_aspiration_are_reported_once_per_step(self):
        draft = model.default_project()
        draft["steps"][0]["aspirateFlowUlMin"]=1
        draft["steps"][1].update(aspirateFlowUlMin=59,flowUlMin=100)
        draft["steps"].insert(1,editor.example(draft,"checkpoint",zh))
        self.assertEqual(model.unsupported_rate_steps(draft),(1,3))
        self.assertEqual(model.unsupported_rate_steps({"steps":[{"type":"prime","flowUlMin":10}]}),(1,))
        self.assertEqual(model.unsupported_rate_steps({"steps":[{"type":"prime","flowUlMin":120}]}),())

    def test_no_implicit_rounding(self):
        p=model.default_project()["steps"][0]
        for rate in (1,10,59.9999,60.00001,90,119.99999):
            step = dict(p,flowUlMin=rate)
            self.assertEqual(editor.describe(step,zh)[2],str(rate))
            self.assertEqual(model.unsupported_rate_steps({"steps":[step]}),(1,))
        for rate in (60,120.0):
            self.assertEqual(editor.rate_label(rate),str(int(rate)))
