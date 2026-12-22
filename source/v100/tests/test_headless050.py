"""Exercise production page constructors, bindings and state via Tcl without a display.

Tcl, Tkinter variables and Python controller logic are real. Locally registered
widget commands record options instead of opening windows. No layout or rendering
claims are made. The recorder has no serial device or GUI event loop.
"""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import tkinter as tk
from unittest import TestCase
from unittest.mock import patch

import executor
import hardware
import modbus
from desktop import application, model


class WidgetRecorder:
    def __init__(self):
        self.root = tk.Tk(useTk=False)
        self.tcl = self.root.tk
        self.options = {}
        self.managers = {}
        self.pending = []
        self.errors = []
        self.root.report_callback_exception = lambda kind, exc, tb: self.errors.append(str(exc))
        self.tcl.eval("namespace eval ttk {}")
        self.make(".")
        for command in ("button canvas checkbutton entry frame label listbox menu "
                        "radiobutton scrollbar text ttk::button ttk::checkbutton "
                        "ttk::combobox ttk::entry ttk::frame ttk::label ttk::menubutton ttk::notebook "
                        "ttk::progressbar ttk::radiobutton ttk::scrollbar ttk::treeview").split():
            self.tcl.createcommand(command, self.make)
        for command in ("bind bindtags option wm ttk::style ttk::setTheme focus event").split():
            self.tcl.createcommand(command, lambda *args: "")
        for command in ("grid", "pack", "place"):
            self.tcl.createcommand(command, lambda *args, c=command: self.manage(c, *args))
        self.tcl.createcommand("winfo", self.winfo)
        self.tcl.createcommand("destroy", self.destroy)
        self.tcl.createcommand("font", lambda cmd, *args: len(args[-1])*8 if cmd=="measure" else 15)
        self.tcl.createcommand("after", self.after)

    def after(self, *args):
        self.pending.append(args)
        return "after#" + str(len(self.pending))

    def make(self, path, *args):
        opts = self.options[path] = {"-state":"normal", "-bg":"white", "-text":""}
        opts.update(zip(args[::2], args[1::2]))
        def handle(cmd, *a):
            if cmd == "configure":
                opts.update(zip(a[::2],a[1::2]))
            elif cmd == "cget":
                return opts.get(a[0], "")
            elif cmd == "instate":
                return int((opts["-state"] == "disabled") == (a[0] == "disabled"))
            elif cmd == "current":
                if a:
                    opts["value"] = self.tcl.splitlist(opts["-values"])[int(a[0])]
                values = self.tcl.splitlist(opts["-values"])
                value = opts.get("value")
                return values.index(value) if value in values else -1
            elif cmd == "get":
                return opts.get("value","")
            elif cmd in ("insert","set"):
                opts["value"] = a[-1]
            elif cmd == "delete":
                opts.pop("value",None)
            elif cmd == "invoke" and opts.get("-command") and opts["-state"] != "disabled":
                return self.tcl.call(opts["-command"])
            elif cmd == "create":
                return 1
            elif cmd in ("xview", "yview") and not a:
                return (0., 1.)
            elif cmd == "bbox":
                return (0,0,1100,550)
            return ""
        self.tcl.createcommand(path, handle)
        return path

    def winfo(self, op, *args):
        name = args[-1]
        if op == "children":
            return tuple(p for p in self.options if p != "." and (p.rsplit(".",1)[0] or ".")==name)
        if op == "manager":
            return self.managers.get(name, "")
        if op in ("ismapped","viewable","exists"):
            return int(name in self.options)
        if op == "toplevel":
            return "."
        return {"fpixels":96,"screenheight":900,"screenwidth":1440,
                "width":1050,"height":620,"reqheight":40,"reqwidth":80}.get(op,0)

    def manage(self, manager, op, *a):
        if op in ("forget","remove"):
            self.managers.pop(a[0],None)
        elif op == "configure":
            self.managers[a[0]]=manager
        return ""

    def destroy(self, path):
        for key in list(self.options):
            if key == path or key.startswith(path+"."):
                self.options.pop(key)
                self.managers.pop(key,None)
                self.tcl.deletecommand(key)
        return ""

    def labels(self):
        return "\n".join(str(opts.get(k,"")) for opts in self.options.values()
                         for k in ("-text","-values"))


