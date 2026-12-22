"""V0.6.5. Exercise the real manual and setup callbacks through Tcl, without hardware."""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch
from tkinter import ttk
import hardware
import pump036
import test_headless050 as headless


class FocusedControls(TestCase):
    setUp = headless.HardwareViews.setUp
    tearDown = headless.HardwareViews.tearDown
    app = headless.HardwareViews.app

    def show(self, key, lang="zh", *, configure=True):
        app = self.app()
        if configure:
            app.project["hardware"]["pump"]["port"] = "COM4"
            app.project["hardware"]["valve"]["port"] = "COM5"
        if app.lang != lang:
            app.set_lang(lang)
        self.a = app
        app.go(key)
        self.assertEqual(app.active, key)
        return app.page

    def visible(self, w):
        while w is not self.a.inner:
            if not w.winfo_manager():
                return False
            w = w.master
        return True

    def all_widgets(self, parent=None):
        for child in (parent or self.a.inner).winfo_children():
            yield child
            yield from self.all_widgets(child)

    def buttons(self, name):
        return [w for w in self.all_widgets() if isinstance(w,ttk.Button)
                and w.cget("text") == name and self.visible(w)]

    def labels(self):
        return "\n".join(str(w.cget("text")) for w in self.all_widgets() if self.visible(w))

    def test_extra_tools_are_passive_and_independent_of_diagnostics(self):
        p = self.show("manual")
        self.assertNotIn("管路排氣",self.labels())
        self.assertNotIn("取消通訊",self.labels())
        self.assertNotIn("匯出全部",self.labels())
        self.assertTrue(self.visible(p.stop))
        self.assertTrue(self.visible(p.verify))
        self.assertTrue(self.buttons("核對兩台設備"))
        p.amount.set("30")
        p.rate.current(1)
        with patch.object(self.a,"io",side_effect=AssertionError("unexpected device request")):
            self.buttons("更多工具")[0].invoke()
            for label in ("管路排氣","設備設定","檢查與復原"):
                self.assertTrue(self.buttons(label))
            self.buttons("收合工具")[0].invoke()
            self.assertFalse(self.buttons("管路排氣"))
            self.buttons("進階診斷")[0].invoke()
            self.assertTrue(self.buttons("讀取閥"))
            self.assertFalse(self.buttons("管路排氣"))
            self.buttons("收合診斷")[0].invoke()
        self.assertEqual((p.amount.get(),p.rate.get()), ("30","120"))
        self.assertTrue(p.draw.instate(("disabled",)))
        self.assertTrue(p.switch.instate(("disabled",)))

    def test_unverified_action_and_checked_preview(self):
        p = self.show("manual")
        self.assertFalse(self.visible(p.capacity))
        self.assertFalse(self.visible(p.preview))
        p.amount.set("3")
        self.assertTrue(self.visible(p.preview))
        self.assertIn("尚未核對", p.preview["text"])
        self.assertTrue(p.draw.instate(("disabled",)))
        p.set_check(pump036.Check(0,8,False,{},(128,4,512,256,0),(128,4,1,256,0),None,250))
        p.update_all()
        self.assertTrue(self.visible(p.capacity))
        self.assertIn("0 → 3 µL", p.preview["text"])
        self.assertIn("P8",p.route_hint["text"])
        self.assertTrue(p.draw.instate(("!disabled",)))
        p.dial.choose(2)
        self.assertIn("切閥",p.preview["text"])
        self.assertTrue(self.visible(p.clear_preview))
        self.assertTrue(p.draw.instate(("disabled",)))
        p.clear_preview.invoke()
        self.assertTrue(p.draw.instate(("!disabled",)))

    def test_single_pump_does_not_offer_valve_panel(self):
        p = self.show("manual",lang="en")
        self.assertTrue(self.visible(p.dial))
        p.mode.current(1)
        p.change_mode()
        self.assertFalse(self.visible(p.dial))
        self.assertFalse(self.buttons("Verify devices"))
        self.assertTrue(self.visible(p.verify))
        self.assertIn("physically disconnected",self.labels())
        self.assertTrue(self.visible(p.stop))
        p.mode.current(0)
        p.change_mode()
        self.assertTrue(self.visible(p.dial))
        self.assertTrue(self.buttons("Verify devices"))
        self.assertTrue(p.switch.instate(("disabled",)))

    def test_pending_review_controls_surface_without_expansion(self):
        p = self.show("manual")
        p.pump_pending.write_text("{}",encoding="ascii")
        p.update_all()
        self.assertTrue(self.visible(p.recheck))
        self.assertTrue(self.visible(p.recover_btn))
        self.assertTrue(p.switch.instate(("disabled",)))
        self.assertIn("鎖定",self.labels())
        self.buttons("更多工具")[0].invoke()
        self.buttons("收合工具")[0].invoke()
        self.assertTrue(self.visible(p.recover_btn))

    def test_review_only_has_no_valve_or_stroke_actions(self):
        self.show("manual")
        self.a.page060("check", "manual")
        p = self.a.page
        for w in (p.draw,p.push,p.go_pos,p.set_pos,p.volume,p.switch,p.selection):
            self.assertFalse(self.visible(w))
        self.assertTrue(self.visible(p.stop))
        self.assertTrue(self.visible(p.verify))
        self.assertTrue(self.visible(p.recover_btn))

    def test_missing_connection_keeps_setting_shortcut_visible(self):
        self.show("manual",configure=False)
        self.assertTrue(self.buttons("設備設定"))
        self.assertIn("連接埠",self.labels())

    def test_applied_values_persist_while_editors_collapse(self):
        self.show("setup")
        before = deepcopy(self.a.project)
        self.assertNotIn("鮑率",self.labels())
        self.assertNotIn("可用容量須",self.labels())
        self.assertFalse(self.buttons("配對兩個 USB"))
        self.assertTrue(self.buttons("更新串列埠"))
        self.assertEqual(len(self.buttons("套用設定")),1)
        self.buttons("展開")[0].invoke()
        self.assertIn("鮑率", self.labels())
        self.assertTrue(self.buttons("配對兩個 USB"))
        address = next(w for w in self.all_widgets() if type(w) is ttk.Entry and self.visible(w))
        address.delete(0,"end")
        address.insert(0,"129")
        self.buttons("收合")[0].invoke()
        self.assertEqual(before,self.a.project)
        self.assertIn("未套用", self.labels())
        self.assertFalse(self.a.guard())
        self.buttons("展開")[0].invoke()
        self.assertEqual(address.get(),"129")
        self.buttons("展開")[0].invoke()
        self.assertIn("P8",self.labels())
        self.assertTrue(any(w.instate(("disabled",)) for w in self.all_widgets()
                        if type(w) is ttk.Combobox and w.get()=="廢液"))
        self.assertEqual(before,self.a.project)

    def test_unusual_connection_keeps_details_visible(self):
        self.show("setup")
        self.a.project["hardware"]["pump"]["address"] = 130
        self.a.refresh()
        self.assertTrue(self.buttons("配對兩個 USB"))
        self.assertEqual(len(self.buttons("收合")),1)
        self.assertIn("站號",self.labels())

    def test_snapshot_keeps_alarm_and_motion_visible_while_registers_fold(self):
        self.show("setup",lang="en")
        data = dict(address=128, port="COM4",address_matches=True, type_matches_expected=True,
                    registers={"0x0003":26844,"0x0007":1},
                    values=dict(type_raw=512,reported_address=128,error_raw=7,
                                current_position_raw=26844,target_position_raw=0,motion_state_raw=1))
        with patch.object(hardware,"read_snapshot",return_value=data) as snapshot, \
             patch.object(self.a,"io",side_effect=lambda fn,done:done(fn())):
            self.buttons("Read")[0].invoke()
            text=self.labels()
            self.assertIn("Device alarm 7",text)
            self.assertIn("Pump reports motion",text)
            self.assertIn("out of range",text)
            self.assertNotIn("26844 µL",text)
            self.assertNotIn("0x0003",text)
            self.buttons("Show")[0].invoke()
            self.assertIn("0x0003=26844",self.labels())
            self.buttons("Hide")[0].invoke()
            self.assertIn("Pump reports motion",self.labels())
            snapshot.assert_called_once()

    def test_folded_invalid_address_still_blocks_apply_and_probe(self):
        self.show("setup")
        self.buttons("展開")[0].invoke()
        address = next(w for w in self.all_widgets() if type(w) is ttk.Entry and self.visible(w))
        address.delete(0,"end")
        address.insert(0,"127")
        self.buttons("收合")[0].invoke()
        with patch.object(self.a,"error") as error, patch.object(self.a,"io") as io, \
             patch.object(self.a,"commit") as commit:
            self.buttons("套用設定")[0].invoke()
            self.assertIn("127",str(error.call_args))
            self.buttons("讀取")[0].invoke()
            self.assertIn("套用設定",str(error.call_args))
            io.assert_not_called()
            commit.assert_not_called()

    def test_x1_profile_warning_does_not_require_expansion(self):
        self.show("setup")
        data = dict(address=128,port="COM5",address_matches=True,type_matches_expected=False,
                    registers={"0x001D":1},values=dict(type_raw=1,version_raw=256,baud_code_raw=4,
                        reported_address=128,error_raw=0,current_port_raw=0,target_port_raw=0))
        with patch.object(hardware,"read_snapshot",return_value=data) as snapshot, \
             patch.object(self.a,"io",side_effect=lambda fn,done:done(fn())):
            self.buttons("讀取")[1].invoke()
            text = self.labels()
            self.assertIn("符合 X1 相容條件", text)
            self.assertIn("目前為復位位置",text)
            self.assertNotIn("0x001D", text)
            self.assertEqual(snapshot.call_args.kwargs["device"],"valve")
            self.assertEqual(snapshot.call_args.kwargs["port"],"COM5")

    def test_new_manual_session_export_name_and_contents(self):
        self.show("manual")
        self.a.test_log.extend(["one","two"])
        self.a.page.update_all()
        dest = self.root_dir.parent / "manual.txt"
        with patch("desktop.manualview.filedialog.asksaveasfilename", return_value=str(dest)) as picker:
            self.buttons("匯出全部 (2)")[0].invoke()
            self.assertRegex(picker.call_args.kwargs["initialfile"],r"^Microwell_076_\d{8}_\d{6}\.txt$")
        self.assertEqual(dest.read_text(encoding="utf-8-sig"), "one\n" + "-"*72 + "\ntwo\n")
