"""P1 waste recovery is a fresh, explicit permission. Tcl controls, no live I/O."""
from copy import deepcopy
from dataclasses import replace
from itertools import product
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import test_consent083 as fixtures
from desktop import application, model, monitor
from test_monitor063 import zh, en


DIVERT = "autoP1WasteRecovery"
HOME = "autoP8Home"
COMM = "autoCommResume"


class WasteConsent(TestCase):
    def setUp(self):
        old = fixtures.CommunicationConsent()
        self.addCleanup(old.doCleanups)
        old.setUp()
        self.app, self.w = old.app, old.w
        self.project, self.check = old.project, old.check

    def review(self, expected, selected=(), *, cancel=False, small=False):
        app, tcl, check = self.app, self.w, self.check
        T = app.T
        p = deepcopy(self.project)
        plan = model.plan(p)
        interacted = []
        handlers = {}
        original = monitor.tk.Misc.bind

        def bind(widget, key, callback, add=None):
            handlers[widget, key] = callback
            return original(widget, key, callback, add)

        def inspect(d):
            opts = {d.nametowidget(key):v for key,v in tcl.options.items() if key.startswith(str(d)+".")}
            def btn(zh_text, en_text):
                return next(w for w,v in opts.items() if v.get("-text")==T(zh_text,en_text))

            optional, required = {}, []
            for w,v in opts.items():
                if "-variable" not in v:
                    continue
                label = v["-text"]
                self.assertEqual(int(tcl.root.getvar(v["-variable"])),0)
                if "STOP" in label:
                    optional[COMM] = w
                elif "26844" in label:
                    optional[DIVERT if "P1" in label else HOME] = w
                else:
                    required.append(w)
            self.assertEqual(set(optional),set(expected))
            self.assertEqual(len(required),0)
            if DIVERT in optional:
                text = optional[DIVERT]["text"]
                for words in (
                    "P1","P8","26844",T("僅本次","this run"),T("無警報","no alarms"),
                    T("全程在場","stay present"),T("隔離","isolated"),T("無壓","unpressurized"),
                    T("管路暢通","drains freely"),T("開放廢液","vented waste"),T("容量足夠","enough capacity"),
                    T("光電復位一次","One optical return"),T("無法中止","Cannot be stopped"),
                    T("六輪","six checks"),T("回零停穩","zero and standstill"),T("不補打","No top-up"),
                    T("晶片到液量待核實","Chip volume unverified")):
                    self.assertIn(words,text)
            start = btn("啟動實機","Start hardware")
            btn("自訂復原", "Customize recovery").invoke()
            for key in selected:
                w = optional[key]
                tcl.root.setvar(opts[w]["-variable"],1)
                w.invoke()
            self.assertTrue(start.instate(("disabled",)))
            btn("完整明細","Full details").invoke()
            btn("一鍵核對","Confirm review").invoke()
            self.assertFalse(start.instate(("disabled",)))
            if small:
                w = optional[DIVERT]
                frame, viewport = w.master, w.master.master
                self.assertIsInstance(viewport,monitor.tk.Canvas)
                self.assertNotIn(str(viewport),str(start))
                content = viewport.master.master
                self.assertIn("pack",start.winfo_manager())
                with patch.object(content,"winfo_height",return_value=280), \
                     patch.object(frame,"winfo_reqheight",return_value=700):
                    handlers[viewport,"<Configure>"](SimpleNamespace(widget=viewport,width=490))
                    self.assertIn("\n",w["text"])
                    self.assertLessEqual(int(viewport["height"]),178)
                    self.assertIn("700",str(viewport["scrollregion"]))
                    with patch.object(viewport,"yview_scroll") as scroll:
                        handlers[w,"<MouseWheel>"](SimpleNamespace(delta=-120))
                        scroll.assert_called_once_with(42,"units")
                    with patch.object(viewport,"canvasy",return_value=0), \
                         patch.object(viewport,"winfo_height",return_value=178), \
                         patch.object(w,"winfo_y",return_value=480), \
                         patch.object(viewport,"yview_moveto") as focus:
                        handlers[w,"<FocusIn>"](SimpleNamespace(widget=w))
                        focus.assert_called_once_with(480/700)
                    handlers[viewport,"<Configure>"](SimpleNamespace(widget=viewport,width=1050))
            btn("返回重點","Key details").invoke()
            for key,w in optional.items():
                self.assertEqual(int(tcl.root.getvar(opts[w]["-variable"])),int(key in selected))
            interacted.append(True)
            (btn("取消","Cancel") if cancel else start).invoke()

        with patch.object(monitor.tk.Misc, "bind", bind), \
             patch.object(monitor.tk.Toplevel, "wait_window", inspect), \
             patch("tkinter.font.Font") as font:
            font.return_value.measure.side_effect = lambda text: sum(16 if ord(c)>127 else 8 for c in text)
            application.Application._review_start(app,p,plan,check,check.binding)
        self.assertEqual(interacted,[True],str(app.error.call_args))
        app.error.assert_not_called()
        if cancel:
            app.runner.start.assert_not_called()
            return
        args,kw = app.runner.start.call_args
        self.assertEqual(args[1],dict(primed=True,routing=True,pulsed=True,**{k:True for k in selected}))
        self.assertIs(kw["x1_check"],check)
        self.assertNotIn(DIVERT,args[0])
        self.assertNotIn(DIVERT,app.data)

    def test_each_combination_independent_cancel_and_no_reuse(self):
        options=(DIVERT,HOME,COMM)
        before=deepcopy(self.project)
        self.review(options,options,cancel=True)
        for lang,T in (("zh",zh),("en",en)):
            self.app.lang,self.app.T=lang,T
            for bits in product((False,True),repeat=3):
                self.review(options,[key for key,yes in zip(options,bits) if yes])
            self.review(options)
        self.assertEqual(self.app.runner.start.call_count,18)
        self.assertEqual(self.project,before)

    def test_short_layout_scroll_and_keyboard_preserve_permissions(self):
        for lang,T in (("zh",zh),("en",en)):
            self.app.lang,self.app.T=lang,T
            self.review((DIVERT,COMM,HOME),(DIVERT,),small=True)

    def test_p1_rinse_and_delivery_without_prior_waste_or_comm_authorization(self):
        self.project["steps"]=self.project["steps"][:1]
        self.review((DIVERT,COMM),(DIVERT,))
        self.project["steps"]=[dict(id="rinse",type="chip_rinse",washPort=7,chipPort=1,
                                    cycles=1,volumeUl=250,flowUlMin=120,aspirateFlowUlMin=120)]
        self.review((DIVERT,COMM),(DIVERT,))

    def test_wash_prime_saved_resume_missing_pairing_and_other_destinations_excluded(self):
        p, a, c = self.project, self.app, self.check
        def offered(plan,check=c):
            return monitor.can_offer_auto_p1_waste(a,p,plan,check)
        plan=model.plan(p)
        for bad in (None,replace(c,binding={}),replace(c,position=0),replace(c,pump=(128,4,512,256,1))):
            self.assertFalse(offered(plan,bad))
        a.resume_source060={"previous":"experiment"}
        self.assertFalse(offered(plan))
        a.resume_source060=None
        a.wiring="shared"
        self.assertFalse(offered(plan))
        a.wiring="isolated"
        a.preview=True
        self.assertFalse(offered(plan))
        a.preview=False
        p["steps"]=p["steps"][:1]
        for change in (dict(phase="wash"),dict(pistonToUl=1),dict(type="aspirate"),
                       dict(portId=True),dict(portId=8),dict(stepId="other")):
            plan=model.plan(p)
            next(x for x in plan["actions"] if x["type"]=="dispense").update(change)
            self.assertFalse(offered(plan))
        for index in (0,7):
            port=p["ports"][index]
            old=deepcopy(port)
            plan=model.plan(p)
            port["role"]="unused"
            plan["projectSnapshot"]=deepcopy(p)
            self.assertFalse(offered(plan))
            port.update(old)
        p["steps"]=[dict(id="w",type="wash",cycles=1,volumeUl=100,
                         washPort=7,wastePort=8,aspirateFlowUlMin=120,flowUlMin=120)]
        self.review((HOME,COMM))
        p["steps"]=[dict(id="p",type="prime",sourcePort=7,wastePort=8,
                         volumeUl=253,strokeUl=250,flowUlMin=120)]
        self.assertFalse(offered(model.plan(p)))

    def test_last_gate_rejects_injected_permission_or_changed_pairing(self):
        p,a,c = self.project,self.app,self.check
        for value,check,pair,confirmed in ((0,c,c.binding,True),(1,c,c.binding,True),
            ("true",c,c.binding,True),(True,None,c.binding,True),(True,c,{},True),
            (True,c,c.binding,False),(True,c,None,True)):
            flags=dict(routing=True,primed=True,pulsed=True,confirmX1=confirmed,autoP1WasteRecovery=value)
            with patch.object(monitor,"review",return_value=flags):
                application.Application._review_start(a,deepcopy(p),model.plan(p),check,pair)
        self.assertEqual(a.error.call_count,7)
        a.consume060.assert_not_called()
        a.runner.start.assert_not_called()