class HardwareViews(TestCase):
    def setUp(self):
        self.root_dir=Path(self.enterContext(TemporaryDirectory())) / "MicrowellFlow"
        self.root_dir.mkdir()
        self.runner = executor.Runner(storage=self.root_dir)
        self.addCleanup(self.runner.shutdown)
        self.no_serial = self.enterContext(patch.object(modbus, "_serial_factory",
                                            side_effect=AssertionError("Unexpected serial access")))
        self.enterContext(patch.object(hardware, "enumerate_ports", return_value=[]))
        self.alert = self.enterContext(patch.object(application.messagebox, "_show", return_value="no"))
        self.widgets = WidgetRecorder()
        self.addCleanup(self.widgets.root.destroy)

    def tearDown(self):
        self.assertEqual(self.widgets.errors,[])
        self.no_serial.assert_not_called()

    def app(self):
        from desktop.uitest import unlock_main
        return unlock_main(application.Application(self.widgets.root,self.root_dir,self.runner))

    def test_hardware_navigation(self):
        app = self.app()
        self.assertFalse(app.preview)
        self.assertFalse(hasattr(app, "simulate"))
        for lang in ("zh","en"):
            app.set_lang(lang)
            for page in application.PAGES:
                with self.subTest(lang=lang,page=page):
                    if page in app.nav:
                        app.nav[page].invoke()
                    else:
                        app.go(page)
                    self.assertEqual(app.active,page)
                    labels = self.widgets.labels()
                    self.assertIn(app.T("實機控制","HARDWARE"), labels)
                    self.assertIn("F12", labels)
                    self.assertNotRegex(labels.lower(),r"模擬|演練|simulat|rehears|offline mode")
                    self.assertFalse(app.busy())
                    if page=="manual":
                        self.assertIn(app.T("指定位置","Set position"), labels)
                    if page=="protocol":
                        self.assertFalse(app.page.review.instate(("disabled",)))
                        self.assertIn(app.T("實機前核對","Hardware review"),labels)
            app.tube_view="prime"
            app.go("tubing")
            labels=self.widgets.labels()
            self.assertIn(app.T("實機啟動前核對", "Hardware review"), labels)
            self.assertNotRegex(labels.lower(),r"模擬|演練|simulat|rehears")
            app.tube_view="route"
        self.alert.assert_not_called()

    def test_legacy_rate_is_preserved_and_start_is_rejected(self):
        app=self.app()
        for step in app.project["steps"]:
            if step["type"]=="infuse":
                step.update(flowUlMin=10,pulseVolumeUl=1)
        saved = deepcopy(app.project)
        with patch.object(app,"io",side_effect=AssertionError("I/O scheduled")):
            for lang in ("zh","en"):
                app.set_lang(lang)
                for page in ("home", "prepare", "run"):
                    app.go(page)
                    self.assertIn(app.T("1、3","1, 3"),self.widgets.labels(), page)
                app.go("protocol")
                self.assertTrue(app.page.review.instate(("disabled",)))
                self.assertIn(app.T("1、3","1, 3"), self.widgets.labels())
                self.assertEqual(model.unsupported_rate_steps(app.project),(1,3))
                self.alert.reset_mock()
                app.start(app.project)
                self.alert.assert_called_once()
                self.assertIn("60",str(self.alert.call_args))
                self.assertIn("120",str(self.alert.call_args))
                self.assertFalse(app.busy())
        self.assertEqual(saved,app.project)

    def test_pending_record_opens_passively(self):
        marker=self.root_dir / "manual-pump.pending"
        marker.write_bytes(b"unresolved")
        with patch.object(application.Application, "io", side_effect=AssertionError("unexpected I/O")):
            app=application.Application(self.widgets.root,self.root_dir,self.runner)
            self.assertEqual(app.active, "gate")
            self.assertFalse(any("_auto" in x for row in self.widgets.pending for x in row))
            app.go("recovery")
            self.assertEqual(app.active, "recovery")
            self.assertEqual(app.page.state, "idle")
            self.assertIsNone(app.page.reading)
            self.assertIsNone(app.page.reset_button)
            self.assertIn("重新檢查",self.widgets.labels())
            self.assertEqual(marker.read_bytes(),b"unresolved")
