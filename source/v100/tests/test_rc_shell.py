"""Live mode labels and review entry points with isolated, no-I/O sessions."""
import gc
from pathlib import Path
from tempfile import TemporaryDirectory
import tkinter as tk
from tkinter import ttk
import unittest
from unittest.mock import patch

import executor
import hardware
import modbus
from desktop import rc_panel
from desktop.application import Application
from desktop.uitest import _widgets


class NavigationRC1(unittest.TestCase):
    def setUp(self):
        gc.collect()
        self.tmp=Path(self.enterContext(TemporaryDirectory()))
        self.enumerate=self.enterContext(patch.object(hardware, "enumerate_ports", side_effect=AssertionError("Unexpected scan")))
        self.serial=self.enterContext(patch.object(modbus, "_serial_factory", side_effect=AssertionError("Unexpected serial operation")))
        self.root=tk.Tk()
        self.errors=[]
        self.root.report_callback_exception=lambda exc, value, trace:self.errors.append(str(value))

    def launch(self):
        path=self.tmp / "MicrowellFlow"
        self.runner=executor.Runner(storage=path)
        self.app=Application(self.root,path,self.runner)
        from desktop.uitest import unlock_main
        unlock_main(self.app)
        self.app.go("home")
        self.root.update()
        return self.app

    def tearDown(self):
        if hasattr(self,"runner"):
            self.runner.shutdown()
        for task in self.root.tk.splitlist(self.root.tk.call("after","info")):
            self.root.after_cancel(task)
        self.root.destroy()
        self.assertFalse(self.errors)
        self.enumerate.assert_not_called()
        self.serial.assert_not_called()

    def displayed(self):
        self.root.update()
        return [w.cget("text") for w in _widgets(self.app.inner) if "text" in w.keys()]

    def button(self,title):
        self.root.update()
        return next(w for w in _widgets(self.app.inner) if isinstance(w,ttk.Button) and w.cget("text")==title)

    def test_hardware_passive_overview_and_guarded_recovery(self):
        a=self.launch()
        self.assertEqual(a.banner["text"],"實機控制")
        self.assertIn("實機狀態",self.displayed())
        self.assertNotIn("就緒",self.displayed())
        self.assertNotIn("上次操作尚待確認",self.displayed())
        self.assertNotIn("試用中斷復原",self.displayed())
        self.button("設備與孔位").invoke()
        self.assertEqual(a.active,"setup")
        self.button("更新串列埠")
        # USB pairing is now a secondary action in Connection details.
        if "配對兩個 USB" not in self.displayed():
            self.button("展開").invoke()
        self.button("配對兩個 USB")
        for case in ("legacy","stale"):
            a.recovery_example=case
            a.go("recovery")
            self.root.update()
            self.assertIsInstance(a.page,rc_panel.Panel)
            self.assertIsNone(a.page.reset_button)
            self.assertIsNone(a.recovery_example)
            self.assertNotIn("重設演練",self.displayed())
        a.go("settings")
        self.assertIn("檢查與復原",self.displayed())
        a.set_lang("en")
        self.assertEqual(a.banner["text"],"HARDWARE")
        a.go("diagnostics")
        self.assertTrue(any("Hardware session log" in s for s in self.displayed() if isinstance(s,str)))

    def test_no_simulator_controls_or_history_in_either_language(self):
        a=self.launch()
        a.data["history"]=[dict(mode="simulation",id="fake",name="OLD_SIM_RUN")]
        for lang in ("zh","en"):
            a.set_lang(lang)
            for page in ("home","settings","protocol","run","recovery","history","diagnostics","tubing"):
                with self.subTest(lang=lang,page=page):
                    a.go(page)
                    texts=" ".join(str(item).lower() for item in self.displayed())
                    for token in ("模擬","演練","虛擬","simulat","rehears","offline","old_sim_run"):
                        self.assertNotIn(token,texts)
        self.assertEqual(a.data["history"][0]["id"],"fake")

    def test_monitor_and_home_link_when_automatic_run_interrupted(self):
        a=self.launch()
        # Stop short of opening the review screen itself to keep this check passive.
        with patch.object(a,"go") as navigate:
            a.status.update(state="stopped",recoveryRequired=True,runId="test",pumpPositionUl=117,valvePort=1)
            for page in ("home","run","setup"):
                a.active=page
                a.refresh()
                self.button("檢查與復原").invoke()
                navigate.assert_called_once_with("recovery")
                navigate.reset_mock()
                if page=="setup":
                    self.button("匯出中斷紀錄")
                    self.assertNotIn("重新核對並解除鎖定",self.displayed())
                    self.assertTrue(any("117 µL" in s for s in self.displayed() if isinstance(s,str)))
