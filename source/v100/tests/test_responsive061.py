"""Actual Tk widgets, synthetic DPI and ephemeral profiles. No hardware."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import tkinter as tk
from tkinter import ttk
from unittest import TestCase
from unittest.mock import patch

import executor
import hardware
import modbus
from desktop import application, responsive061, shell040, welcome060, widgets
from desktop.uitest import unlock_main


class ViewScale(TestCase):
    def test_scale_is_bounded_and_depends_on_dpi_and_window(self):
        scale=responsive061.viewport_scale
        self.assertLess(scale(1024,768,96),scale(1366,768,96))
        self.assertLess(scale(1366,768,96),scale(1920,1080,96))
        self.assertLess(scale(1366,768,96),scale(1366,768,144))
        self.assertEqual(scale(1366,768,96,"150"),scale(1366,768,96))
        self.assertGreaterEqual(scale(100,200,96),.90)
        self.assertLessEqual(scale(8000,8000,500),1.95)


class ViewWindows(TestCase):
    def setUp(self):
        path=Path(self.enterContext(TemporaryDirectory()))
        self.serial=self.enterContext(patch.object(modbus,"_serial_factory",
                                                   side_effect=AssertionError("No serial activity")))
        self.usb=self.enterContext(patch.object(hardware,"enumerate_ports",
                                                side_effect=AssertionError("No port discovery")))
        self.root=tk.Tk()
        self.callbacks=[]
        self.root.report_callback_exception=lambda exc,value,tb:self.callbacks.append(str(value))
        self.runner=executor.Runner(storage=path)
        self.app=application.Application(self.root,path,self.runner)
        self.root.update()

    def tearDown(self):
        self.runner.shutdown()
        for callback in self.root.tk.splitlist(self.root.tk.call("after","info")):
            self.root.after_cancel(callback)
        self.root.destroy()
        self.assertEqual(self.callbacks,[])
        self.serial.assert_not_called()
        self.usb.assert_not_called()

    def resize(self,w,h,dpi=96):
        self.root.tk.call("tk","scaling",dpi/72)
        self.app.sizing061.dpi=self.root.winfo_fpixels("1i")
        self.root.geometry(f"{w}x{h}+0+0")
        self.app.sizing061.resize(force=True)
        self.root.update()

    def test_names_reflow_keeps_operator_focus_custom_data_and_reserved_port(self):
        a=self.app
        self.assertTrue(a.zoom061.winfo_ismapped())
        a.page060("names","names")
        self.resize(1920,1080)
        view=a.page
        view.custom.invoke()
        view.operator.set("QC")
        view.names[2].set("My buffer")
        field=view.fields[2]
        field.focus_force()
        field.icursor(3)
        self.assertFalse(a.groups061[0].narrow)
        a.zoom061.size_menu.invoke(responsive061.PERCENTAGES.index(125))
        self.resize(860,570,144)
        self.assertTrue(a.groups061[0].narrow)
        self.assertIs(view,a.page)
        self.assertEqual(a.data["zoom061"],125)
        self.assertEqual(view.operator.get(),"QC")
        self.assertEqual(field.get(),"My buffer")
        self.assertEqual(field.index("insert"),3)
        self.assertTrue(view.functions[8].instate(("disabled",)))
        self.resize(1920,1080)
        self.assertFalse(a.groups061[0].narrow)
        self.assertIs(field,a.page.fields[2])
        self.assertEqual(field.get(),"My buffer")

    def test_dynamic_fonts_table_rows_and_controls(self):
        a=unlock_main(self.app)
        a.go("protocol")
        self.root.update()
        page=a.page
        project=deepcopy(a.project)
        body=responsive061.scaled_font(a.inner,(widgets.FONT,10))
        heights=[]
        for dpi in (96,120,144):
            for size in ((1920,1080),(1366,768),(1024,768)):
                with self.subTest(size=size,dpi=dpi):
                    self.resize(*size,dpi)
                    if dpi==96:
                        heights.append((abs(body.cget("size")),int(ttk.Style(self.root).lookup("Treeview","rowheight")),
                                        a.stop_btn.winfo_reqheight()))
                    for widget in (a.stop_btn,a.quick,page.review,a.zoom061):
                        x=widget.winfo_rootx()-self.root.winfo_rootx()
                        self.assertTrue(widget.winfo_ismapped())
                        self.assertGreaterEqual(x,0)
                        self.assertLessEqual(x+widget.winfo_width(),self.root.winfo_width())
                    self.assertIs(page,a.page)
                    self.assertEqual(a.project,project)
                    self.assertEqual(a.canvas.xview(),(0.,1.))
        self.assertTrue(all(x>y for x,y in zip(heights[0],heights[-1])))
        for kind in ("review","start","primary","danger"):
            b=widgets.button(self.root,"Test",lambda:None,kind,state="disabled")
            self.assertTrue(b.instate(("disabled",)))
            self.assertEqual(str(b.cget("style")),kind.title()+".TButton")

    def test_back_link_restores_scroll_and_respects_guards(self):
        a=unlock_main(self.app)
        a.go("protocol")
        self.resize(860,570)
        a.page.focus(1)
        self.root.update()
        # The compact editor can now fit without scrolling. Expand its
        # timeline to exercise a real overflow and its restored view.
        self.assertFalse(a.page.overview.winfo_ismapped())
        a.page.overview_btn.invoke()
        self.root.update()
        self.assertTrue(a.page.overview.winfo_ismapped())
        a.canvas.yview_moveto(.28)
        self.root.update()
        offset=a.canvas.yview()[0]
        self.assertGreater(offset,0)
        a.quick.invoke()
        self.root.update()
        self.assertEqual(a.active,"recovery")
        self.assertEqual(a.quick["bg"],shell040.ACTIVE)
        self.assertNotEqual(a.nav["settings"]["bg"],shell040.ACTIVE)
        self.assertIn("流程編輯",a.previous061["text"])
        a.guard=lambda:False
        a.previous061.invoke()
        self.assertEqual(a.active,"recovery")
        a.guard=None
        a.previous061.invoke()
        self.root.update()
        self.assertEqual(a.active,"protocol")
        self.assertEqual(a.page.index,1)
        self.assertTrue(a.page.overview.winfo_ismapped())
        self.assertAlmostEqual(a.canvas.yview()[0],offset,delta=.04)

    def test_recovery_location_uses_recorded_job_only_after_restart(self):
        a=unlock_main(self.app)
        a.go("recovery")
        a.status.update(state="fault",stepId=a.project["steps"][1]["id"],
                        interruptedPort=2,interruptedMotion="aspirate",recoveryRequired=True,restarted=True)
        shell040.location(a)
        self.assertIn("P2",a.breadcrumb061["text"])
        self.assertNotIn("第 2 步",a.breadcrumb061["text"])
        a.status.update(projectSnapshot={"steps":[a.project["steps"][1]]})
        shell040.location(a)
        self.assertIn("第 1 步",a.breadcrumb061["text"])
        self.assertIn("待核對",a.breadcrumb061["text"])

    def test_large_zoom_home_dialog_keeps_cancel_first_and_visible(self):
        a=self.app
        self.resize(1024,768,144)
        a.zoom061.size_menu.invoke(responsive061.PERCENTAGES.index(150))
        sizes=[]
        def dismiss(window):
            self.root.update_idletasks()
            sizes.append((window.winfo_reqwidth(),window.winfo_reqheight()))
            window.tk.call(window.protocol("WM_DELETE_WINDOW"))
        for lang in ("zh","en"):
            a.set_lang(lang)
            with patch.object(a.root,"wait_window",side_effect=dismiss):
                self.assertFalse(welcome060.ask_motion(a,True))
                self.assertEqual(welcome060.exit_choice(a,True),"cancel")
        self.assertTrue(all(w<1024 and h<690 for w,h in sizes),sizes)
