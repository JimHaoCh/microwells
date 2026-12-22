"""Exercise real Tk canvas callbacks with a recorder, no display or device."""
from copy import deepcopy
from types import SimpleNamespace
import tkinter as tk
from unittest import TestCase
from unittest.mock import patch

from desktop import model, route067 as art, widgets
import test_headless050 as headless


class RouteDiagram(TestCase):
    def setUp(self):
        self.p = model.default_project()
        self.steps = {"infuse": self.p["steps"][0], "wash": self.p["steps"][1],
                      "chip_rinse": {"type":"chip_rinse","washPort":7,"chipPort":1}}
        self.ui = headless.WidgetRecorder()
        self.addCleanup(self.ui.root.destroy)
        self.zh = lambda zh,en: zh
        self.en = lambda zh,en: en

    @staticmethod
    def read(c, width=430, scale=1):
        with patch.object(c, "winfo_width", return_value=width), \
             patch.object(art, "scale_of", return_value=scale), \
             patch.object(c,"create_text") as letters,patch.object(c,"create_line") as lines:
            c.refresh()
            return ([(x.args,x.kwargs["text"],x.kwargs["tags"][0]) for x in letters.call_args_list],
                    [x for x in lines.call_args_list if x.kwargs.get("arrow")])

    def test_all_transfer_roles_zh_en(self):
        original = deepcopy(self.p)
        for key,src,dst in (("infuse","P2","P1"),("wash","P7","P8"),("chip_rinse","P7","P1")):
            for T in self.zh,self.en:
                c = art.diagram(self.ui.root,self.p,self.steps[key],T)
                self.assertFalse(c.winfo_manager())
                text,arrows = self.read(c)
                captions = [line for xy,line,tag in text]
                self.assertIn(src, next(line for xy,line,tag in text if tag == "source"))
                self.assertIn(dst, next(line for xy,line,tag in text if tag == "outlet"))
                self.assertEqual(captions[-3:], [T("幫浦","Pump"),T("1 抽液","1 Draw"),T("2 排液","2 Dispense")])
                self.assertEqual([a.kwargs["tags"] for a in arrows], [("draw",),("dispense",)])
                self.assertTrue(all(a.kwargs["arrow"]=="last" and a.args[0]<a.args[2] for a in arrows))
                self.assertLess(arrows[0].args[2],arrows[1].args[0])
        self.assertEqual(self.p,original)

    def test_user_selected_port_and_preconditioning_journey(self):
        self.p["ports"][3]["name"]="Liquid β"
        self.p["ports"][7]["name"]="Sink"
        original = deepcopy(self.p)
        labels = {"sourcePort":{"P2":2,"P4":4},"wastePort":{"P8":8}}
        parent = self.ui.root
        source = widgets.combo(parent,list(labels["sourcePort"]),"P2")
        waste = widgets.combo(parent,list(labels["wastePort"]),"P8")
        field = widgets.entry(parent,0)
        fields = dict(sourcePort=source,wastePort=waste,conditioningCycles=field)
        with patch.object(tk.Misc,"bind",autospec=True) as bind:
            c=art.diagram(parent,self.p,self.steps["infuse"],self.zh,fields,labels)
        listeners = [(a.args[0],a.args[1]) for a in bind.call_args_list]
        self.assertIn((source,"<<ComboboxSelected>>"),listeners)
        self.assertIn((waste,"<<ComboboxSelected>>"),listeners)
        self.assertIn((field,"<KeyRelease>"),listeners)
        before,_ = self.read(c)
        self.assertIn("P2",before[0][1])
        self.assertNotIn("conditioning",[i[-1] for i in before])
        before_height = int(c["height"])
        source.set("P4")
        field.delete(0,"end")
        field.insert(0,"2")
        after,_ = self.read(c)
        self.assertIn("Liquid β",[i[1] for i in after])
        self.assertEqual(after[0][-1],"conditioning")
        self.assertTrue(all(t in after[0][1] for t in ("P4","P8","Sink","× 2")))
        self.assertGreater(int(c["height"]),before_height)
        self.assertEqual(self.p,original)

    def test_missing_port_or_invalid_rinse_does_not_draw_a_valid_path(self):
        for step in (dict(self.steps["infuse"],sourcePort=None),
                     dict(self.steps["wash"],wastePort=1),
                     dict(self.steps["chip_rinse"],washPort=4)):
            c=art.diagram(self.ui.root,self.p,step,self.zh)
            text,arrows=self.read(c)
            self.assertFalse(arrows)
            self.assertIn("請選孔",[i[1] for i in text])

    def test_no_pump_art_for_pauses(self):
        for kind in ("wait","checkpoint"):
            self.assertIsNone(art.diagram(self.ui.root,self.p,dict(type=kind),self.zh))

    def test_narrow_or_zoomed_retains_port_numbers_and_directions(self):
        self.p["ports"][1]["name"] = "A"*64
        for compact in (True,False):
            c=art.diagram(self.ui.root,self.p,self.steps["infuse"],self.en,compact=compact)
            for scale in (.9,1.,1.5,2.5):
                width=round(290*scale)
                text,arrows=self.read(c,width,scale)
                words=" ".join(i[1] for i in text)
                self.assertIn("P2",words)
                self.assertIn("P1",words)
                self.assertIn("…",words)
                self.assertEqual(len(arrows),2)
                self.assertTrue(all(0 < xy[0] < width and 0 < xy[1] < int(c["height"]) for xy,_,_ in text))
                self.assertLessEqual(int(c["height"]),round((70 if compact else 100)*scale))

    def test_editor_draft_can_be_incomplete_while_typing(self):
        step=self.steps["infuse"]
        for value in ("","-", "nan", "-1", "1.5", "inf", "1e20"):
            fields={"conditioningCycles": SimpleNamespace(get=lambda: value)}
            self.assertEqual(art._route(self.p,step,fields,{})[-2:], (0,None))
