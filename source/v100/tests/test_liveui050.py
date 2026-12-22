"""Hardware-only navigation and history policy. No transport or window required."""
import ast
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from desktop import dashboard, history, model, monitor, rc_pair, shell040, tubing


class HardwareNavigation(TestCase):
    def test_old_records_stay_in_storage_outside_hardware_history(self):
        data = dict(history=[dict(id="e", mode="simulation"),
                             dict(id="f", mode="hardware",offlinePreview=True),
                             dict(id="g", mode="hardware")],
                    legacyHistory=[dict(id="h",mode="simulation")])
        app = SimpleNamespace(data=data, runner=SimpleNamespace(record=None))
        snapshot=deepcopy(data)
        self.assertEqual([x["id"] for x in history._records(app)],["g"])
        self.assertFalse(history.add(app,dict(id="new",mode="simulation",state="completed")))
        self.assertEqual(data,snapshot)

    def test_no_playback_or_rehearsal_controls(self):
        for part in (shell040,dashboard,monitor,tubing,history):
            code=ast.parse(Path(part.__file__).read_text(encoding="utf8"))
            with self.subTest(module=part.__name__):
                for node in ast.walk(code):
                    if isinstance(node,ast.Attribute):
                        self.assertNotIn(node.attr,("simulate","simulated","sim_speed","pause"))
                    if isinstance(node,ast.Constant) and type(node.value) is str:
                        for token in ("演練","模擬","聯動演練","simulator","simulate ","rehearsal","offline mode"):
                            self.assertNotIn(token,node.value.casefold())

    def test_legacy_draft_cannot_show_start_prompt(self):
        p=model.default_project()
        for i in (0,2):
            p["steps"][i].update(flowUlMin=10, pulseVolumeUl=1)
        plan=model.plan(p)
        before=deepcopy(p)
        with patch.object(monitor.tk,"Toplevel",side_effect=AssertionError("No prompt")):
            for lang in ("zh","en"):
                app=SimpleNamespace(T=lambda z,e: z if lang=="zh" else e,lang=lang,error=Mock())
                self.assertIsNone(monitor.review(app,p,plan))
                app.error.assert_called_once()
                reason=app.error.call_args.args[0]
                self.assertIn("60",reason)
                self.assertIn("120",reason)
        self.assertEqual(p,before)

    def test_pair_has_own_valid_rate_and_hardware_consent(self):
        p=model.default_project()
        p["steps"][0]["flowUlMin"]=10
        p["hardware"]["pump"]["port"]="COM4"
        p["hardware"]["valve"]["port"]="COM5"
        before=deepcopy(p)
        for lang in ("zh","en"):
            T=lambda z,e: z if lang=="zh" else e
            transfer=rc_pair.candidate(p,"isolated",T)
            step,=transfer["steps"]
            self.assertEqual((step["washPort"],step["wastePort"],step["volumeUl"],step["flowUlMin"]),(7,8,10,60))
            checks=monitor._checks(T,transfer,False)
            self.assertEqual([key for key,_ in checks],["routing","primed","pulsed"])
            self.assertIn(T("流率","rates"),checks[-1][1])
            self.assertNotIn(T("脈衝","pulse"),checks[-1][1])
        self.assertEqual(before,p)
