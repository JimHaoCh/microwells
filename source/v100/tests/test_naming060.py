"""Stage two is inert until explicitly submitted. Tk checks need a display."""
from copy import deepcopy
from types import SimpleNamespace
from unittest import TestCase, SkipTest
from unittest.mock import Mock

from desktop import model, naming060, widgets


def text(zh, en):
    return en


class NameChecks(TestCase):
    def setUp(self):
        self.ports = model.default_project("en")["ports"]

    def test_nonempty_operator_and_utf16_bounds(self):
        for value in ("", "  ", "x"*65, "B\nA", "B\tA", "𠀀"*33):
            with self.subTest(value=value), self.assertRaises(ValueError):
                naming060.check(self.ports, value, text)
        naming060.check(self.ports, "𠀀"*32, text)
        naming060.check(self.ports, "王"*64, text)

    def test_duplicate_active_names_and_unused_port(self):
        self.ports[1]["name"] = " ＷＡＳＨ buffer "
        with self.assertRaisesRegex(ValueError,"P2 and P7"):
            naming060.check(self.ports,"J",text)
        self.ports[1]["name"] = ""
        with self.assertRaisesRegex(ValueError,"P2"):
            naming060.check(self.ports,"J",text)
        self.ports[1]["role"] = "unused"
        naming060.check(self.ports,"J",text)
        self.ports[1]["name"] = "a"*65
        with self.assertRaisesRegex(ValueError,"P2"):
            naming060.check(self.ports,"J",text)

    def test_port_identity_and_waste_constraint(self):
        for field,value in (("role","unused"),("role","reagent"),("id",1)):
            ports = deepcopy(self.ports)
            ports[-1][field] = value
            with self.assertRaises(ValueError):
                naming060.check(ports,"J",text)

    def test_resume_requires_identical_assignments(self):
        for field,value in (("role","unused"),("name","P one")):
            ports = deepcopy(self.ports)
            ports[0][field] = value
            with self.assertRaisesRegex(ValueError,"original"):
                naming060.check(ports,"J",text,self.ports)


class NamingUI(TestCase):
    def setUp(self):
        try:
            self.root = widgets.tk.Tk()
        except widgets.tk.TclError as exc:
            if "display" in str(exc):
                raise SkipTest(str(exc))
            raise
        self.addCleanup(self.root.destroy)
        self.errors = []
        self.root.report_callback_exception = lambda kind, exc, tb: self.errors.append(exc)
        widgets.theme(self.root)
        self.root.geometry("760x600")
        self.app = SimpleNamespace(project=model.default_project("zh"), operators060=["Kim", "劉先生"],
                                   lang="zh", keep060=False, resume060=False, finish_names060=Mock(), back060=Mock())
        self.app.T = lambda z, e: z if self.app.lang == "zh" else e

    def tearDown(self):
        self.assertEqual([], self.errors)

    def page(self):
        for widget in self.root.winfo_children():
            widget.destroy()
        self.app.page = naming060.build(self.app, self.root)
        self.root.update()
        return self.app.page

    def test_default_operator_and_return(self):
        self.app.project["experiment"]["operator"] = "previous"
        p = self.page()
        self.assertEqual("", p.operator.get())
        self.assertTrue(p.fields[2].instate(("readonly",)))
        p.submit.invoke()
        self.app.finish_names060.assert_not_called()
        self.assertIn("操作者", p.feedback.cget("text"))
        p.operator.current(1)
        p.submit.invoke()
        self.app.finish_names060.assert_called_once_with(model.default_project("zh")["ports"],"劉先生")

    def test_custom_preview_translates_and_restores_edits(self):
        before = deepcopy(self.app.project)
        p = self.page()
        p.custom.invoke()
        self.assertFalse(p.fields[2].instate(("readonly",)))
        self.assertTrue(p.functions[8].instate(("disabled",)))
        p.names[2].set("PBS")
        p.functions[2].set("清洗")
        p.operator.set("  王 同學  ")
        self.assertEqual(p.dial.names[2],"PBS")
        self.assertTrue(any(p.dial.itemcget(item,"text")=="PBS"
                            for item in p.dial.find_withtag("port-2") if p.dial.type(item)=="text"))
        p.defaults.invoke()
        self.assertEqual(p.names[2].get(),"試劑 1")
        p.custom.invoke()
        self.app.lang = "en"
        p = self.page()
        self.assertEqual(p.names[2].get(), "PBS")
        self.assertEqual(p.functions[2].get(), "Wash")
        p.submit.invoke()
        ports, who = self.app.finish_names060.call_args.args
        self.assertEqual(who,"王 同學")
        self.assertEqual(ports[1], {"name":"PBS","role":"wash","id":2})
        self.assertEqual(before,self.app.project)

    def test_resume_preserves_original_order_and_allows_operator_change(self):
        self.app.project["experiment"]["operator"] = "previous"
        self.app.project["ports"].reverse()
        self.app.resume060 = True
        p = self.page()
        self.assertTrue(all(widget.instate(("readonly",)) for widget in p.fields.values()))
        self.assertTrue(all(widget.instate(("disabled",)) for widget in p.functions.values()))
        self.assertEqual(p.operator.get(), "previous")
        p.operator.set("Kim")
        self.app.lang = "en"
        p = self.page()
        p.submit.invoke()
        self.app.finish_names060.assert_called_once_with(self.app.project["ports"],"Kim")
        p.names[1].set("Changed")
        p.submit.invoke()
        self.app.finish_names060.assert_called_once()
        self.assertIn("original",p.feedback.cget("text"))

    def test_keep_custom_ports_when_not_resuming(self):
        self.app.keep060 = True
        self.app.project["ports"][4]["name"] = "PBS"
        self.app.project["experiment"]["operator"] = "Lin"
        p = self.page()
        self.assertEqual(p.names[5].get(),"PBS")
        p.names[5].set("Sample")
        p.submit.invoke()
        self.assertEqual("PBS",self.app.project["ports"][4]["name"])
        self.assertEqual("Sample",self.app.finish_names060.call_args.args[0][4]["name"])
